"""Shanghai Stock Exchange daily margin summary ingestion."""

import json
import logging
from datetime import date, datetime, timedelta
from typing import Any

from ..models import DataUnavailable, compact
from ..providers import Requests, numeric
from .database import ExchangeDatabase

LOG = logging.getLogger(__name__)
TABLE = "sse_margin_summary"
START = date(2010, 3, 31)
PAGE_SIZE = 2000
WINDOW_YEARS = 3
SOURCE = "https://query.sse.com.cn/commonSoaQuery.do"
FALLBACK_SOURCE = "https://query.sse.com.cn/marketdata/tradedata/queryMargin.do"
REFERER = {"Referer": "https://www.sse.com.cn/market/othersdata/margin/sum/"}
COLUMNS = (
    ("trade_date", "TEXT NOT NULL PRIMARY KEY", "信用交易日期"),
    ("financing_balance", "REAL NOT NULL", "融资余额，单位元"),
    ("financing_buy", "REAL NOT NULL", "融资买入额，单位元"),
    ("financing_repay", "REAL", "融资偿还额，单位元"),
    ("lending_volume", "REAL", "融券余量，按交易所公布口径"),
    ("lending_balance", "REAL NOT NULL", "融券余量金额，单位元"),
    ("lending_sell", "REAL", "融券卖出量，按交易所公布口径"),
    ("margin_balance", "REAL NOT NULL", "融资融券余额，单位元"),
)


def add_years(day: date, years: int) -> date:
    try:
        return day.replace(year=day.year + years)
    except ValueError:
        return day.replace(year=day.year + years, day=28)


def date_windows(start: date, end: date, years: int = WINDOW_YEARS) -> list[tuple[date, date]]:
    windows = []
    cursor = start
    while cursor <= end:
        stop = min(end, add_years(cursor, years) - timedelta(days=1))
        windows.append((cursor, stop))
        cursor = stop + timedelta(days=1)
    return windows


def parse_payload(text: str) -> dict[str, Any]:
    raw = text.strip()
    if raw and raw[0] not in "{[":
        start, end = raw.find("("), raw.rfind(")")
        if start < 0 or end <= start:
            raise DataUnavailable("上交所融资融券返回内容不是 JSON")
        raw = raw[start + 1 : end]
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as error:
        raise DataUnavailable("上交所融资融券返回内容无法解析") from error
    if not isinstance(payload, dict):
        raise DataUnavailable("上交所融资融券返回结构无效")
    return payload


def parse_trade_date(value: object) -> date:
    text = str(value or "").strip()
    if len(text) == 8 and text.isdigit():
        return date(int(text[:4]), int(text[4:6]), int(text[6:]))
    return date.fromisoformat(text[:10])


def parse_row(row: dict[str, Any], start: date, end: date) -> dict[str, Any]:
    try:
        day = parse_trade_date(row.get("opDate"))
    except ValueError as error:
        raise DataUnavailable(f"上交所融资融券日期无效：{row.get('opDate')}") from error
    financing = numeric(row.get("rzye"))
    lending = numeric(row.get("rqylje"))
    total = numeric(row.get("rzrqjyzl"))
    buy = numeric(row.get("rzmre"))
    if (
        not start <= day <= end
        or financing is None
        or financing < 0
        or lending is None
        or lending < 0
        or total is None
        or buy is None
        or buy < 0
        or abs(financing + lending - total) > 1
    ):
        raise DataUnavailable(f"{day} 上交所融资融券汇总字段无效或不一致")
    return {
        "trade_date": day.isoformat(),
        "financing_balance": financing,
        "financing_buy": buy,
        "financing_repay": numeric(row.get("rzche")),
        "lending_volume": numeric(row.get("rqyl")),
        "lending_balance": lending,
        "lending_sell": numeric(row.get("rqmcl")),
        "margin_balance": total,
    }


def fetch_page(
    transport: Requests, url: str, start: date, end: date, page: int, extra: dict[str, str]
) -> dict[str, Any]:
    params = {
        "isPagination": "true",
        "pageHelp.pageSize": str(PAGE_SIZE),
        "pageHelp.pageNo": str(page),
        "pageHelp.beginPage": str(page),
        "pageHelp.cacheSize": "1",
        "pageHelp.endPage": str(page),
        "beginDate": compact(start),
        "endDate": compact(end),
        **extra,
    }
    response = transport.get("sse", url, params, REFERER)
    return parse_payload(response.text)


def fetch_window(
    transport: Requests, start: date, end: date
) -> list[dict[str, Any]]:
    errors = []
    for url, extra in (
        (SOURCE, {"sqlId": "RZRQ_HZ_INFO"}),
        (FALLBACK_SOURCE, {"tabType": "", "stockCode": ""}),
    ):
        try:
            return fetch_window_from(transport, url, extra, start, end)
        except DataUnavailable as error:
            LOG.warning("SSE margin window %s to %s failed on %s: %s", start, end, url, error)
            errors.append(str(error))
    raise DataUnavailable("；".join(errors))


def fetch_window_from(
    transport: Requests,
    url: str,
    extra: dict[str, str],
    start: date,
    end: date,
) -> list[dict[str, Any]]:
    rows: dict[str, dict[str, Any]] = {}
    page, pages, expected = 1, 1, None
    while page <= pages:
        payload = fetch_page(transport, url, start, end, page, extra)
        result = payload.get("result")
        if result is None:
            result = (payload.get("pageHelp") or {}).get("data")
        if not isinstance(result, list):
            raise DataUnavailable("上交所融资融券未返回列表")
        page_help = payload.get("pageHelp") or {}
        if expected is None:
            expected = int(page_help.get("total") or 0)
            pages = int(page_help.get("pageCount") or 1)
            if expected < 0 or pages < 1:
                raise DataUnavailable("上交所融资融券分页信息无效")
            if expected == 0:
                return []
        elif int(page_help.get("total") or 0) != expected:
            raise DataUnavailable("上交所融资融券分页期间总数发生变化，请重试")
        if not result:
            raise DataUnavailable(f"上交所融资融券第 {page} 页为空")
        for item in result:
            parsed = parse_row(item, start, end)
            if parsed["trade_date"] in rows:
                raise DataUnavailable(f"{parsed['trade_date']} 上交所融资融券记录重复")
            rows[parsed["trade_date"]] = parsed
        page += 1
    if expected is not None and len(rows) != expected:
        raise DataUnavailable(
            f"上交所融资融券 {start} 至 {end} 分页不完整：{len(rows)}/{expected}"
        )
    return [rows[key] for key in sorted(rows)]


def existing_span(database: ExchangeDatabase) -> tuple[date | None, date | None]:
    with database.connect() as connection:
        row = connection.execute(
            f"SELECT MIN(trade_date) AS first_day, MAX(trade_date) AS last_day FROM {TABLE}"
        ).fetchone()
    if not row or not row["first_day"]:
        return None, None
    return date.fromisoformat(row["first_day"]), date.fromisoformat(row["last_day"])


def ingest_sse_margin(
    database: ExchangeDatabase,
    transport: Requests,
    end: date,
    refresh: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    if end < START:
        raise DataUnavailable("结束日期早于上交所融资融券开闸日 2010-03-31")
    database.ensure_table(TABLE, COLUMNS)
    first_day, last_day = existing_span(database)
    start = START if refresh or first_day is None else max(START, last_day - timedelta(days=10))
    upserted = 0
    for window_start, window_end in date_windows(start, end):
        LOG.info("Loading SSE margin summary %s to %s", window_start, window_end)
        rows = fetch_window(transport, window_start, window_end)
        upserted += database.upsert(TABLE, rows, ("trade_date",))
    first_day, last_day = existing_span(database)
    if first_day is None:
        raise DataUnavailable("上交所融资融券汇总没有可写入的记录")
    with database.connect() as connection:
        count = connection.execute(f"SELECT COUNT(*) AS n FROM {TABLE}").fetchone()["n"]
    return {
        "dataset": "sse-margin",
        "table": TABLE,
        "database": str(database.path),
        "start": first_day.isoformat(),
        "end": last_day.isoformat(),
        "rows": count,
        "upserted": upserted,
    }
