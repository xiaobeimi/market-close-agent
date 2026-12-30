import json
import os
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import pandas as pd

from market_close_agent.market_analysis import (
    SpreadPoint, copper_oil_history, copper_oil_report, daily_bond_yield,
    daily_index_value, llm_spread_insight, market_analysis_report,
)
from market_close_agent.daily_analysis import (
    csi1000_data, daily_market_analysis, daily_analysis_figure, hsi_data, series,
)
from market_close_agent.outputs import daily_report
from market_close_agent.models import DataUnavailable
from market_close_agent.providers import Requests
from market_close_agent.store import Store


class FakeResponse:
    def __init__(self, *, text="", payload=None):
        self.text = text
        self._payload = payload

    def json(self):
        return self._payload


def foreign_history(rows):
    encoded = json.dumps(rows, ensure_ascii=False)
    return FakeResponse(text=f"var _market_close=({encoded});")


def westmetall_table(rows):
    month_names = (
        "", "January", "February", "March", "April", "May", "June",
        "July", "August", "September", "October", "November", "December",
    )
    body = "".join(
        "<tr>"
        f"<td>{day.day}. {month_names[day.month]} {day.year}</td>"
        f"<td>{close:,}</td>"
        "</tr>"
        for day, close in rows
    )
    return FakeResponse(text=f"<table><tr><th>date</th></tr>{body}</table>")


class CopperOilAnalysisTest(unittest.TestCase):
    def test_equity_bond_report_writes_wechat_ready_html_with_embedded_chart(self):
        points = [
            SpreadPoint(date(2026, 12, 17), 13.0, 1.50, 3500.0),
            SpreadPoint(date(2026, 12, 18), 13.16, 1.60, 3600.0),
        ]
        with TemporaryDirectory() as directory, patch(
            "market_close_agent.market_analysis.spread_history",
            return_value=points,
        ), patch.dict(os.environ, {
            "MARKET_CLOSE_LLM_API_KEY": "",
            "OPENAI_API_KEY": "",
            "MARKET_CLOSE_LLM_MODEL": "",
            "OPENAI_MODEL": "",
        }):
            paths = market_analysis_report(Path(directory), Mock(), date(2026, 12, 21))
            html = next(path for path in paths if path.suffix == ".html").read_text()
            markdown = next(path for path in paths if path.suffix == ".md").read_text()

        self.assertEqual(
            {
                "equity-bond-spread-2026-12-18.png",
                "equity-bond-spread-2026-12-18.md",
                "equity-bond-spread-2026-12-18.html",
            },
            {path.name for path in paths},
        )
        self.assertIn("复制正文", html)
        self.assertIn('id="article"', html)
        self.assertIn("data:image/png;base64,", html)
        self.assertIn("股债收益性价比（沪深300指数）", html)
        self.assertIn("2026-12-18", html)
        self.assertIn("6.00", html)
        self.assertIn("3,600.00", html)
        self.assertIn("中国债券信息网", html)
        self.assertIn("不构成任何投资建议", html)
        self.assertIn("量化位置解读", html)
        self.assertIn("近10年 50.0% 分位", html)
        self.assertIn("## 量化位置解读", markdown)

    def test_spread_insight_calls_configured_llm_and_uses_its_commentary(self):
        points = [
            SpreadPoint(date(2026, 12, 17), 13.0, 1.50, 3500.0),
            SpreadPoint(date(2026, 12, 18), 13.16, 1.60, 3600.0),
        ]
        response = Mock()
        response.json.return_value = {"choices": [{"message": {
            "content": (
                "当前股债收益差处于近10年较高分位，股票盈利收益率相对长期国债收益率的补偿较充足。"
                "这一位置说明估值性价比相对占优，但盈利预期和利率变化仍会改变收益差。"
                "该指标不能单独作为投资决策依据。"
            ),
        }}]}
        with patch.dict(os.environ, {
            "MARKET_CLOSE_LLM_API_KEY": "test-key",
            "MARKET_CLOSE_LLM_MODEL": "test-model",
            "MARKET_CLOSE_LLM_BASE_URL": "https://llm.example/v1",
        }), patch(
            "market_close_agent.market_analysis.requests.post",
            return_value=response,
        ) as post:
            insight = llm_spread_insight(points)

        self.assertTrue(insight["is_llm"])
        self.assertEqual("模型解读", insight["label"])
        self.assertIn("test-model", insight["meta"])
        self.assertIn("较高分位", insight["text"])
        self.assertEqual("https://llm.example/v1/chat/completions", post.call_args.args[0])
        response.raise_for_status.assert_called_once()

    def test_spread_insight_rejects_trade_instruction_and_safely_falls_back(self):
        points = [
            SpreadPoint(date(2026, 12, 17), 13.0, 1.50, 3500.0),
            SpreadPoint(date(2026, 12, 18), 13.16, 1.60, 3600.0),
        ]
        response = Mock()
        response.json.return_value = {"choices": [{"message": {
            "content": "当前处于较高分位，建议买入沪深300并长期持有，稳赚估值回归收益。",
        }}]}
        with patch.dict(os.environ, {
            "MARKET_CLOSE_LLM_API_KEY": "test-key",
            "MARKET_CLOSE_LLM_MODEL": "test-model",
        }), patch(
            "market_close_agent.market_analysis.requests.post",
            return_value=response,
        ), self.assertLogs("market_close_agent.market_analysis", level="WARNING"):
            insight = llm_spread_insight(points)

        self.assertFalse(insight["is_llm"])
        self.assertEqual("量化位置解读", insight["label"])
        self.assertNotIn("建议买入", insight["text"])

    def test_daily_pb_data_keeps_observations_and_quantile_waterlines(self):
        history = pd.Series([1.0, 2.0, 3.0], index=pd.to_datetime([
            "2016-12-15", "2021-12-15", "2026-12-14",
        ]))
        with patch("market_close_agent.daily_analysis.csi1000_pb_history", return_value=history) as load:
            data = csi1000_data(Mock(), date(2026, 12, 15))
        self.assertEqual(date(2026, 12, 15), load.call_args.args[1])
        self.assertEqual([1, 2, 3], [point["value"] for point in data["primary"]["points"]])
        self.assertEqual("2026-12-14", data["primary"]["points"][-1]["date"])
        self.assertEqual([1.4, 2, 2.6], [line["value"] for line in data["levels"]])

    def test_daily_hsi_keeps_latest_reading_separate_from_history_cutoff(self):
        transport = Mock()
        transport.get.return_value = FakeResponse(text='''
            <div class="index-meta">估值数据日<strong>2026-12-15</strong></div>
            <article class="metric-card"><div class="metric-name">PB · 市净率</div>
            <div class="metric-value">1.23</div>
            <div class="metric-sub">近10年百分位<strong>25.0%</strong></div></article>
            <script>var d = [{"date":"2016-12-15","pb_pct":20},
                            {"date":"2026-12-14","pb_pct":24}];</script>
        ''')
        data = hsi_data(transport, date(2026, 12, 15))
        self.assertIn("2026-12-15", data["markdown"])
        self.assertEqual("2026-12-14", data["primary"]["points"][-1]["date"])
        self.assertEqual([0, 100], data["ylim"])
        with self.assertRaises(DataUnavailable):
            hsi_data(transport, date(2026, 12, 14))

    def test_daily_chart_plots_series_on_separate_axes_and_waterlines(self):
        dates = [date(2026, 12, 14), date(2026, 12, 15)]
        figure = daily_analysis_figure({
            "title": "股债收益差", "primary": series("收益差", "百分点", dates, [3, 4]),
            "secondary": series("上证指数", "点", dates, [3500, 3600]),
            "levels": [{"label": "中位数", "value": 3.5}],
        })
        self.assertGreater(figure.get_figwidth(), figure.get_figheight())
        self.assertEqual(2, len(figure.axes))
        self.assertEqual([3, 4], list(figure.axes[0].lines[0].get_ydata()))
        self.assertEqual([3500, 3600], list(figure.axes[1].lines[0].get_ydata()))
        self.assertEqual([3.5, 3.5], list(figure.axes[0].lines[1].get_ydata()))
        self.assertEqual("%Y-%m", figure.axes[0].xaxis.get_major_formatter().fmt)

    def test_daily_analysis_keeps_four_sections_when_one_source_fails(self):
        def generate(_transport, end):
            self.assertEqual(date(2026, 12, 15), end)
            return {"title": "指标", "markdown": "# 指标\n\n摘要"}

        with (
            patch("market_close_agent.daily_analysis.spread_data", side_effect=generate),
            patch("market_close_agent.daily_analysis.csi1000_data", side_effect=DataUnavailable("timeout")),
            patch("market_close_agent.daily_analysis.hsi_data", side_effect=generate),
            patch("market_close_agent.daily_analysis.copper_oil_data", side_effect=generate),
        ):
            sections = daily_market_analysis(Mock(), date(2026, 12, 15))
        self.assertEqual(4, len(sections))
        self.assertEqual("中证1000市净率走势", sections[1]["title"])
        self.assertIn("数据暂不可用", sections[1]["markdown"])
        self.assertIn("数据源请求超时", sections[1]["markdown"])

    def test_daily_analysis_reuses_previous_cached_day_after_timeout(self):
        cached = {
            "title": "恒生指数PB分位",
            "markdown": "# 恒生指数PB分位\n\n截至 **2026-12-16**，摘要。",
            "primary": series(
                "恒生指数PB分位", "%",
                [date(2026, 12, 15), date(2026, 12, 16)], [20, 30],
            ),
        }
        generic = lambda _transport, _end: {
            "title": "指标",
            "markdown": "# 指标\n\n摘要",
            "primary": series("指标", "倍", [date(2026, 12, 16)], [1]),
        }
        with (
            TemporaryDirectory() as directory,
            patch("market_close_agent.daily_analysis.spread_data", side_effect=generic),
            patch("market_close_agent.daily_analysis.csi1000_data", side_effect=generic),
            patch("market_close_agent.daily_analysis.copper_oil_data", side_effect=generic),
            patch(
                "market_close_agent.daily_analysis.hsi_data",
                side_effect=DataUnavailable("baifenwei: Read timed out"),
            ),
        ):
            store = Store(Path(directory) / "market.sqlite3")
            store.put(
                "daily_market_analysis:恒生指数PB分位", "2026-12-16", cached
            )
            sections = daily_market_analysis(
                Mock(), date(2026, 12, 17), store=store, directory=Path(directory)
            )
        fallback = next(item for item in sections if item["title"] == "恒生指数PB分位")
        self.assertEqual("2026-12-16", fallback["fallback"]["available_for"])
        self.assertIn("上一可用交易日（2026-12-16）", fallback["markdown"])
        self.assertIn("数据源请求超时", fallback["markdown"])
        self.assertEqual(2, len(fallback["primary"]["points"]))

    def test_daily_analysis_recovers_fallback_from_archived_report_json(self):
        generic = lambda _transport, _end: {
            "title": "指标",
            "markdown": "# 指标\n\n摘要",
            "primary": series("指标", "倍", [date(2026, 12, 16)], [1]),
        }
        archived = {
            "title": "铜油比与沪深300",
            "markdown": "# 铜油比与沪深300\n\n截至 **2026-12-16**，摘要。",
            "primary": series(
                "沪深300", "点",
                [date(2026, 12, 15), date(2026, 12, 16)], [3900, 4000],
            ),
        }
        with (
            TemporaryDirectory() as directory,
            patch("market_close_agent.daily_analysis.spread_data", side_effect=generic),
            patch("market_close_agent.daily_analysis.csi1000_data", side_effect=generic),
            patch("market_close_agent.daily_analysis.hsi_data", side_effect=generic),
            patch(
                "market_close_agent.daily_analysis.copper_oil_data",
                side_effect=DataUnavailable("westmetall: Read timed out"),
            ),
        ):
            root = Path(directory)
            (root / "daily-2026-12-16.json").write_text(json.dumps({
                "market_analysis": [archived],
            }))
            sections = daily_market_analysis(
                Mock(), date(2026, 12, 17),
                store=Store(root / "market.sqlite3"), directory=root,
            )
        fallback = next(item for item in sections if item["title"] == "铜油比与沪深300")
        self.assertEqual("2026-12-16", fallback["fallback"]["available_for"])
        self.assertIn("上一可用交易日（2026-12-16）", fallback["markdown"])

    def test_daily_archives_analysis_and_embeds_chart_before_risk_notice(self):
        # Seven-module daily: ERP / margin / copper-oil analyses come
        # from daily_modules and each embeds one chart.
        modules = {
            "erp": "股债性价比（沪深300）",
            "margin": "两融余额占流通市值比",
            "copper_oil": "铜油比与沪深300",
        }
        report = {
            "trade_date": "2026-12-15", "previous_session": None,
            "closing_limits": None, "watchlist": [],
            "metrics": {"total_turnover_cny": None, "missing_turnover": 0,
                        "advancing": 0, "declining": 0, "unchanged": 0,
                        "median_return_pct": None},
            "daily_modules": {
                key: {"title": title,
                      "markdown": f"# {title}\n\n截至 **2026-12-14**，摘要。",
                      "primary": series("指标", "倍",
                                        [date(2026, 12, 13),
                                         date(2026, 12, 14)], [1, 2])}
                for key, title in modules.items()
            },
        }
        with TemporaryDirectory() as directory:
            paths = daily_report(Path(directory), report)
            self.assertEqual({".json", ".md", ".html"}, {path.suffix for path in Path(directory).iterdir()})
            self.assertEqual(report, json.loads(paths[0].read_text()))
            markdown, html = paths[1].read_text(), paths[2].read_text()
        self.assertEqual(3, html.count('src="data:image/png;base64,'))
        for title in modules.values():
            self.assertIn(f"### {title}", markdown)
            self.assertIn(f'alt="{title}"', html)
            self.assertLess(html.index(f'alt="{title}"'), html.index("股市有风险"))
        self.assertIn("2026-12-14", html)

    def transport(self, copper_rows, oil_rows, index_rows):
        transport = Mock(spec=Requests)
        cash_rows = [
            (date.fromisoformat(row["date"]), float(row["close"]))
            for row in copper_rows
        ]

        def get(source, _url, params=None):
            if source == "westmetall":
                return westmetall_table(cash_rows)
            if params and params.get("symbol") == "OIL":
                return foreign_history(oil_rows)
            return FakeResponse(payload={"data": index_rows})

        transport.get.side_effect = get
        return transport

    def test_history_aligns_three_series_and_uses_five_year_cutoff(self):
        transport = self.transport(
            [
                {"date": "2016-12-15", "close": "5600"},
                {"date": "2021-12-15", "close": "9500"},
                {"date": "2026-12-13", "close": "13000"},
                {"date": "2026-12-14", "close": "12000"},
                {"date": "2026-12-15", "close": "12345"},
            ],
            [
                {"date": "2016-12-15", "close": "80"},
                {"date": "2021-12-15", "close": "75"},
                {"date": "2026-12-14", "close": "60"},
                {"date": "2026-12-15", "close": "60"},
            ],
            [
                {"tradeDate": "2016-12-15", "close": "3300"},
                {"tradeDate": "2021-12-15", "close": "4900"},
                {"tradeDate": "2026-12-14", "close": "4000"},
                {"tradeDate": "2026-12-15", "close": "4100"},
            ],
        )

        points = copper_oil_history(transport, date(2026, 12, 15))

        self.assertEqual(
            [date(2021, 12, 15), date(2026, 12, 14), date(2026, 12, 15)],
            [point.day for point in points],
        )
        self.assertEqual(200, points[1].ratio)
        self.assertEqual(4000, points[1].csi300)

    def test_history_fills_stale_csi_close_from_the_next_source(self):
        transport = self.transport(
            [
                {"date": "2016-12-15", "close": "5600"},
                {"date": "2021-12-15", "close": "9500"},
                {"date": "2026-12-13", "close": "13000"},
                {"date": "2026-12-14", "close": "12000"},
                {"date": "2026-12-15", "close": "12345"},
            ],
            [
                {"date": "2016-12-15", "close": "80"},
                {"date": "2021-12-15", "close": "75"},
                {"date": "2026-12-14", "close": "60"},
                {"date": "2026-12-15", "close": "60"},
            ],
            [
                {"tradeDate": "2016-12-15", "close": "3300"},
                {"tradeDate": "2021-12-15", "close": "4900"},
                {"tradeDate": "2026-12-14", "close": "4000"},
            ],
        )
        transport.call.return_value = pd.DataFrame({
            "date": [date(2026, 12, 15)],
            "close": [4100.0],
        })

        points = copper_oil_history(transport, date(2026, 12, 15))

        self.assertEqual(date(2026, 12, 15), points[-1].day)
        self.assertEqual(4100, points[-1].csi300)
        transport.call.assert_called()

    def test_bond_yield_fills_missing_latest_day_from_eastmoney(self):
        transport = Mock(spec=Requests)
        html = (
            "<table><tr><th>曲线名称</th><th>日期</th><th>10年</th></tr>"
            "<tr><td>中债国债收益率曲线</td><td>2026-12-18</td><td>1.5054</td></tr>"
            "</table>"
        )

        def get(source, _url, params=None):
            if source == "chinabond":
                return FakeResponse(text=html)
            return FakeResponse(payload={
                "result": {
                    "pages": 1,
                    "data": [
                        {"SOLAR_DATE": "2026-12-18 00:00:00", "EMM00166466": 1.5054},
                        {"SOLAR_DATE": "2026-12-21 00:00:00", "EMM00166466": 1.5100},
                    ],
                }
            })

        transport.get.side_effect = get
        values = daily_bond_yield(transport, date(2026, 12, 18), date(2026, 12, 21))
        self.assertEqual(1.5054, values[date(2026, 12, 18)])
        self.assertEqual(1.51, values[date(2026, 12, 21)])

    def test_index_close_uses_csi_history_when_it_already_covers_the_end_date(self):
        transport = Mock(spec=Requests)
        transport.get.return_value = FakeResponse(payload={
            "data": [
                {"tradeDate": "2026-12-18", "close": "3990.70"},
                {"tradeDate": "2026-12-21", "close": "3987.46"},
            ]
        })
        values = daily_index_value(
            transport, "000300", "close", date(2026, 12, 17), date(2026, 12, 21)
        )
        self.assertEqual(3987.46, values[date(2026, 12, 21)])
        transport.call.assert_not_called()

    def test_history_rejects_samples_that_do_not_cover_five_years(self):
        transport = self.transport(
            [{"date": "2022-03-01", "close": "6000"}],
            [{"date": "2022-03-01", "close": "60"}],
            [{"tradeDate": "2022-03-01", "close": "4000"}],
        )

        with self.assertRaisesRegex(DataUnavailable, "不足以覆盖近5年"):
            copper_oil_history(transport, date(2026, 12, 15))

    def test_report_writes_chart_and_summary(self):
        transport = self.transport(
            [
                {"date": "2016-12-15", "close": "5600"},
                {"date": "2021-12-15", "close": "9500"},
                {"date": "2026-12-14", "close": "12000"},
            ],
            [
                {"date": "2016-12-15", "close": "80"},
                {"date": "2021-12-15", "close": "75"},
                {"date": "2026-12-14", "close": "60"},
            ],
            [
                {"tradeDate": "2016-12-15", "close": "3300"},
                {"tradeDate": "2021-12-15", "close": "4900"},
                {"tradeDate": "2026-12-14", "close": "4000"},
            ],
        )
        with TemporaryDirectory() as directory:
            paths = copper_oil_report(
                Path(directory), transport, date(2026, 12, 15)
            )

            chart, summary = paths
            self.assertEqual("copper-oil-csi300-2026-12-14.png", chart.name)
            self.assertEqual(b"\x89PNG", chart.read_bytes()[:4])
            text = summary.read_text()
            self.assertIn("# 铜油比与沪深300", text)
            self.assertIn("铜油比为 **200.00**", text)
            self.assertIn("4,000.00 点", text)
            self.assertIn("近5年", text)
            self.assertNotIn("近10年", text)


if __name__ == "__main__":
    unittest.main()
