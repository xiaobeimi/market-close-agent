import json
import unittest
from datetime import date, datetime, timedelta
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import requests

from market_close_agent.benchmarks import (
    ETF_CODES,
    TENCENT_INDEX_SYMBOLS,
    distances_from_low,
    share_statistics,
)
from market_close_agent.cffex import (
    RankPosition,
    aggregate_positions,
    parse_position_rank,
    position_change_frequencies,
)
from market_close_agent.graph import build_graph
from market_close_agent.huijin import (
    HUIJIN_STATE_VERSION,
    REFERENCE_SHARES_2025,
    advance_holding,
    holding_baselines,
    holding_checkpoint,
    huijin_trend_start,
    load_huijin_state,
    position_rows,
    position_summary,
)
from market_close_agent.models import SHANGHAI, DataUnavailable
from market_close_agent.morning import MORNING_ETFS
from market_close_agent.outputs import (
    benchmark_sections,
    buffett_report,
    daily_report,
    daily_wechat_html,
    huijin_estimate_html,
    huijin_report,
    huijin_trends_html,
    morning_report,
    prune_daily_reports,
    prune_reports,
    valuation_tables,
    volume_chart,
)
from market_close_agent.providers import Providers, Requests, quote
from market_close_agent.rate_limit import EastmoneyRateLimiter, retry_after_seconds
from market_close_agent.service import MarketService
from market_close_agent.store import Store


class WorkflowTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.store = Store(self.root / "market.sqlite3")
        self.providers = Mock(spec=Providers)
        self.service = MarketService(
            self.store, self.providers, ("tencent", "eastmoney"), ("sina", "tencent")
        )
        self.today = date(2026, 12, 4)
        self.now = datetime(2026, 12, 4, 17, tzinfo=SHANGHAI)
        self.providers.calendar.return_value = [
            "2026-12-02",
            "2026-12-03",
            "2026-12-04",
        ]
        self.providers.index_closes.return_value = {}
        self.providers.index_quotes.return_value = {}
        self.providers.eastmoney_index_closes.return_value = {}
        self.providers.sse_etf_shares.return_value = {}
        self.providers.szse_etf_shares.return_value = {}
        self.providers.annual_nominal_gdp.return_value = {"year": 2025, "cny": 100e12}

    def test_buffett_indicator_uses_exchange_a_shares_and_beijing_caps(self):
        self.providers.exchange_a_share_cap.return_value = 90e12
        snapshot = {
            "trade_date": self.today.isoformat(),
            "source": "tencent",
            "quotes": [
                quote("sh600000", "沪市", 10, 0, 1, 1, market_cap_cny=30e12),
                quote("bj920001", "北交所", 10, 0, 1, 1, market_cap_cny=2e12),
            ],
        }
        self.assertEqual(92, self.service.buffett_indicator(self.today, snapshot)["percent"])
        snapshot["quotes"][1]["market_cap_cny"] = None
        self.assertIsNone(self.service.buffett_indicator(self.today, snapshot)["percent"])

    def test_daily_fallback_report_and_closing_limit_cache(self):
        self.providers.market.side_effect = [
            DataUnavailable("upstream limited"),
            [
                quote("sh600000", "浦发银行", 10, 2, 1_000_000, 1_500_000_000_000),
                quote("sz000001", "平安银行", 20, -1, 2_000_000, 500_000_000_000),
                quote("bj920001", "示例", None, None, None, None),
            ],
        ]
        self.providers.market_totals.return_value = {
            "volume_shares": 240_000_000,
            "turnover_cny": 2_500_000_000_000.0,
        }
        self.providers.closing_limits.side_effect = [
            DataUnavailable("no verified response"),
            {"up": 0, "down": 1},
        ]
        self.providers.calendar.return_value[:0] = [
            "2016-12-02",
            "2021-12-03",
            "2021-12-06",
        ]
        self.providers.index_pe_history.return_value = {
            "2021-12-04": 10.0,
            "2021-12-06": 13.0,
            "2026-12-02": 15.0,
            "2026-12-03": 16.0,
            "2026-12-04": 15.0,
        }
        self.providers.index_dividend_yield.return_value = 1.94
        self.providers.treasury_yields.return_value = {
            "cn": {"date": "2026-12-04", "percent": 1.558},
            "us": {"date": "2026-12-03", "percent": 5.08},
        }
        self.providers.usd_cny_parity.return_value = 6.7050
        self.providers.futures_ranks.return_value = [
            RankPosition("中信期货(代客)", 10, 1, "中信期货(代客)", 15, 0),
        ]
        graph = build_graph(
            self.service, interpret=lambda result: str(result["metrics"]["traded"])
        )
        request = {
            "task": "daily",
            "day": self.today,
            "now": self.now,
            "watchlist": ["sh600000"],
            "refresh": False,
        }
        with self.assertLogs("market_close_agent.service", level="INFO") as logs:
            output = graph.invoke(request)
        self.assertTrue(
            any(
                "Completed daily report data collection" in message
                for message in logs.output
            )
        )
        result = output["result"]
        self.assertEqual("2", output["interpretation"])
        self.assertEqual("eastmoney", result["market_source"])
        self.assertEqual(300_000_000, result["metrics"]["total_volume_shares"])
        self.assertEqual(0.5, result["metrics"]["median_return_pct"])
        self.assertEqual("2026-12-03", result["previous_session"]["trade_date"])
        self.assertIsNone(result["closing_limits"])
        json_path, markdown_path, html_path = daily_report(self.root, result)
        self.assertEqual(result, json.loads(json_path.read_text()))
        html = html_path.read_text()
        self.assertIn('id="copy"', html)
        self.assertIn("复制正文", html)
        self.assertIn('<table style="', html)
        self.assertIn("浦发银行", html)
        markdown = markdown_path.read_text()
        sections = markdown.strip().split("\n\n")
        title, overview = sections[:2]
        valuation_title = next(
            section for section in sections if section == "## 市场估值锚")
        risk_notice = sections[-1]
        self.assertEqual(
            "**股市有风险，投资需谨慎。本文仅作为自己对市场理解的记录，"
            "不构成任何投资建议。投资者应自行承担投资风险。**",
            risk_notice,
        )
        valuation = markdown.split("## 市场估值锚\n", 1)[1].split(
            "## 宽基指数涨跌幅\n", 1
        )[0]
        watch_title, watch_row = sections[-3:-1]
        self.assertGreater(html.index("股市有风险，投资需谨慎"), html.index("浦发银行"))
        self.assertEqual("# 每日数据复盘：宽基估值、两融比例、股债利差、股指期货等（2026年12月4日更新）", title)
        self.assertEqual(
            "今天A股成交量2.00万亿元，较上一交易日减少5000.00亿元，降幅20.00%。"
            "个股涨跌幅中位数0.50%，上涨1家，下跌1家，平盘0家，涨停、跌停家数暂无。",
            overview,
        )
        self.assertEqual("## 自选股", watch_title)
        self.assertIn("浦发银行", watch_row)
        self.assertEqual("## 市场估值锚", valuation_title)
        self.assertIn(
            "| 中证全指（全A代表） | 15.00倍 | 2026-12-04 | 66.67% | "
            "66.67% | 2021-12-06 | 1.94% | 2026-12-04 |",
            valuation,
        )
        self.assertNotIn("利率与汇率", valuation)
        self.assertNotIn("中国10年期国债收益率", valuation)
        self.assertNotIn("美元兑人民币中间价", valuation)
        self.assertIn("| 中证2000 |", valuation)
        self.assertIn("| 科创50 |", valuation)
        self.assertEqual(
            ["中证全指（全A代表）", "上证指数", "创业板指数", "深证成指",
             "科创50",
             "上证50", "沪深300", "中证500", "中证1000", "中证2000",
             "中证红利"],
            [row["name"] for row in result["valuation"]["indices"]],
        )
        self.assertLess(valuation.index("| 上证50 |"), valuation.index("| 沪深300 |"))
        self.assertLess(valuation.index("| 创业板指数 |"), valuation.index("| 深证成指 |"))
        self.assertLess(valuation.index("| 深证成指 |"), valuation.index("| 科创50 |"))
        tail_headings = [
            (2, "股指期货数据"),
            (3, "股指期货持仓"),
            (3, "最近5个交易日持仓与标的指数涨跌"),
            (3, "净持仓变化与下一交易日指数涨跌频率"),
            (3, "巴菲特指数（资产证券化率）"),
            (2, "自选股"),
        ]
        markdown_positions = [
            markdown.index(f"\n{'#' * level} {heading}\n")
            for level, heading in tail_headings
        ]
        html_positions = [
            html.index(f">{heading}</h{level}>") for level, heading in tail_headings
        ]
        self.assertEqual(sorted(markdown_positions), markdown_positions)
        self.assertEqual(sorted(html_positions), html_positions)
        self.assertNotIn("stock_groups", result)
        for text in (markdown, html):
            self.assertNotIn("股票分组", text)
            self.assertNotIn("百元股", text)
            self.assertNotIn("微盘股", text)
        self.assertIn("## 宽基指数涨跌幅", sections)
        etf_section = markdown.split("## “国家队”宽基ETF份额观察\n", 1)[1]
        etf_section = etf_section.split("## 股指期货数据\n", 1)[0].strip()
        self.assertEqual(
            "**备注** 交易所接口已改为凌晨前公布当日ETF份额数据，明早的文章会跟踪国家队宽基ETF持仓。",
            etf_section,
        )
        self.assertIn(
            "| 中信期货代客合计 | 40 | 60 | -20 | +4 | +0 | +4 |",
            markdown_path.read_text(),
        )
        self.assertIn(
            "| 2026-12-04 | IF | 沪深300 | 暂无 | -5 | +1 | +0 | +0 |",
            markdown,
        )
        self.assertIn("### 净持仓变化与下一交易日指数涨跌频率", markdown)
        self.assertIn("| 中信期货代客净增 | 暂无样本 |", markdown)
        self.assertNotIn("同日指数涨跌", markdown)

        recovered = graph.invoke(request)["result"]
        self.assertEqual({"up": 0, "down": 1}, recovered["closing_limits"])
        _, markdown_path, _ = daily_report(self.root, recovered)
        self.assertIn("涨停0家，跌停1家", markdown_path.read_text())
        self.assertEqual(recovered, graph.invoke(request)["result"])
        self.assertEqual(2, self.providers.market.call_count)
        self.assertEqual(2, self.providers.closing_limits.call_count)
        self.providers.market_totals.assert_called_once_with(date(2026, 12, 3))
        self.assertEqual(10, self.providers.index_pe_history.call_count)
        self.assertEqual(10, self.providers.index_dividend_yield.call_count)
        self.assertEqual(
            [self.today, date(2026, 11, 4), date(2026, 11, 3)],
            [call.args[0] for call in self.providers.treasury_yields.call_args_list],
        )
        self.providers.usd_cny_parity.assert_called_once_with(self.today)
        self.assertEqual(20, self.providers.futures_ranks.call_count)

    def test_shared_top_three_indices_are_bold_and_colored_in_ranking(self):
        def rows(names):
            return [{"name": name, "percent": 1.0} for name in names]

        for long_names, expected in (
            (["科创50", "沪深300", "中证500", "上证50"], 1),
            (["科创50", "中证1000", "中证2000", "上证50"], 0),
        ):
            lines = benchmark_sections({"index_rankings": {
                "5": rows(["上证50", "沪深300", "创业板", "科创50"]),
                "20": rows(long_names),
            }})
            markdown = "\n".join(lines)
            self.assertEqual(expected, markdown.count("**沪深300**"))
            self.assertNotIn("**上证50**", markdown)
            self.assertNotIn("**科创50**", markdown)
            html = daily_wechat_html(lines, b"")
            self.assertEqual(expected, html.count(
                '<strong style="color:#c0392b;font-weight:700;">沪深300</strong>'
            ))

    def test_chinext_valuation_uses_available_monthly_pe_without_filling_sessions(self):
        self.providers.index_pe_history.return_value = {
            "2026-10-30": 30.0, "2026-11-30": 40.0, "2026-12-03": 35.0,
        }
        result = self.service.index_pe_valuation(
            "399006", date(2016, 12, 4), self.today,
            ["2026-12-01", "2026-12-02", "2026-12-03"],
        )
        self.assertEqual("2026-12-03", result["pe_date"])
        self.assertEqual(35.0, result["pe_ttm"])
        self.assertEqual(50.0, result["pe_percentile_available"])
        self.assertEqual(2, result["pe_history_observations"])

    def test_rate_month_changes_use_calendar_month_and_available_observations(self):
        self.providers.treasury_yields.return_value = {
            "cn": {"date": "2026-02-27", "percent": 1.8},
            "us": {"date": "2026-02-26", "percent": 4.2},
        }
        self.providers.usd_cny_parity.return_value = 7.0
        changes = self.service.rate_month_changes(
            date(2026, 3, 31),
            {"cn": {"date": "2026-03-31", "percent": 1.9},
             "us": {"date": "2026-03-30", "percent": 4.0}},
            7.07, ["2026-02-27", "2026-03-02"], False,
        )
        self.assertAlmostEqual(10, changes["cn"]["value"])
        self.assertAlmostEqual(-20, changes["us"]["value"])
        self.assertAlmostEqual(1, changes["usd_cny"]["value"])
        self.assertEqual("2026-02-27", changes["usd_cny"]["baseline_date"])
        self.assertEqual(date(2026, 2, 28), self.providers.treasury_yields.call_args.args[0])
        rendered = "\n".join(valuation_tables({
            "indices": [],
            "treasury_10y": {"cn": {"date": "2026-03-31", "percent": 1.9}},
            "usd_cny_parity": 7.07, "rate_month_changes": changes,
        }, "2026-03-31"))
        self.assertNotIn("利率与汇率", rendered)
        self.assertNotIn("中国10年期国债收益率", rendered)
        self.assertNotIn("美元兑人民币中间价", rendered)

    def test_rate_month_changes_do_not_use_stale_or_missing_baselines(self):
        self.providers.treasury_yields.return_value = {
            "cn": {"date": "2026-02-01", "percent": 1.8},
        }
        self.providers.usd_cny_parity.return_value = None
        self.assertEqual({}, self.service.rate_month_changes(
            date(2026, 3, 31),
            {"cn": {"date": "2026-03-31", "percent": 1.9}},
            7.07, ["2026-02-27"], False,
        ))

    def test_futures_comparison_aligns_sessions_and_retries_only_missing_variety(self):
        sessions = [
            "2026-11-27",
            "2026-11-30",
            "2026-12-01",
            "2026-12-02",
            "2026-12-03",
            "2026-12-04",
        ]
        self.providers.calendar.return_value = sessions
        self.providers.index_closes.side_effect = lambda code, start, end: (
            {sessions[0]: 100, sessions[1]: 102, sessions[3]: 103, sessions[4]: 101}
            if code == "000300"
            else dict.fromkeys(sessions, 100)
        )
        self.providers.index_quotes.return_value = {"000300": 110}
        ranks = [RankPosition("中信期货(代客)", 10, 1, "其他机构", 15, 2)]
        self.providers.futures_ranks.return_value = ranks
        missing = (self.today, "IC")

        def rankings(day, variety):
            if (day, variety) == missing:
                raise DataUnavailable("not published")
            return ranks

        self.providers.futures_ranks.side_effect = rankings
        legacy = [{"scope": "cached total"}]
        self.store.put("cffex_positions", self.today.isoformat(), legacy)
        tracking = self.service.benchmark_tracking(self.today, self.today, False)
        daily_returns = tracking["daily_returns"]
        total, history = self.service.futures_comparison(
            self.today, daily_returns, False
        )

        self.assertEqual(legacy, total)
        self.assertEqual(20, len(history))
        self.assertEqual(sessions[1:][::-1], [row["trade_date"] for row in history[::4]])
        self.assertEqual(
            ["000300", "000905", "000852", "000016"],
            [row["index_code"] for row in history[:4]],
        )
        self.assertAlmostEqual((110 / 101 - 1) * 100, history[0]["index_change_pct"])
        self.assertEqual(0.0, history[1]["index_change_pct"])
        self.assertIsNone(history[1]["positions"])
        self.assertIsNone(history[8]["index_change_pct"])
        self.assertAlmostEqual(2.0, history[-4]["index_change_pct"])
        self.assertEqual(20, self.providers.futures_ranks.call_count)

        self.providers.futures_ranks.reset_mock(side_effect=True)
        total, history = self.service.futures_comparison(
            self.today, daily_returns, False
        )
        self.providers.futures_ranks.assert_called_once_with(*missing)
        self.assertEqual(40, total[0]["net"])
        self.assertEqual(-2, history[1]["positions"][1]["net_change"])

    def test_position_frequencies_pair_only_the_next_session_and_same_index(self):
        positions = aggregate_positions(
            [RankPosition("中信期货(代客)", 8, 1, "机构甲", 10, 2)]
        )
        historical = aggregate_positions(
            [
                RankPosition("中信期货", 8, 1, "机构甲", 10, 2),
                RankPosition("中信期货(经纪)", 3, 0, "中信建投", 4, 1),
            ]
        )
        self.assertEqual(11, historical[0]["long"])
        self.assertEqual(0, historical[0]["short"])
        self.assertEqual(0, historical[1]["long"])
        self.assertEqual(14, historical[1]["short"])
        history = [
            {
                "trade_date": day,
                "variety": variety,
                "index_change_pct": change,
                "positions": groups,
            }
            for day, variety, change, groups in (
                ("2026-12-08", "IF", 2, positions),
                ("2026-12-07", "IF", None, None),
                ("2026-12-07", "IC", 3, None),
                ("2026-12-04", "IF", 1, positions),
                ("2026-12-04", "IC", 0, positions),
            )
        ]
        baseline, citic, other, joint = position_change_frequencies(history)
        self.assertEqual({"up": 2, "down": 0, "flat": 0}, baseline["next_session"])
        self.assertNotIn("same_session", baseline)
        self.assertEqual({"up": 1, "down": 0, "flat": 0}, citic["next_session"])
        self.assertEqual(citic["next_session"], other["next_session"])
        self.assertEqual(citic["next_session"], joint["next_session"])

    def test_index_valuation_falls_back_to_previous_session_with_dates(self):
        prior_sessions = ["2026-12-02", "2026-12-03"]
        self.providers.index_pe_history.return_value = {
            "2026-12-02": 14.0,
            "2026-12-03": 15.0,
        }
        self.assertEqual(
            {
                "pe_ttm": 15.0,
                "pe_date": "2026-12-03",
                "pe_percentile_5y": 100.0,
                "pe_percentile_10y": 100.0,
                "pe_percentile_available": None,
                "pe_history_start": "2026-12-02",
                "pe_history_observations": 1,
            },
            self.service.index_pe_valuation(
                "000985",
                date(2021, 12, 4),
                self.today,
                prior_sessions,
            ),
        )
        self.providers.index_dividend_yield.side_effect = lambda code, day: (
            None if day == self.today else 2.1
        )
        self.assertEqual(
            {
                "dividend_yield_pct": 2.1,
                "dividend_date": "2026-12-03",
            },
            self.service.index_dividend_valuation("000985", self.today, prior_sessions),
        )

    def test_daily_report_cleanup_removes_only_reports_older_than_60_days(self):
        old_markdown = self.root / "daily-2026-10-08.md"
        old_json = self.root / "daily-2026-10-08.json"
        retained_markdown = self.root / "daily-2026-10-09.md"
        retained_json = self.root / "daily-2026-10-09.json"
        chart = self.root / "volume-market-2026-01-01-10.png"
        for path in (old_markdown, old_json, retained_markdown, retained_json, chart):
            path.write_text("test")

        removed = prune_daily_reports(self.root, date(2026, 12, 8))

        self.assertEqual({old_markdown, old_json}, set(removed))
        self.assertFalse(old_markdown.exists())
        self.assertFalse(old_json.exists())
        self.assertTrue(retained_markdown.exists())
        self.assertTrue(retained_json.exists())
        self.assertTrue(chart.exists())

    def test_morning_report_cleanup_uses_same_60_day_window(self):
        old = self.root / "morning-2026-10-08.md"
        old_html = old.with_suffix(".html")
        retained = self.root / "morning-2026-10-09.json"
        retained_html = retained.with_suffix(".html")
        old.write_text("test")
        old_html.write_text("test")
        retained.write_text("test")
        retained_html.write_text("test")

        removed = prune_reports(self.root, date(2026, 12, 8), prefixes=("morning",))

        self.assertEqual({old, old_html}, set(removed))
        self.assertFalse(old.exists())
        self.assertFalse(old_html.exists())
        self.assertTrue(retained.exists())
        self.assertTrue(retained_html.exists())

    def test_valuation_uses_previous_cache_when_source_times_out(self):
        report_day = date(2026, 12, 8)
        previous = "2026-12-07"
        self.providers.calendar.return_value = [
            "2016-12-08",
            previous,
            report_day.isoformat(),
        ]
        self.store.put(
            "index_pe_10y",
            f"000300:{previous}",
            {
                "pe_ttm": 13.11,
                "pe_percentile_5y": 68.95,
                "pe_percentile_available": None,
                "pe_history_start": "2021-12-07",
                "pe_history_observations": 1211,
            },
        )
        self.store.put("index_dividend_yield", f"000300:{previous}", 2.69)
        previous_yields = {
            "cn": {"date": previous, "percent": 1.5484},
            "us": {"date": "2026-12-04", "percent": 5.01},
        }
        self.store.put("treasury_yields", previous, previous_yields)
        self.providers.index_pe_history.side_effect = DataUnavailable("timeout")
        self.providers.index_dividend_yield.return_value = None
        self.providers.treasury_yields.side_effect = DataUnavailable("timeout")
        self.providers.usd_cny_parity.return_value = None

        valuation = self.service.valuation_anchors(report_day, report_day, False)
        hs300 = next(row for row in valuation["indices"] if row["code"] == "000300")
        self.assertEqual(13.11, hs300["pe_ttm"])
        self.assertEqual(previous, hs300["pe_date"])
        self.assertEqual(2.69, hs300["dividend_yield_pct"])
        self.assertEqual(previous, hs300["dividend_date"])
        self.assertEqual(previous_yields, valuation["treasury_10y"])

    def test_benchmark_tracking_ranks_each_window_and_caches_exchange_observations(
        self,
    ):
        weekdays = [
            day.isoformat()
            for lag in range(120, -1, -1)
            if (day := self.today - timedelta(days=lag)).weekday() < 5
        ]
        self.providers.calendar.return_value = weekdays

        def closes(code, start, end):
            prices = {
                day: 100.0
                for day in weekdays
                if start.isoformat() <= day <= end.isoformat()
            }
            if code == "000016":
                prices[weekdays[-21]] = 90.0
                prices[weekdays[-1]] = 101.0
            if code == "000300":
                prices[weekdays[-21]] = 105.0
                prices[weekdays[-6]] = 95.0
                prices[weekdays[-1]] = 102.0
            return prices

        self.providers.index_closes.side_effect = closes
        self.providers.sse_etf_shares.side_effect = lambda day: {
            code: 100 + weekdays.index(day.isoformat()) for code in ETF_CODES["sse"]
        }
        self.providers.szse_etf_shares.return_value = {
            day: dict.fromkeys(ETF_CODES["szse"], 120) for day in weekdays[-21:]
        }
        result = self.service.benchmark_tracking(self.today, self.today, False)
        self.assertEqual("沪深300", result["index_rankings"]["5"][0]["name"])
        self.assertEqual("上证50", result["index_rankings"]["20"][0]["name"])
        first = result["etfs"][0]
        self.assertEqual({"1": 1, "5": 5, "20": 20}, first["changes"])
        self.assertAlmostEqual(12.222222, first["distance_from_low_pct"], places=5)
        self.assertEqual(
            result, self.service.benchmark_tracking(self.today, self.today, False)
        )
        self.assertEqual(8, self.providers.index_closes.call_count)
        self.assertEqual(2, self.providers.index_quotes.call_count)
        self.assertEqual(21, self.providers.sse_etf_shares.call_count)
        self.providers.szse_etf_shares.assert_called_once()

    def test_benchmark_tracking_uses_eastmoney_only_for_missing_csi_2000_close(
        self,
    ):
        weekdays = [
            day.isoformat()
            for lag in range(120, -1, -1)
            if (day := self.today - timedelta(days=lag)).weekday() < 5
        ]
        self.providers.calendar.return_value = weekdays

        def official_history(code, start, end):
            return {
                day: 100.0
                for day in weekdays
                if start.isoformat() <= day <= end.isoformat()
                and not (code == "932000" and day == weekdays[-1])
            }

        self.providers.index_closes.side_effect = official_history
        self.providers.index_quotes.return_value = {}
        self.providers.eastmoney_index_closes.return_value = {
            **official_history("932000", self.today - timedelta(days=30), self.today),
            weekdays[-1]: 105.0,
        }
        self.providers.sse_etf_shares.return_value = {}
        self.providers.szse_etf_shares.return_value = {}

        result = self.service.benchmark_tracking(self.today, self.today, False)
        csi2000 = next(
            row for row in result["index_rankings"]["5"] if row["name"] == "中证2000"
        )
        self.assertIsNotNone(csi2000["percent"])
        self.providers.eastmoney_index_closes.assert_called_once()
        self.service.benchmark_tracking(self.today, self.today, False)
        self.assertEqual(1, self.providers.eastmoney_index_closes.call_count)

    def test_index_quotes_parse_dated_tencent_closes(self):
        quote_day = date(2026, 12, 8)
        transport = Mock(spec=Requests)
        payloads = []
        for position, symbol in enumerate(TENCENT_INDEX_SYMBOLS.values(), start=1):
            fields = [""] * 33
            fields[1] = symbol
            fields[3] = str(2800 + position)
            fields[30] = "20261208161427"
            payloads.append(f'v_{symbol}="{"~".join(fields)}";')
        response = transport.get.return_value
        response.content = "\n".join(payloads).encode("gb18030")
        response.json.return_value = {
            "data": {
                "intraDayHeader": {
                    "tradeDate": "2026-12-08",
                    "tradeTime": "16:29:57",
                    "current": 2582.83,
                }
            }
        }
        self.assertEqual(
            {
                **{
                    code: float(2800 + position)
                    for position, code in enumerate(TENCENT_INDEX_SYMBOLS, start=1)
                },
                "932000": 2582.83,
            },
            Providers(transport).index_quotes(quote_day),
        )

    def test_morning_market_quotes_parse_us_indices_and_foreign_futures(self):
        transport = Mock(spec=Requests)
        index_payloads = []
        for position, symbol in enumerate(("usDJI", "usINX", "usIXIC"), start=1):
            fields = [""] * 33
            fields[3] = str(100 + position)
            fields[4] = "100"
            fields[30] = "2026-12-07 16:00:00"
            index_payloads.append(f'v_{symbol}="{"~".join(fields)}";')
        index_response = Mock()
        index_response.content = "\n".join(index_payloads).encode("gb18030")
        foreign_lines = []
        for code, name in (
            ("GC", "纽约黄金"),
            ("SI", "纽约白银"),
            ("HG", "美铜"),
            ("CHA50CFD", "富时中国A50期货"),
            ("CL", "纽约原油"),
            ("OIL", "布伦特原油"),
        ):
            foreign_lines.append(
                f'var hq_str_hf_{code}="100,,99,101,102,98,18:00:00,'
                f'98,99,0,1,2,2026-12-08,{name},0";'
            )
        foreign_response = Mock()
        foreign_response.content = "\n".join(foreign_lines).encode("gb18030")
        transport.get.side_effect = [index_response, foreign_response]

        quotes = Providers(transport).morning_market_quotes()

        self.assertEqual(3, len(quotes["us_indices"]))
        self.assertEqual(6, len(quotes["foreign"]))
        self.assertAlmostEqual(2.040816, quotes["foreign"][0]["change_pct"], places=5)

    def test_bitcoin_quote_falls_back_to_binance(self):
        transport = Mock(spec=Requests)
        fallback = Mock()
        fallback.json.return_value = {
            "lastPrice": "47589.97",
            "priceChangePercent": "-0.745",
            "closeTime": "1796725054007",
        }
        transport.get.side_effect = [DataUnavailable("coingecko unavailable"), fallback]

        quote = Providers(transport).bitcoin_quote()

        self.assertEqual(47589.97, quote["price"])
        self.assertEqual(-0.745, quote["change_pct"])
        self.assertEqual("USDT", quote["unit"])

    def test_morning_tracks_eleven_etfs_and_share_change(self):
        self.providers.morning_market_quotes.return_value = {
            "us_indices": [
                {
                    "name": "道琼斯工业指数",
                    "price": 100,
                    "change_pct": 1.0,
                    "unit": "点",
                    "quote_time": "2026-12-07 16:00:00",
                }
            ],
            "foreign": [],
        }
        self.providers.bitcoin_quote.return_value = {
            "name": "比特币",
            "price": 47589.97,
            "change_pct": -0.75,
            "unit": "USD",
            "quote_time": "2026-12-08T06:00:00+08:00",
        }
        self.providers.sse_etf_shares.side_effect = lambda day, codes: {
            code: (20_000_000_000 if day == date(2026, 12, 3) else 18_000_000_000)
            for code in codes
        }
        self.providers.szse_etf_shares.return_value = {
            "2026-12-02": {
                "159919": 10_000_000_000,
                "159915": 50_000_000_000,
            },
            "2026-12-03": {
                "159919": 11_000_000_000,
                "159915": 52_000_000_000,
            },
        }

        report = self.service.morning(self.now.replace(hour=6))

        self.assertEqual(11, len(report["etfs"]))
        first = report["etfs"][0]
        self.assertEqual("510300", first["code"])
        self.assertEqual(20_000_000_000, first["shares"])
        self.assertEqual(2_000_000_000, first["change"])
        report["huijin_waterline"]["contribution_pct"] = 30
        json_path, markdown_path, html_path = morning_report(self.root, report)
        markdown = markdown_path.read_text()
        self.assertTrue(markdown.startswith("**股市有风险"))
        self.assertIn("# 2026-12-04 A股早报", markdown)
        self.assertIn(
            "| 510300 | 沪深300ETF华泰柏瑞 | 2026-12-03 | 200.00 | +20.00 |",
            markdown,
        )
        html = html_path.read_text()
        self.assertIn("<title>中央汇金（国家队）宽基ETF份额跟踪（2026-12-04）</title>", html)
        self.assertIn(">中央汇金（国家队）宽基ETF份额跟踪（2026-12-04）</h1>", html)
        self.assertNotIn("A股早报", html)
        self.assertIn("<p>截至上一交易日，", html)
        self.assertNotIn("全球市场", html)
        self.assertNotIn("道琼斯工业指数", html)
        self.assertIn("<strong>股市有风险", html)
        self.assertNotIn("汇金具名持仓（亿份）", html)
        self.assertIn("510300", html)
        self.assertNotIn("汇金持仓估算（亿份）", html)
        self.assertNotIn("+20.00", html)
        self.assertIn("以年报披露的 2025 年末汇金持有量为起点", html)
        self.assertNotIn("每天把 ETF 总份额", html)
        self.assertNotIn("每天把 ETF 总份额", markdown)
        self.assertNotIn("contribution_pct", json.loads(json_path.read_text())["huijin_waterline"])
        self.assertIn("宽基 ETF 申赎与汇金仓位水位预测汇总", html)
        overview = html.split("宽基 ETF 申赎与汇金仓位水位预测汇总", 1)[1].split("</table>", 1)[0]
        self.assertIn(">较上日</th>", overview)
        self.assertNotIn("较上日<br>（亿份）", overview)
        self.assertIn("2025年末披露<br>持有比例", overview)
        self.assertNotIn("2026-12-03", overview)

    def test_huijin_uses_one_session_and_retries_partial_shares_on_same_day(self):
        anchor, previous, today = "2025-12-31", "2026-12-03", "2026-12-04"
        self.providers.calendar.return_value = [anchor, previous, today]
        baseline = holding_baselines(today)
        for code, item in baseline.items():
            self.service.huijin_state[code] = holding_checkpoint(code, item, None, today)

        def shares(day, codes):
            increment = 30 if day == self.today else 10
            return {code: baseline[code]["total"] + increment for code in codes}

        self.providers.sse_etf_shares.side_effect = shares
        self.providers.szse_etf_shares.return_value = {
            previous: shares(date.fromisoformat(previous), {"159915", "159919"}),
            today: shares(self.today, {"159915"}),
        }

        def check_report(hour, target, change):
            report = self.service.huijin(self.now.replace(hour=hour))
            self.assertEqual(today, report["report_date"])
            self.assertEqual({target}, {row["date"] for row in report["etfs"]})
            self.assertEqual(change * len(MORNING_ETFS), report["summary"]["change"])
            waterline = report["huijin_waterline"]
            self.assertEqual(target, waterline["target_date"])
            for row in waterline["rows"]:
                self.assertEqual(target, row["observed_date"])
                self.assertEqual(target, row["estimate_date"])
                self.assertEqual(change, row["daily_change_shares"])
            self.assertEqual(target, report["huijin_trends"][-1]["date"])
            self.assertEqual({target}, {v["date"] for v in self.service.huijin_state.values()})
            _, path = huijin_report(self.root, {**report, "huijin_trends": []})
            html = path.read_text()
            self.assertIn(f"报告日期 {today} · 份额日期 {target}", html)
            self.assertEqual(target != today, "截至上一交易日" in html)
            return report

        check_report(6, previous, 10)
        self.providers.szse_etf_shares.return_value[today].update(shares(self.today, {"159919"}))
        complete = check_report(9, today, 20)
        start, end, codes = self.providers.szse_etf_shares.call_args.args
        self.assertEqual((self.today, self.today), (start, end))
        self.assertIn("159919", codes)
        self.assertEqual(complete["huijin_trends"], check_report(17, today, 20)["huijin_trends"])

    def test_huijin_does_not_mix_older_changes_into_incomplete_fallback(self):
        anchor, older, previous, today = "2025-12-31", *self.providers.calendar.return_value
        self.providers.calendar.return_value.insert(0, anchor)
        item = holding_baselines(today)["159915"]
        saved = holding_checkpoint("159915", item, None, today)
        self.service.huijin_state["159915"], _ = advance_holding(
            saved, [older], {older: item["total"] + 10}, {},
            ownership=Fraction(item["named"], item["total"]),
        )
        report = self.service.huijin(self.now)
        waterline = report["huijin_waterline"]
        self.assertEqual(previous, waterline["target_date"])
        row = next(r for r in waterline["rows"] if r["code"] == "159915")
        self.assertEqual(older, row["estimate_date"])
        self.assertEqual(f"待补 {previous} 份额", row["status"])
        self.assertIsNone(row["observed_date"])
        self.assertIsNone(row["daily_change_shares"])
        self.assertIsNone(report["summary"]["change"])

    def test_huijin_sse_unavailable_falls_back_across_weekend(self):
        monday = date(2026, 12, 7)
        self.providers.calendar.return_value.append(monday.isoformat())

        def shanghai(day, codes):
            if day == monday:
                raise DataUnavailable("not published")
            return dict.fromkeys(codes, day.day * 100)

        self.providers.sse_etf_shares.side_effect = shanghai
        self.providers.szse_etf_shares.side_effect = lambda start, end, codes: {
            end.isoformat(): dict.fromkeys(codes, end.day * 100)
        }
        for day in (monday, date(2026, 12, 6)):
            with self.subTest(day=day):
                report = self.service.huijin(self.now.replace(day=day.day))
                self.assertEqual("2026-12-04", report["huijin_waterline"]["target_date"])
                self.assertEqual({"2026-12-04"}, {r["date"] for r in report["etfs"]})
                self.assertEqual({100}, {r["change"] for r in report["etfs"]})
        self.assertFalse(any(call.args[0].weekday() >= 5
                             for call in self.providers.sse_etf_shares.call_args_list))

    def test_huijin_progress_uses_recorded_2025_daily_peak(self):
        current = []
        for code, details in MORNING_ETFS.items():
            current.append(
                {
                    "code": code,
                    "name": details["name"],
                    "shares": round(REFERENCE_SHARES_2025[code]["shares"] * 0.8),
                    "date": "2026-12-07",
                    "change": 2_000_000_000,
                }
            )
        self.service.huijin_etf_shares = Mock(return_value=([], current))

        report = self.service.huijin(self.now.replace(hour=6))

        self.assertEqual(2025, report["baseline_year"])
        self.assertAlmostEqual(80.0, report["summary"]["position_pct"])
        self.assertAlmostEqual(20.0, report["summary"]["gap_pct"])
        self.assertEqual(0, report["summary"]["above_peak"])
        self.assertGreater(report["summary"]["gap_shares"], 0)

    def test_huijin_checkpoint_resumes_across_a_gap_and_an_invalid_estimate(self):
        anchor = "2025-12-31"
        first, second = "2026-01-05", "2026-01-06"
        baselines = {
            "510300": {"date": anchor, "total": 150, "named": 100, "holders": (100, None, None)},
            "510310": {"date": anchor, "total": 150, "named": 100, "holders": (100, None, None)},
        }
        self.providers.calendar.return_value = [anchor, first, second, "2026-01-07"]
        self.providers.sse_etf_shares.side_effect = lambda day, codes: {
            code: (10 if day.isoformat() == first else 120)
            for code in codes if code == "510300" or day.isoformat() != first
        }

        with patch("market_close_agent.service.holding_baselines", return_value=baselines):
            before = self.service.huijin_waterline(date(2026, 1, 6), [])
            bad, missing = before["rows"]
            self.assertAlmostEqual(10 * 100 / 150, bad["estimated_shares"])
            self.assertAlmostEqual(10 * 100 / 150, bad["waterline_pct"])
            self.assertIsNone(bad["status"])
            self.assertEqual("待补 2026-01-05 份额", missing["status"])
            self.assertEqual("72", self.service.huijin_state["510300"]["estimate"])
            rendered = huijin_estimate_html(before)
            self.assertNotIn("估算超界", rendered)
            self.assertNotIn("完整合计暂为空", rendered)
            self.assertIn("跟踪汇金持仓", rendered)
            self.assertNotIn(">72.00%</td>", rendered)
            self.assertIn("净赎回", rendered)
            self.assertIn("亿份</td>", rendered)
            self.assertIn("66.67%", rendered)
            self.assertIn("6.67%", rendered)
            checkpoint = self.root / "huijin-holdings-state.json"
            checkpoint.write_text(json.dumps({
                "version": HUIJIN_STATE_VERSION, "etfs": self.service.huijin_state
            }))
            resumed = MarketService(
                Store(self.root / "next.sqlite3"), self.providers, ("tencent",), ("sina",),
                load_huijin_state(checkpoint),
            )
            self.providers.sse_etf_shares.reset_mock()
            after = resumed.huijin_waterline(date(2026, 1, 7), [])
            good, still_missing = after["rows"]
            self.assertEqual(second, good["estimate_date"])
            self.assertEqual(94, good["estimated_shares"])
            self.assertEqual(94, good["waterline_pct"])
            self.assertIsNone(still_missing["estimate_date"])
            self.assertEqual(
                [((date(2026, 1, 5), {"510310"}), {}), ((date(2026, 1, 6), {"510300"}), {})],
                [(call.args, call.kwargs) for call in self.providers.sse_etf_shares.call_args_list],
            )
            self.providers.sse_etf_shares.side_effect = lambda day, codes: {
                code: 10 if day.isoformat() == first else 120 for code in codes
            }
            after = resumed.huijin_waterline(date(2026, 1, 7), [])
            self.assertEqual([94, 94], [row["estimated_shares"] for row in after["rows"]])
            self.assertIn("持仓估算更新至 2026 年 1 月 6 日", huijin_estimate_html(after))
            self.providers.sse_etf_shares.reset_mock()
            self.assertEqual(after, resumed.huijin_waterline(date(2026, 1, 7), []))
            self.providers.sse_etf_shares.assert_not_called()

    def test_huijin_uses_exact_share_changes_and_adjusts_a_verified_conversion(self):
        baseline = holding_baselines("2026-12-09")["510300"]
        anchor = holding_checkpoint("510300", baseline, None, "2026-12-08")
        # One synthetic increment covers the known endpoint arithmetic for 510300.
        end, status = advance_holding(
            anchor, ["2026-12-08"], {"2026-12-08": 59_453_587_700}, {},
        )
        self.assertIsNone(status)
        self.assertEqual(Fraction("47074673842"), Fraction(end["estimate"]))
        base = holding_checkpoint(
            "510300", {"date": "2025-12-31", "total": 150, "named": 100},
            None, "2026-01-05",
        )
        with_split, status = advance_holding(
            base, ["2026-01-05"], {"2026-01-05": 301}, {"2026-01-05": Fraction(2)},
        )
        self.assertIsNone(status)
        self.assertEqual(Fraction("200.2"), Fraction(with_split["estimate"]))
        self.assertEqual("200", with_split["baseline_shares_adjusted"])
        blocked, status = advance_holding(
            base, ["2026-01-05"], {"2026-01-05": 301}, {"2026-01-05": None},
        )
        self.assertEqual(base, blocked)
        self.assertEqual("2026-01-05 份额折算待核对", status)

    def test_huijin_trends_uses_complete_samples_and_same_date_index_closes(self):
        first, second, third = "2023-01-06", "2026-01-05", "2026-01-06"
        too_old = "2023-01-05"
        for code in MORNING_ETFS:
            self.service.huijin_state[code] = {
                "history": {too_old: [90, 55], first: [100, 60], second: [110, 63], third: [120, 66]}
            }
        del self.service.huijin_state["510300"]["history"][second]
        self.providers.index_closes.return_value = {
            first: 3900.0, second: 3950.0, third: 4000.0,
        }
        points = self.service.huijin_trends(third)
        self.assertEqual(
            [
                {"date": first, "fund_shares": 1100, "estimated_shares": 660, "sse_close": 3900.0},
                {"date": third, "fund_shares": 1320, "estimated_shares": 726, "sse_close": 4000.0},
            ],
            points,
        )
        self.providers.index_closes.assert_called_once_with(
            "000001", date(2023, 1, 6), date(2026, 1, 6)
        )
        html = huijin_trends_html([{**points[0], "date": too_old}, *points])
        self.assertIn("汇金估算持仓合计走势", html)
        self.assertIn("样本 ETF 总份额与上证指数走势", html)
        self.assertEqual(2, html.count("data:image/png;base64,"))
        self.assertIn("2023-01-06 至 2026-01-06", html)
        self.assertNotIn(too_old, html)
        self.assertEqual("2025-02-28", huijin_trend_start("2028-02-29"))

    def test_huijin_attribution_threshold_uses_absolute_change_and_strict_boundary(self):
        checkpoint = holding_checkpoint(
            "510300", {"date": "2025-12-31", "total": 2_000_000_000, "named": 1_000_000_000},
            None, "2026-01-05",
        )
        for total, expected in (
            (2_500_000_000, "1100000000"),
            (2_500_000_010, "1450000009"),
            (1_499_999_990, "549999991"),
        ):
            with self.subTest(total=total):
                next_state, status = advance_holding(
                    checkpoint, ["2026-01-05"], {"2026-01-05": total}, {},
                )
                self.assertIsNone(status)
                self.assertEqual(expected, next_state["estimate"])

    def test_huijin_report_generates_inline_style_html(self):
        etfs = [
            {
                "code": "510300",
                "name": "沪深300ETF华泰柏瑞",
                "shares": 80_000_000_000,
                "date": "2026-12-07",
                "change": 2_000_000_000,
            },
            {
                "code": "159915",
                "name": "易方达创业板ETF",
                "shares": 120_000_000_000,
                "date": "2026-12-07",
                "change": -1_000_000_000,
            },
        ]
        rows = position_rows(
            etfs,
            {"510300": 100_000_000_000, "159915": 100_000_000_000},
        )
        report = {
            "schema_version": 1,
            "report_date": "2026-12-08",
            "generated_at": "2026-12-08T06:00:00+08:00",
            "baseline_year": 2025,
            "methodology": "以2025年全年日度份额峰值作为去年参考高点。",
            "summary": position_summary(rows),
            "etfs": rows,
            "buffett_indicator": {
                "percent": 80.0,
                "market_cap_cny": 80e12,
                "market_cap_date": "2026-12-07",
                "gdp": {"year": 2025, "cny": 100e12},
            },
        }

        json_path, html_path = huijin_report(self.root, report)

        html = html_path.read_text()
        self.assertEqual(report, json.loads(json_path.read_text()))
        self.assertIn("股市有风险，投资需谨慎", html)
        self.assertGreater(html.index("股市有风险，投资需谨慎"), html.index("数据来源：上海证券交易所"))
        self.assertGreater(html.index("股市有风险，投资需谨慎"), html.index("如果您觉得以上数据对您有用"))
        self.assertNotIn("巴菲特指数", html)
        self.assertIn("中央汇金（国家队）宽基ETF份额跟踪", html)
        self.assertNotIn("ETF 基金总份额观察", html)
        self.assertNotIn("回到参考高点进度", html)
        self.assertNotIn("宽基ETF份额与2025年高点对比", html)
        self.assertNotIn("怎么看这张表", html)
        self.assertNotIn("口径说明", html)
        self.assertIn('id="copy"', html)
        self.assertIn("复制正文", html)
        self.assertIn('id="article"', html)
        self.assertIn("正文已复制", html)
        self.assertNotIn("<style", html)

        (buffett_path,) = buffett_report(self.root, report)
        self.assertEqual("buffett-2026-12-08.html", buffett_path.name)
        buffett_html = buffett_path.read_text(encoding="utf-8")
        self.assertIn("特色数据汇总", buffett_html)
        self.assertIn("80.00% · A 股总市值 80.00 万亿元（2026-12-07）", buffett_html)
        self.assertIn("复制正文", buffett_html)

    def test_index_2000_closes_use_official_csi_history(self):
        transport = Mock(spec=Requests)
        transport.call.side_effect = lambda source, operation: {}
        self.assertEqual(
            {},
            Providers(transport).index_closes(
                "932000", date(2026, 12, 2), date(2026, 12, 8)
            ),
        )
        self.assertEqual("csindex", transport.call.call_args.args[0])
        transport.get.assert_not_called()

    def test_index_2000_eastmoney_fallback_uses_one_daily_history_request(self):
        transport = Mock(spec=Requests)
        response = transport.get.return_value
        response.json.return_value = {
            "data": {
                "klines": [
                    "2026-12-04,2650.00,2533.96,2660.00,2510.00,1,1,1",
                    "2026-12-08,2600.00,2582.83,2620.00,2570.00,1,1,1",
                ]
            }
        }
        self.assertEqual(
            {
                "2026-12-04": 2533.96,
                "2026-12-08": 2582.83,
            },
            Providers(transport).eastmoney_index_closes(
                "932000", date(2026, 12, 2), date(2026, 12, 8)
            ),
        )
        self.assertEqual("eastmoney_index", transport.get.call_args.args[0])
        transport.call.assert_not_called()

    def test_etf_low_comparison_uses_then_known_closes_and_skips_missing_shares(self):
        sessions = [
            (self.today - timedelta(days=lag)).isoformat() for lag in range(78, -1, -1)
        ]
        closes = dict.fromkeys(sessions, 100.0)
        closes[sessions[-1]] = 90.0
        distances = distances_from_low(sessions, closes)
        self.assertEqual(0.0, distances[sessions[-2]])
        self.assertEqual(0.0, distances[sessions[-1]])
        shares = {day: 100 + index for index, day in enumerate(sessions[-21:])}
        del shares[sessions[-6]]
        result = share_statistics(sessions[-21:], shares, distances)
        self.assertIsNone(result["changes"]["5"])
        self.assertEqual({"added": 18, "total": 18}, result["share_additions_near_low"])

    def test_cffex_aggregates_client_and_other_members_across_active_contracts(self):
        content = (
            "交易日,合约,排名,成交量排名,,,持买单量排名,,,持卖单量排名,,\n"
            ",,,会员简称,成交量,比上一交易日增减,会员简称,持买单量,比上一交易日增减,会员简称,持卖单量,比上一交易日增减\n"
            "20261204,IF2612,1,机构甲,50,0,中信期货(代客),10,3,机构甲,20,-2\n"
            "20261204,IF2703,1,机构甲,70,0,机构甲,22,4,中信期货(代客),12,-1\n"
            "20261204,IF2703,2,机构甲,50,0,中信期货(自营),11,1,机构甲,18,2\n"
            "20261204,IF2611,1,机构甲,90,0,中信期货(代客),100,20,机构甲,200,15\n"
        ).encode("gbk")
        rows = aggregate_positions(parse_position_rank(content, self.today, "IF"))
        self.assertEqual(
            {
                "scope": "中信期货代客合计",
                "long": 10,
                "short": 12,
                "net": -2,
                "long_change": 3,
                "short_change": -1,
                "net_change": 4,
            },
            rows[0],
        )
        self.assertEqual(
            {
                "scope": "其他机构合计",
                "long": 22,
                "short": 38,
                "net": -16,
                "long_change": 4,
                "short_change": 0,
                "net_change": 4,
            },
            rows[1],
        )
        with self.assertRaisesRegex(DataUnavailable, "unexpected position rank date"):
            parse_position_rank(content, date(2026, 12, 3), "IF")

    def test_futures_ranks_fall_back_when_csv_is_unpublished(self):
        transport = Mock(spec=Requests)
        response = Mock()
        response.content = "<html>网页错误</html>".encode("gbk")
        transport.get.return_value = response
        transport.call.side_effect = lambda _source, operation: [{
            "symbol": "IF2612",
            "variety": "IF",
            "rank": 1,
            "long_party_name": "中信期货(代客)",
            "long_open_interest": 10,
            "long_open_interest_chg": 1,
            "short_party_name": "机构甲",
            "short_open_interest": 8,
            "short_open_interest_chg": -1,
        }]
        ranks = Providers(transport).futures_ranks(self.today, "IF")
        self.assertEqual(1, len(ranks))
        self.assertEqual("中信期货(代客)", ranks[0].long_member)
        self.assertEqual("cffex", transport.call.call_args.args[0])

    def test_microcaps_rank_by_total_market_cap(self):
        rows = [
            quote(
                f"sh{index:06d}",
                "示例",
                10,
                index,
                10,
                10000,
                market_cap_cny=index * 1e8,
            )
            for index in range(401, 0, -1)
        ]
        self.assertEqual(
            {
                "stocks": 400,
                "market_cap_coverage": 401,
                "median_market_cap_cny": 200.5e8,
                "median_return_pct": 200.5,
            },
            self.service.microcaps(self.today, self.now, rows, False),
        )

    def test_treasury_yields_use_available_closes_at_a_share_cutoff(self):
        transport = Mock(spec=Requests)
        transport.get.return_value.json.return_value = {
            "result": {
                "data": [
                    {
                        "SOLAR_DATE": "2026-12-02 00:00:00",
                        "EMM00166466": 1.55,
                        "EMG00001310": 5.07,
                    },
                    {
                        "SOLAR_DATE": "2026-12-04 00:00:00",
                        "EMM00166466": 1.558,
                        "EMG00001310": 5.01,
                    },
                    {
                        "SOLAR_DATE": "2026-12-03 00:00:00",
                        "EMM00166466": 1.5578,
                        "EMG00001310": None,
                    },
                ]
            }
        }
        self.assertEqual(
            {
                "cn": {"date": "2026-12-04", "percent": 1.558},
                "us": {"date": "2026-12-02", "percent": 5.07},
            },
            Providers(transport).treasury_yields(self.today),
        )
        self.assertEqual("eastmoney_treasury", transport.get.call_args.args[0])

    def test_previous_session_uses_calendar_and_local_snapshot(self):
        monday = date(2026, 12, 7)
        self.providers.calendar.return_value.append(monday.isoformat())
        self.store.put(
            "snapshot",
            self.today.isoformat(),
            {
                "trade_date": self.today.isoformat(),
                "source": "tencent",
                "quotes": [quote("sh600000", "浦发银行", 10, 2, 100, 100_000)],
            },
        )
        self.assertEqual(
            {
                "trade_date": "2026-12-04",
                "source": "tencent",
                "volume_shares": 10_000,
                "turnover_cny": 100_000.0,
            },
            self.service.previous_session(monday, monday),
        )
        self.providers.market_totals.assert_not_called()

    def test_stock_volume_prefers_fresh_fallback_and_leaves_gaps(self):
        self.providers.history.side_effect = [
            [{"trade_date": "2026-12-02", "volume_shares": 10}],
            [
                {"trade_date": "2026-12-02", "volume_shares": 11},
                {"trade_date": "2026-12-04", "volume_shares": 13},
            ],
        ]
        graph = build_graph(self.service)
        request = {"task": "volume", "symbol": "sh600000", "days": 3, "now": self.now}
        result = graph.invoke(request)["result"]
        points = result["points"]
        self.assertEqual([11, None, 13], [point["volume_shares"] for point in points])
        self.assertEqual(
            ["tencent", None, "tencent"], [point["source"] for point in points]
        )
        csv_path, chart = volume_chart(self.root, result["symbol"], points)
        self.assertIn("2026-12-03,,", csv_path.read_text())
        self.assertEqual(b"\x89PNG\r\n\x1a\n", chart.read_bytes()[:8])

        self.assertEqual(points, graph.invoke(request)["result"]["points"])
        self.assertEqual(2, self.providers.history.call_count)

    def test_close_limits_include_all_boards_and_require_verified_quotes(self):
        transport = Mock(spec=Requests)
        rows = [
            ("sh600000", "*ST示例", "11.00", "11.00", "9.00"),
            ("sh688001", "科创股", "12.00", "12.00", "8.00"),
            ("bj920001", "北交所个股", "7.00", "13.00", "7.00"),
            ("sz300001", "新股", "30.00", "-1", "-1"),
        ]
        lines = []
        for symbol, name, close, upper, lower in rows:
            fields = [""] * 49
            fields[1], fields[3], fields[30] = name, close, "20261204161500"
            fields[47], fields[48] = upper, lower
            lines.append(f'v_{symbol}="{"~".join(fields)}";')
        traded = [
            quote(symbol, name, close, 1, 1, 1) for symbol, name, close, _, _ in rows
        ]
        providers = Providers(transport)
        response = transport.get.return_value
        response.content = "\n".join(lines).encode("gb18030")
        self.assertEqual(
            {"up": 2, "down": 1}, providers.closing_limits(self.today, traded)
        )
        with self.assertRaisesRegex(DataUnavailable, "did not match"):
            providers.closing_limits(date(2026, 12, 3), traded)
        response.content = "\n".join(lines[:-1]).encode("gb18030")
        with self.assertRaisesRegex(DataUnavailable, "sz300001"):
            providers.closing_limits(self.today, traded)

    def test_market_totals_select_exact_dated_row(self):
        transport = Mock(spec=Requests)
        response = transport.get.return_value
        response.text = (
            'quotebridge_v4_line_bk_883957_01_last({"data":'
            '"20261203,1,2,3,4,105000000000,1640000000000.000,,,,0;'
            '20261204,1,2,3,4,126000000000,2040000000000.000,,,,0"})'
        )
        self.assertEqual(
            {"volume_shares": 105_000_000_000, "turnover_cny": 1_640_000_000_000},
            Providers(transport).market_totals(date(2026, 12, 3)),
        )

    def test_rate_limit_cooldown_survives_transport_restart(self):
        transport = Requests(self.store, interval=1)
        self.addCleanup(transport.close)
        response = requests.Response()
        response.status_code = 429
        response.headers["Retry-After"] = "360"
        transport.session.get = Mock(return_value=response)
        with self.assertRaises(DataUnavailable):
            transport.get("tencent", "https://example.test")

        reopened = Requests(self.store, interval=1)
        self.addCleanup(reopened.close)
        reopened.session.get = Mock()
        with self.assertRaisesRegex(DataUnavailable, "cooling down"):
            reopened.get("tencent", "https://example.test")
        reopened.session.get.assert_not_called()

    def test_eastmoney_rate_limit_parses_numeric_and_http_date_retry_after(self):
        self.assertEqual(32, retry_after_seconds("32", now=0))
        self.assertEqual(
            32,
            retry_after_seconds("Thu, 01 Jan 1970 00:00:32 GMT", now=0),
        )
        self.assertIsNone(retry_after_seconds("not-a-delay", now=0))

    def test_eastmoney_limiter_serializes_requests_and_enforces_budget(self):
        limiter = EastmoneyRateLimiter(self.store, minimum_interval=1.5, jitter=0.5)
        with (
            patch("market_close_agent.rate_limit.time.time", return_value=1000),
            patch("market_close_agent.rate_limit.time.sleep") as sleep,
            patch("market_close_agent.rate_limit.random.uniform", return_value=0),
        ):
            with limiter.slot(0):
                entered_first = True
            with limiter.slot(0):
                entered_second = True
        self.assertTrue(entered_first and entered_second)
        self.assertEqual(1.5, sleep.call_args.args[0])

        self.store.put(
            "rate_limit",
            "eastmoney",
            {"last_call": 999, "history": [990] * 40},
        )
        with (
            patch("market_close_agent.rate_limit.time.time", return_value=1000),
            patch("market_close_agent.rate_limit.time.sleep") as sleep,
            patch("market_close_agent.rate_limit.random.uniform", return_value=0),
            limiter.slot(0),
        ):
            request_inside_budget = True
        self.assertTrue(request_inside_budget)
        self.assertEqual(50, sleep.call_args.args[0])

    def test_eastmoney_session_has_browser_headers_and_reuses_connections(self):
        transport = Requests(self.store, interval=1)
        self.addCleanup(transport.close)
        self.assertIn("Mozilla/5.0", transport.session.headers["User-Agent"])
        self.assertEqual("keep-alive", transport.session.headers["Connection"])
        adapter = transport.session.get_adapter("https://push2.eastmoney.com")
        self.assertEqual(1, adapter._pool_connections)
        self.assertEqual(1, adapter._pool_maxsize)

    def test_transient_http_errors_retry_with_exponential_backoff(self):
        transport = Requests(self.store, interval=0)
        self.addCleanup(transport.close)
        responses = []
        for status in (503, 502, 200):
            response = requests.Response()
            response.status_code = status
            response.url = "https://example.test"
            responses.append(response)
        transport.session.get = Mock(side_effect=responses)
        with (
            patch("market_close_agent.providers.time.sleep") as sleep,
            patch("market_close_agent.providers.random.uniform", return_value=0),
        ):
            response = transport.get("tencent", "https://example.test")
        self.assertEqual(200, response.status_code)
        self.assertEqual(3, transport.session.get.call_count)
        self.assertEqual([1, 2], [call.args[0] for call in sleep.call_args_list])

    def test_sse_get_uses_longer_connect_timeout(self):
        transport = Requests(self.store, interval=0)
        self.addCleanup(transport.close)
        response = requests.Response()
        response.status_code = 200
        response.url = "https://query.sse.com.cn/commonQuery.do"
        transport.session.get = Mock(return_value=response)
        transport.get("sse", "https://query.sse.com.cn/commonQuery.do")
        self.assertEqual((20, 30), transport.session.get.call_args.kwargs["timeout"])
        with patch("market_close_agent.providers.uses_fake_ip", return_value=False):
            transport.get("szse", "https://www.szse.cn/api/report/ShowReport/data")
        self.assertEqual((20, 30), transport.session.get.call_args.kwargs["timeout"])

    def test_szse_get_bypasses_fake_ip_dns(self):
        transport = Requests(self.store, interval=0)
        self.addCleanup(transport.close)
        transport.session.get = Mock(side_effect=AssertionError("fake-ip path"))
        response = requests.Response()
        response.status_code = 200
        response.url = "https://www.szse.cn/api/report/ShowReport/data"
        with (
            patch("market_close_agent.providers.uses_fake_ip", return_value=True),
            patch(
                "market_close_agent.providers.get_via_real_ip", return_value=response
            ) as direct,
        ):
            result = transport.get(
                "szse",
                "https://www.szse.cn/api/report/ShowReport/data",
                {"txtQueryDate": "2017-05-08"},
            )
        self.assertIs(result, response)
        direct.assert_called_once()
        transport.session.get.assert_not_called()

    def test_read_timeout_retries_with_exponential_backoff(self):
        transport = Requests(self.store, interval=0)
        self.addCleanup(transport.close)
        response = requests.Response()
        response.status_code = 200
        response.url = "https://query.sse.com.cn/commonQuery.do"
        transport.session.get = Mock(
            side_effect=[
                requests.ReadTimeout("Read timed out. (read timeout=8)"),
                requests.ReadTimeout("Read timed out. (read timeout=8)"),
                response,
            ]
        )
        with (
            patch("market_close_agent.providers.time.sleep") as sleep,
            patch("market_close_agent.providers.random.uniform", return_value=0),
        ):
            result = transport.get("sse", "https://query.sse.com.cn/commonQuery.do")
        self.assertEqual(200, result.status_code)
        self.assertEqual(3, transport.session.get.call_count)
        self.assertEqual([1, 2], [call.args[0] for call in sleep.call_args_list])

    def test_intraday_and_historical_cache_misses_skip_market_requests(self):
        with self.assertRaisesRegex(DataUnavailable, "还没到收盘时间"):
            self.service.snapshot(self.today, self.now.replace(hour=14), False)
        with self.assertRaisesRegex(DataUnavailable, "没有本地行情快照"):
            self.service.snapshot(date(2026, 12, 3), self.now, False)
        self.providers.market.assert_not_called()


if __name__ == "__main__":
    unittest.main()
