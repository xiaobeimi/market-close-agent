"""Archive monthly S&P DJI FactSheet snapshots for the Dow Jones Industrial Average."""

import gzip
import hashlib
import io
import logging
import math
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, NamedTuple

from pypdf import PdfReader

from ..models import SHANGHAI, DataUnavailable
from ..providers import Requests
from .database import ExchangeDatabase
from .global_major_valuation import (
    CATALOG_TABLE,
    INDICES,
    ensure_schema,
    table_name,
)

LOG = logging.getLogger(__name__)

DJI = next(index for index in INDICES if index.code == "DJI")
DJI_TABLE = table_name("DJI")
SNAPSHOT_TABLE = "spglobal_djia_factsheet_snapshots"
OFFICIAL_URL = (
    "https://www.spglobal.com/spdji/en/idsenhancedfactsheet/file.pdf"
    "?calcFrequency=M&force_download=true"
    "&hostIdentifier=48190c8c-42c4-46af-8d1a-0cd5db894797&indexId=1720081"
)
ARCHIVE_URL = f"https://web.archive.org/web/2id_/{OFFICIAL_URL}"
OFFICIAL_HEADERS = {
    "Accept": "application/pdf",
    "Referer": (
        "https://www.spglobal.com/spdji/en/indices/equity/"
        "dow-jones-industrial-average/"
    ),
}
ARCHIVE_HEADERS = {"Accept": "application/pdf"}

SNAPSHOT_COLUMNS = (
    ("as_of_date", "TEXT NOT NULL", "FactSheet估值日期"),
    ("file_path", "TEXT NOT NULL", "PDF快照相对路径"),
    ("sha256", "TEXT NOT NULL", "PDF文件SHA-256"),
    ("official_url", "TEXT NOT NULL", "S&P DJI官方FactSheet地址"),
    ("retrieved_url", "TEXT NOT NULL", "实际下载地址"),
    ("retrieved_via", "TEXT NOT NULL", "下载方式：spdji或web_archive"),
    ("pe_ttm", "REAL NOT NULL", "FactSheet P/E (TRAILING)，单位倍"),
    ("pb_mrq", "REAL NOT NULL", "FactSheet P/B，单位倍"),
    ("downloaded_at", "TEXT NOT NULL", "下载时间，上海时区"),
)
SNAPSHOT_KEY = ("as_of_date",)
SNAPSHOT_CONSTRAINTS = ("PRIMARY KEY (as_of_date)",)

MONTHS = {
    name: number for number, name in enumerate(
        (
            "january", "february", "march", "april", "may", "june",
            "july", "august", "september", "october", "november", "december",
        ),
        1,
    )
}


class FactsheetMetrics(NamedTuple):
    as_of: date
    pe_ttm: float
    pb_mrq: float


def ensure_snapshot_schema(database: ExchangeDatabase) -> None:
    ensure_schema(database)
    database.ensure_table(
        SNAPSHOT_TABLE, SNAPSHOT_COLUMNS, SNAPSHOT_CONSTRAINTS,
    )


def _catalog_row(updated_at: str) -> dict[str, Any]:
    return {
        "index_code": DJI.code,
        "index_name": DJI.name,
        "market_id": DJI.market_id,
        "category": DJI.category,
        "source_code": DJI.source_code,
        "table_name": DJI_TABLE,
        "preferred_source": DJI.preferred_source,
        "preferred_frequency": DJI.preferred_frequency,
        "coverage_note": DJI.coverage_note,
        "updated_at": updated_at,
    }


def _normalise_pdf(content: bytes) -> bytes:
    if content[:2] == b"\x1f\x8b":
        try:
            content = gzip.decompress(content)
        except OSError as error:
            raise DataUnavailable("S&P DJI FactSheet gzip 内容无法解压") from error
    if not content.lstrip().startswith(b"%PDF-"):
        raise DataUnavailable("S&P DJI 返回内容不是 PDF")
    return content


def _number(token: str, label: str) -> float:
    try:
        value = float(token.replace(",", "").rstrip("%"))
    except ValueError as error:
        raise DataUnavailable(f"{label} 不是有效数字：{token!r}") from error
    if not math.isfinite(value) or value <= 0:
        raise DataUnavailable(f"{label} 数值异常：{token!r}")
    return value


def parse_factsheet_text(text: str) -> FactsheetMetrics:
    if "DOW JONES INDUSTRIAL AVERAGE" not in text.upper():
        raise DataUnavailable("PDF 不是道琼斯工业平均指数 FactSheet")
    match = re.search(
        r"\bAS\s+OF\s+([A-Za-z]+)\s+(\d{1,2}),\s*(\d{4})",
        text,
        flags=re.IGNORECASE,
    )
    if not match:
        raise DataUnavailable("FactSheet 缺少估值日期")
    month = MONTHS.get(match.group(1).lower())
    if month is None:
        raise DataUnavailable(f"FactSheet 月份无法识别：{match.group(1)}")
    try:
        as_of = date(int(match.group(3)), month, int(match.group(2)))
    except ValueError as error:
        raise DataUnavailable("FactSheet 估值日期无效") from error

    lines = [line.strip() for line in text.splitlines() if line.strip()]
    required_headers = (
        "P/E (TRAILING)",
        "P/E (PROJECTED)",
        "P/B",
        "INDICATED DIV YIELD",
        "P/SALES",
        "P/CASH FLOW",
    )
    for number, line in enumerate(lines):
        upper = line.upper()
        if "P/E (TRAILING)" not in upper or "P/B" not in upper:
            continue
        positions = [upper.find(header) for header in required_headers]
        if any(position < 0 for position in positions):
            continue
        if positions != sorted(positions):
            raise DataUnavailable("FactSheet Fundamentals 列顺序发生变化")
        if number + 1 >= len(lines):
            raise DataUnavailable("FactSheet Fundamentals 缺少数值行")
        tokens = lines[number + 1].split()
        if len(tokens) < 4 or not tokens[3].endswith("%"):
            raise DataUnavailable("FactSheet Fundamentals 数值行格式异常")
        pe_ttm = _number(tokens[0], "FactSheet P/E (TRAILING)")
        pb_mrq = _number(tokens[2], "FactSheet P/B")
        return FactsheetMetrics(as_of, pe_ttm, pb_mrq)
    raise DataUnavailable("FactSheet 未找到 Fundamentals 估值表")


def parse_factsheet_pdf(content: bytes) -> FactsheetMetrics:
    pdf = _normalise_pdf(content)
    return _parse_pdf_bytes(pdf)


def _parse_pdf_bytes(pdf: bytes) -> FactsheetMetrics:
    try:
        reader = PdfReader(io.BytesIO(pdf))
        text = "\n".join(
            page.extract_text(extraction_mode="layout") or ""
            for page in reader.pages
        )
    except Exception as error:
        raise DataUnavailable("S&P DJI FactSheet PDF 无法解析") from error
    return parse_factsheet_text(text)


def fetch_factsheet(
    transport: Requests,
) -> tuple[bytes, FactsheetMetrics, str, str]:
    attempts = (
        ("spdji", OFFICIAL_URL, "spdji", OFFICIAL_HEADERS),
        ("web_archive", ARCHIVE_URL, "wayback", ARCHIVE_HEADERS),
    )
    errors = []
    for via, url, source, headers in attempts:
        try:
            response = transport.get(source, url, headers=headers)
            content = _normalise_pdf(response.content)
            metrics = _parse_pdf_bytes(content)
            retrieved = str(getattr(response, "url", "") or url)
            return content, metrics, via, retrieved
        except (DataUnavailable, OSError, ValueError) as error:
            message = f"{via}: {error}"
            errors.append(message)
            LOG.warning("S&P DJI FactSheet 下载失败：%s", message)
    raise DataUnavailable(
        "S&P DJI FactSheet 无法下载：" + "；".join(errors)
    )


def _snapshot_path(
    database: ExchangeDatabase, as_of: date, content: bytes, digest: str,
) -> tuple[Path, str]:
    root = database.path.parent
    directory = root / "factsheets" / "spglobal" / "djia"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{as_of.isoformat()}.pdf"
    if path.exists() and hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        path = directory / f"{as_of.isoformat()}-{digest[:8]}.pdf"
    if not path.exists():
        path.write_bytes(content)
    return path, path.relative_to(root).as_posix()


def _stats(database: ExchangeDatabase) -> tuple[str | None, str | None, int]:
    with database.connect() as connection:
        return connection.execute(
            f"SELECT MIN(trade_date), MAX(trade_date), COUNT(*) FROM {DJI_TABLE}"
        ).fetchone()


def _existing_snapshot(database: ExchangeDatabase) -> dict[str, Any] | None:
    with database.connect() as connection:
        row = connection.execute(
            f"SELECT * FROM {SNAPSHOT_TABLE} ORDER BY as_of_date DESC LIMIT 1"
        ).fetchone()
    return dict(row) if row else None


def ingest_spglobal_djia_factsheet(
    database: ExchangeDatabase,
    transport: Requests,
    end: date,
    refresh: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    moment = now or datetime.now(SHANGHAI)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=SHANGHAI)
    moment = moment.astimezone(SHANGHAI)
    fetched_at = moment.isoformat(timespec="seconds")
    ensure_snapshot_schema(database)
    database.upsert(CATALOG_TABLE, [_catalog_row(fetched_at)], ("index_code",))

    expected_as_of = end.replace(day=1) - timedelta(days=1)
    existing = _existing_snapshot(database)
    if (
        not refresh
        and existing
        and date.fromisoformat(existing["as_of_date"]) >= expected_as_of
    ):
        start, stop, rows = _stats(database)
        return {
            "dataset": "spglobal-djia-factsheet",
            "database": str(database.path),
            "table": f"{DJI_TABLE} + {SNAPSHOT_TABLE}",
            "start": start,
            "end": stop,
            "rows": rows,
            "upserted": 0,
            "as_of": existing["as_of_date"],
            "snapshot": existing["file_path"],
            "retrieved_via": existing["retrieved_via"],
        }

    content, metrics, retrieved_via, retrieved_url = fetch_factsheet(transport)
    if metrics.as_of > end:
        raise DataUnavailable(
            f"FactSheet 估值日期 {metrics.as_of} 晚于请求截止日 {end}"
        )
    digest = hashlib.sha256(content).hexdigest()
    _path, relative_path = _snapshot_path(
        database, metrics.as_of, content, digest,
    )
    snapshot_changed = not existing or any(
        existing[column] != value for column, value in (
            ("sha256", digest),
            ("file_path", relative_path),
            ("official_url", OFFICIAL_URL),
            ("retrieved_url", retrieved_url),
            ("retrieved_via", retrieved_via),
            ("pe_ttm", metrics.pe_ttm),
            ("pb_mrq", metrics.pb_mrq),
        )
    )
    with database.connect() as connection:
        old_metric = connection.execute(
            f"SELECT pe_ttm, pb_mrq FROM {DJI_TABLE} WHERE trade_date = ?",
            (metrics.as_of.isoformat(),),
        ).fetchone()
    metric_changed = old_metric is None or tuple(old_metric) != (
        metrics.pe_ttm, metrics.pb_mrq,
    )

    if snapshot_changed:
        database.upsert(
            SNAPSHOT_TABLE,
            [{
                "as_of_date": metrics.as_of.isoformat(),
                "file_path": relative_path,
                "sha256": digest,
                "official_url": OFFICIAL_URL,
                "retrieved_url": retrieved_url,
                "retrieved_via": retrieved_via,
                "pe_ttm": metrics.pe_ttm,
                "pb_mrq": metrics.pb_mrq,
                "downloaded_at": fetched_at,
            }],
            SNAPSHOT_KEY,
        )
    if metric_changed:
        database.upsert(
            DJI_TABLE,
            [{
                "trade_date": metrics.as_of.isoformat(),
                "pe_ttm": metrics.pe_ttm,
                "pb_mrq": metrics.pb_mrq,
            }],
            ("trade_date",),
        )
    start, stop, rows = _stats(database)
    return {
        "dataset": "spglobal-djia-factsheet",
        "database": str(database.path),
        "table": f"{DJI_TABLE} + {SNAPSHOT_TABLE}",
        "start": start,
        "end": stop,
        "rows": rows,
        "upserted": int(snapshot_changed) + int(metric_changed),
        "as_of": metrics.as_of.isoformat(),
        "snapshot": relative_path,
        "retrieved_via": retrieved_via,
    }
