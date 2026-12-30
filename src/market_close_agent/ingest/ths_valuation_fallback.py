"""Self-computed PE-TTM and PB fallback when Tonghuashun valuation is unavailable.

Uses the same latest-session snapshot approach as the CSI 1000 self-computed
PE: official constituents, Eastmoney total market value, TTM parent profit
and latest reported equity. Negative TTM profits stay in the PE denominator.
A missed session cannot be backfilled from a later snapshot.
"""

import logging
from datetime import date

from ..models import DataUnavailable
from ..providers import Requests, numeric
from .index_pe_ttm_self import (
    CSI_HEADERS,
    EASTMONEY_HEADERS,
    MIN_COVERAGE,
    PROFIT_BATCH,
    fetch_market_values,
    fetch_profits,
    parse_constituents,
    profit_reports,
)
from .ths_valuation import ThsIndex

LOG = logging.getLogger(__name__)
CSI_CONS = (
    "https://oss-ch.csindex.com.cn/static/html/csindex/public/uploads/"
    "file/autofile/cons/{code}cons.xls"
)
CNI_CONS = "https://www.cnindex.com.cn/sample-detail/download"
CNI_HEADERS = {"Referer": "https://www.cnindex.com.cn/"}
CNI_CODES = frozenset({"399001", "399006"})
EQUITY_SOURCE = "https://datacenter-web.eastmoney.com/api/data/v1/get"


def parse_cni_constituents(content: bytes) -> tuple[date, list[str]]:
    """Return (file date, constituent codes) from a CNI sample workbook."""
    try:
        import xlrd
    except ImportError as error:  # pragma: no cover - akshare dependency
        raise DataUnavailable("缺少 xlrd，无法解析国证成分股文件") from error
    try:
        sheet = xlrd.open_workbook(file_contents=content).sheet_by_index(0)
    except Exception as error:
        raise DataUnavailable(f"国证成分股文件解析失败：{error}") from error
    header = [str(sheet.cell_value(0, col)).strip() for col in range(sheet.ncols)]
    try:
        date_col = header.index("日期")
        code_col = header.index("样本代码")
    except ValueError as error:
        raise DataUnavailable("国证成分股文件缺少日期或样本代码列") from error
    codes: list[str] = []
    file_date: date | None = None
    for row in range(1, sheet.nrows):
        raw_date = str(sheet.cell_value(row, date_col)).strip()[:10]
        code = str(sheet.cell_value(row, code_col)).strip().zfill(6)
        if len(code) != 6 or not code.isdigit():
            continue
        try:
            file_date = date.fromisoformat(raw_date)
        except ValueError:
            continue
        if code not in codes:
            codes.append(code)
    if file_date is None or not codes:
        raise DataUnavailable("国证成分股文件没有可用的成分股记录")
    return file_date, codes


def load_constituents(
    transport: Requests, index: ThsIndex, trade_date: date,
) -> tuple[date, list[str]]:
    if index.code in CNI_CODES:
        payload = transport.get(
            "cnindex",
            CNI_CONS,
            {"indexcode": index.code, "dateStr": trade_date.strftime("%Y-%m")},
            CNI_HEADERS,
        )
        return parse_cni_constituents(payload.content)
    payload = transport.get(
        "csindex", CSI_CONS.format(code=index.code), None, CSI_HEADERS
    )
    return parse_constituents(payload.content)


def fetch_equity(
    transport: Requests, codes: list[str], report_date: date
) -> dict[str, float]:
    values: dict[str, float] = {}
    for offset in range(0, len(codes), PROFIT_BATCH):
        batch = codes[offset:offset + PROFIT_BATCH]
        quoted = ",".join(f'"{code}"' for code in batch)
        payload = transport.get(
            "eastmoney",
            EQUITY_SOURCE,
            {
                "pageSize": "500",
                "pageNumber": "1",
                "reportName": "RPT_DMSK_FN_BALANCE",
                "columns": "SECURITY_CODE,TOTAL_EQUITY,REPORT_DATE",
                "filter": (
                    f"(REPORT_DATE='{report_date.isoformat()}')"
                    f"(SECURITY_CODE in ({quoted}))"
                ),
            },
            EASTMONEY_HEADERS,
        ).json()
        rows = (payload.get("result") or {}).get("data") or []
        for item in rows:
            equity = numeric(item.get("TOTAL_EQUITY"))
            if equity is not None:
                values[str(item.get("SECURITY_CODE") or "").zfill(6)] = equity
    return values


def compute_fallback_valuation(
    transport: Requests, index: ThsIndex, trade_date: date,
) -> tuple[float, float]:
    """Return (PE-TTM, PB) for one index on ``trade_date`` from a close snapshot."""
    LOG.info("自算%s %s 的 PE-TTM / PB", index.name, trade_date)
    file_date, codes = load_constituents(transport, index, trade_date)
    if file_date > trade_date:
        raise DataUnavailable(
            f"{index.name} 成分股文件日期 {file_date} 晚于估值日 {trade_date}"
        )
    latest, prior_annual, prior_same = profit_reports(trade_date)
    market_values = fetch_market_values(transport, codes)
    cumulative = fetch_profits(transport, codes, latest)
    if prior_annual is None:
        ttm_profits = dict(cumulative)
    else:
        annual = fetch_profits(transport, codes, prior_annual)
        same = fetch_profits(transport, codes, prior_same)
        ttm_profits = {
            code: cumulative[code] + annual[code] - same[code]
            for code in codes
            if code in cumulative and code in annual and code in same
        }
    equity = fetch_equity(transport, codes, latest)
    covered = [
        code for code in codes
        if code in market_values and code in ttm_profits and code in equity
    ]
    if len(covered) < MIN_COVERAGE * len(codes):
        raise DataUnavailable(
            f"{index.name} 自算覆盖不足：{len(covered)}/{len(codes)} 只，不写入不完整数据"
        )
    total_cap = sum(market_values[code] for code in covered)
    total_profit = sum(ttm_profits[code] for code in covered)
    total_equity = sum(equity[code] for code in covered)
    if total_profit <= 0 or total_equity <= 0:
        raise DataUnavailable(
            f"{index.name} 自算分母无效：利润 {total_profit}，净资产 {total_equity}"
        )
    pe_ttm = total_cap / total_profit
    pb_mrq = total_cap / total_equity
    LOG.info(
        "自算%s %s 完成：覆盖 %s/%s，PE %.4f，PB %.4f",
        index.name, trade_date, len(covered), len(codes), pe_ttm, pb_mrq,
    )
    return pe_ttm, pb_mrq
