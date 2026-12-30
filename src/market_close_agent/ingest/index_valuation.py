"""Daily index PE(TTM) history ingestion for the valuation board.

CSI-published board indices use the official ``indexCsiDsPe`` interface
(``peg`` field, 近四季滚动市盈率). The older ``index-perf`` path currently
returns HTTP 403 from this network. PE is null in early years (most
series start having PE around 2011-06-28) and null rows are not stored.

ChiNext (399006) and Shenzhen Component (399001) have no CSI PE history.
CNI publishes only the latest PE snapshot. Both use Legulegu daily
``weight-pe`` ``peTtm``. The ChiNext ``index-basic-pe`` series used by
the daily report is month-end only, so the board keeps the daily
weighted TTM series. Other global indices
(SPX/NDX/DJI/HSTECH/N225/KS11/935600; HSI main metric is PB, covered by
index-pb) stay empty on the board. Danjuan values are never used.

PB lives in index_pb_monthly (Legulegu whole-market PB via guzhi),
extended to the board's A-share codes plus HSI.
"""

import logging
from datetime import date, datetime, timedelta
from hashlib import md5
from typing import Any

from ..models import DataUnavailable
from ..providers import Requests, numeric
from .database import ExchangeDatabase
from .indices import parse_day, usable_day

LOG = logging.getLogger(__name__)
TABLE = "index_valuation_daily"
HISTORY_START = date(2010, 1, 1)
CSI_PE_SOURCE = "https://www.csindex.com.cn/csindex-home/perf/indexCsiDsPe"
CSI_HEADERS = {"Referer": "https://www.csindex.com.cn/"}
LEGULEGU_WEIGHT_PE = "https://legulegu.com/api/stock-data/weight-pe"
LEGULEGU_WEIGHT_PAGE = "https://legulegu.com/stockdata/weight-pe?marketId={market}"
COLUMNS = (
    ("index_code", "TEXT NOT NULL", "指数代码"),
    ("trade_date", "TEXT NOT NULL", "交易日期"),
    ("pe_ttm", "REAL", "市盈率，近四季滚动口径"),
    ("pb", "REAL", "市净率（本表暂不写，PB见index_pb_monthly月频表）"),
    ("source", "TEXT NOT NULL", "数据来源：csindex 或 legulegu"),
    ("fetched_at", "TEXT NOT NULL", "抓取时间"),
)
CONSTRAINTS = ("PRIMARY KEY (index_code, trade_date)",)
# CSI-published board indices with official daily PE (verified 2026-12-26).
CSI_CODES = (
    "000001", "000016", "000300", "000905", "000852", "932000", "000985", "000688",
    "000922", "H30269", "000015", "930740",
    "399986", "399975", "399998", "399997", "399989",
    "930652", "399971", "399967", "000827", "000932",
)
# CNI broad indices: no free official PE history, filled from Legulegu.
LEGULEGU_PE = {
    "399006": {
        "url": LEGULEGU_WEIGHT_PE,
        "page": LEGULEGU_WEIGHT_PAGE.format(market="399006.SZ"),
        "params": {"marketId": "399006.SZ"},
        "field": "peTtm",
    },
    "399001": {
        "url": LEGULEGU_WEIGHT_PE,
        "page": LEGULEGU_WEIGHT_PAGE.format(market="399001.SZ"),
        "params": {"marketId": "399001.SZ"},
        "field": "peTtm",
    },
}
PE_CODES = CSI_CODES + tuple(LEGULEGU_PE)


def parse_csi_pe(payload: dict[str, Any], code: str, start: date,
                 end: date, fetched_at: str) -> list[dict[str, Any]]:
    data = payload.get("data")
    if not isinstance(data, list):
        raise DataUnavailable(f"{code} 中证指数未返回行情列表")
    rows: dict[str, dict[str, Any]] = {}
    for item in data:
        try:
            day = parse_day(item.get("tradeDate"))
        except ValueError as error:
            raise DataUnavailable(
                f"{code} 中证指数日期无效：{item.get('tradeDate')}") from error
        pe = numeric(item.get("peg"))
        if not usable_day(day, start, end) or pe is None or pe <= 0:
            continue
        rows[day.isoformat()] = {
            "index_code": code,
            "trade_date": day.isoformat(),
            "pe_ttm": pe,
            "pb": None,
            "source": "csindex",
            "fetched_at": fetched_at,
        }
    return [rows[key] for key in sorted(rows)]


def parse_legulegu_pe(payload: dict[str, Any], code: str, field: str,
                      start: date, end: date,
                      fetched_at: str) -> list[dict[str, Any]]:
    data = payload.get("data")
    if not isinstance(data, list):
        raise DataUnavailable(f"{code} 乐咕乐股未返回市盈率列表")
    rows: dict[str, dict[str, Any]] = {}
    for item in data:
        try:
            day = parse_day(item.get("date"))
        except ValueError as error:
            raise DataUnavailable(
                f"{code} 乐咕乐股日期无效：{item.get('date')}") from error
        pe = numeric(item.get(field))
        if not usable_day(day, start, end) or pe is None or pe <= 0:
            continue
        rows[day.isoformat()] = {
            "index_code": code,
            "trade_date": day.isoformat(),
            "pe_ttm": pe,
            "pb": None,
            "source": "legulegu",
            "fetched_at": fetched_at,
        }
    return [rows[key] for key in sorted(rows)]


def legulegu_headers(page: str) -> dict[str, str]:
    from akshare.stock.valuation.stock_a_pe_and_pb import get_cookie_csrf

    csrf = get_cookie_csrf(url=page)
    headers = dict(csrf.get("headers") or {})
    cookies = csrf.get("cookies")
    if cookies:
        headers["Cookie"] = "; ".join(
            f"{name}={value}" for name, value in cookies.items())
    return headers


def _window_start(database: ExchangeDatabase, code: str, refresh: bool) -> date:
    if refresh:
        return HISTORY_START
    with database.connect() as connection:
        row = connection.execute(
            f"SELECT MAX(trade_date) AS last_day FROM {TABLE} "
            "WHERE index_code = ?", (code,)).fetchone()
    last = row["last_day"] if row else None
    return (date.fromisoformat(last) - timedelta(days=10)
            if last else HISTORY_START)


def ingest_index_valuation(
    database: ExchangeDatabase,
    transport: Requests,
    end: date,
    refresh: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    database.ensure_table(TABLE, COLUMNS, CONSTRAINTS)
    fetched_at = (now or datetime.now()).isoformat(timespec="seconds")
    upserted = 0
    for code in CSI_CODES:
        start = _window_start(database, code, refresh)
        LOG.info("Loading PE history for %s from %s", code, start)
        response = transport.get(
            "csindex", CSI_PE_SOURCE, {"indexCode": code}, CSI_HEADERS)
        rows = parse_csi_pe(response.json(), code, start, end, fetched_at)
        upserted += database.upsert(
            TABLE, rows, ("index_code", "trade_date"))
    token = md5(date.today().isoformat().encode()).hexdigest()
    for code, spec in LEGULEGU_PE.items():
        start = _window_start(database, code, refresh)
        LOG.info("Loading PE history for %s from %s", code, start)
        params = {"token": token, **spec["params"]}
        response = transport.get(
            "legulegu", spec["url"], params, legulegu_headers(spec["page"]))
        rows = parse_legulegu_pe(
            response.json(), code, spec["field"], start, end, fetched_at)
        if not rows:
            raise DataUnavailable(f"{code} 乐咕乐股没有可写入的市盈率")
        upserted += database.upsert(
            TABLE, rows, ("index_code", "trade_date"))
    with database.connect() as connection:
        span = connection.execute(
            f"SELECT MIN(trade_date) AS first_day, "
            f"MAX(trade_date) AS last_day, COUNT(*) AS n FROM {TABLE}"
        ).fetchone()
    if not span or not span["first_day"]:
        raise DataUnavailable("指数估值没有可写入的记录")
    return {
        "dataset": "index-valuation",
        "table": TABLE,
        "database": str(database.path),
        "start": span["first_day"],
        "end": span["last_day"],
        "rows": span["n"],
        "upserted": upserted,
    }
