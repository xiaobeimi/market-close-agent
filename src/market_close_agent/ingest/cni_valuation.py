"""Daily CNI public valuation snapshots for mainstream broad indices.

CNI publishes only the latest session on ``/index/indexList``:
rolling PE (``peDynamic``), static PE, PB, close and market values.
There is no free official history, so each run stores that snapshot
and later days accumulate locally. Total-return, FX and theme indices
are left out.
"""

import logging
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from ..models import DataUnavailable
from ..providers import Requests, numeric
from .database import ExchangeDatabase
from .indices import parse_day

LOG = logging.getLogger(__name__)
TABLE = "cni_index_valuation_daily"
LIST_SOURCE = "https://www.cnindex.com.cn/index/indexList"
DAY_SOURCE = "https://www.cnindex.com.cn/index/queryDay"
CNI_HEADERS = {"Referer": "https://www.cnindex.com.cn/"}
SHANGHAI = ZoneInfo("Asia/Shanghai")
COLUMNS = (
    ("index_code", "TEXT NOT NULL", "指数代码"),
    ("index_name", "TEXT NOT NULL", "指数简称"),
    ("trade_date", "TEXT NOT NULL", "交易日期"),
    ("close", "REAL", "收盘点位"),
    ("pe_static", "REAL", "静态市盈率"),
    ("pe_ttm", "REAL", "滚动市盈率"),
    ("pb", "REAL", "市净率"),
    ("sample_count", "INTEGER", "样本数量"),
    ("total_market_value", "REAL", "总市值，单位元，按国证公布口径原样保存"),
    ("free_market_value", "REAL", "自由流通市值，单位元，按国证公布口径原样保存"),
    ("source", "TEXT NOT NULL", "数据来源：cnindex"),
    ("fetched_at", "TEXT NOT NULL", "抓取时间"),
)
CONSTRAINTS = ("PRIMARY KEY (index_code, trade_date)",)
# CNI price indices commonly used as Shenzhen / ChiNext / CNI broad gauges.
BROAD_CODES = (
    "399001",  # 深证成指
    "399006",  # 创业板指
    "399106",  # 深证综指
    "399102",  # 创业板综
    "399330",  # 深证100
    "399673",  # 创业板50
    "399005",  # 中小100
    "399310",  # 国证A50
    "399312",  # 国证300
    "399311",  # 国证1000
    "399303",  # 国证2000
)


def parse_query_day(payload: dict[str, Any]) -> date:
    raw = payload.get("data")
    if not raw:
        raise DataUnavailable("国证指数未返回最新交易日")
    text = str(raw).replace("Z", "+00:00")
    try:
        stamp = datetime.fromisoformat(text)
    except ValueError as error:
        try:
            return parse_day(raw)
        except ValueError:
            raise DataUnavailable(f"国证指数交易日无效：{raw}") from error
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=SHANGHAI)
    return stamp.astimezone(SHANGHAI).date()


def parse_snapshot(
    payload: dict[str, Any],
    trade_date: date,
    end: date,
    fetched_at: str,
) -> list[dict[str, Any]]:
    data = payload.get("data")
    rows_in = data.get("rows") if isinstance(data, dict) else data
    if not isinstance(rows_in, list):
        raise DataUnavailable("国证指数未返回估值列表")
    if trade_date > end:
        return []
    wanted = set(BROAD_CODES)
    rows: dict[str, dict[str, Any]] = {}
    for item in rows_in:
        code = str(item.get("indexcode") or "")
        if code not in wanted:
            continue
        pe_ttm = numeric(item.get("peDynamic"))
        close = numeric(item.get("closeingPoint"))
        if pe_ttm is None or pe_ttm <= 0 or close is None or close <= 0:
            continue
        sample = numeric(item.get("samplesize"))
        rows[code] = {
            "index_code": code,
            "index_name": str(item.get("indexname") or code),
            "trade_date": trade_date.isoformat(),
            "close": close,
            "pe_static": numeric(item.get("peStatic")),
            "pe_ttm": pe_ttm,
            "pb": numeric(item.get("pb")),
            "sample_count": int(sample) if sample is not None else None,
            "total_market_value": numeric(item.get("totalMarketValue")),
            "free_market_value": numeric(item.get("freeMarketValue")),
            "source": "cnindex",
            "fetched_at": fetched_at,
        }
    return [rows[code] for code in BROAD_CODES if code in rows]


def ingest_cni_valuation(
    database: ExchangeDatabase,
    transport: Requests,
    end: date,
    refresh: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    del refresh
    database.ensure_table(TABLE, COLUMNS, CONSTRAINTS)
    fetched_at = (now or datetime.now()).isoformat(timespec="seconds")
    LOG.info("Loading CNI public valuation snapshot")
    trade_date = parse_query_day(
        transport.get("cnindex", DAY_SOURCE, None, CNI_HEADERS).json()
    )
    payload = transport.get(
        "cnindex",
        LIST_SOURCE,
        {"channelCode": "-1", "rows": "2000", "pageNum": "1"},
        CNI_HEADERS,
    ).json()
    rows = parse_snapshot(payload, trade_date, end, fetched_at)
    if rows:
        database.upsert(TABLE, rows, ("index_code", "trade_date"))
    with database.connect() as connection:
        span = connection.execute(
            f"SELECT MIN(trade_date) AS first_day, "
            f"MAX(trade_date) AS last_day, COUNT(*) AS n FROM {TABLE}"
        ).fetchone()
    if not span or not span["first_day"]:
        raise DataUnavailable("国证宽基估值没有可写入的记录")
    return {
        "dataset": "cni-valuation",
        "table": TABLE,
        "database": str(database.path),
        "start": span["first_day"],
        "end": span["last_day"],
        "rows": span["n"],
        "upserted": len(rows),
    }
