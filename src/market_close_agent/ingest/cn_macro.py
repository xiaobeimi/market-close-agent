"""China monthly CPI, PPI, M1 and M2 ingestion."""

import logging
import re
import time
from datetime import date, datetime
from html import unescape
from io import BytesIO, StringIO
from typing import Any
from urllib.parse import urljoin

import akshare as ak
import pandas as pd

from ..models import DataUnavailable
from ..providers import Requests, numeric
from .database import ExchangeDatabase

LOG = logging.getLogger(__name__)
CPI_TABLE = "cn_cpi_monthly"
PPI_TABLE = "cn_ppi_monthly"
MONEY_TABLE = "cn_money_monthly"
EASTMONEY_SOURCE = "https://datacenter-web.eastmoney.com/api/data/v1/get"
EASTMONEY_HEADERS = {"Referer": "https://data.eastmoney.com/"}
NBS_BASE = "https://data.stats.gov.cn/dg/website/publicrelease/web/external"
NBS_TREE = f"{NBS_BASE}/new/queryIndexTreeAsync"
NBS_INDICATORS = f"{NBS_BASE}/queryIndicatorsByCid"
NBS_DATA = f"{NBS_BASE}/stream/esData"
NBS_HEADERS = {
    "Referer": "https://data.stats.gov.cn/dg/website/page.html",
    "X-Requested-With": "XMLHttpRequest",
}
NBS_MONTHLY_ROOT = "fc982599aa684be7969d7b90b1bd0e84"
NBS_NATIONAL = {"text": "全国", "value": "000000000000"}
PBOC_STATS = "https://www.pbc.gov.cn/diaochatongjisi/116219/116319/index.html"
PBOC_REPORTS = "https://www.pbc.gov.cn/diaochatongjisi/116219/116225/index.html"
PBOC_REPORT_LISTINGS = (
    PBOC_REPORTS,
    "https://www.pbc.gov.cn/diaochatongjisi/116219/116227/index.html",
)
PBOC_HEADERS = {"Referer": "https://www.pbc.gov.cn/"}
CPI_COLUMNS = (
    ("month", "TEXT NOT NULL PRIMARY KEY", "统计月份，取当月1日"),
    ("national_index", "REAL", "全国居民消费价格指数当月值，上年同月=100"),
    ("national_yoy_pct", "REAL NOT NULL", "全国居民消费价格同比涨跌幅，单位%"),
    ("national_mom_pct", "REAL", "全国居民消费价格环比涨跌幅，单位%"),
    (
        "national_accumulate_index",
        "REAL",
        "全国居民消费价格指数累计值，上年同期=100",
    ),
)
PPI_COLUMNS = (
    ("month", "TEXT NOT NULL PRIMARY KEY", "统计月份，取当月1日"),
    ("index_value", "REAL", "工业生产者出厂价格指数当月值，上年同月=100"),
    ("yoy_pct", "REAL NOT NULL", "工业生产者出厂价格同比涨跌幅，单位%"),
    ("accumulate_index", "REAL", "工业生产者出厂价格指数累计值，上年同期=100"),
)
MONEY_COLUMNS = (
    ("month", "TEXT NOT NULL PRIMARY KEY", "统计月份，取当月1日"),
    ("m1_amount", "REAL", "狭义货币M1余额，单位亿元"),
    ("m1_yoy_pct", "REAL NOT NULL", "狭义货币M1同比涨跌幅，单位%"),
    ("m1_mom_pct", "REAL", "狭义货币M1环比涨跌幅，单位%"),
    ("m2_amount", "REAL", "广义货币M2余额，单位亿元"),
    ("m2_yoy_pct", "REAL NOT NULL", "广义货币M2同比涨跌幅，单位%"),
    ("m2_mom_pct", "REAL", "广义货币M2环比涨跌幅，单位%"),
)
# 统计局目录接口被挑战页拦住时，沿用已核对过的全国口径切片。
NBS_FALLBACK_SERIES = {
    "cpi_yoy": (
        ("954cfd7597e34b919ec71caf6aeead51", "4c1065dd4e984b25a21190c843551697", 2000, 2015),
        ("9d4eec43537742a7ab5d63db97fa2f51", "e5c318ffdbbc4d38898e52b52267eb25", 2016, 2020),
        ("809d2522b0fe4be89142650341b19083", "4ae9047687934a6390984c21d6ddab96", 2021, 2025),
        ("5c7452825c7c4dcba391db5ca7f335c5", "53180dfb9c14411ba4b762307c85920c", 2026, None),
    ),
    "cpi_mom": (
        ("bc985d1741a94451880c606022a8fe00", "384ddbda2edc47969caa98263f16231b", 2000, 2015),
        ("42132fae9f2244818f0480b4c422615c", "0dc091b5194c46afaf10369d5c55676a", 2016, 2020),
        ("e6664817f0cd427783cd397770695634", "e437d965279d41ceb9ace591b62f6ffc", 2021, 2025),
        ("b4fad2cf9e0e4af7815b7e9e2e95c5c7", "f3904a1f5a384d54a3944ec6e2df3d1c", 2026, None),
    ),
    "cpi_accumulate": (
        ("3179c6cb9e754109a5841cf936869a69", "511a261c099f491b95a2a7f2933c8fab", 2000, 2015),
        ("1fc05dd677a84f75b94e7f4e904a2b4f", "250ce4acfdb147639e70b802ea26f714", 2016, 2020),
        ("b0fa5fe955734cd8ad0edf111f0f5aa2", "3ff99134a1ea45559c74c0c243268c5a", 2021, 2025),
        ("8bdfe475d35f49b9aa7c7afe66d86136", "3d3406361d1f4f0bbc7bfb5271a95313", 2026, None),
    ),
    "ppi_yoy": (
        ("60e8b361f11c4a878c652a6487a25561", "150633e52b9a470a9a9fd1b296dd6c5b", 2006, None),
    ),
    "ppi_accumulate": (
        ("ddda8028eb234af1b4bdbac093e63bb0", "12b8f37a7ea04309984121a616061223", 2006, None),
    ),
}
NBS_SERIES_RULES = {
    "cpi_yoy": ("全国居民消费价格分类指数", "上年同月=100", "居民消费价格指数 (上年同月=100)"),
    "cpi_mom": ("全国居民消费价格分类指数", "上月=100", "居民消费价格指数 (上月=100)"),
    "cpi_accumulate": ("全国居民消费价格分类指数", "上年同期=100", "居民消费价格指数 (上年同期=100)"),
    "ppi_yoy": ("工业生产者出厂价格指数", "上年同月=100", "工业生产者出厂价格指数 (上年同月=100)"),
    "ppi_accumulate": ("工业生产者出厂价格指数", "上年同期=100", "工业生产者出厂价格指数 (上年同期=100)"),
}
ANCHOR_LINK = re.compile(r"<a\b([^>]*)>(.*?)</a>", re.I | re.S)
TITLE_ATTR = re.compile(r'title=["\']([^"\']+)["\']', re.I)
YEAR_LINK = re.compile(r'href=["\']([^"\']+)["\'][^>]*>\s*(\d{4})年统计数据')
HREF_LINK = re.compile(r'href=["\']([^"\']+)["\']', re.I)
MONTH_TOKEN = re.compile(r"^(19|20)\d{2}\.\d{1,3}$")
REPORT_LAST_PAGE = re.compile(
    r"tagname=[\"']([^\"']+)[\"'][^>]*>\s*尾页"
)
REPORT_PAGE = re.compile(r"(1187\d)-(\d+)\.html")
ARTICLE_PUBLISHED = re.compile(r"文章来源：?(20\d{2}-\d{2}-\d{2})")
HTML_DATE = re.compile(r"(20\d{2}-\d{2}-\d{2})")
COMPACT_DATETIME = re.compile(r"20\d{2}-\d{2}-\d{2}(?:\d{2}:\d{2}:\d{2})?")
REPORT_TITLE = re.compile(r"金融统计数据报告|金融运行|货币供应|货币信贷")
REPORT_SKIP = re.compile(r"时间表|公布金融统计数据")
M2_REPORT = re.compile(
    r"广义货币(?:供应量)?(?:[\(（]?M2[\)）]?)?余额(?:为)?"
    r"([0-9]+(?:\.[0-9]+)?)万亿元[，,]?(?:同比)?(增长|下降)([0-9]+(?:\.[0-9]+)?)%"
)
M1_REPORT = re.compile(
    r"狭义货币(?:供应量)?(?:[\(（]?M1[\)）]?)?余额(?:为)?"
    r"([0-9]+(?:\.[0-9]+)?)万亿元[，,]?(?:同比)?(增长|下降)([0-9]+(?:\.[0-9]+)?)%"
)
REPORT_YEAR_MONTH = re.compile(r"(20\d{2})年(\d{1,2})月份?")
REPORT_YEAR_ONLY = re.compile(r"(20\d{2})年金融统计数据报告")
REPORT_HALF = re.compile(r"(20\d{2})年上半年")
REPORT_QUARTER = re.compile(r"(20\d{2})年第([1-4一二三四])季度")
REPORT_Q1 = re.compile(r"(20\d{2})年一季度")
REPORT_Q3 = re.compile(r"(20\d{2})年前三季度")
REPORT_TITLE_YEAR = re.compile(r"(20\d{2})年")
BODY_YEAR_MONTH_END = re.compile(r"(20\d{2})年(\d{1,2})月末")
BODY_YEAR_END = re.compile(r"(20\d{2})年末")
BODY_MONTH_END = re.compile(r"(?<!\d)(\d{1,2})月末")
QUARTER_MONTH = {"1": 3, "2": 6, "3": 9, "4": 12, "一": 3, "二": 6, "三": 9, "四": 12}


def parse_month(value: object) -> date:
    text = str(value or "").strip()
    if not text:
        raise ValueError("empty month")
    return date.fromisoformat(text[:10]).replace(day=1)


def month_end_limit(end: date) -> date:
    return end.replace(day=1)


def decode_html(content: bytes) -> str:
    for encoding in ("utf-8", "gb18030"):
        try:
            return content.decode(encoding)
        except UnicodeDecodeError:
            continue
    return content.decode("utf-8", errors="replace")


def absolute_url(base: str, href: str) -> str:
    return urljoin(base, href.replace("&amp;", "&"))


def nbs_json(response: Any, label: str) -> dict[str, Any]:
    content_type = str(response.headers.get("Content-Type", ""))
    text = response.text.lstrip()
    if "json" not in content_type or not text.startswith("{"):
        raise DataUnavailable(f"{label}未返回 JSON，统计局接口可能被拦截")
    payload = response.json()
    if not isinstance(payload, dict):
        raise DataUnavailable(f"{label}返回内容不是 JSON 对象")
    return payload


def nbs_get(transport: Requests, url: str, params: dict[str, Any], label: str) -> dict[str, Any]:
    return nbs_json(transport.get("nbs", url, params, NBS_HEADERS), label)


def nbs_tree(transport: Requests, pid: str) -> list[dict[str, Any]]:
    payload = nbs_get(
        transport, NBS_TREE, {"pid": pid, "code": "1"}, "国家统计局目录"
    )
    data = payload.get("data")
    if not isinstance(data, list):
        raise DataUnavailable("国家统计局目录未返回列表")
    return data


def nbs_indicators(transport: Requests, cid: str) -> list[dict[str, Any]]:
    payload = nbs_get(transport, NBS_INDICATORS, {"cid": cid}, "国家统计局指标")
    data = payload.get("data")
    items = data.get("list") if isinstance(data, dict) else data
    if not isinstance(items, list):
        raise DataUnavailable("国家统计局指标未返回列表")
    return items


def catalog_years(node: dict[str, Any]) -> tuple[int, int | None]:
    start = node.get("sdate")
    end = node.get("edate")
    start_year = int(start) if str(start or "").isdigit() else 2000
    end_year = int(end) if str(end or "").isdigit() else None
    name = str(node.get("_name") or "")
    matched = re.search(r"\((\d{4})-(\d{4})\)", name)
    if matched:
        return int(matched.group(1)), int(matched.group(2))
    matched = re.search(r"\((\d{4})-\)", name)
    if matched:
        return int(matched.group(1)), None
    matched = re.search(r"\(-(\d{4})\)", name)
    if matched:
        return start_year, int(matched.group(1))
    return start_year, end_year


def headline_indicator(items: list[dict[str, Any]], title: str) -> str:
    wanted = title.replace(" ", "")
    for item in items:
        shown = str(item.get("i_showname") or item.get("_name") or "").replace(" ", "")
        if shown.startswith(wanted):
            indicator = item.get("_id")
            if indicator:
                return str(indicator)
    raise DataUnavailable(f"国家统计局未找到指标 {title}")


def discover_nbs_series(transport: Requests) -> dict[str, tuple[tuple[str, str, int, int | None], ...]]:
    monthly = nbs_tree(transport, NBS_MONTHLY_ROOT)
    price = next((node for node in monthly if node.get("_name") == "价格指数"), None)
    if price is None:
        raise DataUnavailable("国家统计局月度目录没有价格指数")
    found: dict[str, list[tuple[str, str, int, int | None]]] = {
        key: [] for key in NBS_SERIES_RULES
    }
    for group in nbs_tree(transport, str(price["_id"])):
        group_name = str(group.get("_name") or "")
        children = [group] if group.get("isLeaf") else nbs_tree(transport, str(group["_id"]))
        for child in children:
            child_name = str(child.get("_name") or "")
            if not child.get("isLeaf"):
                continue
            for key, (prefix, marker, title) in NBS_SERIES_RULES.items():
                haystack = f"{group_name} {child_name}"
                if prefix not in haystack or marker not in haystack:
                    continue
                if not child_name.startswith(prefix):
                    continue
                start_year, end_year = catalog_years(child)
                indicator = headline_indicator(
                    nbs_indicators(transport, str(child["_id"])), title
                )
                found[key].append((str(child["_id"]), indicator, start_year, end_year))
    missing = [key for key, rows in found.items() if not rows]
    if missing:
        raise DataUnavailable("国家统计局未找到：" + "、".join(missing))
    return {key: tuple(rows) for key, rows in found.items()}


def load_nbs_series(
    transport: Requests,
) -> dict[str, tuple[tuple[str, str, int, int | None], ...]]:
    try:
        return discover_nbs_series(transport)
    except DataUnavailable as error:
        LOG.warning("国家统计局目录不可用，改用已核对切片：%s", error)
        return NBS_FALLBACK_SERIES


def month_code(year: int, month: int) -> str:
    return f"{year}{month:02d}MM"


def parse_nbs_month(code: object) -> date:
    text = str(code or "")
    if not re.fullmatch(r"\d{6}MM", text):
        raise ValueError(text)
    return date(int(text[:4]), int(text[4:6]), 1)


def parse_nbs_points(payload: dict[str, Any], end: date) -> dict[str, float]:
    rows = payload.get("data")
    if not isinstance(rows, list):
        raise DataUnavailable("国家统计局未返回月度列表")
    points: dict[str, float] = {}
    for item in rows:
        try:
            month = parse_nbs_month(item.get("code"))
        except ValueError as error:
            raise DataUnavailable(f"国家统计局月份无效：{item.get('code')}") from error
        values = item.get("values") or []
        value = numeric(values[0].get("value") if values else None)
        if month > month_end_limit(end) or value is None:
            continue
        key = month.isoformat()
        if key in points:
            raise DataUnavailable(f"{key} 国家统计局记录重复")
        points[key] = value
    return points


def fetch_nbs_points(
    transport: Requests,
    cid: str,
    indicator: str,
    start_year: int,
    end_year: int | None,
    end: date,
) -> dict[str, float]:
    last_year = min(end.year, end_year or end.year)
    if start_year > last_year:
        return {}
    last_month = end.month if last_year == end.year else 12
    payload = {
        "cid": cid,
        "indicatorIds": [indicator],
        "daCatalogId": "",
        "das": [NBS_NATIONAL],
        "showType": "1",
        "dts": [f"{month_code(start_year, 1)}-{month_code(last_year, last_month)}"],
        "rootId": NBS_MONTHLY_ROOT,
    }
    response = transport.post("nbs", NBS_DATA, payload, NBS_HEADERS)
    return parse_nbs_points(nbs_json(response, "国家统计局数据"), end)


def fetch_nbs_history(
    transport: Requests,
    slices: tuple[tuple[str, str, int, int | None], ...],
    end: date,
) -> dict[str, float]:
    points: dict[str, float] = {}
    for cid, indicator, start_year, end_year in slices:
        for month, value in fetch_nbs_points(
            transport, cid, indicator, start_year, end_year, end
        ).items():
            if month in points and points[month] != value:
                raise DataUnavailable(f"{month} 国家统计局切片数值冲突")
            points[month] = value
    return points


def index_to_pct(value: float | None) -> float | None:
    if value is None:
        return None
    return round(value - 100, 1)


def build_cpi_rows(
    yoy_index: dict[str, float],
    mom_index: dict[str, float],
    accumulate: dict[str, float],
) -> list[dict[str, Any]]:
    rows = []
    for month in sorted(yoy_index):
        index_value = yoy_index[month]
        rows.append(
            {
                "month": month,
                "national_index": index_value,
                "national_yoy_pct": index_to_pct(index_value),
                "national_mom_pct": index_to_pct(mom_index.get(month)),
                "national_accumulate_index": accumulate.get(month),
            }
        )
    return rows


def build_ppi_rows(
    yoy_index: dict[str, float], accumulate: dict[str, float]
) -> list[dict[str, Any]]:
    rows = []
    for month in sorted(yoy_index):
        index_value = yoy_index[month]
        rows.append(
            {
                "month": month,
                "index_value": index_value,
                "yoy_pct": index_to_pct(index_value),
                "accumulate_index": accumulate.get(month),
            }
        )
    return rows


def report_rows(payload: dict[str, Any], label: str) -> list[dict[str, Any]]:
    result = payload.get("result")
    data = result.get("data") if isinstance(result, dict) else None
    if not isinstance(data, list):
        raise DataUnavailable(f"{label}未返回月度列表")
    return data


def parse_cpi_history(
    payload: dict[str, Any], end: date
) -> list[dict[str, Any]]:
    rows: dict[str, dict[str, Any]] = {}
    for item in report_rows(payload, "居民消费价格指数"):
        try:
            month = parse_month(item.get("REPORT_DATE"))
        except ValueError as error:
            raise DataUnavailable(
                f"居民消费价格指数月份无效：{item.get('REPORT_DATE')}"
            ) from error
        yoy = numeric(item.get("NATIONAL_SAME"))
        if month > month_end_limit(end) or yoy is None:
            continue
        key = month.isoformat()
        if key in rows:
            raise DataUnavailable(f"{key} 居民消费价格指数记录重复")
        rows[key] = {
            "month": key,
            "national_index": numeric(item.get("NATIONAL_BASE")),
            "national_yoy_pct": yoy,
            "national_mom_pct": numeric(item.get("NATIONAL_SEQUENTIAL")),
            "national_accumulate_index": numeric(item.get("NATIONAL_ACCUMULATE")),
        }
    return [rows[key] for key in sorted(rows)]


def parse_ppi_history(
    payload: dict[str, Any], end: date
) -> list[dict[str, Any]]:
    rows: dict[str, dict[str, Any]] = {}
    for item in report_rows(payload, "工业生产者出厂价格指数"):
        try:
            month = parse_month(item.get("REPORT_DATE"))
        except ValueError as error:
            raise DataUnavailable(
                f"工业生产者出厂价格指数月份无效：{item.get('REPORT_DATE')}"
            ) from error
        yoy = numeric(item.get("BASE_SAME"))
        if month > month_end_limit(end) or yoy is None:
            continue
        key = month.isoformat()
        if key in rows:
            raise DataUnavailable(f"{key} 工业生产者出厂价格指数记录重复")
        rows[key] = {
            "month": key,
            "index_value": numeric(item.get("BASE")),
            "yoy_pct": yoy,
            "accumulate_index": numeric(item.get("BASE_ACCUMULATE")),
        }
    return [rows[key] for key in sorted(rows)]


def parse_money_history(
    payload: dict[str, Any], end: date
) -> list[dict[str, Any]]:
    rows: dict[str, dict[str, Any]] = {}
    for item in report_rows(payload, "货币供应量"):
        try:
            month = parse_month(item.get("REPORT_DATE"))
        except ValueError as error:
            raise DataUnavailable(
                f"货币供应量月份无效：{item.get('REPORT_DATE')}"
            ) from error
        m1_yoy = numeric(item.get("CURRENCY_SAME"))
        m2_yoy = numeric(item.get("BASIC_CURRENCY_SAME"))
        if month > month_end_limit(end) or m1_yoy is None or m2_yoy is None:
            continue
        key = month.isoformat()
        if key in rows:
            raise DataUnavailable(f"{key} 货币供应量记录重复")
        rows[key] = {
            "month": key,
            "m1_amount": numeric(item.get("CURRENCY")),
            "m1_yoy_pct": m1_yoy,
            "m1_mom_pct": numeric(item.get("CURRENCY_SEQUENTIAL")),
            "m2_amount": numeric(item.get("BASIC_CURRENCY")),
            "m2_yoy_pct": m2_yoy,
            "m2_mom_pct": numeric(item.get("BASIC_CURRENCY_SEQUENTIAL")),
        }
    return [rows[key] for key in sorted(rows)]


def fetch_report(transport: Requests, report_name: str) -> dict[str, Any]:
    response = transport.get(
        "eastmoney_macro",
        EASTMONEY_SOURCE,
        {
            "reportName": report_name,
            "columns": "ALL",
            "pageNumber": "1",
            "pageSize": "2000",
            "sortColumns": "REPORT_DATE",
            "sortTypes": "-1",
            "source": "WEB",
            "client": "WEB",
        },
        EASTMONEY_HEADERS,
    )
    payload = response.json()
    if not isinstance(payload, dict):
        raise DataUnavailable(f"{report_name}返回内容不是 JSON 对象")
    return payload


def parse_pboc_month(value: object) -> date | None:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    if isinstance(value, datetime):
        return date(value.year, value.month, 1)
    if isinstance(value, date):
        return value.replace(day=1)
    if isinstance(value, (int, float)):
        year = int(value)
        if not 1990 <= year <= 2100:
            return None
        fraction = abs(float(value) - year)
        month = int(round(fraction * 100))
        if 1 <= month <= 12:
            return date(year, month, 1)
        return None
    text = str(value).strip()
    if not MONTH_TOKEN.fullmatch(text):
        return None
    year_text, month_text = text.split(".", 1)
    month = int(month_text)
    if month_text == "1":
        month = 10
    if not 1 <= month <= 12:
        return None
    return date(int(year_text), month, 1)


def cell_text(value: object) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    return str(value).replace("\xa0", " ").strip()


def frame_from_pboc(content: bytes, url: str) -> pd.DataFrame:
    lower = url.lower()
    if lower.endswith((".xls", ".xlsx")):
        return pd.read_excel(BytesIO(content), header=None)
    tables = pd.read_html(StringIO(decode_html(content)))
    if not tables:
        raise DataUnavailable(f"人民银行货币供应量表无法解析：{url}")
    return tables[0]


def month_columns(frame: pd.DataFrame) -> dict[int, date]:
    for _, row in frame.iterrows():
        found = {}
        for index, value in row.items():
            month = parse_pboc_month(value)
            if month is not None:
                found[int(index)] = month
        if found:
            return found
    raise DataUnavailable("人民银行货币供应量表没有月份表头")


def row_amount(row: pd.Series, columns: dict[int, date]) -> dict[str, float]:
    values = {}
    for index, month in columns.items():
        amount = numeric(row.iloc[index] if index < len(row) else None)
        if amount is not None:
            values[month.isoformat()] = amount
    return values


def find_money_row(frame: pd.DataFrame, marker: str) -> pd.Series:
    for _, row in frame.iterrows():
        text = " ".join(cell_text(value) for value in row.tolist()[:4])
        if marker not in text:
            continue
        if marker in {"货币 Money", "货币"} and (
            "准货币" in text or "Quasi" in text or "M2" in text
        ):
            continue
        return row
    raise DataUnavailable(f"人民银行货币供应量表没有 {marker}")


def find_money_series(frame: pd.DataFrame, markers: tuple[str, ...]) -> pd.Series:
    last_error: Exception | None = None
    for marker in markers:
        try:
            return find_money_row(frame, marker)
        except DataUnavailable as error:
            last_error = error
    raise DataUnavailable(str(last_error) if last_error else "人民银行货币供应量表缺行")


def parse_m1_restatement(frame: pd.DataFrame) -> tuple[dict[str, float], dict[str, float]]:
    note = " ".join(
        cell_text(value) for value in frame.astype(str).to_numpy().ravel()
    )
    if "可比口径" not in note and "新修订的狭义货币" not in note:
        return {}, {}
    columns: dict[int, date] = {}
    balances: dict[str, float] = {}
    yoy: dict[str, float] = {}
    seen_note = False
    for _, row in frame.iterrows():
        label = " ".join(cell_text(value) for value in row.tolist()[:4])
        if "可比口径" in label or "新修订的狭义货币" in label:
            seen_note = True
            columns = {}
            continue
        if not seen_note:
            continue
        months = {}
        for index, value in row.items():
            month = parse_pboc_month(value)
            if month is not None:
                months[int(index)] = month
        if months:
            columns = months
            continue
        if columns and "余额" in label:
            balances = row_amount(row, columns)
            continue
        if columns and "同比增速" in label:
            for index, month in columns.items():
                rate = numeric(row.iloc[index] if index < len(row) else None)
                if rate is None:
                    continue
                yoy[month.isoformat()] = (
                    round(rate * 100, 1) if abs(rate) < 1 else round(rate, 1)
                )
    return balances, yoy


def pboc_table_title(frame: pd.DataFrame) -> str:
    return " ".join(
        cell_text(value)
        for row in frame.head(6).itertuples(index=False)
        for value in row
    )


def pboc_table_is_survey(frame: pd.DataFrame) -> bool:
    title = pboc_table_title(frame)
    survey = "货币概览" in title or "Monetary Survey" in title
    supply = "货币供应" in title or "Money Supply" in title
    return survey and not supply


def parse_pboc_money_table(frame: pd.DataFrame) -> dict[str, dict[str, float]]:
    title = pboc_table_title(frame)
    if (
        "货币供应" not in title
        and "Money Supply" not in title
        and "货币概览" not in title
        and "Monetary Survey" not in title
    ):
        raise DataUnavailable("人民银行文件不是货币供应量表")
    columns = month_columns(frame)
    m2 = row_amount(
        find_money_series(frame, ("M2", "货币和准货币", "Money & Quasi")),
        columns,
    )
    m1 = row_amount(
        find_money_series(frame, ("M1", "狭义货币", "货币 Money")),
        columns,
    )
    restated_m1, restated_yoy = parse_m1_restatement(frame)
    rows: dict[str, dict[str, float]] = {}
    for month in sorted(set(m1) | set(m2) | set(restated_m1)):
        rows[month] = {
            "m1_amount": restated_m1.get(month, m1.get(month)),
            "m2_amount": m2.get(month),
        }
        if month in restated_yoy:
            rows[month]["m1_yoy_pct"] = restated_yoy[month]
    return rows


def year_links(html: str, base: str) -> dict[int, str]:
    links = {}
    for href, year in YEAR_LINK.findall(html):
        links[int(year)] = absolute_url(base, href)
    return links


def file_links(window: str, base: str) -> list[str]:
    links = []
    for href in HREF_LINK.findall(window):
        lower = href.lower()
        if lower.endswith((".htm", ".html", ".xls", ".xlsx")):
            links.append(absolute_url(base, href))
    return list(dict.fromkeys(links))


def money_file_links(html: str, base: str) -> list[str]:
    links = []
    for attrs, text in ANCHOR_LINK.findall(html):
        title = TITLE_ATTR.search(attrs)
        label = f"{title.group(1) if title else ''} {re.sub('<[^>]+>', '', text)}"
        href = HREF_LINK.search(attrs)
        if href and ("货币供应" in label or "货币概览" in label):
            links.append(absolute_url(base, href.group(1)))
    if not links:
        marker = html.find("货币供应")
        if marker < 0:
            marker = html.find("货币概览")
        if marker < 0:
            raise DataUnavailable("人民银行页面没有货币供应量文件")
        row_start = html.rfind("<tr", 0, marker)
        row_end = html.find("</tr>", marker)
        window = (
            html[row_start:row_end]
            if row_start >= 0 and row_end >= 0
            else html[marker : marker + 800]
        )
        links = file_links(window, base)
    links = [
        link
        for link in dict.fromkeys(links)
        if link.lower().endswith((".htm", ".html", ".xls", ".xlsx"))
    ]
    if not links:
        raise DataUnavailable("人民银行页面没有货币供应量文件")
    return sorted(
        links,
        key=lambda item: (
            0
            if re.search(r"s(?:07|14)\.html?$", item, re.I)
            else 1,
            0 if item.lower().endswith(".xlsx") else 1 if item.lower().endswith(".xls") else 2,
        ),
    )


def pboc_file_candidates(url: str) -> list[str]:
    candidates = [url]
    if url.startswith("https://"):
        candidates.append("http://" + url[len("https://") :])
    elif url.startswith("http://"):
        candidates.append("https://" + url[len("http://") :])
    extra = []
    for candidate in candidates:
        if re.search(r"s07\.html?$", candidate, re.I):
            extra.append(re.sub(r"s07(\.html?)$", r"S07\1", candidate, flags=re.I))
            extra.append(re.sub(r"S07(\.html?)$", r"s07\1", candidate, flags=re.I))
    return list(dict.fromkeys(candidates + extra))


def fetch_pboc_file(transport: Requests, url: str) -> bytes:
    last_error: Exception | None = None
    for candidate in pboc_file_candidates(url):
        for _attempt in range(5):
            try:
                return transport.get("pboc", candidate, headers=PBOC_HEADERS).content
            except DataUnavailable as error:
                last_error = error
                time.sleep(1)
    raise DataUnavailable(f"人民银行文件无法下载：{url}：{last_error}")


def overview_url(html: str, base: str) -> str | None:
    matched = re.search(r'href=["\']([^"\']+)["\'][^>]*>\s*货币统计概览', html)
    if matched:
        return absolute_url(base, matched.group(1))
    return None


def fetch_pboc_year(
    transport: Requests, year_url: str
) -> tuple[dict[str, dict[str, float]], bool]:
    year_html = decode_html(transport.get("pboc", year_url, headers=PBOC_HEADERS).content)
    page_url = overview_url(year_html, year_url) or year_url
    page_html = (
        year_html
        if page_url == year_url
        else decode_html(transport.get("pboc", page_url, headers=PBOC_HEADERS).content)
    )
    last_error: Exception | None = None
    for file_url in money_file_links(page_html, page_url):
        try:
            content = fetch_pboc_file(transport, file_url)
            frame = frame_from_pboc(content, file_url)
            return parse_pboc_money_table(frame), pboc_table_is_survey(frame)
        except (DataUnavailable, ValueError, pd.errors.ParserError) as error:
            last_error = error
            LOG.warning("人民银行货币供应文件无法解析 %s：%s", file_url, error)
    raise DataUnavailable(f"人民银行货币供应量无法解析：{last_error}")


def previous_month(month: date) -> date:
    if month.month == 1:
        return date(month.year - 1, 12, 1)
    return date(month.year, month.month - 1, 1)


def growth_pct(current: float | None, base: float | None) -> float | None:
    if current is None or base in (None, 0):
        return None
    return (current / base - 1) * 100


def build_money_rows(
    balances: dict[str, dict[str, float]], end: date
) -> list[dict[str, Any]]:
    rows = []
    for key in sorted(balances):
        month = date.fromisoformat(key)
        if month > month_end_limit(end):
            continue
        item = balances[key]
        year_ago = balances.get(date(month.year - 1, month.month, 1).isoformat(), {})
        prior = balances.get(previous_month(month).isoformat(), {})
        m1_yoy = item.get("m1_yoy_pct")
        if m1_yoy is None:
            computed = growth_pct(item.get("m1_amount"), year_ago.get("m1_amount"))
            m1_yoy = None if computed is None else round(computed, 1)
        m2_yoy = item.get("m2_yoy_pct")
        if m2_yoy is None:
            computed = growth_pct(item.get("m2_amount"), year_ago.get("m2_amount"))
            m2_yoy = None if computed is None else round(computed, 1)
        if m1_yoy is None or m2_yoy is None:
            continue
        comparable_m1 = (
            month != date(2024, 1, 1)
            and item.get("m1_amount") is not None
            and prior.get("m1_amount") is not None
        )
        rows.append(
            {
                "month": key,
                "m1_amount": item.get("m1_amount"),
                "m1_yoy_pct": m1_yoy,
                "m1_mom_pct": (
                    None
                    if not comparable_m1
                    else growth_pct(item.get("m1_amount"), prior.get("m1_amount"))
                ),
                "m2_amount": item.get("m2_amount"),
                "m2_yoy_pct": m2_yoy,
                "m2_mom_pct": growth_pct(item.get("m2_amount"), prior.get("m2_amount")),
            }
        )
    return rows


def compact_html_text(html: str) -> str:
    text = unescape(re.sub(r"<[^>]+>", "", html))
    return re.sub(r"\s+", "", text)


def report_month_text(text: str) -> str:
    return COMPACT_DATETIME.sub("", text)


def signed_pct(direction: str, value: str) -> float:
    number = float(value)
    return -number if direction == "下降" else number


def trillion_to_yi(value: str) -> float:
    return round(float(value) * 10000, 2)


def report_month_from_title(title: str) -> date | None:
    matched = REPORT_YEAR_MONTH.search(title)
    if matched and "金融统计数据报告" in title:
        return date(int(matched.group(1)), int(matched.group(2)), 1)
    matched = REPORT_YEAR_ONLY.search(title)
    if matched:
        return date(int(matched.group(1)), 12, 1)
    matched = REPORT_HALF.search(title)
    if matched:
        return date(int(matched.group(1)), 6, 1)
    matched = REPORT_QUARTER.search(title)
    if matched:
        return date(int(matched.group(1)), QUARTER_MONTH[matched.group(2)], 1)
    matched = REPORT_Q1.search(title)
    if matched:
        return date(int(matched.group(1)), 3, 1)
    matched = REPORT_Q3.search(title)
    if matched:
        return date(int(matched.group(1)), 9, 1)
    matched = REPORT_YEAR_MONTH.search(title)
    if matched:
        return date(int(matched.group(1)), int(matched.group(2)), 1)
    return None


def report_month_from_body(text: str) -> date | None:
    cleaned = report_month_text(text)
    matched = BODY_YEAR_MONTH_END.search(cleaned)
    if matched:
        return date(int(matched.group(1)), int(matched.group(2)), 1)
    matched = BODY_YEAR_END.search(cleaned)
    if matched:
        return date(int(matched.group(1)), 12, 1)
    return None


def report_priority(title: str) -> int:
    if re.search(r"\d{1,2}月金融统计数据报告", title) or REPORT_YEAR_ONLY.search(title):
        return 0
    if REPORT_YEAR_MONTH.search(title):
        return 1
    return 2


def report_published_on(html: str) -> date | None:
    text = compact_html_text(html)
    matched = ARTICLE_PUBLISHED.search(text)
    if matched:
        return date.fromisoformat(matched.group(1))
    dates = [
        date.fromisoformat(item)
        for item in HTML_DATE.findall(html)
        if 1999 <= int(item[:4]) <= 2100
    ]
    return min(dates) if dates else None


def report_month_from_published(html: str, text: str) -> date | None:
    published = report_published_on(html)
    ended = BODY_MONTH_END.search(report_month_text(text))
    if published is None or ended is None:
        return None
    month = int(ended.group(1))
    if not 1 <= month <= 12:
        return None
    year = published.year - 1 if month > published.month else published.year
    return date(year, month, 1)


def parse_pboc_report_money(title: str, html: str) -> tuple[date, dict[str, float]] | None:
    text = compact_html_text(html)
    m2 = M2_REPORT.search(text)
    m1 = M1_REPORT.search(text)
    if m2 is None or m1 is None:
        return None
    month = (
        report_month_from_title(title)
        or report_month_from_body(text)
        or report_month_from_published(html, text)
    )
    if month is None:
        year = REPORT_TITLE_YEAR.search(title)
        ended = BODY_MONTH_END.search(report_month_text(text))
        if year and ended and 1 <= int(ended.group(1)) <= 12:
            month = date(int(year.group(1)), int(ended.group(1)), 1)
    if month is None:
        return None
    return month, {
        "m1_amount": trillion_to_yi(m1.group(1)),
        "m1_yoy_pct": signed_pct(m1.group(2), m1.group(3)),
        "m2_amount": trillion_to_yi(m2.group(1)),
        "m2_yoy_pct": signed_pct(m2.group(2), m2.group(3)),
    }


def report_listing_urls(html: str, base: str) -> list[str]:
    urls = [base]
    found = REPORT_PAGE.findall(html)
    last = REPORT_LAST_PAGE.search(html)
    if last:
        found.extend(REPORT_PAGE.findall(last.group(1)))
    pages = [int(number) for _prefix, number in found]
    prefix = found[0][0] if found else "11871"
    folder = base.rsplit("/", 1)[0]
    for number in range(2, (max(pages) if pages else 1) + 1):
        urls.append(f"{folder}/{prefix}-{number}.html")
    return list(dict.fromkeys(urls))


def report_article_links(html: str, base: str) -> list[tuple[str, str]]:
    links = []
    for attrs, text in ANCHOR_LINK.findall(html):
        title = unescape(re.sub(r"<[^>]+>", "", text)).strip()
        href = HREF_LINK.search(attrs)
        if not href or not title or REPORT_SKIP.search(title):
            continue
        if not REPORT_TITLE.search(title):
            continue
        links.append((title, absolute_url(base, href.group(1))))
    return links


def fetch_pboc_report_history(
    transport: Requests, years: set[int]
) -> dict[str, dict[str, float]]:
    articles: list[tuple[str, str]] = []
    for listing in PBOC_REPORT_LISTINGS:
        index_html = decode_html(
            transport.get("pboc", listing, headers=PBOC_HEADERS).content
        )
        for page_url in report_listing_urls(index_html, listing):
            page_html = (
                index_html
                if page_url == listing
                else decode_html(
                    transport.get("pboc", page_url, headers=PBOC_HEADERS).content
                )
            )
            articles.extend(report_article_links(page_html, page_url))
    found: dict[str, tuple[int, dict[str, float]]] = {}
    seen = set()
    for title, url in articles:
        if url in seen:
            continue
        seen.add(url)
        hinted = report_month_from_title(title)
        if hinted is not None and hinted.year not in years:
            continue
        html = decode_html(transport.get("pboc", url, headers=PBOC_HEADERS).content)
        parsed = parse_pboc_report_money(title, html)
        if parsed is None:
            continue
        month, item = parsed
        if month.year not in years:
            continue
        key = month.isoformat()
        priority = report_priority(title)
        current = found.get(key)
        if current is None or priority < current[0]:
            found[key] = (priority, item)
    return {month: item for month, (_priority, item) in found.items()}


def merge_money_balances(
    balances: dict[str, dict[str, float]], incoming: dict[str, dict[str, float]]
) -> None:
    for month, item in incoming.items():
        current = balances.get(month, {})
        merged = dict(current)
        for field, value in item.items():
            if value is not None:
                merged[field] = value
        balances[month] = merged


def overlay_published_yoy(
    balances: dict[str, dict[str, float]], reports: dict[str, dict[str, float]]
) -> None:
    for month, item in reports.items():
        current = balances.get(month)
        if current is None:
            continue
        if item.get("m2_yoy_pct") is not None:
            current["m2_yoy_pct"] = item["m2_yoy_pct"]
        restated_m1 = month.startswith("2024-") and current.get("m1_yoy_pct") is not None
        if item.get("m1_yoy_pct") is not None and not restated_m1:
            current["m1_yoy_pct"] = item["m1_yoy_pct"]


def drop_copied_months(balances: dict[str, dict[str, float]]) -> None:
    months = sorted(balances)
    copied = []
    for index, current in enumerate(months):
        if index == 0:
            continue
        right = balances[current]
        previous = balances[months[index - 1]]
        same_as_previous = (
            previous.get("m1_amount") is not None
            and previous.get("m1_amount") == right.get("m1_amount")
            and previous.get("m2_amount") == right.get("m2_amount")
        )
        same_as_earlier = False
        if index >= 2:
            earlier = balances[months[index - 2]]
            same_as_earlier = (
                earlier.get("m1_amount") is not None
                and earlier.get("m1_amount") == right.get("m1_amount")
                and earlier.get("m2_amount") == right.get("m2_amount")
                and previous.get("m1_amount") != right.get("m1_amount")
            )
        if same_as_previous or same_as_earlier:
            copied.append(current)
    for month in copied:
        LOG.warning("人民银行 %s 余额与相邻月份重复，视为缺测", month)
        del balances[month]


def parse_sina_month(value: object) -> date:
    text = str(value or "").strip()
    year_text, month_text = text.split(".", 1)
    return date(int(year_text), int(month_text), 1)


def parse_sina_money_history(
    frame: pd.DataFrame, end: date
) -> list[dict[str, Any]]:
    rows: dict[str, dict[str, Any]] = {}
    for item in frame.to_dict("records"):
        try:
            month = parse_sina_month(item.get("统计时间"))
        except (TypeError, ValueError):
            continue
        if month > month_end_limit(end):
            continue
        m1_amount = numeric(item.get("货币(狭义货币M1)"))
        m2_amount = numeric(item.get("货币和准货币（广义货币M2）"))
        if m1_amount is None and m2_amount is None:
            continue
        rows[month.isoformat()] = {
            "month": month.isoformat(),
            "m1_amount": m1_amount,
            "m1_yoy_pct": numeric(item.get("货币(狭义货币M1)同比增长")),
            "m2_amount": m2_amount,
            "m2_yoy_pct": numeric(item.get("货币和准货币（广义货币M2）同比增长")),
        }
    return [rows[key] for key in sorted(rows)]


def fetch_sina_money_history(
    transport: Requests, end: date
) -> dict[str, dict[str, float]]:
    frame = transport.call("sina", ak.macro_china_money_supply_sina)
    return {
        row["month"]: {
            "m1_amount": row.get("m1_amount"),
            "m2_amount": row.get("m2_amount"),
        }
        for row in parse_sina_money_history(frame, end)
        if "1999-01-01" <= row["month"] < "2024-01-01"
    }


def replace_survey_balances(
    balances: dict[str, dict[str, float]],
    survey_months: set[str],
    incoming: dict[str, dict[str, float]],
) -> None:
    for month in survey_months:
        item = incoming.get(month)
        if item is None:
            continue
        current = balances.setdefault(month, {})
        if item.get("m1_amount") is not None:
            current["m1_amount"] = item["m1_amount"]
        if item.get("m2_amount") is not None:
            current["m2_amount"] = item["m2_amount"]


def eastmoney_money_balances(
    rows: list[dict[str, Any]],
) -> dict[str, dict[str, float]]:
    balances = {}
    for row in rows:
        balances[row["month"]] = {
            "m1_amount": row.get("m1_amount"),
            "m1_yoy_pct": row.get("m1_yoy_pct"),
            "m2_amount": row.get("m2_amount"),
            "m2_yoy_pct": row.get("m2_yoy_pct"),
        }
    return balances


def fill_missing_months(
    balances: dict[str, dict[str, float]], incoming: dict[str, dict[str, float]]
) -> None:
    for month, item in incoming.items():
        if month not in balances:
            balances[month] = dict(item)


def incomplete_years(
    balances: dict[str, dict[str, float]], years: list[int], end: date
) -> set[int]:
    if not balances:
        return set(years)
    first = min(balances)
    last_needed = min(max(balances), month_end_limit(end).isoformat())
    missing = set()
    for year in years:
        present = [
            month
            for month in sorted(balances)
            if month.startswith(f"{year}-") and first <= month <= last_needed
        ]
        if not present:
            if f"{year}-12-01" >= first and f"{year}-01-01" <= last_needed:
                missing.add(year)
            continue
        start = date.fromisoformat(present[0])
        stop = date.fromisoformat(present[-1])
        cursor = start
        while cursor <= stop:
            if cursor.isoformat() not in balances:
                missing.add(year)
                break
            cursor = (
                date(cursor.year + 1, 1, 1)
                if cursor.month == 12
                else date(cursor.year, cursor.month + 1, 1)
            )
    return missing


def load_pboc_year(
    transport: Requests, year: int, year_url: str
) -> tuple[dict[str, dict[str, float]], bool] | None:
    LOG.info("Loading PBOC money supply %s", year)
    try:
        return fetch_pboc_year(transport, year_url)
    except DataUnavailable as error:
        LOG.warning("人民银行 %s 年货币供应量表不可用：%s", year, error)
        return None


def fetch_pboc_history(transport: Requests, end: date) -> list[dict[str, Any]]:
    index_html = decode_html(
        transport.get("pboc", PBOC_STATS, headers=PBOC_HEADERS).content
    )
    years = year_links(index_html, PBOC_STATS)
    if not years:
        raise DataUnavailable("人民银行统计数据页没有年度入口")
    balances: dict[str, dict[str, float]] = {}
    survey_months: set[str] = set()
    missing_years: set[int] = set()
    wanted_years = [
        year for year in sorted(years) if 1999 <= year <= end.year
    ]

    def absorb(year: int, loaded: tuple[dict[str, dict[str, float]], bool]) -> None:
        yearly, survey = loaded
        merge_money_balances(balances, yearly)
        if survey:
            survey_months.update(yearly)

    for year in wanted_years:
        yearly = load_pboc_year(transport, year, years[year])
        if yearly is None:
            missing_years.add(year)
            continue
        absorb(year, yearly)
    if missing_years:
        still_missing: set[int] = set()
        for year in sorted(missing_years):
            yearly = load_pboc_year(transport, year, years[year])
            if yearly is None:
                still_missing.add(year)
                continue
            absorb(year, yearly)
        missing_years = still_missing
    drop_copied_months(balances)
    survey_months.intersection_update(balances)
    sina: dict[str, dict[str, float]] = {}
    try:
        sina = fetch_sina_money_history(transport, end)
    except DataUnavailable as error:
        LOG.warning("新浪货币供应量回补未完成：%s", error)
    replace_survey_balances(balances, survey_months, sina)
    fill_missing_months(
        balances,
        {
            month: item
            for month, item in sina.items()
            if "1999-01-01" <= month < "2024-01-01"
        },
    )
    eastmoney_rows: list[dict[str, Any]] = []
    try:
        eastmoney_rows = parse_money_history(
            fetch_report(transport, "RPT_ECONOMY_CURRENCY_SUPPLY"), end
        )
    except DataUnavailable as error:
        LOG.warning("东方财富货币供应量回补未完成：%s", error)
    eastmoney = eastmoney_money_balances(eastmoney_rows)
    fill_missing_months(balances, eastmoney)
    overlay_published_yoy(balances, eastmoney)
    hole_years = incomplete_years(balances, wanted_years, end) | missing_years
    report_years = hole_years | {year for year in wanted_years if year < 2008}
    if report_years:
        reports = fetch_pboc_report_history(transport, report_years)
        fill_missing_months(balances, reports)
        overlay_published_yoy(balances, reports)
        missing_years = incomplete_years(balances, wanted_years, end)
        if missing_years:
            LOG.warning(
                "货币供应量仍缺月份的年份：%s",
                "、".join(str(year) for year in sorted(missing_years)),
            )
    rows = build_money_rows(balances, end)
    if not rows:
        raise DataUnavailable("货币供应量没有可写入的记录")
    return rows


def compare_series(
    label: str,
    official: list[dict[str, Any]],
    check: list[dict[str, Any]],
    fields: tuple[tuple[str, float], ...],
) -> None:
    checked = {row["month"]: row for row in check}
    mismatches = 0
    compared = 0
    for row in official:
        other = checked.get(row["month"])
        if other is None:
            continue
        compared += 1
        for field, tolerance in fields:
            left = row.get(field)
            right = other.get(field)
            if left is None or right is None:
                continue
            if abs(float(left) - float(right)) > tolerance:
                mismatches += 1
                if mismatches <= 8:
                    LOG.warning(
                        "%s %s %s 官方值 %s，东方财富 %s",
                        label,
                        row["month"],
                        field,
                        left,
                        right,
                    )
                break
    LOG.info("%s 与东方财富核对 %s 个月，差异 %s 个月", label, compared, mismatches)


def check_eastmoney(
    transport: Requests,
    end: date,
    cpi_rows: list[dict[str, Any]],
    ppi_rows: list[dict[str, Any]],
    money_rows: list[dict[str, Any]],
) -> None:
    try:
        compare_series(
            "居民消费价格指数",
            cpi_rows,
            parse_cpi_history(fetch_report(transport, "RPT_ECONOMY_CPI"), end),
            (("national_yoy_pct", 0.15), ("national_index", 0.15)),
        )
        compare_series(
            "工业生产者出厂价格指数",
            ppi_rows,
            parse_ppi_history(fetch_report(transport, "RPT_ECONOMY_PPI"), end),
            (("yoy_pct", 0.15), ("index_value", 0.15)),
        )
        compare_series(
            "货币供应量",
            money_rows,
            parse_money_history(
                fetch_report(transport, "RPT_ECONOMY_CURRENCY_SUPPLY"), end
            ),
            (("m1_amount", 1.0), ("m2_amount", 1.0), ("m1_yoy_pct", 0.15), ("m2_yoy_pct", 0.15)),
        )
    except DataUnavailable as error:
        LOG.warning("东方财富核对未完成：%s", error)


def table_span(
    database: ExchangeDatabase, table: str
) -> tuple[str | None, str | None, int]:
    with database.connect() as connection:
        row = connection.execute(
            f"""
            SELECT MIN(month) AS first_month, MAX(month) AS last_month, COUNT(*) AS n
            FROM {table}
            """
        ).fetchone()
    return row["first_month"], row["last_month"], row["n"]


def ingest_cn_macro(
    database: ExchangeDatabase,
    transport: Requests,
    end: date,
    refresh: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    del refresh, now
    database.ensure_table(CPI_TABLE, CPI_COLUMNS)
    database.ensure_table(PPI_TABLE, PPI_COLUMNS)
    database.ensure_table(MONEY_TABLE, MONEY_COLUMNS)
    LOG.info("Loading China CPI, PPI, M1 and M2 through %s", end)
    series = load_nbs_series(transport)
    cpi_rows = build_cpi_rows(
        fetch_nbs_history(transport, series["cpi_yoy"], end),
        fetch_nbs_history(transport, series["cpi_mom"], end),
        fetch_nbs_history(transport, series["cpi_accumulate"], end),
    )
    ppi_rows = build_ppi_rows(
        fetch_nbs_history(transport, series["ppi_yoy"], end),
        fetch_nbs_history(transport, series["ppi_accumulate"], end),
    )
    money_rows = fetch_pboc_history(transport, end)
    if not cpi_rows:
        raise DataUnavailable("居民消费价格指数没有可写入的记录")
    if not ppi_rows:
        raise DataUnavailable("工业生产者出厂价格指数没有可写入的记录")
    check_eastmoney(transport, end, cpi_rows, ppi_rows, money_rows)
    upserted = (
        database.upsert(CPI_TABLE, cpi_rows, ("month",))
        + database.upsert(PPI_TABLE, ppi_rows, ("month",))
        + database.upsert(MONEY_TABLE, money_rows, ("month",))
    )
    with database.connect() as connection:
        connection.execute(
            f"DELETE FROM {MONEY_TABLE} WHERE month < ?",
            (money_rows[0]["month"],),
        )
        connection.execute(
            f"DELETE FROM {MONEY_TABLE} WHERE month > ?",
            (money_rows[-1]["month"],),
        )
        official_months = {row["month"] for row in money_rows}
        stale = [
            row["month"]
            for row in connection.execute(f"SELECT month FROM {MONEY_TABLE}")
            if row["month"] not in official_months
        ]
        connection.executemany(
            f"DELETE FROM {MONEY_TABLE} WHERE month = ?",
            [(month,) for month in stale],
        )
    spans = [
        table_span(database, CPI_TABLE),
        table_span(database, PPI_TABLE),
        table_span(database, MONEY_TABLE),
    ]
    first_months = [item[0] for item in spans if item[0]]
    last_months = [item[1] for item in spans if item[1]]
    count = sum(item[2] for item in spans)
    if not first_months or count == 0:
        raise DataUnavailable("居民消费价格、工业生产者出厂价格和货币供应量没有可写入的记录")
    return {
        "dataset": "cn-macro",
        "table": f"{CPI_TABLE},{PPI_TABLE},{MONEY_TABLE}",
        "database": str(database.path),
        "start": min(first_months),
        "end": max(last_months),
        "rows": count,
        "upserted": upserted,
    }
