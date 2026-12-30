"""Broad-market index catalog and daily history ingestion."""

import logging
from datetime import date, datetime, timedelta
from typing import Any

import akshare as ak

from ..models import DataUnavailable, compact
from ..providers import Requests, numeric
from .database import ExchangeDatabase

LOG = logging.getLogger(__name__)
CATALOG_TABLE = "index_catalog"
LEGACY_DAILY_TABLE = "index_daily"
CSI_SOURCE = "https://www.csindex.com.cn/csindex-home/perf/index-perf"
CNI_SOURCE = "http://hq.cnindex.com.cn/market/market/getIndexDailyDataWithDataFormat"
HSI_SOURCE = (
    "https://www.hsi.com.hk/api/wsit-hsi-ddoc-ea-public-website-proxy/"
    "v1/product-data/pub/indexes/metadata/v2"
)
PLACEHOLDER_DAY = date(1990, 1, 1)
CSI_VOLUME_UNIT = "股"
CNI_VOLUME_UNIT = "万手"
SHARE_VOLUME_UNIT = "股"
AMOUNT_UNIT = "亿元"
HK_AMOUNT_UNIT = "港元"
US_AMOUNT_UNIT = "美元"
CATALOG_COLUMNS = (
    ("index_code", "TEXT NOT NULL PRIMARY KEY", "指数代码"),
    ("index_name", "TEXT NOT NULL", "指数简称"),
    ("publisher", "TEXT NOT NULL", "发布机构"),
    ("category", "TEXT NOT NULL", "指数类别"),
    ("table_name", "TEXT NOT NULL DEFAULT ''", "该指数日线表名"),
)
INDICES = (
    {
        "index_code": "000001",
        "index_name": "上证指数",
        "table_name": "index_szzs",
        "publisher": "上交所",
        "category": "全市场",
        "source": "csi",
        "tencent_symbol": "sh000001",
        "volume_unit": CSI_VOLUME_UNIT,
        "amount_unit": AMOUNT_UNIT,
    },
    {
        "index_code": "399001",
        "index_name": "深证成指",
        "table_name": "index_szcz",
        "publisher": "深交所",
        "category": "全市场",
        "source": "cni",
        "tencent_symbol": "sz399001",
        "volume_unit": CNI_VOLUME_UNIT,
        "amount_unit": AMOUNT_UNIT,
    },
    {
        "index_code": "000985",
        "index_name": "中证全指",
        "table_name": "index_zzqz",
        "publisher": "中证",
        "category": "全市场",
        "source": "csi",
        "tencent_symbol": "sh000985",
        "volume_unit": CSI_VOLUME_UNIT,
        "amount_unit": AMOUNT_UNIT,
    },
    {
        "index_code": "000016",
        "index_name": "上证50",
        "table_name": "index_sz50",
        "publisher": "中证",
        "category": "规模",
        "source": "csi",
        "tencent_symbol": "sh000016",
        "volume_unit": CSI_VOLUME_UNIT,
        "amount_unit": AMOUNT_UNIT,
    },
    {
        "index_code": "000300",
        "index_name": "沪深300",
        "table_name": "index_hs300",
        "publisher": "中证",
        "category": "规模",
        "source": "csi",
        "tencent_symbol": "sh000300",
        "volume_unit": CSI_VOLUME_UNIT,
        "amount_unit": AMOUNT_UNIT,
    },
    {
        "index_code": "000905",
        "index_name": "中证500",
        "table_name": "index_zz500",
        "publisher": "中证",
        "category": "规模",
        "source": "csi",
        "tencent_symbol": "sh000905",
        "volume_unit": CSI_VOLUME_UNIT,
        "amount_unit": AMOUNT_UNIT,
    },
    {
        "index_code": "000852",
        "index_name": "中证1000",
        "table_name": "index_zz1000",
        "publisher": "中证",
        "category": "规模",
        "source": "csi",
        "tencent_symbol": "sh000852",
        "volume_unit": CSI_VOLUME_UNIT,
        "amount_unit": AMOUNT_UNIT,
    },
    {
        "index_code": "932000",
        "index_name": "中证2000",
        "table_name": "index_zz2000",
        "publisher": "中证",
        "category": "规模",
        "source": "csi",
        "tencent_symbol": None,
        "volume_unit": CSI_VOLUME_UNIT,
        "amount_unit": AMOUNT_UNIT,
    },
    {
        "index_code": "399006",
        "index_name": "创业板指",
        "table_name": "index_cyb",
        "publisher": "深交所",
        "category": "板块",
        "source": "cni",
        "tencent_symbol": "sz399006",
        "volume_unit": CNI_VOLUME_UNIT,
        "amount_unit": AMOUNT_UNIT,
    },
    {
        "index_code": "000688",
        "index_name": "科创50",
        "table_name": "index_kc50",
        "publisher": "中证",
        "category": "板块",
        "source": "csi",
        "tencent_symbol": "sh000688",
        "volume_unit": CSI_VOLUME_UNIT,
        "amount_unit": AMOUNT_UNIT,
    },
    {
        "index_code": "899050",
        "index_name": "北证50",
        "table_name": "index_bz50",
        "publisher": "北交所",
        "category": "板块",
        "source": "csi",
        "tencent_symbol": "bj899050",
        "volume_unit": CSI_VOLUME_UNIT,
        "amount_unit": AMOUNT_UNIT,
    },
    {
        "index_code": "HSI",
        "index_name": "恒生指数",
        "table_name": "index_hsi",
        "publisher": "恒生指数公司",
        "category": "全市场",
        "source": "hsi",
        "hsi_code": "00001.00",
        "sina_symbol": "HSI",
        "tencent_symbol": "hkHSI",
        "volume_unit": SHARE_VOLUME_UNIT,
        "amount_unit": HK_AMOUNT_UNIT,
    },
    {
        "index_code": "HSTECH",
        "index_name": "恒生科技指数",
        "table_name": "index_hstech",
        "publisher": "恒生指数公司",
        "category": "板块",
        "source": "hsi",
        "hsi_code": "02083.00",
        "sina_symbol": "HSTECH",
        "tencent_symbol": "hkHSTECH",
        "volume_unit": SHARE_VOLUME_UNIT,
        "amount_unit": HK_AMOUNT_UNIT,
    },
    {
        "index_code": "DJI",
        "index_name": "道琼斯指数",
        "table_name": "index_dji",
        "publisher": "标普道琼斯指数",
        "category": "全市场",
        "source": "us",
        "sina_symbol": ".DJI",
        "tencent_symbol": "usDJI",
        "volume_unit": SHARE_VOLUME_UNIT,
        "amount_unit": US_AMOUNT_UNIT,
    },
    {
        "index_code": "NDX",
        "index_name": "纳斯达克100指数",
        "table_name": "index_ndx",
        "publisher": "纳斯达克",
        "category": "规模",
        "source": "us",
        "sina_symbol": ".NDX",
        "tencent_symbol": "usNDX",
        "volume_unit": SHARE_VOLUME_UNIT,
        "amount_unit": US_AMOUNT_UNIT,
    },
    {
        "index_code": "SPX",
        "index_name": "标普500指数",
        "table_name": "index_spx",
        "publisher": "标普道琼斯指数",
        "category": "全市场",
        "source": "us",
        "sina_symbol": ".INX",
        "tencent_symbol": "usINX",
        "volume_unit": SHARE_VOLUME_UNIT,
        "amount_unit": US_AMOUNT_UNIT,
    },
)
TABLE_NAMES = {item["index_code"]: item["table_name"] for item in INDICES}


def parse_day(value: object) -> date:
    text = str(value or "").strip()
    if len(text) == 8 and text.isdigit():
        return date(int(text[:4]), int(text[4:6]), int(text[6:]))
    return date.fromisoformat(text[:10])


def parse_pct(value: object) -> float | None:
    if isinstance(value, str):
        value = value.replace("%", "").strip()
    return numeric(value)


def usable_day(day: date, start: date, end: date) -> bool:
    return day != PLACEHOLDER_DAY and start <= day <= end and day.weekday() < 5


def daily_table_name(code: str) -> str:
    return TABLE_NAMES[code]


def legacy_code_table_name(code: str) -> str:
    return f"index_{code}"


def daily_columns(meta: dict[str, Any]) -> tuple[tuple[str, str, str], ...]:
    volume_unit = meta["volume_unit"]
    amount_unit = meta["amount_unit"]
    return (
        ("trade_date", "TEXT NOT NULL PRIMARY KEY", "交易日期"),
        ("open", "REAL", "开盘点位"),
        ("high", "REAL", "最高点位"),
        ("low", "REAL", "最低点位"),
        ("close", "REAL NOT NULL", "收盘点位"),
        ("change_pct", "REAL", "涨跌幅，单位%"),
        (
            "volume",
            "REAL",
            f"成交量，单位{volume_unit}，按官方公布口径原样保存；腾讯补齐行为空",
        ),
        (
            "amount",
            "REAL",
            f"成交金额，单位{amount_unit}，按官方公布口径原样保存；缺失或腾讯补齐行为空",
        ),
        ("sample_count", "INTEGER", "样本数量"),
        ("pe_ttm", "REAL", "滚动市盈率"),
    )


def daily_row(
    day: date,
    close: float,
    *,
    open_: float | None = None,
    high: float | None = None,
    low: float | None = None,
    change_pct: float | None = None,
    volume: float | None = None,
    amount: float | None = None,
    sample_count: int | None = None,
    pe_ttm: float | None = None,
) -> dict[str, Any]:
    return {
        "trade_date": day.isoformat(),
        "open": open_,
        "high": high,
        "low": low,
        "close": close,
        "change_pct": change_pct,
        "volume": volume,
        "amount": amount,
        "sample_count": sample_count,
        "pe_ttm": pe_ttm,
    }


def parse_csi_history(
    payload: dict[str, Any], code: str, start: date, end: date
) -> list[dict[str, Any]]:
    data = payload.get("data")
    if not isinstance(data, list):
        raise DataUnavailable(f"{code} 中证指数未返回行情列表")
    rows: dict[str, dict[str, Any]] = {}
    for item in data:
        try:
            day = parse_day(item.get("tradeDate"))
        except ValueError as error:
            raise DataUnavailable(f"{code} 中证指数日期无效：{item.get('tradeDate')}") from error
        close = numeric(item.get("close"))
        if not usable_day(day, start, end) or close is None or close <= 0:
            continue
        sample = numeric(item.get("consNumber"))
        pe = numeric(item.get("peg"))
        key = day.isoformat()
        if key in rows:
            raise DataUnavailable(f"{code} {key} 中证指数记录重复")
        rows[key] = daily_row(
            day,
            close,
            open_=numeric(item.get("open")),
            high=numeric(item.get("high")),
            low=numeric(item.get("low")),
            change_pct=numeric(item.get("changePct")),
            volume=numeric(item.get("tradingVol")),
            amount=numeric(item.get("tradingValue")),
            sample_count=int(sample) if sample is not None else None,
            pe_ttm=pe if pe is not None and pe > 0 else None,
        )
    return [rows[key] for key in sorted(rows)]


def parse_cni_history(
    payload: dict[str, Any], code: str, start: date, end: date
) -> list[dict[str, Any]]:
    data = ((payload.get("data") or {}).get("data"))
    if not isinstance(data, list):
        raise DataUnavailable(f"{code} 国证指数未返回行情列表")
    rows: dict[str, dict[str, Any]] = {}
    for item in data:
        if not isinstance(item, list) or len(item) < 10:
            raise DataUnavailable(f"{code} 国证指数行情字段不完整")
        try:
            day = parse_day(item[0])
        except ValueError as error:
            raise DataUnavailable(f"{code} 国证指数日期无效：{item[0]}") from error
        close = numeric(item[5])
        if not usable_day(day, start, end) or close is None or close <= 0:
            continue
        key = day.isoformat()
        if key in rows:
            raise DataUnavailable(f"{code} {key} 国证指数记录重复")
        rows[key] = daily_row(
            day,
            close,
            open_=numeric(item[3]),
            high=numeric(item[2]),
            low=numeric(item[4]),
            change_pct=parse_pct(item[7]),
            volume=numeric(item[9]),
            amount=numeric(item[8]),
        )
    return [rows[key] for key in sorted(rows)]


def fetch_csi_history(
    transport: Requests, code: str, start: date, end: date
) -> list[dict[str, Any]]:
    response = transport.get(
        "csindex",
        CSI_SOURCE,
        {
            "indexCode": code,
            "startDate": compact(start),
            "endDate": compact(end),
        },
    )
    return parse_csi_history(response.json(), code, start, end)


def fetch_cni_history(
    transport: Requests, code: str, start: date, end: date
) -> list[dict[str, Any]]:
    response = transport.get(
        "cnindex",
        CNI_SOURCE,
        {
            "indexCode": code,
            "startDate": start.isoformat(),
            "endDate": end.isoformat(),
            "frequency": "day",
        },
    )
    return parse_cni_history(response.json(), code, start, end)


def positive_or_none(value: object) -> float | None:
    number = numeric(value)
    if number is None or number <= 0:
        return None
    return number


def parse_sina_index_history(
    frame: Any, code: str, start: date, end: date
) -> list[dict[str, Any]]:
    rows: dict[str, dict[str, Any]] = {}
    for raw in frame.itertuples(index=False):
        day = parse_day(getattr(raw, "date"))
        close = numeric(getattr(raw, "close"))
        if not usable_day(day, start, end) or close is None or close <= 0:
            continue
        key = day.isoformat()
        if key in rows:
            raise DataUnavailable(f"{code} {key} 新浪指数记录重复")
        rows[key] = daily_row(
            day,
            close,
            open_=numeric(getattr(raw, "open", None)),
            high=numeric(getattr(raw, "high", None)),
            low=numeric(getattr(raw, "low", None)),
            volume=positive_or_none(getattr(raw, "volume", None)),
            amount=positive_or_none(getattr(raw, "amount", None)),
        )
    return [rows[key] for key in sorted(rows)]


def parse_hsi_history(
    payload: dict[str, Any], code: str, start: date, end: date
) -> list[dict[str, Any]]:
    data = payload.get("data")
    if not isinstance(data, list) or not data:
        raise DataUnavailable(f"{code} 恒生指数未返回行情列表")
    history = data[0].get("valueHistory")
    if not isinstance(history, list):
        raise DataUnavailable(f"{code} 恒生指数未返回收盘序列")
    rows: dict[str, dict[str, Any]] = {}
    for item in history:
        try:
            day = parse_day(item.get("date"))
        except ValueError as error:
            raise DataUnavailable(f"{code} 恒生指数日期无效：{item.get('date')}") from error
        close = numeric(item.get("close"))
        if not usable_day(day, start, end) or close is None or close <= 0:
            continue
        key = day.isoformat()
        if key in rows:
            raise DataUnavailable(f"{code} {key} 恒生指数记录重复")
        rows[key] = daily_row(day, close)
    return [rows[key] for key in sorted(rows)]


def fetch_sina_hk_history(code: str, symbol: str, start: date, end: date) -> list[dict[str, Any]]:
    try:
        frame = ak.index_hk_daily_sina(symbol=symbol)
    except Exception as error:
        raise DataUnavailable(f"{code} 新浪港股指数历史行情不可用：{error}") from error
    return parse_sina_index_history(frame, code, start, end)


def fetch_sina_us_history(code: str, symbol: str, start: date, end: date) -> list[dict[str, Any]]:
    try:
        frame = ak.index_us_daily_sina(symbol=symbol)
    except Exception as error:
        raise DataUnavailable(f"{code} 新浪美股指数历史行情不可用：{error}") from error
    return parse_sina_index_history(frame, code, start, end)


def fetch_hsi_history(
    transport: Requests, meta: dict[str, Any], start: date, end: date
) -> list[dict[str, Any]]:
    response = transport.get(
        "hsi",
        HSI_SOURCE,
        {
            "data": "valueHistoryPub",
            "indexCodes": meta["hsi_code"],
            "language": "eng",
        },
    )
    return parse_hsi_history(response.json(), meta["index_code"], start, end)


def overlay_closes(
    primary: list[dict[str, Any]], official: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    rows = {row["trade_date"]: dict(row) for row in primary}
    for item in official:
        current = rows.get(item["trade_date"])
        if current is None:
            rows[item["trade_date"]] = dict(item)
            continue
        current["close"] = item["close"]
        rows[item["trade_date"]] = current
    return [rows[key] for key in sorted(rows)]


def with_change_pct(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    previous = None
    filled = []
    for row in rows:
        item = dict(row)
        if item.get("change_pct") is None and previous not in (None, 0):
            item["change_pct"] = (item["close"] / previous - 1) * 100
        previous = item["close"]
        filled.append(item)
    return filled


def fetch_tencent_closes(
    symbol: str, code: str, start: date, end: date
) -> list[dict[str, Any]]:
    frame = ak.index_zh_daily_tx(
        symbol=symbol, start_date=compact(start), end_date=compact(end)
    )
    rows = []
    for raw_day, raw_open, raw_high, raw_low, raw_close in frame[
        ["date", "open", "high", "low", "close"]
    ].itertuples(index=False, name=None):
        day = parse_day(raw_day)
        close = numeric(raw_close)
        if not usable_day(day, start, end) or close is None or close <= 0:
            continue
        rows.append(
            daily_row(
                day,
                close,
                open_=numeric(raw_open),
                high=numeric(raw_high),
                low=numeric(raw_low),
            )
        )
    return rows


def stored_table_name(database: ExchangeDatabase, table: str) -> str | None:
    with database.connect() as connection:
        row = connection.execute(
            """
            SELECT name FROM sqlite_master
            WHERE type = 'table' AND name = ? COLLATE NOCASE
            """,
            (table,),
        ).fetchone()
    return None if row is None else row["name"]


def table_exists(database: ExchangeDatabase, table: str) -> bool:
    return stored_table_name(database, table) is not None


def existing_span(
    database: ExchangeDatabase, code: str
) -> tuple[date | None, date | None]:
    table = daily_table_name(code)
    if not table_exists(database, table):
        return None, None
    with database.connect() as connection:
        row = connection.execute(
            f"""
            SELECT MIN(trade_date) AS first_day, MAX(trade_date) AS last_day
            FROM {table}
            """
        ).fetchone()
    if not row or not row["first_day"]:
        return None, None
    return date.fromisoformat(row["first_day"]), date.fromisoformat(row["last_day"])


def migrate_shared_index_daily(database: ExchangeDatabase) -> None:
    if not table_exists(database, LEGACY_DAILY_TABLE):
        return
    for item in INDICES:
        table = daily_table_name(item["index_code"])
        database.ensure_table(table, daily_columns(item))
        with database.connect() as connection:
            connection.execute(
                f"""
                INSERT OR REPLACE INTO {table} (
                    trade_date, open, high, low, close, change_pct,
                    volume, amount, sample_count, pe_ttm
                )
                SELECT trade_date, open, high, low, close, change_pct,
                       volume, amount, sample_count, pe_ttm
                FROM {LEGACY_DAILY_TABLE}
                WHERE index_code = ?
                """,
                (item["index_code"],),
            )
    with database.connect() as connection:
        connection.execute(f"DROP TABLE {LEGACY_DAILY_TABLE}")
        connection.execute(
            "DELETE FROM schema_column_comment WHERE table_name = ?",
            (LEGACY_DAILY_TABLE,),
        )


def rename_table(database: ExchangeDatabase, old: str, new: str) -> None:
    with database.connect() as connection:
        if old.lower() == new.lower():
            temporary = f"{new}__rename"
            connection.execute(f"ALTER TABLE {old} RENAME TO {temporary}")
            connection.execute(f"ALTER TABLE {temporary} RENAME TO {new}")
        else:
            connection.execute(f"ALTER TABLE {old} RENAME TO {new}")
        connection.execute(
            """
            UPDATE schema_column_comment
            SET table_name = ?
            WHERE table_name = ?
            """,
            (new, old),
        )


def migrate_code_named_index_tables(database: ExchangeDatabase) -> None:
    for item in INDICES:
        old = stored_table_name(database, legacy_code_table_name(item["index_code"]))
        new = item["table_name"]
        if old is None or old == new:
            continue
        existing_new = stored_table_name(database, new)
        if existing_new is not None and existing_new != old:
            with database.connect() as connection:
                connection.execute(
                    f"""
                    INSERT OR IGNORE INTO {new} (
                        trade_date, open, high, low, close, change_pct,
                        volume, amount, sample_count, pe_ttm
                    )
                    SELECT trade_date, open, high, low, close, change_pct,
                           volume, amount, sample_count, pe_ttm
                    FROM {old}
                    """
                )
                connection.execute(f"DROP TABLE {old}")
                connection.execute(
                    "DELETE FROM schema_column_comment WHERE table_name = ?",
                    (old,),
                )
            continue
        rename_table(database, old, new)


def merge_missing(
    primary: list[dict[str, Any]], extra: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    rows = {row["trade_date"]: row for row in primary}
    for row in extra:
        rows.setdefault(row["trade_date"], row)
    return [rows[key] for key in sorted(rows)]


def load_index_history(
    transport: Requests, meta: dict[str, Any], start: date, end: date
) -> list[dict[str, Any]]:
    code = meta["index_code"]
    source = meta["source"]
    if source == "cni":
        rows = fetch_cni_history(transport, code, start, end)
    elif source == "hsi":
        try:
            rows = fetch_sina_hk_history(code, meta["sina_symbol"], start, end)
        except DataUnavailable as error:
            LOG.warning("%s", error)
            rows = []
        try:
            official = fetch_hsi_history(transport, meta, start, end)
        except Exception as error:
            LOG.warning("%s 恒生指数官网行情不可用：%s", code, error)
            official = []
        rows = overlay_closes(rows, official)
    elif source == "us":
        rows = fetch_sina_us_history(code, meta["sina_symbol"], start, end)
    else:
        rows = fetch_csi_history(transport, code, start, end)
    symbol = meta.get("tencent_symbol")
    if not symbol:
        return with_change_pct(rows)
    first = date.fromisoformat(rows[0]["trade_date"]) if rows else None
    last = date.fromisoformat(rows[-1]["trade_date"]) if rows else None
    fills: list[dict[str, Any]] = []
    if first is None or first > start:
        fill_end = first - timedelta(days=1) if first else end
        if start <= fill_end:
            fills.extend(fetch_tencent_closes(symbol, code, start, fill_end))
    if last is None or last < end:
        fill_start = last + timedelta(days=1) if last else start
        if fill_start <= end:
            fills.extend(fetch_tencent_closes(symbol, code, fill_start, end))
    return with_change_pct(merge_missing(rows, fills))


def ingest_indices(
    database: ExchangeDatabase,
    transport: Requests,
    end: date,
    refresh: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    database.ensure_table(CATALOG_TABLE, CATALOG_COLUMNS)
    database.upsert(
        CATALOG_TABLE,
        [
            {
                "index_code": item["index_code"],
                "index_name": item["index_name"],
                "publisher": item["publisher"],
                "category": item["category"],
                "table_name": item["table_name"],
            }
            for item in INDICES
        ],
        ("index_code",),
    )
    migrate_shared_index_daily(database)
    migrate_code_named_index_tables(database)
    upserted = 0
    failed = []
    for item in INDICES:
        code = item["index_code"]
        table = item["table_name"]
        database.ensure_table(table, daily_columns(item))
        first_day, last_day = existing_span(database, code)
        start = date(1990, 1, 1) if refresh or first_day is None else max(
            date(1990, 1, 1), last_day - timedelta(days=10)
        )
        try:
            LOG.info("Loading %s %s from %s to %s", code, item["index_name"], start, end)
            rows = load_index_history(transport, item, start, end)
            upserted += database.upsert(table, rows, ("trade_date",))
        except Exception as error:
            LOG.warning("%s ingest failed: %s", code, error)
            failed.append(f"{code}: {error}")
    count = 0
    first_days: list[str] = []
    last_days: list[str] = []
    with database.connect() as connection:
        for item in INDICES:
            table = item["table_name"]
            exists = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
                (table,),
            ).fetchone()
            if not exists:
                continue
            row = connection.execute(
                f"""
                SELECT COUNT(*) AS n, MIN(trade_date) AS first_day, MAX(trade_date) AS last_day
                FROM {table}
                """
            ).fetchone()
            count += row["n"]
            if row["first_day"]:
                first_days.append(row["first_day"])
                last_days.append(row["last_day"])
    if count == 0:
        raise DataUnavailable("宽基指数没有可写入的记录")
    if failed:
        raise DataUnavailable("部分宽基指数入库失败：" + "；".join(failed))
    return {
        "dataset": "indices",
        "table": "index_*",
        "database": str(database.path),
        "start": min(first_days),
        "end": max(last_days),
        "rows": count,
        "upserted": upserted,
    }
