"""Broad-market index price-to-book monthly history ingestion.

PB is the whole-market (整体法, market-cap weighted) series compiled
from Legulegu public valuation data via guzhi.suilang.net. Points are
month-end, with recent daily points as published. The daily PE history
already lives in each index table; this table only adds PB.
"""

import logging
from datetime import date, datetime
from typing import Any

from ..models import DataUnavailable
from ..providers import Requests, numeric
from .database import ExchangeDatabase

LOG = logging.getLogger(__name__)
TABLE = "index_pb_monthly"
DATA_URL = "https://guzhi.suilang.net/i/{code}/data.json"
COLUMNS = (
    ("index_code", "TEXT NOT NULL", "指数代码"),
    ("month_end_date", "TEXT NOT NULL", "月末日期，近期含日频点"),
    ("pb", "REAL", "市净率，整体法市值加权口径"),
)
CONSTRAINTS = ("PRIMARY KEY (index_code, month_end_date)",)
# Valuation-board A-share codes plus HSI (main metric PB). Codes whose
# guzhi payload has no PB series are skipped with a warning.
INDEX_CODES = (
    "000016", "000300", "000905", "000852", "932000", "000985",
    "000001", "399001", "399006", "000688",
    "000922", "H30269", "000015", "930740",
    "399986", "399975", "399998", "399997",
    "399989", "930652", "399971", "399967", "000827", "000932",
    "HSI",
)


def parse_pb(payload: dict[str, Any], code: str,
             end: date) -> list[dict[str, Any]]:
    rows: dict[str, dict[str, Any]] = {}
    for item in payload.get("pb") or []:
        day = date.fromisoformat(str(item[0])[:10])
        pb = numeric(item[1])
        if pb is None or day > end:
            continue
        rows[day.isoformat()] = {
            "index_code": code,
            "month_end_date": day.isoformat(),
            "pb": pb,
        }
    return [rows[key] for key in sorted(rows)]


def ingest_index_pb(
    database: ExchangeDatabase,
    transport: Requests,
    end: date,
    refresh: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    database.ensure_table(TABLE, COLUMNS, CONSTRAINTS)
    upserted = 0
    for code in INDEX_CODES:
        LOG.info("Loading PB history for %s", code)
        try:
            response = transport.get("guzhi", DATA_URL.format(code=code))
            rows = parse_pb(response.json(), code, end)
        except Exception as error:  # one missing code must not block PB
            LOG.warning("%s PB 加载失败，跳过：%s", code, error)
            continue
        if not rows:
            LOG.warning("%s 无 PB 序列，跳过", code)
            continue
        upserted += database.upsert(
            TABLE, rows, ("index_code", "month_end_date"))
    with database.connect() as connection:
        span = connection.execute(
            f"SELECT MIN(month_end_date) AS first_day, "
            f"MAX(month_end_date) AS last_day, COUNT(*) AS n FROM {TABLE}"
        ).fetchone()
    if not span or not span["first_day"]:
        raise DataUnavailable("指数PB没有可写入的记录")
    return {
        "dataset": "index-pb",
        "table": TABLE,
        "database": str(database.path),
        "start": span["first_day"],
        "end": span["last_day"],
        "rows": span["n"],
        "upserted": upserted,
    }
