import json
import unittest
from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

from market_close_agent.cffex import RankPosition
from market_close_agent.futures_report import (
    build_history,
    futures_chart_png,
    futures_html,
    futures_report,
    resolve_report_day,
)
from market_close_agent.models import SHANGHAI, DataUnavailable
from market_close_agent.service import MarketService
from market_close_agent.store import Store


def ranks(citic_long=10, citic_short=12, other_long=20, other_short=8):
    return [
        RankPosition("中信期货(代客)", citic_long, 1, "机构甲", citic_short, -1),
        RankPosition("机构甲", other_long, 2, "中信期货(代客)", other_short, 1),
    ]


class FuturesReportTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.store = Store(self.root / "market.sqlite3")
        self.providers = Mock()
        self.service = MarketService(
            self.store, self.providers, ("tencent",), ("sina",)
        )
        self.sessions = ["2023-12-21", "2026-12-18", "2026-12-21"]
        self.service.sessions = Mock(return_value=self.sessions)
        self.providers.futures_ranks.side_effect = (
            lambda day, variety: ranks()
        )
        self.providers.transport.call.side_effect = lambda _source, _load: (_ for _ in ()).throw(
            DataUnavailable("table unavailable")
        )
        self.providers.index_closes.side_effect = lambda code, start, end: {
            "2023-12-21": 100.0, "2026-12-18": 110.0, "2026-12-21": 111.0,
        }
        self.providers.index_quotes.return_value = {}

    def test_resolve_report_day_uses_previous_session_before_close(self):
        now = datetime(2026, 12, 21, 15, 30, tzinfo=SHANGHAI)
        day, sessions = resolve_report_day(self.service, now, None, False)
        self.assertEqual(date(2026, 12, 18), day)
        self.assertEqual(["2023-12-21", "2026-12-18"], sessions)

    def test_history_aggregates_citic_and_other_members(self):
        report = build_history(
            self.service, self.sessions, date(2026, 12, 21), False
        )
        latest = report["latest"]["IF"]
        self.assertEqual(2, latest["citic"]["net"])
        self.assertEqual(8, latest["other"]["net"])
        self.assertAlmostEqual(111 / 110 * 100 - 100, latest["index_change_pct"])
        self.assertEqual(3, len(report["history"]["IH"]))

    def test_chart_and_html_are_mobile_and_wechat_ready(self):
        report = build_history(
            self.service, self.sessions, date(2026, 12, 21), False
        )
        png = futures_chart_png("IF", report["history"]["IF"])
        self.assertTrue(png.startswith(b"\x89PNG"))
        html = futures_html(report, {variety: png for variety in ("IH", "IF", "IC", "IM")})
        self.assertIn('name="viewport"', html)
        self.assertIn("复制正文", html)
        self.assertIn("今日头条", html)
        self.assertIn("data:image/png;base64,", html)
        self.assertIn("IF 沪深300", html)
        self.assertNotIn("<script src=", html)

    def test_report_writes_html_markdown_and_json(self):
        now = datetime(2026, 12, 21, 16, 30, tzinfo=SHANGHAI)
        with TemporaryDirectory() as directory:
            paths = futures_report(Path(directory), self.service, now)
            names = {path.name for path in paths}
            self.assertEqual(
                {"futures-2026-12-21.json", "futures-2026-12-21.md", "futures-2026-12-21.html"},
                names,
            )
            html = (Path(directory) / "futures-2026-12-21.html").read_text()
            archive = json.loads((Path(directory) / "futures-2026-12-21.json").read_text())
        self.assertIn("复制正文", html)
        self.assertEqual("2026-12-21", archive["report_date"])
        self.assertEqual(3, archive["history_years"])

    def test_requested_incomplete_day_raises(self):
        self.providers.futures_ranks.side_effect = DataUnavailable("未公布")
        now = datetime(2026, 12, 21, 16, 30, tzinfo=SHANGHAI)
        with self.assertRaisesRegex(DataUnavailable, "尚未齐全"):
            resolve_report_day(self.service, now, date(2026, 12, 21), False)
