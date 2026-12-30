"""Tests for CNI public broad-index valuation snapshot ingest."""

import unittest
from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from market_close_agent.cli import parser
from market_close_agent.ingest.cni_valuation import (
    BROAD_CODES,
    TABLE,
    ingest_cni_valuation,
    parse_query_day,
    parse_snapshot,
)
from market_close_agent.ingest.database import ExchangeDatabase
from market_close_agent.ingest.registry import DATASETS
from market_close_agent.models import DataUnavailable


QUERY_DAY = {
    "code": 200,
    "data": "2026-12-24T16:00:00.000+00:00",
}
SNAPSHOT = {
    "data": {
        "rows": [
            {
                "indexcode": "399001",
                "indexname": "深证成指",
                "closeingPoint": 10310.0532,
                "peStatic": 21.9173,
                "peDynamic": 17.9403,
                "pb": 2.1,
                "samplesize": 500,
                "totalMarketValue": 22530760000000.0,
                "freeMarketValue": 12017341000000.0,
            },
            {
                "indexcode": "399006",
                "indexname": "创业板指",
                "closeingPoint": 2189.3339,
                "peStatic": 27.8853,
                "peDynamic": 21.9672,
                "pb": 3.63,
                "samplesize": 100,
                "totalMarketValue": 6704449489817.89,
                "freeMarketValue": 3772238815094.91,
            },
            {
                "indexcode": "399002",
                "indexname": "深成指R",
                "closeingPoint": 14032.4805,
                "peStatic": 21.9173,
                "peDynamic": 17.9403,
                "pb": 2.1,
                "samplesize": 500,
                "totalMarketValue": 1.0,
                "freeMarketValue": 1.0,
            },
        ]
    }
}


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


class FakeTransport:
    def __init__(self, snapshot=None, query_day=None):
        self.snapshot = snapshot if snapshot is not None else SNAPSHOT
        self.query_day = query_day if query_day is not None else QUERY_DAY
        self.calls = []

    def get(self, source, url, params=None, headers=None):
        self.calls.append((source, url, params, headers))
        if url.endswith("/index/queryDay"):
            return FakeResponse(self.query_day)
        if url.endswith("/index/indexList"):
            return FakeResponse(self.snapshot)
        raise AssertionError(f"unexpected url {url}")


class CniValuationTest(unittest.TestCase):
    def test_cli_and_registry_include_dataset(self):
        args = parser().parse_args(["ingest", "cni-valuation"])
        self.assertEqual("cni-valuation", args.dataset)
        self.assertIn("cni-valuation", DATASETS)

    def test_query_day_uses_shanghai_session_date(self):
        self.assertEqual(date(2026, 12, 25), parse_query_day(QUERY_DAY))

    def test_parse_keeps_broad_price_indices_only(self):
        rows = parse_snapshot(
            SNAPSHOT, date(2026, 12, 25), date(2026, 12, 25),
            "2026-12-27T01:00:00",
        )
        codes = [row["index_code"] for row in rows]
        self.assertEqual(["399001", "399006"], codes)
        chinext = rows[1]
        self.assertEqual("创业板指", chinext["index_name"])
        self.assertEqual(21.9672, chinext["pe_ttm"])
        self.assertEqual(27.8853, chinext["pe_static"])
        self.assertEqual(3.63, chinext["pb"])
        self.assertEqual("cnindex", chinext["source"])
        self.assertNotIn("399002", codes)

    def test_parse_skips_snapshot_after_cutoff(self):
        rows = parse_snapshot(
            SNAPSHOT, date(2026, 12, 25), date(2026, 12, 24),
            "2026-12-27T01:00:00",
        )
        self.assertEqual([], rows)

    def test_ingest_creates_table_and_upserts_latest_snapshot(self):
        with TemporaryDirectory() as directory:
            database = ExchangeDatabase(Path(directory) / "exchange.sqlite3")
            transport = FakeTransport()
            result = ingest_cni_valuation(
                database, transport, date(2026, 12, 25),
                now=datetime(2026, 12, 27, 1, 0, 0),
            )
            self.assertEqual("cni-valuation", result["dataset"])
            self.assertEqual(TABLE, result["table"])
            self.assertEqual("2026-12-25", result["end"])
            urls = [call[1] for call in transport.calls]
            self.assertTrue(any(url.endswith("/index/queryDay") for url in urls))
            self.assertTrue(any(url.endswith("/index/indexList") for url in urls))
            with database.connect() as connection:
                stored = [
                    dict(row) for row in connection.execute(
                        f"SELECT index_code, trade_date, pe_ttm, pb, source "
                        f"FROM {TABLE} ORDER BY index_code"
                    )
                ]
                comments = connection.execute(
                    "SELECT COUNT(*) AS n FROM schema_column_comment "
                    "WHERE table_name = ?",
                    (TABLE,),
                ).fetchone()["n"]
            self.assertEqual(
                [
                    {
                        "index_code": "399001",
                        "trade_date": "2026-12-25",
                        "pe_ttm": 17.9403,
                        "pb": 2.1,
                        "source": "cnindex",
                    },
                    {
                        "index_code": "399006",
                        "trade_date": "2026-12-25",
                        "pe_ttm": 21.9672,
                        "pb": 3.63,
                        "source": "cnindex",
                    },
                ],
                stored,
            )
            self.assertGreaterEqual(comments, 12)
            again = ingest_cni_valuation(
                database, transport, date(2026, 12, 25),
                now=datetime(2026, 12, 27, 1, 0, 0),
            )
            self.assertEqual(result["rows"], again["rows"])

    def test_ingest_requires_broad_rows(self):
        with TemporaryDirectory() as directory:
            database = ExchangeDatabase(Path(directory) / "exchange.sqlite3")
            transport = FakeTransport(snapshot={"data": {"rows": []}})
            with self.assertRaises(DataUnavailable):
                ingest_cni_valuation(
                    database, transport, date(2026, 12, 25),
                    now=datetime(2026, 12, 27, 1, 0, 0),
                )

    def test_broad_universe_covers_main_cni_indices(self):
        for code in (
            "399001", "399006", "399106", "399102", "399330",
            "399673", "399005", "399310", "399312", "399311", "399303",
        ):
            self.assertIn(code, BROAD_CODES)
