"""Daily PE-TTM and PB-MRQ from Tonghuashun's F10 index analysis page.

F10 ingestion owns only the separate ``table_name`` tables. The fund
``market`` interface owns only ``market_table`` tables; neither feed writes
the other feed's rows. Index identity and both table references live once in
``index_valuation_catalog``.
"""

import logging
import math
from datetime import date, datetime, time, timedelta
from typing import Any, NamedTuple

from requests import RequestException

from ..models import SHANGHAI, DataUnavailable
from ..providers import Requests
from .database import COMMENT_TABLE, ExchangeDatabase

LOG = logging.getLogger(__name__)

DATABASE_NAME = "ths.sqlite3"
LEGACY_TABLE = "index_valuation_daily"
# 指数身份集中存放在目录表 index_valuation_catalog，日频表不再重复这些字段。
CATALOG_TABLE = "index_valuation_catalog"
TREND_URL = "https://basic.10jqka.com.cn/fundf10/index/analysis/v1/valuation_trend"
# 日频表只保留随交易日变化的估值；index_code / index_name / ths_code / market_id
# 见目录表 index_valuation_catalog。
COLUMNS = (
    ("trade_date", "TEXT NOT NULL", "交易日期"),
    ("pe_ttm", "REAL", "同花顺市盈率（TTM），单位倍；缺失时为空"),
    ("pb_mrq", "REAL", "同花顺市净率（MRQ），单位倍；缺失时为空"),
)
# 目录表：每个宽基一行，保存指数身份及其估值日频表名。
CATALOG_COLUMNS = (
    ("index_code", "TEXT NOT NULL PRIMARY KEY", "标准指数代码，保留前导零"),
    ("index_name", "TEXT NOT NULL", "指数简称"),
    ("ths_code", "TEXT NOT NULL", "F10请求代码；未接入F10时为空"),
    ("market_id", "TEXT NOT NULL", "F10市场编号；未接入F10时为空"),
    ("table_name", "TEXT NOT NULL", "F10日频表；未接入F10时为空"),
    ("fund_code", "TEXT", "同花顺基金估值接口的 marketEvaluateID"),
    ("market_table", "TEXT", "market接口日频表；未接入market接口时为空"),
    ("category", "TEXT", "基金估值分类"),
    ("main_metric", "TEXT", "基金估值主指标 PE 或 PB"),
    ("market_metadata", "TEXT", "queryAll 指数资料及快照，JSON"),
    ("market_updated_at", "TEXT", "基金估值抓取时间，上海时区"),
)
VALUE_COLUMNS = tuple(name for name, _declaration, _comment in COLUMNS)
KEY = ("trade_date",)
CONSTRAINTS = ("PRIMARY KEY (trade_date)",)


class ThsIndex(NamedTuple):
    code: str
    name: str
    ths_code: str
    market: str


# The same digits can identify an equity in another market, e.g. 000922.
CSI1000 = ThsIndex("000852", "中证1000", "1B0852", "16")
INDICES = (
    ThsIndex("000001", "上证指数", "1A0001", "16"),
    ThsIndex("399001", "深证成指", "399001", "32"),
    ThsIndex("399006", "创业板指", "399006", "32"),
    ThsIndex("000688", "科创50", "1B0688", "16"),
    ThsIndex("000016", "上证50", "1B0016", "16"),
    ThsIndex("000300", "沪深300", "1B0300", "16"),
    ThsIndex("000905", "中证500", "1B0905", "16"),
    CSI1000,
    ThsIndex("932000", "中证2000", "932000", "120"),
    ThsIndex("000922", "中证红利", "000922", "120"),
    ThsIndex("HSTECH", "恒生科技", "HSTECH", "176"),
)
# 指数代码到日频表名的映射；完整身份信息写入 index_valuation_catalog。
TABLES = {
    "000001": "szzs_index_valuation_daily",
    "399001": "szcz_index_valuation_daily",
    "399006": "cyb_index_valuation_daily",
    "000688": "kc50_index_valuation_daily",
    "000016": "sz50_index_valuation_daily",
    "000300": "hs300_index_valuation_daily",
    "000905": "zz500_index_valuation_daily",
    "000852": "zz1000_index_valuation_daily",
    "932000": "zz2000_index_valuation_daily",
    "000922": "zzhl_index_valuation_daily",
    "HSTECH": "hstech_index_valuation_daily",
}
# HSTECH has a F10 series but no A-share constituents for the self-computed
# fallback. Keeping it out of fallback prevents another methodology entering
# its F10 table.
FALLBACK_CODES = frozenset(TABLES) - {"HSTECH"}


def table_name(index: ThsIndex) -> str:
    return TABLES[index.code]


def fetch_trend(
    transport: Requests, index: ThsIndex, metric: str,
) -> dict[date, float]:
    params = {
        "code": index.ths_code, "market": index.market, "type": "stock",
        "index_id": metric, "yearNum": 10,
    }
    label = f"同花顺{index.name} {metric.upper()}"
    try:
        payload = transport.get("ths", TREND_URL, params).json()
    except ValueError as error:
        raise DataUnavailable(f"{label} 响应无法解析") from error
    if not isinstance(payload, dict) or payload.get("status_code") != 0:
        message = payload.get("status_msg") if isinstance(payload, dict) else None
        raise DataUnavailable(f"{label} 请求失败：{message or '响应异常'}")
    data = payload.get("data")
    points = data.get("list") if isinstance(data, dict) else None
    if not isinstance(points, list) or not points:
        raise DataUnavailable(f"{label} 估值序列为空")
    values = {}
    for point in points:
        try:
            day = datetime.strptime(point["date"], "%Y%m%d").date()
            value = float(point["value"])
        except (ValueError, TypeError, KeyError) as error:
            raise DataUnavailable(f"{label} 记录无效：{point}") from error
        if day in values or not math.isfinite(value) or value <= 0:
            raise DataUnavailable(f"{label} 日期重复或数值异常：{day}")
        values[day] = value
    return values


def _table_exists(connection, table: str) -> bool:
    return connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table,),
    ).fetchone() is not None


def _assert_date_order(connection, table: str) -> None:
    previous = None
    for (trade_date,) in connection.execute(
        f"SELECT trade_date FROM {table} ORDER BY rowid"
    ):
        if previous is not None and trade_date <= previous:
            raise DataUnavailable(f"{table} 未按交易日期升序存放")
        previous = trade_date


def migrate_legacy_table(database: ExchangeDatabase) -> None:
    """Split the combined valuation table into one date-ordered table per index."""
    with database.connect() as connection:
        if not _table_exists(connection, LEGACY_TABLE):
            return
        unknown = [
            row[0] for row in connection.execute(
                f"SELECT DISTINCT index_code FROM {LEGACY_TABLE} ORDER BY index_code"
            )
            if row[0] not in TABLES
        ]
        if unknown:
            raise DataUnavailable(
                f"{LEGACY_TABLE} 含有未映射指数：{', '.join(unknown)}"
            )
        source_total = connection.execute(
            f"SELECT COUNT(*) FROM {LEGACY_TABLE}"
        ).fetchone()[0]
    names = ", ".join(VALUE_COLUMNS)
    for index in INDICES:
        table = table_name(index)
        database.ensure_table(table, COLUMNS, CONSTRAINTS)
        with database.connect() as connection:
            stored = connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            expected = connection.execute(
                f"SELECT COUNT(*) FROM {LEGACY_TABLE} WHERE index_code = ?",
                (index.code,),
            ).fetchone()[0]
            if stored == 0 and expected:
                connection.execute(
                    f"INSERT INTO {table} ({names}) "
                    f"SELECT {names} FROM {LEGACY_TABLE} "
                    "WHERE index_code = ? ORDER BY trade_date",
                    (index.code,),
                )
            copied = connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            if copied != expected:
                raise DataUnavailable(
                    f"{table} 行数 {copied} 与原表 {index.name} 的 {expected} 不一致"
                )
            mismatch = connection.execute(
                f"""
                SELECT COUNT(*) FROM (
                    SELECT {names} FROM {LEGACY_TABLE} WHERE index_code = ?
                    EXCEPT
                    SELECT {names} FROM {table}
                )
                """,
                (index.code,),
            ).fetchone()[0]
            extra = connection.execute(
                f"""
                SELECT COUNT(*) FROM (
                    SELECT {names} FROM {table}
                    EXCEPT
                    SELECT {names} FROM {LEGACY_TABLE} WHERE index_code = ?
                )
                """,
                (index.code,),
            ).fetchone()[0]
            if mismatch or extra:
                raise DataUnavailable(f"{table} 与原表 {index.name} 的估值记录不一致")
            _assert_date_order(connection, table)
    with database.connect() as connection:
        copied_total = sum(
            connection.execute(f"SELECT COUNT(*) FROM {table_name(index)}").fetchone()[0]
            for index in INDICES
        )
        if copied_total != source_total:
            raise DataUnavailable(
                f"拆表后合计 {copied_total} 行，与原表 {source_total} 行不一致"
            )
        connection.execute(f"DROP TABLE {LEGACY_TABLE}")
        connection.execute(
            f"DELETE FROM {COMMENT_TABLE} WHERE table_name = ?",
            (LEGACY_TABLE,),
        )


def ensure_schema(database: ExchangeDatabase) -> None:
    """Keep one catalog row per index and slim daily tables keyed by trade date."""
    migrate_legacy_table(database)
    # 指数身份放到一张目录表 index_valuation_catalog，每个宽基只保留一行。
    database.ensure_table(CATALOG_TABLE, CATALOG_COLUMNS)
    database.upsert(
        CATALOG_TABLE,
        [
            {
                "index_code": index.code,
                "index_name": index.name,
                "ths_code": index.ths_code,
                "market_id": index.market,
                "table_name": table_name(index),
            }
            for index in INDICES
        ],
        ("index_code",),
    )
    # 各宽基日频表只存 trade_date / pe_ttm / pb_mrq，身份信息见 index_valuation_catalog。
    for index in INDICES:
        table = table_name(index)
        database.ensure_table(table, COLUMNS, CONSTRAINTS)
        _ensure_nullable_metrics(database, table)


def _ensure_nullable_metrics(database: ExchangeDatabase, table: str) -> None:
    """Allow one-sided PE/PB days without rebuilding when already nullable."""
    with database.connect() as connection:
        flags = {
            row["name"]: row["notnull"]
            for row in connection.execute(f"PRAGMA table_info({table})")
        }
    if not flags.get("pe_ttm") and not flags.get("pb_mrq"):
        return
    temporary = f"{table}__nullable"
    with database.connect() as connection:
        connection.execute(f"DROP TABLE IF EXISTS {temporary}")
    database.ensure_table(temporary, COLUMNS, CONSTRAINTS)
    names = ", ".join(VALUE_COLUMNS)
    with database.connect() as connection:
        connection.execute(
            f"INSERT INTO {temporary} ({names}) "
            f"SELECT {names} FROM {table} ORDER BY trade_date"
        )
        connection.execute(f"DROP TABLE {table}")
        connection.execute(f"ALTER TABLE {temporary} RENAME TO {table}")
        connection.execute(
            f"DELETE FROM {COMMENT_TABLE} WHERE table_name = ?",
            (temporary,),
        )


def ingest_ths_valuation(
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
    closed_through = moment.date()
    if moment.time() < time(15, 5):
        closed_through -= timedelta(days=1)
    cutoff = min(end, closed_through)
    # 写入前确保目录表 index_valuation_catalog 与各宽基日频表结构就绪。
    ensure_schema(database)
    stored = {}
    for index in INDICES:
        table = table_name(index)
        with database.connect() as connection:
            for day, pe, pb in connection.execute(
                f"SELECT trade_date, pe_ttm, pb_mrq FROM {table}"
            ):
                stored[(index.code, day)] = (pe, pb)
    pending: dict[str, list[dict[str, Any]]] = {index.code: [] for index in INDICES}
    from .ths_valuation_fallback import compute_fallback_valuation
    for index in INDICES:
        pe: dict[date, float] = {}
        pb: dict[date, float] = {}
        failures = []
        try:
            pe = fetch_trend(transport, index, "pe")
        except (DataUnavailable, OSError, ValueError, RequestException) as error:
            failures.append(f"PE: {error}")
        try:
            pb = fetch_trend(transport, index, "pb")
        except (DataUnavailable, OSError, ValueError, RequestException) as error:
            failures.append(f"PB: {error}")
        if failures and not pe and not pb:
            LOG.warning(
                "同花顺%s F10估值不可用：%s",
                index.name,
                "；".join(failures),
            )
            if index.code not in FALLBACK_CODES:
                continue
            day_key = cutoff.isoformat()
            if (index.code, day_key) in stored:
                LOG.info(
                    "同花顺%s不可用，但 %s 已有入库记录，保留原值",
                    index.name, day_key,
                )
                continue
            pe_ttm, pb_mrq = compute_fallback_valuation(transport, index, cutoff)
            pending[index.code].append({
                "trade_date": day_key, "pe_ttm": pe_ttm, "pb_mrq": pb_mrq,
            })
            continue
        if failures:
            LOG.warning(
                "同花顺%s F10仅取得部分指标：%s",
                index.name,
                "；".join(failures),
            )
        pe_days = {day for day in pe if day <= cutoff}
        pb_days = {day for day in pb if day <= cutoff}
        for day in sorted(pe_days | pb_days):
            key = (index.code, day.isoformat())
            values = (pe.get(day), pb.get(day))
            if not refresh and stored.get(key) == values:
                continue
            # 日频行不写指数身份，身份由 index_valuation_catalog 提供。
            pending[index.code].append({
                "trade_date": day.isoformat(),
                "pe_ttm": values[0],
                "pb_mrq": values[1],
            })
    # Validate every pair before one atomic write. Retain data outside the rolling window.
    written = 0
    for index in INDICES:
        written += database.upsert(table_name(index), pending[index.code], KEY)
    first = last = None
    count = 0
    with database.connect() as connection:
        for index in INDICES:
            table = table_name(index)
            start, stop, rows = connection.execute(
                f"SELECT MIN(trade_date), MAX(trade_date), COUNT(*) FROM {table}"
            ).fetchone()
            count += rows
            if start and (first is None or start < first):
                first = start
            if stop and (last is None or stop > last):
                last = stop
            _assert_date_order(connection, table)
    if not count:
        raise DataUnavailable(f"同花顺和自算兜底都没有截至 {cutoff} 的指数估值")
    return {
        "dataset": "ths-valuation",
        "table": ",".join(table_name(index) for index in INDICES),
        "database": str(database.path),
        "start": first, "end": last, "rows": count, "upserted": written,
    }
