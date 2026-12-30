import json
import logging
from calendar import monthrange
from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from fractions import Fraction
from functools import partial
from hashlib import sha256
from pathlib import Path
from statistics import median
from typing import Any, TypeVar

from .benchmarks import (
    BENCHMARKS,
    ETF_CODES,
    LOW_WINDOW,
    RECENT_WINDOW,
    TRACKED_ETFS,
    distances_from_low,
    rank_index_returns,
    recent_daily_returns,
    share_statistics,
)
from .cffex import (
    FUTURES_INDEX_CODES,
    RankPosition,
    aggregate_positions,
    position_change_frequencies,
)
from .huijin import (
    HUIJIN_SHARE_CONVERSIONS,
    REFERENCE_SHARES_2025,
    advance_holding,
    holding_baselines,
    holding_checkpoint,
    huijin_reported_estimate,
    huijin_trend_start,
    position_rows,
    position_summary,
)
from .models import (
    SHANGHAI,
    VALUATION_INDICES,
    CloseLimits,
    DataUnavailable,
    History,
    Quote,
    Snapshot,
    VolumePoint,
)
from .morning import MORNING_ETFS
from .providers import Providers
from .store import Store

LOG = logging.getLogger(__name__)
CLOSE_READY = time(16)
MICROCAP_SIZE = 400
VALUATION_PERCENTILE_YEARS = 10
T = TypeVar("T")


class MarketService:
    def __init__(
        self,
        store: Store,
        providers: Providers,
        market_sources: tuple[str, ...],
        history_sources: tuple[str, ...],
        huijin_state: dict[str, dict[str, Any]] | None = None,
    ):
        self.store = store
        self.providers = providers
        self.market_sources = market_sources
        self.history_sources = history_sources
        self.huijin_state = {} if huijin_state is None else huijin_state

    def sessions(self, end: date, today: date) -> list[str]:
        calendar = self.store.get("calendar", "sina")
        if (
            not calendar
            or today.isoformat() > calendar["dates"][-1]
            or (today - date.fromisoformat(calendar["fetched_on"])).days >= 7
        ):
            try:
                calendar = {
                    "fetched_on": today.isoformat(),
                    "dates": self.providers.calendar(),
                }
                self.store.put("calendar", "sina", calendar)
            except DataUnavailable:
                if not calendar or end.isoformat() > calendar["dates"][-1]:
                    raise
                LOG.warning(
                    "Sina calendar refresh failed. Using cached coverage through %s",
                    calendar["dates"][-1],
                )
        if not calendar["dates"][0] <= end.isoformat() <= calendar["dates"][-1]:
            raise DataUnavailable(f"Sina calendar does not cover {end}")
        return [day for day in calendar["dates"] if day <= end.isoformat()]

    def snapshot(self, day: date, now: datetime, refresh: bool) -> Snapshot:
        key = day.isoformat()
        cached = self.store.get("snapshot", key)
        if cached is not None and not refresh:
            return cached
        if day != now.date():
            raise DataUnavailable(
                f"{day} 没有本地行情快照。全市场实时快照只能在当天上海时间 16:00 之后拉取，"
                "不能事后补抓历史行情。请改用已经运行过 daily 并保存了快照的交易日，"
                "或加上 --date YYYY-MM-DD 重新生成那天的报告。"
            )
        if now.time() < CLOSE_READY:
            raise DataUnavailable(
                f"今天的收盘行情要等到上海时间 16:00 之后才能拉取。"
                f"当前是 {now.strftime('%H:%M')}，还没到收盘时间。"
                "请在 16:00 后再运行 daily；若要查看已保存的历史报告，请使用 --date YYYY-MM-DD。"
            )
        if key not in self.sessions(day, now.date()):
            raise DataUnavailable(f"{day} is not a trading session")
        failures = []
        for source in self.market_sources:
            try:
                quotes = self.providers.market(source, day)
            except DataUnavailable as error:
                failures.append(f"{source}: {error}")
                LOG.warning("Market snapshot unavailable from %s: %s", source, error)
                continue
            snapshot = Snapshot(trade_date=key, source=source, quotes=quotes)
            self.store.put("snapshot", key, snapshot)
            return snapshot
        raise DataUnavailable("No usable market snapshot. " + " | ".join(failures))

    def closing_limits(
        self, day: date, now: datetime, traded: list[Quote], refresh: bool
    ) -> CloseLimits | None:
        closes = sorted((row["symbol"], row["close_cny"]) for row in traded)
        digest = sha256(json.dumps(closes).encode()).hexdigest()
        key = f"{day}:{digest}"
        cached = self.store.get("close_limits", key)
        if day == now.date() and (cached is None or refresh):
            try:
                cached = self.providers.closing_limits(day, traded)
                self.store.put("close_limits", key, cached)
            except DataUnavailable as error:
                LOG.warning("Closing price limits unavailable for %s: %s", day, error)
        return cached

    def previous_session(self, day: date, today: date) -> dict[str, Any] | None:
        try:
            sessions = self.sessions(day, today)
        except DataUnavailable as error:
            LOG.warning("Previous session unavailable for %s: %s", day, error)
            return None
        if len(sessions) < 2 or sessions[-1] != day.isoformat():
            return None
        previous = sessions[-2]
        snapshot = self.store.get("snapshot", previous)
        if snapshot is not None:
            traded = [row for row in snapshot["quotes"] if row["volume_shares"]]
            amounts = [row["turnover_cny"] for row in traded]
            return {
                "trade_date": previous,
                "source": snapshot["source"],
                "volume_shares": sum(row["volume_shares"] or 0 for row in traded),
                "turnover_cny": (
                    round(sum(amount for amount in amounts if amount is not None), 2)
                    if amounts and None not in amounts
                    else None
                ),
            }
        totals = self.store.get("market_totals", previous)
        if totals is None:
            try:
                totals = self.providers.market_totals(date.fromisoformat(previous))
                self.store.put("market_totals", previous, totals)
            except DataUnavailable as error:
                LOG.warning("Market totals unavailable for %s: %s", previous, error)
                return None
        return {"trade_date": previous, "source": "ths", **totals}

    def cached_daily_data(
        self, kind: str, key: str, load: Callable[[], T | None], refresh: bool
    ) -> T | None:
        cached = self.store.get(kind, key)
        if cached is not None and not refresh:
            return cached
        try:
            value = load()
            if value is not None:
                self.store.put(kind, key, value)
                return value
        except DataUnavailable as error:
            LOG.warning("%s unavailable for %s: %s", kind, key, error)
        return cached

    def index_pe_valuation(
        self, code: str, start: date, day: date, prior_sessions: list[str]
    ) -> dict[str, Any] | None:
        try:
            history = self.providers.index_pe_history(code, start, day)
        except DataUnavailable:
            if not prior_sessions:
                raise
            history = self.providers.index_pe_history(
                code, start, date.fromisoformat(prior_sessions[-1])
            )
        observation = day
        if code == "399006":
            # 此来源提供月末及最新观测，不按日频补齐或重复计入分位样本。
            eligible = sorted(key for key in history if key <= day.isoformat())
            if not eligible:
                return None
            observation = date.fromisoformat(eligible[-1])
            sample = eligible[:-1]
            pe = history[eligible[-1]]

            def monthly_percentile(years: int) -> float | None:
                cutoff = observation.replace(
                    year=observation.year - years,
                    day=28 if (observation.month, observation.day) == (2, 29)
                    else observation.day,
                ).isoformat()
                window = [key for key in sample if key >= cutoff]
                return (
                    100 * sum(history[key] <= pe for key in window) / len(window)
                    if window else None
                )

            return {
                "pe_ttm": pe, "pe_date": eligible[-1],
                "pe_percentile_5y": monthly_percentile(5),
                "pe_percentile_10y": monthly_percentile(10),
                "pe_percentile_available": (
                    100 * sum(history[key] <= pe for key in sample) / len(sample)
                    if sample else None
                ),
                "pe_history_start": sample[0] if sample else None,
                "pe_history_observations": len(sample),
            }
        if day.isoformat() not in history and prior_sessions:
            observation = date.fromisoformat(prior_sessions[-1])
        observation_key = observation.isoformat()
        pe = history.get(observation_key)
        if pe is None:
            return None
        sample_sessions = [
            session for session in prior_sessions if session < observation_key
        ]
        observed = [session for session in sample_sessions if session in history]

        def percentile(years: int) -> float | None:
            cutoff = observation.replace(
                year=observation.year - years,
                day=28 if (observation.month, observation.day) == (2, 29)
                else observation.day,
            ).isoformat()
            window = [session for session in observed if session >= cutoff]
            expected = [
                session for session in sample_sessions if session >= cutoff
            ]
            if not window or window != expected[-len(window):]:
                return None
            return (
                100
                * sum(history[session] <= pe for session in window)
                / len(window)
            )

        full_history = len(observed) == len(sample_sessions)
        return {
            "pe_ttm": pe,
            "pe_date": observation_key,
            "pe_percentile_5y": percentile(5),
            "pe_percentile_10y": percentile(10),
            "pe_percentile_available": (
                percentile(10) if not full_history else None
            ),
            "pe_history_start": observed[0] if observed else None,
            "pe_history_observations": len(observed),
        }

    def index_dividend_valuation(
        self, code: str, day: date, prior_sessions: list[str]
    ) -> dict[str, float | str] | None:
        value = self.providers.index_dividend_yield(code, day)
        if value is not None:
            return {"dividend_yield_pct": value, "dividend_date": day.isoformat()}
        if not prior_sessions:
            return None
        previous = date.fromisoformat(prior_sessions[-1])
        value = self.providers.index_dividend_yield(code, previous)
        if value is None:
            return None
        return {
            "dividend_yield_pct": value,
            "dividend_date": previous.isoformat(),
        }

    def microcaps(
        self, day: date, now: datetime, traded: list[Quote], refresh: bool
    ) -> dict[str, Any] | None:
        def calculate() -> dict[str, Any] | None:
            cap_quotes = traded
            if not any("market_cap_cny" in row for row in traded):
                end = (
                    now.date()
                    if now.time() >= CLOSE_READY
                    else now.date() - timedelta(days=1)
                )
                sessions = self.sessions(end, now.date())
                if not sessions or sessions[-1] != day.isoformat():
                    return None
                closes = {row["symbol"]: row["close_cny"] for row in traded}
                cap_quotes = [
                    row
                    for row in self.providers.market("tencent", day)
                    if row["symbol"] in closes
                    and row["close_cny"] == closes[row["symbol"]]
                ]
            ranked = sorted(
                (cap, row["symbol"], row["change_pct"])
                for row in cap_quotes
                if (cap := row.get("market_cap_cny")) is not None and cap > 0
            )
            if len(ranked) != len(traded) or len(ranked) < MICROCAP_SIZE:
                return None
            selected = ranked[:MICROCAP_SIZE]
            returns = [change for _, _, change in selected if change is not None]
            return {
                "stocks": len(selected),
                "market_cap_coverage": len(ranked),
                "median_market_cap_cny": median(cap for cap, _, _ in selected),
                "median_return_pct": median(returns) if returns else None,
            }

        return self.cached_daily_data("microcaps", day.isoformat(), calculate, refresh)

    def valuation_anchors(
        self, day: date, today: date, refresh: bool
    ) -> dict[str, Any]:
        key = day.isoformat()
        start = day.replace(
            year=day.year - VALUATION_PERCENTILE_YEARS,
            day=28 if (day.month, day.day) == (2, 29) else day.day,
        )
        start_key = start.isoformat()
        try:
            sessions = self.sessions(day, today)
        except DataUnavailable as error:
            LOG.warning("Valuation calendar unavailable for %s: %s", day, error)
            sessions = []
        prior_sessions = (
            [session for session in sessions if start_key <= session < key]
            if sessions and sessions[0] <= start_key
            else []
        )
        indices = []
        for code, name in VALUATION_INDICES.items():
            index_key = f"{code}:{key}"
            # 深证成指无中证PE历史/股息率文件，在线抓取必然为空；
            # PE由本地库乐咕乐股日频序列（index-valuation落库）提供，
            # 缺失时由国证快照兜底当期值，见 daily_modules。
            if code == "399001":
                indices.append(
                    {
                        "code": code,
                        "name": name,
                        "pe_ttm": None,
                        "pe_percentile_5y": None,
                        "pe_percentile_10y": None,
                        "pe_history_observations": 0,
                        "dividend_yield_pct": None,
                        "dividend_date": None,
                    }
                )
                continue
            pe = self.cached_daily_data(
                "index_pe_10y",
                index_key,
                lambda code=code: self.index_pe_valuation(
                    code, start, day, prior_sessions
                ),
                refresh,
            )
            if pe is None and prior_sessions:
                previous_key = f"{code}:{prior_sessions[-1]}"
                cached_pe = self.store.get("index_pe_10y", previous_key)
                if isinstance(cached_pe, dict):
                    pe = {
                        **cached_pe,
                        "pe_date": cached_pe.get("pe_date") or prior_sessions[-1],
                    }
            dividend = self.cached_daily_data(
                "index_dividend_observation",
                index_key,
                lambda code=code: self.index_dividend_valuation(
                    code, day, prior_sessions
                ),
                refresh,
            )
            if dividend is None and prior_sessions:
                previous_key = f"{code}:{prior_sessions[-1]}"
                cached_dividend = self.store.get(
                    "index_dividend_observation", previous_key
                )
                if isinstance(cached_dividend, dict):
                    dividend = cached_dividend
                else:
                    cached_dividend = self.store.get(
                        "index_dividend_yield", previous_key
                    )
                    if isinstance(cached_dividend, (int, float)):
                        dividend = {
                            "dividend_yield_pct": cached_dividend,
                            "dividend_date": prior_sessions[-1],
                        }
            indices.append(
                {
                    "code": code,
                    "name": name,
                    "pe_ttm": None,
                    "pe_percentile_5y": None,
                    "pe_percentile_10y": None,
                    "pe_history_observations": 0,
                    **(pe or {}),
                    "dividend_yield_pct": None,
                    "dividend_date": None,
                    **(dividend or {}),
                }
            )
        yields = self.store.get("treasury_yields", key)
        if yields is None or refresh:
            try:
                yields = {**(yields or {}), **self.providers.treasury_yields(day)}
                if "us" in yields and yields.get("cn", {}).get("date") == key:
                    self.store.put("treasury_yields", key, yields)
            except DataUnavailable as error:
                LOG.warning("Treasury yields unavailable for %s: %s", day, error)
                if yields is None:
                    for session in reversed(
                        [session for session in sessions if session < key]
                    ):
                        yields = self.store.get("treasury_yields", session)
                        if yields:
                            LOG.warning(
                                "Treasury yields fallback to cached session %s", session
                            )
                            break
        fx = self.cached_daily_data(
            "usd_cny_parity", key, lambda: self.providers.usd_cny_parity(day), refresh
        )
        changes = self.rate_month_changes(day, yields or {}, fx, sessions, refresh)
        return {
            "indices": indices, "treasury_10y": yields or {}, "usd_cny_parity": fx,
            "rate_month_changes": changes,
        }

    def rate_month_changes(
        self, day: date, yields: dict[str, Any], fx: float | None,
        sessions: list[str], refresh: bool,
    ) -> dict[str, Any]:
        def month_before(observed: date) -> date:
            year = observed.year - (observed.month == 1)
            month = observed.month - 1 or 12
            return date(year, month, min(observed.day, monthrange(year, month)[1]))

        changes = {}
        for code, current in yields.items():
            target = month_before(date.fromisoformat(current["date"]))
            historical = self.cached_daily_data(
                "treasury_yields", target.isoformat(),
                lambda target=target: self.providers.treasury_yields(target), refresh,
            )
            baseline = (historical or {}).get(code)
            if baseline and 0 <= (target - date.fromisoformat(baseline["date"])).days <= 7:
                changes[code] = {
                    "value": (current["percent"] - baseline["percent"]) * 100,
                    "unit": "BP", "baseline_date": baseline["date"],
                }
        target = month_before(day)
        candidates = sorted(
            (session for session in sessions
             if 0 <= (target - date.fromisoformat(session)).days <= 7), reverse=True,
        )
        if fx is not None:
            for session in candidates:
                baseline = self.cached_daily_data(
                    "usd_cny_parity", session,
                    lambda session=session: self.providers.usd_cny_parity(date.fromisoformat(session)),
                    refresh,
                )
                if baseline is not None and baseline > 0:
                    changes["usd_cny"] = {
                        "value": (fx / baseline - 1) * 100,
                        "unit": "%", "baseline_date": session,
                    }
                    break
        return changes

    def etf_shares_by_date(
        self, sessions: list[str], refresh: bool
    ) -> dict[str, dict[str, int]]:
        shares = {session: {} for session in sessions}
        key = sessions[-1]
        for session in sessions:
            previous = self.store.get("etf_shares_sse", session) or {}
            if not ETF_CODES["sse"] <= previous.keys() or (refresh and session == key):
                try:
                    previous.update(
                        self.providers.sse_etf_shares(date.fromisoformat(session))
                    )
                    if previous:
                        self.store.put("etf_shares_sse", session, previous)
                except DataUnavailable as error:
                    LOG.warning("SSE ETF shares unavailable for %s: %s", session, error)
            shares[session].update(previous)

        szse = {
            session: self.store.get("etf_shares_szse", session) or {}
            for session in sessions
        }
        pending = [
            session
            for session, values in szse.items()
            if not ETF_CODES["szse"] <= values.keys() or (refresh and session == key)
        ]
        if pending:
            try:
                incoming = self.providers.szse_etf_shares(
                    date.fromisoformat(pending[0]), date.fromisoformat(pending[-1])
                )
                for session in pending:
                    if session in incoming:
                        szse[session].update(incoming[session])
                        self.store.put("etf_shares_szse", session, szse[session])
            except DataUnavailable as error:
                LOG.warning("SZSE ETF shares unavailable for %s: %s", key, error)
        for session, values in szse.items():
            shares[session].update(values)
        return shares

    def benchmark_tracking(
        self, day: date, today: date, refresh: bool
    ) -> dict[str, Any]:
        LOG.info("Starting benchmark index and ETF tracking for %s", day)
        try:
            sessions = self.sessions(day, today)[-(LOW_WINDOW + RECENT_WINDOW - 1) :]
        except DataUnavailable as error:
            LOG.warning("Benchmark calendar unavailable for %s: %s", day, error)
            sessions = []
        if not sessions or sessions[-1] != day.isoformat():
            LOG.warning("Benchmark tracking skipped because the calendar is incomplete")
            return {
                "index_rankings": rank_index_returns([], {}),
                "etfs": [],
                "daily_returns": {},
            }
        start = date.fromisoformat(sessions[0])
        try:
            live_quotes = self.providers.index_quotes(day)
        except DataUnavailable as error:
            LOG.warning("Live index quotes unavailable for %s: %s", day, error)
            live_quotes = {}
        closes = {}
        for code in BENCHMARKS:
            cache_key = f"{code}:{day}"

            def load(code: str = code) -> dict[str, float] | None:
                prices = self.providers.index_closes(code, start, day)
                return prices or None

            cached_prices = self.store.get("benchmark_closes", cache_key)
            prices = (
                self.cached_daily_data(
                    "benchmark_closes",
                    cache_key,
                    load,
                    refresh or not cached_prices,
                )
                or {}
            )
            if (live_close := live_quotes.get(code)) is not None and prices.get(
                day.isoformat()
            ) != live_close:
                prices = {**prices, day.isoformat(): live_close}
                if len(prices) > 1:
                    self.store.put("benchmark_closes", cache_key, prices)
            if code == "932000" and day.isoformat() not in prices:
                try:
                    fallback = self.providers.eastmoney_index_closes(code, start, day)
                except DataUnavailable as error:
                    LOG.warning(
                        "Eastmoney fallback unavailable for CSI 2000 on %s: %s",
                        day,
                        error,
                    )
                else:
                    if day.isoformat() in fallback:
                        prices = {**prices, **fallback}
                        self.store.put("benchmark_closes", cache_key, prices)
            closes[code] = prices
        lows = {
            code: distances_from_low(sessions, prices)
            for code, prices in closes.items()
        }
        share_sessions = sessions[-(RECENT_WINDOW + 1) :]
        LOG.info("Loading ETF share observations")
        by_date = self.etf_shares_by_date(share_sessions, refresh)
        etfs = []
        for symbol, benchmark in TRACKED_ETFS.items():
            shares = {
                session: values[symbol]
                for session, values in by_date.items()
                if symbol in values
            }
            etfs.append(
                {
                    "code": symbol,
                    "benchmark": BENCHMARKS[benchmark],
                    **share_statistics(share_sessions, shares, lows[benchmark]),
                }
            )
        LOG.info(
            "Completed benchmark index and ETF tracking for %s (%s ETFs)",
            day,
            len(etfs),
        )
        return {
            "index_rankings": rank_index_returns(sessions, closes),
            "etfs": etfs,
            "daily_returns": recent_daily_returns(sessions, closes),
        }

    def futures_comparison(
        self,
        day: date,
        daily_returns: dict[str, dict[str, float | None]],
        refresh: bool,
    ) -> tuple[list[dict[str, Any]] | None, list[dict[str, Any]]]:
        key = day.isoformat()
        total = self.store.get("cffex_positions", key)
        comparison = []
        for session in reversed(daily_returns or {key: {}}):
            trade_day = date.fromisoformat(session)
            daily_ranks = []
            for variety, code in FUTURES_INDEX_CODES.items():
                cached = self.cached_daily_data(
                    "cffex_ranks",
                    f"{session}:{variety}",
                    partial(self.providers.futures_ranks, trade_day, variety),
                    refresh,
                )
                ranks = [RankPosition(*row) for row in cached] if cached else []
                if ranks:
                    daily_ranks.append(ranks)
                comparison.append(
                    {
                        "trade_date": session,
                        "variety": variety,
                        "index_code": code,
                        "index_change_pct": daily_returns.get(session, {}).get(code),
                        "positions": aggregate_positions(ranks) if ranks else None,
                    }
                )
            if session == key and len(daily_ranks) == len(FUTURES_INDEX_CODES):
                total = aggregate_positions(
                    [row for ranks in daily_ranks for row in ranks]
                )
        return total, comparison

    def buffett_indicator(
        self, day: date, snapshot: Snapshot | None, refresh: bool = False
    ) -> dict[str, Any]:
        key = day.isoformat()
        quotes = snapshot["quotes"] if snapshot is not None else []
        beijing = [
            row.get("market_cap_cny") for row in quotes if row["symbol"].startswith("bj")
        ]
        market_cap = None
        if beijing and all(value is not None and value > 0 for value in beijing):
            sh_sz = self.cached_daily_data(
                "exchange_a_share_cap",
                key,
                partial(self.providers.exchange_a_share_cap, day),
                refresh,
            )
            if sh_sz is not None:
                market_cap = sh_sz + sum(value for value in beijing if value is not None)
        gdp = self.cached_daily_data(
            "annual_nominal_gdp",
            key,
            partial(self.providers.annual_nominal_gdp, day),
            refresh,
        )
        return {
            "market_cap_date": key if market_cap is not None else None,
            "market_cap_cny": market_cap,
            "beijing_source": snapshot["source"] if market_cap is not None and snapshot else None,
            "gdp": gdp,
            "percent": market_cap / gdp["cny"] * 100 if market_cap is not None and gdp else None,
        }

    def daily(
        self, day: date, now: datetime, watchlist: list[str], refresh: bool
    ) -> dict[str, Any]:
        LOG.info("Starting daily report data collection for %s", day)
        LOG.info("Loading A-share market snapshot")
        snapshot = self.snapshot(day, now, refresh)
        quotes = snapshot["quotes"]
        traded = [row for row in quotes if row["volume_shares"]]
        returns = [value for row in traded if (value := row["change_pct"]) is not None]
        amounts = [
            value for row in traded if (value := row["turnover_cny"]) is not None
        ]
        by_symbol = {row["symbol"]: row for row in quotes}
        LOG.info("Market snapshot completed with %s rows", len(quotes))
        LOG.info("Calculating previous-session comparison")
        previous_session = self.previous_session(day, now.date())
        LOG.info("Calculating closing limit counts")
        closing_limits = self.closing_limits(day, now, traded, refresh)
        LOG.info("Loading valuation anchors")
        valuation = self.valuation_anchors(day, now.date(), refresh)
        valuation["buffett_indicator"] = self.buffett_indicator(day, snapshot, refresh)
        buffett_trend = self.buffett_trend(day, now.date(), valuation["buffett_indicator"])
        LOG.info("Calculating benchmark index and ETF tracking")
        benchmark_tracking = self.benchmark_tracking(day, now.date(), refresh)
        LOG.info("Loading CFFEX futures positions")
        futures_positions, futures_history = self.futures_comparison(
            day, benchmark_tracking.pop("daily_returns"), refresh
        )
        LOG.info("Completed daily report data collection for %s", day)
        return {
            "schema_version": 2,
            "trade_date": snapshot["trade_date"],
            "universe": "SH/SZ/BJ A-shares in the selected provider's market snapshot",
            "market_source": snapshot["source"],
            "metrics": {
                "listed_in_snapshot": len(quotes),
                "traded": len(traded),
                "missing_return": len(traded) - len(returns),
                "missing_turnover": len(traded) - len(amounts),
                "advancing": sum(value > 0 for value in returns),
                "declining": sum(value < 0 for value in returns),
                "unchanged": returns.count(0),
                "median_return_pct": median(returns) if returns else None,
                "total_volume_shares": sum(row["volume_shares"] or 0 for row in traded),
                "total_turnover_cny": round(sum(amounts), 2) if amounts else None,
            },
            "previous_session": previous_session,
            "closing_limits": closing_limits,
            "valuation": valuation,
            "buffett_trend": buffett_trend,
            "benchmark_tracking": benchmark_tracking,
            "futures_positions": futures_positions,
            "futures_positions_history": futures_history,
            "futures_position_frequencies": position_change_frequencies(futures_history),
            "watchlist": [
                by_symbol.get(symbol) or {"symbol": symbol, "missing": True}
                for symbol in watchlist
            ],
        }

    def morning_etf_shares(self, day: date, today: date) -> list[dict[str, Any]]:
        try:
            sessions = [
                session
                for session in self.sessions(day, today)
                if session < day.isoformat()
            ][-10:]
        except DataUnavailable as error:
            LOG.warning("ETF share calendar unavailable for %s: %s", day, error)
            sessions = []
        observations: dict[str, dict[str, int]] = {code: {} for code in MORNING_ETFS}
        if sessions:
            for code, checkpoint in self.huijin_state.items():
                observed = checkpoint["date"]
                if code not in observations or observed not in sessions:
                    continue
                shares, change = checkpoint["shares"], checkpoint["change"]
                observations[code][observed] = shares
                index = sessions.index(observed)
                if index and change is not None and observed not in HUIJIN_SHARE_CONVERSIONS.get(code, {}):
                    observations[code][sessions[index - 1]] = shares - change
            sse_codes = {
                code
                for code, details in MORNING_ETFS.items()
                if details["exchange"] == "sse"
            }
            latest_sessions = set(sessions[-2:])
            needed = {
                code for code, history in observations.items() if latest_sessions - history.keys()
            }
            szse_needed = needed - sse_codes
            if szse_needed:
                for observed, values in self.szse_huijin_shares(sessions, szse_needed).items():
                    for code, shares in values.items():
                        observations[code][observed] = shares
            needed &= sse_codes
            for session in reversed(sessions):
                if not needed:
                    break
                try:
                    values = self.sse_huijin_shares(session, needed)
                except DataUnavailable as error:
                    LOG.warning(
                        "SSE morning ETF shares unavailable for %s: %s",
                        session,
                        error,
                    )
                    continue
                for code, shares in values.items():
                    observations[code][session] = shares
                needed = {code for code in needed if len(observations[code]) < 2}
        rows = []
        for code, details in MORNING_ETFS.items():
            history = sorted(observations[code].items())
            latest = history[-1] if history else (None, None)
            previous = history[-2][1] if len(history) > 1 else None
            rows.append(
                {
                    "code": code,
                    "name": details["name"],
                    "shares": latest[1],
                    "date": latest[0],
                    "change": latest[1] - previous
                    if latest[1] is not None and previous is not None
                    else None,
                }
            )
        return rows

    def sse_huijin_shares(self, day: str, codes: set[str]) -> dict[str, int]:
        cached = self.store.get("huijin_sse_shares", day) or {}
        missing = codes - cached.keys()
        if missing:
            try:
                values = self.providers.sse_etf_shares(date.fromisoformat(day), missing)
            except DataUnavailable:
                if not cached:
                    raise
                LOG.warning("SSE ETF shares unavailable for %s in %s", day, sorted(missing))
                values = {}
            if values:
                cached.update(values)
                self.store.put("huijin_sse_shares", day, cached)
        return {code: cached[code] for code in codes & cached.keys()}

    def szse_huijin_shares(
        self, sessions: list[str], codes: set[str]
    ) -> dict[str, dict[str, int]]:
        observed = {
            day: self.store.get("huijin_szse_shares", day) or {} for day in sessions
        }
        # Short ranges avoid workbook row limits and let individual gaps be retried.
        for start in range(0, len(sessions), 20):
            batch = [
                day for day in sessions[start : start + 20] if codes - observed[day].keys()
            ]
            if not batch:
                continue
            try:
                fetched = self.providers.szse_etf_shares(
                    date.fromisoformat(batch[0]), date.fromisoformat(batch[-1]), codes
                )
            except DataUnavailable as error:
                LOG.warning("SZSE ETF shares unavailable for %s–%s: %s", batch[0], batch[-1], error)
                continue
            for day, values in fetched.items():
                if day in observed and values:
                    observed[day].update(values)
                    self.store.put("huijin_szse_shares", day, observed[day])
        return {
            day: {code: values[code] for code in codes & values.keys()}
            for day, values in observed.items()
        }

    def _huijin_snapshot(self, session: str) -> dict[str, int]:
        """Read one exchange date only, reusing verified checkpoint observations."""
        shares = {}
        missing = {"sse": set(), "szse": set()}
        for code, details in MORNING_ETFS.items():
            saved = self.huijin_state.get(code, {})
            point = saved.get("history", {}).get(session)
            if saved.get("date") == session:
                shares[code] = saved["shares"]
            elif point:
                shares[code] = point[0]
            else:
                missing[details["exchange"]].add(code)
        if missing["sse"]:
            try:
                shares.update(self.sse_huijin_shares(session, missing["sse"]))
            except DataUnavailable as error:
                LOG.warning("SSE ETF shares unavailable for %s: %s", session, error)
        if missing["szse"]:
            shares.update(self.szse_huijin_shares([session], missing["szse"])[session])
        return {code: value for code, value in shares.items() if value > 0}

    def huijin_etf_shares(self, day: date) -> tuple[list[str], list[dict[str, Any]]]:
        try:
            sessions = self.sessions(day, day)
        except DataUnavailable as error:
            LOG.warning("Huijin trading calendar unavailable: %s", error)
            sessions = []
        current = self._huijin_snapshot(sessions[-1]) if sessions else {}
        missing = MORNING_ETFS.keys() - current.keys()
        if sessions and sessions[-1] == day.isoformat() and missing:
            LOG.info(
                "Incomplete ETF shares for %s, missing %s; using previous session",
                day, sorted(missing),
            )
            sessions = sessions[:-1]
            current = self._huijin_snapshot(sessions[-1]) if sessions else {}
        previous = self._huijin_snapshot(sessions[-2]) if len(sessions) > 1 else {}
        target = sessions[-1] if sessions else None
        LOG.info("Huijin ETF share date: %s (%d/%d)", target, len(current), len(MORNING_ETFS))
        rows = [
            {
                "code": code,
                "name": details["name"],
                "date": target if code in current else None,
                "shares": current.get(code),
                "change": current[code] - previous[code]
                if code in current and code in previous else None,
            }
            for code, details in MORNING_ETFS.items()
        ]
        return sessions, rows

    def huijin_waterline(
        self, day: date, recent_rows: list[dict[str, Any]], *, sessions: list[str] | None = None
    ) -> dict[str, Any]:
        LOG.info("Updating Huijin ETF checkpoints for %s", day)
        fixed_session = sessions is not None
        if sessions is None:
            try:
                sessions = [session for session in self.sessions(day, day) if session < day.isoformat()]
            except DataUnavailable as error:
                LOG.warning("Huijin trading calendar unavailable: %s", error)
                sessions = []
        target = sessions[-1] if sessions else None
        baselines = holding_baselines(day.isoformat())
        checkpoints = {
            code: holding_checkpoint(
                code, baseline, self.huijin_state.get(code), target or day.isoformat()
            )
            for code, baseline in baselines.items()
            if baseline["total"] and baseline["named"]
        }
        observations: dict[str, dict[str, int]] = {code: {} for code in checkpoints}
        exchange_codes = {
            exchange: {
                code for code, details in MORNING_ETFS.items()
                if details["exchange"] == exchange and code in checkpoints
            }
            for exchange in ("sse", "szse")
        }
        if sessions:
            oldest = min((checkpoint["date"] for checkpoint in checkpoints.values()), default=target)
            pending = [session for session in sessions if oldest < session]
            LOG.info("Huijin ETF checkpoint spans %d unprocessed trading sessions", len(pending))
            sse_remaining = {
                code for code in exchange_codes["sse"] if sessions[0] <= checkpoints[code]["date"] < target
            }
            for index, session in enumerate(pending, start=1):
                if not sse_remaining:
                    break
                if index % 30 == 0:
                    LOG.info("Loading SSE ETF history through %s (%d/%d)", session, index, len(pending))
                codes = {code for code in sse_remaining if checkpoints[code]["date"] < session}
                if not codes:
                    continue
                try:
                    values = self.sse_huijin_shares(session, codes)
                except DataUnavailable as error:
                    LOG.warning("SSE ETF shares unavailable for %s: %s", session, error)
                    values = {}
                for code, shares in values.items():
                    observations[code][session] = shares
                # A later observation cannot be applied before this gap is filled.
                sse_remaining.difference_update(codes - values.keys())
            sz_codes = {
                code for code in exchange_codes["szse"] if sessions[0] <= checkpoints[code]["date"] < target
            }
            if sz_codes:
                first = min(checkpoints[code]["date"] for code in sz_codes)
                for session, values in self.szse_huijin_shares(
                    [session for session in sessions if session > first], sz_codes
                ).items():
                    for code, shares in values.items():
                        observations[code][session] = shares

        recent = {row["code"]: row for row in recent_rows}
        results = []
        for code, baseline in baselines.items():
            row = recent.get(code, {})
            checkpoint = checkpoints.get(code)
            status = "年末基准缺失"
            estimate = None
            level = None
            adjusted_base = None
            observed_date = row.get("date")
            observed_shares = row.get("shares")
            daily_change = None
            if checkpoint:
                ownership = Fraction(baseline["named"], baseline["total"])
                if sessions and sessions[0] <= checkpoint["date"] <= target:
                    checkpoint, status = advance_holding(
                        checkpoint, [session for session in sessions if session > checkpoint["date"]],
                        observations[code], HUIJIN_SHARE_CONVERSIONS.get(code, {}),
                        ownership=ownership,
                    )
                    # A morning rerun must not roll back today's standalone checkpoint.
                    if self.huijin_state.get(code, {}).get("date", "") <= target:
                        self.huijin_state[code] = checkpoint
                else:
                    status = "交易日历待核对"
                if checkpoint["date"] > baseline["date"]:
                    raw = Fraction(checkpoint["estimate"])
                    adjusted_named = Fraction(checkpoint["baseline_shares_adjusted"])
                    adjusted_base = float(adjusted_named)
                    if (not fixed_session or checkpoint["date"] == target) and (
                        not observed_date or observed_date < checkpoint["date"]
                    ):
                        observed_date = checkpoint["date"]
                        observed_shares = checkpoint["shares"]
                    if observed_date == checkpoint["date"]:
                        daily_change = checkpoint["change"]
                    raw = huijin_reported_estimate(raw, checkpoint["shares"], ownership)
                    estimate = float(raw)
                    level = float(raw * 100 / adjusted_named)
            results.append({
                "code": code,
                "name": MORNING_ETFS[code]["name"],
                "baseline_date": baseline["date"],
                "baseline_named_shares": baseline["named"],
                "baseline_total_shares": baseline["total"],
                "holders": baseline["holders"],
                "observed_date": observed_date,
                "observed_shares": observed_shares,
                "daily_change_shares": daily_change,
                "estimate_date": (
                    checkpoint["date"] if checkpoint and checkpoint["date"] > baseline["date"] else None
                ),
                "estimated_shares": estimate,
                "adjusted_baseline_shares": adjusted_base,
                "waterline_pct": level,
                "status": status,
            })
        LOG.info("Completed Huijin ETF checkpoints for %s", day)
        return {"target_date": target, "rows": results}

    def buffett_trend(self, day: date, today: date, indicator: dict[str, Any]) -> dict[str, Any]:
        end = day.isoformat()
        start = huijin_trend_start(end)
        if indicator["market_cap_date"] == end and indicator["percent"] is not None:
            self.store.put("buffett_observation", end, indicator)
        try:
            sessions = [session for session in self.sessions(day, today) if start <= session]
        except DataUnavailable as error:
            LOG.warning("Buffett chart calendar unavailable: %s", error)
            return {}
        if len(sessions) < 2:
            return {}

        cache = self.store.get("huijin_index_closes", "000001") or {}
        missing = [session for session in sessions if session not in cache]
        if missing:
            try:
                cache.update(self.providers.index_closes(
                    "000001", date.fromisoformat(missing[0]), date.fromisoformat(missing[-1]),
                ))
            except DataUnavailable as error:
                LOG.warning("Buffett chart SSE Composite history unavailable: %s", error)
            else:
                self.store.put("huijin_index_closes", "000001", cache)

        archive = json.loads(Path(__file__).with_name("buffett_history.json").read_text(encoding="utf-8"))
        month_ends = {session[:7]: session for session in sessions}
        points = {}
        for month, observation in archive["market_cap"].items():
            session = month_ends.get(month)
            if session is None or month >= end[:7]:
                continue
            gdp = archive["gdp_100m"][str(int(month[:4]) - 1)]
            points[month] = {"date": session, "percent": observation["cny_100m"] / gdp * 100,
                             "source": observation["source"]}
        for session, observation in self.store.date_range("buffett_observation", start, end).items():
            month = session[:7]
            if month not in points or session >= points[month]["date"]:
                points[month] = {"date": session, "percent": observation["percent"],
                                 "source": "market_close_agent"}
        return {
            "sse_closes": {session: cache[session] for session in sessions if session in cache},
            "ratios": [points[month] for month in sorted(points)],
        }

    def huijin_trends(self, target: str | None) -> list[dict[str, Any]]:
        histories = [self.huijin_state.get(code, {}).get("history", {}) for code in MORNING_ETFS]
        if not target or not all(histories):
            return []
        start = huijin_trend_start(target)
        complete = sorted(
            day for day in set.intersection(*(set(h) for h in histories))
            if start <= day <= target
        )
        if len(complete) < 2:
            return []

        cached = self.store.get("huijin_index_closes", "000001") or {}
        missing = [day for day in complete if day not in cached]
        if missing:
            try:
                closes = self.providers.index_closes(
                    "000001", date.fromisoformat(missing[0]), date.fromisoformat(missing[-1])
                )
            except DataUnavailable as error:
                LOG.warning("SSE Composite trend history unavailable: %s", error)
            else:
                cached.update(closes)
                self.store.put("huijin_index_closes", "000001", cached)
        return [
            {
                "date": day,
                "fund_shares": sum(history[day][0] for history in histories),
                "estimated_shares": sum(history[day][1] for history in histories),
                "sse_close": cached.get(day),
            }
            for day in complete
        ]

    def morning(self, now: datetime) -> dict[str, Any]:
        day = now.date()
        LOG.info("Starting morning report data collection for %s", day)
        LOG.info("Loading global market quotes")
        markets = self.providers.morning_market_quotes()
        LOG.info("Loading Bitcoin quote")
        markets["bitcoin"] = self.providers.bitcoin_quote()
        LOG.info("Loading morning ETF share changes")
        etfs = self.morning_etf_shares(day, day)
        waterline = self.huijin_waterline(day, etfs)
        LOG.info("Completed morning report data collection for %s", day)
        return {
            "schema_version": 1,
            "report_date": day.isoformat(),
            "generated_at": now.isoformat(),
            "markets": markets,
            "etfs": etfs,
            "huijin_waterline": waterline,
            "huijin_trends": self.huijin_trends(waterline["target_date"]),
        }

    def huijin(self, now: datetime) -> dict[str, Any]:
        day = now.date()
        LOG.info("Starting Huijin ETF report for %s", day)
        sessions, etfs = self.huijin_etf_shares(day)
        baseline_year = 2025
        peaks = {
            code: details["shares"] for code, details in REFERENCE_SHARES_2025.items()
        }
        peak_dates = {
            code: details["date"] for code, details in REFERENCE_SHARES_2025.items()
        }
        rows = position_rows(etfs, peaks, peak_dates)
        summary = position_summary(rows)
        waterline = self.huijin_waterline(day, etfs, sessions=sessions)
        LOG.info("Completed Huijin ETF report for %s", day)
        return {
            "schema_version": 1,
            "report_date": day.isoformat(),
            "generated_at": now.isoformat(),
            "baseline_year": baseline_year,
            "methodology": (
                f"取{baseline_year}年交易所公布的全年日度最高份额作为“去年参考高点”，"
                "回到去年高点进度＝当前份额÷去年参考高点；还差份额＝参考高点－当前份额。"
            ),
            "summary": summary,
            "etfs": rows,
            "huijin_waterline": waterline,
            "huijin_trends": self.huijin_trends(waterline["target_date"]),
        }

    def buffett(self, now: datetime) -> dict[str, Any]:
        today = now.date()
        cutoff = today if now.time() >= CLOSE_READY else today - timedelta(days=1)
        sessions = self.sessions(cutoff, today)
        if not sessions:
            raise DataUnavailable(f"No completed trading session through {cutoff}")
        report_date = sessions[-1]
        day = date.fromisoformat(report_date)
        indicator = self.store.get("buffett_observation", report_date)
        if indicator is None:
            snapshot = self.store.get("snapshot", report_date)
            if snapshot is None and day == today:
                try:
                    snapshot = self.snapshot(day, now, False)
                except DataUnavailable as error:
                    LOG.warning("Buffett market snapshot unavailable for %s: %s", day, error)
            indicator = self.buffett_indicator(day, snapshot)
        return {
            "report_date": report_date,
            "buffett_indicator": indicator,
            "buffett_trend": self.buffett_trend(day, today, indicator),
        }

    def volume(
        self, symbol: str | None, end: date | None, days: int, now: datetime
    ) -> list[VolumePoint]:
        latest_date = (
            now.date() if now.time() >= CLOSE_READY else now.date() - timedelta(days=1)
        )
        end = end or latest_date
        if end > latest_date:
            raise DataUnavailable(
                "The requested end date has not reached the 16:00 cutoff"
            )
        trading_days = self.sessions(end, now.date())[-days:]
        if len(trading_days) < days:
            raise DataUnavailable(
                f"The trading calendar does not cover {days} sessions ending {end}"
            )
        if symbol:
            return self.stock_volume(symbol, trading_days)

        points = []
        for day in trading_days:
            snapshot = self.store.get("snapshot", day)
            points.append(
                VolumePoint(
                    trade_date=day,
                    source=snapshot["source"] if snapshot else None,
                    volume_shares=sum(
                        row["volume_shares"] or 0 for row in snapshot["quotes"]
                    )
                    if snapshot
                    else None,
                )
            )
        if not any(point["source"] for point in points):
            raise DataUnavailable(
                "No market snapshots in this window. Run daily after a trading session first"
            )
        return points

    def stock_volume(self, symbol: str, trading_days: list[str]) -> list[VolumePoint]:
        first, last = trading_days[0], trading_days[-1]
        wanted = set(trading_days)
        best_source = None
        best_bars = {}
        histories: dict[str, History | None] = {
            source: self.store.get("history", f"{source}:{symbol}")
            for source in self.history_sources
        }

        def fully_cached(source: str) -> bool:
            history = histories[source]
            return bool(
                history
                and history["checked_from"] <= first
                and any(bar["trade_date"] == last for bar in history["bars"])
            )

        for source in sorted(histories, key=fully_cached, reverse=True):
            key = f"{source}:{symbol}"
            cached = histories[source]
            bars = (
                {bar["trade_date"]: bar["volume_shares"] for bar in cached["bars"]}
                if cached
                else {}
            )
            covered = (
                cached
                if cached
                and cached["checked_from"] <= first <= cached["checked_through"]
                else None
            )
            if covered is None or covered["checked_through"] < last:
                start = date.fromisoformat(first)
                if covered:
                    start = date.fromisoformat(covered["checked_through"]) + timedelta(
                        days=1
                    )
                try:
                    incoming = self.providers.history(
                        source, symbol, start, date.fromisoformat(last)
                    )
                except DataUnavailable as error:
                    LOG.warning(
                        "Daily bars unavailable from %s for %s: %s",
                        source,
                        symbol,
                        error,
                    )
                else:
                    if incoming:
                        # Do not mark the requested end as covered if the feed has yet to publish it.
                        through = incoming[-1]["trade_date"]
                        if covered:
                            bars.update(
                                {
                                    bar["trade_date"]: bar["volume_shares"]
                                    for bar in incoming
                                }
                            )
                        else:
                            bars = {
                                bar["trade_date"]: bar["volume_shares"]
                                for bar in incoming
                            }
                        self.store.put(
                            "history",
                            key,
                            History(
                                checked_from=covered["checked_from"]
                                if covered
                                else first,
                                checked_through=through,
                                bars=[
                                    {"trade_date": day, "volume_shares": value}
                                    for day, value in sorted(bars.items())
                                ],
                            ),
                        )
            available = {day: value for day, value in bars.items() if day in wanted}
            if last in available:
                best_source, best_bars = source, available
                break
            if available and (
                not best_bars
                or (max(available), len(available)) > (max(best_bars), len(best_bars))
            ):
                best_source, best_bars = source, available
        if not best_bars:
            raise DataUnavailable(
                f"No dated daily bars for {symbol} from {first} to {last}"
            )
        return [
            VolumePoint(
                trade_date=day,
                source=best_source if day in best_bars else None,
                volume_shares=best_bars.get(day),
            )
            for day in trading_days
        ]


def local_now() -> datetime:
    return datetime.now(SHANGHAI)
