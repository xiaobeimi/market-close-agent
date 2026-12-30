"""Broad-market ETF outstanding shares ingestion.

Share history is maintained by the huijin tracker in
``huijin-holdings-state.json`` (exchange-published totals plus the
Huijin holdings estimate). This job mirrors that history into SQLite
so share changes can be queried next to the other daily tables. The
estimate column is a model output, not a disclosed holding.
"""

import json
import logging
from datetime import date, datetime
from pathlib import Path
from typing import Any

from ..models import DataUnavailable
from ..morning import MORNING_ETFS
from ..providers import Requests
from .database import ExchangeDatabase

LOG = logging.getLogger(__name__)
CATALOG_TABLE = "etf_catalog"
DAILY_TABLE = "etf_shares_daily"
TRACKING_INDEX = {
    "510300": "沪深300",
    "510310": "沪深300",
    "510330": "沪深300",
    "159919": "沪深300",
    "510050": "上证50",
    "510180": "上证180",
    "510500": "中证500",
    "512500": "中证500",
    "512100": "中证1000",
    "159915": "创业板指",
    "588080": "科创50",
}
CATALOG_COLUMNS = (
    ("etf_code", "TEXT NOT NULL PRIMARY KEY", "ETF代码"),
    ("etf_name", "TEXT NOT NULL", "ETF名称"),
    ("exchange", "TEXT NOT NULL", "上市交易所，sse上交所/szse深交所"),
    ("tracking_index", "TEXT", "跟踪指数"),
)
DAILY_COLUMNS = (
    ("etf_code", "TEXT NOT NULL", "ETF代码"),
    ("trade_date", "TEXT NOT NULL", "交易日期"),
    ("shares", "REAL NOT NULL", "交易所公布的基金总份额，单位份"),
    ("huijin_estimate_shares", "REAL",
     "汇金系持仓估算份额，单位份，由项目huijin模型推算，非披露值"),
)
DAILY_CONSTRAINTS = ("PRIMARY KEY (etf_code, trade_date)",)


def state_candidates(database: ExchangeDatabase) -> list[Path]:
    state_dir = database.path.parent
    return [
        state_dir / "huijin-holdings-state.json",
        state_dir.parent / "data" / "huijin-holdings-state.json",
    ]


def load_state(database: ExchangeDatabase) -> dict[str, Any]:
    for path in state_candidates(database):
        if path.exists():
            LOG.info("Loading ETF share history from %s", path)
            return json.loads(path.read_text(encoding="utf-8"))
    raise DataUnavailable(
        "找不到 huijin-holdings-state.json，先运行 huijin 任务生成份额历史"
    )


def parse_state(state: dict[str, Any], end: date) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for code, item in (state.get("etfs") or {}).items():
        for day, point in (item.get("history") or {}).items():
            if date.fromisoformat(day) > end:
                continue
            shares, estimate = point
            rows.append({
                "etf_code": code,
                "trade_date": day,
                "shares": float(shares),
                "huijin_estimate_shares": (
                    float(estimate) if estimate is not None else None
                ),
            })
    return sorted(rows, key=lambda row: (row["etf_code"], row["trade_date"]))


def ingest_etf_shares(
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
        [{
            "etf_code": code,
            "etf_name": item["name"],
            "exchange": item["exchange"],
            "tracking_index": TRACKING_INDEX.get(code),
        } for code, item in MORNING_ETFS.items()],
        ("etf_code",),
    )
    rows = parse_state(load_state(database), end)
    upserted = database.upsert(DAILY_TABLE, rows, ("etf_code", "trade_date"))
    with database.connect() as connection:
        span = connection.execute(
            f"SELECT MIN(trade_date) AS first_day, MAX(trade_date) AS last_day, "
            f"COUNT(*) AS n FROM {DAILY_TABLE}"
        ).fetchone()
    if not span or not span["first_day"]:
        raise DataUnavailable("ETF份额没有可写入的记录")
    return {
        "dataset": "etf-shares",
        "table": DAILY_TABLE,
        "database": str(database.path),
        "start": span["first_day"],
        "end": span["last_day"],
        "rows": span["n"],
        "upserted": upserted,
    }
