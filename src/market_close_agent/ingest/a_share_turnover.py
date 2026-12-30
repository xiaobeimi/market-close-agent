"""Shanghai, Shenzhen and Beijing A-share daily turnover ingestion."""

import json
import logging
import time
from datetime import date, datetime, timedelta
from typing import Any

import akshare as ak

from ..models import DataUnavailable, compact
from ..providers import Requests, numeric
from .database import ExchangeDatabase

LOG = logging.getLogger(__name__)
TABLE = "a_share_turnover_daily"
START = date(2010, 3, 31)
SSE_NEW_START = date(2021, 12, 27)
BSE_START = date(2021, 11, 15)
YUAN_PER_YI = 100_000_000
DAY_FETCH_ATTEMPTS = 3
SSE_SOURCE = "https://query.sse.com.cn/commonQuery.do"
SSE_NEW_SQL = "COMMON_SSE_SJ_GPSJ_CJGK_MRGK_C"
SSE_HIS_SQL = "COMMON_SSE_SJ_GPSJ_CJGK_DAYCJGK_C"
SSE_REFERER = {"Referer": "https://www.sse.com.cn/market/stockdata/overview/day/"}
SZSE_SOURCE = "https://www.szse.cn/api/report/ShowReport/data"
SZSE_REFERER = {"Referer": "https://www.szse.cn/market/overview/"}
BSE_SOURCE = "https://www.bse.cn/marketStatController/dailyReport.do"
BSE_REFERER = {"Referer": "https://www.bse.cn/static/statisticdata.html"}
COLUMNS = (
    ("trade_date", "TEXT NOT NULL PRIMARY KEY", "交易日期"),
    ("shanghai_amount", "REAL NOT NULL", "上海A股成交金额，主板A加科创板，单位元"),
    ("shenzhen_amount", "REAL NOT NULL", "深圳A股成交金额，股票合计减主板B股，单位元"),
    ("beijing_amount", "REAL", "北京A股成交金额，北交所上市股票，单位元；开市前为空"),
    ("total_amount", "REAL NOT NULL", "沪深京A股成交金额合计，单位元"),
)


def yi_to_yuan(value: object, label: str) -> float:
    amount = numeric(str(value).replace(",", "") if value is not None else None)
    if amount is None or amount < 0:
        raise DataUnavailable(f"{label}成交金额无效：{value}")
    return round(amount * YUAN_PER_YI, 2)


def parse_sse_new(payload: dict[str, Any], day: date) -> float:
    result = payload.get("result")
    if not isinstance(result, list) or not result:
        raise DataUnavailable(f"{day} 上交所成交概况为空")
    amounts: dict[str, float] = {}
    for row in result:
        code = str(row.get("PRODUCT_CODE") or "")
        trade_date = str(row.get("TRADE_DATE") or "")
        if trade_date and trade_date != compact(day):
            raise DataUnavailable(f"{day} 上交所成交概况日期不一致：{trade_date}")
        if code in {"01", "03"}:
            amounts[code] = yi_to_yuan(row.get("TRADE_AMT"), f"{day} 上交所{code}")
    if "01" not in amounts:
        raise DataUnavailable(f"{day} 上交所主板A成交金额缺失")
    return round(amounts["01"] + amounts.get("03", 0.0), 2)


def parse_sse_history(payload: dict[str, Any], day: date) -> float:
    result = payload.get("result")
    if not isinstance(result, list) or not result:
        raise DataUnavailable(f"{day} 上交所历史成交概况为空")
    amounts: dict[str, float] = {}
    for row in result:
        product = str(row.get("PRODUCT_TYPE") or "")
        cal_date = str(row.get("CAL_DATE") or "")[:10]
        if cal_date and cal_date != day.isoformat():
            raise DataUnavailable(f"{day} 上交所历史成交概况日期不一致：{cal_date}")
        if product in {"1", "48"}:
            amounts[product] = yi_to_yuan(
                row.get("TX_AMOUNT_FULL") or row.get("TX_AMOUNT"),
                f"{day} 上交所{product}",
            )
    if "1" not in amounts:
        raise DataUnavailable(f"{day} 上交所主板A成交金额缺失")
    return round(amounts["1"] + amounts.get("48", 0.0), 2)


def parse_szse(payload: object, day: date) -> float:
    if not isinstance(payload, list) or not payload:
        raise DataUnavailable(f"{day} 深交所证券类别统计为空")
    rows = payload[0].get("data") if isinstance(payload[0], dict) else None
    if not isinstance(rows, list) or not rows:
        raise DataUnavailable(f"{day} 深交所证券类别统计为空")
    stock = None
    b_share = None
    for row in rows:
        name = str(row.get("lbmc") or "").replace("&nbsp;", "").strip()
        if name == "股票":
            stock = yi_to_yuan(row.get("cjje"), f"{day} 深交所股票")
        elif name == "主板B股":
            b_share = yi_to_yuan(row.get("cjje"), f"{day} 深交所主板B股")
    if stock is None or b_share is None:
        raise DataUnavailable(f"{day} 深交所股票或主板B股成交金额缺失")
    amount = round(stock - b_share, 2)
    if amount < 0:
        raise DataUnavailable(f"{day} 深交所A股成交金额无效")
    return amount


def parse_bse(text: str, day: date) -> float:
    raw = text.strip()
    if raw.startswith("null(") and raw.endswith(")"):
        raw = raw[5:-1]
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as error:
        raise DataUnavailable(f"{day} 北交所市场统计无法解析") from error
    if not isinstance(payload, list) or not payload:
        raise DataUnavailable(f"{day} 北交所市场统计为空")
    for row in payload:
        if str(row.get("xxzrlx") or "") not in {"B", "2"}:
            continue
        trade_date = str(row.get("rq") or "")
        if trade_date and trade_date != compact(day):
            raise DataUnavailable(f"{day} 北交所市场统计日期不一致：{trade_date}")
        amount = numeric(row.get("hqcjje"))
        if amount is None or amount < 0:
            raise DataUnavailable(f"{day} 北交所成交金额无效")
        return round(amount, 2)
    raise DataUnavailable(f"{day} 北交所上市股票成交金额缺失")


def fetch_sse_amount(transport: Requests, day: date) -> float:
    errors = []
    attempts = (
        ("new", SSE_NEW_SQL, True),
        ("history", SSE_HIS_SQL, False),
    )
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


def fetch_szse_amount(transport: Requests, day: date) -> float:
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


def fetch_beijing_amount(transport: Requests, day: date) -> float | None:
    if day < BSE_START:
        return None
    response = transport.get(
        "bse",
        BSE_SOURCE,
        {"HQJSRQ": compact(day)},
        BSE_REFERER,
    )
    return parse_bse(response.text, day)


def fetch_trade_dates(transport: Requests, start: date, end: date) -> list[date]:
    frame = transport.call("sina", ak.calendar_trade_date_hist_sina)
    try:
        dates = sorted({value for value in frame["trade_date"]})
    except (KeyError, AttributeError, TypeError) as error:
        raise DataUnavailable(f"新浪交易日历结构无效：{error}") from error
    sessions = []
    for value in dates:
        day = value if isinstance(value, date) else date.fromisoformat(str(value)[:10])
        if start <= day <= end:
            sessions.append(day)
    if not sessions:
        raise DataUnavailable(f"交易日历未覆盖 {start} 至 {end}")
    return sessions


def fetch_day_amounts(
    transport: Requests, day: date
) -> tuple[float, float, float | None]:
    last_error: DataUnavailable | None = None
    for attempt in range(1, DAY_FETCH_ATTEMPTS + 1):
        try:
            return (
                fetch_sse_amount(transport, day),
                fetch_szse_amount(transport, day),
                fetch_beijing_amount(transport, day),
            )
        except DataUnavailable as error:
            last_error = error
            if attempt == DAY_FETCH_ATTEMPTS:
                break
            LOG.warning(
                "A-share turnover %s attempt %s/%s failed: %s",
                day,
                attempt,
                DAY_FETCH_ATTEMPTS,
                error,
            )
            time.sleep(attempt)
    raise DataUnavailable(str(last_error))


def turnover_row(
    day: date,
    shanghai: float,
    shenzhen: float,
    beijing: float | None,
) -> dict[str, Any]:
    total = shanghai + shenzhen + (beijing or 0.0)
    return {
        "trade_date": day.isoformat(),
        "shanghai_amount": shanghai,
        "shenzhen_amount": shenzhen,
        "beijing_amount": beijing,
        "total_amount": round(total, 2),
    }


def existing_span(database: ExchangeDatabase) -> tuple[date | None, date | None]:
    with database.connect() as connection:
        row = connection.execute(
            f"SELECT MIN(trade_date) AS first_day, MAX(trade_date) AS last_day FROM {TABLE}"
        ).fetchone()
    if not row or not row["first_day"]:
        return None, None
    return date.fromisoformat(row["first_day"]), date.fromisoformat(row["last_day"])


def ingest_a_share_turnover(
    database: ExchangeDatabase,
    transport: Requests,
    end: date,
    refresh: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    if end < START:
        raise DataUnavailable("结束日期早于 2010-03-31")
    database.ensure_table(TABLE, COLUMNS)
    first_day, last_day = existing_span(database)
    start = START if refresh or first_day is None else max(START, last_day - timedelta(days=10))
    sessions = fetch_trade_dates(transport, start, end)
    upserted = 0
    pending: list[dict[str, Any]] = []
    for index, day in enumerate(sessions, start=1):
        if index == 1 or index == len(sessions) or index % 50 == 0:
            LOG.info("Loading A-share turnover %s (%s/%s)", day, index, len(sessions))
        try:
            shanghai, shenzhen, beijing = fetch_day_amounts(transport, day)
        except DataUnavailable as error:
            if day == sessions[-1]:
                LOG.warning("Latest A-share turnover %s unavailable: %s", day, error)
                break
            if pending:
                upserted += database.upsert(TABLE, pending, ("trade_date",))
                pending = []
            raise DataUnavailable(f"{day} 沪深京A股成交额入库失败：{error}") from error
        pending.append(turnover_row(day, shanghai, shenzhen, beijing))
        if len(pending) >= 20:
            upserted += database.upsert(TABLE, pending, ("trade_date",))
            pending = []
    if pending:
        upserted += database.upsert(TABLE, pending, ("trade_date",))
    first_day, last_day = existing_span(database)
    if first_day is None:
        raise DataUnavailable("沪深京A股成交额没有可写入的记录")
    with database.connect() as connection:
        count = connection.execute(f"SELECT COUNT(*) AS n FROM {TABLE}").fetchone()["n"]
    return {
        "dataset": "a-share-turnover",
        "table": TABLE,
        "database": str(database.path),
        "start": first_day.isoformat(),
        "end": last_day.isoformat(),
        "rows": count,
        "upserted": upserted,
    }
