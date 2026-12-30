"""Long-term A-share daily quotes stored in a separate SQLite database."""

from __future__ import annotations

import json
import logging
import math
import re
import sqlite3
import warnings
from bisect import bisect_right
from collections.abc import Mapping, Sequence
from contextlib import closing
from datetime import date, datetime
from datetime import time as clock_time
from pathlib import Path
from typing import Any
from uuid import uuid4

import akshare as ak

from ..models import SHANGHAI, DataUnavailable, compact
from ..providers import TENCENT_QUOTE, Requests, tencent_quotes
from .database import COMMENT_TABLE, ExchangeDatabase

LOG = logging.getLogger(__name__)
DATABASE_NAME = "quotes.sqlite3"
TABLE = "a_share_daily_raw"
SECURITY_TABLE = "a_share_security"
PROGRESS_TABLE = "quote_backfill_progress"
RUN_TABLE = "quote_ingest_run"
FACTOR_TABLE = "a_share_adjustment_factor"
FACTOR_REVISION_TABLE = "a_share_factor_revision"
LATEST_FACTOR_TABLE = "a_share_latest_factor"
HFQ_VIEW = "a_share_hfq_daily"
QFQ_VIEW = "a_share_qfq_daily"

QUOTE_COLUMNS = (
    ("trade_date", "TEXT NOT NULL", "交易日期"),
    ("symbol", "TEXT NOT NULL", "证券代码，带sh/sz/bj市场前缀"),
    ("open_cny", "REAL", "不复权开盘价，单位元"),
    ("high_cny", "REAL", "不复权最高价，单位元"),
    ("low_cny", "REAL", "不复权最低价，单位元"),
    ("close_cny", "REAL NOT NULL", "不复权收盘价，单位元"),
    ("change_pct", "REAL", "按相邻交易日后复权收盘价计算的涨跌幅，单位%"),
    ("volume_shares", "INTEGER", "成交量，单位股"),
    ("turnover_cny", "REAL", "成交额，单位元"),
    ("turnover_rate_pct", "REAL", "换手率，单位%；来源未提供时为空"),
    ("outstanding_shares", "REAL", "来源提供的流通股本口径，单位股；部分证券可能为空"),
    ("hfq_factor", "REAL", "该交易日生效的累计后复权因子；缺失时为NULL"),
    ("market_cap_cny", "REAL", "总市值，单位元；历史回补源未提供，日常快照可补"),
    ("source", "TEXT NOT NULL", "数据来源"),
)

FACTOR_COLUMNS = (
    ("symbol", "TEXT NOT NULL", "证券代码，带市场前缀"),
    ("effective_date", "TEXT NOT NULL", "累计后复权因子生效日期"),
    ("hfq_factor", "REAL NOT NULL", "累计后复权因子，后复权价=不复权价×因子"),
    ("source", "TEXT NOT NULL", "因子来源"),
    ("updated_at", "TEXT NOT NULL", "最近核对时间"),
)

FACTOR_REVISION_COLUMNS = (
    ("symbol", "TEXT NOT NULL", "证券代码，带市场前缀"),
    ("effective_date", "TEXT NOT NULL", "被替换因子的生效日期"),
    ("hfq_factor", "REAL NOT NULL", "上游修订前的累计后复权因子"),
    ("source", "TEXT NOT NULL", "旧因子来源"),
    ("superseded_at", "TEXT NOT NULL", "发现该修订的时间"),
)

LATEST_FACTOR_COLUMNS = (
    ("symbol", "TEXT NOT NULL PRIMARY KEY", "证券代码，带市场前缀"),
    ("effective_date", "TEXT NOT NULL", "最新累计后复权因子生效日期"),
    ("hfq_factor", "REAL NOT NULL", "最新累计后复权因子"),
    ("source", "TEXT NOT NULL", "因子来源"),
    ("updated_at", "TEXT NOT NULL", "最近更新时间"),
)

SECURITY_COLUMNS = (
    ("symbol", "TEXT NOT NULL PRIMARY KEY", "证券代码，带sh/sz/bj市场前缀"),
    ("code", "TEXT NOT NULL", "六位证券代码"),
    ("exchange", "TEXT NOT NULL", "交易所：sse/szse/bse"),
    ("name", "TEXT NOT NULL", "证券简称"),
    ("list_date", "TEXT", "上市日期"),
    ("delist_date", "TEXT", "退市日期；退市证券不纳入本库"),
    ("active", "INTEGER NOT NULL", "是否仍在上市：1是0否"),
    ("source", "TEXT NOT NULL", "证券目录来源"),
    ("updated_at", "TEXT NOT NULL", "最近更新时间"),
)

PROGRESS_COLUMNS = (
    ("symbol", "TEXT NOT NULL PRIMARY KEY", "证券代码，带市场前缀"),
    ("status", "TEXT NOT NULL", "状态：complete或error"),
    ("source", "TEXT NOT NULL", "最近一次历史数据来源"),
    ("rows", "INTEGER NOT NULL", "本次写入的记录数"),
    ("first_date", "TEXT", "该证券最早保存日期"),
    ("last_date", "TEXT", "该证券最新保存日期"),
    ("updated_at", "TEXT NOT NULL", "最近更新时间"),
    ("error", "TEXT", "失败原因"),
)

RUN_COLUMNS = (
    ("run_id", "TEXT NOT NULL PRIMARY KEY", "本次任务随机标识"),
    ("started_at", "TEXT NOT NULL", "开始时间"),
    ("finished_at", "TEXT NOT NULL", "结束时间"),
    ("end_date", "TEXT NOT NULL", "本次请求的最新日期"),
    ("refresh", "INTEGER NOT NULL", "是否全量重抓：1是0否"),
    ("status", "TEXT NOT NULL", "任务状态：complete或partial"),
    ("requested", "INTEGER NOT NULL", "计划处理的证券数"),
    ("succeeded", "INTEGER NOT NULL", "本次成功证券数"),
    ("failed", "INTEGER NOT NULL", "本次失败证券数"),
    ("rows", "INTEGER NOT NULL", "本次写入记录数"),
)

SINA_COLUMNS = (
    "trade_date",
    "symbol",
    "open_cny",
    "high_cny",
    "low_cny",
    "close_cny",
    "change_pct",
    "volume_shares",
    "turnover_cny",
    "turnover_rate_pct",
    "outstanding_shares",
    "hfq_factor",
    "market_cap_cny",
    "source",
)


def _as_date(value: object) -> date | None:
    if value is None:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def _finite(value: object) -> float | None:
    if value is None or value in ("", "-", "--"):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _effective_factor(
    day: date, factor_days: Sequence[date], factor_values: Sequence[float]
) -> tuple[float, date]:
    position = bisect_right(factor_days, day) - 1
    if position < 0:
        raise ValueError(f"{day} 之前没有后复权因子")
    return factor_values[position], factor_days[position]


def _factor_map(
    symbol: str, factors: Any, *, required: bool = True
) -> dict[date, float]:
    factor_by_day: dict[date, float] = {}
    if factors is not None and not factors.empty:
        factor_columns = set(factors.columns)
        if {"date", "hfq_factor"} <= factor_columns:
            for item in factors[["date", "hfq_factor"]].itertuples(
                index=False, name=None
            ):
                day = _as_date(item[0])
                factor = _finite(item[1])
                if day is None or factor is None or factor <= 0:
                    continue
                factor_by_day[day] = factor
    if required and not factor_by_day:
        raise DataUnavailable(f"{symbol} 没有可用的后复权因子")
    return factor_by_day


def parse_sina_factors(
    symbol: str,
    factors: Any,
    observed_at: datetime,
) -> list[dict[str, Any]]:
    source = "sina"
    timestamp = observed_at.isoformat(timespec="seconds")
    return [
        {
            "symbol": symbol,
            "effective_date": day.isoformat(),
            "hfq_factor": factor,
            "source": source,
            "updated_at": timestamp,
        }
        for day, factor in sorted(_factor_map(symbol, factors).items())
    ]


def parse_sina_quotes(
    symbol: str,
    raw: Any,
    factors: Any,
    end: date,
) -> list[dict[str, Any]]:
    """Keep raw prices while recording the effective cumulative hfq factor."""
    factor_by_day = _factor_map(symbol, factors, required=False)
    factor_days = sorted(factor_by_day)
    factor_values = [factor_by_day[day] for day in factor_days]
    bars: dict[date, dict[str, Any]] = {}
    for item in raw.to_dict("records"):
        day = _as_date(item.get("date"))
        if day is None or day > end:
            continue
        prices = [
            _finite(item.get(name))
            for name in ("open", "high", "low", "close")
        ]
        if any(price is None or price <= 0 for price in prices):
            continue
        if factor_by_day:
            factor, effective_date = _effective_factor(
                day, factor_days, factor_values
            )
        else:
            factor, effective_date = None, None
        volume = _finite(item.get("volume"))
        turnover = _finite(item.get("turnover"))
        outstanding = _finite(item.get("outstanding_share"))
        bars[day] = {
            "trade_date": day.isoformat(),
            "symbol": symbol,
            "open_cny": prices[0],
            "high_cny": prices[1],
            "low_cny": prices[2],
            "close_cny": prices[3],
            "change_pct": None,
            "volume_shares": (
                round(volume) if volume is not None and volume >= 0 else None
            ),
            "turnover_cny": _finite(item.get("amount")),
            "turnover_rate_pct": (
                round(turnover * 100, 6)
                if turnover is not None and turnover >= 0
                else None
            ),
            "outstanding_shares": (
                outstanding if outstanding is not None and outstanding >= 0 else None
            ),
            "hfq_factor": factor,
            "factor_effective_date": (
                effective_date.isoformat() if effective_date else None
            ),
            "market_cap_cny": None,
            "source": "sina",
        }

    rows = [bars[day] for day in sorted(bars)]
    previous_close = None
    for row in rows:
        factor = row["hfq_factor"]
        adjusted_close = (
            row["close_cny"] * factor if factor is not None else None
        )
        if adjusted_close is not None and previous_close not in (None, 0):
            row["change_pct"] = round(
                (adjusted_close / previous_close - 1) * 100, 6
            )
        previous_close = adjusted_close
    return rows


def _quote_create_sql(table_name: str = TABLE) -> str:
    body = []
    for name, declaration, comment in QUOTE_COLUMNS:
        body.append(f"{name} {declaration}, -- {comment}")
    body.append("PRIMARY KEY (trade_date, symbol)")
    return f"CREATE TABLE IF NOT EXISTS {table_name} (\n    " + "\n    ".join(
        body
    ) + "\n) WITHOUT ROWID"


def _migrate_nullable_factor(connection: sqlite3.Connection) -> None:
    columns = {
        row["name"]: row
        for row in connection.execute(f"PRAGMA table_info({TABLE})")
    }
    factor = columns.get("hfq_factor")
    if factor is None or not factor["notnull"]:
        return
    connection.execute("PRAGMA journal_mode = DELETE")
    connection.execute("BEGIN IMMEDIATE")
    temporary = f"{TABLE}__nullable"
    try:
        connection.execute(f"DROP TABLE IF EXISTS {temporary}")
        connection.execute(_quote_create_sql(temporary))
        names = ", ".join(name for name, _declaration, _comment in QUOTE_COLUMNS)
        connection.execute(
            f"INSERT INTO {temporary} ({names}) SELECT {names} FROM {TABLE}"
        )
        connection.execute(f"DROP VIEW IF EXISTS {HFQ_VIEW}")
        connection.execute(f"DROP VIEW IF EXISTS {QFQ_VIEW}")
        connection.execute(f"DROP TABLE {TABLE}")
        connection.execute(f"ALTER TABLE {temporary} RENAME TO {TABLE}")
    except Exception:
        connection.rollback()
        raise
    connection.commit()
    connection.execute("VACUUM")


def initialize_quotes_database(database: ExchangeDatabase) -> None:
    database.ensure_table(SECURITY_TABLE, SECURITY_COLUMNS)
    database.ensure_table(PROGRESS_TABLE, PROGRESS_COLUMNS)
    database.ensure_table(RUN_TABLE, RUN_COLUMNS)
    database.ensure_table(
        FACTOR_TABLE,
        FACTOR_COLUMNS,
        ("PRIMARY KEY (symbol, effective_date)",),
    )
    database.ensure_table(
        FACTOR_REVISION_TABLE,
        FACTOR_REVISION_COLUMNS,
        ("PRIMARY KEY (symbol, effective_date, superseded_at)",),
    )
    database.ensure_table(LATEST_FACTOR_TABLE, LATEST_FACTOR_COLUMNS)
    with database.connect() as connection:
        _migrate_nullable_factor(connection)
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("PRAGMA synchronous = NORMAL")
        connection.execute("PRAGMA user_version = 2")
        connection.execute(_quote_create_sql())
        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_a_share_daily_raw_symbol_date
            ON a_share_daily_raw (symbol, trade_date)
            """
        )
        connection.execute("DROP VIEW IF EXISTS a_share_unadjusted_daily")
        connection.execute(f"DROP VIEW IF EXISTS {HFQ_VIEW}")
        connection.execute(
            f"""
            CREATE VIEW {HFQ_VIEW} AS
            SELECT
                trade_date,
                symbol,
                round(open_cny * hfq_factor, 2) AS open_cny,
                round(high_cny * hfq_factor, 2) AS high_cny,
                round(low_cny * hfq_factor, 2) AS low_cny,
                round(close_cny * hfq_factor, 2) AS close_cny,
                change_pct,
                volume_shares,
                turnover_cny,
                turnover_rate_pct,
                outstanding_shares,
                hfq_factor,
                market_cap_cny,
                source
            FROM a_share_daily_raw
            WHERE hfq_factor IS NOT NULL
            """
        )
        connection.execute(f"DROP VIEW IF EXISTS {QFQ_VIEW}")
        connection.execute(
            f"""
            CREATE VIEW {QFQ_VIEW} AS
            SELECT
                r.trade_date,
                r.symbol,
                round(r.open_cny * r.hfq_factor / l.hfq_factor, 2) AS open_cny,
                round(r.high_cny * r.hfq_factor / l.hfq_factor, 2) AS high_cny,
                round(r.low_cny * r.hfq_factor / l.hfq_factor, 2) AS low_cny,
                round(r.close_cny * r.hfq_factor / l.hfq_factor, 2) AS close_cny,
                r.change_pct,
                r.volume_shares,
                r.turnover_cny,
                r.turnover_rate_pct,
                r.outstanding_shares,
                r.hfq_factor,
                l.effective_date AS qfq_anchor_date,
                r.market_cap_cny,
                r.source
            FROM a_share_daily_raw AS r
            JOIN a_share_latest_factor AS l ON l.symbol = r.symbol
            WHERE r.hfq_factor IS NOT NULL
            """
        )
        connection.executemany(
            f"""
            INSERT INTO {COMMENT_TABLE} (table_name, column_name, comment)
            VALUES (?, ?, ?)
            ON CONFLICT (table_name, column_name) DO UPDATE SET comment = excluded.comment
            """,
            [(TABLE, name, comment) for name, _declaration, comment in QUOTE_COLUMNS],
        )
        connection.executemany(
            f"""
            INSERT INTO {COMMENT_TABLE} (table_name, column_name, comment)
            VALUES (?, ?, ?)
            ON CONFLICT (table_name, column_name) DO UPDATE SET comment = excluded.comment
            """,
            [
                (HFQ_VIEW, "trade_date", "交易日期"),
                (HFQ_VIEW, "symbol", "证券代码，带市场前缀"),
                (HFQ_VIEW, "open_cny", "后复权开盘价，单位元"),
                (HFQ_VIEW, "high_cny", "后复权最高价，单位元"),
                (HFQ_VIEW, "low_cny", "后复权最低价，单位元"),
                (HFQ_VIEW, "close_cny", "后复权收盘价，单位元"),
                (HFQ_VIEW, "change_pct", "按相邻交易日后复权收盘价计算的涨跌幅，单位%"),
                (HFQ_VIEW, "volume_shares", "成交量，单位股"),
                (HFQ_VIEW, "turnover_cny", "成交额，单位元"),
                (HFQ_VIEW, "turnover_rate_pct", "换手率，单位%"),
                (HFQ_VIEW, "outstanding_shares", "来源提供的流通股本口径，单位股"),
                (HFQ_VIEW, "hfq_factor", "当日累计后复权因子"),
                (HFQ_VIEW, "market_cap_cny", "总市值，单位元"),
                (HFQ_VIEW, "source", "原始行情来源"),
            ],
        )
        connection.executemany(
            f"""
            INSERT INTO {COMMENT_TABLE} (table_name, column_name, comment)
            VALUES (?, ?, ?)
            ON CONFLICT (table_name, column_name) DO UPDATE SET comment = excluded.comment
            """,
            [
                (QFQ_VIEW, "trade_date", "交易日期"),
                (QFQ_VIEW, "symbol", "证券代码，带市场前缀"),
                (QFQ_VIEW, "open_cny", "以最新累计因子为基准的前复权开盘价，单位元"),
                (QFQ_VIEW, "high_cny", "以最新累计因子为基准的前复权最高价，单位元"),
                (QFQ_VIEW, "low_cny", "以最新累计因子为基准的前复权最低价，单位元"),
                (QFQ_VIEW, "close_cny", "以最新累计因子为基准的前复权收盘价，单位元"),
                (QFQ_VIEW, "change_pct", "按相邻交易日后复权收盘价计算的涨跌幅，单位%"),
                (QFQ_VIEW, "volume_shares", "成交量，单位股"),
                (QFQ_VIEW, "turnover_cny", "成交额，单位元"),
                (QFQ_VIEW, "turnover_rate_pct", "换手率，单位%"),
                (QFQ_VIEW, "outstanding_shares", "来源提供的流通股本口径，单位股"),
                (QFQ_VIEW, "hfq_factor", "当日累计后复权因子"),
                (QFQ_VIEW, "qfq_anchor_date", "当前前复权基准交易日"),
                (QFQ_VIEW, "market_cap_cny", "总市值，单位元"),
                (QFQ_VIEW, "source", "原始行情来源"),
            ],
        )


def _prefix_code(code: object) -> str | None:
    value = str(code or "").strip().zfill(6)
    if not re.fullmatch(r"\d{6}", value):
        return None
    if value.startswith("6"):
        return f"sh{value}"
    if value.startswith(("0", "3")):
        return f"sz{value}"
    if value.startswith(("4", "8", "9")):
        return f"bj{value}"
    return None


def _security_row(
    code: object,
    name: object,
    list_date: object,
    active: int,
    source: str,
    delist_date: object = None,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    symbol = _prefix_code(code)
    if symbol is None or not str(name or "").strip():
        return None
    exchange = {"sh": "sse", "sz": "szse", "bj": "bse"}[symbol[:2]]
    listed = _as_date(list_date)
    delisted = _as_date(delist_date)
    updated = (now or datetime.now().astimezone()).isoformat(timespec="seconds")
    return {
        "symbol": symbol,
        "code": symbol[2:],
        "exchange": exchange,
        "name": str(name).strip(),
        "list_date": listed.isoformat() if listed else None,
        "delist_date": delisted.isoformat() if delisted else None,
        "active": active,
        "source": source,
        "updated_at": updated,
    }


def _official_active_rows(
    sh_main: Any,
    sh_star: Any,
    sz_a: Any,
    bj: Any,
    now: datetime,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    specifications = (
        (sh_main, "证券代码", "证券简称", "上市日期", "sse"),
        (sh_star, "证券代码", "证券简称", "上市日期", "sse"),
        (sz_a, "A股代码", "A股简称", "A股上市日期", "szse"),
        (bj, "证券代码", "证券简称", "上市日期", "bse"),
    )
    for frame, code_column, name_column, date_column, source in specifications:
        if frame is None or frame.empty or code_column not in frame:
            continue
        for item in frame.to_dict("records"):
            row = _security_row(
                item.get(code_column),
                item.get(name_column),
                item.get(date_column),
                1,
                f"{source}_list",
                now=now,
            )
            if row is not None:
                rows.append(row)
    return rows


def _cached_snapshot_rows(state_dir: Path, now: datetime) -> list[dict[str, Any]]:
    path = state_dir / "market.sqlite3"
    if not path.exists():
        return []
    try:
        with closing(sqlite3.connect(path, timeout=10)) as connection:
            row = connection.execute(
                """
                SELECT payload FROM cache
                WHERE kind = 'snapshot'
                ORDER BY key DESC
                LIMIT 1
                """
            ).fetchone()
        if row is None:
            return []
        payload = json.loads(row[0])
    except (OSError, sqlite3.Error, ValueError, TypeError) as error:
        LOG.warning("Unable to read cached market snapshot securities: %s", error)
        return []
    rows = []
    source = str(payload.get("source") or "snapshot")
    for quote in payload.get("quotes") or []:
        symbol = str(quote.get("symbol") or "").lower()
        if not re.fullmatch(r"(?:sh|sz|bj)\d{6}", symbol):
            continue
        row = _security_row(
            symbol[2:],
            quote.get("name"),
            None,
            1,
            f"{source}_snapshot",
            now=now,
        )
        if row is not None:
            rows.append(row)
    return rows


def _saved_security_rows(database: ExchangeDatabase) -> list[dict[str, Any]]:
    with database.connect() as connection:
        return [
            dict(row)
            for row in connection.execute(
                f"""
                SELECT symbol, code, exchange, name, list_date, delist_date,
                       active, source, updated_at
                FROM {SECURITY_TABLE}
                """
            )
        ]


def _fetch_catalog(
    transport: Requests,
    source: str,
    operation: Any,
    label: str,
) -> Any | None:
    for attempt in range(2):
        try:
            return transport.call(source, operation)
        except DataUnavailable as error:
            if attempt == 1 or "cooling down" in str(error).lower():
                LOG.warning("%s unavailable: %s", label, error)
                return None
            LOG.warning("%s unavailable, retrying once: %s", label, error)
    return None


def _delete_quote_symbols(
    database: ExchangeDatabase, symbols: Sequence[str]
) -> None:
    unique = sorted(set(symbols))
    if not unique:
        return
    with database.connect() as connection:
        connection.execute(
            "CREATE TEMP TABLE delete_symbols (symbol TEXT PRIMARY KEY) WITHOUT ROWID"
        )
        connection.executemany(
            "INSERT INTO delete_symbols (symbol) VALUES (?)",
            [(symbol,) for symbol in unique],
        )
        for table in (
            TABLE,
            FACTOR_TABLE,
            FACTOR_REVISION_TABLE,
            LATEST_FACTOR_TABLE,
            PROGRESS_TABLE,
            SECURITY_TABLE,
        ):
            connection.execute(
                f"DELETE FROM {table} WHERE symbol IN (SELECT symbol FROM delete_symbols)"
            )
        connection.execute("DROP TABLE delete_symbols")


def refresh_securities(
    database: ExchangeDatabase,
    transport: Requests,
    now: datetime,
    *,
    refresh_lists: bool = False,
) -> dict[str, dict[str, Any]]:
    loaded: list[dict[str, Any]] = _saved_security_rows(database)
    saved_symbols = {row["symbol"] for row in loaded}
    cached = _cached_snapshot_rows(database.path.parent, now)
    loaded.extend(cached)
    active_symbols = {row["symbol"] for row in cached if row["active"]}
    if refresh_lists or not any(row["active"] for row in loaded):
        calls = (
            ("sse", lambda: ak.stock_info_sh_name_code(symbol="主板A股"), "上交所主板目录"),
            ("sse", lambda: ak.stock_info_sh_name_code(symbol="科创板"), "上交所科创板目录"),
            ("szse", ak.stock_info_sz_name_code, "深交所目录"),
            ("bse", ak.stock_info_bj_name_code, "北交所目录"),
        )
        frames = [
            _fetch_catalog(transport, source, operation, label)
            for source, operation, label in calls
        ]
        official_rows = _official_active_rows(*frames, now)
        active_symbols.update(row["symbol"] for row in official_rows)
        loaded.extend(official_rows)

    inactive = sorted(
        row["symbol"] for row in loaded if not row["active"]
    )
    stale = (
        sorted(saved_symbols - active_symbols)
        if len(active_symbols) >= 4000
        else []
    )
    _delete_quote_symbols(database, [*inactive, *stale])
    removed = set(inactive) | set(stale)

    combined: dict[str, dict[str, Any]] = {}
    for row in loaded:
        if row["symbol"] in removed:
            continue
        current = combined.get(row["symbol"])
        if current is None:
            combined[row["symbol"]] = row
            continue
        merged = {**current, **row}
        if row.get("list_date") is None:
            merged["list_date"] = current.get("list_date")
        if row.get("delist_date") is None:
            merged["delist_date"] = current.get("delist_date")
        combined[row["symbol"]] = merged
    rows = sorted(combined.values(), key=lambda item: item["symbol"])
    if rows:
        database.upsert(SECURITY_TABLE, rows, ("symbol",))
    return combined


def _pending_symbols(
    database: ExchangeDatabase,
    securities: Mapping[str, Mapping[str, Any]],
    refresh: bool,
) -> list[str]:
    if refresh:
        return sorted(securities)
    with database.connect() as connection:
        complete = {
            row["symbol"]
            for row in connection.execute(
                f"""
                SELECT symbol FROM {PROGRESS_TABLE}
                WHERE status = 'complete' AND error IS NULL
                """
            )
        }
    return sorted(set(securities) - complete)


def _store_factor_rows(
    connection: sqlite3.Connection,
    rows: Sequence[Mapping[str, Any]],
) -> None:
    if not rows:
        return
    symbol = rows[0]["symbol"]
    existing = {
        row["effective_date"]: dict(row)
        for row in connection.execute(
            f"""
            SELECT effective_date, hfq_factor, source
            FROM {FACTOR_TABLE}
            WHERE symbol = ?
            """,
            (symbol,),
        )
    }
    for row in rows:
        previous = existing.get(row["effective_date"])
        if previous is not None and abs(
            previous["hfq_factor"] - row["hfq_factor"]
        ) > 1e-12:
            connection.execute(
                f"""
                INSERT OR REPLACE INTO {FACTOR_REVISION_TABLE} (
                    symbol, effective_date, hfq_factor, source, superseded_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    symbol,
                    previous["effective_date"],
                    previous["hfq_factor"],
                    previous["source"],
                    row["updated_at"],
                ),
            )
    connection.executemany(
        f"""
        INSERT INTO {FACTOR_TABLE} (
            symbol, effective_date, hfq_factor, source, updated_at
        ) VALUES (?, ?, ?, ?, ?)
        ON CONFLICT (symbol, effective_date) DO UPDATE SET
            hfq_factor = excluded.hfq_factor,
            source = excluded.source,
            updated_at = excluded.updated_at
        """,
        [
            (
                row["symbol"],
                row["effective_date"],
                row["hfq_factor"],
                row["source"],
                row["updated_at"],
            )
            for row in rows
        ],
    )


def _store_latest_factor(
    connection: sqlite3.Connection,
    symbol: str,
    factor: float,
    effective_date: str,
    source: str,
    updated_at: str,
) -> None:
    connection.execute(
        f"""
        INSERT INTO {LATEST_FACTOR_TABLE} (
            symbol, effective_date, hfq_factor, source, updated_at
        ) VALUES (?, ?, ?, ?, ?)
        ON CONFLICT (symbol) DO UPDATE SET
            effective_date = excluded.effective_date,
            hfq_factor = excluded.hfq_factor,
            source = excluded.source,
            updated_at = excluded.updated_at
        """,
        (symbol, effective_date, factor, source, updated_at),
    )


def _rebuild_latest_factors(connection: sqlite3.Connection) -> None:
    connection.execute(f"DELETE FROM {LATEST_FACTOR_TABLE}")
    connection.execute(
        f"""
        INSERT INTO {LATEST_FACTOR_TABLE} (
            symbol, effective_date, hfq_factor, source, updated_at
        )
        SELECT
            latest.symbol,
            factor.effective_date,
            factor.hfq_factor,
            factor.source,
            factor.updated_at
        FROM (
            SELECT symbol, max(trade_date) AS last_date
            FROM {TABLE}
            WHERE hfq_factor IS NOT NULL
            GROUP BY symbol
        ) AS latest
        JOIN {FACTOR_TABLE} AS factor
          ON factor.symbol = latest.symbol
        WHERE factor.effective_date = (
            SELECT max(candidate.effective_date)
            FROM {FACTOR_TABLE} AS candidate
            WHERE candidate.symbol = latest.symbol
              AND candidate.effective_date <= latest.last_date
        )
        """
    )


def _upsert_quote_rows(
    connection: sqlite3.Connection, rows: Sequence[Mapping[str, Any]]
) -> None:
    columns = ", ".join(SINA_COLUMNS)
    placeholders = ", ".join("?" for _ in SINA_COLUMNS)
    updates = ", ".join(
        f"{column} = excluded.{column}"
        for column in SINA_COLUMNS
        if column not in ("trade_date", "symbol", "market_cap_cny")
    )
    sql = f"""
        INSERT INTO {TABLE} ({columns})
        VALUES ({placeholders})
        ON CONFLICT (trade_date, symbol) DO UPDATE SET
            {updates},
            market_cap_cny = COALESCE(
                excluded.market_cap_cny, {TABLE}.market_cap_cny
            )
    """
    connection.executemany(
        sql,
        [tuple(row[column] for column in SINA_COLUMNS) for row in rows],
    )


def _store_progress(
    database: ExchangeDatabase,
    symbol: str,
    status: str,
    source: str,
    rows: int,
    first_date: str | None,
    last_date: str | None,
    error: str | None,
    now: datetime,
) -> None:
    database.upsert(
        PROGRESS_TABLE,
        [
            {
                "symbol": symbol,
                "status": status,
                "source": source,
                "rows": rows,
                "first_date": first_date,
                "last_date": last_date,
                "updated_at": now.isoformat(timespec="seconds"),
                "error": error[:1000] if error else None,
            }
        ],
        ("symbol",),
    )


def _load_sina_history(
    transport: Requests,
    symbol: str,
    start: date,
    end: date,
) -> tuple[Any, Any, str | None]:
    def load() -> tuple[Any, Any, str | None]:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            raw = ak.stock_zh_a_hist_sina(
                symbol=symbol,
                start_date=compact(start),
                end_date=compact(end),
                adjust="",
            )
            try:
                factors = ak.stock_zh_a_hist_sina(
                    symbol=symbol,
                    start_date="19900101",
                    end_date=compact(end),
                    adjust="hfq-factor",
                )
            except (ValueError, TypeError, KeyError) as error:
                return raw, None, str(error)
        return raw, factors, None

    return transport.call("sina", load)


def ingest_a_share_quotes(
    database: ExchangeDatabase,
    transport: Requests,
    end: date,
    refresh: bool = False,
    now: datetime | None = None,
    *,
    symbols: Sequence[str] | None = None,
) -> dict[str, Any]:
    initialize_quotes_database(database)
    now = now or datetime.now(SHANGHAI)
    securities = refresh_securities(database, transport, now, refresh_lists=refresh)
    if not securities:
        raise DataUnavailable("A股证券目录为空，无法回补逐股行情")
    pending = (
        sorted(set(symbols) & securities.keys())
        if symbols is not None
        else _pending_symbols(database, securities, refresh)
    )
    run_id = uuid4().hex
    started_at = now.isoformat(timespec="seconds")
    succeeded = failed = written = 0
    consecutive_failures = 0
    stopped = False

    for index, symbol in enumerate(pending, start=1):
        listed = securities[symbol].get("list_date")
        start = date.fromisoformat(listed) if listed else date(1990, 1, 1)
        try:
            raw, factors, factor_error = _load_sina_history(
                transport, symbol, start, end
            )
            factor_rows = (
                parse_sina_factors(symbol, factors, now)
                if factors is not None
                else []
            )
            rows = parse_sina_quotes(symbol, raw, factors, end)
            if not rows:
                raise DataUnavailable(f"{symbol} 在截止日前没有行情")
            with database.connect() as connection:
                if factor_rows:
                    connection.execute(
                        f"""
                        DELETE FROM {FACTOR_TABLE}
                        WHERE symbol = ? AND source LIKE '%_snapshot_derived'
                        """,
                        (symbol,),
                    )
                    _store_factor_rows(connection, factor_rows)
                _upsert_quote_rows(connection, rows)
                if factor_error:
                    connection.execute(
                        f"""
                        DELETE FROM {FACTOR_TABLE}
                        WHERE symbol = ? AND source LIKE '%_snapshot_derived'
                        """,
                        (symbol,),
                    )
                    connection.execute(
                        f"""
                        DELETE FROM {LATEST_FACTOR_TABLE}
                        WHERE symbol = ? AND source LIKE '%_snapshot_derived'
                        """,
                        (symbol,),
                    )
                if rows[-1]["hfq_factor"] is not None:
                    _store_latest_factor(
                        connection,
                        symbol,
                        rows[-1]["hfq_factor"],
                        rows[-1]["factor_effective_date"],
                        "sina",
                        now.isoformat(timespec="seconds"),
                    )
            if factor_error:
                _store_progress(
                    database,
                    symbol,
                    "error",
                    "sina",
                    len(rows),
                    rows[0]["trade_date"],
                    rows[-1]["trade_date"],
                    f"已保存不复权原始行情，但后复权因子不可用：{factor_error}",
                    now,
                )
                failed += 1
            else:
                _store_progress(
                    database,
                    symbol,
                    "complete",
                    "sina",
                    len(rows),
                    rows[0]["trade_date"],
                    rows[-1]["trade_date"],
                    None,
                    now,
                )
                succeeded += 1
            written += len(rows)
            consecutive_failures = 0 if not factor_error else consecutive_failures
        except (DataUnavailable, ValueError, TypeError, KeyError) as error:
            message = str(error)
            _store_progress(
                database,
                symbol,
                "error",
                "sina",
                0,
                None,
                None,
                message,
                now,
            )
            failed += 1
            consecutive_failures += 1
            LOG.warning("A-share quote %s failed: %s", symbol, message)
            if "cooling down" in message.lower() or consecutive_failures >= 10:
                LOG.error("Stopping quote backfill after %s consecutive failures", consecutive_failures)
                stopped = True
                break
        if index == 1 or index % 50 == 0 or index == len(pending):
            LOG.info(
                "Quote backfill %s/%s: %s succeeded, %s failed, %s rows",
                index,
                len(pending),
                succeeded,
                failed,
                written,
            )

    finished_at = datetime.now().astimezone().isoformat(timespec="seconds")
    status = "complete" if not failed and not stopped else "partial"
    database.upsert(
        RUN_TABLE,
        [
            {
                "run_id": run_id,
                "started_at": started_at,
                "finished_at": finished_at,
                "end_date": end.isoformat(),
                "refresh": int(refresh),
                "status": status,
                "requested": len(pending),
                "succeeded": succeeded,
                "failed": failed,
                "rows": written,
            }
        ],
        ("run_id",),
    )
    with database.connect() as connection:
        _rebuild_latest_factors(connection)
        span = connection.execute(
            f"SELECT min(trade_date), max(trade_date), count(*) FROM {TABLE}"
        ).fetchone()
    return {
        "dataset": "a-share-quotes",
        "database": str(database.path),
        "table": TABLE,
        "start": span[0],
        "end": span[1],
        "rows": span[2],
        "upserted": written,
        "requested": len(pending),
        "succeeded": succeeded,
        "failed": failed,
    }


def _next_hfq_factor(
    previous_factor: object,
    previous_raw_close: object,
    raw_close: float,
    change_pct: float | None,
    previous_effective_date: str | None,
    trade_date: str,
) -> tuple[float | None, str | None]:
    factor = _finite(previous_factor)
    close = _finite(previous_raw_close)
    if factor is None or factor <= 0 or close is None or close <= 0:
        return None, None
    if change_pct is None:
        return factor, previous_effective_date or trade_date
    expected_raw = close * (1 + change_pct / 100)
    if expected_raw <= 0:
        return factor, previous_effective_date or trade_date
    ratio = raw_close / expected_raw
    # A material gap implies an ex-right event; small rounding noise keeps the factor stable.
    if abs(ratio - 1) <= 0.001:
        return factor, previous_effective_date or trade_date
    return factor / ratio, trade_date


def mirror_quote_snapshot(path: Path, snapshot: Mapping[str, Any]) -> int:
    """Append one closing snapshot by trading day when daily has saved it."""
    database = ExchangeDatabase(path)
    initialize_quotes_database(database)
    trade_date = str(snapshot.get("trade_date") or "")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", trade_date):
        raise ValueError("snapshot trade_date must be YYYY-MM-DD")
    source = f"{snapshot.get('source') or 'unknown'}_snapshot"
    quotes = snapshot.get("quotes") or []
    now = datetime.now(SHANGHAI)
    securities = []
    rows = []
    factor_events = []
    factor_effective_dates: dict[str, str | None] = {}
    with database.connect() as connection:
        for item in quotes:
            symbol = str(item.get("symbol") or "").lower()
            if not re.fullmatch(r"(?:sh|sz|bj)\d{6}", symbol):
                continue
            raw_close = _finite(item.get("close_cny"))
            if raw_close is None or raw_close <= 0:
                continue
            previous = connection.execute(
                f"""
                SELECT close_cny, hfq_factor
                FROM {TABLE}
                WHERE symbol = ? AND trade_date < ?
                ORDER BY trade_date DESC
                LIMIT 1
                """,
                (symbol, trade_date),
            ).fetchone()
            previous_factor = connection.execute(
                f"""
                SELECT effective_date
                FROM {FACTOR_TABLE}
                WHERE symbol = ? AND effective_date <= ?
                ORDER BY effective_date DESC
                LIMIT 1
                """,
                (symbol, trade_date),
            ).fetchone()
            factor, factor_effective_date = _next_hfq_factor(
                previous["hfq_factor"] if previous else None,
                previous["close_cny"] if previous else None,
                raw_close,
                _finite(item.get("change_pct")),
                previous_factor["effective_date"] if previous_factor else None,
                trade_date,
            )
            factor_effective_dates[symbol] = factor_effective_date
            if factor is not None and (
                previous is None or factor_effective_date == trade_date
            ):
                existing_factor = connection.execute(
                    f"""
                    SELECT source
                    FROM {FACTOR_TABLE}
                    WHERE symbol = ? AND effective_date = ?
                    """,
                    (symbol, factor_effective_date),
                ).fetchone()
                if (
                    existing_factor is None
                    or existing_factor["source"].endswith("_snapshot_derived")
                ):
                    factor_events.append(
                        {
                            "symbol": symbol,
                            "effective_date": factor_effective_date,
                            "hfq_factor": factor,
                            "source": f"{source}_derived",
                            "updated_at": now.isoformat(timespec="seconds"),
                        }
                    )
            security = _security_row(
                symbol[2:], item.get("name"), None, 1, source, now=now
            )
            if security is not None:
                securities.append(security)
            rows.append(
                {
                    "trade_date": trade_date,
                    "symbol": symbol,
                    "open_cny": _finite(item.get("open_cny")),
                    "high_cny": _finite(item.get("high_cny")),
                    "low_cny": _finite(item.get("low_cny")),
                    "close_cny": raw_close,
                    "change_pct": _finite(item.get("change_pct")),
                    "volume_shares": item.get("volume_shares"),
                    "turnover_cny": item.get("turnover_cny"),
                    "turnover_rate_pct": _finite(item.get("turnover_rate_pct")),
                    "outstanding_shares": _finite(item.get("outstanding_shares")),
                    "hfq_factor": factor,
                    "market_cap_cny": item.get("market_cap_cny"),
                    "source": source,
                }
            )
    if not rows:
        return 0
    database.upsert(SECURITY_TABLE, securities, ("symbol",))
    columns = ", ".join(SINA_COLUMNS)
    placeholders = ", ".join("?" for _ in SINA_COLUMNS)
    with database.connect() as connection:
        for event in factor_events:
            _store_factor_rows(connection, [event])
        connection.executemany(
            f"""
            INSERT INTO {TABLE} ({columns})
            VALUES ({placeholders})
            ON CONFLICT (trade_date, symbol) DO UPDATE SET
                open_cny = COALESCE({TABLE}.open_cny, excluded.open_cny),
                high_cny = COALESCE({TABLE}.high_cny, excluded.high_cny),
                low_cny = COALESCE({TABLE}.low_cny, excluded.low_cny),
                close_cny = CASE
                    WHEN {TABLE}.source LIKE '%_snapshot'
                    THEN COALESCE(excluded.close_cny, {TABLE}.close_cny)
                    ELSE {TABLE}.close_cny
                END,
                change_pct = CASE
                    WHEN {TABLE}.source LIKE '%_snapshot'
                    THEN COALESCE(excluded.change_pct, {TABLE}.change_pct)
                    ELSE {TABLE}.change_pct
                END,
                volume_shares = CASE
                    WHEN {TABLE}.source LIKE '%_snapshot'
                    THEN COALESCE(excluded.volume_shares, {TABLE}.volume_shares)
                    ELSE {TABLE}.volume_shares
                END,
                turnover_cny = CASE
                    WHEN {TABLE}.source LIKE '%_snapshot'
                    THEN COALESCE(excluded.turnover_cny, {TABLE}.turnover_cny)
                    ELSE {TABLE}.turnover_cny
                END,
                turnover_rate_pct = COALESCE(
                    excluded.turnover_rate_pct, {TABLE}.turnover_rate_pct
                ),
                outstanding_shares = COALESCE(
                    excluded.outstanding_shares, {TABLE}.outstanding_shares
                ),
                hfq_factor = CASE
                    WHEN {TABLE}.source LIKE '%_snapshot' THEN excluded.hfq_factor
                    ELSE {TABLE}.hfq_factor
                END,
                market_cap_cny = COALESCE(
                    excluded.market_cap_cny, {TABLE}.market_cap_cny
                ),
                source = CASE
                    WHEN {TABLE}.source LIKE '%_snapshot' THEN excluded.source
                    ELSE {TABLE}.source
                END
            """,
            [tuple(row[column] for column in SINA_COLUMNS) for row in rows],
        )
        connection.executemany(
            f"""
            INSERT INTO {LATEST_FACTOR_TABLE} (
                symbol, effective_date, hfq_factor, source, updated_at
            ) VALUES (?, ?, ?, ?, ?)
            ON CONFLICT (symbol) DO UPDATE SET
                effective_date = excluded.effective_date,
                hfq_factor = excluded.hfq_factor,
                source = excluded.source,
                updated_at = excluded.updated_at
            WHERE {LATEST_FACTOR_TABLE}.source LIKE '%_snapshot_derived'
              AND excluded.effective_date >= {LATEST_FACTOR_TABLE}.effective_date
            """,
            [
                (
                    row["symbol"],
                    factor_effective_dates[row["symbol"]],
                    row["hfq_factor"],
                    "tencent_snapshot_derived",
                    now.isoformat(timespec="seconds"),
                )
                for row in rows
                if factor_effective_dates.get(row["symbol"]) is not None
                and row["hfq_factor"] is not None
            ],
        )
    return len(rows)


def _tencent_bar(symbol: str, fields: Sequence[str], day: date) -> dict[str, Any] | None:
    if len(fields) < 46:
        return None
    try:
        stamp = datetime.strptime(fields[30], "%Y%m%d%H%M%S")
    except (IndexError, ValueError):
        return None
    if stamp.date() != day or stamp.time() < clock_time(15):
        return None
    close = _finite(fields[3])
    open_price = _finite(fields[5])
    high = _finite(fields[33])
    low = _finite(fields[34])
    if any(value is None or value <= 0 for value in (close, open_price, high, low)):
        return None
    volume_lots = _finite(fields[6])
    amount = None
    turnover_parts = fields[35].split("/") if len(fields) > 35 else []
    if len(turnover_parts) == 3:
        amount = _finite(turnover_parts[2])
    if amount is None:
        amount_wan = _finite(fields[37])
        amount = amount_wan * 10000 if amount_wan is not None else None
    total_cap_yi = _finite(fields[44]) if len(fields) > 44 else None
    float_shares = _finite(fields[73]) if len(fields) > 73 else None
    return {
        "symbol": symbol,
        "name": fields[1].strip(),
        "open_cny": open_price,
        "high_cny": high,
        "low_cny": low,
        "close_cny": close,
        "change_pct": _finite(fields[32]),
        "volume_shares": round(volume_lots * 100) if volume_lots is not None else None,
        "turnover_cny": amount,
        "turnover_rate_pct": _finite(fields[38]) if len(fields) > 38 else None,
        "outstanding_shares": float_shares,
        "market_cap_cny": total_cap_yi * 100_000_000 if total_cap_yi is not None else None,
    }


def fetch_tencent_daily_quotes(
    transport: Requests,
    symbols: Sequence[str],
    day: date,
) -> list[dict[str, Any]]:
    """Fetch one closing cross-section with OHLC directly from Tencent quotes."""
    requested = [
        symbol
        for symbol in sorted(set(symbols))
        if re.fullmatch(r"(?:sh|sz|bj)\d{6}", symbol)
    ]
    rows = []
    for offset in range(0, len(requested), 250):
        batch = requested[offset : offset + 250]
        response = transport.get("tencent", TENCENT_QUOTE + ",".join(batch))
        payloads = tencent_quotes(response)
        for symbol in batch:
            fields = payloads.get(symbol)
            if not fields:
                continue
            row = _tencent_bar(symbol, fields, day)
            if row is not None:
                rows.append(row)
    return rows
