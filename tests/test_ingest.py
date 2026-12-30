import json
import unittest
from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import pandas as pd

from market_close_agent.cli import parser
from market_close_agent.ingest.a_share_market import (
    COLUMNS as MARKET_COLUMNS,
    TABLE as MARKET_TABLE,
    ingest_a_share_market,
    parse_bse,
    parse_eastmoney_row,
    fetch_sse,
    parse_sse_history,
    parse_sse_new,
    parse_szse,
    stored_row,
)
from market_close_agent.ingest.cn_macro import (
    CPI_TABLE,
    MONEY_TABLE,
    NBS_FALLBACK_SERIES,
    PPI_TABLE,
    build_cpi_rows,
    build_money_rows,
    ingest_cn_macro,
    parse_cpi_history,
    parse_money_history,
    parse_nbs_points,
    money_file_links,
    parse_pboc_money_table,
    overlay_published_yoy,
    parse_pboc_report_money,
    parse_ppi_history,
    parse_sina_money_history,
    drop_copied_months,
    report_listing_urls,
)
from market_close_agent.ingest.cn_treasury import (
    TABLE as TREASURY_TABLE,
    ingest_cn_treasury_10y,
    parse_history,
    year_windows,
)
from market_close_agent.ingest.commodities import (
    CATALOG_TABLE as COMMODITY_CATALOG_TABLE,
    DAILY_TABLE as COMMODITY_DAILY_TABLE,
    ingest_commodities,
    parse_sina_history,
    parse_westmetall_cash,
)
from market_close_agent.ingest.database import ExchangeDatabase
from market_close_agent.ingest.indices import (
    CATALOG_TABLE,
    daily_table_name,
    ingest_indices,
    parse_cni_history,
    parse_csi_history,
    parse_hsi_history,
    parse_sina_index_history,
)
from market_close_agent.ingest.registry import run_ingest
from market_close_agent.ingest.sse_margin import (
    TABLE,
    date_windows,
    ingest_sse_margin,
    parse_payload,
)
from market_close_agent.ingest.us_treasury import (
    TABLE as US_TREASURY_TABLE,
    ingest_us_treasury_10y,
    lookback_start,
    parse_history as parse_us_history,
)
from market_close_agent.models import DataUnavailable, SHANGHAI


def sse_row(day="20261222", financing=100, lending=2, total=102, buy=10):
    return {
        "opDate": day,
        "rzye": financing,
        "rzmre": buy,
        "rzche": 8,
        "rqyl": 3,
        "rqylje": lending,
        "rqmcl": 1,
        "rzrqjyzl": total,
    }


def sse_response(rows, total=None, pages=1):
    result = Mock()
    payload = {
        "result": rows,
        "pageHelp": {
            "total": len(rows) if total is None else total,
            "pageCount": pages,
        },
    }
    result.text = json.dumps(payload)
    return result


def chinabond_html(rows):
    body = "".join(
        (
            "<tr>"
            "<td>中债国债收益率曲线</td>"
            f"<td>{day}</td>"
            "<td></td><td></td><td></td><td></td><td></td><td></td>"
            f"<td>{rate}</td>"
            "<td></td>"
            "</tr>"
        )
        for day, rate in rows
    )
    return (
        "<html><body><table>"
        "<tr><th>曲线名称</th><th>日期</th><th>3月</th><th>6月</th>"
        "<th>1年</th><th>3年</th><th>5年</th><th>7年</th><th>10年</th><th>30年</th></tr>"
        f"{body}</table></body></html>"
    )


def us_treasury_csv(rows):
    lines = ['Date,"1 Mo","10 Yr","30 Yr"']
    for day, rate in rows:
        year, month, date_ = day.split("-")
        lines.append(f"{int(month):02d}/{int(date_):02d}/{year},4.00,{rate},4.50")
    return "\n".join(lines) + "\n"


def us_treasury_transport(rows):
    transport = Mock()

    def respond(_source, url, _params, _headers=None):
        year = url.rstrip("/").split("/")[-2]
        matched = [row for row in rows if row[0].startswith(year)]
        result = Mock()
        result.text = us_treasury_csv(matched)
        return result

    transport.get.side_effect = respond
    return transport


def treasury_transport(rows):
    transport = Mock()

    def respond(_source, _url, params, _headers=None):
        start, end = params["startDate"], params["endDate"]
        matched = [row for row in rows if start <= row[0] <= end]
        result = Mock()
        result.text = chinabond_html(matched)
        return result

    transport.get.side_effect = respond
    return transport


def window_transport(rows, fail_primary=False):
    transport = Mock()

    def respond(_source, url, params, _headers=None):
        if fail_primary and "commonSoaQuery.do" in url:
            bad = Mock()
            bad.text = "not-json"
            return bad
        start, end = params["beginDate"], params["endDate"]
        matched = [row for row in rows if start <= row["opDate"] <= end]
        return sse_response(matched)

    transport.get.side_effect = respond
    return transport


class IngestTest(unittest.TestCase):
    def test_cli_option(self):
        args = parser().parse_args(["ingest", "sse-margin", "--refresh"])
        self.assertEqual("sse-margin", args.dataset)
        self.assertTrue(args.refresh)
        treasury = parser().parse_args(["ingest", "cn-treasury-10y"])
        self.assertEqual("cn-treasury-10y", treasury.dataset)
        us_treasury = parser().parse_args(["ingest", "us-treasury-10y"])
        self.assertEqual("us-treasury-10y", us_treasury.dataset)
        indices = parser().parse_args(["ingest", "indices"])
        self.assertEqual("indices", indices.dataset)
        commodities = parser().parse_args(["ingest", "commodities"])
        self.assertEqual("commodities", commodities.dataset)
        market = parser().parse_args(["ingest", "a-share-market"])
        self.assertEqual("a-share-market", market.dataset)
        turnover = parser().parse_args(["ingest", "a-share-turnover"])
        self.assertEqual("a-share-turnover", turnover.dataset)
        float_cap = parser().parse_args(["ingest", "a-share-float-cap"])
        self.assertEqual("a-share-float-cap", float_cap.dataset)
        macro = parser().parse_args(["ingest", "cn-macro"])
        self.assertEqual("cn-macro", macro.dataset)

    def test_date_windows_cover_range_without_overlap(self):
        windows = date_windows(date(2010, 3, 31), date(2016, 4, 1))
        self.assertEqual(date(2010, 3, 31), windows[0][0])
        self.assertEqual(date(2016, 4, 1), windows[-1][1])
        for previous, current in zip(windows, windows[1:]):
            self.assertEqual(previous[1].toordinal() + 1, current[0].toordinal())

    def test_parse_jsonp_payload(self):
        payload = parse_payload('jsonpCallback({"result":[],"pageHelp":{"total":0}})')
        self.assertEqual([], payload["result"])

    def test_ingest_creates_commented_table_and_upserts(self):
        transport = window_transport([sse_row(), sse_row("20261221", 90, 3, 93)])
        with TemporaryDirectory() as directory:
            database = ExchangeDatabase(Path(directory) / "exchange.sqlite3")
            result = ingest_sse_margin(
                database,
                transport,
                date(2026, 12, 23),
                refresh=True,
                now=datetime(2026, 12, 23, 20, 30, tzinfo=SHANGHAI),
            )
            comments = database.comments(TABLE)
            with database.connect() as connection:
                rows = connection.execute(
                    f"SELECT trade_date, margin_balance FROM {TABLE} ORDER BY trade_date"
                ).fetchall()
                columns = [
                    row[1] for row in connection.execute(f"PRAGMA table_info({TABLE})")
                ]
                schema = connection.execute(
                    "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?",
                    (TABLE,),
                ).fetchone()["sql"]
        self.assertEqual(2, result["rows"])
        self.assertEqual(
            [
                "trade_date",
                "financing_balance",
                "financing_buy",
                "financing_repay",
                "lending_volume",
                "lending_balance",
                "lending_sell",
                "margin_balance",
            ],
            columns,
        )
        self.assertIn("-- 信用交易日期", schema)
        self.assertEqual("信用交易日期", comments["trade_date"])
        self.assertEqual("融资融券余额，单位元", comments["margin_balance"])
        self.assertNotIn("source", comments)
        self.assertNotIn("fetched_at", comments)
        self.assertEqual(["2026-12-21", "2026-12-22"], [row["trade_date"] for row in rows])
        self.assertTrue(
            any(call.args[2].get("sqlId") == "RZRQ_HZ_INFO" for call in transport.get.call_args_list)
        )

    def test_fallback_when_primary_payload_is_invalid(self):
        transport = window_transport([sse_row()], fail_primary=True)
        with TemporaryDirectory() as directory:
            database = ExchangeDatabase(Path(directory) / "exchange.sqlite3")
            result = ingest_sse_margin(
                database, transport, date(2026, 12, 23), refresh=True
            )
        self.assertEqual(1, result["rows"])
        self.assertIn("queryMargin.do", transport.get.call_args.args[1])

    def test_reject_inconsistent_margin_total(self):
        transport = window_transport([sse_row(total=120)])
        with TemporaryDirectory() as directory:
            database = ExchangeDatabase(Path(directory) / "exchange.sqlite3")
            with self.assertRaisesRegex(DataUnavailable, "无效或不一致"):
                ingest_sse_margin(database, transport, date(2026, 12, 23), refresh=True)

    def test_run_ingest_writes_exchange_database(self):
        transport = window_transport([sse_row()])
        with TemporaryDirectory() as directory:
            result = run_ingest(
                Path(directory), transport, "sse-margin", date(2026, 12, 23), True
            )
            path = Path(directory) / "exchange.sqlite3"
            self.assertTrue(path.exists())
        self.assertEqual(str(path), result["database"])

    def test_year_windows_split_on_calendar_year(self):
        windows = year_windows(date(2006, 3, 1), date(2007, 1, 5))
        self.assertEqual(
            [(date(2006, 3, 1), date(2006, 12, 31)), (date(2007, 1, 1), date(2007, 1, 5))],
            windows,
        )

    def test_parse_chinabond_history(self):
        rows = parse_history(
            chinabond_html([("2026-12-22", "1.5207"), ("2026-12-23", "1.5211")]),
            date(2026, 12, 22),
            date(2026, 12, 23),
        )
        self.assertEqual(
            [
                {"trade_date": "2026-12-22", "yield_pct": 1.5207},
                {"trade_date": "2026-12-23", "yield_pct": 1.5211},
            ],
            rows,
        )

    def test_ingest_treasury_creates_commented_table_and_upserts(self):
        transport = treasury_transport(
            [("2026-12-22", "1.5207"), ("2026-12-23", "1.5211")]
        )
        with TemporaryDirectory() as directory:
            database = ExchangeDatabase(Path(directory) / "exchange.sqlite3")
            result = ingest_cn_treasury_10y(
                database, transport, date(2026, 12, 23), refresh=True
            )
            comments = database.comments(TREASURY_TABLE)
            with database.connect() as connection:
                rows = connection.execute(
                    f"SELECT trade_date, yield_pct FROM {TREASURY_TABLE} ORDER BY trade_date"
                ).fetchall()
                columns = [
                    row[1]
                    for row in connection.execute(f"PRAGMA table_info({TREASURY_TABLE})")
                ]
                schema = connection.execute(
                    "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?",
                    (TREASURY_TABLE,),
                ).fetchone()["sql"]
        self.assertEqual(2, result["rows"])
        self.assertEqual(["trade_date", "yield_pct"], columns)
        self.assertIn("-- 收益率日期", schema)
        self.assertEqual("收益率日期", comments["trade_date"])
        self.assertEqual("中债国债收益率曲线10年期到期收益率，单位%", comments["yield_pct"])
        self.assertEqual(
            [("2026-12-22", 1.5207), ("2026-12-23", 1.5211)],
            [(row["trade_date"], row["yield_pct"]) for row in rows],
        )

    def test_us_lookback_start_covers_twenty_years(self):
        self.assertEqual(date(2006, 12, 23), lookback_start(date(2026, 12, 23)))
        self.assertEqual(date(2007, 2, 28), lookback_start(date(2027, 2, 28)))

    def test_parse_us_treasury_history(self):
        rows = parse_us_history(
            us_treasury_csv([("2026-12-21", "5.02"), ("2026-12-22", "5.02")]),
            date(2026, 12, 21),
            date(2026, 12, 22),
        )
        self.assertEqual(
            [
                {"trade_date": "2026-12-21", "yield_pct": 5.02},
                {"trade_date": "2026-12-22", "yield_pct": 5.02},
            ],
            rows,
        )

    def test_ingest_us_treasury_creates_commented_table_and_upserts(self):
        transport = us_treasury_transport(
            [("2026-12-21", "5.02"), ("2026-12-22", "5.02")]
        )
        with TemporaryDirectory() as directory:
            database = ExchangeDatabase(Path(directory) / "exchange.sqlite3")
            result = ingest_us_treasury_10y(
                database, transport, date(2026, 12, 23), refresh=True
            )
            comments = database.comments(US_TREASURY_TABLE)
            with database.connect() as connection:
                rows = connection.execute(
                    f"SELECT trade_date, yield_pct FROM {US_TREASURY_TABLE} ORDER BY trade_date"
                ).fetchall()
                columns = [
                    row[1]
                    for row in connection.execute(
                        f"PRAGMA table_info({US_TREASURY_TABLE})"
                    )
                ]
                schema = connection.execute(
                    "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?",
                    (US_TREASURY_TABLE,),
                ).fetchone()["sql"]
        self.assertEqual(2, result["rows"])
        self.assertEqual(["trade_date", "yield_pct"], columns)
        self.assertIn("-- 收益率日期", schema)
        self.assertEqual("收益率日期", comments["trade_date"])
        self.assertEqual(
            "美国国债平价收益率曲线10年期收益率，单位%", comments["yield_pct"]
        )
        self.assertEqual(
            [("2026-12-21", 5.02), ("2026-12-22", 5.02)],
            [(row["trade_date"], row["yield_pct"]) for row in rows],
        )

    def test_parse_csi_history_skips_placeholder_and_weekend(self):
        rows = parse_csi_history(
            {
                "data": [
                    {
                        "tradeDate": "19900101",
                        "close": 1000,
                        "open": 1000,
                        "high": 1000,
                        "low": 1000,
                        "changePct": 0,
                        "tradingVol": 1,
                        "tradingValue": 1,
                        "consNumber": 50,
                        "peg": None,
                    },
                    {
                        "tradeDate": "20261220",
                        "close": 3900,
                        "open": 3900,
                        "high": 3900,
                        "low": 3900,
                        "changePct": 0,
                        "tradingVol": 1,
                        "tradingValue": 1,
                        "consNumber": 300,
                        "peg": 13.1,
                    },
                    {
                        "tradeDate": "20261223",
                        "close": 3929.45,
                        "open": 3948.95,
                        "high": 3964.73,
                        "low": 3915.95,
                        "changePct": -0.68,
                        "tradingVol": 100,
                        "tradingValue": 200,
                        "consNumber": 300,
                        "peg": 13.08,
                    },
                ]
            },
            "000300",
            date(1990, 1, 1),
            date(2026, 12, 23),
        )
        self.assertEqual(["2026-12-23"], [row["trade_date"] for row in rows])
        self.assertEqual(13.08, rows[0]["pe_ttm"])

    def test_parse_cni_history(self):
        rows = parse_cni_history(
            {
                "data": {
                    "data": [
                        [
                            "2026-12-22",
                            10621.3715,
                            10871.7227,
                            10810.5837,
                            10620.2248,
                            10621.3715,
                            -211.6621,
                            "-1.95%",
                            3940.51,
                            16543.19,
                            None,
                        ]
                    ]
                }
            },
            "399001",
            date(2026, 12, 22),
            date(2026, 12, 22),
        )
        self.assertEqual("2026-12-22", rows[0]["trade_date"])
        self.assertEqual(10621.3715, rows[0]["close"])
        self.assertEqual(-1.95, rows[0]["change_pct"])

    def test_parse_hsi_history_keeps_official_close(self):
        rows = parse_hsi_history(
            {
                "data": [
                    {
                        "valueHistory": [
                            {"date": "2026-12-22", "close": "22230.68"},
                            {"date": "2026-12-23", "close": "22593.49"},
                        ]
                    }
                ]
            },
            "HSI",
            date(2026, 12, 22),
            date(2026, 12, 23),
        )
        self.assertEqual(["2026-12-22", "2026-12-23"], [row["trade_date"] for row in rows])
        self.assertEqual(22593.49, rows[1]["close"])
        self.assertIsNone(rows[1]["volume"])

    def test_parse_sina_index_history_keeps_published_units(self):
        import pandas as pd

        rows = parse_sina_index_history(
            pd.DataFrame(
                [
                    {
                        "date": "2026-12-23",
                        "open": 22422.93,
                        "high": 22858.21,
                        "low": 22422.93,
                        "close": 22593.49,
                        "volume": 11811617187,
                        "amount": 182585827140,
                    }
                ]
            ),
            "HSI",
            date(2026, 12, 23),
            date(2026, 12, 23),
        )
        self.assertEqual(11811617187, rows[0]["volume"])
        self.assertEqual(182585827140, rows[0]["amount"])

    def test_ingest_indices_creates_per_index_daily_tables(self):
        transport = Mock()

        def respond(_source, url, params, _headers=None):
            result = Mock()
            if "csindex" in url:
                code = params["indexCode"]
                result.json.return_value = {
                    "data": [
                        {
                            "tradeDate": "20261223",
                            "close": 1000 + int(code[-2:]),
                            "open": 1000,
                            "high": 1001,
                            "low": 999,
                            "changePct": 0.1,
                            "tradingVol": 10,
                            "tradingValue": 20,
                            "consNumber": 50,
                            "peg": 15.5,
                        }
                    ]
                }
                return result
            code = params["indexCode"]
            result.json.return_value = {
                "data": {
                    "data": [
                        [
                            "2026-12-23",
                            2000,
                            2001,
                            1999,
                            1998,
                            2000,
                            1,
                            "0.10%",
                            30,
                            40,
                            None,
                        ]
                    ]
                }
            }
            return result

        transport.get.side_effect = respond

        def overseas_row(_code, close, volume, amount):
            return [
                {
                    "trade_date": "2026-12-23",
                    "open": close,
                    "high": close,
                    "low": close,
                    "close": close,
                    "change_pct": None,
                    "volume": volume,
                    "amount": amount,
                    "sample_count": None,
                    "pe_ttm": None,
                }
            ]

        with TemporaryDirectory() as directory, patch(
            "market_close_agent.ingest.indices.fetch_tencent_closes",
            return_value=[],
        ), patch(
            "market_close_agent.ingest.indices.fetch_sina_hk_history",
            side_effect=lambda code, _symbol, _start, _end: overseas_row(
                code, 22000.0, 100, 200
            ),
        ), patch(
            "market_close_agent.ingest.indices.fetch_sina_us_history",
            side_effect=lambda code, _symbol, _start, _end: overseas_row(
                code, 5000.0, 300, None
            ),
        ), patch(
            "market_close_agent.ingest.indices.fetch_hsi_history",
            side_effect=lambda _transport, meta, _start, _end: overseas_row(
                meta["index_code"], 22593.49, None, None
            ),
        ):
            database = ExchangeDatabase(Path(directory) / "exchange.sqlite3")
            result = ingest_indices(
                database, transport, date(2026, 12, 23), refresh=True
            )
            catalog_comments = database.comments(CATALOG_TABLE)
            csi_comments = database.comments(daily_table_name("000300"))
            cni_comments = database.comments(daily_table_name("399001"))
            hk_comments = database.comments(daily_table_name("HSI"))
            us_comments = database.comments(daily_table_name("SPX"))
            with database.connect() as connection:
                catalog = connection.execute(
                    f"SELECT COUNT(*) AS n FROM {CATALOG_TABLE}"
                ).fetchone()["n"]
                tables = {
                    row["index_code"]: row["table_name"]
                    for row in connection.execute(
                        f"SELECT index_code, table_name FROM {CATALOG_TABLE}"
                    )
                }
                closes = {}
                for code, table in tables.items():
                    row = connection.execute(
                        f"SELECT trade_date, close FROM {table}"
                    ).fetchone()
                    closes[code] = row["close"]
                    self.assertEqual("2026-12-23", row["trade_date"])
                legacy = connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'index_daily'"
                ).fetchone()
                csi_schema = connection.execute(
                    "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?",
                    (daily_table_name("000300"),),
                ).fetchone()["sql"]
                cni_schema = connection.execute(
                    "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?",
                    (daily_table_name("399001"),),
                ).fetchone()["sql"]
                catalog_schema = connection.execute(
                    "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?",
                    (CATALOG_TABLE,),
                ).fetchone()["sql"]
                catalog_columns = [
                    row[1]
                    for row in connection.execute(f"PRAGMA table_info({CATALOG_TABLE})")
                ]
        self.assertEqual(16, catalog)
        self.assertEqual(16, result["rows"])
        self.assertIsNone(legacy)
        self.assertEqual("index_hs300", tables["000300"])
        self.assertEqual("index_hsi", tables["HSI"])
        self.assertEqual("index_szzs", tables["000001"])
        self.assertEqual("index_cyb", tables["399006"])
        self.assertIn("trade_date TEXT NOT NULL PRIMARY KEY", csi_schema)
        self.assertIn("-- 成交量，单位股，按官方公布口径原样保存；腾讯补齐行为空", csi_schema)
        self.assertIn("-- 成交金额，单位亿元，按官方公布口径原样保存；缺失或腾讯补齐行为空", csi_schema)
        self.assertIn("-- 成交量，单位万手，按官方公布口径原样保存；腾讯补齐行为空", cni_schema)
        self.assertIn("-- 该指数日线表名", catalog_schema)
        self.assertNotIn("volume_unit", catalog_columns)
        self.assertNotIn("amount_unit", catalog_columns)
        self.assertEqual("滚动市盈率", csi_comments["pe_ttm"])
        self.assertEqual(
            "成交量，单位股，按官方公布口径原样保存；腾讯补齐行为空",
            csi_comments["volume"],
        )
        self.assertEqual(
            "成交金额，单位亿元，按官方公布口径原样保存；缺失或腾讯补齐行为空",
            csi_comments["amount"],
        )
        self.assertEqual(
            "成交量，单位万手，按官方公布口径原样保存；腾讯补齐行为空",
            cni_comments["volume"],
        )
        self.assertEqual(
            "成交金额，单位港元，按官方公布口径原样保存；缺失或腾讯补齐行为空",
            hk_comments["amount"],
        )
        self.assertEqual(
            "成交金额，单位美元，按官方公布口径原样保存；缺失或腾讯补齐行为空",
            us_comments["amount"],
        )
        self.assertEqual("该指数日线表名", catalog_comments["table_name"])
        self.assertEqual(22593.49, closes["HSI"])
        self.assertEqual(5000.0, closes["DJI"])
        self.assertEqual(16, len(closes))

    def test_index_schema_migration_splits_shared_daily_table(self):
        from market_close_agent.ingest.indices import (
            CATALOG_COLUMNS,
            INDICES,
            migrate_shared_index_daily,
        )

        with TemporaryDirectory() as directory:
            database = ExchangeDatabase(Path(directory) / "exchange.sqlite3")
            with database.connect() as connection:
                connection.execute(
                    """
                    CREATE TABLE index_catalog (
                        index_code TEXT NOT NULL PRIMARY KEY, -- 指数代码
                        index_name TEXT NOT NULL, -- 指数简称
                        publisher TEXT NOT NULL, -- 发布机构
                        category TEXT NOT NULL, -- 指数类别
                        volume_unit TEXT NOT NULL DEFAULT '', -- 成交量单位
                        amount_unit TEXT NOT NULL DEFAULT '' -- 成交金额单位
                    )
                    """
                )
                connection.execute(
                    """
                    CREATE TABLE index_daily (
                        index_code TEXT NOT NULL, -- 指数代码
                        trade_date TEXT NOT NULL, -- 交易日期
                        open REAL, -- 开盘点位
                        high REAL, -- 最高点位
                        low REAL, -- 最低点位
                        close REAL NOT NULL, -- 收盘点位
                        change_pct REAL, -- 涨跌幅，单位%
                        volume REAL, -- 成交量，按官方公布口径
                        amount REAL, -- 成交金额，按官方公布口径
                        sample_count INTEGER, -- 样本数量
                        pe_ttm REAL, -- 滚动市盈率
                        PRIMARY KEY (index_code, trade_date)
                    )
                    """
                )
                connection.execute(
                    """
                    INSERT INTO index_catalog (
                        index_code, index_name, publisher, category, volume_unit, amount_unit
                    ) VALUES ('000300', '沪深300', '中证', '规模', '股', '亿元')
                    """
                )
                connection.execute(
                    """
                    INSERT INTO index_daily (
                        index_code, trade_date, close, volume, amount
                    ) VALUES ('000300', '2026-12-23', 3929.45, 14492767400, 3660.23)
                    """
                )
            database.ensure_table(CATALOG_TABLE, CATALOG_COLUMNS)
            database.upsert(
                CATALOG_TABLE,
                [
                    {
                        "index_code": item["index_code"],
                        "index_name": item["index_name"],
                        "publisher": item["publisher"],
                        "category": item["category"],
                        "table_name": daily_table_name(item["index_code"]),
                    }
                    for item in INDICES
                ],
                ("index_code",),
            )
            migrate_shared_index_daily(database)
            comments = database.comments(daily_table_name("000300"))
            with database.connect() as connection:
                daily = connection.execute(
                    """
                    SELECT close, volume, amount FROM index_hs300
                    WHERE trade_date = '2026-12-23'
                    """
                ).fetchone()
                catalog = connection.execute(
                    """
                    SELECT table_name FROM index_catalog
                    WHERE index_code = '000300'
                    """
                ).fetchone()
                legacy = connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'index_daily'"
                ).fetchone()
                schema = connection.execute(
                    "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'index_hs300'"
                ).fetchone()["sql"]
                catalog_columns = [
                    row[1]
                    for row in connection.execute("PRAGMA table_info(index_catalog)")
                ]
        self.assertEqual(3929.45, daily["close"])
        self.assertEqual(14492767400, daily["volume"])
        self.assertEqual(3660.23, daily["amount"])
        self.assertEqual("index_hs300", catalog["table_name"])
        self.assertIsNone(legacy)
        self.assertNotIn("volume_unit", catalog_columns)
        self.assertEqual(
            "成交量，单位股，按官方公布口径原样保存；腾讯补齐行为空",
            comments["volume"],
        )
        self.assertIn(
            "-- 成交金额，单位亿元，按官方公布口径原样保存；缺失或腾讯补齐行为空",
            schema,
        )

    def test_index_code_named_tables_rename_to_pinyin(self):
        from market_close_agent.ingest.indices import (
            INDICES,
            daily_columns,
            migrate_code_named_index_tables,
        )

        hs300 = next(item for item in INDICES if item["index_code"] == "000300")
        with TemporaryDirectory() as directory:
            database = ExchangeDatabase(Path(directory) / "exchange.sqlite3")
            database.ensure_table("index_000300", daily_columns(hs300))
            database.upsert(
                "index_000300",
                [
                    {
                        "trade_date": "2026-12-23",
                        "open": None,
                        "high": None,
                        "low": None,
                        "close": 3929.45,
                        "change_pct": None,
                        "volume": 14492767400,
                        "amount": 3660.23,
                        "sample_count": None,
                        "pe_ttm": None,
                    }
                ],
                ("trade_date",),
            )
            migrate_code_named_index_tables(database)
            comments = database.comments("index_hs300")
            with database.connect() as connection:
                daily = connection.execute(
                    """
                    SELECT close, volume, amount FROM index_hs300
                    WHERE trade_date = '2026-12-23'
                    """
                ).fetchone()
                old = connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'index_000300'"
                ).fetchone()
        self.assertEqual(3929.45, daily["close"])
        self.assertEqual(14492767400, daily["volume"])
        self.assertEqual(3660.23, daily["amount"])
        self.assertIsNone(old)
        self.assertEqual(
            "成交量，单位股，按官方公布口径原样保存；腾讯补齐行为空",
            comments["volume"],
        )

    def test_index_uppercase_tables_rename_to_lowercase_pinyin(self):
        from market_close_agent.ingest.indices import (
            INDICES,
            daily_columns,
            migrate_code_named_index_tables,
        )

        hsi = next(item for item in INDICES if item["index_code"] == "HSI")
        with TemporaryDirectory() as directory:
            database = ExchangeDatabase(Path(directory) / "exchange.sqlite3")
            database.ensure_table("index_HSI", daily_columns(hsi))
            database.upsert(
                "index_HSI",
                [
                    {
                        "trade_date": "2026-12-23",
                        "open": None,
                        "high": None,
                        "low": None,
                        "close": 22593.49,
                        "change_pct": None,
                        "volume": 100,
                        "amount": 200,
                        "sample_count": None,
                        "pe_ttm": None,
                    }
                ],
                ("trade_date",),
            )
            migrate_code_named_index_tables(database)
            with database.connect() as connection:
                stored = connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'index_hsi'"
                ).fetchone()["name"]
                daily = connection.execute(
                    "SELECT close FROM index_hsi WHERE trade_date = '2026-12-23'"
                ).fetchone()
        self.assertEqual("index_hsi", stored)
        self.assertEqual(22593.49, daily["close"])

    def test_parse_westmetall_cash_keeps_usd_per_tonne(self):
        html = (
            "<table><tr><th>date</th><th>LME Copper Cash-Settlement</th></tr>"
            "<tr><td>22. December 2026</td><td>11,858.00</td></tr>"
            "<tr><td>21. December 2026</td><td>11,800.50</td></tr>"
            "</table>"
        )
        rows = parse_westmetall_cash(
            html, "LME_CU_CASH", "美元/吨", date(2026, 12, 21), date(2026, 12, 22)
        )
        self.assertEqual(
            [
                {
                    "series_code": "LME_CU_CASH",
                    "trade_date": "2026-12-21",
                    "open": None,
                    "high": None,
                    "low": None,
                    "close": 11800.50,
                    "price_unit": "美元/吨",
                },
                {
                    "series_code": "LME_CU_CASH",
                    "trade_date": "2026-12-22",
                    "open": None,
                    "high": None,
                    "low": None,
                    "close": 11858.00,
                    "price_unit": "美元/吨",
                },
            ],
            rows,
        )

    def test_parse_sina_history_keeps_published_unit(self):
        text = (
            'var _market_close=([{"date":"2026-12-22","open":"87.1","high":"88.0",'
            '"low":"86.9","close":"87.5"},{"date":"2026-12-23","open":"91.3",'
            '"high":"91.44","low":"88.11","close":"88.14"}]);'
        )
        rows = parse_sina_history(
            text, "BRENT", "美元/桶", date(2026, 12, 22), date(2026, 12, 23)
        )
        self.assertEqual("美元/桶", rows[0]["price_unit"])
        self.assertEqual(87.5, rows[0]["close"])
        self.assertEqual(88.14, rows[1]["close"])
        self.assertEqual(91.3, rows[1]["open"])

    def test_ingest_commodities_creates_commented_tables_with_units(self):
        transport = Mock()

        def respond(source, url, params, _headers=None):
            result = Mock()
            if source == "westmetall":
                year = params["year"]
                result.text = (
                    "<table><tr><th>date</th><th>LME Copper Cash-Settlement</th></tr>"
                    f"<tr><td>23. December {year}</td><td>11,858.00</td></tr>"
                    "</table>"
                )
                return result
            close = {"OIL": "88.14"}[params["symbol"]]
            result.text = (
                'var _market_close=([{"date":"2026-12-23","open":"1","high":"2",'
                f'"low":"0.5","close":"{close}"}}]);'
            )
            return result

        transport.get.side_effect = respond
        with TemporaryDirectory() as directory:
            database = ExchangeDatabase(Path(directory) / "exchange.sqlite3")
            database.ensure_table(
                COMMODITY_CATALOG_TABLE,
                (
                    ("series_code", "TEXT NOT NULL PRIMARY KEY", "品种代码"),
                    ("series_name", "TEXT NOT NULL", "品种名称"),
                    ("category", "TEXT NOT NULL", "品种类别，铜或原油"),
                    ("price_unit", "TEXT NOT NULL", "价格单位"),
                    ("quote_basis", "TEXT NOT NULL", "报价口径，现货结算价或连续合约收盘价"),
                ),
            )
            database.ensure_table(
                COMMODITY_DAILY_TABLE,
                (
                    ("series_code", "TEXT NOT NULL", "品种代码"),
                    ("trade_date", "TEXT NOT NULL", "交易日期"),
                    ("open", "REAL", "开盘价，单位见price_unit；LME铜现货为空"),
                    ("high", "REAL", "最高价，单位见price_unit；LME铜现货为空"),
                    ("low", "REAL", "最低价，单位见price_unit；LME铜现货为空"),
                    ("close", "REAL NOT NULL", "收盘价或结算价，单位见price_unit"),
                    ("price_unit", "TEXT NOT NULL", "价格单位，LME铜为美元/吨，COMEX铜为美分/磅，原油为美元/桶"),
                ),
                ("PRIMARY KEY (series_code, trade_date)",),
            )
            database.upsert(
                COMMODITY_CATALOG_TABLE,
                [
                    {
                        "series_code": "COMEX_HG",
                        "series_name": "COMEX铜连续合约",
                        "category": "铜",
                        "price_unit": "美分/磅",
                        "quote_basis": "连续合约收盘价",
                    }
                ],
                ("series_code",),
            )
            database.upsert(
                COMMODITY_DAILY_TABLE,
                [
                    {
                        "series_code": "COMEX_HG",
                        "trade_date": "2026-12-23",
                        "open": 1,
                        "high": 2,
                        "low": 0.5,
                        "close": 543.25,
                        "price_unit": "美分/磅",
                    }
                ],
                ("series_code", "trade_date"),
            )
            result = ingest_commodities(
                database, transport, date(2026, 12, 23), refresh=True
            )
            comments = database.comments(COMMODITY_DAILY_TABLE)
            catalog_comments = database.comments(COMMODITY_CATALOG_TABLE)
            with database.connect() as connection:
                catalog = {
                    row["series_code"]: (row["price_unit"], row["quote_basis"])
                    for row in connection.execute(
                        f"""
                        SELECT series_code, price_unit, quote_basis
                        FROM {COMMODITY_CATALOG_TABLE}
                        """
                    )
                }
                rows = {
                    row["series_code"]: (row["close"], row["price_unit"])
                    for row in connection.execute(
                        f"""
                        SELECT series_code, close, price_unit
                        FROM {COMMODITY_DAILY_TABLE}
                        WHERE trade_date = '2026-12-23'
                        """
                    )
                }
                counts = {
                    row["series_code"]: row["n"]
                    for row in connection.execute(
                        f"""
                        SELECT series_code, COUNT(*) AS n
                        FROM {COMMODITY_DAILY_TABLE}
                        GROUP BY series_code
                        """
                    )
                }
                schema = connection.execute(
                    "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?",
                    (COMMODITY_DAILY_TABLE,),
                ).fetchone()["sql"]
        self.assertEqual(20, result["rows"])
        self.assertEqual(19, counts["LME_CU_CASH"])
        self.assertEqual(1, counts["BRENT"])
        self.assertEqual({"LME_CU_CASH", "BRENT"}, set(catalog))
        self.assertEqual({"LME_CU_CASH", "BRENT"}, set(counts))
        self.assertEqual(("美元/吨", "现货结算价"), catalog["LME_CU_CASH"])
        self.assertEqual(("美元/桶", "连续合约收盘价"), catalog["BRENT"])
        self.assertEqual((11858.0, "美元/吨"), rows["LME_CU_CASH"])
        self.assertEqual((88.14, "美元/桶"), rows["BRENT"])
        self.assertEqual(
            "价格单位，LME铜为美元/吨，布伦特原油为美元/桶",
            comments["price_unit"],
        )
        self.assertEqual("价格单位", catalog_comments["price_unit"])
        self.assertIn("-- 价格单位，LME铜为美元/吨，布伦特原油为美元/桶", schema)

    def test_parse_a_share_market_sources(self):
        shanghai = parse_sse_new(
            {
                "result": [
                    {
                        "PRODUCT_CODE": "01",
                        "TRADE_DATE": "20261223",
                        "TRADE_AMT": "3992.03",
                        "NEGO_VALUE": "478975.38",
                        "TOTAL_VALUE": "498115.21",
                        "LIST_NUM": "1700",
                    },
                    {
                        "PRODUCT_CODE": "03",
                        "TRADE_DATE": "20261223",
                        "TRADE_AMT": "1926.75",
                        "NEGO_VALUE": "86966.97",
                        "TOTAL_VALUE": "127770.15",
                    },
                ]
            },
            date(2026, 12, 23),
        )
        history = parse_sse_history(
            {
                "result": [
                    {
                        "PRODUCT_TYPE": "1",
                        "CAL_DATE": "2010-03-31 00:00:00.0",
                        "TX_AMOUNT_FULL": "1224.55748342",
                        "NEGOTIABLE_VALUE_FULL": "117164.9950776043",
                        "MKT_VALUE_FULL": "178701.6426419238",
                    }
                ]
            },
            date(2010, 3, 31),
        )
        shenzhen = parse_szse(
            [
                {
                    "data": [
                        {
                            "lbmc": "&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;主板A股",
                            "cjje": "3,936.40",
                            "ltsz": "190,391.38",
                        },
                        {
                            "lbmc": "&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;创业板A股",
                            "cjje": "3,267.16",
                            "ltsz": "110,263.29",
                        },
                        {
                            "lbmc": "&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;主板B股",
                            "cjje": "0.25",
                            "ltsz": "326.05",
                        },
                    ]
                }
            ],
            date(2026, 12, 23),
        )
        beijing = parse_bse(
            'null([{"xxzrlx":"B","rq":"20261223","hqcjje":8119505523.65,"hqcjsl":502197687,'
            '"gpgsjs":360,"xxzgb":49268506537,"xxfxsgb":29778413945},'
            '{"xxzrlx":"2","rq":"20261223","ltsz":383823384790.25,"zsz":686070128389.61,'
            '"gpgsjs":360,"xxzgb":49268506537,"xxfxsgb":29778413945}])',
            date(2026, 12, 23),
        )
        eastmoney = parse_eastmoney_row(
            {
                "TRADE_MARKET_CODE": "000001",
                "TRADE_DATE": "2026-12-23 00:00:00",
                "LISTING_ORG_NUM": 1703,
                "TOTAL_SHARES": 486301300,
                "FREE_SHARES": 465085400,
                "TOTAL_MARKET_CAP": 4981152100,
                "FREE_MARKET_CAP": 4789753800,
                "PE_TTM_AVG": 13.35,
                "CLOSE_PRICE": 3578.6268,
                "CHANGE_RATE": -0.68,
            },
            date(2026, 12, 23),
        )
        filled = stored_row(
            {
                "trade_date": "2026-12-23",
                **shanghai,
                **shenzhen,
                **beijing,
            },
            date(2026, 12, 23),
        )
        self.assertEqual(56594235000000.0, shanghai["shanghai_float_cap"])
        self.assertEqual(591878000000.0, shanghai["shanghai_amount"])
        self.assertEqual(11716499507760.43, history["shanghai_float_cap"])
        self.assertEqual(30065467000000.0, shenzhen["shenzhen_float_cap"])
        self.assertEqual(720356000000.0, shenzhen["shenzhen_amount"])
        self.assertEqual(383823384790.25, beijing["beijing_float_cap"])
        self.assertEqual(47897538000000.0, eastmoney["shanghai_float_cap"])
        self.assertEqual(56594235000000.0, filled["shanghai_float_cap"])
        self.assertEqual(30065467000000.0, filled["shenzhen_float_cap"])
        self.assertEqual(591878000000.0, filled["shanghai_amount"])
        self.assertEqual(720356000000.0, filled["shenzhen_amount"])
        self.assertEqual(87043525384790.25, filled["total_float_cap"])

    def test_ingest_a_share_market_creates_commented_table(self):
        transport = Mock()

        def respond(source, url, params, _headers=None):
            result = Mock()
            if source == "eastmoney":
                code = "000001"
                if "000688" in params.get("filter", ""):
                    code = "000688"
                elif "899050" in params.get("filter", ""):
                    code = "899050"
                caps = {
                    "000001": 8.0,
                    "000688": 2.0,
                    "899050": 1.0,
                }
                float_cap = caps[code]
                result.json.return_value = {
                    "success": True,
                    "result": {
                        "pages": 1,
                        "data": [
                            {
                                "TRADE_MARKET_CODE": code,
                                "TRADE_DATE": f"{day} 00:00:00",
                                "LISTING_ORG_NUM": 10,
                                "TOTAL_SHARES": 100,
                                "FREE_SHARES": 80,
                                "FREE_MARKET_CAP": float_cap * 10000,
                                "PE_TTM_AVG": 12.5,
                                "CLOSE_PRICE": 3000,
                                "CHANGE_RATE": 0.1,
                            }
                            for day in ("2026-12-22", "2026-12-23")
                        ],
                    },
                }
                return result
            day = params.get("SEARCH_DATE") or params.get("txtQueryDate") or "2026-12-23"
            compact_day = day.replace("-", "")
            if source == "sse":
                result.json.return_value = {
                    "result": [
                        {
                            "PRODUCT_CODE": "01",
                            "TRADE_DATE": compact_day,
                            "TRADE_AMT": "10.00",
                            "NEGO_VALUE": "8.00",
                            "TOTAL_VALUE": "10.00",
                        },
                        {
                            "PRODUCT_CODE": "03",
                            "TRADE_DATE": compact_day,
                            "TRADE_AMT": "2.50",
                            "NEGO_VALUE": "2.00",
                            "TOTAL_VALUE": "2.50",
                        },
                    ]
                }
                return result
            if source == "szse":
                result.json.return_value = [
                    {
                        "data": [
                            {
                                "lbmc": "主板A股",
                                "cjje": "5.00",
                                "ltsz": "5.00",
                            },
                            {
                                "lbmc": "创业板A股",
                                "cjje": "2.50",
                                "ltsz": "2.50",
                            },
                            {
                                "lbmc": "主板B股",
                                "cjje": "0.50",
                                "ltsz": "0.50",
                            },
                        ]
                    }
                ]
                return result
            result.text = (
                f'null([{{"xxzrlx":"B","rq":"{params["HQJSRQ"]}","hqcjje":100000000}},'
                f'{{"xxzrlx":"2","rq":"{params["HQJSRQ"]}","ltsz":100000000,"zsz":120000000}}])'
            )
            return result

        transport.get.side_effect = respond
        with TemporaryDirectory() as directory:
            database = ExchangeDatabase(Path(directory) / "exchange.sqlite3")
            with patch(
                "market_close_agent.ingest.a_share_market.fetch_trade_dates",
                return_value=[date(2026, 12, 22), date(2026, 12, 23)],
            ):
                result = ingest_a_share_market(
                    database, transport, date(2026, 12, 23), refresh=True
                )
            comments = database.comments(MARKET_TABLE)
            with database.connect() as connection:
                rows = connection.execute(
                    f"""
                    SELECT trade_date, shanghai_amount, shenzhen_amount,
                           beijing_amount, total_amount, shanghai_float_cap,
                           shenzhen_float_cap, beijing_float_cap, total_float_cap
                    FROM {MARKET_TABLE}
                    ORDER BY trade_date
                    """
                ).fetchall()
                columns = [
                    row[1] for row in connection.execute(f"PRAGMA table_info({MARKET_TABLE})")
                ]
                schema = connection.execute(
                    "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?",
                    (MARKET_TABLE,),
                ).fetchone()["sql"]
        self.assertEqual(2, result["rows"])
        self.assertEqual("2026-12-22", rows[0]["trade_date"])
        self.assertEqual(1_250_000_000.0, rows[0]["shanghai_amount"])
        self.assertEqual(750_000_000.0, rows[0]["shenzhen_amount"])
        self.assertEqual(100_000_000.0, rows[0]["beijing_amount"])
        self.assertEqual(2_100_000_000.0, rows[0]["total_amount"])
        self.assertEqual(1_000_000_000.0, rows[0]["shanghai_float_cap"])
        self.assertEqual(750_000_000.0, rows[0]["shenzhen_float_cap"])
        self.assertEqual(100_000_000.0, rows[0]["beijing_float_cap"])
        self.assertEqual(1_850_000_000.0, rows[0]["total_float_cap"])
        self.assertEqual([name for name, _declaration, _comment in MARKET_COLUMNS], columns)
        self.assertEqual("沪深京A股成交金额合计，单位元", comments["total_amount"])
        self.assertEqual("沪深京A股流通市值合计，单位元", comments["total_float_cap"])
        self.assertIn("-- 沪深京A股流通市值合计，单位元", schema)

    def test_parse_cn_macro_history_keeps_monthly_yoy(self):
        cpi = parse_cpi_history(
            {
                "result": {
                    "data": [
                        {
                            "REPORT_DATE": "2026-11-01 00:00:00",
                            "NATIONAL_BASE": 100.6,
                            "NATIONAL_SAME": 0.6,
                            "NATIONAL_SEQUENTIAL": -0.2,
                            "NATIONAL_ACCUMULATE": 100.9,
                        },
                        {
                            "REPORT_DATE": "2026-12-01 00:00:00",
                            "NATIONAL_BASE": 100.8,
                            "NATIONAL_SAME": 0.8,
                            "NATIONAL_SEQUENTIAL": 0.1,
                            "NATIONAL_ACCUMULATE": 100.9,
                        },
                    ]
                }
            },
            date(2026, 11, 30),
        )
        ppi = parse_ppi_history(
            {
                "result": {
                    "data": [
                        {
                            "REPORT_DATE": "2026-11-01 00:00:00",
                            "BASE": 105.3,
                            "BASE_SAME": 5.3,
                            "BASE_ACCUMULATE": 102.9,
                        }
                    ]
                }
            },
            date(2026, 12, 24),
        )
        money = parse_money_history(
            {
                "result": {
                    "data": [
                        {
                            "REPORT_DATE": "2026-11-01 00:00:00",
                            "CURRENCY": 1176742.12,
                            "CURRENCY_SAME": 4.2,
                            "CURRENCY_SEQUENTIAL": 0.67,
                            "BASIC_CURRENCY": 3610439.85,
                            "BASIC_CURRENCY_SAME": 7.1,
                            "BASIC_CURRENCY_SEQUENTIAL": 0.55,
                        }
                    ]
                }
            },
            date(2026, 12, 24),
        )
        self.assertEqual(["2026-11-01"], [row["month"] for row in cpi])
        self.assertEqual(0.6, cpi[0]["national_yoy_pct"])
        self.assertEqual(5.3, ppi[0]["yoy_pct"])
        self.assertEqual(4.2, money[0]["m1_yoy_pct"])
        self.assertEqual(7.1, money[0]["m2_yoy_pct"])
        self.assertEqual(3610439.85, money[0]["m2_amount"])

    def test_parse_nbs_and_pboc_official_monthly_tables(self):
        cpi = build_cpi_rows(
            parse_nbs_points(
                {
                    "data": [
                        {
                            "code": "202611MM",
                            "values": [{"value": "100.6"}],
                        },
                        {
                            "code": "202612MM",
                            "values": [{"value": ""}],
                        },
                    ]
                },
                date(2026, 11, 30),
            ),
            {"2026-11-01": 99.8},
            {"2026-11-01": 100.9},
        )
        early = parse_pboc_money_table(
            pd.DataFrame(
                [
                    [None, None, None, None],
                    ["货币供应量", "货币供应量", "货币供应量", "货币供应量"],
                    ["项目 Item", "项目 Item", "项目 Item", "2004.06"],
                    ["货币和准货币（M2）", "货币和准货币（M2）", "货币和准货币（M2）", 238427.49],
                    [None, "货币（M1）", "货币（M1）", 88627.14],
                ]
            )
        )
        money = parse_pboc_money_table(
            pd.DataFrame(
                [
                    ["货币供应量", None, None, None],
                    ["项目 Item", None, None, "2025.11"],
                    ["货币和准货币（M2）", None, None, 3369890.52],
                    [None, "货币（M1）", None, 1128866.64],
                    [
                        "注：中国人民银行自统计2025年1月份数据起，启用新修订的狭义货币（M1）统计口径。按可比口径回溯后，2024年各月末M1可比余额和增速分别为：",
                        None,
                        None,
                        None,
                    ],
                    [None, None, None, "2024.11"],
                    [None, None, "余额（亿元）", 1076379.0],
                    [None, None, "同比增速", -0.037],
                ]
            )
        )
        restated = build_money_rows(
            {
                "2024-11-01": {
                    "m1_amount": money["2024-11-01"]["m1_amount"],
                    "m1_yoy_pct": money["2024-11-01"]["m1_yoy_pct"],
                    "m2_amount": 3119587.27,
                },
                "2023-11-01": {"m1_amount": 675903.41, "m2_amount": 2912014.22},
                "2024-10-01": {"m1_amount": 1054884.0, "m2_amount": 3097099.0},
            },
            date(2024, 11, 30),
        )
        self.assertEqual(["2026-11-01"], [row["month"] for row in cpi])
        self.assertEqual(0.6, cpi[0]["national_yoy_pct"])
        self.assertEqual(-0.2, cpi[0]["national_mom_pct"])
        self.assertEqual(238427.49, early["2004-06-01"]["m2_amount"])
        self.assertEqual(88627.14, early["2004-06-01"]["m1_amount"])
        survey = parse_pboc_money_table(
            pd.DataFrame(
                [
                    ["货币概览 单位：亿元", "货币概览 单位：亿元", "货币概览 单位：亿元"],
                    ["项目", "2000.01", "2000.02"],
                    ["货币和准货币", 118907.80, 119353.60],
                    ["货币 （狭义货币M1）", 46570.1, 44679.2],
                ]
            )
        )
        self.assertEqual(118907.80, survey["2000-01-01"]["m2_amount"])
        self.assertEqual(46570.1, survey["2000-01-01"]["m1_amount"])
        self.assertEqual(
            [
                "https://www.pbc.gov.cn/files/2004S14.htm",
                "https://www.pbc.gov.cn/files/2004S3.htm",
            ],
            money_file_links(
                '<a href="/files/2004S3.htm" title="货币概览">货币概览</a>'
                '<a href="/files/2004S14.htm" title="货币供应量">货币供应量</a>',
                "https://www.pbc.gov.cn/year/2004.html",
            ),
        )
        self.assertEqual(1076379.0, money["2024-11-01"]["m1_amount"])
        self.assertEqual(-3.7, money["2024-11-01"]["m1_yoy_pct"])
        self.assertEqual("2024-11-01", restated[0]["month"])
        self.assertEqual(-3.7, restated[0]["m1_yoy_pct"])

    def test_parse_pboc_report_money_reads_published_balances(self):
        month, item = parse_pboc_report_money(
            "2010年1月金融统计数据报告",
            """
            <p>1月末，广义货币供应量(M2)余额为62.51万亿元,同比增长25.98%；
            狭义货币供应量(M1)余额为22.96万亿元,同比增长38.96%。</p>
            """,
        )
        self.assertEqual(date(2010, 1, 1), month)
        self.assertEqual(229600.0, item["m1_amount"])
        self.assertEqual(38.96, item["m1_yoy_pct"])
        self.assertEqual(625100.0, item["m2_amount"])
        self.assertEqual(25.98, item["m2_yoy_pct"])
        month, item = parse_pboc_report_money(
            "2007年1月份金融运行健康平稳",
            """
            <p>1月末,广义货币M2余额35.2万亿元，同比增长15.9%。
            狭义货币M1余额12.9万亿元，同比增长20.2%。</p>
            """,
        )
        self.assertEqual(date(2007, 1, 1), month)
        self.assertEqual(129000.0, item["m1_amount"])
        self.assertEqual(20.2, item["m1_yoy_pct"])
        month, item = parse_pboc_report_money(
            "2012年一季度金融统计数据报告",
            """
            <p>3月末，广义货币(M2)余额89.56万亿元,同比增长13.4%；
            狭义货币(M1)余额27.80万亿元,同比增长4.4%。</p>
            """,
        )
        self.assertEqual(date(2012, 3, 1), month)
        self.assertEqual(278000.0, item["m1_amount"])
        self.assertEqual(4.4, item["m1_yoy_pct"])
        balances = {
            "2011-10-01": {"m1_amount": 276552.67, "m2_amount": 816829.25},
            "2024-01-01": {
                "m1_amount": 1120120.0,
                "m1_yoy_pct": 3.3,
                "m2_amount": 2976250.2,
            },
        }
        overlay_published_yoy(
            balances,
            {
                "2011-10-01": {"m1_yoy_pct": 8.4, "m2_yoy_pct": 12.9},
                "2024-01-01": {"m1_yoy_pct": 5.9, "m2_yoy_pct": 8.7},
            },
        )
        self.assertEqual(8.4, balances["2011-10-01"]["m1_yoy_pct"])
        self.assertEqual(12.9, balances["2011-10-01"]["m2_yoy_pct"])
        self.assertEqual(3.3, balances["2024-01-01"]["m1_yoy_pct"])
        self.assertEqual(8.7, balances["2024-01-01"]["m2_yoy_pct"])
        month, item = parse_pboc_report_money(
            "2004年7月金融运行健康平稳 人民币汇率保持稳定",
            """
            <p>7月末广义货币M2余额为23.8万亿元，同比增长15.3%；
            狭义货币M1余额为8.8万亿元，增长15%。</p>
            """,
        )
        self.assertEqual(date(2004, 7, 1), month)
        self.assertEqual(88000.0, item["m1_amount"])
        self.assertEqual(15.0, item["m1_yoy_pct"])
        self.assertEqual(238000.0, item["m2_amount"])
        self.assertEqual(15.3, item["m2_yoy_pct"])
        month, item = parse_pboc_report_money(
            "8月份金融运行健康平稳",
            """
            <td>2004-09-13 16:50:00</td>
            <p>8月末广义货币M2余额为23.97万亿元，同比增长13.6%；
            狭义货币M1余额为8.91万亿元，增长15.1%。</p>
            """,
        )
        self.assertEqual(date(2004, 8, 1), month)
        self.assertEqual(89100.0, item["m1_amount"])
        self.assertEqual(15.1, item["m1_yoy_pct"])
        self.assertEqual(239700.0, item["m2_amount"])
        self.assertEqual(13.6, item["m2_yoy_pct"])

    def test_parse_sina_money_history_keeps_money_supply_balances(self):
        rows = parse_sina_money_history(
            pd.DataFrame(
                [
                    {
                        "统计时间": "2004.7",
                        "货币(狭义货币M1)": 87982.23,
                        "货币(狭义货币M1)同比增长": 15.53,
                        "货币和准货币（广义货币M2）": 238126.97,
                        "货币和准货币（广义货币M2）同比增长": 15.49,
                    },
                    {
                        "统计时间": "2003.7",
                        "货币(狭义货币M1)": 76152.77,
                        "货币(狭义货币M1)同比增长": 20.0,
                        "货币和准货币（广义货币M2）": 206193.07,
                        "货币和准货币（广义货币M2）同比增长": 20.7,
                    },
                    {
                        "统计时间": "2026.12",
                        "货币(狭义货币M1)": 1.0,
                        "货币(狭义货币M1)同比增长": 1.0,
                        "货币和准货币（广义货币M2）": 1.0,
                        "货币和准货币（广义货币M2）同比增长": 1.0,
                    },
                ]
            ),
            date(2026, 11, 30),
        )
        self.assertEqual(["2003-07-01", "2004-07-01"], [row["month"] for row in rows])
        self.assertEqual(87982.23, rows[1]["m1_amount"])
        self.assertEqual(238126.97, rows[1]["m2_amount"])
        self.assertEqual(15.53, rows[1]["m1_yoy_pct"])
        self.assertEqual(15.49, rows[1]["m2_yoy_pct"])
        self.assertEqual(206193.07, rows[0]["m2_amount"])

    def test_drop_copied_months_removes_july_copied_from_may(self):
        balances = {
            "2004-05-01": {"m1_amount": 86780.37, "m2_amount": 234842.4},
            "2004-06-01": {"m1_amount": 88627.14, "m2_amount": 238427.49},
            "2004-07-01": {"m1_amount": 86780.37, "m2_amount": 234842.4},
        }
        drop_copied_months(balances)
        self.assertEqual(["2004-05-01", "2004-06-01"], sorted(balances))

    def test_report_listing_urls_follows_column_pagination(self):
        urls = report_listing_urls(
            '<a tagname="/diaochatongjisi/116219/116227/11874-18.html">尾页</a>',
            "https://www.pbc.gov.cn/diaochatongjisi/116219/116227/index.html",
        )
        self.assertEqual(
            "https://www.pbc.gov.cn/diaochatongjisi/116219/116227/11874-2.html",
            urls[1],
        )
        self.assertEqual(
            "https://www.pbc.gov.cn/diaochatongjisi/116219/116227/11874-18.html",
            urls[-1],
        )

    def test_ingest_cn_macro_creates_monthly_tables(self):
        nbs_values = {
            NBS_FALLBACK_SERIES["cpi_yoy"][-1][0]: "100.6",
            NBS_FALLBACK_SERIES["cpi_mom"][-1][0]: "99.8",
            NBS_FALLBACK_SERIES["cpi_accumulate"][-1][0]: "100.9",
            NBS_FALLBACK_SERIES["ppi_yoy"][0][0]: "105.3",
            NBS_FALLBACK_SERIES["ppi_accumulate"][0][0]: "102.9",
        }
        eastmoney = {
            "RPT_ECONOMY_CPI": {
                "result": {
                    "data": [
                        {
                            "REPORT_DATE": "2026-11-01 00:00:00",
                            "NATIONAL_BASE": 100.6,
                            "NATIONAL_SAME": 0.6,
                            "NATIONAL_SEQUENTIAL": -0.2,
                            "NATIONAL_ACCUMULATE": 100.9,
                        }
                    ]
                }
            },
            "RPT_ECONOMY_PPI": {
                "result": {
                    "data": [
                        {
                            "REPORT_DATE": "2026-11-01 00:00:00",
                            "BASE": 105.3,
                            "BASE_SAME": 5.3,
                            "BASE_ACCUMULATE": 102.9,
                        }
                    ]
                }
            },
            "RPT_ECONOMY_CURRENCY_SUPPLY": {
                "result": {
                    "data": [
                        {
                            "REPORT_DATE": "2026-11-01 00:00:00",
                            "CURRENCY": 1176742.12,
                            "CURRENCY_SAME": 4.2,
                            "CURRENCY_SEQUENTIAL": 0.67,
                            "BASIC_CURRENCY": 3610439.85,
                            "BASIC_CURRENCY_SAME": 7.1,
                            "BASIC_CURRENCY_SEQUENTIAL": 0.55,
                        }
                    ]
                }
            },
        }
        pages = {
            "https://www.pbc.gov.cn/diaochatongjisi/116219/116319/index.html": (
                '<a href="/year/2025.html">2025年统计数据</a>'
                '<a href="/year/2026.html">2026年统计数据</a>'
            ),
            "https://www.pbc.gov.cn/diaochatongjisi/116219/116225/index.html": (
                "<html></html>"
            ),
            "https://www.pbc.gov.cn/diaochatongjisi/116219/116227/index.html": (
                "<html></html>"
            ),
            "https://www.pbc.gov.cn/year/2025.html": (
                '<a href="/files/2025.htm" title="货币供应量表">货币供应量表</a>'
            ),
            "https://www.pbc.gov.cn/year/2026.html": (
                '<a href="/overview/2026.html">货币统计概览</a>'
            ),
            "https://www.pbc.gov.cn/overview/2025.html": (
                "货币供应量 <a href='/files/2025.htm'>htm</a>"
            ),
            "https://www.pbc.gov.cn/overview/2026.html": (
                "<tr><td>货币供应量</td><td><a href='/files/2026.htm'>htm</a></td></tr>"
            ),
            "https://www.pbc.gov.cn/files/2025.htm": """
                <table>
                <tr><td>货币供应量</td><td></td><td></td><td></td></tr>
                <tr><td>项目 Item</td><td>2025.10</td><td>2025.11</td><td>2025.12</td></tr>
                <tr><td>货币和准货币（M2）</td><td>3351312.31</td><td>3369890.52</td><td>3402948.06</td></tr>
                <tr><td>货币（M1）</td><td>1119962.73</td><td>1128866.64</td><td>1155146.50</td></tr>
                </table>
            """,
            "https://www.pbc.gov.cn/files/2026.htm": """
                <table>
                <tr><td>货币供应量</td><td></td><td></td></tr>
                <tr><td>项目 Item</td><td>2026.10</td><td>2026.11</td></tr>
                <tr><td>货币和准货币（M2）</td><td>3590000.00</td><td>3610439.85</td></tr>
                <tr><td>货币（M1）</td><td>1168960.00</td><td>1176742.12</td></tr>
                </table>
            """,
        }

        def respond(source, url, params=None, headers=None):
            result = Mock()
            result.headers = {"Content-Type": "text/html"}
            result.text = "<html>challenge</html>"
            result.content = b"<html>challenge</html>"
            if source == "eastmoney_macro":
                result.headers = {"Content-Type": "application/json"}
                result.json.return_value = eastmoney[params["reportName"]]
                return result
            if source == "nbs":
                return result
            html = pages[url]
            result.text = html
            result.content = html.encode()
            return result

        def post(_source, _url, payload, _headers=None):
            result = Mock()
            result.headers = {"Content-Type": "application/json"}
            result.text = '{"data":[]}'
            cid = payload["cid"]
            value = nbs_values.get(cid, "")
            result.json.return_value = {
                "data": [
                    {
                        "code": "202611MM",
                        "values": [{"value": value}],
                    }
                ]
            }
            return result

        transport = Mock()
        transport.get.side_effect = respond
        transport.post.side_effect = post
        transport.call.return_value = pd.DataFrame(
            columns=[
                "统计时间",
                "货币(狭义货币M1)",
                "货币(狭义货币M1)同比增长",
                "货币和准货币（广义货币M2）",
                "货币和准货币（广义货币M2）同比增长",
            ]
        )
        with TemporaryDirectory() as directory:
            database = ExchangeDatabase(Path(directory) / "exchange.sqlite3")
            result = ingest_cn_macro(
                database, transport, date(2026, 12, 24), refresh=True
            )
            comments = database.comments(CPI_TABLE)
            with database.connect() as connection:
                cpi = connection.execute(
                    f"SELECT month, national_yoy_pct FROM {CPI_TABLE}"
                ).fetchone()
                ppi = connection.execute(
                    f"SELECT yoy_pct FROM {PPI_TABLE}"
                ).fetchone()
                money = connection.execute(
                    f"""
                    SELECT month, m1_yoy_pct, m2_yoy_pct, m2_amount
                    FROM {MONEY_TABLE}
                    WHERE month = '2026-11-01'
                    """
                ).fetchone()
                schema = connection.execute(
                    "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?",
                    (MONEY_TABLE,),
                ).fetchone()["sql"]
        self.assertEqual(4, result["rows"])
        self.assertEqual("2026-11-01", result["end"])
        self.assertEqual("2026-11-01", money["month"])
        self.assertEqual("2026-11-01", cpi["month"])
        self.assertEqual(0.6, cpi["national_yoy_pct"])
        self.assertEqual(5.3, ppi["yoy_pct"])
        self.assertEqual(4.2, money["m1_yoy_pct"])
        self.assertEqual(7.1, money["m2_yoy_pct"])
        self.assertEqual(3610439.85, money["m2_amount"])
        self.assertEqual("全国居民消费价格同比涨跌幅，单位%", comments["national_yoy_pct"])
        self.assertIn("-- 广义货币M2余额，单位亿元", schema)

    def test_a_share_market_schema_keeps_amount_and_float_cap(self):
        with TemporaryDirectory() as directory:
            database = ExchangeDatabase(Path(directory) / "exchange.sqlite3")
            database.ensure_table(MARKET_TABLE, MARKET_COLUMNS)
            comments = database.comments(MARKET_TABLE)
            with database.connect() as connection:
                columns = [
                    item[1]
                    for item in connection.execute(f"PRAGMA table_info({MARKET_TABLE})")
                ]
        self.assertIn("total_amount", columns)
        self.assertIn("total_float_cap", columns)
        self.assertEqual(
            [
                "trade_date",
                "shanghai_amount",
                "shenzhen_amount",
                "beijing_amount",
                "total_amount",
                "shanghai_float_cap",
                "shenzhen_float_cap",
                "beijing_float_cap",
                "total_float_cap",
            ],
            columns,
        )
        self.assertNotIn("sse_main_pe", comments)

    def test_ingest_a_share_market_retries_transient_day_failure(self):
        transport = Mock()
        attempts = {"szse": 0}

        def respond(source, url, params, _headers=None):
            result = Mock()
            if source == "eastmoney":
                result.json.return_value = {
                    "success": True,
                    "result": {"pages": 1, "data": []},
                }
                return result
            day = params.get("SEARCH_DATE") or params.get("txtQueryDate") or "2026-12-23"
            compact_day = day.replace("-", "")
            if source == "sse":
                result.json.return_value = {
                    "result": [
                        {
                            "PRODUCT_CODE": "01",
                            "TRADE_DATE": compact_day,
                            "TRADE_AMT": "10.00",
                            "NEGO_VALUE": "8.00",
                            "TOTAL_VALUE": "10.00",
                        },
                        {
                            "PRODUCT_CODE": "03",
                            "TRADE_DATE": compact_day,
                            "TRADE_AMT": "2.50",
                            "NEGO_VALUE": "2.00",
                            "TOTAL_VALUE": "2.50",
                        },
                    ]
                }
                return result
            if source == "szse":
                attempts["szse"] += 1
                if attempts["szse"] == 1:
                    raise DataUnavailable("szse: SSLError")
                result.json.return_value = [
                    {
                        "data": [
                            {
                                "lbmc": "主板A股",
                                "cjje": "5.00",
                                "ltsz": "5.00",
                            },
                            {
                                "lbmc": "创业板A股",
                                "cjje": "2.50",
                                "ltsz": "2.50",
                            },
                            {
                                "lbmc": "主板B股",
                                "cjje": "0.50",
                                "ltsz": "0.50",
                            },
                        ]
                    }
                ]
                return result
            result.text = (
                f'null([{{"xxzrlx":"B","rq":"{params["HQJSRQ"]}","hqcjje":100000000}},'
                f'{{"xxzrlx":"2","rq":"{params["HQJSRQ"]}","ltsz":100000000,"zsz":120000000}}])'
            )
            return result

        transport.get.side_effect = respond
        with TemporaryDirectory() as directory:
            database = ExchangeDatabase(Path(directory) / "exchange.sqlite3")
            with (
                patch(
                    "market_close_agent.ingest.a_share_market.fetch_trade_dates",
                    return_value=[date(2026, 12, 23)],
                ),
                patch("market_close_agent.ingest.a_share_market.time.sleep"),
            ):
                result = ingest_a_share_market(
                    database, transport, date(2026, 12, 23), refresh=True
                )
        self.assertEqual(1, result["rows"])
        self.assertEqual(2, attempts["szse"])

    def test_fetch_sse_history_timeout_skips_new_overview_api(self):
        transport = Mock()
        transport.get.side_effect = DataUnavailable(
            "sse: HTTPSConnectionPool(host='query.sse.com.cn', port=443): "
            "Read timed out. (read timeout=8)"
        )
        with self.assertRaises(DataUnavailable):
            fetch_sse(transport, date(2012, 4, 26))
        sql_ids = [call.args[2]["sqlId"] for call in transport.get.call_args_list]
        self.assertEqual(["COMMON_SSE_SJ_GPSJ_CJGK_DAYCJGK_C"], sql_ids)

    def test_ingest_a_share_market_fills_history_gap(self):
        transport = Mock()

        def respond(source, url, params, _headers=None):
            result = Mock()
            if source == "eastmoney":
                result.json.return_value = {
                    "success": True,
                    "result": {"pages": 1, "data": []},
                }
                return result
            day = params.get("SEARCH_DATE") or params.get("txtQueryDate") or params.get("searchDate")
            compact_day = day.replace("-", "")
            if source == "sse":
                result.json.return_value = {
                    "result": [
                        {
                            "PRODUCT_TYPE": "1",
                            "CAL_DATE": f"{day} 00:00:00.0",
                            "TX_AMOUNT_FULL": "10.00",
                            "NEGOTIABLE_VALUE_FULL": "8.00",
                        }
                    ]
                }
                return result
            result.json.return_value = [
                {
                    "data": [
                        {"lbmc": "主板A股", "cjje": "5.00", "ltsz": "5.00"},
                        {"lbmc": "创业板", "cjje": "2.50", "ltsz": "2.50"},
                    ]
                }
            ]
            return result

        transport.get.side_effect = respond
        with TemporaryDirectory() as directory:
            database = ExchangeDatabase(Path(directory) / "exchange.sqlite3")
            database.ensure_table(MARKET_TABLE, MARKET_COLUMNS)
            complete = {
                "trade_date": "2010-05-27",
                "shanghai_amount": 1.0,
                "shenzhen_amount": 1.0,
                "beijing_amount": None,
                "total_amount": 2.0,
                "shanghai_float_cap": 1.0,
                "shenzhen_float_cap": 1.0,
                "beijing_float_cap": None,
                "total_float_cap": 2.0,
            }
            later = dict(complete)
            later["trade_date"] = "2010-11-16"
            database.upsert(MARKET_TABLE, [complete, later], ("trade_date",))
            database.ensure_table(
                "a_share_turnover_daily",
                (
                    ("trade_date", "TEXT NOT NULL PRIMARY KEY", "交易日期"),
                    ("shanghai_amount", "REAL NOT NULL", "上海A股成交金额，单位元"),
                    ("shenzhen_amount", "REAL NOT NULL", "深圳A股成交金额，单位元"),
                    ("beijing_amount", "REAL", "北京A股成交金额，单位元"),
                    ("total_amount", "REAL NOT NULL", "合计成交金额，单位元"),
                ),
            )
            database.ensure_table(
                "a_share_float_cap_daily",
                (
                    ("trade_date", "TEXT NOT NULL PRIMARY KEY", "交易日期"),
                    ("shanghai_float_cap", "REAL NOT NULL", "上海A股流通市值，单位元"),
                    ("shenzhen_float_cap", "REAL NOT NULL", "深圳A股流通市值，单位元"),
                    ("beijing_float_cap", "REAL", "北京A股流通市值，单位元"),
                    ("total_float_cap", "REAL NOT NULL", "合计流通市值，单位元"),
                ),
            )
            gap_amount = {
                "trade_date": "2010-05-28",
                "shanghai_amount": 3.0,
                "shenzhen_amount": 4.0,
                "beijing_amount": None,
                "total_amount": 7.0,
            }
            gap_cap = {
                "trade_date": "2010-05-28",
                "shanghai_float_cap": 30.0,
                "shenzhen_float_cap": 40.0,
                "beijing_float_cap": None,
                "total_float_cap": 70.0,
            }
            database.upsert("a_share_turnover_daily", [gap_amount], ("trade_date",))
            database.upsert("a_share_float_cap_daily", [gap_cap], ("trade_date",))
            with patch(
                "market_close_agent.ingest.a_share_market.fetch_trade_dates",
                return_value=[
                    date(2010, 5, 27),
                    date(2010, 5, 28),
                    date(2010, 11, 16),
                ],
            ):
                result = ingest_a_share_market(
                    database, transport, date(2010, 11, 16), refresh=False
                )
            with database.connect() as connection:
                rows = connection.execute(
                    f"""
                    SELECT trade_date, shanghai_amount, shenzhen_float_cap
                    FROM {MARKET_TABLE}
                    ORDER BY trade_date
                    """
                ).fetchall()
        self.assertEqual(
            ["2010-05-27", "2010-05-28", "2010-11-16"],
            [row["trade_date"] for row in rows],
        )
        self.assertEqual(3.0, rows[1]["shanghai_amount"])
        self.assertEqual(40.0, rows[1]["shenzhen_float_cap"])
        self.assertEqual(3, result["rows"])
