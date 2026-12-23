import json
import unittest
from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import pandas as pd
from PIL import Image

from market_close_agent.industry_momentum import (
    INDUSTRIES, industry_closes, industry_report, momentum_data,
)
from market_close_agent.models import DataUnavailable
from market_close_agent.outputs import RISK_NOTICE


DAYS = pd.bdate_range("2026-11-20", "2026-12-18").strftime("%Y-%m-%d").tolist()


def quotes(day):
    return pd.DataFrame([
        {"指数代码": code, "指数名称": name, "发布日期": day, "收盘指数": 100.0}
        for code, name in INDUSTRIES.items()
    ])


class IndustryMomentumTest(unittest.TestCase):
    def setUp(self):
        self.transport = Mock()
        self.transport.call.side_effect = lambda _, load: load()

    @patch("market_close_agent.industry_momentum.ak.index_analysis_daily_sw")
    def test_windows_unrounded_ranks_and_ties(self, load):
        today = quotes(DAYS[-1])
        today.loc[:3, "收盘指数"] = [102.001, 102.002, 102.002, 99]
        frames = [quotes(day) for day in (DAYS[15], DAYS[10], DAYS[0])]
        frames[1].loc[3, "收盘指数"] = 90
        frames[2].loc[3, "收盘指数"] = 110
        load.side_effect = [today, *frames]
        data = momentum_data(self.transport, DAYS)
        short, mid, long = data["periods"]
        self.assertEqual(["2026-12-11", "2026-12-04", "2026-11-20"],
                         [p["start"] for p in data["periods"]])
        self.assertEqual([1, 1, 3, 4], [r["rank"] for r in short["rows"][:4]])
        self.assertEqual(["801030", "801040", "801010"], [r["code"] for r in short["rows"][:3]])
        self.assertEqual(3, short["advancing"])
        self.assertEqual(0, short["median_pct"])
        self.assertEqual(10, mid["rows"][0]["return_pct"])
        self.assertEqual(-10, long["rows"][-1]["return_pct"])
        self.assertNotIn("有色金属", data["common_top5"])

    @patch("market_close_agent.industry_momentum.ak.index_analysis_daily_sw")
    def test_reject_incomplete_duplicate_stale_or_invalid_quotes(self, load):
        frame = quotes(DAYS[-1])
        for invalid in (
            frame.iloc[:-1], pd.concat([frame, frame.iloc[:1]]), quotes(DAYS[-2]),
            frame.assign(指数名称="错误名称"), frame.assign(收盘指数=0),
            frame.assign(收盘指数=float("nan")), frame.assign(收盘指数=float("inf")),
        ):
            load.return_value = invalid
            with self.assertRaises(DataUnavailable):
                industry_closes(self.transport, DAYS[-1])

    def test_reject_short_or_duplicate_sessions(self):
        for days in (DAYS[1:], DAYS[1:] + DAYS[-1:]):
            with self.assertRaises(DataUnavailable):
                momentum_data(self.transport, days)

    @patch("market_close_agent.industry_momentum.ak.index_analysis_daily_sw")
    def test_pre_close_report(self, load):
        def daily(symbol, start_date, end_date):
            self.assertEqual("一级行业", symbol)
            self.assertEqual(start_date, end_date)
            frame = quotes(date.fromisoformat(start_date).isoformat())
            if end_date == "20261218":
                frame["收盘指数"] = range(85, 116)
            return frame

        load.side_effect = daily
        service = Mock()
        service.sessions.return_value = DAYS
        with TemporaryDirectory() as directory:
            paths = industry_report(Path(directory), service, self.transport,
                                    datetime(2026, 12, 21, 15, 59), None)
            service.sessions.assert_called_once_with(date(2026, 12, 20), date(2026, 12, 21))
            html, md, archive, *charts = paths
            self.assertEqual(4, html.read_text().count("data:image/png;base64,"))
            self.assertTrue(md.read_text().strip().endswith(RISK_NOTICE))
            self.assertEqual(5, len(json.loads(archive.read_text())["common_top5"]))
            self.assertEqual(4, len(charts))
            for chart in charts:
                with Image.open(chart) as image:
                    self.assertEqual((1080, 1920), image.size)
                    image.verify()
