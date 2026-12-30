"""China manufacturing and non-manufacturing PMI monthly ingestion.

Values are the National Bureau of Statistics monthly releases as served
by the Eastmoney ``RPT_ECONOMY_PMI`` report. 50 is the expansion line.
Each run reloads the published monthly history and upserts it, matching
the cn-macro convention.
"""

import logging
from datetime import date, datetime
from typing import Any

from ..models import DataUnavailable
from ..providers import Requests, numeric
from .database import ExchangeDatabase

LOG = logging.getLogger(__name__)
TABLE = "cn_pmi_monthly"
REPORT_URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"
COLUMNS = (
    ("month", "TEXT NOT NULL PRIMARY KEY", "观察月份，取当月1日"),
    ("manufacturing_pmi", "REAL", "制造业PMI，50为荣枯线"),
    ("non_manufacturing_pmi", "REAL", "非制造业商务活动指数，50为荣枯线"),
)


def fetch_history(transport: Requests, end: date) -> list[dict[str, Any]]:
    rows: dict[str, dict[str, Any]] = {}
    page = 1
    while True:
        LOG.info("Loading China PMI page %s", page)
        response = transport.get(
            "eastmoney_macro",
            REPORT_URL,
            {
                "reportName": "RPT_ECONOMY_PMI",
                "columns": "ALL",
                "pageSize": 500,
                "pageNumber": page,
                "sortColumns": "REPORT_DATE",
                "sortTypes": 1,
            },
        )
        result = response.json().get("result") or {}
        data = result.get("data") or []
        for item in data:
            month = str(item["REPORT_DATE"])[:10]
            if date.fromisoformat(month) > end:
                continue
            rows[month] = {
                "month": month,
                "manufacturing_pmi": numeric(item.get("MAKE_INDEX")),
                "non_manufacturing_pmi": numeric(item.get("NMAKE_INDEX")),
            }
        if page >= (result.get("pages") or 1) or not data:
            return [rows[key] for key in sorted(rows)]
        page += 1


def ingest_cn_pmi(
    database: ExchangeDatabase,
    transport: Requests,
    end: date,
    refresh: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    database.ensure_table(TABLE, COLUMNS)
    rows = fetch_history(transport, end)
    upserted = database.upsert(TABLE, rows, ("month",))
    with database.connect() as connection:
        span = connection.execute(
            f"SELECT MIN(month) AS first_month, MAX(month) AS last_month, "
            f"COUNT(*) AS n FROM {TABLE}"
        ).fetchone()
    if not span or not span["first_month"]:
        raise DataUnavailable("中国PMI没有可写入的记录")
    return {
        "dataset": "cn-pmi",
        "table": TABLE,
        "database": str(database.path),
        "start": span["first_month"],
        "end": span["last_month"],
        "rows": span["n"],
        "upserted": upserted,
    }
