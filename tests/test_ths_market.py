import sqlite3
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

from market_close_agent.ingest.database import ExchangeDatabase
from market_close_agent.ingest.registry import run_ingest
from market_close_agent.ingest.ths_valuation import (
    CATALOG_TABLE,
    ensure_schema,
)
from market_close_agent.models import DataUnavailable, SHANGHAI
from market_close_agent.workbench import VALUATION_UNIVERSE, Workbench


class MarketTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "ths.sqlite3"
        self.now = datetime(2026, 12, 28, 11, tzinfo=SHANGHAI)
        self.days = [date(2026, 11, 1) + timedelta(days=i) for i in range(58)]
        self.sessions = [d for d in self.days if d.weekday() < 5]
        with sqlite3.connect(self.root / "exchange.sqlite3") as db:
            for table in ("index_szzs", "index_hsi"):
                db.execute(f"CREATE TABLE {table}(trade_date TEXT, volume REAL)")
                db.executemany(f"INSERT INTO {table} VALUES (?, 1)", [
                    (d.isoformat(),) for d in self.sessions
                    if table == "index_szzs" or d != date(2026, 12, 25)
                ])
        self.codes = ["000852.SH", "HSI.GI", "980032.SZ"]
        self.details = {}
        self.catalog = []
        for code in self.codes:
            self.catalog.append({
                "fundCode": code, "name": code, "type": "宽基",
                "marketid": "88" if code == "HSI.GI" else "16",
                "applyArea": "PB", "thscodeHq": code.split(".")[0],
                "pe": "10", "pb": "2",
            })
            self.details[code] = {
                "fundCode": code,
                "pehistoryList": [{"date": d.strftime("%Y%m%d"), "value": "10"}
                                  for d in reversed(self.days)],
                "pbhistoryList": [{"date": d.isoformat(), "value": "2"} for d in self.days],
            }
        self.transport = Mock()
        self.transport.post_form.side_effect = self.post

    def post(self, source, url, fields, headers):
        self.assertEqual("ths", source)
        self.assertEqual("application/x-www-form-urlencoded", headers["Content-Type"])
        if url.endswith("/queryAll"):
            self.assertEqual({}, fields)
            data = {"allMeList": self.catalog}
        else:
            self.assertTrue(url.endswith("/queryDetail"))
            data = self.details[fields["marketEvaluateID"]]
        response = Mock()
        response.json.return_value = {"status_code": 0, "data": data}
        return response

    def ingest(self, refresh=False):
        return run_ingest(self.root, self.transport, "ths-market", self.now.date(),
                          refresh, self.now)

    def test_clean_dates_incremental_repair_and_legacy_catalog(self):
        ensure_schema(ExchangeDatabase(self.path))
        self.ingest()
        ensure_schema(ExchangeDatabase(self.path))
        with sqlite3.connect(self.path) as db:
            self.assertEqual(("zz1000_index_valuation_daily", "me_000852_sh_daily"),
                             db.execute("SELECT table_name,market_table FROM "
                                        "index_valuation_catalog WHERE index_code='000852'").fetchone())
            self.assertEqual(
                ("1B0852", "16", "zz1000_index_valuation_daily"),
                db.execute(
                    f"SELECT ths_code, market_id, table_name "
                    f"FROM {CATALOG_TABLE} WHERE index_code = '000852'"
                ).fetchone(),
            )
            self.assertEqual(
                ("", "", "", "HSI.GI", "me_hsi_gi_daily"),
                db.execute(
                    f"SELECT ths_code, market_id, table_name, fund_code, market_table "
                    f"FROM {CATALOG_TABLE} WHERE index_code = 'HSI'"
                ).fetchone(),
            )
            for table, last in [("me_000852_sh_daily", "2026-12-25"),
                                ("me_hsi_gi_daily", "2026-12-24")]:
                dates = [d for d, in db.execute(f"SELECT trade_date FROM {table} ORDER BY rowid")]
                self.assertEqual([d.isoformat() for d in self.sessions if d.isoformat() <= last],
                                 dates)
            db.execute("DELETE FROM me_000852_sh_daily WHERE trade_date='2026-12-02'")
        self.assertEqual(1, self.ingest()["upserted"])
        self.transport.reset_mock()
        self.assertEqual(0, self.ingest()["upserted"])
        self.assertEqual(1, self.transport.post_form.call_count)
        self.details["000852.SH"]["pehistoryList"][-2]["value"] = "24"
        self.assertGreater(self.ingest(True)["upserted"], 0)
        with sqlite3.connect(self.path) as db:
            self.assertEqual(24, db.execute("SELECT pe FROM me_000852_sh_daily "
                                            "WHERE trade_date='2026-11-02'").fetchone()[0])

    def test_conflict_or_wrong_detail_aborts_before_writing(self):
        self.ingest()
        self.details["000852.SH"]["pehistoryList"][-2]["value"] = "99"
        bad = self.details["980032.SZ"]
        bad["fundCode"] = "HSI.GI"
        with self.assertRaises(DataUnavailable):
            self.ingest(True)
        bad["fundCode"] = "980032.SZ"
        bad["pbhistoryList"].append({"date": "20261225", "value": "5"})
        with self.assertRaises(DataUnavailable):
            self.ingest(True)
        with sqlite3.connect(self.path) as db:
            self.assertEqual(10, db.execute("SELECT MAX(pe) FROM me_000852_sh_daily").fetchone()[0])

    def test_board_dedupes_prefers_fund_and_keeps_original(self):
        wb = Workbench(self.root)
        wb.state()
        self.details["000852.SH"]["pehistoryList"][-2]["value"] = "-5"
        self.details["000852.SH"]["pehistoryList"][-3]["value"] = "20"
        self.ingest()
        state = wb.state()
        self.assertEqual(
            len(VALUATION_UNIVERSE) + 1, len(state["valuation_rows"]),
        )
        self.assertEqual(
            len(VALUATION_UNIVERSE), len(state["original_valuation_rows"]),
        )
        row, = [r for r in state["valuation_rows"] if r["code"] == "000852"]
        self.assertEqual("同花顺基金", row["source"])
        self.assertEqual("2.00倍", row["current_value"])
        self.assertEqual(98.7, row["pct_10y"])
        hsi, = [r for r in state["valuation_rows"] if r["code"] == "HSI"]
        self.assertEqual("2026-12-24", hsi["data_date"])
        n = len(self.sessions) - 2
        self.assertEqual(round(100 * (n - 1) / n, 1), row["pe_pct_5y"])
        self.assertEqual("2026-12-25", row["data_date"])
        self.assertEqual([["ingest", "ths-market", "--refresh"]],
                         wb._task_argv_steps("ingest:ths-market:full"))
        self.assertEqual([["ingest", "ths-market"]],
                         wb._task_argv_steps("ingest:ths-market:inc"))

    def test_f10_only_hstech_is_displayed_with_weighted_temperature(self):
        ensure_schema(ExchangeDatabase(self.path))
        days = self.sessions[:30]
        with sqlite3.connect(self.path) as db:
            db.executemany(
                "INSERT INTO hstech_index_valuation_daily "
                "(trade_date, pe_ttm, pb_mrq) VALUES (?, ?, ?)",
                [
                    (day.isoformat(), 10 + number, 40 - number)
                    for number, day in enumerate(days, 1)
                ],
            )
        state = Workbench(self.root).state()
        row, = [r for r in state["valuation_rows"] if r["code"] == "HSTECH"]
        self.assertEqual("同花顺F10", row["source"])
        self.assertEqual("40.00倍", row["pe_value"])
        self.assertEqual("10.00倍", row["pb_value"])
        self.assertEqual(100.0, row["pe_pct_10y"])
        self.assertEqual(3.3, row["pb_pct_10y"])
        expected = round(
            (row["pe_pct_10y"] + row["pb_pct_10y"]) / 2, 1,
        )
        self.assertEqual(expected, row["temperature_10y"])
        self.assertEqual(row["temperature_10y"], row["pct_10y"])

    def test_market_uses_name_field_instead_of_short_fund_name(self):
        self.catalog[0]["name"] = "食品饮料"
        self.catalog[0]["fundName"] = "CS食品饮"
        self.ingest()
        state = Workbench(self.root).state()
        row, = [r for r in state["valuation_rows"] if r["code"] == "000852"]
        self.assertEqual("食品饮料", row["full_name"])
