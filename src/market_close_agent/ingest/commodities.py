"""Copper and crude oil daily history ingestion."""

import json
import logging
import re
from datetime import date, datetime, timedelta
from typing import Any

from bs4 import BeautifulSoup

from ..models import DataUnavailable
from ..providers import Requests, numeric
from .database import ExchangeDatabase

LOG = logging.getLogger(__name__)
CATALOG_TABLE = "commodity_catalog"
DAILY_TABLE = "commodity_daily"
WESTMETALL_MARKET_DATA = "https://www.westmetall.com/en/markdaten.php"
SINA_FOREIGN_HISTORY = (
    "https://stock2.finance.sina.com.cn/futures/api/jsonp.php/"
    "var%20_market_close=/"
    "GlobalFuturesService.getGlobalFuturesDailyKLine"
)
MONTHS = {
    name: number
    for number, name in enumerate(
        (
            "January",
            "February",
            "March",
            "April",
            "May",
            "June",
            "July",
            "August",
            "September",
            "October",
            "November",
            "December",
        ),
        start=1,
    )
}
CATALOG_COLUMNS = (
    ("series_code", "TEXT NOT NULL PRIMARY KEY", "品种代码"),
    ("series_name", "TEXT NOT NULL", "品种名称"),
    ("category", "TEXT NOT NULL", "品种类别，铜或原油"),
    ("price_unit", "TEXT NOT NULL", "价格单位"),
    ("quote_basis", "TEXT NOT NULL", "报价口径，现货结算价或连续合约收盘价"),
)
DAILY_COLUMNS = (
    ("series_code", "TEXT NOT NULL", "品种代码"),
    ("trade_date", "TEXT NOT NULL", "交易日期"),
    ("open", "REAL", "开盘价，单位见price_unit；LME铜现货为空"),
    ("high", "REAL", "最高价，单位见price_unit；LME铜现货为空"),
    ("low", "REAL", "最低价，单位见price_unit；LME铜现货为空"),
    ("close", "REAL NOT NULL", "收盘价或结算价，单位见price_unit"),
    ("price_unit", "TEXT NOT NULL", "价格单位，LME铜为美元/吨，布伦特原油为美元/桶"),
)
DAILY_CONSTRAINTS = ("PRIMARY KEY (series_code, trade_date)",)
SERIES = (
    {
        "series_code": "LME_CU_CASH",
        "series_name": "LME铜现货结算价",
        "category": "铜",
        "price_unit": "美元/吨",
        "quote_basis": "现货结算价",
        "source": "westmetall",
        "start": date(2008, 1, 2),
    },
    {
        "series_code": "BRENT",
        "series_name": "布伦特原油连续合约",
        "category": "原油",
        "price_unit": "美元/桶",
        "quote_basis": "连续合约收盘价",
        "source": "sina",
        "sina_symbol": "OIL",
        "start": date(2016, 12, 23),
    },
)


def daily_row(
    series_code: str,
    day: date,
    close: float,
    price_unit: str,
    *,
    open_: float | None = None,
    high: float | None = None,
    low: float | None = None,
) -> dict[str, Any]:
    return {
        "series_code": series_code,
        "trade_date": day.isoformat(),
        "open": open_,
        "high": high,
        "low": low,
        "close": close,
        "price_unit": price_unit,
    }


def parse_westmetall_cash(
    html: str, series_code: str, price_unit: str, start: date, end: date
) -> list[dict[str, Any]]:
    page = BeautifulSoup(html, "html.parser")
    table = page.find("table")
    if table is None:
        raise DataUnavailable(f"{series_code} Westmetall页面缺少数据表")
    rows: dict[str, dict[str, Any]] = {}
    for raw in table.find_all("tr"):
        cells = [cell.get_text(" ", strip=True) for cell in raw.find_all("td")]
        if len(cells) < 2:
            continue
        match = re.fullmatch(r"(\d{1,2})\.\s+([A-Za-z]+)\s+(\d{4})", cells[0])
        if match is None:
            continue
        day_number, month_name, year_text = match.groups()
        month = MONTHS.get(month_name)
        if month is None:
            raise DataUnavailable(f"{series_code} 日期月份无效：{cells[0]}")
        try:
            day = date(int(year_text), month, int(day_number))
        except ValueError as error:
            raise DataUnavailable(f"{series_code} 日期无效：{cells[0]}") from error
        close = numeric(cells[1].replace(",", ""))
        if not start <= day <= end or close is None:
            continue
        if close <= 0:
            raise DataUnavailable(f"{series_code} {day} 结算价无效：{cells[1]}")
        key = day.isoformat()
        if key in rows:
            raise DataUnavailable(f"{series_code} {key} 记录重复")
        rows[key] = daily_row(series_code, day, close, price_unit)
    return [rows[key] for key in sorted(rows)]


def parse_sina_history(
    text: str, series_code: str, price_unit: str, start: date, end: date
) -> list[dict[str, Any]]:
    marker = text.find("([")
    if marker < 0:
        raise DataUnavailable(f"{series_code} 新浪财经响应中缺少JSONP数据")
    try:
        payload, _ = json.JSONDecoder().raw_decode(text, marker + 1)
    except (TypeError, ValueError, json.JSONDecodeError) as error:
        raise DataUnavailable(f"{series_code} 新浪财经历史行情无法解析") from error
    if not isinstance(payload, list):
        raise DataUnavailable(f"{series_code} 新浪财经未返回行情列表")
    rows: dict[str, dict[str, Any]] = {}
    for item in payload:
        if not isinstance(item, dict):
            raise DataUnavailable(f"{series_code} 新浪财经行情字段不完整")
        try:
            day = date.fromisoformat(str(item.get("date") or "")[:10])
        except ValueError as error:
            raise DataUnavailable(
                f"{series_code} 新浪财经日期无效：{item.get('date')}"
            ) from error
        close = numeric(item.get("close"))
        if not start <= day <= end or close is None:
            continue
        if close <= 0:
            raise DataUnavailable(f"{series_code} {day} 收盘价无效：{item.get('close')}")
        key = day.isoformat()
        if key in rows:
            raise DataUnavailable(f"{series_code} {key} 记录重复")
        rows[key] = daily_row(
            series_code,
            day,
            close,
            price_unit,
            open_=numeric(item.get("open")),
            high=numeric(item.get("high")),
            low=numeric(item.get("low")),
        )
    return [rows[key] for key in sorted(rows)]


def fetch_lme_copper(
    transport: Requests, series: dict[str, Any], start: date, end: date
) -> list[dict[str, Any]]:
    rows: dict[str, dict[str, Any]] = {}
    for year in range(start.year, end.year + 1):
        response = transport.get(
            "westmetall",
            WESTMETALL_MARKET_DATA,
            {"action": "table", "field": "LME_Cu_cash", "year": str(year)},
        )
        for row in parse_westmetall_cash(
            response.text,
            series["series_code"],
            series["price_unit"],
            start,
            end,
        ):
            rows[row["trade_date"]] = row
    return [rows[key] for key in sorted(rows)]


def fetch_sina_series(
    transport: Requests, series: dict[str, Any], start: date, end: date
) -> list[dict[str, Any]]:
    response = transport.get(
        "sina",
        SINA_FOREIGN_HISTORY,
        {"symbol": series["sina_symbol"], "source": "web"},
    )
    return parse_sina_history(
        response.text,
        series["series_code"],
        series["price_unit"],
        start,
        end,
    )


def existing_span(
    database: ExchangeDatabase, series_code: str
) -> tuple[date | None, date | None]:
    with database.connect() as connection:
        row = connection.execute(
            f"""
            SELECT MIN(trade_date) AS first_day, MAX(trade_date) AS last_day
            FROM {DAILY_TABLE} WHERE series_code = ?
            """,
            (series_code,),
        ).fetchone()
    if not row or not row["first_day"]:
        return None, None
    return date.fromisoformat(row["first_day"]), date.fromisoformat(row["last_day"])


def load_series_history(
    transport: Requests, series: dict[str, Any], start: date, end: date
) -> list[dict[str, Any]]:
    if series["source"] == "westmetall":
        return fetch_lme_copper(transport, series, start, end)
    return fetch_sina_series(transport, series, start, end)


def ingest_commodities(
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
        [
            {
                "series_code": item["series_code"],
                "series_name": item["series_name"],
                "category": item["category"],
                "price_unit": item["price_unit"],
                "quote_basis": item["quote_basis"],
            }
            for item in SERIES
        ],
        ("series_code",),
    )
    keep = tuple(item["series_code"] for item in SERIES)
    placeholders = ", ".join("?" for _ in keep)
    with database.connect() as connection:
        connection.execute(
            f"DELETE FROM {DAILY_TABLE} WHERE series_code NOT IN ({placeholders})",
            keep,
        )
        connection.execute(
            f"DELETE FROM {CATALOG_TABLE} WHERE series_code NOT IN ({placeholders})",
            keep,
        )
    upserted = 0
    failed = []
    for item in SERIES:
        code = item["series_code"]
        first_day, last_day = existing_span(database, code)
        start = (
            item["start"]
            if refresh or first_day is None
            else max(item["start"], last_day - timedelta(days=10))
        )
        try:
            LOG.info("Loading %s %s from %s to %s", code, item["series_name"], start, end)
            rows = load_series_history(transport, item, start, end)
            if not rows:
                raise DataUnavailable(f"{item['series_name']}没有返回可写入的记录")
            upserted += database.upsert(
                DAILY_TABLE, rows, ("series_code", "trade_date")
            )
        except Exception as error:
            LOG.warning("%s ingest failed: %s", code, error)
            failed.append(f"{code}: {error}")
    with database.connect() as connection:
        count = connection.execute(
            f"SELECT COUNT(*) AS n FROM {DAILY_TABLE}"
        ).fetchone()["n"]
        span = connection.execute(
            f"SELECT MIN(trade_date) AS first_day, MAX(trade_date) AS last_day FROM {DAILY_TABLE}"
        ).fetchone()
    if count == 0:
        raise DataUnavailable("铜和原油没有可写入的记录")
    if failed:
        raise DataUnavailable("部分铜或原油入库失败：" + "；".join(failed))
    return {
        "dataset": "commodities",
        "table": DAILY_TABLE,
        "database": str(database.path),
        "start": span["first_day"],
        "end": span["last_day"],
        "rows": count,
        "upserted": upserted,
    }
