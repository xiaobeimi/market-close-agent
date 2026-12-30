import sqlite3
import unittest
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from market_close_agent.data_center import GROUPS, research_data


class DataCenterTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)

    def init_margin(self):
        for name in ("sse", "szse", "bse"):
            self.db.execute(f"""CREATE TABLE {name}_margin_summary (
                trade_date TEXT PRIMARY KEY, margin_balance REAL, financing_balance REAL,
                lending_balance REAL, financing_buy REAL, financing_repay REAL)""")
        self.db.executescript("""
            CREATE TABLE a_share_market_daily (
                trade_date TEXT PRIMARY KEY, total_amount REAL, total_float_cap REAL,
                beijing_amount REAL, beijing_float_cap REAL);
            CREATE TABLE index_szzs (trade_date TEXT PRIMARY KEY, close REAL);
        """)

    def insert_market(self, day, amount=1e10, beijing=True):
        for venue in ("sse", "szse", "bse") if beijing else ("sse", "szse"):
            self.db.execute(f"INSERT INTO {venue}_margin_summary VALUES (?,1e9,9e8,1e8,4e8,3e8)", (day,))
        self.db.execute("INSERT INTO a_share_market_daily VALUES (?,?,1e11,1e8,1e9)", (day, amount))
        self.db.execute("INSERT INTO index_szzs VALUES (?,3300)", (day,))

    def series(self, group="margin", path=None):
        result = research_data(self.db, group, path)
        return {item["name"]: item["values"] for item in result["cards"]}

    def test_missing_tables(self):
        for group in GROUPS:
            with self.subTest(group=group):
                self.assertFalse(any(self.series(group).values()))

    def test_bse_launch_and_incomplete_dates(self):
        self.init_margin()
        self.insert_market("2023-02-10", beijing=False)
        self.insert_market("2023-02-13")
        self.insert_market("2023-02-14", beijing=False)
        self.db.execute("UPDATE bse_margin_summary SET financing_repay=NULL")
        cards = self.series()
        self.assertEqual(cards["两融余额"], {"2023-02-10": 20, "2023-02-13": 30})
        self.assertEqual(cards["两融余额占流通市值"], {"2023-02-10": 2, "2023-02-13": 3})
        self.assertEqual(cards["融资净买入额"], {"2023-02-10": 2})
        self.assertEqual(cards["两融余额 / A股成交额"]["2023-02-13"], 0.3)
        self.assertAlmostEqual(cards["融资买入占成交额"]["2023-02-13"], 12)

    def test_partial_totals_and_zero_denominators(self):
        self.init_margin()
        self.insert_market("2025-01-02", amount=0)
        self.insert_market("2025-01-03")
        self.db.execute("UPDATE a_share_market_daily SET beijing_float_cap=NULL")
        self.db.execute("UPDATE a_share_market_daily SET beijing_amount=NULL WHERE trade_date='2025-01-03'")
        cards = self.series()
        self.assertEqual(cards["两融余额占流通市值"], {})
        self.assertEqual(cards["两融余额 / A股成交额"], {})
        self.assertEqual(len(cards["两融余额"]), 2)

    def test_rolling_means_require_twenty_sessions(self):
        self.init_margin()
        self.db.execute("CREATE TABLE market_calendar (trade_date TEXT, cn_open INTEGER)")
        days = [str(date(2025, 1, 1) + timedelta(days=i)) for i in range(23)]
        for i, day in enumerate(days):
            self.db.execute("INSERT INTO market_calendar VALUES (?,1)", (day,))
            if i != 2:
                self.insert_market(day, amount=2e10 if i % 2 else 1e10)
        cards = self.series()
        self.assertEqual(cards["两融余额 / 20 日均成交额"], {days[-1]: 0.2})
        self.assertEqual(cards["融资买入占比 · 20 日均值"], {days[-1]: 9})

    def test_same_day_spreads_and_units(self):
        self.db.executescript("""
            CREATE TABLE cn_treasury_10y(trade_date TEXT, yield_pct REAL);
            CREATE TABLE us_treasury_10y(trade_date TEXT, yield_pct REAL);
            CREATE TABLE index_hs300(trade_date TEXT, close REAL, pe_ttm REAL);
            INSERT INTO cn_treasury_10y VALUES ('2025-01-02',2), ('2025-01-03',3);
            INSERT INTO us_treasury_10y VALUES ('2025-01-02',4.5);
            INSERT INTO index_hs300 VALUES ('2025-01-02',3100,20), ('2025-01-03',3200,0);
        """)
        self.assertEqual(self.series("rates")["中美 10 年期国债利差"], {"2025-01-02": -250})
        self.assertEqual(self.series("valuation")["沪深300 股债收益差"], {"2025-01-02": 3})

    def test_ths_optional_database(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "ths.sqlite3"
            self.assertFalse(self.series("valuation", path)["中证1000 PB"])
            self.assertFalse(path.exists())
            db = sqlite3.connect(path)
            db.executescript("""
                CREATE TABLE zz1000_index_valuation_daily(trade_date TEXT, pb_mrq REAL);
                INSERT INTO zz1000_index_valuation_daily VALUES ('2025-01-02', 2.15);
            """)
            db.close()
            self.assertEqual(self.series("valuation", path)["中证1000 PB"], {"2025-01-02": 2.15})
