"""Global risk indicators ingestion: VIX, dollar index, gold and USD/CNY.

Daily history comes from Yahoo Finance chart data. Values are saved as
published, without unit conversion. USD/CNY is the onshore spot close,
not the CFETS central parity.
"""

import logging
from datetime import date, datetime, timedelta, timezone
from typing import Any

from ..models import DataUnavailable
from ..providers import Requests, numeric
from .database import ExchangeDatabase

LOG = logging.getLogger(__name__)
CATALOG_TABLE = "global_indicator_catalog"
DAILY_TABLE = "global_indicator_daily"
CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
CATALOG_COLUMNS = (
    ("series_code", "TEXT NOT NULL PRIMARY KEY", "序列代码"),
    ("series_name", "TEXT NOT NULL", "序列名称"),
    ("category", "TEXT NOT NULL", "类别"),
    ("price_unit", "TEXT NOT NULL", "价格单位"),
    ("quote_basis", "TEXT NOT NULL", "报价口径"),
    ("source", "TEXT NOT NULL", "数据来源"),
)
DAILY_COLUMNS = (
    ("series_code", "TEXT NOT NULL", "序列代码"),
    ("trade_date", "TEXT NOT NULL", "交易日期"),
    ("open", "REAL", "开盘价"),
    ("high", "REAL", "最高价"),
    ("low", "REAL", "最低价"),
    ("close", "REAL", "收盘价"),
    ("price_unit", "TEXT NOT NULL", "价格单位"),
)
DAILY_CONSTRAINTS = ("PRIMARY KEY (series_code, trade_date)",)
SERIES = (
    {
        "series_code": "VIX",
        "series_name": "VIX恐慌指数",
        "category": "波动率",
        "price_unit": "指数点",
        "quote_basis": "CBOE波动率指数收盘",
        "source": "Yahoo Finance ^VIX",
        "symbol": "%5EVIX",
        "start": date(1990, 1, 2),
    },
    {
        "series_code": "DXY",
        "series_name": "美元指数",
        "category": "汇率",
        "price_unit": "指数点",
        "quote_basis": "ICE美元指数收盘",
        "source": "Yahoo Finance DX-Y.NYB",
        "symbol": "DX-Y.NYB",
        "start": date(1990, 1, 1),
    },
    {
        "series_code": "GOLD",
        "series_name": "COMEX黄金连续合约",
        "category": "贵金属",
        "price_unit": "美元/盎司",
        "quote_basis": "连续合约收盘价",
        "source": "Yahoo Finance GC=F",
        "symbol": "GC%3DF",
        "start": date(2000, 8, 30),
    },
    {
        "series_code": "USDCNY",
        "series_name": "美元兑人民币",
        "category": "汇率",
        "price_unit": "人民币/美元",
        "quote_basis": "在岸即期收盘价，非中间价",
        "source": "Yahoo Finance CNY=X",
        "symbol": "CNY%3DX",
        "start": date(2001, 6, 24),
    },
)


def parse_chart(payload: dict[str, Any], series: dict[str, Any],
                start: date, end: date) -> list[dict[str, Any]]:
    try:
        result = payload["chart"]["result"][0]
        quote = result["indicators"]["quote"][0]
        stamps = result["timestamp"]
    except (KeyError, IndexError, TypeError) as error:
        raise DataUnavailable(
            f"{series['series_code']} Yahoo Finance数据无法解析"
        ) from error
    rows: dict[str, dict[str, Any]] = {}
    for index, stamp in enumerate(stamps):
        close = numeric(quote["close"][index])
        if close is None:
            continue
        day = datetime.fromtimestamp(stamp, timezone.utc).date()
        if not start <= day <= end:
            continue
        rows[day.isoformat()] = {
            "series_code": series["series_code"],
            "trade_date": day.isoformat(),
            "open": numeric(quote["open"][index]),
            "high": numeric(quote["high"][index]),
            "low": numeric(quote["low"][index]),
            "close": close,
            "price_unit": series["price_unit"],
        }
    return [rows[key] for key in sorted(rows)]


def fetch_series(transport: Requests, series: dict[str, Any],
                 start: date, end: date) -> list[dict[str, Any]]:
    rows: dict[str, dict[str, Any]] = {}
    cursor = start
    while cursor <= end:
        stop = min(end, date(cursor.year + 4, 12, 31))
        LOG.info("Loading %s %s to %s", series["series_code"], cursor, stop)
        response = transport.get(
            "yahoo",
            CHART_URL.format(symbol=series["symbol"]),
            {
                "period1": int(datetime(cursor.year, cursor.month, cursor.day,
                                        tzinfo=timezone.utc).timestamp()),
                "period2": int(datetime(stop.year, stop.month, stop.day,
                                        tzinfo=timezone.utc).timestamp()) + 86400,
                "interval": "1d",
            },
        )
        for row in parse_chart(response.json(), series, cursor, stop):
            rows[row["trade_date"]] = row
        cursor = stop + timedelta(days=1)
    return [rows[key] for key in sorted(rows)]


def ingest_global_indicators(
    database: ExchangeDatabase,
    transport: Requests,
    end: date,
    refresh: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    database.ensure_table(CATALOG_TABLE, CATALOG_COLUMNS)
    database.ensure_table(DAILY_TABLE, DAILY_COLUMNS, DAILY_CONSTRAINTS)
    database.upsert(
        CATALOG_TABLE,
        [{key: item[key] for key in
          ("series_code", "series_name", "category", "price_unit",
           "quote_basis", "source")} for item in SERIES],
        ("series_code",),
    )
    upserted = 0
    for series in SERIES:
        with database.connect() as connection:
            row = connection.execute(
                f"SELECT MAX(trade_date) AS last_day FROM {DAILY_TABLE} "
                "WHERE series_code = ?",
                (series["series_code"],),
            ).fetchone()
        last_day = row["last_day"] if row else None
        start = (
            series["start"]
            if refresh or not last_day
            else max(series["start"],
                     date.fromisoformat(last_day) - timedelta(days=10))
        )
        if start > end:
            continue
        rows = fetch_series(transport, series, start, end)
        upserted += database.upsert(
            DAILY_TABLE, rows, ("series_code", "trade_date"))
    with database.connect() as connection:
        span = connection.execute(
            f"SELECT MIN(trade_date) AS first_day, MAX(trade_date) AS last_day, "
            f"COUNT(*) AS n FROM {DAILY_TABLE}"
        ).fetchone()
    if not span or not span["first_day"]:
        raise DataUnavailable("全球指标没有可写入的记录")
    return {
        "dataset": "global-indicators",
        "table": DAILY_TABLE,
        "database": str(database.path),
        "start": span["first_day"],
        "end": span["last_day"],
        "rows": span["n"],
        "upserted": upserted,
    }
