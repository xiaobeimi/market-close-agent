import unittest
from datetime import date

from market_close_agent.cffex import RankPosition
from market_close_agent.leverage import (
    CITIC, compare_members, monthly_days, position_words, premium, seats,
)
from market_close_agent.leverage_article import basis_words
from market_close_agent.models import DataUnavailable


class EveningTest(unittest.TestCase):
    def test_member_coverage_changes_are_not_published_flow(self):
        old = seats([RankPosition("中信期货", 100, 0, "中信期货(经纪)", 160, 0)])
        now = seats([
            RankPosition(CITIC, 110, 10, CITIC, 165, 5),
            RankPosition("其他会员", 50, 1, CITIC, 20, 0),
        ])
        result = compare_members(now, old)
        self.assertEqual(-15, result[CITIC]["delta"])
        self.assertEqual(5, result[CITIC]["published_change"])
        self.assertNotIn("net", result["其他会员"])
        self.assertNotIn("delta", result["其他会员"])

    def test_headline_handles_sign_changes(self):
        self.assertEqual("净空减少 288 手", position_words(-74446, -74158))
        self.assertEqual("转为净多 50 手", position_words(-300, 50))
        self.assertEqual("净多减少 2 手", position_words(12, 10))
        self.assertEqual("净仓归零", position_words(12, 0))

    def test_contract_roll_and_discount_direction(self):
        today = premium({"IM2703": 960, "IM2702": 980}, 1000, "IM")
        previous = premium({"IM2701": 950, "IM2702": 990}, 1000, "IM", today["contract"])
        self.assertAlmostEqual(-1, previous["rate"])
        self.assertAlmostEqual(-2, today["rate"])
        self.assertEqual("贴水扩大", basis_words(dict(today, previous=previous, change_bp=-100)))
        with self.assertRaises(DataUnavailable):
            premium({"IM2701": 950}, 1000, "IM", "IM2702")

    def test_historical_cutoff_uses_partial_month(self):
        self.assertEqual(["2021-12-31", "2026-12-23"], monthly_days(
            ["2021-12-01", "2021-12-31", "2026-12-22", "2026-12-23", "2026-12-24"],
            date(2026, 12, 23)))
