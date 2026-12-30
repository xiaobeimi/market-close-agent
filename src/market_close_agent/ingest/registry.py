"""Dataset registry for official-data ingestion jobs."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

from ..models import DataUnavailable
from ..providers import Requests
from .a_share_market import (
    ingest_a_share_float_cap,
    ingest_a_share_market,
    ingest_a_share_turnover,
)
from .cffex_futures import CONTRACTS, ingest_cffex_futures
from .cni_valuation import TABLE as CNI_TABLE, ingest_cni_valuation
from .cn_macro import ingest_cn_macro
from .cn_pmi import ingest_cn_pmi
from .cn_treasury import ingest_cn_treasury_10y
from .commodities import SERIES as COMMODITIES, ingest_commodities
from .database import ExchangeDatabase
from .etf_shares import ingest_etf_shares
from .global_major_valuation import ingest_global_major_valuation
from .global_indicators import SERIES as GLOBAL_INDICATORS, ingest_global_indicators
from .index_pb import ingest_index_pb
from .index_pe_ttm_self import SELF_SOURCE, TABLE as SELF_TABLE, ingest_index_pe_ttm_self
from .index_valuation import PE_CODES, ingest_index_valuation
from .indices import INDICES, ingest_indices
from .margin_exchanges import ingest_bse_margin, ingest_szse_margin
from .market_calendar import ingest_market_calendar
from .quotes import DATABASE_NAME as QUOTES_DATABASE_NAME
from .quotes import ingest_a_share_quotes
from .sse_margin import ingest_sse_margin
from .ths_market import ingest_ths_market
from .ths_valuation import DATABASE_NAME as THS_DATABASE_NAME
from .ths_valuation import TABLES as THS_TABLES, ingest_ths_valuation
from .us_treasury import ingest_us_treasury_10y

DATABASE_NAME = "exchange.sqlite3"


@dataclass(frozen=True)
class Series:
    table: str
    market: str = "cn"
    key: str | None = None
    value: str | None = None
    label: str = ""


@dataclass(frozen=True)
class Dataset:
    name: str
    label: str
    group: str
    job: Callable[..., dict[str, Any]]
    # Only registered daily series participate in automatic report catch-up.
    series: tuple[Series, ...] = ()
    database: str = DATABASE_NAME
    snapshot: bool = False
    supports_since: bool = False


def _index_market(code: str) -> str:
    if code in {"HSI", "HSTECH"}:
        return "hk"
    if code in {"NDX", "DJI", "SPX"}:
        return "us"
    return "cn"


def _series(table, key, values, market="cn"):
    return tuple(Series(table, market, key, v) for v in values)


# Catch-up follows declaration order. Update prices before the calendar and basis.
CATALOG = (
    Dataset("indices", "指数日线", "指数与估值", ingest_indices, tuple(
        Series(item["table_name"], _index_market(item["index_code"]), label=item["index_name"])
        for item in INDICES)),
    Dataset("market-calendar", "交易日历", "行情与日历", ingest_market_calendar,
            (Series("market_calendar", "union"),)),
    Dataset("a-share-market", "A股成交额与流通市值", "行情与日历", ingest_a_share_market,
            (Series("a_share_market_daily"),), supports_since=True),
    Dataset("sse-margin", "上交所两融", "两融与衍生品", ingest_sse_margin,
            (Series("sse_margin_summary"),)),
    Dataset("szse-margin", "深交所两融", "两融与衍生品", ingest_szse_margin,
            (Series("szse_margin_summary"),)),
    Dataset("bse-margin", "北交所两融", "两融与衍生品", ingest_bse_margin,
            (Series("bse_margin_summary"),)),
    Dataset("cn-treasury-10y", "中国10年国债", "宏观与海外", ingest_cn_treasury_10y,
            (Series("cn_treasury_10y", "weekday"),)),
    Dataset("us-treasury-10y", "美国10年国债", "宏观与海外", ingest_us_treasury_10y,
            (Series("us_treasury_10y", "weekday"),)),
    Dataset("commodities", "铜与原油", "宏观与海外", ingest_commodities,
            _series("commodity_daily", "series_code", (x["series_code"] for x in COMMODITIES), "weekday")),
    Dataset("global-indicators", "全球指标", "宏观与海外", ingest_global_indicators,
            _series("global_indicator_daily", "series_code", (x["series_code"] for x in GLOBAL_INDICATORS), "weekday")),
    Dataset("cffex-futures", "股指期货基差", "两融与衍生品", ingest_cffex_futures,
            _series("cffex_futures_daily", "contract_code", (code for code, _ in CONTRACTS))),
    Dataset("index-valuation", "指数估值 PE 历史", "指数与估值", ingest_index_valuation,
            _series("index_valuation_daily", "index_code", PE_CODES)),
    Dataset("etf-shares", "ETF 份额", "行情与日历", ingest_etf_shares,
            (Series("etf_shares_daily"),)),
    Dataset("cni-valuation", "国证估值快照", "指数与估值", ingest_cni_valuation,
            (Series(CNI_TABLE),), snapshot=True),
    Dataset("index-pe-ttm-self", "中证1000 真实 PE-TTM 自算", "指数与估值", ingest_index_pe_ttm_self,
            (Series(SELF_TABLE, key="source", value=SELF_SOURCE),), snapshot=True),
    Dataset("ths-valuation", "同花顺简况 PE-TTM / PB-MRQ", "指数与估值", ingest_ths_valuation,
            tuple(Series(table, _index_market(code), label=code) for code, table in THS_TABLES.items()),
            database=THS_DATABASE_NAME),
    Dataset("ths-market", "同花顺基金指数估值 PE / PB", "指数与估值", ingest_ths_market,
            database=THS_DATABASE_NAME),
    Dataset("index-pb", "指数 PB 月频", "指数与估值", ingest_index_pb),
    Dataset("global-major-valuation", "全球主要指数 PE / PB 历史", "指数与估值", ingest_global_major_valuation),
    Dataset("a-share-turnover", "A股成交额", "行情与日历", ingest_a_share_turnover),
    Dataset("a-share-float-cap", "A股流通市值", "行情与日历", ingest_a_share_float_cap),
    Dataset("a-share-quotes", "A股个股行情", "行情与日历", ingest_a_share_quotes,
            database=QUOTES_DATABASE_NAME),
    Dataset("cn-macro", "宏观 CPI / PPI / 货币", "宏观与海外", ingest_cn_macro),
    Dataset("cn-pmi", "PMI", "宏观与海外", ingest_cn_pmi),
)

BY_NAME = {item.name: item for item in CATALOG}
if len(BY_NAME) != len(CATALOG):
    raise ValueError("数据集名称重复")
DATASETS = {item.name: item.job for item in CATALOG}
DATABASE_FILES = {item.name: item.database for item in CATALOG if item.database != DATABASE_NAME}


def run_ingest(
    state_dir: Path,
    transport: Requests,
    dataset: str,
    end: date,
    refresh: bool = False,
    now: datetime | None = None,
    since: date | None = None,
) -> dict[str, Any]:
    job = DATASETS.get(dataset)
    if job is None:
        known = "、".join(DATASETS)
        raise DataUnavailable(f"未知数据集 {dataset}，当前支持：{known}")
    database = ExchangeDatabase(
        state_dir / DATABASE_FILES.get(dataset, DATABASE_NAME)
    )
    if since is not None and BY_NAME[dataset].supports_since:
        return job(database, transport, end, refresh, now, since=since)
    return job(database, transport, end, refresh, now)
