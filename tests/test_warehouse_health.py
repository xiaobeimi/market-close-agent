"""Local coverage and report-to-warehouse integration. No requests are issued."""

import io
import json
import sqlite3
import unittest
from contextlib import closing, redirect_stdout
from datetime import date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from market_close_agent.cli import main
from market_close_agent.ingest.catchup import catch_up_recent
from market_close_agent.ingest.health import check_end, inspect_dataset
from market_close_agent.ingest.registry import BY_NAME
from market_close_agent.workbench import Workbench

END = date(2026, 12, 29)
DAYS = [(END - timedelta(days=i)).isoformat() for i in range(11)
        if (END - timedelta(days=i)).weekday() < 5]


class WarehouseTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        self.path = self.state / "exchange.sqlite3"

    def check(self, name):
        return inspect_dataset(self.state, BY_NAME[name], END)

    def calendar(self, db):
        db.execute("CREATE TABLE market_calendar(trade_date TEXT, cn_open, hk_open, us_open)")
        db.executemany("INSERT INTO market_calendar VALUES (?,1,?,?)",
                       [(d, int(d != "2026-12-25"), int(d not in ("2026-12-25", DAYS[0]))) for d in DAYS])

    def test_cli_inspects_without_creating_anything(self):
        output = io.StringIO()
        with redirect_stdout(output), patch("market_close_agent.cli.Requests") as transport:
            self.assertEqual(main(["--state-dir", str(self.state), "check-data",
                                   "--json", "--end", str(END)]), 0)
        transport.assert_not_called()
        self.assertFalse(list(self.state.iterdir()))
        report = json.loads(output.getvalue())
        self.assertEqual(report["end"], str(END))
        self.assertEqual({d["dataset"] for d in report["datasets"]},
                         {name for name, item in BY_NAME.items() if item.series})
        self.assertTrue(all(d["status"] == "empty" and not d["auto"] for d in report["datasets"]))

    def test_status_date_before_close_and_weekends(self):
        self.assertEqual(check_end(datetime(2026, 12, 28, 15, 59)), date(2026, 12, 25))
        self.assertEqual(check_end(datetime(2026, 12, 28, 16)), date(2026, 12, 28))
        self.assertEqual(check_end(datetime(2026, 12, 27, 18)), date(2026, 12, 25))

    def test_day_off_is_market_specific_and_late_close_is_not_a_holiday(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            self.calendar(db)
            for series in BY_NAME["indices"].series:
                db.execute(f"CREATE TABLE {series.table}(trade_date TEXT)")
                db.executemany(f"INSERT INTO {series.table} VALUES (?)", [
                    (day,) for day in DAYS if day != "2026-12-25"
                    and not (series.market == "us" and day == DAYS[0])
                ])
        issues = self.check("indices")["issues"]
        gaps = {x["name"]: x["dates"] for x in issues}
        self.assertEqual(gaps["上证指数"], ["2026-12-25"])
        self.assertNotIn("恒生指数", gaps)
        self.assertEqual(gaps["标普500指数"], [DAYS[0]])
        self.assertEqual(self.check("market-calendar")["status"], "current")
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT INTO index_spx VALUES (?)", (DAYS[0],))
        self.assertEqual(self.check("market-calendar")["issues"][0]["dates"], [DAYS[0]])

    def test_etf_missing_one_code_rechecked_after_success(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE TABLE etf_catalog(etf_code)")
            db.execute("INSERT INTO etf_catalog VALUES ('510300'),('510500')")
            db.execute("CREATE TABLE etf_shares_daily(etf_code,trade_date TEXT)")
            db.executemany("INSERT INTO etf_shares_daily VALUES (?,?)",
                           [(k, d) for k in ("510300", "510500") for d in DAYS
                            if k != "510500" or d != DAYS[2]])
        self.assertEqual(self.check("etf-shares")["issues"],
                         [{"name": "510500", "reason": "日期缺口", "dates": [DAYS[2]]}])
        with patch("market_close_agent.ingest.catchup.run_ingest", return_value={"upserted": 0}):
            report = catch_up_recent(self.state, Mock(), END)
        self.assertIn("etf-shares", report["pending"])

        def fill(_root, _transport, name, *_args):
            if name == "etf-shares":
                with closing(sqlite3.connect(self.path)) as db, db:
                    db.execute("INSERT INTO etf_shares_daily VALUES ('510500', ?)", (DAYS[2],))

        with patch("market_close_agent.ingest.catchup.run_ingest", side_effect=fill):
            report = catch_up_recent(self.state, Mock(), END)
        self.assertNotIn("etf-shares", report["pending"])
        self.assertEqual(self.check("etf-shares")["status"], "current")

    def test_schema_problem_does_not_hide_other_datasets(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE TABLE sse_margin_summary(wrong_name TEXT)")
            db.execute("CREATE TABLE bse_margin_summary(trade_date TEXT)")
            db.executemany("INSERT INTO bse_margin_summary VALUES (?)", [(d,) for d in DAYS[1:]])
        with patch("market_close_agent.ingest.catchup.run_ingest"):
            result = catch_up_recent(self.state, Mock(), END)
        self.assertIn("sse-margin", result["failed"])
        self.assertIn("trade_date", result["errors"]["sse-margin"])
        self.assertIn("bse-margin", result["updated"])

    def test_bad_task_id_rejected_before_thread_start(self):
        wb = Workbench(self.state)
        for task_id in ("ingest:", "ingest:indices", "ingest:indices:inc:x"):
            self.assertFalse(wb.start_task(task_id)["ok"])

    def run_report(self, custom=False):
        state = {"510300": {"history": {"2026-12-29": [123, 100]}}}
        argv = ["--state-dir", str(self.state)]
        if custom:
            argv.extend(["--huijin-state", str(self.state / "custom.json")])
        with (patch("market_close_agent.cli.local_now", return_value=datetime(2026, 12, 30, 8)),
              patch("market_close_agent.cli.load_huijin_state", side_effect=[state] if custom else [{}, state]),
              patch("market_close_agent.cli.catch_up_recent"),
              patch("market_close_agent.cli.huijin_report", return_value=[]),
              patch("market_close_agent.cli.build_graph") as graph):
            graph.return_value.invoke.return_value = {"result": {"report_date": "2026-12-30"}}
            self.assertEqual(main([*argv, "huijin"]), 0)

    def test_report_syncs_after_checkpoint_save(self):
        self.run_report()
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT trade_date,shares FROM etf_shares_daily").fetchall(),
                             [("2026-12-29", 123)])

    def test_custom_checkpoint_stays_out_of_default_database(self):
        self.run_report(custom=True)
        self.assertTrue((self.state / "custom.json").exists())
        self.assertFalse(self.path.exists())

    def test_failed_mirror_does_not_lose_checkpoint(self):
        with (patch("market_close_agent.cli.run_ingest", side_effect=sqlite3.Error("busy")),
              self.assertLogs("market_close_agent.cli", level="WARNING") as logs):
            self.run_report()
        self.assertIn("ingest etf-shares", logs.output[-1])
        self.assertTrue((self.state / "huijin-holdings-state.json").exists())
