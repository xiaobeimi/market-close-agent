"""Tests for monthly S&P DJI Dow Jones Industrial Average FactSheets."""

import gzip
import io
import sqlite3
import unittest
from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from market_close_agent.ingest.database import ExchangeDatabase
from market_close_agent.ingest.global_major_valuation import CATALOG_TABLE
from market_close_agent.ingest.spglobal_djia_factsheet import (
    ARCHIVE_URL,
    DJI_TABLE,
    OFFICIAL_URL,
    SNAPSHOT_TABLE,
    fetch_factsheet,
    ingest_spglobal_djia_factsheet,
    parse_factsheet_pdf,
    parse_factsheet_text,
)
from market_close_agent.models import SHANGHAI, DataUnavailable


def factsheet_pdf(
    as_of: str = "OCTOBER 31, 2025",
    pe_ttm: str = "24.41",
    pb_mrq: str = "5.92",
) -> bytes:
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    font = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    })
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({
            NameObject("/F1"): writer._add_object(font),
        }),
    })
    lines = (
        "DOW JONES INDUSTRIAL AVERAGE",
        f"AS OF {as_of}",
        "Fundamentals P/E (TRAILING) P/E (PROJECTED) P/B "
        "INDICATED DIV YIELD P/SALES P/CASH FLOW",
        f"{pe_ttm} 22.10 {pb_mrq} 1.68% 2.90 18.20",
    )
    operations = []
    y = 740
    for line in lines:
        operations.append(f"BT /F1 10 Tf 40 {y} Td ({line}) Tj ET")
        y -= 18
    stream = DecodedStreamObject()
    stream.set_data("\n".join(operations).encode("ascii"))
    page[NameObject("/Contents")] = writer._add_object(stream)
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


class SpglobalDjiaFactsheetTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.database = ExchangeDatabase(self.root / "exchange.sqlite3")
        self.now = datetime(2026, 12, 28, 16, tzinfo=SHANGHAI)
        self.archive_snapshot = (
            "https://web.archive.org/web/20251115014657id_/" + OFFICIAL_URL
        )

    def transport(self, content: bytes) -> Mock:
        def get(source, url, params=None, headers=None):
            if source == "spdji":
                raise DataUnavailable("403 Forbidden")
            response = Mock()
            response.content = gzip.compress(content)
            response.url = self.archive_snapshot
            return response

        transport = Mock()
        transport.get.side_effect = get
        return transport

    def test_parse_pdf_extracts_as_of_pe_and_pb(self):
        metrics = parse_factsheet_pdf(factsheet_pdf())
        self.assertEqual(date(2025, 10, 31), metrics.as_of)
        self.assertEqual(24.41, metrics.pe_ttm)
        self.assertEqual(5.92, metrics.pb_mrq)

    def test_parse_rejects_unavailable_fundamentals(self):
        text = (
            "DOW JONES INDUSTRIAL AVERAGE\n"
            "AS OF MAY 31, 2023\n"
            "P/E (TRAILING) P/E (PROJECTED) P/B INDICATED DIV YIELD "
            "P/SALES P/CASH FLOW\n"
            "N/A N/A N/A N/A N/A N/A\n"
        )
        with self.assertRaises(DataUnavailable):
            parse_factsheet_text(text)

    def test_fetch_prefers_official_then_uses_web_archive(self):
        pdf = factsheet_pdf()
        transport = self.transport(pdf)
        content, metrics, via, retrieved_url = fetch_factsheet(transport)
        self.assertTrue(content.startswith(b"%PDF-"))
        self.assertEqual(date(2025, 10, 31), metrics.as_of)
        self.assertEqual("web_archive", via)
        self.assertEqual(self.archive_snapshot, retrieved_url)
        calls = transport.get.call_args_list
        self.assertEqual("spdji", calls[0].args[0])
        self.assertEqual(OFFICIAL_URL, calls[0].args[1])
        self.assertEqual("wayback", calls[1].args[0])
        self.assertEqual(ARCHIVE_URL, calls[1].args[1])

    def test_ingest_archives_pdf_updates_tables_and_is_idempotent(self):
        pdf = factsheet_pdf()
        transport = self.transport(pdf)
        result = ingest_spglobal_djia_factsheet(
            self.database,
            transport,
            date(2026, 12, 28),
            now=self.now,
        )
        self.assertEqual(2, result["upserted"])
        self.assertEqual("2025-10-31", result["as_of"])
        self.assertEqual("web_archive", result["retrieved_via"])
        snapshot_path = self.root / result["snapshot"]
        self.assertTrue(snapshot_path.exists())
        self.assertEqual(pdf, snapshot_path.read_bytes())

        with sqlite3.connect(self.root / "exchange.sqlite3") as connection:
            connection.row_factory = sqlite3.Row
            snapshot = connection.execute(
                f"SELECT * FROM {SNAPSHOT_TABLE}"
            ).fetchone()
            self.assertEqual("2025-10-31", snapshot["as_of_date"])
            self.assertEqual(OFFICIAL_URL, snapshot["official_url"])
            self.assertEqual(
                self.archive_snapshot, snapshot["retrieved_url"],
            )
            self.assertEqual("web_archive", snapshot["retrieved_via"])
            self.assertEqual(24.41, snapshot["pe_ttm"])
            self.assertEqual(5.92, snapshot["pb_mrq"])
            self.assertEqual(
                (24.41, 5.92),
                tuple(connection.execute(
                    f"SELECT pe_ttm, pb_mrq FROM {DJI_TABLE}"
                ).fetchone()),
            )
            catalog = connection.execute(
                f"SELECT preferred_source, preferred_frequency "
                f"FROM {CATALOG_TABLE} WHERE index_code = 'DJI'"
            ).fetchone()
            self.assertEqual(("spdji", "monthly"), tuple(catalog))

        again = ingest_spglobal_djia_factsheet(
            self.database,
            transport,
            date(2026, 12, 28),
            now=self.now,
        )
        self.assertEqual(0, again["upserted"])

        calls = transport.get.call_count
        skipped = ingest_spglobal_djia_factsheet(
            self.database,
            transport,
            date(2025, 11, 30),
            now=self.now,
        )
        self.assertEqual(calls, transport.get.call_count)
        self.assertEqual(0, skipped["upserted"])

    def test_ingest_rejects_factsheet_after_requested_cutoff(self):
        transport = self.transport(factsheet_pdf(as_of="JANUARY 31, 2026"))
        with self.assertRaises(DataUnavailable):
            ingest_spglobal_djia_factsheet(
                self.database,
                transport,
                date(2025, 12, 31),
                now=self.now,
            )


if __name__ == "__main__":
    unittest.main()
