"""Self-computed CSI 1000 PE(TTM) including loss-making constituents.

CSI's official rolling PE (``index_valuation_daily``, source ``csindex``)
excludes loss-making companies, which flatters small-cap indices.  This
dataset recomputes the same aggregate without that exclusion:

    PE(TTM) = sum(close * total shares) / sum(TTM parent net profit)

with negative TTM profits kept in the denominator.  It is accumulated
locally from 2026-12-25 for the owner's own tracking; reports and the
valuation board keep using the official CSI ``peg`` series.

Sources (all free, fetched fresh each run):
- Constituents: CSI official constituent file ``000852cons.xls``; its
  date is the latest session and becomes the stored trade date.
- Total market value (= close * total shares): Eastmoney ``ulist``
  snapshot field ``f20``, in yuan, batched by constituent code.
- Parent net profit: Eastmoney datacenter ``RPT_LICO_FN_CPD``
  ``PARENT_NETPROFIT`` cumulative figures.  TTM is stitched as
  latest cumulative + prior year annual - prior year same cumulative.
  The latest cumulative report is chosen by disclosure deadline
  (Q1 by Apr 30, H1 by Aug 31, Q3 by Oct 31, annual by next Apr 30),
  mirroring CSI's unified roll after the deadline, so the 2026-12-25
  row uses 2026 Q3 rolling profit.

Tonghuashun CSI 1000 PE-TTM is stored by ``ths-valuation`` in
``.state/ths.sqlite3``.
Only the latest session can be captured from a self-computed snapshot, so a missed
day stays missing (never backfilled with another day's prices and
never stored as zero).  Runs during trading hours are refused so an
intraday snapshot is never stored as a close.
"""

import logging
from datetime import date, datetime, time as clock_time
from typing import Any

from ..models import SHANGHAI, DataUnavailable
from ..providers import Requests, numeric
from .database import ExchangeDatabase

LOG = logging.getLogger(__name__)
TABLE = "index_pe_ttm_self_daily"
SELF_SOURCE = "csindex+eastmoney自算"
INDEX_CODE = "000852"
INDEX_NAME = "中证1000"
START_DATE = date(2026, 12, 25)
CONSTITUENT_SOURCE = (
    "https://oss-ch.csindex.com.cn/static/html/csindex/public/uploads/"
    "file/autofile/cons/000852cons.xls"
)
CSI_HEADERS = {"Referer": "https://www.csindex.com.cn/"}
QUOTE_SOURCE = "https://82.push2.eastmoney.com/api/qt/ulist.np/get"
PROFIT_SOURCE = "https://datacenter-web.eastmoney.com/api/data/v1/get"
EASTMONEY_HEADERS = {"Referer": "https://quote.eastmoney.com/"}
QUOTE_BATCH = 250
PROFIT_BATCH = 250
MIN_COVERAGE = 0.95
# A snapshot taken inside this window on a weekday is intraday, not a close.
INTRADAY_START = clock_time(9, 15)
INTRADAY_END = clock_time(15, 5)
COLUMNS = (
    ("index_code", "TEXT NOT NULL", "指数代码"),
    ("index_name", "TEXT NOT NULL", "指数简称"),
    ("trade_date", "TEXT NOT NULL", "交易日期"),
    ("pe_ttm", "REAL", "滚动市盈率，单位倍，按来源区分口径"),
    ("constituent_count", "INTEGER", "自算成分股数量，单位只"),
    ("covered_count", "INTEGER", "自算市值与近四季归母净利润均取到的成分股数量，单位只"),
    ("loss_count", "INTEGER", "自算近四季归母净利润为负的成分股数量，单位只"),
    ("total_market_value", "REAL", "自算覆盖成分股总市值合计，单位元"),
    ("net_profit_ttm", "REAL", "自算覆盖成分股近四季归母净利润合计，单位元，含亏损股负利润"),
    ("loss_net_profit_ttm", "REAL", "自算亏损成分股近四季归母净利润合计，单位元"),
    ("profit_report_date", "TEXT", "自算利润滚动所用最新累计报告期"),
    ("source", "TEXT NOT NULL", "csindex+eastmoney自算为本地快照"),
    ("fetched_at", "TEXT NOT NULL", "抓取时间"),
)
KEY = ("index_code", "trade_date", "source")
CONSTRAINTS = (f"PRIMARY KEY ({', '.join(KEY)})",)


def parse_constituents(content: bytes) -> tuple[date, list[str]]:
    """Return (file date, constituent codes) from the CSI cons workbook."""
    try:
        import xlrd
    except ImportError as error:  # pragma: no cover - akshare dependency
        raise DataUnavailable("缺少 xlrd，无法解析中证成分股文件") from error
    try:
        sheet = xlrd.open_workbook(file_contents=content).sheet_by_index(0)
    except Exception as error:
        raise DataUnavailable(f"中证成分股文件解析失败：{error}") from error
    codes: list[str] = []
    file_date: date | None = None
    for row in range(1, sheet.nrows):
        raw_date = str(sheet.cell_value(row, 0)).strip()
        code = str(sheet.cell_value(row, 4)).strip().zfill(6)
        if len(code) != 6 or not code.isdigit():
            continue
        try:
            file_date = datetime.strptime(raw_date, "%Y%m%d").date()
        except ValueError:
            continue
        if code not in codes:
            codes.append(code)
    if file_date is None or not codes:
        raise DataUnavailable("中证成分股文件没有可用的成分股记录")
    return file_date, codes


def profit_reports(trade_date: date) -> tuple[date, date | None, date | None]:
    """Cumulative reports needed to stitch TTM profit for a trade date.

    Returns (latest cumulative, prior annual, prior same cumulative);
    the last two are None when the latest cumulative is the annual
    report itself.  A report becomes usable only after its disclosure
    deadline, matching CSI's unified roll.
    """
    candidates = []
    for year in (trade_date.year - 1, trade_date.year):
        candidates.extend([
            (date(year, 4, 30), date(year, 3, 31)),
            (date(year, 8, 31), date(year, 6, 30)),
            (date(year, 10, 31), date(year, 9, 30)),
            (date(year + 1, 4, 30), date(year, 12, 31)),
        ])
    usable = [report for deadline, report in candidates if trade_date > deadline]
    if not usable:
        raise DataUnavailable(f"{trade_date} 尚无已过披露截止日的财报")
    latest = max(usable)
    if latest.month == 12:
        return latest, None, None
    prior_annual = date(latest.year - 1, 12, 31)
    prior_same = date(latest.year - 1, latest.month, latest.day)
    return latest, prior_annual, prior_same


def _secid(code: str) -> str:
    return ("1." if code[0] in "69" else "0.") + code


def fetch_market_values(
    transport: Requests, codes: list[str]
) -> dict[str, float]:
    values: dict[str, float] = {}
    for offset in range(0, len(codes), QUOTE_BATCH):
        batch = codes[offset:offset + QUOTE_BATCH]
        payload = transport.get(
            "eastmoney",
            QUOTE_SOURCE,
            {
                "fltt": "2",
                "invt": "2",
                "fields": "f12,f2,f20",
                "secids": ",".join(_secid(code) for code in batch),
            },
            EASTMONEY_HEADERS,
        ).json()
        rows = (payload.get("data") or {}).get("diff") or []
        for item in rows:
            cap = numeric(item.get("f20"))
            if cap is not None and cap > 0:
                values[str(item.get("f12") or "").zfill(6)] = cap
    return values


def fetch_profits(
    transport: Requests, codes: list[str], report_date: date
) -> dict[str, float]:
    profits: dict[str, float] = {}
    for offset in range(0, len(codes), PROFIT_BATCH):
        batch = codes[offset:offset + PROFIT_BATCH]
        quoted = ",".join(f'"{code}"' for code in batch)
        payload = transport.get(
            "eastmoney",
            PROFIT_SOURCE,
            {
                "pageSize": "500",
                "pageNumber": "1",
                "reportName": "RPT_LICO_FN_CPD",
                "columns": "SECURITY_CODE,PARENT_NETPROFIT",
                "filter": (
                    f"(REPORTDATE='{report_date.isoformat()}')"
                    f"(SECURITY_CODE in ({quoted}))"
                ),
            },
            EASTMONEY_HEADERS,
        ).json()
        rows = (payload.get("result") or {}).get("data") or []
        for item in rows:
            profit = numeric(item.get("PARENT_NETPROFIT"))
            if profit is not None:
                profits[str(item.get("SECURITY_CODE") or "").zfill(6)] = profit
    return profits


def build_row(
    trade_date: date,
    codes: list[str],
    market_values: dict[str, float],
    ttm_profits: dict[str, float],
    report_date: date,
    fetched_at: str,
) -> dict[str, Any]:
    covered = [
        code for code in codes
        if code in market_values and code in ttm_profits
    ]
    if len(covered) < MIN_COVERAGE * len(codes):
        raise DataUnavailable(
            f"中证1000真实PE-TTM覆盖不足：{len(covered)}/{len(codes)} 只，"
            "不写入不完整数据"
        )
    total_cap = sum(market_values[code] for code in covered)
    total_profit = sum(ttm_profits[code] for code in covered)
    losses = [code for code in covered if ttm_profits[code] < 0]
    return {
        "index_code": INDEX_CODE,
        "index_name": INDEX_NAME,
        "trade_date": trade_date.isoformat(),
        "pe_ttm": total_cap / total_profit if total_profit > 0 else None,
        "constituent_count": len(codes),
        "covered_count": len(covered),
        "loss_count": len(losses),
        "total_market_value": total_cap,
        "net_profit_ttm": total_profit,
        "loss_net_profit_ttm": sum(ttm_profits[code] for code in losses),
        "profit_report_date": report_date.isoformat(),
        "source": SELF_SOURCE,
        "fetched_at": fetched_at,
    }


def _span(database: ExchangeDatabase, source: str = SELF_SOURCE) -> Any:
    with database.connect() as connection:
        return connection.execute(
            f"SELECT MIN(trade_date) AS first_day, "
            f"MAX(trade_date) AS last_day, COUNT(*) AS n FROM {TABLE} "
            f"WHERE index_code = ? AND source = ?",
            (INDEX_CODE, source),
        ).fetchone()


def ingest_index_pe_ttm_self(
    database: ExchangeDatabase,
    transport: Requests,
    end: date,
    refresh: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    database.ensure_table(TABLE, COLUMNS, CONSTRAINTS)
    moment = now or datetime.now(SHANGHAI)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=SHANGHAI)
    moment = moment.astimezone(SHANGHAI)
    fetched_at = moment.isoformat(timespec="seconds")
    if end < START_DATE:
        span = _span(database)
        return {
            "dataset": "index-pe-ttm-self",
            "table": TABLE,
            "database": str(database.path),
            "start": span["first_day"],
            "end": span["last_day"],
            "rows": span["n"],
            "upserted": 0,
        }
    if (
        moment.weekday() < 5
        and INTRADAY_START <= moment.time() < INTRADAY_END
    ):
        raise DataUnavailable(
            "中证1000真实PE-TTM要用收盘市值快照，请在15:05之后再抓取，"
            "盘中数据不落库"
        )
    LOG.info("Loading CSI 1000 constituents for self-computed PE(TTM)")
    content = transport.get(
        "csindex", CONSTITUENT_SOURCE, None, CSI_HEADERS
    ).content
    trade_date, codes = parse_constituents(content)
    if trade_date < START_DATE or trade_date > end:
        span = _span(database)
        if not span["first_day"]:
            raise DataUnavailable(
                f"中证成分股文件日期 {trade_date} 不在积累范围内"
                f"（{START_DATE} 起、截止 {end}）"
            )
        return {
            "dataset": "index-pe-ttm-self",
            "table": TABLE,
            "database": str(database.path),
            "start": span["first_day"],
            "end": span["last_day"],
            "rows": span["n"],
            "upserted": 0,
        }
    if not refresh:
        with database.connect() as connection:
            existing = connection.execute(
                f"SELECT 1 FROM {TABLE} WHERE index_code = ? "
                f"AND trade_date = ? AND source = ?",
                (INDEX_CODE, trade_date.isoformat(), SELF_SOURCE),
            ).fetchone()
        if existing:
            span = _span(database)
            return {
                "dataset": "index-pe-ttm-self",
                "table": TABLE,
                "database": str(database.path),
                "start": span["first_day"],
                "end": span["last_day"],
                "rows": span["n"],
                "upserted": 0,
            }
    latest, prior_annual, prior_same = profit_reports(trade_date)
    market_values = fetch_market_values(transport, codes)
    cumulative = fetch_profits(transport, codes, latest)
    if prior_annual is None:
        ttm_profits = dict(cumulative)
    else:
        annual = fetch_profits(transport, codes, prior_annual)
        same = fetch_profits(transport, codes, prior_same)
        ttm_profits = {
            code: cumulative[code] + annual[code] - same[code]
            for code in codes
            if code in cumulative and code in annual and code in same
        }
    row = build_row(
        trade_date, codes, market_values, ttm_profits, latest, fetched_at
    )
    database.upsert(TABLE, [row], KEY)
    span = _span(database)
    return {
        "dataset": "index-pe-ttm-self",
        "table": TABLE,
        "database": str(database.path),
        "start": span["first_day"],
        "end": span["last_day"],
        "rows": span["n"],
        "upserted": 1,
        "pe_ttm": row["pe_ttm"],
        "covered_count": row["covered_count"],
        "constituent_count": row["constituent_count"],
        "loss_count": row["loss_count"],
    }
