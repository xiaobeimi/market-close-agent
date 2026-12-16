import json
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

from market_close_agent.market_analysis import copper_oil_history, copper_oil_report
from market_close_agent.models import DataUnavailable
from market_close_agent.providers import Requests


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
