"""Daily-report modules: breadth store, ERP/margin/copper/basis, prune."""

import re
import sqlite3
import unittest
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from market_close_agent.daily_modules import (
    build_daily_modules,
    store_breadth,
)
from market_close_agent.models import VALUATION_INDICES
from market_close_agent.outputs import (
    benchmark_sections,
    daily_report,
    daily_wechat_html,
    prune_old_daily_reports,
)
from market_close_agent.workbench import Workbench
from market_close_agent.workbench_page import PAGE

END = date(2026, 12, 25)


def _seed(state: Path) -> None:
    state.mkdir(parents=True)
    days = [END - timedelta(days=offset) for offset in range(400, -1, -1)]
    days = [day for day in days if day.weekday() < 5]
    with sqlite3.connect(state / "exchange.sqlite3") as connection:
        connection.executescript(
            """
            CREATE TABLE index_valuation_daily (
                index_code TEXT, trade_date TEXT, pe_ttm REAL);
            CREATE TABLE cn_treasury_10y (trade_date TEXT, yield_pct REAL);
            CREATE TABLE index_szzs (trade_date TEXT, close REAL, pe_ttm REAL);
            CREATE TABLE index_hs300 (trade_date TEXT, close REAL, pe_ttm REAL);
            CREATE TABLE index_zz500 (trade_date TEXT, close REAL, pe_ttm REAL);
            CREATE TABLE index_sz50 (trade_date TEXT, close REAL, pe_ttm REAL);
            CREATE TABLE index_zz1000 (trade_date TEXT, close REAL, pe_ttm REAL);
            CREATE TABLE a_share_market_daily (
                trade_date TEXT, total_float_cap REAL);
            CREATE TABLE sse_margin_summary (
                trade_date TEXT, margin_balance REAL);
            CREATE TABLE szse_margin_summary (
                trade_date TEXT, margin_balance REAL);
            CREATE TABLE bse_margin_summary (
                trade_date TEXT, margin_balance REAL);
            CREATE TABLE commodity_daily (
                series_code TEXT, trade_date TEXT, close REAL);
            CREATE TABLE cffex_futures_daily (
                contract_code TEXT, trade_date TEXT, close REAL,
                index_close REAL, basis REAL, basis_pct REAL);
            """
        )
        for index, day in enumerate(days):
            stamp = day.isoformat()
            for code in VALUATION_INDICES:
                connection.execute(
                    "INSERT INTO index_valuation_daily VALUES (?, ?, ?)",
                    (code, stamp, 10.0 + index / 100),
                )
            connection.execute(
                "INSERT INTO cn_treasury_10y VALUES (?, ?)", (stamp, 1.8))
            connection.execute(
                "INSERT INTO index_szzs VALUES (?, ?, ?)",
                (stamp, 3500.0 + index, 14.0))
            connection.execute(
                "INSERT INTO index_hs300 VALUES (?, ?, ?)",
                (stamp, 3900.0 + index, 13.0))
            for table, close in (("index_zz500", 6000.0),
                                 ("index_sz50", 2700.0),
                                 ("index_zz1000", 5900.0)):
                connection.execute(
                    f"INSERT INTO {table} VALUES (?, ?, ?)",
                    (stamp, close, 20.0))
            connection.execute(
                "INSERT INTO a_share_market_daily VALUES (?, ?)",
                (stamp, 8.0e13))
            connection.execute(
                "INSERT INTO sse_margin_summary VALUES (?, ?)",
                (stamp, 1.1e12))
            connection.execute(
                "INSERT INTO szse_margin_summary VALUES (?, ?)",
                (stamp, 1.0e12))
            connection.execute(
                "INSERT INTO bse_margin_summary VALUES (?, ?)",
                (stamp, 5.0e9))
            connection.execute(
                "INSERT INTO commodity_daily VALUES ('LME_CU_CASH', ?, ?)",
                (stamp, 9000.0 + index))
            connection.execute(
                "INSERT INTO commodity_daily VALUES ('BRENT', ?, ?)",
                (stamp, 70.0))
        for contract, close in (("IF", 3850.0), ("IC", 6250.0),
                                ("IH", 2700.0), ("IM", 5900.0)):
            connection.execute(
                "INSERT INTO cffex_futures_daily VALUES (?, ?, ?, NULL, NULL, NULL)",
                (contract, END.isoformat(), close),
            )


class DailyModulesTest(unittest.TestCase):
    def test_modules_from_stored_history(self):
        with TemporaryDirectory() as directory:
            state = Path(directory) / ".state"
            _seed(state)
            modules = build_daily_modules(
                state, END,
                {"indices": []},
                dividend_loader=lambda code, day: 2.5,
            )
            self.assertEqual(
                [row["code"] for row in modules["valuation_indices"]],
                list(VALUATION_INDICES),
            )
            self.assertIn("000001", VALUATION_INDICES)
            self.assertIn("000922", VALUATION_INDICES)
            codes = list(VALUATION_INDICES)
            self.assertEqual(
                codes[codes.index("399006") + 1], "399001")
            self.assertEqual(
                codes[codes.index("399001") + 1], "000688")
            anchor = modules["valuation_indices"][0]
            self.assertIsNotNone(anchor["pe_percentile_5y"])
            self.assertIsNotNone(anchor["pe_percentile_10y"])
            self.assertEqual(anchor["dividend_yield_pct"], 2.5)
            for key in ("erp", "margin", "copper_oil"):
                self.assertIn("primary", modules[key], key)
                self.assertGreater(len(modules[key]["primary"]["points"]), 60)
            self.assertIn("两融余额", modules["margin"]["markdown"])
            basis = modules["futures_basis"]["rows"]
            self.assertEqual(len(basis), 4)
            self.assertTrue(all(row["basis"] is not None for row in basis))

    def test_shenzhen_component_cni_snapshot_fallback(self):
        # No stored Legulegu history: CNI snapshot gives current PE,
        # percentiles and dividend yield stay blank.
        with TemporaryDirectory() as directory:
            state = Path(directory) / ".state"
            state.mkdir()
            with sqlite3.connect(state / "exchange.sqlite3") as connection:
                connection.execute(
                    "CREATE TABLE cni_index_valuation_daily ("
                    "index_code TEXT, trade_date TEXT, pe_ttm REAL)")
                connection.executemany(
                    "INSERT INTO cni_index_valuation_daily VALUES (?, ?, ?)",
                    [("399001", "2026-12-24", 19.40),
                     ("399001", "2026-12-25", 19.57)],
                )
            modules = build_daily_modules(
                state, END, {"indices": []},
                dividend_loader=lambda code, day: 2.5,
            )
            row = next(r for r in modules["valuation_indices"]
                       if r["code"] == "399001")
            self.assertEqual(row["name"], "深证成指")
            self.assertEqual(row["pe_ttm"], 19.57)
            self.assertEqual(row["pe_date"], "2026-12-25")
            self.assertIsNone(row["pe_percentile_5y"])
            self.assertIsNone(row["pe_percentile_10y"])
            self.assertIsNone(row["dividend_yield_pct"])

    def test_breadth_is_stored_once_per_day(self):
        with TemporaryDirectory() as directory:
            state = Path(directory) / ".state"
            state.mkdir()
            report = {
                "trade_date": END.isoformat(), "market_source": "tencent",
                "metrics": {
                    "listed_in_snapshot": 5400, "traded": 5350,
                    "advancing": 3000, "declining": 2200, "unchanged": 150,
                    "median_return_pct": 0.42,
                    "total_turnover_cny": 1.2e12,
                },
                "closing_limits": {"up": 60, "down": 5},
            }
            store_breadth(state, report)
            store_breadth(state, report)
            with sqlite3.connect(state / "exchange.sqlite3") as connection:
                rows = connection.execute(
                    "SELECT advancing, limit_up, source "
                    "FROM market_breadth_daily").fetchall()
                comments = connection.execute(
                    "SELECT COUNT(*) FROM schema_column_comment "
                    "WHERE table_name = 'market_breadth_daily'").fetchone()[0]
            self.assertEqual(rows, [(3000, 60, "tencent")])
            self.assertGreater(comments, 0)

    def test_benchmark_table_has_60_day_column(self):
        rows = lambda value: [{"name": "沪深300", "percent": value}]
        lines = benchmark_sections({"index_rankings": {
            "5": rows(1.0), "20": rows(2.0), "60": rows(3.0)}})
        text = "\n".join(lines)
        self.assertIn("| 20日排名 | 指数 | 近5日 | 近20日 | 近60日 |", text)
        self.assertIn("+3.00%", text)

    def test_prune_keeps_only_latest_daily_report(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ("daily-2026-12-24.html", "daily-2026-12-24.md",
                         "daily-2026-12-25.html", "daily-2026-12-25.json",
                         "morning-2026-12-24.html", "huijin-2026-12-24.html"):
                (root / name).write_text("x")
            removed = prune_old_daily_reports(root, END)
            self.assertEqual(len(removed), 2)
            self.assertTrue((root / "daily-2026-12-25.html").exists())
            self.assertTrue((root / "morning-2026-12-24.html").exists())
            self.assertTrue((root / "huijin-2026-12-24.html").exists())

    def test_workbench_daily_button_and_latest_report(self):
        self.assertIn('id="dailyBtn"', PAGE)
        self.assertIn("/api/daily", PAGE)
        self.assertIn("/daily-report", PAGE)
        with TemporaryDirectory() as directory:
            state = Path(directory) / ".state"
            (state / "reports").mkdir(parents=True)
            (state / "reports" / "daily-2026-12-25.html").write_text(
                "<html>日报</html>")
            workbench = Workbench(state)
            self.assertEqual(
                workbench.state()["daily"]["latest"]["trade_date"],
                "2026-12-25",
            )
            self.assertIn("日报", workbench.latest_daily_html().decode())

    def test_daily_report_module_order(self):
        with TemporaryDirectory() as directory:
            state = Path(directory) / ".state"
            _seed(state)
            modules = build_daily_modules(state, END, {"indices": []})
            report = {
                "trade_date": END.isoformat(),
                "metrics": {
                    "total_turnover_cny": 1.2e12, "missing_turnover": 0,
                    "advancing": 3000, "declining": 2200, "unchanged": 150,
                    "median_return_pct": 0.42,
                },
                "previous_session": {"turnover_cny": 1.1e12},
                "closing_limits": {"up": 60, "down": 5},
                "valuation": {
                    "indices": modules["valuation_indices"],
                    "treasury_10y": {}, "buffett_indicator": {
                        "percent": 80.0, "market_cap_cny": 1.0e14,
                        "market_cap_date": END.isoformat(),
                        "gdp": {"cny": 1.25e14, "year": 2025},
                    },
                },
                "buffett_trend": {},
                "benchmark_tracking": {"index_rankings": {
                    window: [{"name": "沪深300", "percent": 1.0}]
                    for window in ("5", "20", "60")}},
                "futures_positions": None,
                "daily_modules": modules,
                "watchlist": [],
            }
            _json, markdown_path, html_path = daily_report(
                state / "reports", report)
            markdown = markdown_path.read_text()
            headings = [
                "## 市场估值锚", "## 股债性价比", "## 宽基指数涨跌幅",
                "## 两融数据", "## 股指期货数据", "## 铜油比与巴菲特指数",
            ]
            positions = [markdown.index(heading) for heading in headings]
            self.assertEqual(positions, sorted(positions))
            self.assertIn("上证指数", markdown)
            self.assertIn("中证红利", markdown)
            self.assertIn("借钱炒股", markdown)
            html = html_path.read_text()
            self.assertIn("复制正文", html)
            self.assertIn("data:image/png;base64,", html)
            # No thousands separators in the daily report (3276, not 3,276).
            visible = re.sub(r"base64,[A-Za-z0-9+/=]+", "", html)
            self.assertIsNone(
                re.search(r"\d,\d{3}(?:\.\d+)?", visible), visible[:2000])
            self.assertIsNone(
                re.search(r"\d,\d{3}(?:\.\d+)?", markdown))
            self.assertIn("上涨3000家", markdown)
            self.assertNotIn("利率与汇率", markdown)
            self.assertNotIn("利率与汇率", html)
        self.assertNotIn("letter-spacing:.35em", html)  # 无眉题小标题


    def test_valuation_and_ranking_tables_aligned_with_names(self):
        lines = [
            "## 市场估值锚", "",
            "| 指数 | 滚动市盈率 | PE日期 | 近5年分位 | 近10年分位 | 样本起始 | 股息率 | 股息率日期 |",
            "| --- | ---: | --- | ---: | ---: | --- | ---: | --- |",
            "| 中证全指（全A代表） | 15.96倍 | 2026-12-25 | 57.02% | 41.73% | 2011-06-28 | 1.93% | 2026-12-24 |",
            "| 沪深300 | 13.05倍 | 2026-12-25 | 66.23% | 47.16% | 2011-06-28 | 2.63% | 2026-12-24 |",
            "", "## 宽基指数涨跌幅", "",
            "| 20日排名 | 指数 | 近5日 | 近20日 | 近60日 |",
            "| ---: | --- | ---: | ---: | ---: |",
            "| 1 | 中证500 | -2.47% | +0.07% | -17.13% |",
            "| 2 | 沪深300 | -2.20% | -3.94% | -12.08% |",
        ]
        html = daily_wechat_html(lines, b"")
        self.assertNotIn(";'>", html)
        self.assertNotIn("利率与汇率", html)
        self.assertNotIn("letter-spacing:.35em", html)  # 无眉题小标题
        tables = re.findall(r"<table.*?</table>", html, re.S)
        self.assertEqual(2, len(tables))
        expected_names = [["指数", "中证全指（全A代表）", "沪深300"],
                          ["20日排名", "1", "2"]]
        for table, names in zip(tables, expected_names):
            rows = re.findall(r"<tr>(.*?)</tr>", table, re.S)
            widths = []
            for row, name in zip(rows, names):
                cells = [re.sub(r"<[^>]+>", "", cell).strip()
                         for cell in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", row, re.S)]
                widths.append(len(cells))
                self.assertTrue(all(cells), cells)
                self.assertEqual(name, cells[0])
            self.assertEqual(1, len(set(widths)), widths)
        self.assertIn("中证500", tables[1])
        self.assertIn("overflow-x:auto", html)
        self.assertIn("white-space:nowrap", html)

    def test_daily_tab_and_pipeline_sync(self):
        # 收盘日报并入「报告生成」页签，不再有单独的日报页签
        self.assertIn('data-tab="report"', PAGE)
        self.assertIn('id="tab-report"', PAGE)
        self.assertNotIn('data-tab="daily"', PAGE)
        self.assertNotIn("dailyBtn", PAGE.split("<nav>")[0])
        with TemporaryDirectory() as directory:
            state = Path(directory) / ".state"
            state.mkdir()
            workbench = Workbench(state)
            (state / "reports").mkdir()
            (state / "reports" / "daily-2026-12-25.md").write_text(
                "# 每日数据复盘：宽基估值、两融比例、股债利差、股指期货等（2026年12月25日更新）\n",
                encoding="utf-8")
            latest = {"trade_date": "2026-12-25",
                      "html": str(state / "reports" / "daily-2026-12-25.html"),
                      "generated_at": "2026-12-25 17:30"}
            workbench._sync_daily_pipeline_item(latest)
            workbench._sync_daily_pipeline_item(latest)
            items = [i for i in workbench.state()["items"]
                     if i["title"].startswith("每日数据复盘：宽基估值")]
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["status"], "待发布")
            self.assertEqual(items[0]["col"], "收盘日报")
            # Marking published survives a same-day regeneration.
            workbench.save("workbench_item",
                           {**items[0], "status": "已发布"})
            workbench._sync_daily_pipeline_item(latest)
            item = next(i for i in workbench.state()["items"]
                        if i["title"].startswith("每日数据复盘：宽基估值"))
            self.assertEqual(item["status"], "已发布")


if __name__ == "__main__":
    unittest.main()
