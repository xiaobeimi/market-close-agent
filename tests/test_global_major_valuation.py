import json
import sqlite3
import unittest
from datetime import date, datetime, time, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

from market_close_agent.ingest.database import ExchangeDatabase
from market_close_agent.ingest.global_major_valuation import (
    CATALOG_TABLE,
    MONOLITHIC_HISTORY_TABLE,
    ensure_schema,
    parse_krx_rows,
    table_name,
)
from market_close_agent.ingest.registry import run_ingest
from market_close_agent.models import SHANGHAI, DataUnavailable
from market_close_agent.workbench import Workbench

class GlobalMajorValuationTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.now = datetime(2026, 12, 28, 16, tzinfo=SHANGHAI)
        self.end = date(2026, 12, 28)
        self.weekly = [date(2026, 5, 4) + timedelta(days=7 * i) for i in range(30)]
        self.transport = Mock()
        self.transport.get.side_effect = self.get
        self.transport.post_form.side_effect = self.post_form

    def get(self, source, url, params=None, headers=None):
        response = Mock()
        if source == "danjuan":
            metric = "pe" if "/pe_history/" in url else "pb"
            code = url.rsplit("/", 1)[-1]
            points = []
            for number, day in enumerate(self.weekly, 1):
                timestamp = datetime.combine(day, time(), SHANGHAI).timestamp() * 1000
                value = (10.0 + number / 10 if metric == "pe" else 1.5 + number / 100)
                points.append({metric: value, "ts": timestamp})
            response.json.return_value = {
                "data": {f"index_eva_{metric}_growths": points},
            }
            return response
        if source == "siblis":
            ticker = url.split("/")[-2]
            lines = ["ticker,trading_day (EOD),pe_trailing"]
            for number in range(1, 10):
                lines.append(f"{ticker},2025-{number:02d}-28,{12 + number / 10:.2f}")
            response.text = "\n".join(lines) + "\n"
            return response
        raise AssertionError((source, url, params, headers))

    def post_form(self, source, url, fields, headers):
        self.assertEqual("krx", source)
        response = Mock()
        start = datetime.strptime(fields["strtDd"], "%Y%m%d").date()
        end = datetime.strptime(fields["endDd"], "%Y%m%d").date()
        rows = []
        day = start
        while day <= end:
            if day.weekday() < 5:
                rows.append({
                    "TRD_DD": day.strftime("%Y/%m/%d"),
                    "WT_PER": str(14 + (day.toordinal() % 100) / 100),
                    "WT_STKPRC_NETASST_RTO": str(
                        1.1 + (day.toordinal() % 100) / 1000
                    ),
                })
            day += timedelta(days=1)
        response.json.return_value = {"output": rows}
        return response

    def ingest(self, refresh=False):
        return run_ingest(
            self.root, self.transport, "global-major-valuation",
            self.end, refresh, self.now,
        )

    def test_ingest_keeps_source_specific_series_and_is_idempotent(self):
        result = self.ingest()
        self.assertEqual([], result["failed_sources"])
        self.assertGreater(result["rows"], 50)
        self.assertGreater(result["upserted"], 50)
        path = self.root / "exchange.sqlite3"
        with sqlite3.connect(path) as db:
            catalog = dict(db.execute(
                f"SELECT index_code, preferred_source FROM {CATALOG_TABLE}"
            ))
            self.assertEqual("danjuan", catalog["SPX"])
            self.assertEqual("krx", catalog["KS11"])
            self.assertEqual("spdji", catalog["DJI"])
            for removed in ("JPXPRIME", "FTSE", "FCHI", "GDAXI", "HSTECH"):
                self.assertNotIn(removed, catalog)
            spx_table = table_name("SPX")
            self.assertEqual(
                [(13.0, 1.8)],
                db.execute(
                    f"SELECT pe_ttm, pb_mrq FROM {spx_table} "
                    "ORDER BY trade_date DESC LIMIT 1"
                ).fetchall(),
            )
            self.assertEqual(
                30,
                db.execute(
                    f"SELECT COUNT(*) FROM {spx_table}"
                ).fetchone()[0],
            )
            self.assertFalse(db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                (MONOLITHIC_HISTORY_TABLE,),
            ).fetchone())
            self.assertEqual(
                9,
                db.execute(
                    f"SELECT COUNT(*) FROM {table_name('N225')} "
                    "WHERE pe_ttm IS NOT NULL AND pb_mrq IS NULL"
                ).fetchone()[0],
            )
            self.assertEqual(
                0,
                db.execute(
                    f"SELECT COUNT(*) FROM {table_name('DJI')}"
                ).fetchone()[0],
            )
            self.assertGreaterEqual(
                db.execute(
                    f"SELECT MIN(trade_date) FROM {table_name('KS11')}"
                ).fetchone()[0],
                "2010-01-01",
            )
            starts = [
                call.args[2]["strtDd"]
                for call in self.transport.post_form.call_args_list
            ]
            self.assertGreaterEqual(min(starts), "20100101")
        self.assertEqual(0, self.ingest()["upserted"])

    def test_workbench_prefers_global_major_history(self):
        self.ingest()
        workbench = Workbench(self.root)
        result = workbench.refresh_valuation()
        for name in ("标普500", "纳斯达克100", "韩国KOSPI", "MSCI印度"):
            self.assertIn(name, result["updated"])
        row = next(
            row for row in workbench.state()["valuation_rows"]
            if row["code"] == "SPX"
        )
        self.assertEqual("13.00倍", row["current_value"])
        self.assertEqual("13.00倍", row["pe_value"])
        self.assertEqual("1.80倍", row["pb_value"])

    def test_retired_hstech_global_series_is_removed(self):
        ensure_schema(ExchangeDatabase(self.root / "exchange.sqlite3"))
        with sqlite3.connect(self.root / "exchange.sqlite3") as db:
            db.execute(
                "CREATE TABLE global_hstech_index_valuation ("
                "trade_date TEXT NOT NULL PRIMARY KEY, pe_ttm REAL, pb_mrq REAL)"
            )
            db.execute(
                f"INSERT INTO {CATALOG_TABLE} "
                "(index_code, index_name, category, updated_at) "
                "VALUES ('HSTECH', '恒生科技指数', '全球主要指数', 'x')"
            )
        ensure_schema(ExchangeDatabase(self.root / "exchange.sqlite3"))
        with sqlite3.connect(self.root / "exchange.sqlite3") as db:
            self.assertIsNone(db.execute(
                f"SELECT 1 FROM {CATALOG_TABLE} WHERE index_code = 'HSTECH'"
            ).fetchone())
            self.assertIsNone(db.execute(
                "SELECT 1 FROM sqlite_master "
                "WHERE type = 'table' AND name = 'global_hstech_index_valuation'"
            ).fetchone())

    def test_partial_source_failure_is_reported_without_losing_other_sources(self):
        original = self.get

        def fail_siblis(source, url, params=None, headers=None):
            if source == "siblis":
                raise DataUnavailable("siblis unavailable")
            return original(source, url, params, headers)

        self.transport.get.side_effect = fail_siblis
        result = self.ingest()
        self.assertEqual(1, len(result["failed_sources"]))
        self.assertTrue(all("siblis" in item for item in result["failed_sources"]))
        with sqlite3.connect(self.root / "exchange.sqlite3") as db:
            self.assertGreater(
                db.execute(
                    f"SELECT COUNT(*) FROM {table_name('SPX')}"
                ).fetchone()[0],
                0,
            )
            self.assertEqual(
                0,
                db.execute(
                    f"SELECT COUNT(*) FROM {table_name('N225')}"
                ).fetchone()[0],
            )

    def test_krx_parser_accepts_missing_placeholders(self):
        rows = [{
            "TRD_DD": "1998/01/03",
            "WT_PER": "-",
            "WT_STKPRC_NETASST_RTO": "-",
        }, {
            "TRD_DD": "2005/01/03",
            "WT_PER": "15.87",
            "WT_STKPRC_NETASST_RTO": "1.16",
        }]
        parsed = parse_krx_rows(rows, date(1998, 1, 1), date(2005, 12, 31))
        self.assertEqual({date(2005, 1, 3): (15.87, 1.16)}, parsed)

    def test_legacy_table_names_are_migrated_without_losing_rows(self):
        path = self.root / "exchange.sqlite3"
        with sqlite3.connect(path) as db:
            db.execute(
                """
                CREATE TABLE overseas_index_valuation_catalog (
                    index_code TEXT NOT NULL PRIMARY KEY,
                    index_name TEXT NOT NULL,
                    market_id TEXT,
                    category TEXT NOT NULL,
                    preferred_source TEXT NOT NULL DEFAULT '',
                    preferred_frequency TEXT NOT NULL DEFAULT '',
                    coverage_note TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL
                )
                """
            )
            db.execute(
                """
                CREATE TABLE overseas_index_valuation_history (
                    index_code TEXT NOT NULL,
                    trade_date TEXT NOT NULL,
                    pe_ttm REAL,
                    pb_mrq REAL,
                    frequency TEXT NOT NULL,
                    source TEXT NOT NULL,
                    source_code TEXT NOT NULL,
                    fetched_at TEXT NOT NULL,
                    PRIMARY KEY (index_code, trade_date, source)
                )
                """
            )
            db.execute(
                "INSERT INTO overseas_index_valuation_catalog VALUES "
                "('HSI','恒生指数','176','全球主要指数','danjuan','weekly',"
                "'','2026-12-28')"
            )
            db.execute(
                "INSERT INTO overseas_index_valuation_history VALUES "
                "('HSI','2026-12-25',10.27,1.04,'weekly','danjuan',"
                "'HKHSI','2026-12-28')"
            )
        ensure_schema(ExchangeDatabase(path))
        with sqlite3.connect(path) as db:
            tables = {
                row[0] for row in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            self.assertIn(CATALOG_TABLE, tables)
            self.assertIn(table_name("HSI"), tables)
            self.assertNotIn("overseas_index_valuation_catalog", tables)
            self.assertNotIn("overseas_index_valuation_history", tables)
            self.assertEqual(
                [(10.27, 1.04)],
                db.execute(
                    f"SELECT pe_ttm, pb_mrq FROM {table_name('HSI')}"
                ).fetchall(),
            )
            self.assertNotIn(MONOLITHIC_HISTORY_TABLE, tables)


if __name__ == "__main__":
    unittest.main()
