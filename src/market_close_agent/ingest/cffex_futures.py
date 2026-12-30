"""CFFEX index futures main-continuous daily bars and basis ingestion.

Main-continuous (主连) bars come from Sina. Basis is computed against
the spot index close already stored in this database, so run the
indices ingest first; rows without a stored spot close keep a null
basis instead of guessing.
"""

import json
import logging
import re
from datetime import date, datetime, timedelta
from typing import Any

from ..models import DataUnavailable
from ..providers import Requests, numeric
from .database import ExchangeDatabase

LOG = logging.getLogger(__name__)
TABLE = "cffex_futures_daily"
SINA_HISTORY = (
    "https://stock2.finance.sina.com.cn/futures/api/jsonp.php/"
    "var%20_market_close=/"
    "InnerFuturesNewService.getDailyKLine"
)
COLUMNS = (
    ("contract_code", "TEXT NOT NULL",
     "合约品种代码，IF沪深300/IC中证500/IM中证1000/IH上证50"),
    ("trade_date", "TEXT NOT NULL", "交易日期"),
    ("open", "REAL", "主连开盘价"),
    ("high", "REAL", "主连最高价"),
    ("low", "REAL", "主连最低价"),
    ("close", "REAL", "主连收盘价"),
    ("volume", "REAL", "成交量，单位手"),
    ("index_close", "REAL", "对应现货指数收盘点位，取自库内指数表"),
    ("basis", "REAL", "基差=期货收盘-现货收盘，负值即贴水"),
    ("basis_pct", "REAL", "基差率=基差/现货收盘，单位%"),
)
CONSTRAINTS = ("PRIMARY KEY (contract_code, trade_date)",)
CONTRACTS = (
    ("IF", "index_hs300"),
    ("IC", "index_zz500"),
    ("IM", "index_zz1000"),
    ("IH", "index_sz50"),
)


def parse_history(text: str, code: str, index_close: dict[str, float],
                  start: date, end: date) -> list[dict[str, Any]]:
    match = re.search(r"\(\[(.*)\]\)", text, re.S)
    if match is None:
        raise DataUnavailable(f"{code} 新浪主连数据无法解析")
    try:
        payload = json.loads("[" + match.group(1) + "]")
    except json.JSONDecodeError as error:
        raise DataUnavailable(f"{code} 新浪主连数据无法解析") from error
    rows: dict[str, dict[str, Any]] = {}
    for item in payload:
        day = date.fromisoformat(str(item["d"])[:10])
        close = numeric(item.get("c"))
        if close is None or not start <= day <= end:
            continue
        spot = index_close.get(day.isoformat())
        rows[day.isoformat()] = {
            "contract_code": code,
            "trade_date": day.isoformat(),
            "open": numeric(item.get("o")),
            "high": numeric(item.get("h")),
            "low": numeric(item.get("l")),
            "close": close,
            "volume": numeric(item.get("v")),
            "index_close": spot,
            "basis": close - spot if spot else None,
            "basis_pct": (close - spot) / spot * 100 if spot else None,
        }
    return [rows[key] for key in sorted(rows)]


def ingest_cffex_futures(
    database: ExchangeDatabase,
    transport: Requests,
    end: date,
    refresh: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    database.ensure_table(TABLE, COLUMNS, CONSTRAINTS)
    upserted = 0
    for code, index_table in CONTRACTS:
        with database.connect() as connection:
            exists = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                (index_table,),
            ).fetchone()
            index_close = (
                {row["trade_date"]: row["close"] for row in connection.execute(
                    f"SELECT trade_date, close FROM {index_table}")}
                if exists else {}
            )
            row = connection.execute(
                f"SELECT MAX(trade_date) AS last_day FROM {TABLE} "
                "WHERE contract_code = ?",
                (code,),
            ).fetchone()
        last_day = row["last_day"] if row else None
        start = (
            date(2010, 4, 16)
            if refresh or not last_day
            else date.fromisoformat(last_day) - timedelta(days=10)
        )
        if start > end:
            continue
        LOG.info("Loading CFFEX %s main-continuous history", code)
        response = transport.get(
            "sina", SINA_HISTORY, {"symbol": f"{code}0"},
            headers={"Referer": "https://finance.sina.com.cn"},
        )
        rows = parse_history(response.text, code, index_close, start, end)
        upserted += database.upsert(
            TABLE, rows, ("contract_code", "trade_date"))
    with database.connect() as connection:
        span = connection.execute(
            f"SELECT MIN(trade_date) AS first_day, MAX(trade_date) AS last_day, "
            f"COUNT(*) AS n FROM {TABLE}"
        ).fetchone()
    if not span or not span["first_day"]:
        raise DataUnavailable("股指期货主连没有可写入的记录")
    return {
        "dataset": "cffex-futures",
        "table": TABLE,
        "database": str(database.path),
        "start": span["first_day"],
        "end": span["last_day"],
        "rows": span["n"],
        "upserted": upserted,
    }
