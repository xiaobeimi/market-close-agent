import sqlite3
import unittest
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from market_close_agent.cli import main
from market_close_agent.ingest.a_share_market import (
    COLUMNS as MARKET_COLUMNS,
    TABLE as MARKET_TABLE,
    ingest_a_share_market,
)
from market_close_agent.ingest.catchup import LOOKBACK_DAYS, catch_up_recent
from market_close_agent.ingest.database import ExchangeDatabase
from market_close_agent.ingest.index_pe_ttm_self import SELF_SOURCE, TABLE
from market_close_agent.ingest.indices import INDICES
from market_close_agent.models import DataUnavailable


END = date(2026, 12, 24)
WINDOW_START = END - timedelta(days=LOOKBACK_DAYS)


def weekdays(start: date, end: date) -> list[date]:
    days = []
    day = start
    while day <= end:
        if day.weekday() < 5:
            days.append(day)
        day += timedelta(days=1)
    return days


def seed_simple(connection: sqlite3.Connection, table: str, days: list[date]) -> None:
    connection.execute(
        f"CREATE TABLE IF NOT EXISTS {table} (trade_date TEXT NOT NULL PRIMARY KEY)"
    )
    connection.executemany(
        f"INSERT OR REPLACE INTO {table} (trade_date) VALUES (?)",
        [(day.isoformat(),) for day in days],
    )


def seed_series(
    connection: sqlite3.Connection,
    table: str,
    key: str,
    codes: tuple[str, ...],
    days: list[date],
) -> None:
    connection.execute(
        f"CREATE TABLE IF NOT EXISTS {table} ("
        f"{key} TEXT NOT NULL, trade_date TEXT NOT NULL, "
        f"PRIMARY KEY ({key}, trade_date))"
    )
    connection.executemany(
        f"INSERT OR REPLACE INTO {table} ({key}, trade_date) VALUES (?, ?)",
        [(code, day.isoformat()) for code in codes for day in days],
    )


def seed_warehouse(path: Path, last: date, first: date | None = None) -> None:
    start = first or (last - timedelta(days=LOOKBACK_DAYS))
    days = weekdays(start, last)
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as connection:
        for item in INDICES:
            seed_simple(connection, item["table_name"], days)
        seed_simple(connection, "market_calendar", days)
        seed_simple(connection, MARKET_TABLE, days)
        seed_simple(connection, "sse_margin_summary", days)
        seed_simple(connection, "szse_margin_summary", days)
        seed_simple(connection, "bse_margin_summary", days)
        seed_simple(connection, "cn_treasury_10y", days)
        seed_simple(connection, "us_treasury_10y", days)
        seed_series(
            connection,
            "commodity_daily",
            "series_code",
            ("LME_CU_CASH", "BRENT"),
            days,
        )
        seed_series(
            connection,
            "global_indicator_daily",
            "series_code",
            ("VIX", "DXY", "GOLD", "USDCNY"),
            days,
        )
        seed_series(
            connection,
            "cffex_futures_daily",
            "contract_code",
            ("IF", "IC", "IM", "IH"),
            days,
        )
        seed_series(
            connection,
            "etf_shares_daily",
            "etf_code",
            ("510300",),
            days,
        )
        seed_series(
            connection,
            "cni_index_valuation_daily",
            "index_code",
            ("399001", "399006"),
            days,
        )
        seed_series(connection, TABLE, "source", (SELF_SOURCE,), days)


class CatchupTest(unittest.TestCase):
    def test_missing_database_skips_ingest(self):
        transport = Mock()
        with TemporaryDirectory() as directory:
            result = catch_up_recent(Path(directory), transport, END)
        self.assertEqual([], result["updated"])
        self.assertEqual([], result["failed"])

    def test_empty_cni_valuation_table_is_filled_during_report(self):
        transport = Mock()
        with TemporaryDirectory() as directory:
            state_dir = Path(directory)
            seed_warehouse(state_dir / "exchange.sqlite3", END)
            with sqlite3.connect(state_dir / "exchange.sqlite3") as connection:
                connection.execute("DROP TABLE cni_index_valuation_daily")
            with patch(
                "market_close_agent.ingest.catchup.run_ingest",
                return_value={"upserted": 1},
            ) as ingest:
                result = catch_up_recent(state_dir, transport, END)
        called = [call.args[2] for call in ingest.call_args_list]
        self.assertEqual(["cni-valuation"], called)
        self.assertEqual(["cni-valuation"], result["updated"])

    def test_complete_recent_window_skips_ingest(self):
        transport = Mock()
        with TemporaryDirectory() as directory:
            state_dir = Path(directory)
            seed_warehouse(state_dir / "exchange.sqlite3", END)
            with patch("market_close_agent.ingest.catchup.run_ingest") as ingest:
                result = catch_up_recent(state_dir, transport, END)
        ingest.assert_not_called()
        self.assertEqual([], result["updated"])

    def test_self_computed_pe_gap_is_caught_up(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "exchange.sqlite3"
            seed_warehouse(path, END)
            with sqlite3.connect(path) as connection:
                connection.execute(
                    f"DELETE FROM {TABLE} WHERE source = ? AND trade_date = ?",
                    (SELF_SOURCE, END.isoformat()),
                )
            with patch("market_close_agent.ingest.catchup.run_ingest"):
                result = catch_up_recent(path.parent, Mock(), END)
            self.assertEqual(["index-pe-ttm-self"], result["updated"])

    def test_ths_valuation_gap_is_caught_up_from_ths_database(self):
        from market_close_agent.ingest.ths_valuation import TABLES

        with TemporaryDirectory() as directory:
            state_dir = Path(directory)
            seed_warehouse(state_dir / "exchange.sqlite3", END)
            with sqlite3.connect(state_dir / "ths.sqlite3") as connection:
                for table in TABLES.values():
                    seed_simple(connection, table, weekdays(WINDOW_START, END))
                connection.execute(
                    "DELETE FROM zz1000_index_valuation_daily WHERE trade_date = ?",
                    (END.isoformat(),),
                )
            with patch("market_close_agent.ingest.catchup.run_ingest"):
                result = catch_up_recent(state_dir, Mock(), END)
            self.assertEqual(["ths-valuation"], result["updated"])

    def test_recent_gap_ingests_lagging_datasets(self):
        transport = Mock()
        with TemporaryDirectory() as directory:
            state_dir = Path(directory)
            seed_warehouse(state_dir / "exchange.sqlite3", date(2026, 12, 22))
            with patch(
                "market_close_agent.ingest.catchup.run_ingest",
                return_value={"upserted": 1},
            ) as ingest:
                result = catch_up_recent(state_dir, transport, END)
        called = [call.args[2] for call in ingest.call_args_list]
        self.assertIn("indices", called)
        self.assertIn("a-share-market", called)
        self.assertIn("sse-margin", called)
        self.assertIn("cni-valuation", called)
        self.assertEqual(called, result["updated"])
        market_call = next(
            call for call in ingest.call_args_list if call.args[2] == "a-share-market"
        )
        self.assertEqual(WINDOW_START, market_call.kwargs["since"])

    def test_stale_history_is_not_backfilled_during_report(self):
        transport = Mock()
        with TemporaryDirectory() as directory:
            state_dir = Path(directory)
            seed_warehouse(
                state_dir / "exchange.sqlite3",
                date(2026, 11, 30),
                first=date(2026, 11, 20),
            )
            with patch("market_close_agent.ingest.catchup.run_ingest") as ingest:
                result = catch_up_recent(state_dir, transport, END)
        called = [call.args[2] for call in ingest.call_args_list]
        self.assertEqual(["cni-valuation", "index-pe-ttm-self"], called)
        self.assertEqual(["cni-valuation", "index-pe-ttm-self"],
                         result["updated"])
        self.assertTrue(result["skipped"])

    def test_one_dataset_failure_does_not_stop_the_rest(self):
        transport = Mock()

        def ingest(_state, _transport, dataset, _end, _refresh=False, _now=None, **_kwargs):
            if dataset == "sse-margin":
                raise DataUnavailable("上交所融资融券暂不可用")
            return {"upserted": 1}

        with TemporaryDirectory() as directory:
            state_dir = Path(directory)
            seed_warehouse(state_dir / "exchange.sqlite3", date(2026, 12, 22))
            with patch(
                "market_close_agent.ingest.catchup.run_ingest", side_effect=ingest
            ):
                result = catch_up_recent(state_dir, transport, END)
        self.assertIn("sse-margin", result["failed"])
        self.assertIn("szse-margin", result["updated"])

    def test_a_share_market_since_ignores_older_gaps(self):
        transport = Mock()

        def respond(source, url, params, _headers=None):
            result = Mock()
            if source == "eastmoney":
                result.json.return_value = {
                    "success": True,
                    "result": {"pages": 1, "data": []},
                }
                return result
            day = (
                params.get("SEARCH_DATE")
                or params.get("txtQueryDate")
                or params.get("searchDate")
                or "2026-12-24"
            )
            compact_day = day.replace("-", "")
            if source == "sse":
                result.json.return_value = {
                    "result": [
                        {
                            "PRODUCT_CODE": "01",
                            "TRADE_DATE": compact_day,
                            "TRADE_AMT": "10.00",
                            "NEGO_VALUE": "8.00",
                        },
                        {
                            "PRODUCT_CODE": "03",
                            "TRADE_DATE": compact_day,
                            "TRADE_AMT": "2.50",
                            "NEGO_VALUE": "2.00",
                        },
                    ]
                }
                return result
            if source == "szse":
                result.json.return_value = [
                    {
                        "data": [
                            {"lbmc": "主板A股", "cjje": "5.00", "ltsz": "5.00"},
                            {"lbmc": "创业板A股", "cjje": "2.50", "ltsz": "2.50"},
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
        complete = {
            "trade_date": "2026-12-10",
            "shanghai_amount": 1.0,
            "shenzhen_amount": 1.0,
            "beijing_amount": 1.0,
            "total_amount": 3.0,
            "shanghai_float_cap": 1.0,
            "shenzhen_float_cap": 1.0,
            "beijing_float_cap": 1.0,
            "total_float_cap": 3.0,
        }
        later = dict(complete)
        later["trade_date"] = "2026-12-23"
        with TemporaryDirectory() as directory:
            database = ExchangeDatabase(Path(directory) / "exchange.sqlite3")
            database.ensure_table(MARKET_TABLE, MARKET_COLUMNS)
            database.upsert(MARKET_TABLE, [complete, later], ("trade_date",))
            with patch(
                "market_close_agent.ingest.a_share_market.fetch_trade_dates",
                side_effect=lambda _transport, start, end: [
                    day
                    for day in (
                        date(2026, 12, 10),
                        date(2026, 12, 11),
                        date(2026, 12, 23),
                        date(2026, 12, 24),
                    )
                    if start <= day <= end
                ],
            ) as calendar:
                ingest_a_share_market(
                    database,
                    transport,
                    date(2026, 12, 24),
                    refresh=False,
                    since=date(2026, 12, 14),
                )
            with database.connect() as connection:
                days = [
                    row["trade_date"]
                    for row in connection.execute(
                        f"SELECT trade_date FROM {MARKET_TABLE} ORDER BY trade_date"
                    )
                ]
        self.assertEqual(date(2026, 12, 14), calendar.call_args.args[1])
        self.assertEqual(["2026-12-10", "2026-12-23", "2026-12-24"], days)

    @patch("market_close_agent.cli.prune_old_daily_reports", return_value=[])
    @patch("market_close_agent.cli.daily_report", return_value=[])
    @patch("market_close_agent.cli.build_daily_modules", return_value={})
    @patch("market_close_agent.cli.store_breadth")
    @patch("market_close_agent.cli.build_graph")
    @patch("market_close_agent.cli.catch_up_recent")
    def test_daily_report_catches_up_recent_data(
        self, catch_up, graph, _breadth, _modules, _report, _prune
    ):
        graph.return_value.invoke.return_value = {
            "result": {"trade_date": "2026-12-24"}
        }
        with TemporaryDirectory() as directory:
            status = main(
                ["--state-dir", directory, "daily", "--date", "2026-12-24"]
            )
        self.assertEqual(0, status)
        catch_up.assert_called_once()
        self.assertEqual(date(2026, 12, 24), catch_up.call_args.args[2])

    @patch("market_close_agent.cli.run_ingest", return_value={
        "database": "exchange.sqlite3",
        "table": "sse_margin_summary",
        "start": "2026-12-24",
        "end": "2026-12-24",
        "rows": 1,
        "upserted": 1,
    })
    @patch("market_close_agent.cli.catch_up_recent")
    def test_ingest_command_does_not_catch_up(self, catch_up, _ingest):
        with TemporaryDirectory() as directory:
            status = main(["--state-dir", directory, "ingest", "sse-margin"])
        self.assertEqual(0, status)
        catch_up.assert_not_called()
