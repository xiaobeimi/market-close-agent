"""Tests for self-computed CSI 1000 PE(TTM) including loss makers."""

import unittest
from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zoneinfo import ZoneInfo

from market_close_agent.cli import parser
from market_close_agent.ingest.database import ExchangeDatabase
from market_close_agent.ingest.index_pe_ttm_self import (
    TABLE,
    SELF_SOURCE,
    build_row,
    ingest_index_pe_ttm_self,
    profit_reports,
)
from market_close_agent.ingest.registry import DATASETS
from market_close_agent.models import DataUnavailable

SHANGHAI = ZoneInfo("Asia/Shanghai")
CODES = ["000012", "600000", "300001"]
# TTM profits: 2026Q3 cum + 2025 annual - 2025Q3 cum.
PROFITS = {
    "2026-09-30": {"000012": -30.0, "600000": 80.0, "300001": 10.0},
    "2025-12-31": {"000012": -10.0, "600000": 100.0, "300001": 20.0},
    "2025-09-30": {"000012": -20.0, "600000": 60.0, "300001": 5.0},
}
# TTM: 000012 -> -20, 600000 -> 120, 300001 -> 25; total 125.
CAPS = {"000012": 500.0, "600000": 2400.0, "300001": 375.0}


class FakeResponse:
    def __init__(self, payload=None, content=b""):
        self._payload = payload
        self.content = content

    def json(self):
        return self._payload


class FakeTransport:
    def __init__(self):
        self.calls = []

    def get(self, source, url, params=None, headers=None):
        self.calls.append((source, url, params))
        if url.endswith("000852cons.xls"):
            return FakeResponse(content=b"fake-workbook")
        if "ulist" in url:
            return FakeResponse({"data": {"diff": [
                {"f12": code, "f2": 10.0, "f20": CAPS[code]}
                for code in CODES
            ]}})
        if "datacenter" in url:
            report = params["filter"].split("'")[1]
            return FakeResponse({"result": {"data": [
                {"SECURITY_CODE": code,
                 "PARENT_NETPROFIT": PROFITS[report][code]}
                for code in CODES
            ]}})
        raise AssertionError(f"unexpected url {url}")


def patched_constituents(_content):
    return date(2026, 12, 25), list(CODES)


class IndexPeTtmSelfTest(unittest.TestCase):
    def test_cli_and_registry_include_dataset(self):
        args = parser().parse_args(["ingest", "index-pe-ttm-self"])
        self.assertEqual("index-pe-ttm-self", args.dataset)
        self.assertIn("index-pe-ttm-self", DATASETS)
        self.assertNotIn("index-pe-ttm-ths", DATASETS)
        self.assertIn("ths-valuation", DATASETS)

    def test_profit_reports_roll_after_disclosure_deadline(self):
        self.assertEqual(
            (date(2026, 9, 30), date(2025, 12, 31), date(2025, 9, 30)),
            profit_reports(date(2026, 12, 25)),
        )
        # Before the annual deadline the Q3 roll still applies.
        self.assertEqual(
            (date(2026, 9, 30), date(2025, 12, 31), date(2025, 9, 30)),
            profit_reports(date(2027, 4, 29)),
        )
        # After Apr 30 both annual and Q1 are out; TTM rolls to Q1.
        self.assertEqual(
            (date(2027, 3, 31), date(2026, 12, 31), date(2026, 3, 31)),
            profit_reports(date(2027, 5, 6)),
        )

    def test_build_row_keeps_loss_makers_in_denominator(self):
        row = build_row(
            date(2026, 12, 25), CODES, CAPS,
            {"000012": -20.0, "600000": 120.0, "300001": 25.0},
            date(2026, 9, 30), "2026-12-27T23:30:00+08:00",
        )
        self.assertAlmostEqual(3275.0 / 125.0, row["pe_ttm"])
        self.assertEqual(1, row["loss_count"])
        self.assertEqual(-20.0, row["loss_net_profit_ttm"])
        self.assertEqual(125.0, row["net_profit_ttm"])

    def test_build_row_refuses_thin_coverage(self):
        with self.assertRaises(DataUnavailable):
            build_row(
                date(2026, 12, 25), CODES, {"000012": 500.0},
                {"000012": -20.0}, date(2026, 9, 30), "x",
            )

    def test_ingest_stores_first_row_and_is_idempotent(self):
        with TemporaryDirectory() as directory:
            database = ExchangeDatabase(Path(directory) / "exchange.sqlite3")
            transport = FakeTransport()
            now = datetime(2026, 12, 27, 23, 30, tzinfo=SHANGHAI)
            with patch(
                "market_close_agent.ingest.index_pe_ttm_self"
                ".parse_constituents",
                patched_constituents,
            ):
                result = ingest_index_pe_ttm_self(
                    database, transport, date(2026, 12, 27), now=now,
                )
                again = ingest_index_pe_ttm_self(
                    database, transport, date(2026, 12, 27), now=now,
                )
            self.assertEqual(1, result["upserted"])
            self.assertEqual("2026-12-25", result["start"])
            self.assertAlmostEqual(3275.0 / 125.0, result["pe_ttm"])
            self.assertEqual(0, again["upserted"])
            with database.connect() as connection:
                stored = dict(connection.execute(
                    f"SELECT * FROM {TABLE}"
                ).fetchone())
                comments = connection.execute(
                    "SELECT COUNT(*) AS n FROM schema_column_comment "
                    "WHERE table_name = ?",
                    (TABLE,),
                ).fetchone()["n"]
            self.assertEqual("2026-09-30", stored["profit_report_date"])
            self.assertEqual(3, stored["covered_count"])
            self.assertEqual(len(stored), comments)

    def test_ingest_refuses_intraday_snapshot(self):
        with TemporaryDirectory() as directory:
            database = ExchangeDatabase(Path(directory) / "exchange.sqlite3")
            with self.assertRaises(DataUnavailable):
                ingest_index_pe_ttm_self(
                    database, FakeTransport(), date(2026, 12, 28),
                    now=datetime(2026, 12, 28, 10, 0, tzinfo=SHANGHAI),
                )


class SelfSnapshotSchemaTest(unittest.TestCase):
    def test_migrate_existing_self_snapshot_without_overwriting_it(self):
        with TemporaryDirectory() as directory:
            database = ExchangeDatabase(Path(directory) / "exchange.sqlite3")
            with database.connect() as conn:
                conn.execute(f"""CREATE TABLE {TABLE} (
                    index_code TEXT, index_name TEXT, trade_date TEXT, pe_ttm REAL,
                    covered_count INTEGER NOT NULL, source TEXT, fetched_at TEXT,
                    PRIMARY KEY (index_code, trade_date)
                )""")
                conn.execute(
                    f"INSERT INTO {TABLE} VALUES (?, ?, ?, ?, ?, ?, ?)",
                    ("000852", "中证1000", "2026-12-25", 33.9, 998, SELF_SOURCE, "old"),
                )
            with patch(
                "market_close_agent.ingest.index_pe_ttm_self.parse_constituents",
                patched_constituents,
            ):
                ingest_index_pe_ttm_self(
                    database, FakeTransport(), date(2026, 12, 25),
                    now=datetime(2026, 12, 27, 23, 30, tzinfo=SHANGHAI),
                )
            with database.connect() as conn:
                row = conn.execute(
                    f"SELECT pe_ttm, covered_count, fetched_at FROM {TABLE} "
                    "WHERE source = ? AND trade_date = ?",
                    (SELF_SOURCE, "2026-12-25"),
                ).fetchone()
            self.assertEqual((33.9, 998, "old"), tuple(row))


if __name__ == "__main__":
    unittest.main()
