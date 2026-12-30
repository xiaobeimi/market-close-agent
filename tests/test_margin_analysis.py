import json
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from market_close_agent.cli import main, parser
from market_close_agent.margin_analysis import (
    MarginPoint, margin_history, margin_report, margin_statistics, ratio_percentile,
)
from market_close_agent.models import DataUnavailable


def response(rows, pages=1, count=None):
    result = Mock()
    result.json.return_value = {
        "success": True,
        "result": {"pages": pages, "count": len(rows) if count is None else count, "data": rows},
    }
    return result


def quote(
    day="2026-12-18",
    financing=100,
    lending=2,
    total=102,
    buy=10,
    sell=1,
    trade=11,
    balance_ratio=2.5,
    trade_ratio=9.4,
    close=3600,
    market="三市",
):
    return {
        "TRADE_DATE": day + " 00:00:00",
        "MARKET": market,
        "FIN_BALANCE": financing,
        "LOAN_BALANCE": lending,
        "MARGIN_BALANCE": total,
        "FIN_BUY_AMT": buy,
        "LOAN_SELL_AMT": sell,
        "MARGIN_BALANCE_TRADE": trade,
        "MARGIN_A_RATIO": balance_ratio,
        "MARGIN_A_TRADE": trade_ratio,
        "CLOSE_PRICE": close,
    }


def point(day, balance_ratio, trade_ratio, close=3600):
    return MarginPoint(
        day, 1e12, 1e10, 1e10, 1e9, 1.1e10, balance_ratio, trade_ratio, close,
    )


class MarginAnalysisTest(unittest.TestCase):
    def test_pagination_and_ratio_fields(self):
        transport = Mock()
        transport.get.side_effect = [
            response([quote()], 2, 2),
            response([quote("2026-12-17", balance_ratio=2.4, trade_ratio=8.8)], 2, 2),
        ]
        result = margin_statistics(transport, date(2021, 12, 18), date(2026, 12, 18))
        self.assertEqual(2, len(result))
        self.assertEqual(2, transport.get.call_args.args[2]["pageNumber"])
        latest = result[date(2026, 12, 18)]
        self.assertAlmostEqual(2.5, latest.balance_ratio)
        self.assertAlmostEqual(9.4, latest.trade_ratio)
        self.assertEqual(11, latest.margin_trade)

    def test_reject_corrupt_statistics_duplicates_and_partial_pages(self):
        for rows, count in (
            ([quote(total=104)], 1),
            ([quote(trade=13)], 1),
            ([quote(balance_ratio=0)], 1),
            ([quote(financing=float("nan"))], 1),
            ([quote(), quote()], 2),
            ([quote()], 2),
            ([quote(market="沪市")], 1),
        ):
            transport = Mock()
            transport.get.return_value = response(rows, count=count)
            with self.assertRaises(DataUnavailable):
                margin_statistics(transport, date(2021, 12, 18), date(2026, 12, 18))

    @patch("market_close_agent.margin_analysis.daily_index_value")
    @patch("market_close_agent.margin_analysis.margin_statistics")
    def test_date_matching_and_missing_dates(self, statistics, closes):
        days = [date(2021, 12, 20), date(2024, 1, 3), date(2026, 12, 18)]
        statistics.return_value = {
            days[0]: point(days[0], 2.4, 8.1),
            days[-1]: point(days[-1], 2.5, 9.4),
        }
        closes.return_value = dict.fromkeys(days, 3600)
        points, missing = margin_history(Mock(), days[-1])
        self.assertEqual([days[0], days[-1]], [p.day for p in points])
        self.assertEqual([days[1]], missing)
        self.assertAlmostEqual(2.5, points[-1].balance_ratio)
        self.assertAlmostEqual(9.4, points[-1].trade_ratio)

    @patch("market_close_agent.margin_analysis.margin_history")
    def test_report_writes_vector_chart_and_percentiles(self, history):
        history.return_value = (
            [point(date(2021, 12, 20), 2.4, 8.1, 3500),
             point(date(2026, 12, 18), 2.5, 9.4, 3600)],
            [date(2024, 1, 3)],
        )
        with TemporaryDirectory() as directory:
            sections = []
            paths = margin_report(Path(directory), Mock(), date(2026, 12, 18), sections=sections)
            self.assertEqual([".svg", ".json"], [p.suffix for p in paths])
            self.assertEqual(1, len(sections))
            self.assertIn("断线", sections[0])
            svg = paths[0].read_text(encoding="utf-8")
            self.assertIn("<svg", svg)
            self.assertIn("流通市值", svg)
            self.assertIn("成交额", svg)
            archive = json.loads(paths[1].read_text())
            self.assertEqual(["2024-01-03"], archive["missing_dates"])
            self.assertAlmostEqual(2.5, archive["points"][-1]["balance_ratio"])
            self.assertAlmostEqual(9.4, archive["points"][-1]["trade_ratio"])
            self.assertAlmostEqual(2.43, archive["balance_ratio_percentile_30"], places=2)
            self.assertAlmostEqual(2.47, archive["balance_ratio_percentile_70"], places=2)
            self.assertAlmostEqual(8.49, archive["trade_ratio_percentile_30"], places=2)
            self.assertAlmostEqual(9.01, archive["trade_ratio_percentile_70"], places=2)
            self.assertIn("30% 分位", sections[0])
            self.assertIn("70% 分位", sections[0])
            self.assertIn("流通市值", sections[0])
            self.assertIn("成交额", sections[0])
            self.assertFalse(list(Path(directory).glob("*.md")))
            self.assertFalse(list(Path(directory).glob("*.png")))

    def test_ratio_percentile_uses_five_year_inclusive_ranks(self):
        self.assertAlmostEqual(2.2, ratio_percentile([1, 2, 3, 4, 5], 30))
        self.assertAlmostEqual(3.8, ratio_percentile([1, 2, 3, 4, 5], 70))

    def test_cli_option(self):
        self.assertEqual("margin-balance", parser().parse_args(
            ["market-analysis", "--chart", "margin-balance"]).chart)

    @patch("market_close_agent.cli.hsi_pb_report", return_value=[])
    @patch("market_close_agent.cli.csi1000_pb_report", return_value=[])
    @patch("market_close_agent.cli.copper_oil_report", return_value=[])
    @patch("market_close_agent.cli.market_analysis_report", return_value=[])
    @patch("market_close_agent.cli.margin_report")
    def test_all_includes_margin_and_global_valuation_in_single_summary(self, margin, *_):
        def append(directory, transport, end, sections):
            sections.append("两融分析正文")
            return []
        margin.side_effect = append
        with TemporaryDirectory() as directory:
            status = main(["--state-dir", directory, "market-analysis", "--chart", "all",
                           "--end", "2026-12-18"])
            self.assertEqual(0, status)
            reports = Path(directory) / "reports"
            summary = reports / "market-analysis-2026-12-18.md"
            self.assertEqual([summary], list(reports.glob("*.md")))
            body = summary.read_text()
            self.assertIn("两融分析正文", body)
            self.assertIn("# 全球核心指数估值", body)
