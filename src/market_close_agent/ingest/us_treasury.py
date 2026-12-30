"""U.S. Treasury 10-year yield ingestion."""

import csv
import logging
from datetime import date, datetime, timedelta
from io import StringIO
from typing import Any

from ..models import DataUnavailable
from ..providers import Requests, numeric
from .database import ExchangeDatabase

LOG = logging.getLogger(__name__)
TABLE = "us_treasury_10y"
LOOKBACK_YEARS = 20
SOURCE = (
    "https://home.treasury.gov/resource-center/data-chart-center/"
    "interest-rates/daily-treasury-rates.csv/{year}/all"
)
COLUMNS = (
    ("trade_date", "TEXT NOT NULL PRIMARY KEY", "收益率日期"),
    ("yield_pct", "REAL NOT NULL", "美国国债平价收益率曲线10年期收益率，单位%"),
)


def lookback_start(end: date, years: int = LOOKBACK_YEARS) -> date:
    try:
        return end.replace(year=end.year - years)
    except ValueError:
        return end.replace(year=end.year - years, day=28)


def year_windows(start: date, end: date) -> list[tuple[date, date]]:
    windows = []
    cursor = start
    while cursor <= end:
        stop = min(end, date(cursor.year, 12, 31))
        windows.append((cursor, stop))
        cursor = stop + timedelta(days=1)
    return windows


def parse_history(text: str, start: date, end: date) -> list[dict[str, Any]]:
    try:
        reader = csv.DictReader(StringIO(text))
        if reader.fieldnames is None or {"Date", "10 Yr"} - set(reader.fieldnames):
            raise DataUnavailable("美国财政部收益率文件缺少 Date 或 10 Yr 列")
        records = list(reader)
    except (csv.Error, TypeError) as error:
        raise DataUnavailable(
            f"美国10年期国债收益率数据无法解析（{start} 至 {end}）"
        ) from error

    rows: dict[str, dict[str, Any]] = {}
    for item in records:
        raw_day = (item.get("Date") or "").strip()
        try:
            month, day, year = (int(part) for part in raw_day.split("/"))
            observed = date(year, month, day)
        except ValueError as error:
            raise DataUnavailable(f"美国10年期国债收益率日期无效：{raw_day}") from error
        rate = numeric(item.get("10 Yr"))
        if not start <= observed <= end or rate is None:
            continue
        if rate <= 0:
            raise DataUnavailable(f"{observed} 美国10年期国债收益率无效：{item.get('10 Yr')}")
        key = observed.isoformat()
        if key in rows:
            raise DataUnavailable(f"{key} 美国10年期国债收益率记录重复")
        rows[key] = {"trade_date": key, "yield_pct": rate}
    return [rows[key] for key in sorted(rows)]


def fetch_year(transport: Requests, year: int, start: date, end: date) -> list[dict[str, Any]]:
    response = transport.get(
        "ustreasury",
        SOURCE.format(year=year),
        {
            "type": "daily_treasury_yield_curve",
            "field_tdr_date_value": str(year),
            "page": "",
            "_format": "csv",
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


def ingest_us_treasury_10y(
    database: ExchangeDatabase,
    transport: Requests,
    end: date,
    refresh: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    start_limit = lookback_start(end)
    if end < start_limit:
        raise DataUnavailable("结束日期无效")
    database.ensure_table(TABLE, COLUMNS)
    first_day, last_day = existing_span(database)
    start = (
        start_limit
        if refresh or first_day is None
        else max(start_limit, last_day - timedelta(days=10))
    )
    upserted = 0
    for window_start, window_end in year_windows(start, end):
        LOG.info(
            "Loading U.S. Treasury 10-year yield %s to %s", window_start, window_end
        )
        rows = fetch_year(transport, window_start.year, window_start, window_end)
        upserted += database.upsert(TABLE, rows, ("trade_date",))
    first_day, last_day = existing_span(database)
    if first_day is None:
        raise DataUnavailable("美国10年期国债收益率没有可写入的记录")
    with database.connect() as connection:
        count = connection.execute(f"SELECT COUNT(*) AS n FROM {TABLE}").fetchone()["n"]
    return {
        "dataset": "us-treasury-10y",
        "table": TABLE,
        "database": str(database.path),
        "start": first_day.isoformat(),
        "end": last_day.isoformat(),
        "rows": count,
        "upserted": upserted,
    }
