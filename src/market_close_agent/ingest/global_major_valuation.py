"""Historical PE and PB for major global equity indices.

The APK's ``stock_storage.db`` supplies non-mainland market codes, but its
valuation entry covers only Hang Seng.  This module keeps source-specific
series instead of blending different methodologies:

* Danjuan weekly PE-TTM / PB-MRQ for US, Hong Kong and India indices;
* Korea Exchange daily KOSPI PE / PBR;
* Siblis Research free-tier PE snapshots for Nikkei 225.

Every observation carries its source and frequency.  A single index may thus
have overlapping rows from more than one provider without silent merging.
Hang Seng TECH is intentionally excluded because its valuation series is
owned by the Tonghuashun F10 ingestion table.
"""

import csv
import io
import logging
import math
import re
from datetime import date, datetime, timedelta
from typing import Any, NamedTuple

from ..models import SHANGHAI, DataUnavailable
from ..providers import Requests
from .database import COMMENT_TABLE, ExchangeDatabase

LOG = logging.getLogger(__name__)

DATABASE_NAME = "exchange.sqlite3"
CATALOG_TABLE = "global_major_index_valuation_catalog"
MONOLITHIC_HISTORY_TABLE = "global_major_index_valuation_history"
LEGACY_CATALOG_TABLE = "overseas_index_valuation_catalog"
LEGACY_HISTORY_TABLE = "overseas_index_valuation_history"
LEGACY_INDEX = "idx_overseas_index_valuation_history_code_source_date"

DANJUAN_BASE = "https://danjuanfunds.com/djapi/index_eva"
DANJUAN_HEADERS = {
    "Accept": "application/json",
    "Referer": "https://danjuanfunds.com/",
}
KRX_URL = "https://data.krx.co.kr/comm/bldAttendant/getJsonData.cmd"
KRX_HEADERS = {
    "Content-Type": "application/x-www-form-urlencoded",
    "Referer": "https://data.krx.co.kr/contents/MDC/MDI/outerLoader/index.cmd",
    "X-Requested-With": "XMLHttpRequest",
}
SIBLIS_BASE = "https://siblisresearch.com/api/v1"
RETIRED_INDICES = ("HSTECH",)

KRX_HISTORY_START = date(2010, 1, 1)
KRX_WINDOW_DAYS = 730
KRX_INCREMENT_OVERLAP_DAYS = 35
MIN_DATES = {"KS11": KRX_HISTORY_START}

CATALOG_COLUMNS = (
    ("index_code", "TEXT NOT NULL PRIMARY KEY", "标准指数代码，沿用同花顺 APK 或项目代码"),
    ("index_name", "TEXT NOT NULL", "指数或市场中文名称"),
    ("market_id", "TEXT", "同花顺 APK 的 marketid；APK 无对应代码时为空"),
    ("category", "TEXT NOT NULL", "指数分类"),
    ("source_code", "TEXT NOT NULL DEFAULT ''", "数据源内部代码"),
    ("table_name", "TEXT NOT NULL DEFAULT ''", "该指数的独立历史估值表名"),
    ("preferred_source", "TEXT NOT NULL DEFAULT ''", "估值看板优先采用的数据源"),
    ("preferred_frequency", "TEXT NOT NULL DEFAULT ''", "优先数据源的观测频率"),
    ("coverage_note", "TEXT NOT NULL DEFAULT ''", "覆盖范围、频率和口径说明"),
    ("updated_at", "TEXT NOT NULL", "本次抓取时间，上海时区"),
)
VALUE_COLUMNS = (
    ("trade_date", "TEXT NOT NULL", "观测日期，收盘或月末口径"),
    ("pe_ttm", "REAL", "市盈率（TTM），单位倍"),
    ("pb_mrq", "REAL", "市净率（MRQ），单位倍"),
)
VALUE_KEY = ("trade_date",)
VALUE_CONSTRAINTS = ("PRIMARY KEY (trade_date)",)


class GlobalIndex(NamedTuple):
    code: str
    name: str
    market_id: str | None
    category: str
    source_code: str
    preferred_source: str
    preferred_frequency: str
    coverage_note: str


INDICES = (
    GlobalIndex(
        "SPX", "标普500", "88", "全球主要指数", "SP500", "danjuan", "weekly",
        "蛋卷周频 PE-TTM / PB-MRQ，2016-12 起；同花顺 APK 代码 SPX",
    ),
    GlobalIndex(
        "NDX", "纳斯达克100", None, "全球主要指数", "NDX", "danjuan", "weekly",
        "蛋卷周频 PE-TTM / PB-MRQ；不是 APK 中的纳斯达克综指 IXIC",
    ),
    GlobalIndex(
        "DJI", "道琼斯工业平均", "88", "全球主要指数", "1720081",
        "spdji", "monthly",
        "S&P DJI 官方月度 FactSheet，PE(TTM) / PB；原始 PDF 按月归档",
    ),
    GlobalIndex(
        "N225", "日经225", "88", "全球主要指数", "N225",
        "siblis", "snapshot",
        "Siblis 免费档仅有约 9 个历史月末 PE 截面，无 PB；APK 代码 N225",
    ),
    GlobalIndex(
        "KS11", "韩国KOSPI", "88", "全球主要指数", "1001", "krx", "daily",
        "韩国交易所官方 KOSPI 日频 PE / PBR，2010-01 起；APK 代码 KS11",
    ),
    GlobalIndex(
        "HSI", "恒生指数", "176", "全球主要指数", "HKHSI",
        "danjuan", "weekly",
        "蛋卷周频 PE-TTM / PB-MRQ，2016-12 起；同库另有同花顺基金日频口径",
    ),
    GlobalIndex(
        "HSCEI", "恒生中国企业指数", None, "全球主要指数", "HKHSCEI",
        "danjuan", "weekly",
        "蛋卷周频 PE-TTM / PB-MRQ，2016-12 起；APK StockInfo 无对应证券行",
    ),
    GlobalIndex(
        "935600", "MSCI印度", None, "全球主要指数", "935600",
        "danjuan", "weekly",
        "蛋卷周频 PE-TTM / PB-MRQ，2016-12 起；MSCI India 代理指数",
    ),
)

DANJUAN = {
    "SPX": ("SP500", "标普500"),
    "NDX": ("NDX", "纳斯达克100"),
    "HSI": ("HKHSI", "恒生指数"),
    "HSCEI": ("HKHSCEI", "恒生中国企业指数"),
    "935600": ("935600", "MSCI印度"),
}
SIBLIS = {
    "N225": "N225",
}


def table_name(index_code: str) -> str:
    code = index_code.lower()
    if not re.fullmatch(r"[a-z0-9_]+", code):
        raise DataUnavailable(f"无法为指数 {index_code!r} 生成表名")
    return f"global_{code}_index_valuation"


def _table_exists(connection, name: str) -> bool:
    return connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (name,),
    ).fetchone() is not None


def ensure_schema(database: ExchangeDatabase) -> None:
    with database.connect() as connection:
        for legacy, current in (
            (LEGACY_CATALOG_TABLE, CATALOG_TABLE),
            (LEGACY_HISTORY_TABLE, MONOLITHIC_HISTORY_TABLE),
        ):
            legacy_exists = _table_exists(connection, legacy)
            if not legacy_exists:
                continue
            current_exists = _table_exists(connection, current)
            if not current_exists:
                connection.execute(f"ALTER TABLE {legacy} RENAME TO {current}")
            else:
                legacy_columns = {
                    row[1] for row in connection.execute(
                        f"PRAGMA table_info({legacy})"
                    )
                }
                current_columns = {
                    row[1] for row in connection.execute(
                        f"PRAGMA table_info({current})"
                    )
                }
                shared = sorted(legacy_columns & current_columns)
                if shared:
                    names = ", ".join(shared)
                    connection.execute(
                        f"INSERT OR IGNORE INTO {current} ({names}) "
                        f"SELECT {names} FROM {legacy}"
                    )
                connection.execute(f"DROP TABLE {legacy}")
            connection.execute(
                f"""
                INSERT OR REPLACE INTO {COMMENT_TABLE}
                    (table_name, column_name, comment)
                SELECT ?, column_name, comment FROM {COMMENT_TABLE}
                WHERE table_name = ?
                """,
                (current, legacy),
            )
            connection.execute(
                f"DELETE FROM {COMMENT_TABLE} WHERE table_name = ?",
                (legacy,),
            )
        connection.execute(f"DROP INDEX IF EXISTS {LEGACY_INDEX}")
    database.ensure_table(CATALOG_TABLE, CATALOG_COLUMNS)
    for index in INDICES:
        database.ensure_table(
            table_name(index.code), VALUE_COLUMNS, VALUE_CONSTRAINTS,
        )
    with database.connect() as connection:
        for code in RETIRED_INDICES:
            connection.execute(
                f"DELETE FROM {CATALOG_TABLE} WHERE index_code = ?",
                (code,),
            )
            retired_table = table_name(code)
            connection.execute(f"DROP TABLE IF EXISTS {retired_table}")
            connection.execute(
                f"DELETE FROM {COMMENT_TABLE} WHERE table_name = ?",
                (retired_table,),
            )
        for index in INDICES:
            connection.execute(
                f"UPDATE {CATALOG_TABLE} SET source_code = ?, table_name = ? "
                "WHERE index_code = ?",
                (index.source_code, table_name(index.code), index.code),
            )
        if _table_exists(connection, MONOLITHIC_HISTORY_TABLE):
            old_rows = connection.execute(
                f"SELECT index_code, trade_date, pe_ttm, pb_mrq, source "
                f"FROM {MONOLITHIC_HISTORY_TABLE}"
            ).fetchall()
            preferred = {
                index.code: index.preferred_source for index in INDICES
            }
            grouped: dict[str, list[tuple[str, float | None, float | None]]] = {
                index.code: [] for index in INDICES
            }
            for row in old_rows:
                code = row["index_code"]
                if code not in preferred:
                    continue
                if preferred[code] and row["source"] != preferred[code]:
                    continue
                grouped[code].append(
                    (row["trade_date"], row["pe_ttm"], row["pb_mrq"])
                )
            for code, rows in grouped.items():
                if not rows:
                    continue
                table = table_name(code)
                connection.executemany(
                    f"INSERT OR REPLACE INTO {table} "
                    "(trade_date, pe_ttm, pb_mrq) VALUES (?, ?, ?)",
                    rows,
                )
                expected = len({row[0] for row in rows})
                actual = connection.execute(
                    f"SELECT COUNT(*) FROM {table}"
                ).fetchone()[0]
                if actual < expected:
                    raise DataUnavailable(
                        f"{table} 迁移后只有 {actual} 行，少于汇总表的 {expected} 行"
                    )
            connection.execute(f"DROP TABLE {MONOLITHIC_HISTORY_TABLE}")
            connection.execute(
                f"DELETE FROM {COMMENT_TABLE} WHERE table_name = ?",
                (MONOLITHIC_HISTORY_TABLE,),
            )
        for code, minimum in MIN_DATES.items():
            connection.execute(
                f"DELETE FROM {table_name(code)} WHERE trade_date < ?",
                (minimum.isoformat(),),
            )


def _positive_number(value: object, label: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as error:
        raise DataUnavailable(f"{label} 不是有效数字：{value!r}") from error
    if not math.isfinite(number) or number <= 0:
        raise DataUnavailable(f"{label} 数值异常：{value!r}")
    return number


def _merge(
    rows: dict[tuple[str, str], dict[str, Any]],
    index_code: str,
    trade_date: date,
    pe_ttm: float | None,
    pb_mrq: float | None,
    end: date,
) -> None:
    if trade_date > end or (pe_ttm is None and pb_mrq is None):
        return
    key = (index_code, trade_date.isoformat())
    current = rows.get(key)
    if current is None:
        rows[key] = {
            "trade_date": trade_date.isoformat(),
            "pe_ttm": pe_ttm,
            "pb_mrq": pb_mrq,
        }
        return
    for column, value in (("pe_ttm", pe_ttm), ("pb_mrq", pb_mrq)):
        if value is None:
            continue
        old = current[column]
        if old is not None and not math.isclose(
            old, value, rel_tol=1e-9, abs_tol=1e-9,
        ):
            raise DataUnavailable(
                f"{index_code} {trade_date} {column} 出现冲突：{old} / {value}"
            )
        current[column] = value


def fetch_danjuan_metric(
    transport: Requests, source_code: str, metric: str, end: date,
) -> dict[date, float]:
    if metric not in ("pe", "pb"):
        raise ValueError(metric)
    url = f"{DANJUAN_BASE}/{metric}_history/{source_code}"
    response = transport.get(
        "danjuan", url, {"day": "all"}, DANJUAN_HEADERS,
    )
    try:
        payload = response.json()
    except ValueError as error:
        raise DataUnavailable(
            f"蛋卷 {source_code} {metric.upper()} 响应无法解析"
        ) from error
    data = payload.get("data") if isinstance(payload, dict) else None
    field = f"index_eva_{metric}_growths"
    points = data.get(field) if isinstance(data, dict) else None
    if not isinstance(points, list) or not points:
        raise DataUnavailable(f"蛋卷 {source_code} {metric.upper()} 历史为空")
    values: dict[date, float] = {}
    for number, point in enumerate(points, 1):
        if not isinstance(point, dict):
            raise DataUnavailable(f"蛋卷 {source_code} 第 {number} 条记录无效")
        timestamp = point.get("ts")
        raw = point.get(metric)
        if timestamp is None or raw is None:
            continue
        try:
            day = datetime.fromtimestamp(float(timestamp) / 1000, SHANGHAI).date()
        except (TypeError, ValueError, OverflowError) as error:
            raise DataUnavailable(
                f"蛋卷 {source_code} 第 {number} 条时间戳无效"
            ) from error
        if day > end:
            continue
        value = _positive_number(raw, f"蛋卷 {source_code} {metric.upper()} {day}")
        if day in values and not math.isclose(
            values[day], value, rel_tol=1e-9, abs_tol=1e-9,
        ):
            raise DataUnavailable(f"蛋卷 {source_code} {metric.upper()} {day} 数值冲突")
        values[day] = value
    if not values:
        raise DataUnavailable(
            f"蛋卷 {source_code} 截至 {end} 没有 {metric.upper()} 记录"
        )
    return values


def _date_windows(
    start: date, end: date, size: int = KRX_WINDOW_DAYS,
) -> list[tuple[date, date]]:
    if start > end:
        return []
    windows = []
    current = start
    while current <= end:
        stop = min(end, current + timedelta(days=size - 1))
        windows.append((current, stop))
        current = stop + timedelta(days=1)
    return windows


def _krx_number(value: object, label: str) -> float | None:
    text = str(value or "").strip().replace(",", "")
    if text in ("", "-", "--", "－"):
        return None
    try:
        number = float(text)
    except ValueError as error:
        raise DataUnavailable(f"{label} 数值异常：{value!r}") from error
    return number if math.isfinite(number) and number > 0 else None


def parse_krx_rows(
    rows: object, start: date, end: date,
) -> dict[date, tuple[float | None, float | None]]:
    if not isinstance(rows, list):
        raise DataUnavailable("韩国交易所 KOSPI 响应缺少 output 列表")
    values: dict[date, tuple[float | None, float | None]] = {}
    for number, item in enumerate(rows, 1):
        if not isinstance(item, dict):
            raise DataUnavailable(f"韩国交易所 KOSPI 第 {number} 条记录无效")
        try:
            day = datetime.strptime(item["TRD_DD"], "%Y/%m/%d").date()
        except (KeyError, TypeError, ValueError) as error:
            raise DataUnavailable(f"韩国交易所 KOSPI 第 {number} 条日期无效") from error
        if not start <= day <= end:
            continue
        pe = _krx_number(item.get("WT_PER"), f"KOSPI {day} PER")
        pb = _krx_number(
            item.get("WT_STKPRC_NETASST_RTO"), f"KOSPI {day} PBR",
        )
        if pe is None and pb is None:
            continue
        old = values.get(day)
        if old is not None:
            for old_value, value in zip(old, (pe, pb), strict=True):
                if (
                    old_value is not None
                    and value is not None
                    and not math.isclose(
                        old_value, value, rel_tol=1e-9, abs_tol=1e-9,
                    )
                ):
                    raise DataUnavailable(f"KOSPI {day} PER/PBR 数值冲突")
        values[day] = (
            pe if pe is not None else (old[0] if old else None),
            pb if pb is not None else (old[1] if old else None),
        )
    return values


def fetch_krx_history(
    transport: Requests, start: date, end: date,
) -> tuple[dict[date, tuple[float | None, float | None]], list[str]]:
    values: dict[date, tuple[float | None, float | None]] = {}
    failures: list[str] = []
    fields_base = {
        "bld": "dbms/MDC/STAT/standard/MDCSTAT00702",
        "indTpCd": "1",
        "indTpCd2": "001",
    }
    for window_start, window_end in _date_windows(start, end):
        requested_end = window_end

        def fetch_window(sub_start: date, stop: date):
            fields = {
                **fields_base,
                "strtDd": sub_start.strftime("%Y%m%d"),
                "endDd": stop.strftime("%Y%m%d"),
            }
            response = transport.post_form("krx", KRX_URL, fields, KRX_HEADERS)
            payload = response.json()
            rows = payload.get("output") if isinstance(payload, dict) else None
            return parse_krx_rows(rows, sub_start, stop)

        try:
            parsed = fetch_window(window_start, window_end)
        except (DataUnavailable, OSError, ValueError) as error:
            # Some KRX snapshots expose completed months while the current month
            # hangs instead of returning an empty body. Retry that range through
            # the previous month-end before declaring the window unavailable.
            fallback_end = window_end.replace(day=1) - timedelta(days=1)
            if fallback_end < window_start:
                message = f"{window_start}..{window_end}: {error}"
                failures.append(message)
                LOG.warning("韩国交易所 KOSPI 分片失败：%s", message)
                continue
            try:
                parsed = {}
                for sub_start, sub_end in _date_windows(
                    window_start, fallback_end, size=180,
                ):
                    sub = fetch_window(sub_start, sub_end)
                    for day, pair in sub.items():
                        if day in parsed:
                            raise DataUnavailable(f"KOSPI {day} 子分片日期重复")
                        parsed[day] = pair
                window_end = fallback_end
                LOG.info(
                    "韩国交易所 KOSPI %s..%s 无当前月数据，按已结束月份截到 %s",
                    window_start, requested_end, window_end,
                )
            except (DataUnavailable, OSError, ValueError) as fallback_error:
                message = (
                    f"{window_start}..{requested_end}: {error}; "
                    f"{window_start}..{fallback_end}: {fallback_error}"
                )
                failures.append(message)
                LOG.warning("韩国交易所 KOSPI 分片失败：%s", message)
                continue
        for day, pair in parsed.items():
            old = values.get(day)
            if old is not None:
                for old_value, value in zip(old, pair, strict=True):
                    if (
                        old_value is not None
                        and value is not None
                        and not math.isclose(
                            old_value, value, rel_tol=1e-9, abs_tol=1e-9,
                        )
                    ):
                        raise DataUnavailable(f"KOSPI {day} 跨分片数值冲突")
            values[day] = (
                pair[0] if pair[0] is not None else (old[0] if old else None),
                pair[1] if pair[1] is not None else (old[1] if old else None),
            )
    if not values:
        detail = "；".join(failures) if failures else "没有 PER/PBR 记录"
        raise DataUnavailable(f"韩国交易所 KOSPI 截至 {end} 无可用数据：{detail}")
    return values, failures


def fetch_siblis_pe(
    transport: Requests, source_code: str, end: date,
) -> dict[date, float]:
    url = f"{SIBLIS_BASE}/{source_code}/pe-trailing"
    response = transport.get("siblis", url, {"format": "csv"})
    try:
        reader = csv.DictReader(io.StringIO(response.text))
        rows = list(reader)
    except (csv.Error, TypeError) as error:
        raise DataUnavailable(f"Siblis {source_code} CSV 无法解析") from error
    if not rows:
        raise DataUnavailable(f"Siblis {source_code} 没有历史 PE 记录")
    values: dict[date, float] = {}
    for number, row in enumerate(rows, 1):
        ticker = str(row.get("ticker") or "").strip()
        if ticker and ticker != source_code:
            raise DataUnavailable(
                f"Siblis {source_code} 第 {number} 行代码不匹配：{ticker}"
            )
        raw_day = str(row.get("trading_day (EOD)") or "").strip()
        raw_value = str(row.get("pe_trailing") or "").strip()
        if not raw_day:
            continue
        try:
            day = date.fromisoformat(raw_day)
        except ValueError as error:
            raise DataUnavailable(
                f"Siblis {source_code} 第 {number} 行日期无效：{raw_day}"
            ) from error
        if day > end or not raw_value:
            continue
        value = _positive_number(
            raw_value, f"Siblis {source_code} {day} PE",
        )
        if day in values and not math.isclose(
            values[day], value, rel_tol=1e-9, abs_tol=1e-9,
        ):
            raise DataUnavailable(f"Siblis {source_code} {day} PE 数值冲突")
        values[day] = value
    if not values:
        raise DataUnavailable(f"Siblis {source_code} 截至 {end} 没有历史 PE")
    return values


def _existing_rows(
    database: ExchangeDatabase,
) -> dict[tuple[str, str], tuple[float | None, float | None]]:
    rows: dict[tuple[str, str], tuple[float | None, float | None]] = {}
    with database.connect() as connection:
        for index in INDICES:
            table = table_name(index.code)
            if not _table_exists(connection, table):
                continue
            for row in connection.execute(
                f"SELECT trade_date, pe_ttm, pb_mrq FROM {table}"
            ):
                rows[(index.code, row["trade_date"])] = (
                    row["pe_ttm"], row["pb_mrq"],
                )
    return rows


def ingest_global_major_valuation(
    database: ExchangeDatabase,
    transport: Requests,
    end: date,
    refresh: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    moment = now or datetime.now(SHANGHAI)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=SHANGHAI)
    moment = moment.astimezone(SHANGHAI)
    fetched_at = moment.isoformat(timespec="seconds")
    ensure_schema(database)

    observations: dict[tuple[str, str], dict[str, Any]] = {}
    failures: list[str] = []

    for index_code, (source_code, _name) in DANJUAN.items():
        pe: dict[date, float] = {}
        pb: dict[date, float] = {}
        try:
            pe = fetch_danjuan_metric(transport, source_code, "pe", end)
        except (DataUnavailable, OSError, ValueError) as error:
            message = f"danjuan:{index_code}:pe: {error}"
            failures.append(message)
            LOG.warning("%s", message)
        try:
            pb = fetch_danjuan_metric(transport, source_code, "pb", end)
        except (DataUnavailable, OSError, ValueError) as error:
            message = f"danjuan:{index_code}:pb: {error}"
            failures.append(message)
            LOG.warning("%s", message)
        for day in sorted(pe.keys() | pb.keys()):
            _merge(
                observations, index_code, day, pe.get(day), pb.get(day),
                end,
            )

    krx_table = table_name("KS11")
    with database.connect() as connection:
        latest_krx = connection.execute(
            f"SELECT MAX(trade_date) FROM {krx_table}"
        ).fetchone()[0]
    krx_start = KRX_HISTORY_START
    if not refresh and latest_krx:
        krx_start = max(
            KRX_HISTORY_START,
            date.fromisoformat(latest_krx) - timedelta(
                days=KRX_INCREMENT_OVERLAP_DAYS
            ),
        )
    try:
        krx, krx_failures = fetch_krx_history(transport, krx_start, end)
        for day, (pe, pb) in sorted(krx.items()):
            _merge(observations, "KS11", day, pe, pb, end)
        failures.extend(f"krx:KS11:{item}" for item in krx_failures)
    except (DataUnavailable, OSError, ValueError) as error:
        message = f"krx:KS11: {error}"
        failures.append(message)
        LOG.warning("%s", message)

    for index_code, source_code in SIBLIS.items():
        try:
            pe = fetch_siblis_pe(transport, source_code, end)
            for day, value in sorted(pe.items()):
                _merge(observations, index_code, day, value, None, end)
        except (DataUnavailable, OSError, ValueError) as error:
            message = f"siblis:{index_code}: {error}"
            failures.append(message)
            LOG.warning("%s", message)

    existing = _existing_rows(database)
    pending: dict[str, list[dict[str, Any]]] = {
        index.code: [] for index in INDICES
    }
    for (index_code, trade_date), row in observations.items():
        signature = (row["pe_ttm"], row["pb_mrq"])
        if refresh or existing.get((index_code, trade_date)) != signature:
            pending[index_code].append(row)

    database.upsert(
        CATALOG_TABLE,
        [
            {
                "index_code": index.code,
                "index_name": index.name,
                "market_id": index.market_id,
                "category": index.category,
                "source_code": index.source_code,
                "table_name": table_name(index.code),
                "preferred_source": index.preferred_source,
                "preferred_frequency": index.preferred_frequency,
                "coverage_note": index.coverage_note,
                "updated_at": fetched_at,
            }
            for index in INDICES
        ],
        ("index_code",),
    )
    written = 0
    for index in INDICES:
        written += database.upsert(
            table_name(index.code), pending[index.code], VALUE_KEY,
        )
    first = last = None
    count = 0
    with database.connect() as connection:
        for index in INDICES:
            start, stop, rows = connection.execute(
                f"SELECT MIN(trade_date), MAX(trade_date), COUNT(*) "
                f"FROM {table_name(index.code)}"
            ).fetchone()
            count += rows
            if start and (first is None or start < first):
                first = start
            if stop and (last is None or stop > last):
                last = stop
    if not count:
        detail = "；".join(failures) if failures else "各数据源均无记录"
        raise DataUnavailable(f"全球主要指数估值没有可入库记录：{detail}")
    return {
        "dataset": "global-major-valuation",
        "database": str(database.path),
        "table": f"{CATALOG_TABLE} + {len(INDICES)} 张分表",
        "start": first,
        "end": last,
        "rows": count,
        "upserted": written,
        "failed_sources": failures,
    }
