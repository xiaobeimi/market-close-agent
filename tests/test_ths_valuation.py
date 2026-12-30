import sqlite3
import unittest
from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from market_close_agent.ingest.database import ExchangeDatabase
from market_close_agent.ingest.registry import run_ingest
from market_close_agent.ingest.ths_valuation import (
    CATALOG_TABLE, INDICES, LEGACY_TABLE, TABLES, TREND_URL, ensure_schema,
    migrate_legacy_table, table_name,
)
from market_close_agent.models import DataUnavailable, SHANGHAI


class ThsValuationTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.path = self.root / "ths.sqlite3"
        self.transport = Mock()
        self.transport.get.side_effect = self.respond
        self.points = {
            "pe": [{"date": "20261224", "value": "35.470589"},
                   {"date": "20261225", "value": "34.714096"}],
            "pb": [{"date": "20261225", "value": "1.861409"},
                   {"date": "20261224", "value": "1.883"}],
        }
        self.now = datetime(2026, 12, 25, 17, tzinfo=SHANGHAI)

    def respond(self, source, url, params):
        self.assertEqual("ths", source)
        self.assertEqual(TREND_URL, url)
        self.assertEqual(10, params["yearNum"])
        self.assertEqual("stock", params["type"])
        expected = next(index for index in INDICES if index.ths_code == params["code"])
        self.assertEqual(expected.market, params["market"])
        response = Mock()
        response.json.return_value = {
            "status_code": 0, "data": {"list": self.points[params["index_id"]]},
        }
        return response

    def ingest(self, end=date(2026, 12, 25), refresh=False):
        return run_ingest(self.root, self.transport, "ths-valuation", end, refresh, self.now)

    def test_source_mapping_and_daily_alignment_in_dedicated_database(self):
        result = self.ingest()
        self.assertEqual(22, result["upserted"])
        self.assertEqual(22, self.transport.get.call_count)
        self.assertFalse((self.root / "exchange.sqlite3").exists())
        with sqlite3.connect(self.path) as db:
            tables = {
                row[0] for row in db.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
            self.assertNotIn(LEGACY_TABLE, tables)
            self.assertEqual(
                set(TABLES.values()) | {CATALOG_TABLE},
                tables - {"schema_column_comment"},
            )
            catalog = db.execute(
                f"SELECT index_code, index_name, ths_code, market_id FROM {CATALOG_TABLE}"
            ).fetchall()
            self.assertEqual(set(INDICES), set(catalog))
            self.assertIn(("000922", "中证红利", "000922", "120"), catalog)
            self.assertIn(("399001", "深证成指", "399001", "32"), catalog)
            self.assertIn(("HSTECH", "恒生科技", "HSTECH", "176"), catalog)
            for index in INDICES:
                table = table_name(index)
                columns = [row[1] for row in db.execute(f"PRAGMA table_info({table})")]
                self.assertEqual(["trade_date", "pe_ttm", "pb_mrq"], columns)
                dates = [row[0] for row in db.execute(
                    f"SELECT trade_date FROM {table} ORDER BY rowid"
                )]
                self.assertEqual(["2026-12-24", "2026-12-25"], dates)
            self.assertEqual((34.714096, 1.861409), db.execute(
                "SELECT pe_ttm, pb_mrq FROM zz1000_index_valuation_daily "
                "WHERE trade_date='2026-12-25'"
            ).fetchone())
        self.assertEqual(0, self.ingest()["upserted"])

    def test_new_session_appends_after_existing_dates(self):
        self.ingest(date(2026, 12, 24))
        self.assertEqual(11, self.ingest()["upserted"])
        with sqlite3.connect(self.path) as db:
            dates = [row[0] for row in db.execute(
                "SELECT trade_date FROM zz1000_index_valuation_daily ORDER BY rowid"
            )]
        self.assertEqual(["2026-12-24", "2026-12-25"], dates)

    def test_cutoff_revisions_and_rolling_history(self):
        self.assertEqual(11, self.ingest(date(2026, 12, 24))["upserted"])
        self.now = self.now.replace(hour=11)
        self.assertEqual(0, self.ingest()["upserted"])
        self.now = self.now.replace(hour=17)
        self.assertEqual(11, self.ingest()["upserted"])
        self.points["pe"].pop(0)
        self.points["pb"].pop()
        self.points["pe"][0]["value"] = "34.76"
        self.assertEqual(11, self.ingest()["upserted"])
        self.assertEqual(22, self.ingest(refresh=True)["rows"])

    def test_one_sided_metric_day_is_stored_without_the_missing_metric(self):
        def mismatched(source, url, params):
            response = self.respond(source, url, params)
            if params["code"] == "000922" and params["index_id"] == "pb":
                response.json.return_value["data"]["list"] = [{
                    "date": "20261225", "value": "1.861409",
                }]
            return response

        self.transport.get.side_effect = mismatched
        result = self.ingest()
        self.assertEqual(22, result["upserted"])
        with sqlite3.connect(self.path) as db:
            self.assertEqual(
                (35.470589, None),
                db.execute(
                    "SELECT pe_ttm, pb_mrq FROM zzhl_index_valuation_daily "
                    "WHERE trade_date = '2026-12-24'"
                ).fetchone(),
            )

    def test_legacy_combined_table_is_split_then_dropped(self):
        with sqlite3.connect(self.path) as db:
            db.execute(
                f"""
                CREATE TABLE {LEGACY_TABLE} (
                    index_code TEXT NOT NULL,
                    index_name TEXT NOT NULL,
                    trade_date TEXT NOT NULL,
                    pe_ttm REAL NOT NULL,
                    pb_mrq REAL NOT NULL,
                    ths_code TEXT NOT NULL,
                    market_id TEXT NOT NULL,
                    fetched_at TEXT NOT NULL,
                    PRIMARY KEY (index_code, trade_date)
                )
                """
            )
            db.executemany(
                f"INSERT INTO {LEGACY_TABLE} VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    ("000852", "中证1000", "2026-12-25", 34.7, 1.86, "1B0852", "16",
                     "2026-12-28T00:33:34+08:00"),
                    ("000852", "中证1000", "2026-12-24", 35.4, 1.88, "1B0852", "16",
                     "2026-12-28T00:33:34+08:00"),
                    ("000001", "上证指数", "2026-12-24", 16.1, 1.61, "1A0001", "16",
                     "2026-12-28T00:33:34+08:00"),
                ],
            )
        migrate_legacy_table(ExchangeDatabase(self.path))
        with sqlite3.connect(self.path) as db:
            tables = {
                row[0] for row in db.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
            self.assertNotIn(LEGACY_TABLE, tables)
            self.assertEqual(
                ["2026-12-24", "2026-12-25"],
                [row[0] for row in db.execute(
                    "SELECT trade_date FROM zz1000_index_valuation_daily ORDER BY rowid"
                )],
            )
            self.assertEqual(
                (16.1, 1.61),
                db.execute(
                    "SELECT pe_ttm, pb_mrq FROM szzs_index_valuation_daily "
                    "WHERE trade_date = '2026-12-24'"
                ).fetchone(),
            )
            columns = [
                row[1] for row in db.execute(
                    "PRAGMA table_info(zz1000_index_valuation_daily)"
                )
            ]
            self.assertEqual(["trade_date", "pe_ttm", "pb_mrq"], columns)

    def test_repeated_identity_columns_are_moved_to_catalog(self):
        with sqlite3.connect(self.path) as db:
            db.execute(
                """
                CREATE TABLE zz1000_index_valuation_daily (
                    index_code TEXT NOT NULL,
                    index_name TEXT NOT NULL,
                    trade_date TEXT NOT NULL,
                    pe_ttm REAL NOT NULL,
                    pb_mrq REAL NOT NULL,
                    ths_code TEXT NOT NULL,
                    market_id TEXT NOT NULL,
                    PRIMARY KEY (trade_date)
                )
                """
            )
            db.executemany(
                "INSERT INTO zz1000_index_valuation_daily VALUES (?, ?, ?, ?, ?, ?, ?)",
                [
                    ("000852", "中证1000", "2026-12-24", 35.4, 1.88, "1B0852", "16"),
                    ("000852", "中证1000", "2026-12-25", 34.7, 1.86, "1B0852", "16"),
                ],
            )
        ensure_schema(ExchangeDatabase(self.path))
        with sqlite3.connect(self.path) as db:
            columns = [
                row[1] for row in db.execute(
                    "PRAGMA table_info(zz1000_index_valuation_daily)"
                )
            ]
            self.assertEqual(["trade_date", "pe_ttm", "pb_mrq"], columns)
            self.assertEqual(
                [("2026-12-24", 35.4, 1.88), ("2026-12-25", 34.7, 1.86)],
                db.execute(
                    "SELECT trade_date, pe_ttm, pb_mrq "
                    "FROM zz1000_index_valuation_daily ORDER BY rowid"
                ).fetchall(),
            )
            nullable = {
                row[1]: row[3] for row in db.execute(
                    "PRAGMA table_info(zz1000_index_valuation_daily)"
                )
            }
            self.assertEqual(0, nullable["pe_ttm"])
            self.assertEqual(0, nullable["pb_mrq"])
            self.assertEqual(
                ("000852", "中证1000", "1B0852", "16", "zz1000_index_valuation_daily"),
                db.execute(
                    f"SELECT index_code, index_name, ths_code, market_id, table_name "
                    f"FROM {CATALOG_TABLE} WHERE index_code = '000852'"
                ).fetchone(),
            )

    def test_ths_failure_falls_back_to_self_computed_latest_session(self):
        def unavailable(source, url, params):
            raise DataUnavailable("同花顺接口不可用")

        self.transport.get.side_effect = unavailable
        with patch(
            "market_close_agent.ingest.ths_valuation_fallback.compute_fallback_valuation",
            return_value=(21.5, 2.25),
        ) as fallback:
            result = self.ingest()
        self.assertEqual(10, result["upserted"])
        self.assertEqual(10, fallback.call_count)
        with sqlite3.connect(self.path) as db:
            self.assertEqual(
                (21.5, 2.25),
                db.execute(
                    "SELECT pe_ttm, pb_mrq FROM zz1000_index_valuation_daily "
                    "WHERE trade_date = '2026-12-25'"
                ).fetchone(),
            )
            dates = [row[0] for row in db.execute(
                "SELECT trade_date FROM zz1000_index_valuation_daily ORDER BY rowid"
            )]
            self.assertEqual(["2026-12-25"], dates)

    def test_fallback_does_not_overwrite_stored_tonghuashun_row(self):
        self.ingest()
        def unavailable(source, url, params):
            raise DataUnavailable("同花顺接口不可用")

        self.transport.get.side_effect = unavailable
        with patch(
            "market_close_agent.ingest.ths_valuation_fallback.compute_fallback_valuation",
            return_value=(1.0, 1.0),
        ) as fallback:
            result = self.ingest()
        self.assertEqual(0, result["upserted"])
        fallback.assert_not_called()
        with sqlite3.connect(self.path) as db:
            self.assertEqual(
                (34.714096, 1.861409),
                db.execute(
                    "SELECT pe_ttm, pb_mrq FROM zz1000_index_valuation_daily "
                    "WHERE trade_date = '2026-12-25'"
                ).fetchone(),
            )
