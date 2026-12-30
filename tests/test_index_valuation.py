"""Tests for index-valuation ingest (stub transport, no network)."""

import unittest
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from market_close_agent.ingest.database import ExchangeDatabase
from market_close_agent.ingest.index_valuation import (
    CSI_CODES,
    PE_CODES,
    ingest_index_valuation,
    parse_csi_pe,
    parse_legulegu_pe,
)


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


class FakeTransport:
    """Returns weekday PE rows; includes weekend + null-PE noise rows."""

    def __init__(self):
        self.calls = []

    def get(self, source, url, params=None, headers=None):
        self.calls.append((source, url, params, headers))
        end = date(2026, 12, 25)
        data = []
        day = end - timedelta(days=40)
        while day <= end:
            if "indexCsiDsPe" in url:
                data.append({
                    "tradeDate": day.strftime("%Y%m%d"),
                    "peg": None if day.day == 1 else 10.0 + day.day / 100,
                })
            else:
                data.append({
                    "date": day.isoformat(),
                    "peTtm": None if day.day == 1 else 22.0 + day.day / 100,
                    "addTtmPe": None if day.day == 1 else 20.0 + day.day / 100,
                })
            day += timedelta(days=1)
        return FakeResponse({"data": data})


class IndexValuationTest(unittest.TestCase):
    def test_parse_filters_weekend_and_null(self):
        payload = {"data": [
            {"tradeDate": "20261225", "peg": 9.18},   # Friday
            {"tradeDate": "20261226", "peg": 9.18},   # Saturday repeat
            {"tradeDate": "20261227", "peg": 9.18},   # Sunday repeat
            {"tradeDate": "20261224", "peg": None},
            {"tradeDate": "20261223", "peg": -1},
        ]}
        rows = parse_csi_pe(payload, "000922", date(2026, 12, 1),
                            date(2026, 12, 31), "2026-12-26T22:00:00")
        self.assertEqual([r["trade_date"] for r in rows], ["2026-12-25"])
        self.assertEqual(rows[0]["pe_ttm"], 9.18)
        self.assertEqual(rows[0]["source"], "csindex")

    def test_parse_legulegu_pe_uses_requested_field(self):
        payload = {"data": [
            {"date": "2026-12-25", "addTtmPe": 21.19, "peTtm": 25.43},
            {"date": "2026-12-26", "addTtmPe": 21.19, "peTtm": 25.43},
            {"date": "2026-12-24", "addTtmPe": None, "peTtm": 25.10},
        ]}
        weighted = parse_legulegu_pe(
            payload, "399006", "peTtm", date(2026, 12, 1),
            date(2026, 12, 31), "2026-12-26T22:00:00")
        additive = parse_legulegu_pe(
            payload, "399006", "addTtmPe", date(2026, 12, 1),
            date(2026, 12, 31), "2026-12-26T22:00:00")
        self.assertEqual(
            [r["trade_date"] for r in weighted],
            ["2026-12-24", "2026-12-25"],
        )
        self.assertEqual(weighted[-1]["pe_ttm"], 25.43)
        self.assertEqual(weighted[-1]["source"], "legulegu")
        self.assertEqual([r["trade_date"] for r in additive], ["2026-12-25"])
        self.assertEqual(additive[0]["pe_ttm"], 21.19)

    def test_ingest_incremental_and_dedupe(self):
        with TemporaryDirectory() as directory, patch(
            "market_close_agent.ingest.index_valuation.legulegu_headers",
            lambda _page: {},
        ):
            database = ExchangeDatabase(Path(directory) / "exchange.sqlite3")
            transport = FakeTransport()
            result = ingest_index_valuation(
                database, transport, date(2026, 12, 25))
            self.assertEqual(result["dataset"], "index-valuation")
            self.assertGreater(result["rows"], 0)
            self.assertTrue(transport.calls)
            csi_calls = [call for call in transport.calls if call[0] == "csindex"]
            for code, (_source, url, params, headers) in zip(CSI_CODES, csi_calls):
                self.assertTrue(url.endswith("/csindex-home/perf/indexCsiDsPe"))
                self.assertEqual(params, {"indexCode": code})
                self.assertEqual(
                    (headers or {}).get("Referer"), "https://www.csindex.com.cn/")
            sources = {call[0] for call in transport.calls}
            self.assertEqual(sources, {"csindex", "legulegu"})
            with database.connect() as connection:
                codes = {r["index_code"] for r in connection.execute(
                    "SELECT DISTINCT index_code FROM index_valuation_daily")}
                weekend = connection.execute(
                    "SELECT COUNT(*) AS n FROM index_valuation_daily "
                    "WHERE CAST(strftime('%w', trade_date) AS INTEGER) IN (0, 6)"
                ).fetchone()["n"]
                comments = connection.execute(
                    "SELECT COUNT(*) AS n FROM schema_column_comment "
                    "WHERE table_name = 'index_valuation_daily'").fetchone()["n"]
                sources_by_code = {
                    r["index_code"]: r["source"]
                    for r in connection.execute(
                        "SELECT index_code, source FROM index_valuation_daily "
                        "WHERE trade_date = ("
                        "SELECT MAX(trade_date) FROM index_valuation_daily)"
                    )
                }
            self.assertEqual(codes, set(PE_CODES))
            self.assertIn("399001", codes)
            self.assertIn("399006", codes)
            self.assertEqual(sources_by_code["000001"], "csindex")
            self.assertEqual(sources_by_code["399006"], "legulegu")
            self.assertEqual(sources_by_code["399001"], "legulegu")
            self.assertEqual(weekend, 0)
            self.assertEqual(comments, 6)
            again = ingest_index_valuation(
                database, transport, date(2026, 12, 25))
            self.assertEqual(again["rows"], result["rows"])
