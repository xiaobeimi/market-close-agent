import unittest
from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import pandas as pd

from market_close_agent.ingest.database import ExchangeDatabase
from market_close_agent.ingest.quotes import (
    FACTOR_REVISION_TABLE,
    FACTOR_TABLE,
    HFQ_VIEW,
    LATEST_FACTOR_TABLE,
    PROGRESS_TABLE,
    QFQ_VIEW,
    TABLE,
    _quote_create_sql,
    _delete_quote_symbols,
    fetch_tencent_daily_quotes,
    ingest_a_share_quotes,
    initialize_quotes_database,
    mirror_quote_snapshot,
    parse_sina_quotes,
)
from market_close_agent.ingest.registry import run_ingest
from market_close_agent.models import SHANGHAI


def sina_frames():
    raw = pd.DataFrame(
        [
            {
                "date": date(2024, 1, 2),
                "open": 19.0,
                "high": 21.0,
                "low": 18.0,
                "close": 20.0,
                "volume": 1234500.0,
                "amount": 24690000.0,
                "outstanding_share": 100000000.0,
                "turnover": 0.012345,
            },
            {
                "date": date(2024, 1, 3),
                "open": 10.5,
                "high": 11.5,
                "low": 10.0,
                "close": 11.0,
                "volume": 2000000.0,
                "amount": 21500000.0,
                "outstanding_share": 100000000.0,
                "turnover": 0.02,
            },
        ]
    )
    factors = pd.DataFrame(
        [
            {"date": pd.Timestamp("2024-01-03"), "hfq_factor": "2.0"},
            {"date": pd.Timestamp("2024-01-01"), "hfq_factor": "1.0"},
        ]
    )
    return raw, factors


class QuotesIngestTest(unittest.TestCase):
    def test_parse_sina_quotes_applies_effective_hfq_factor(self):
        raw, factors = sina_frames()
        rows = parse_sina_quotes("sh600000", raw, factors, date(2024, 1, 3))

        self.assertEqual(2, len(rows))
        self.assertEqual([20.0, 11.0], [row["close_cny"] for row in rows])
        self.assertEqual([1.0, 2.0], [row["hfq_factor"] for row in rows])
        self.assertEqual(
            ["2024-01-01", "2024-01-03"],
            [row["factor_effective_date"] for row in rows],
        )
        self.assertIsNone(rows[0]["change_pct"])
        self.assertEqual(10.0, rows[1]["change_pct"])
        self.assertEqual(1234500, rows[0]["volume_shares"])
        self.assertEqual(1.2345, rows[0]["turnover_rate_pct"])

    def test_backfill_resumes_and_stores_hfq_view(self):
        raw, factors = sina_frames()
        transport = Mock()
        transport.call.side_effect = lambda _source, operation: operation()
        securities = {
            "sh600000": {
                "symbol": "sh600000",
                "code": "600000",
                "exchange": "sse",
                "name": "示例股份",
                "list_date": "2024-01-02",
                "delist_date": None,
                "active": 1,
                "source": "test",
                "updated_at": "2024-01-03T17:00:00+08:00",
            }
        }

        def history(*, symbol, start_date, end_date, adjust):
            self.assertEqual("sh600000", symbol)
            return raw if adjust == "" else factors

        with TemporaryDirectory() as directory, patch(
            "market_close_agent.ingest.quotes.refresh_securities",
            return_value=securities,
        ), patch(
            "market_close_agent.ingest.quotes.ak.stock_zh_a_hist_sina",
            side_effect=history,
        ):
            database = ExchangeDatabase(Path(directory) / "quotes.sqlite3")
            result = ingest_a_share_quotes(
                database,
                transport,
                date(2024, 1, 3),
                now=datetime(2024, 1, 3, 17, tzinfo=SHANGHAI),
            )
            resumed = ingest_a_share_quotes(
                database,
                transport,
                date(2024, 1, 3),
                now=datetime(2024, 1, 4, 17, tzinfo=SHANGHAI),
            )
            with database.connect() as connection:
                progress = connection.execute(
                    f"SELECT status, rows, last_date FROM {PROGRESS_TABLE}"
                ).fetchone()
                hfq_close = connection.execute(
                    f"SELECT close_cny FROM {HFQ_VIEW} WHERE trade_date = ?",
                    ("2024-01-02",),
                ).fetchone()[0]
                qfq_close = connection.execute(
                    f"SELECT close_cny FROM {QFQ_VIEW} WHERE trade_date = ?",
                    ("2024-01-02",),
                ).fetchone()[0]
                factor_count = connection.execute(
                    f"SELECT count(*) FROM {FACTOR_TABLE}"
                ).fetchone()[0]
                latest_factor = connection.execute(
                    f"SELECT hfq_factor FROM {LATEST_FACTOR_TABLE}"
                ).fetchone()[0]

        self.assertEqual(2, result["rows"])
        self.assertEqual(1, result["succeeded"])
        self.assertEqual(0, resumed["requested"])
        self.assertEqual("complete", progress["status"])
        self.assertEqual(2, progress["rows"])
        self.assertEqual("2024-01-03", progress["last_date"])
        self.assertEqual(20.0, hfq_close)
        self.assertEqual(10.0, qfq_close)
        self.assertEqual(2, factor_count)
        self.assertEqual(2.0, latest_factor)

    def test_mirror_snapshot_fills_snapshot_columns_without_erasing_history(self):
        raw, factors = sina_frames()
        rows = parse_sina_quotes("sh600000", raw, factors, date(2024, 1, 3))
        with TemporaryDirectory() as directory:
            path = Path(directory) / "quotes.sqlite3"
            database = ExchangeDatabase(path)
            initialize_quotes_database(database)
            with database.connect() as connection:
                connection.executemany(
                    f"""
                    INSERT INTO {TABLE} (
                        trade_date, symbol, open_cny, high_cny, low_cny, close_cny,
                        change_pct, volume_shares, turnover_cny, turnover_rate_pct,
                        outstanding_shares, hfq_factor, market_cap_cny, source
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            row["trade_date"],
                            row["symbol"],
                            row["open_cny"],
                            row["high_cny"],
                            row["low_cny"],
                            row["close_cny"],
                            row["change_pct"],
                            row["volume_shares"],
                            row["turnover_cny"],
                            row["turnover_rate_pct"],
                            row["outstanding_shares"],
                            row["hfq_factor"],
                            row["market_cap_cny"],
                            row["source"],
                        )
                        for row in rows
                    ],
                )
            count = mirror_quote_snapshot(
                path,
                {
                    "trade_date": "2024-01-03",
                    "source": "tencent",
                    "quotes": [
                        {
                            "symbol": "sh600000",
                            "name": "示例股份",
                            "close_cny": 11.0,
                            "change_pct": 10.0,
                            "volume_shares": 2000000,
                            "turnover_cny": 21500000.0,
                            "market_cap_cny": 1100000000.0,
                        }
                    ],
                },
            )
            with database.connect() as connection:
                row = connection.execute(
                    f"""
                    SELECT open_cny, close_cny, hfq_factor, market_cap_cny, source
                    FROM {TABLE} WHERE trade_date = '2024-01-03'
                    """
                ).fetchone()

        self.assertEqual(1, count)
        self.assertEqual(10.5, row["open_cny"])
        self.assertEqual(11.0, row["close_cny"])
        self.assertEqual(2.0, row["hfq_factor"])
        self.assertEqual(1100000000.0, row["market_cap_cny"])
        self.assertEqual("sina", row["source"])

    def test_mirror_snapshot_updates_hfq_factor_on_ex_right_gap(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "quotes.sqlite3"
            database = ExchangeDatabase(path)
            initialize_quotes_database(database)
            with database.connect() as connection:
                connection.execute(
                    f"""
                    INSERT INTO {TABLE} (
                        trade_date, symbol, close_cny, hfq_factor,
                        source
                    ) VALUES (
                        '2024-01-02', 'sh600000', 10.0, 1.0, 'sina'
                    )
                    """
                )
            mirror_quote_snapshot(
                path,
                {
                    "trade_date": "2024-01-03",
                    "source": "tencent",
                    "quotes": [
                        {
                            "symbol": "sh600000",
                            "name": "示例股份",
                            "close_cny": 5.25,
                            "change_pct": 5.0,
                        }
                    ],
                },
            )
            with database.connect() as connection:
                row = connection.execute(
                    f"""
                    SELECT close_cny, hfq_factor
                    FROM {TABLE}
                    WHERE trade_date = '2024-01-03'
                    """
                ).fetchone()
                hfq = connection.execute(
                    f"""
                    SELECT close_cny FROM {HFQ_VIEW}
                    WHERE trade_date IN ('2024-01-02', '2024-01-03')
                    ORDER BY trade_date
                    """
                ).fetchall()
                latest = connection.execute(
                    f"""
                    SELECT hfq_factor, effective_date
                    FROM {LATEST_FACTOR_TABLE}
                    WHERE symbol = 'sh600000'
                    """
                ).fetchone()

        self.assertEqual(5.25, row["close_cny"])
        self.assertAlmostEqual(2.0, row["hfq_factor"])
        self.assertEqual([10.0, 10.5], [item[0] for item in hfq])
        self.assertAlmostEqual(2.0, latest["hfq_factor"])
        self.assertEqual("2024-01-03", latest["effective_date"])

    def test_factor_source_revision_keeps_previous_value(self):
        raw, factors = sina_frames()
        revised = factors.copy()
        revised.loc[
            revised["date"] == pd.Timestamp("2024-01-03"), "hfq_factor"
        ] = "2.5"
        current_factors = factors
        securities = {
            "sh600000": {
                "symbol": "sh600000",
                "code": "600000",
                "exchange": "sse",
                "name": "示例股份",
                "list_date": "2024-01-02",
                "delist_date": None,
                "active": 1,
                "source": "test",
                "updated_at": "2024-01-03T17:00:00+08:00",
            }
        }
        transport = Mock()
        transport.call.side_effect = lambda _source, operation: operation()

        def history(*, adjust, **_kwargs):
            return raw if adjust == "" else current_factors

        with TemporaryDirectory() as directory, patch(
            "market_close_agent.ingest.quotes.refresh_securities",
            return_value=securities,
        ), patch(
            "market_close_agent.ingest.quotes.ak.stock_zh_a_hist_sina",
            side_effect=history,
        ):
            database = ExchangeDatabase(Path(directory) / "quotes.sqlite3")
            ingest_a_share_quotes(
                database,
                transport,
                date(2024, 1, 3),
                now=datetime(2024, 1, 3, 17, tzinfo=SHANGHAI),
            )
            current_factors = revised
            ingest_a_share_quotes(
                database,
                transport,
                date(2024, 1, 3),
                refresh=True,
                now=datetime(2024, 1, 4, 17, tzinfo=SHANGHAI),
            )
            with database.connect() as connection:
                revision = connection.execute(
                    f"""
                    SELECT effective_date, hfq_factor
                    FROM {FACTOR_REVISION_TABLE}
                    """
                ).fetchone()
                current = connection.execute(
                    f"""
                    SELECT hfq_factor FROM {FACTOR_TABLE}
                    WHERE symbol = 'sh600000' AND effective_date = '2024-01-03'
                    """
                ).fetchone()[0]

        self.assertEqual("2024-01-03", revision["effective_date"])
        self.assertEqual(2.0, revision["hfq_factor"])
        self.assertEqual(2.5, current)

    def test_missing_factor_keeps_raw_bars_and_marks_progress_error(self):
        raw, _factors = sina_frames()
        securities = {
            "sh689009": {
                "symbol": "sh689009",
                "code": "689009",
                "exchange": "sse",
                "name": "示例CDR",
                "list_date": "2024-01-02",
                "delist_date": None,
                "active": 1,
                "source": "test",
                "updated_at": "2024-01-03T17:00:00+08:00",
            }
        }
        transport = Mock()
        transport.call.side_effect = lambda _source, operation: operation()

        def history(*, adjust, **_kwargs):
            if adjust == "hfq-factor":
                raise ValueError("sina hfq factor not available")
            return raw

        with TemporaryDirectory() as directory, patch(
            "market_close_agent.ingest.quotes.refresh_securities",
            return_value=securities,
        ), patch(
            "market_close_agent.ingest.quotes.ak.stock_zh_a_hist_sina",
            side_effect=history,
        ):
            database = ExchangeDatabase(Path(directory) / "quotes.sqlite3")
            result = ingest_a_share_quotes(
                database,
                transport,
                date(2024, 1, 3),
                now=datetime(2024, 1, 3, 17, tzinfo=SHANGHAI),
            )
            with database.connect() as connection:
                raw_count = connection.execute(
                    f"SELECT count(*) FROM {TABLE}"
                ).fetchone()[0]
                factor_count = connection.execute(
                    f"SELECT count(*) FROM {FACTOR_TABLE}"
                ).fetchone()[0]
                progress = connection.execute(
                    f"""
                    SELECT status, rows, error FROM {PROGRESS_TABLE}
                    WHERE symbol = 'sh689009'
                    """
                ).fetchone()
                hfq_row = connection.execute(
                    f"""
                    SELECT close_cny FROM {HFQ_VIEW}
                    WHERE symbol = 'sh689009' AND trade_date = '2024-01-02'
                    """
                ).fetchone()

        self.assertEqual(2, result["rows"])
        self.assertEqual(0, result["succeeded"])
        self.assertEqual(1, result["failed"])
        self.assertEqual(2, raw_count)
        self.assertEqual(0, factor_count)
        self.assertEqual("error", progress["status"])
        self.assertEqual(2, progress["rows"])
        self.assertIsNone(hfq_row)

    def test_fetch_tencent_daily_quotes_parses_ohlc_and_units(self):
        fields = [""] * 74
        fields[1] = "示例股份"
        fields[3] = "10.0"
        fields[4] = "9.5"
        fields[5] = "9.6"
        fields[6] = "1234"
        fields[30] = "20240103150100"
        fields[32] = "5.26"
        fields[33] = "10.2"
        fields[34] = "9.4"
        fields[35] = "10.0/1234/12340000"
        fields[38] = "1.25"
        fields[44] = "100"
        fields[73] = "50000000"
        response = Mock()
        response.content = f'v_sh600000="{"~".join(fields)}";'.encode("gb18030")
        transport = Mock()
        transport.get.return_value = response

        rows = fetch_tencent_daily_quotes(
            transport, ["sh600000"], date(2024, 1, 3)
        )

        self.assertEqual(1, len(rows))
        self.assertEqual(10.0, rows[0]["close_cny"])
        self.assertEqual(10.2, rows[0]["high_cny"])
        self.assertEqual(123400, rows[0]["volume_shares"])
        self.assertEqual(12340000.0, rows[0]["turnover_cny"])
        self.assertEqual(10000000000.0, rows[0]["market_cap_cny"])

    def test_registry_routes_quotes_to_separate_database(self):
        def fake_job(database, _transport, end, _refresh, _now):
            return {
                "database": str(database.path),
                "table": "fake",
                "start": end.isoformat(),
                "end": end.isoformat(),
                "rows": 0,
                "upserted": 0,
            }

        transport = Mock()
        with TemporaryDirectory() as directory, patch.dict(
            "market_close_agent.ingest.registry.DATASETS",
            {"a-share-quotes": fake_job},
        ):
            result = run_ingest(
                Path(directory), transport, "a-share-quotes", date(2024, 1, 3)
            )

        self.assertEqual(str(Path(directory) / "quotes.sqlite3"), result["database"])

    def test_schema_migration_makes_hfq_factor_nullable(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "quotes.sqlite3"
            database = ExchangeDatabase(path)
            old_schema = _quote_create_sql().replace(
                "hfq_factor REAL,", "hfq_factor REAL NOT NULL,"
            )
            with database.connect() as connection:
                connection.execute(old_schema)
                connection.execute(
                    f"""
                    INSERT INTO {TABLE} (
                        trade_date, symbol, close_cny, hfq_factor, source
                    ) VALUES ('2024-01-02', 'sh689009', 10.0, 1.0, 'sina')
                    """
                )
            initialize_quotes_database(database)
            with database.connect() as connection:
                factor_column = next(
                    row
                    for row in connection.execute(f"PRAGMA table_info({TABLE})")
                    if row["name"] == "hfq_factor"
                )
                count = connection.execute(
                    f"SELECT count(*) FROM {TABLE}"
                ).fetchone()[0]

        self.assertEqual(0, factor_column["notnull"])
        self.assertEqual(1, count)

    def test_delete_symbol_removes_quotes_factors_and_progress(self):
        with TemporaryDirectory() as directory:
            database = ExchangeDatabase(Path(directory) / "quotes.sqlite3")
            initialize_quotes_database(database)
            database.upsert(
                "a_share_security",
                [
                    {
                        "symbol": "sh600001",
                        "code": "600001",
                        "exchange": "sse",
                        "name": "退市样本",
                        "list_date": "1998-01-22",
                        "delist_date": "2009-12-15",
                        "active": 0,
                        "source": "test",
                        "updated_at": "2024-01-03T17:00:00+08:00",
                    }
                ],
                ("symbol",),
            )
            with database.connect() as connection:
                connection.execute(
                    f"""
                    INSERT INTO {TABLE} (
                        trade_date, symbol, close_cny, hfq_factor, source
                    ) VALUES ('2009-12-15', 'sh600001', 5.29, 2.59, 'sina')
                    """
                )
                connection.execute(
                    f"""
                    INSERT INTO {FACTOR_TABLE} (
                        symbol, effective_date, hfq_factor, source, updated_at
                    ) VALUES (
                        'sh600001', '2008-07-07', 2.59, 'sina',
                        '2024-01-03T17:00:00+08:00'
                    )
                    """
                )
                connection.execute(
                    f"""
                    INSERT INTO {LATEST_FACTOR_TABLE} (
                        symbol, effective_date, hfq_factor, source, updated_at
                    ) VALUES (
                        'sh600001', '2008-07-07', 2.59, 'sina',
                        '2024-01-03T17:00:00+08:00'
                    )
                    """
                )
                connection.execute(
                    f"""
                    INSERT INTO {PROGRESS_TABLE} (
                        symbol, status, source, rows, updated_at
                    ) VALUES ('sh600001', 'complete', 'sina', 1, '2024-01-03')
                    """
                )
            _delete_quote_symbols(database, ["sh600001"])
            with database.connect() as connection:
                remaining = {
                    table: connection.execute(
                        f"SELECT count(*) FROM {table} WHERE symbol = 'sh600001'"
                    ).fetchone()[0]
                    for table in (
                        TABLE,
                        FACTOR_TABLE,
                        LATEST_FACTOR_TABLE,
                        PROGRESS_TABLE,
                        "a_share_security",
                    )
                }

        self.assertEqual({key: 0 for key in remaining}, remaining)


if __name__ == "__main__":
    unittest.main()
