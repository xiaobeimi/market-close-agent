from datetime import date
from typing import NotRequired, TypedDict
from zoneinfo import ZoneInfo

SHANGHAI = ZoneInfo("Asia/Shanghai")
VALUATION_INDICES = {
    "000985": "中证全指（全A代表）",
    "000016": "上证50",
    "000300": "沪深300",
    "399006": "创业板",
    "000688": "科创50",
    "000905": "中证500",
    "000852": "中证1000",
    "932000": "中证2000",
}


class DataUnavailable(RuntimeError):
    """Upstream data or local coverage is insufficient for the requested calculation."""


class Quote(TypedDict):
    symbol: str
    name: str
    close_cny: float | None
    change_pct: float | None
    volume_shares: int | None
    turnover_cny: float | None
    market_cap_cny: NotRequired[float | None]


class Snapshot(TypedDict):
    trade_date: str
    source: str
    quotes: list[Quote]


class CloseLimits(TypedDict):
    up: int
    down: int


class MarketTotals(TypedDict):
    volume_shares: int
    turnover_cny: float


class DatedYield(TypedDict):
    date: str
    percent: float


class Bar(TypedDict):
    trade_date: str
    volume_shares: int


class History(TypedDict):
    checked_from: str
    checked_through: str
    bars: list[Bar]


class VolumePoint(TypedDict):
    trade_date: str
    volume_shares: int | None
    source: str | None


def compact(day: date) -> str:
    return day.strftime("%Y%m%d")
