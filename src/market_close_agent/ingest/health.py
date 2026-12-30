"""Read-only coverage checks shared by the workbench, CLI and report preparation."""

import sqlite3
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path

from .market_calendar import MARKETS
from .registry import CATALOG, DATABASE_NAME, Dataset, Series

LOOKBACK_DAYS = 10
BENCHMARKS = frozenset(table for _, table in MARKETS)
CHECKED = tuple(item for item in CATALOG if item.series)


def check_end(now: datetime) -> date:
    """Anchor to Shanghai wall time, never to the warehouse being checked."""
    day = now.date() if now.hour >= 16 else now.date() - timedelta(days=1)
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


def _exists(db, table):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()


def _read(path):
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=3)


def _sessions(db: sqlite3.Connection, start: date, end: date) -> dict[str, set[str]]:
    weekdays = {(start + timedelta(days=i)).isoformat()
                for i in range((end - start).days + 1)
                if (start + timedelta(days=i)).weekday() < 5}
    days = dict.fromkeys(("cn", "hk", "us", "union", "weekday"), weekdays)
    flags = {col for col, _ in MARKETS}
    if not flags.issubset({row[1] for row in db.execute("PRAGMA table_info(market_calendar)")}):
        return days
    # The local calendar is derived from benchmark prices. Never infer a holiday
    # beyond its coverage, or a late close could suppress the next update.
    rows = db.execute(
        "SELECT trade_date, cn_open, hk_open, us_open FROM market_calendar "
        "WHERE trade_date BETWEEN ? AND ? ORDER BY trade_date", (start.isoformat(), end.isoformat())
    ).fetchall()
    if rows:
        unknown = {d for d in weekdays if d < rows[0][0] or d > rows[-1][0]}
        for i, market in enumerate(("cn", "hk", "us"), 1):
            days[market] = unknown | {row[0] for row in rows if row[i]}
    return days


def _calendar_gaps(db, start, end, fallback):
    # The calendar is a union. An existing row can still lack a market flag
    # when that market's close arrived later than the other two.
    if not all(_exists(db, t) for _, t in MARKETS):
        return fallback
    columns = {row[1] for row in db.execute("PRAGMA table_info(market_calendar)")}
    if not all(col in columns for col, _ in MARKETS):
        return fallback
    gaps = set()
    for flag, table in MARKETS:
        gaps.update(row[0] for row in db.execute(
            f"SELECT trade_date FROM {table} WHERE trade_date BETWEEN ? AND ? "
            f"EXCEPT SELECT trade_date FROM market_calendar WHERE {flag}=1 AND trade_date BETWEEN ? AND ?",
            (start, end, start, end),
        ))
    return gaps


def _series(db: sqlite3.Connection, item: Dataset) -> tuple[Series, ...]:
    if item.name == "etf-shares" and _exists(db, "etf_catalog"):
        codes = db.execute("SELECT etf_code FROM etf_catalog ORDER BY etf_code")
        return tuple(Series("etf_shares_daily", key="etf_code", value=r[0]) for r in codes) or item.series
    return item.series


def _coverage(db, series: Series, sessions, start: str, end: str, snapshot: bool) -> tuple[str | None, set[str]]:
    table = series.table
    # Identifiers come from the in-code registry. Even local catalog values
    # (ETF codes) are bound as parameters.
    key = f" AND {series.key}=?" if series.key else ""
    args = (series.value,) if series.key else ()
    latest = db.execute(
        f"SELECT MAX(trade_date) FROM {table} WHERE trade_date<=?{key}", (end, *args)
    ).fetchone()[0]
    expected = sessions[series.market]
    if table in BENCHMARKS and latest:
        # A zero in a benchmark-derived calendar cannot confirm a holiday
        # after this benchmark's last bar (e.g. US close still outstanding).
        expected = expected | {d for d in sessions["weekday"] if d > latest}
    if snapshot:
        target = max(expected, default=None)
        return latest, {target} if target and (not latest or latest < target) else set()
    stored = {r[0] for r in db.execute(
        f"SELECT trade_date FROM {table} WHERE trade_date BETWEEN ? AND ?{key}",
        (start, end, *args),
    )}
    missing = expected - stored
    if series.market == "union":
        missing = _calendar_gaps(db, start, end, missing)
    return latest, missing


def _inspect(db, item: Dataset, sessions, start: date, end: date) -> dict:
    issues, latest = [], []
    absent = False
    for series in _series(db, item):
        name = series.label or series.value or item.label
        if not _exists(db, series.table):
            issues.append({"name": name, "reason": "尚未建表", "dates": []})
            absent = True
            continue
        last, missing = _coverage(db, series, sessions, start.isoformat(), end.isoformat(), item.snapshot)
        if last:
            latest.append(last)
        if not last or missing:
            issues.append({"name": name, "reason": "日期缺口" if last else "暂无记录",
                           "dates": sorted(missing)})
    if absent or not latest:
        status = "empty"
    elif min(latest) < start.isoformat() and not item.snapshot:
        status = "stale"
    else:
        status = "missing" if issues else "current"
    return {"status": status, "oldest": min(latest, default=None),
            "latest": max(latest, default=None), "issues": issues}


def inspect_dataset(state_dir: Path, item: Dataset, end: date) -> dict:
    start = end - timedelta(days=LOOKBACK_DAYS)
    path = state_dir / item.database
    exchange = state_dir / DATABASE_NAME
    result = {"dataset": item.name, "label": item.label, "database": item.database,
              "oldest": None, "latest": None, "issues": []}
    if not path.is_file():
        return {**result, "status": "empty", "auto": False, "message": "数据库尚未初始化"}
    try:
        with closing(_read(path)) as db:
            db.execute("BEGIN")
            if path != exchange and exchange.is_file():
                with closing(_read(exchange)) as source:
                    sessions = _sessions(source, start, end)
            else:
                sessions = _sessions(db, start, end)
            result.update(_inspect(db, item, sessions, start, end))
    except (sqlite3.Error, ValueError) as exc:
        return {**result, "status": "error", "auto": False, "message": str(exc)}
    status = result["status"]
    result["auto"] = exchange.is_file() and (status == "missing" or (item.snapshot and status == "empty"))
    return result


def check_recent(state_dir: Path, end: date) -> dict:
    return {"end": end.isoformat(), "window_start": (end - timedelta(days=LOOKBACK_DAYS)).isoformat(),
            "datasets": [inspect_dataset(state_dir, item, end) for item in CHECKED]}
