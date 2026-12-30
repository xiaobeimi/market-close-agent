"""ChinaBond 10-year government bond yield ingestion."""

import logging
from datetime import date, datetime, timedelta
from io import StringIO
from typing import Any

import pandas as pd

from ..models import DataUnavailable
from ..providers import Requests, numeric
from .database import ExchangeDatabase

LOG = logging.getLogger(__name__)
TABLE = "cn_treasury_10y"
START = date(2006, 3, 1)
SOURCE = "https://yield.chinabond.com.cn/cbweb-pbc-web/pbc/historyQuery"
CURVE = "中债国债收益率曲线"
COLUMNS = (
    ("trade_date", "TEXT NOT NULL PRIMARY KEY", "收益率日期"),
    ("yield_pct", "REAL NOT NULL", "中债国债收益率曲线10年期到期收益率，单位%"),
)


def year_windows(start: date, end: date) -> list[tuple[date, date]]:
    windows = []
    cursor = start
    while cursor <= end:
        stop = min(end, date(cursor.year, 12, 31))
        windows.append((cursor, stop))
        cursor = stop + timedelta(days=1)
    return windows


def parse_history(html: str, start: date, end: date) -> list[dict[str, Any]]:
    try:
        tables = pd.read_html(StringIO(html), match="曲线名称", header=0)
        table = next(
            item for item in tables if {"曲线名称", "日期", "10年"} <= set(item.columns)
        )
        rates = table.loc[table["曲线名称"] == CURVE, ["日期", "10年"]]
    except (StopIteration, ValueError, TypeError, ImportError) as error:
        raise DataUnavailable(
            f"中债10年国债收益率数据无法解析（{start} 至 {end}）"
        ) from error

    rows: dict[str, dict[str, Any]] = {}
    for raw_day, raw_rate in rates.itertuples(index=False, name=None):
        try:
            day = date.fromisoformat(str(raw_day)[:10])
        except ValueError as error:
            raise DataUnavailable(f"中债10年国债收益率日期无效：{raw_day}") from error
        rate = numeric(raw_rate)
        if not start <= day <= end or rate is None:
            continue
        if rate <= 0:
            raise DataUnavailable(f"{day} 中债10年国债收益率无效：{raw_rate}")
        key = day.isoformat()
        if key in rows:
            raise DataUnavailable(f"{key} 中债10年国债收益率记录重复")
        rows[key] = {"trade_date": key, "yield_pct": rate}
    return [rows[key] for key in sorted(rows)]


def fetch_window(transport: Requests, start: date, end: date) -> list[dict[str, Any]]:
    response = transport.get(
        "chinabond",
        SOURCE,
        {
            "startDate": start.isoformat(),
            "endDate": end.isoformat(),
            "gjqx": "10",
            "qxId": "hzsylqx",
            "locale": "cn_ZH",
        },
    )
    return parse_history(response.text, start, end)


def existing_span(database: ExchangeDatabase) -> tuple[date | None, date | None]:
    with database.connect() as connection:
        row = connection.execute(
            f"SELECT MIN(trade_date) AS first_day, MAX(trade_date) AS last_day FROM {TABLE}"
        ).fetchone()
    if not row or not row["first_day"]:
        return None, None
    return date.fromisoformat(row["first_day"]), date.fromisoformat(row["last_day"])


def ingest_cn_treasury_10y(
    database: ExchangeDatabase,
    transport: Requests,
    end: date,
    refresh: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    if end < START:
        raise DataUnavailable("结束日期早于中债10年期国债收益率起始日 2006-03-01")
    database.ensure_table(TABLE, COLUMNS)
    first_day, last_day = existing_span(database)
    start = START if refresh or first_day is None else max(START, last_day - timedelta(days=10))
    upserted = 0
    for window_start, window_end in year_windows(start, end):
        LOG.info("Loading ChinaBond 10-year yield %s to %s", window_start, window_end)
        rows = fetch_window(transport, window_start, window_end)
        upserted += database.upsert(TABLE, rows, ("trade_date",))
    first_day, last_day = existing_span(database)
    if first_day is None:
        raise DataUnavailable("中债10年期国债收益率没有可写入的记录")
    with database.connect() as connection:
        count = connection.execute(f"SELECT COUNT(*) AS n FROM {TABLE}").fetchone()["n"]
    return {
        "dataset": "cn-treasury-10y",
        "table": TABLE,
        "database": str(database.path),
        "start": first_day.isoformat(),
        "end": last_day.isoformat(),
        "rows": count,
        "upserted": upserted,
    }
