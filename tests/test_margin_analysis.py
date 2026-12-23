import json
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import pandas as pd

from market_close_agent.cli import main, parser
from market_close_agent.margin_analysis import (
    MarginPoint, margin_balances, margin_history, margin_report,
)
from market_close_agent.models import DataUnavailable


def response(rows, pages=1, count=None):
    result = Mock()
    result.json.return_value = {
        "success": True,
        "result": {"pages": pages, "count": len(rows) if count is None else count, "data": rows},
    }
    return result


def quote(day="2026-12-18", financing=100, lending=2, total=102):
    return {"DIM_DATE": day + " 00:00:00", "RZYE": financing, "RQYE": lending, "RZRQYE": total}


class MarginAnalysisTest(unittest.TestCase):
    def test_pagination_and_balance_identity(self):
        transport = Mock()
        transport.get.side_effect = [
            response([quote()], 2, 2), response([quote("2026-12-17")], 2, 2),
        ]
        result = margin_balances(transport, date(2021, 12, 18), date(2026, 12, 18))
        self.assertEqual(2, len(result))
        self.assertEqual(2, transport.get.call_args.args[2]["pageNumber"])
        self.assertEqual(102, sum(result[date(2026, 12, 18)]))

    def test_reject_corrupt_balances_duplicates_and_partial_pages(self):
        for rows, count in (
            ([quote(total=103)], 1), ([quote(lending=-1, total=99)], 1),
            ([quote(financing=float("nan"))], 1),
            ([quote(), quote()], 2), ([quote()], 2),
        ):
            transport = Mock()
            transport.get.return_value = response(rows, count=count)
            with self.assertRaises(DataUnavailable):
                margin_balances(transport, date(2021, 12, 18), date(2026, 12, 18))

    @patch("market_close_agent.margin_analysis.daily_index_value")
    @patch("market_close_agent.margin_analysis.margin_balances")
    def test_date_matching_units_and_missing_dates(self, balances, closes):
        days = [date(2021, 12, 20), date(2024, 1, 3), date(2026, 12, 18)]
        balances.return_value = {d: (2e12, 1e10) for d in days}
        closes.return_value = dict.fromkeys(days, 3600)
        transport = Mock()
        transport.call.return_value = pd.DataFrame({
            "日期": [days[0], days[0], days[-1], date(2026, 12, 19)],
            "总市值": [1e6, 1e6, 1e6, 9e6],
        })
        points, missing = margin_history(transport, days[-1])
        self.assertEqual([days[0], days[-1]], [p.day for p in points])
        self.assertEqual([days[1]], missing)
        self.assertEqual(1e14, points[-1].market_cap)
        self.assertAlmostEqual(2.01, points[-1].ratio)
        transport.call.return_value.loc[1, "总市值"] = 2e6
        with self.assertRaises(DataUnavailable):
            margin_history(transport, days[-1])

    @patch("market_close_agent.margin_analysis.margin_history")
    def test_report_and_combined_summary(self, history):
        history.return_value = (
            [MarginPoint(date(2021, 12, 20), 1e12, 1e10, 1e14, 3500),
             MarginPoint(date(2026, 12, 18), 2e12, 1e10, 1e14, 3600)],
            [date(2024, 1, 3)],
        )
        with TemporaryDirectory() as directory:
            sections = []
            paths = margin_report(Path(directory), Mock(), date(2026, 12, 18), sections=sections)
            self.assertEqual([".png", ".json"], [p.suffix for p in paths])
            self.assertEqual(1, len(sections))
            self.assertIn("断线", sections[0])
            self.assertTrue(paths[0].read_bytes().startswith(b"\x89PNG"))
            archive = json.loads(paths[1].read_text())
            self.assertEqual(["2024-01-03"], archive["missing_dates"])
            self.assertAlmostEqual(2.01, archive["points"][-1]["ratio"])
            self.assertFalse(list(Path(directory).glob("*.md")))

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

