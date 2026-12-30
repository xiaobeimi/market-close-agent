"""Smoke tests for the local workbench (seed, CRUD, valuation recompute)."""

import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from market_close_agent.workbench import (
    VALUATION_UNIVERSE,
    Workbench,
    _apply_temperature,
)
from market_close_agent.workbench_page import PAGE


def _state(root: Path) -> Path:
    state = root / ".state"
    state.mkdir()
    with sqlite3.connect(state / "exchange.sqlite3") as connection:
        connection.execute(
            "CREATE TABLE index_hs300 (trade_date TEXT, pe_ttm REAL)")
        connection.executemany(
            "INSERT INTO index_hs300 VALUES (?, ?)",
            [(f"2026-01-{day:02d}", float(day)) for day in range(1, 29)],
        )
    return state


class WorkbenchTest(unittest.TestCase):
    def test_seed_and_crud(self):
        with TemporaryDirectory() as directory:
            workbench = Workbench(_state(Path(directory)))
            state = workbench.state()
            self.assertEqual(len(state["items"]), 6)
            self.assertEqual([], state["assets"])
            self.assertEqual(
                len(state["valuation_rows"]), len(VALUATION_UNIVERSE),
            )
            a_share = [r["code"] for r in state["valuation_rows"]
                       if r["section"] == "A股核心宽基"]
            self.assertEqual(
                a_share,
                ["000985", "000001", "399006", "399001", "000688",
                 "000016", "000300", "000905", "000852", "932000"],
            )
            self.assertNotIn(
                "399330", {r["code"] for r in state["valuation_rows"]})
            created = workbench.save("workbench_item", {"title": "新选题"})
            self.assertTrue(created["ok"])
            self.assertTrue(workbench.delete("workbench_item", created["id"])["ok"])
            self.assertEqual(len(workbench.state()["items"]), 6)

    def test_valuation_board_shows_pe_and_pb_once(self):
        import json
        from market_close_agent.valuation_article import COLUMNS
        self.assertEqual(COLUMNS, ("指数", "PE", "PB", "指数温度", "判断"))
        self.assertIn("const headings=" + json.dumps(COLUMNS, ensure_ascii=False), PAGE)
        self.assertNotIn("<th>主指标</th>", PAGE)
        self.assertNotIn("<th>近5年估值温度</th>", PAGE)
        self.assertIn("const temp=r.temperature_10y", PAGE)
        self.assertNotIn("主看", PAGE)
        self.assertNotIn("展示规则", PAGE)
        self.assertNotIn("样本起始", PAGE)
        self.assertNotIn('class="sub"', PAGE)
        self.assertNotIn("本地版 · exchange.sqlite3", PAGE)
        self.assertNotIn('href="/valuation-article"', PAGE)
        self.assertNotIn('id="valuationReportBtn"', PAGE)
        self.assertIn('id="valuationArticleBtn"', PAGE)
        self.assertIn(">公众号文章（一键复制）</button>", PAGE)
        self.assertIn("$('valuationArticleBtn').onclick", PAGE)

    def test_refresh_valuation_from_local_history(self):
        with TemporaryDirectory() as directory:
            workbench = Workbench(_state(Path(directory)))
            result = workbench.refresh_valuation()
            self.assertIn("沪深300", result["updated"])
            row = next(r for r in workbench.state()["valuation_rows"]
                       if r["code"] == "000300")
            self.assertEqual(row["pe_value"], "28.00倍")
            self.assertEqual(row["pct_10y"], 100.0)

    def test_refresh_fills_shanghai_composite_from_valuation_table(self):
        with TemporaryDirectory() as directory:
            state = Path(directory) / ".state"
            state.mkdir()
            with sqlite3.connect(state / "exchange.sqlite3") as connection:
                connection.execute(
                    "CREATE TABLE index_valuation_daily ("
                    "index_code TEXT, trade_date TEXT, pe_ttm REAL)")
                connection.executemany(
                    "INSERT INTO index_valuation_daily VALUES (?, ?, ?)",
                    [("000001", f"2026-01-{day:02d}", 10.0 + day / 10)
                     for day in range(1, 29)],
                )
                connection.execute(
                    "CREATE TABLE index_pb_monthly ("
                    "index_code TEXT, month_end_date TEXT, pb REAL)")
                connection.executemany(
                    "INSERT INTO index_pb_monthly VALUES (?, ?, ?)",
                    [("000001", f"2026-01-{day:02d}", 1.2 + day / 100)
                     for day in range(1, 29)],
                )
            workbench = Workbench(state)
            result = workbench.refresh_valuation()
            self.assertIn("上证指数", result["updated"])
            row = next(r for r in workbench.state()["valuation_rows"]
                       if r["code"] == "000001")
            self.assertEqual(row["pe_value"], "12.80倍")
            self.assertEqual(row["pb_value"], "1.48倍")
            self.assertEqual(row["current_value"], row["pe_value"])

    def test_valuation_temperature_uses_equal_weights_for_available_metrics(self):
        both = _apply_temperature({
            "pe_pct_5y": 20.0, "pe_pct_10y": 30.0,
            "pb_pct_5y": 80.0, "pb_pct_10y": 70.0,
        })
        self.assertEqual(50.0, both["temperature_5y"])
        self.assertEqual(50.0, both["temperature_10y"])
        self.assertEqual(50.0, both["pct_10y"])

        pe_only = _apply_temperature({
            "pe_pct_5y": 20.0, "pe_pct_10y": 30.0,
            "pb_pct_5y": None, "pb_pct_10y": None,
        })
        self.assertEqual(20.0, pe_only["temperature_5y"])
        self.assertEqual(30.0, pe_only["temperature_10y"])

        pb_only = _apply_temperature({
            "pe_pct_5y": None, "pe_pct_10y": None,
            "pb_pct_5y": 80.0, "pb_pct_10y": 70.0,
        })
        self.assertEqual(80.0, pb_only["temperature_5y"])
        self.assertEqual(70.0, pb_only["temperature_10y"])


class ConsoleTaskTest(unittest.TestCase):
    def test_catalog_covers_reports_and_all_datasets(self):
        from market_close_agent.ingest.registry import DATASETS
        from market_close_agent.workbench import INGEST_DATASETS

        self.assertEqual({name for name, _ in INGEST_DATASETS},
                         set(DATASETS))
        with TemporaryDirectory() as directory:
            workbench = Workbench(_state(Path(directory)))
            ids = {t["id"] for t in workbench.state()["tasks"]}
            for expected in ("morning", "huijin", "buffett", "futures",
                             "leverage", "industry-momentum",
                             "market-analysis", "volume", "full-history",
                             "run-tests", "ingest:index-valuation:full",
                             "ingest:index-pb:inc"):
                self.assertIn(expected, ids)
            self.assertFalse(workbench.state()["busy"])

    def test_unknown_task_and_busy_mutex(self):
        with TemporaryDirectory() as directory:
            workbench = Workbench(_state(Path(directory)))
            self.assertFalse(workbench.start_task("nope")["ok"])
            self.assertFalse(
                workbench.start_task("ingest:nope:inc")["ok"])
            workbench.task_states["morning"] = {"running": True}
            self.assertTrue(workbench.state()["busy"])
            self.assertFalse(workbench.start_task("huijin")["ok"])
            self.assertFalse(workbench.start_catchup()["ok"])
            self.assertFalse(workbench.start_daily()["ok"])
            self.assertFalse(workbench.restart()["ok"])

    def test_task_argv_steps(self):
        with TemporaryDirectory() as directory:
            workbench = Workbench(_state(Path(directory)))
            self.assertEqual(workbench._task_argv_steps("morning"),
                             [["morning"]])
            self.assertEqual(
                workbench._task_argv_steps("ingest:index-valuation:full"),
                [["ingest", "index-valuation", "--refresh"]])
            full = workbench._task_argv_steps("full-history")
            self.assertIn(["ingest", "index-valuation", "--refresh"], full)
            self.assertIn(["ingest", "index-pb"], full)
            self.assertIn(["ingest", "ths-valuation", "--refresh"], full)
            self.assertNotIn(["ingest", "index-pe-ttm-ths", "--refresh"], full)
            catalog = {t["id"]: t for t in workbench.state()["tasks"]}
            self.assertEqual(catalog["ingest:indices:inc"]["button"], "增量")
            self.assertEqual(catalog["ingest:indices:full"]["button"], "全量")
            self.assertEqual(
                catalog["ingest:indices:inc"]["module_label"],
                catalog["ingest:indices:full"]["module_label"])

    def test_console_tab_and_buttons_in_page(self):
        for needle in ("控制台", "报告生成", 'data-tab="report"',
                       "tab-report", "reportTasks", "consoleTasks",
                       "data-task", "restartBtn", "/api/task", "/api/restart",
                       "数据抓取与维护在这里", "运行日志", "consoleLog",
                       "renderConsoleTasks", "同一模块的增量、全量放在同一行"):
            self.assertIn(needle, PAGE)
        # 日报只在「报告生成」页签出现，不再有单独的收盘日报页签
        self.assertNotIn('data-tab="daily"', PAGE)
        self.assertNotIn("tab-daily", PAGE)
        # 收盘日报卡片在其他报告任务容器之前
        self.assertLess(PAGE.index('id="dailyBtn"'),
                        PAGE.index('id="reportTasks"'))


class DailyFailureAndTargetDateTest(unittest.TestCase):
    def _workbench_with_calendar(self, directory):
        state = _state(Path(directory))
        with sqlite3.connect(state / "exchange.sqlite3") as connection:
            connection.execute(
                "CREATE TABLE market_calendar (trade_date TEXT,"
                " cn_open INTEGER, hk_open INTEGER, us_open INTEGER)")
            connection.executemany(
                "INSERT INTO market_calendar VALUES (?, ?, 0, 0)",
                [("2026-12-24", 1), ("2026-12-25", 1),
                 ("2026-12-26", 0), ("2026-12-27", 0),
                 ("2026-12-28", 1)],
            )
        return Workbench(state)

    def test_daily_target_date_weekend_and_before_close(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        shanghai = ZoneInfo("Asia/Shanghai")
        with TemporaryDirectory() as directory:
            workbench = self._workbench_with_calendar(directory)
            # Sunday 10:41: most recent trading day is Friday 12-25.
            self.assertEqual(
                workbench._daily_target_date(
                    datetime(2026, 12, 27, 10, 41, tzinfo=shanghai)
                ).isoformat(), "2026-12-25")
            # Monday before the close: still Friday, no intraday data.
            self.assertEqual(
                workbench._daily_target_date(
                    datetime(2026, 12, 28, 10, 0, tzinfo=shanghai)
                ).isoformat(), "2026-12-25")
            # Monday after 16:00: today.
            self.assertEqual(
                workbench._daily_target_date(
                    datetime(2026, 12, 28, 16, 5, tzinfo=shanghai)
                ).isoformat(), "2026-12-28")

    def test_daily_systemexit_message_reaches_state(self):
        import sys
        from unittest.mock import patch

        def fake_cli(argv):
            print("错误：今天的收盘行情要等到上海时间 16:00 之后才能拉取。",
                  file=sys.stderr)
            raise SystemExit(1)

        with TemporaryDirectory() as directory:
            workbench = self._workbench_with_calendar(directory)
            with patch("market_close_agent.cli.main", fake_cli):
                workbench._run_daily()
            result = workbench.daily_state["result"]
            self.assertIn("16:00", result["error"])
            self.assertNotEqual(result["error"], "1")

    def test_task_systemexit_message_reaches_state(self):
        import sys
        from unittest.mock import patch

        def fake_cli(argv):
            print("错误：数据源暂不可用，请稍后再试。", file=sys.stderr)
            raise SystemExit(1)

        with TemporaryDirectory() as directory:
            workbench = Workbench(_state(Path(directory)))
            with patch("market_close_agent.cli.main", fake_cli):
                workbench._run_task("morning")
            result = workbench.task_states["morning"]["result"]
            self.assertFalse(result["ok"])
            self.assertIn("数据源暂不可用", result["error"])
            logs = "\n".join(workbench.task_states["morning"].get("logs") or [])
            self.assertIn("数据源暂不可用", logs)
            self.assertIn("数据源暂不可用", result["detail"])

    def test_task_success_keeps_stdout_in_console_logs(self):
        from unittest.mock import patch

        def fake_cli(argv):
            print("指数日线已更新")
            return 0

        with TemporaryDirectory() as directory:
            workbench = Workbench(_state(Path(directory)))
            with patch("market_close_agent.cli.main", fake_cli):
                workbench._run_task("ingest:indices:inc")
            state = workbench.task_states["ingest:indices:inc"]
            self.assertTrue(state["result"]["ok"])
            logs = "\n".join(state.get("logs") or [])
            self.assertIn("指数日线已更新", logs)
            self.assertIn("指数日线已更新", state["result"]["detail"])
