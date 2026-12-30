"""Shanghai, Shenzhen and Beijing A-share daily turnover and circulating-cap ingestion."""

from __future__ import annotations

import json
import logging
import time
from datetime import date, datetime, timedelta
from typing import Any

from ..models import DataUnavailable, compact
from ..providers import Requests, numeric
from .a_share_turnover import (
    BSE_REFERER,
    BSE_SOURCE,
    BSE_START,
    DAY_FETCH_ATTEMPTS,
    SSE_HIS_SQL,
    SSE_NEW_SQL,
    SSE_NEW_START,
    SSE_REFERER,
    SSE_SOURCE,
    START,
    SZSE_REFERER,
    SZSE_SOURCE,
    fetch_trade_dates,
)
from .database import ExchangeDatabase

LOG = logging.getLogger(__name__)
TABLE = "a_share_market_daily"
LEGACY_TURNOVER_TABLE = "a_share_turnover_daily"
LEGACY_FLOAT_CAP_TABLE = "a_share_float_cap_daily"
EM_START = date(2017, 1, 3)
YUAN_PER_YI = 100_000_000
YUAN_PER_WAN = 10_000
EASTMONEY_SOURCE = "https://datacenter-web.eastmoney.com/api/data/v1/get"
EASTMONEY_HEADERS = {"Referer": "https://data.eastmoney.com/gzfx/"}
EASTMONEY_PAGE_SIZE = 500
EASTMONEY_CODES = ("000001", "000688", "899050")
COLUMNS = (
    ("trade_date", "TEXT NOT NULL PRIMARY KEY", "交易日期"),
    ("shanghai_amount", "REAL", "上海A股成交金额，主板A加科创板，单位元"),
    ("shenzhen_amount", "REAL", "深圳A股成交金额，主板A、中小板和创业板合计，单位元"),
    ("beijing_amount", "REAL", "北京A股成交金额，北交所上市股票，单位元；开市前为空"),
    ("total_amount", "REAL", "沪深京A股成交金额合计，单位元"),
    ("shanghai_float_cap", "REAL", "上海A股流通市值，主板A加科创板，单位元"),
    ("shenzhen_float_cap", "REAL", "深圳A股流通市值，主板A、中小板和创业板合计，单位元"),
    ("beijing_float_cap", "REAL", "北京A股流通市值，北交所上市股票，单位元；开市前为空"),
    ("total_float_cap", "REAL", "沪深京A股流通市值合计，单位元"),
)
COLUMN_NAMES = tuple(name for name, _declaration, _comment in COLUMNS)


def empty_row(day: date) -> dict[str, Any]:
    row = {name: None for name in COLUMN_NAMES}
    row["trade_date"] = day.isoformat()
    return row


def yi_to_yuan(value: object) -> float | None:
    amount = numeric(str(value).replace(",", "") if value is not None else None)
    if amount is None or amount < 0:
        return None
    return round(amount * YUAN_PER_YI, 2)


def wan_to_yuan(value: object) -> float | None:
    amount = numeric(value)
    if amount is None or amount < 0:
        return None
    return round(amount * YUAN_PER_WAN, 2)


def merge_row(base: dict[str, Any], update: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in update.items():
        if key == "trade_date" or value is None:
            continue
        merged[key] = value
    return merged


def stored_row(row: dict[str, Any], day: date) -> dict[str, Any]:
    filled = empty_row(day)
    for name in COLUMN_NAMES:
        if name != "trade_date":
            filled[name] = row.get(name)
    if day < BSE_START:
        filled["beijing_amount"] = None
        filled["beijing_float_cap"] = None
    amounts = [
        filled.get("shanghai_amount"),
        filled.get("shenzhen_amount"),
        filled.get("beijing_amount") or 0.0,
    ]
    if amounts[0] is not None and amounts[1] is not None:
        filled["total_amount"] = round(sum(amounts), 2)
    float_caps = [
        filled.get("shanghai_float_cap"),
        filled.get("shenzhen_float_cap"),
        filled.get("beijing_float_cap") or 0.0,
    ]
    if float_caps[0] is not None and float_caps[1] is not None:
        filled["total_float_cap"] = round(sum(float_caps), 2)
    return filled


def parse_eastmoney_row(payload: dict[str, Any], day: date) -> dict[str, Any]:
    code = str(payload.get("TRADE_MARKET_CODE") or "")
    trade_date = str(payload.get("TRADE_DATE") or "")[:10]
    if trade_date and trade_date != day.isoformat():
        raise DataUnavailable(f"{day} 东方财富市场估值日期不一致：{trade_date}")
    cap = wan_to_yuan(payload.get("FREE_MARKET_CAP"))
    if cap is None:
        return {}
    if code in {"000001", "000688"}:
        return {"shanghai_float_cap": cap}
    if code == "899050":
        return {"beijing_float_cap": cap}
    return {}


def parse_sse_new(payload: dict[str, Any], day: date) -> dict[str, Any]:
    result = payload.get("result")
    if not isinstance(result, list) or not result:
        raise DataUnavailable(f"{day} 上交所成交概况为空")
    amounts: dict[str, float] = {}
    caps: dict[str, float] = {}
    for item in result:
        code = str(item.get("PRODUCT_CODE") or "")
        trade_date = str(item.get("TRADE_DATE") or "")
        if trade_date and trade_date != compact(day):
            raise DataUnavailable(f"{day} 上交所成交概况日期不一致：{trade_date}")
        if code not in {"01", "03"}:
            continue
        amount = yi_to_yuan(item.get("TRADE_AMT"))
        cap = yi_to_yuan(item.get("NEGO_VALUE"))
        if amount is not None:
            amounts[code] = amount
        if cap is not None:
            caps[code] = cap
    if "01" not in caps:
        raise DataUnavailable(f"{day} 上交所主板A流通市值缺失")
    row: dict[str, Any] = {
        "shanghai_float_cap": round(caps["01"] + caps.get("03", 0.0), 2)
    }
    if "01" in amounts:
        row["shanghai_amount"] = round(amounts["01"] + amounts.get("03", 0.0), 2)
    return row


def parse_sse_history(payload: dict[str, Any], day: date) -> dict[str, Any]:
    result = payload.get("result")
    if not isinstance(result, list) or not result:
        raise DataUnavailable(f"{day} 上交所历史成交概况为空")
    amounts: dict[str, float] = {}
    caps: dict[str, float] = {}
    for item in result:
        product = str(item.get("PRODUCT_TYPE") or "")
        cal_date = str(item.get("CAL_DATE") or "")[:10]
        if cal_date and cal_date != day.isoformat():
            raise DataUnavailable(f"{day} 上交所历史成交概况日期不一致：{cal_date}")
        if product not in {"1", "48"}:
            continue
        amount = yi_to_yuan(item.get("TX_AMOUNT_FULL") or item.get("TX_AMOUNT"))
        cap = yi_to_yuan(
            item.get("NEGOTIABLE_VALUE_FULL") or item.get("NEGOTIABLE_VALUE")
        )
        if amount is not None:
            amounts[product] = amount
        if cap is not None:
            caps[product] = cap
    if "1" not in caps:
        raise DataUnavailable(f"{day} 上交所主板A流通市值缺失")
    row: dict[str, Any] = {
        "shanghai_float_cap": round(caps["1"] + caps.get("48", 0.0), 2)
    }
    if "1" in amounts:
        row["shanghai_amount"] = round(amounts["1"] + amounts.get("48", 0.0), 2)
    return row


def parse_szse(payload: object, day: date) -> dict[str, Any]:
    if not isinstance(payload, list) or not payload:
        raise DataUnavailable(f"{day} 深交所证券类别统计为空")
    rows = payload[0].get("data") if isinstance(payload[0], dict) else None
    if not isinstance(rows, list) or not rows:
        raise DataUnavailable(f"{day} 深交所证券类别统计为空")
    amount = 0.0
    cap = 0.0
    seen = set()
    for item in rows:
        name = str(item.get("lbmc") or "").replace("&nbsp;", "").strip()
        if name not in {"主板A股", "中小板", "创业板", "创业板A股"}:
            continue
        board_amount = yi_to_yuan(item.get("cjje"))
        board_cap = yi_to_yuan(item.get("ltsz"))
        if board_amount is None or board_cap is None:
            raise DataUnavailable(f"{day} 深交所{name}成交金额或流通市值缺失")
        amount += board_amount
        cap += board_cap
        seen.add(name)
    if "主板A股" not in seen or not seen.intersection({"创业板", "创业板A股"}):
        raise DataUnavailable(f"{day} 深交所A股流通市值缺失")
    return {
        "shenzhen_amount": round(amount, 2),
        "shenzhen_float_cap": round(cap, 2),
    }


def parse_bse(text: str, day: date) -> dict[str, Any]:
    raw = text.strip()
    if raw.startswith("null(") and raw.endswith(")"):
        raw = raw[5:-1]
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as error:
        raise DataUnavailable(f"{day} 北交所市场统计无法解析") from error
    if not isinstance(payload, list) or not payload:
        raise DataUnavailable(f"{day} 北交所市场统计为空")
    listed = None
    summary = None
    for item in payload:
        kind = str(item.get("xxzrlx") or "")
        trade_date = str(item.get("rq") or "")
        if trade_date and trade_date != compact(day):
            raise DataUnavailable(f"{day} 北交所市场统计日期不一致：{trade_date}")
        if kind == "B":
            listed = item
        elif kind == "2":
            summary = item
    source = summary or listed
    if source is None:
        raise DataUnavailable(f"{day} 北交所上市股票统计缺失")
    amount = numeric((listed or source).get("hqcjje"))
    float_cap = numeric(source.get("ltsz"))
    if float_cap is None and listed is not None:
        float_cap = numeric(listed.get("ltsz"))
    if amount is None or amount < 0 or float_cap is None or float_cap < 0:
        raise DataUnavailable(f"{day} 北交所上市股票成交金额或流通市值缺失")
    return {
        "beijing_amount": round(amount, 2),
        "beijing_float_cap": round(float_cap, 2),
    }


def fetch_eastmoney_history(
    transport: Requests, start: date, end: date
) -> dict[date, dict[str, Any]]:
    if end < EM_START:
        return {}
    begin = max(start, EM_START)
    history: dict[date, dict[str, Any]] = {}
    for code in EASTMONEY_CODES:
        page, pages = 1, 1
        while page <= pages:
            response = transport.get(
                "eastmoney",
                EASTMONEY_SOURCE,
                {
                    "reportName": "RPT_VALUEMARKET",
                    "columns": "ALL",
                    "filter": (
                        f'(TRADE_MARKET_CODE="{code}")'
                        f"(TRADE_DATE>='{begin.isoformat()}')"
                        f"(TRADE_DATE<='{end.isoformat()}')"
                    ),
                    "sortColumns": "TRADE_DATE",
                    "sortTypes": "1",
                    "pageNumber": str(page),
                    "pageSize": str(EASTMONEY_PAGE_SIZE),
                    "source": "WEB",
                    "client": "WEB",
                },
                EASTMONEY_HEADERS,
            )
            try:
                payload = response.json()
                result = payload["result"]
                rows = result["data"] or []
                pages = int(result["pages"])
            except (ValueError, TypeError, KeyError) as error:
                raise DataUnavailable(f"东方财富市场估值无法解析：{error}") from error
            if not payload.get("success"):
                raise DataUnavailable(f"东方财富市场估值返回失败：{payload.get('message')}")
            for item in rows:
                day = date.fromisoformat(str(item.get("TRADE_DATE") or "")[:10])
                if not begin <= day <= end:
                    continue
                update = parse_eastmoney_row(item, day)
                current = history.get(day, empty_row(day))
                if (
                    code == "000688"
                    and current.get("shanghai_float_cap") is not None
                    and update.get("shanghai_float_cap") is not None
                ):
                    update["shanghai_float_cap"] = round(
                        current["shanghai_float_cap"] + update["shanghai_float_cap"], 2
                    )
                history[day] = merge_row(current, update)
            page += 1
        LOG.info("Loaded Eastmoney market valuation %s %s to %s", code, begin, end)
    return history


def fetch_sse(transport: Requests, day: date) -> dict[str, Any]:
    errors = []
    attempts = (("new", SSE_NEW_SQL, True), ("history", SSE_HIS_SQL, False))
    if day < SSE_NEW_START:
        attempts = (("history", SSE_HIS_SQL, False),)
    for _name, sql_id, is_new in attempts:
        try:
            if is_new:
                response = transport.get(
                    "sse",
                    SSE_SOURCE,
                    {
                        "sqlId": sql_id,
                        "PRODUCT_CODE": "01,02,03,11,17",
                        "type": "inParams",
                        "SEARCH_DATE": day.isoformat(),
                    },
                    SSE_REFERER,
                )
                return parse_sse_new(response.json(), day)
            response = transport.get(
                "sse",
                SSE_SOURCE,
                {"sqlId": sql_id, "searchDate": day.isoformat(), "stockType": "90"},
                SSE_REFERER,
            )
            return parse_sse_history(response.json(), day)
        except (DataUnavailable, ValueError, TypeError, KeyError) as error:
            errors.append(str(error))
    raise DataUnavailable("；".join(errors))


def fetch_szse(transport: Requests, day: date) -> dict[str, Any]:
    response = transport.get(
        "szse",
        SZSE_SOURCE,
        {
            "SHOWTYPE": "JSON",
            "CATALOGID": "1803_sczm",
            "TABKEY": "tab1",
            "txtQueryDate": day.isoformat(),
        },
        SZSE_REFERER,
    )
    try:
        payload = response.json()
    except ValueError as error:
        raise DataUnavailable(f"{day} 深交所证券类别统计无法解析") from error
    return parse_szse(payload, day)


def fetch_bse(transport: Requests, day: date) -> dict[str, Any]:
    response = transport.get("bse", BSE_SOURCE, {"HQJSRQ": compact(day)}, BSE_REFERER)
    return parse_bse(response.text, day)


def needs_sse(row: dict[str, Any], day: date) -> bool:
    return day < EM_START or row.get("shanghai_float_cap") is None


def needs_szse(row: dict[str, Any]) -> bool:
    return row.get("shenzhen_float_cap") is None or row.get("shenzhen_amount") is None


def needs_bse(row: dict[str, Any], day: date) -> bool:
    return day >= BSE_START and (
        row.get("beijing_float_cap") is None or row.get("beijing_amount") is None
    )


def fetch_official_day(
    transport: Requests, day: date, row: dict[str, Any], refresh_recent: bool = False
) -> dict[str, Any]:
    last_error: DataUnavailable | None = None
    for attempt in range(1, DAY_FETCH_ATTEMPTS + 1):
        try:
            update: dict[str, Any] = {}
            if refresh_recent or needs_sse(row, day):
                update = merge_row(update, fetch_sse(transport, day))
            if refresh_recent or needs_szse(row):
                update = merge_row(update, fetch_szse(transport, day))
            if day >= BSE_START and (refresh_recent or needs_bse(row, day)):
                update = merge_row(update, fetch_bse(transport, day))
            return update
        except DataUnavailable as error:
            last_error = error
            if attempt == DAY_FETCH_ATTEMPTS:
                break
            LOG.warning(
                "A-share market %s attempt %s/%s failed: %s",
                day,
                attempt,
                DAY_FETCH_ATTEMPTS,
                error,
            )
            time.sleep(attempt)
    raise DataUnavailable(str(last_error))


def table_exists(database: ExchangeDatabase, table: str) -> bool:
    with database.connect() as connection:
        row = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (table,),
        ).fetchone()
    return row is not None


def load_table_dates(database: ExchangeDatabase) -> set[date]:
    if not table_exists(database, TABLE):
        return set()
    with database.connect() as connection:
        rows = connection.execute(f"SELECT trade_date FROM {TABLE}").fetchall()
    return {date.fromisoformat(item["trade_date"]) for item in rows}


def load_saved_rows(database: ExchangeDatabase) -> dict[date, dict[str, Any]]:
    saved: dict[date, dict[str, Any]] = {}
    if table_exists(database, TABLE):
        with database.connect() as connection:
            rows = connection.execute(f"SELECT * FROM {TABLE}").fetchall()
        for item in rows:
            day = date.fromisoformat(item["trade_date"])
            current = empty_row(day)
            for name in COLUMN_NAMES:
                if name in item.keys():
                    current[name] = item[name]
            saved[day] = current
    if table_exists(database, LEGACY_TURNOVER_TABLE):
        with database.connect() as connection:
            rows = connection.execute(
                f"SELECT * FROM {LEGACY_TURNOVER_TABLE}"
            ).fetchall()
        for item in rows:
            day = date.fromisoformat(item["trade_date"])
            current = saved.get(day, empty_row(day))
            saved[day] = merge_row(
                current,
                {
                    "shanghai_amount": item["shanghai_amount"],
                    "shenzhen_amount": item["shenzhen_amount"],
                    "beijing_amount": item["beijing_amount"],
                    "total_amount": item["total_amount"],
                },
            )
    if table_exists(database, LEGACY_FLOAT_CAP_TABLE):
        with database.connect() as connection:
            rows = connection.execute(
                f"SELECT * FROM {LEGACY_FLOAT_CAP_TABLE}"
            ).fetchall()
        for item in rows:
            day = date.fromisoformat(item["trade_date"])
            current = saved.get(day, empty_row(day))
            saved[day] = merge_row(
                current,
                {
                    "shanghai_float_cap": item["shanghai_float_cap"],
                    "shenzhen_float_cap": item["shenzhen_float_cap"],
                    "beijing_float_cap": item["beijing_float_cap"],
                    "total_float_cap": item["total_float_cap"],
                },
            )
    return saved


def drop_legacy_tables(database: ExchangeDatabase) -> None:
    with database.connect() as connection:
        for table in (LEGACY_TURNOVER_TABLE, LEGACY_FLOAT_CAP_TABLE):
            connection.execute(f"DROP TABLE IF EXISTS {table}")
            connection.execute(
                "DELETE FROM schema_column_comment WHERE table_name = ?",
                (table,),
            )


def row_complete(row: dict[str, Any], day: date) -> bool:
    required = (
        "shanghai_amount",
        "shenzhen_amount",
        "total_amount",
        "shanghai_float_cap",
        "shenzhen_float_cap",
        "total_float_cap",
    )
    if any(row.get(name) is None for name in required):
        return False
    if day >= BSE_START and (
        row.get("beijing_amount") is None or row.get("beijing_float_cap") is None
    ):
        return False
    return True


def ingest_a_share_market(
    database: ExchangeDatabase,
    transport: Requests,
    end: date,
    refresh: bool = False,
    now: datetime | None = None,
    since: date | None = None,
) -> dict[str, Any]:
    if end < START:
        raise DataUnavailable("结束日期早于 2010-03-31")
    database.ensure_table(TABLE, COLUMNS)
    saved = {} if refresh else load_saved_rows(database)
    stored_days = set() if refresh else load_table_dates(database)
    calendar_start = START if since is None else max(START, since)
    sessions = [
        day
        for day in fetch_trade_dates(transport, calendar_start, end)
        if calendar_start <= day <= end
    ]
    start = calendar_start
    if not refresh and sessions:
        missing = [
            day
            for day in sessions
            if day not in stored_days
            or day not in saved
            or not row_complete(saved[day], day)
        ]
        recent_start = sessions[-1] - timedelta(days=10)
        if since is not None:
            recent_start = max(recent_start, since)
        start = (
            min(missing[0], recent_start)
            if missing
            else max(calendar_start, recent_start)
        )
        sessions = [day for day in sessions if day >= start]
    eastmoney = fetch_eastmoney_history(transport, start, end)
    upserted = 0
    pending: list[dict[str, Any]] = []
    failed_days: list[date] = []

    def fill_day(day: date, recent: bool) -> dict[str, Any] | None:
        row = merge_row(empty_row(day), saved.get(day, {}))
        row = merge_row(row, eastmoney.get(day, {}))
        filled = stored_row(row, day)
        if recent or not row_complete(filled, day):
            row = merge_row(
                row, fetch_official_day(transport, day, filled, refresh_recent=recent)
            )
        stored = stored_row(row, day)
        saved[day] = stored
        return stored

    for index, day in enumerate(sessions, start=1):
        if index == 1 or index == len(sessions) or index % 50 == 0:
            LOG.info("Loading A-share market %s (%s/%s)", day, index, len(sessions))
        recent = day >= sessions[-1] - timedelta(days=10)
        try:
            stored = fill_day(day, recent)
        except DataUnavailable as error:
            if day == sessions[-1]:
                LOG.warning("Latest A-share market %s unavailable: %s", day, error)
                latest = stored_row(
                    merge_row(
                        merge_row(empty_row(day), saved.get(day, {})),
                        eastmoney.get(day, {}),
                    ),
                    day,
                )
                if latest.get("total_amount") is not None:
                    pending.append(latest)
                break
            LOG.warning("A-share market %s skipped after retries: %s", day, error)
            failed_days.append(day)
            continue
        pending.append(stored)
        if len(pending) >= 20:
            upserted += database.upsert(TABLE, pending, ("trade_date",))
            pending = []
    if pending:
        upserted += database.upsert(TABLE, pending, ("trade_date",))
        pending = []
    still_failed: list[date] = []
    for day in failed_days:
        recent = day >= sessions[-1] - timedelta(days=10)
        try:
            stored = fill_day(day, recent)
        except DataUnavailable as error:
            LOG.warning("A-share market %s retry failed: %s", day, error)
            still_failed.append(day)
            continue
        pending.append(stored)
    if pending:
        upserted += database.upsert(TABLE, pending, ("trade_date",))
    if still_failed:
        raise DataUnavailable(
            f"{still_failed[0]} 沪深京A股市场概况入库失败，未完成 {len(still_failed)} 个交易日"
        )
    with database.connect() as connection:
        span = connection.execute(
            f"SELECT MIN(trade_date) AS first_day, MAX(trade_date) AS last_day, COUNT(*) AS n FROM {TABLE}"
        ).fetchone()
    if not span or not span["first_day"]:
        raise DataUnavailable("沪深京A股市场概况没有可写入的记录")
    legacy_rows = 0
    if table_exists(database, LEGACY_TURNOVER_TABLE):
        with database.connect() as connection:
            legacy_rows = connection.execute(
                f"SELECT COUNT(*) AS n FROM {LEGACY_TURNOVER_TABLE}"
            ).fetchone()["n"]
    if span["n"] >= legacy_rows:
        drop_legacy_tables(database)
    return {
        "dataset": "a-share-market",
        "table": TABLE,
        "database": str(database.path),
        "start": span["first_day"],
        "end": span["last_day"],
        "rows": span["n"],
        "upserted": upserted,
    }


def ingest_a_share_turnover(
    database: ExchangeDatabase,
    transport: Requests,
    end: date,
    refresh: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    result = ingest_a_share_market(database, transport, end, refresh, now)
    result["dataset"] = "a-share-turnover"
    return result


def ingest_a_share_float_cap(
    database: ExchangeDatabase,
    transport: Requests,
    end: date,
    refresh: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    result = ingest_a_share_market(database, transport, end, refresh, now)
    result["dataset"] = "a-share-float-cap"
    return result
