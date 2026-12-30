"""Shenzhen and Beijing margin summary ingestion.

The Shanghai summary already lives in ``sse_margin_summary`` from the
official SSE feed. Shenzhen and Beijing totals come from the Eastmoney
``RPTA_RZRQ_LSDB`` history report (``S_*`` / ``B_*`` fields, yuan).
Financing repayments are not published there, so they are derived from
the balance change: previous balance + buys - current balance. A null
exchange column means that exchange has not published yet, never zero.
"""

import logging
from datetime import date, datetime, timedelta
from typing import Any

from ..models import DataUnavailable
from ..providers import Requests, numeric
from .database import ExchangeDatabase

LOG = logging.getLogger(__name__)
REPORT_URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"
COLUMNS = (
    ("trade_date", "TEXT NOT NULL PRIMARY KEY", "交易日期"),
    ("financing_balance", "REAL", "融资余额，单位元"),
    ("financing_buy", "REAL", "融资买入额，单位元"),
    ("financing_repay", "REAL",
     "融资偿还额，单位元，由余额变动推算：前日余额+买入-本日余额"),
    ("lending_volume", "REAL", "融券余量，单位股"),
    ("lending_balance", "REAL", "融券余额，单位元"),
    ("lending_sell", "REAL", "融券卖出量，单位股"),
    ("margin_balance", "REAL", "融资融券余额，单位元"),
)
EXCHANGES = {
    "szse-margin": ("S", "szse_margin_summary", "深交所"),
    "bse-margin": ("B", "bse_margin_summary", "北交所"),
}


def fetch_history(transport: Requests, start: date,
                  end: date) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    page = 1
    while True:
        LOG.info("Loading margin history page %s", page)
        response = transport.get(
            "eastmoney",
            REPORT_URL,
            {
                "reportName": "RPTA_RZRQ_LSDB",
                "columns": "ALL",
                "pageSize": 500,
                "pageNumber": page,
                "sortColumns": "DIM_DATE",
                "sortTypes": 1,
                "filter": (
                    f"(DIM_DATE>='{start.isoformat()}')"
                    f"(DIM_DATE<='{end.isoformat()}')"
                ),
            },
        )
        payload = response.json()
        result = payload.get("result") or {}
        data = result.get("data") or []
        rows.extend(data)
        if page >= (result.get("pages") or 1) or not data:
            return rows
        page += 1


def parse_exchange(history: list[dict[str, Any]], prefix: str,
                   previous_balance: float | None) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    previous = previous_balance
    for item in history:
        balance = numeric(item.get(f"{prefix}_RZYE"))
        if balance is None:
            continue
        buy = numeric(item.get(f"{prefix}_RZMRE"))
        repay = (
            previous + buy - balance
            if previous is not None and buy is not None
            else None
        )
        rows.append({
            "trade_date": str(item["DIM_DATE"])[:10],
            "financing_balance": balance,
            "financing_buy": buy,
            "financing_repay": repay,
            "lending_volume": numeric(item.get(f"{prefix}_RQYL")),
            "lending_balance": numeric(item.get(f"{prefix}_RQYE")),
            "lending_sell": numeric(item.get(f"{prefix}_RQMCL")),
            "margin_balance": numeric(item.get(f"{prefix}_RZRQYE")),
        })
        previous = balance
    return rows


def _ingest(database: ExchangeDatabase, transport: Requests, end: date,
            refresh: bool, dataset: str) -> dict[str, Any]:
    prefix, table, label = EXCHANGES[dataset]
    database.ensure_table(table, COLUMNS)
    with database.connect() as connection:
        span = connection.execute(
            f"SELECT MIN(trade_date) AS first_day, MAX(trade_date) AS last_day "
            f"FROM {table}"
        ).fetchone()
        previous = None
        start = date(2010, 3, 31)
        if not refresh and span and span["last_day"]:
            start = date.fromisoformat(span["last_day"]) - timedelta(days=10)
            row = connection.execute(
                f"SELECT financing_balance FROM {table} "
                "WHERE trade_date < ? ORDER BY trade_date DESC LIMIT 1",
                (start.isoformat(),),
            ).fetchone()
            previous = row["financing_balance"] if row else None
    history = fetch_history(transport, start, end)
    rows = parse_exchange(history, prefix, previous)
    upserted = database.upsert(table, rows, ("trade_date",))
    with database.connect() as connection:
        span = connection.execute(
            f"SELECT MIN(trade_date) AS first_day, MAX(trade_date) AS last_day, "
            f"COUNT(*) AS n FROM {table}"
        ).fetchone()
    if not span or not span["first_day"]:
        raise DataUnavailable(f"{label}融资融券汇总没有可写入的记录")
    return {
        "dataset": dataset,
        "table": table,
        "database": str(database.path),
        "start": span["first_day"],
        "end": span["last_day"],
        "rows": span["n"],
        "upserted": upserted,
    }


def ingest_szse_margin(database: ExchangeDatabase, transport: Requests,
                       end: date, refresh: bool = False,
                       now: datetime | None = None) -> dict[str, Any]:
    return _ingest(database, transport, end, refresh, "szse-margin")


def ingest_bse_margin(database: ExchangeDatabase, transport: Requests,
                      end: date, refresh: bool = False,
                      now: datetime | None = None) -> dict[str, Any]:
    return _ingest(database, transport, end, refresh, "bse-margin")
