"""Trading calendar derived from stored index history.

A market counts as open on a date when its benchmark index table has a
row that day: SSE Composite for A-shares, Hang Seng for Hong Kong and
S&P 500 for the US. Run the indices ingest first so the calendar stays
current. Dates are exchange-local session dates as stored.
"""

import logging
from datetime import date, datetime
from typing import Any

from ..models import DataUnavailable
from ..providers import Requests
from .database import ExchangeDatabase

LOG = logging.getLogger(__name__)
TABLE = "market_calendar"
COLUMNS = (
    ("trade_date", "TEXT NOT NULL PRIMARY KEY", "日期"),
    ("cn_open", "INTEGER NOT NULL",
     "A股是否开市，1开市0休市，按上证指数有无行情判定"),
    ("hk_open", "INTEGER NOT NULL",
     "港股是否开市，1开市0休市，按恒生指数有无行情判定"),
    ("us_open", "INTEGER NOT NULL",
     "美股是否开市，1开市0休市，按标普500有无行情判定"),
)
MARKETS = (("cn_open", "index_szzs"), ("hk_open", "index_hsi"),
           ("us_open", "index_spx"))


def ingest_market_calendar(
    database: ExchangeDatabase,
    transport: Requests,
    end: date,
    refresh: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    database.ensure_table(TABLE, COLUMNS)
    sessions: dict[str, set[str]] = {}
    with database.connect() as connection:
        for column, table in MARKETS:
            exists = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                (table,),
            ).fetchone()
            if not exists:
                raise DataUnavailable(
                    f"缺少 {table}，先运行 ingest indices 再生成交易日历"
                )
            sessions[column] = {
                row["trade_date"]
                for row in connection.execute(
                    f"SELECT trade_date FROM {table} WHERE trade_date <= ?",
                    (end.isoformat(),),
                )
            }
    all_days = sorted(set().union(*sessions.values()))
    rows = [{
        "trade_date": day,
        **{column: int(day in sessions[column]) for column, _ in MARKETS},
    } for day in all_days]
    upserted = database.upsert(TABLE, rows, ("trade_date",))
    if not rows:
        raise DataUnavailable("交易日历没有可写入的记录")
    return {
        "dataset": "market-calendar",
        "table": TABLE,
        "database": str(database.path),
        "start": rows[0]["trade_date"],
        "end": rows[-1]["trade_date"],
        "rows": len(rows),
        "upserted": upserted,
    }
