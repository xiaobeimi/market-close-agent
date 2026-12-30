"""Evening index futures, disclosed member positions and margin balances."""

import json
import logging
import re
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path

import akshare as ak

from .cffex import CITIC_CLIENT as CITIC, FUTURES_INDEX_CODES, RankPosition, is_citic_futures
from .futures_report import load_session_ranks, session_complete
from .leverage_article import render_article
from .margin_analysis import margin_history
from .market_analysis import daily_index_value, five_years_before
from .models import DataUnavailable
from .outputs import prune_reports, write_bytes
from .providers import numeric
from .service import CLOSE_READY, MarketService

LOG = logging.getLogger(__name__)
PRODUCTS = ("IF", "IH", "IC", "IM")
IM_START = "2022-07-22"


def monthly_days(sessions, day):
    start = five_years_before(day).isoformat()
    return list({s[:7]: s for s in sessions if start <= s <= day.isoformat()}.values())


def contracts(service, day, refresh=False):
    cached = service.store.get("cffex_closes", day)
    if cached and not refresh:
        return cached

    def fetch():
        stamp = day.replace("-", "")
        frame = ak.futures_hist_daily_cffex(date=stamp)
        prices = {}
        for row in frame.to_dict("records"):
            symbol = row["symbol"].strip()
            if not re.fullmatch(r"(?:IF|IH|IC|IM)\d{4}", symbol):
                continue
            if str(row["date"]) != stamp or symbol in prices:
                raise DataUnavailable(f"{day} 合约日期错误或重复 {symbol}")
            if float(row["open_interest"]) > 0 and float(row["volume"]) > 0:
                close = numeric(row["close"])
                if close is None or close <= 0:
                    raise DataUnavailable(f"{day} {symbol} 收盘价无效")
                prices[symbol] = close
        if not all(any(k.startswith(v) for k in prices) for v in PRODUCTS
                   if v != "IM" or day >= IM_START):
            raise DataUnavailable(f"{day} 中金所收盘数据不全")
        return prices

    prices = service.providers.transport.call("cffex", fetch)
    service.store.put("cffex_closes", day, prices)
    return prices


def seats(ranks: list[RankPosition]):
    members = defaultdict(dict)
    for row in ranks:
        for side in ("long", "short"):
            name = getattr(row, f"{side}_member").strip()
            if not name or name in {"nan", "-", "None"}:
                continue
            member = members[CITIC if is_citic_futures(name) else name]
            for field in ("hands", "change"):
                key = side if field == "hands" else f"{side}_change"
                member[key] = member.get(key, 0) + getattr(row, f"{side}_{field}")
    for member in members.values():
        if "long" in member and "short" in member:
            member["net"] = member["long"] - member["short"]
            member["published_change"] = member["long_change"] - member["short_change"]
    return dict(members)


def compare_members(today, previous):
    for name, member in today.items():
        before = previous.get(name, {}).get("net")
        if before is not None and "net" in member:
            member["previous"] = before
            member["delta"] = member["net"] - before
    return today


def premium(prices, spot, variety, symbol=None):
    if not spot or spot <= 0:
        raise DataUnavailable(f"{variety} 缺少同日指数收盘价")
    if symbol is None:
        symbol = min((s for s in prices if s.startswith(variety)), default=None)
    if symbol not in prices:
        raise DataUnavailable(f"{variety} 缺少可比合约收盘价")
    close = prices[symbol]
    return {"contract": symbol, "spot": spot, "close": close, "points": close - spot,
            "rate": (close / spot - 1) * 100}


def position_words(before, after):
    change = after - before
    if change == 0:
        return "净仓持平"
    if after == 0:
        return "净仓归零"
    side = "净多" if after > 0 else "净空"
    if before * after <= 0:
        return f"转为{side} {abs(after):,} 手"
    action = "增加" if abs(after) > abs(before) else "减少"
    return f"{side}{action} {abs(change):,} 手"


def history_row(service, day, closes, current=None):
    try:
        prices = contracts(service, day)
    except DataUnavailable as error:
        LOG.warning("%s", error)
        prices = {}
    row = {"day": day}
    for v in PRODUCTS:
        if v == "IM" and day < IM_START:
            continue
        if current is None:
            raw = service.cached_daily_data(
                "cffex_ranks", f"{day}:{v}",
                lambda: service.providers.futures_ranks(date.fromisoformat(day), v), False,
            )
            members = seats([RankPosition(*r) for r in raw or []])
        else:
            members = current[v]
        row[v] = {"net": members.get(CITIC, {}).get("net")}
        spot = closes[v].get(date.fromisoformat(day))
        if spot and prices:
            row[v].update(premium(prices, spot, v))
    return row


def leverage_data(service: MarketService, now: datetime, requested: date | None, refresh: bool):
    cutoff = requested or now.date()
    if cutoff > now.date():
        raise DataUnavailable("报告日期不能晚于今天")
    sessions = service.sessions(cutoff, now.date())
    if len(sessions) < 6:
        raise DataUnavailable("缺少相邻交易日")
    prev, day = sessions[-2:]
    if requested and day != requested.isoformat():
        raise DataUnavailable(f"{requested} 为非交易日")
    if day == now.date().isoformat() and now.time() < CLOSE_READY:
        raise DataUnavailable("请在当日收盘且中金所公布榜单后生成晚报")
    if prev < IM_START:
        raise DataUnavailable("需四个品种均有连续两日的榜单")
    end = date.fromisoformat(day)
    raw = load_session_ranks(service, end, refresh)
    prior = load_session_ranks(service, date.fromisoformat(prev), False)
    if not session_complete(raw) or not session_complete(prior):
        raise DataUnavailable(f"{day} 或 {prev} 的四品种持仓排名尚未齐全")
    members, totals = {}, {}
    for v in PRODUCTS:
        members[v] = compare_members(seats(raw[v]), seats(prior[v]))
        if "delta" not in members[v].get(CITIC, {}):
            raise DataUnavailable(f"{v} 中信两日多空榜数据不全，无法确定标题")
        totals[v] = {}
        for side in ("long", "short"):
            totals[v][side] = sum(getattr(r, side + "_hands") for r in raw[v])
            totals[v][side + "_previous"] = sum(getattr(r, side + "_hands") for r in prior[v])
        t = totals[v]
        t["net"] = t["long"] - t["short"]
        t["delta"] = t["net"] - (t["long_previous"] - t["short_previous"])
    citic = {field: sum(members[v][CITIC][field] for v in PRODUCTS)
             for field in ("long", "short", "previous", "net", "delta", "published_change",
                           "long_change", "short_change")}
    prices, previous_prices = contracts(service, day, refresh), contracts(service, prev)
    transport = service.providers.transport
    closes = {v: daily_index_value(transport, code, "close", five_years_before(end), end)
              for v, code in FUTURES_INDEX_CODES.items()}
    basis = {}
    for v in PRODUCTS:
        current = premium(prices, closes[v].get(end), v)
        symbol = current["contract"]
        previous_spot = closes[v].get(date.fromisoformat(prev))
        before = premium(previous_prices, previous_spot, v, symbol) if symbol in previous_prices else None
        current["previous"] = before
        current["change_bp"] = (current["rate"] - before["rate"]) * 100 if before else None
        basis[v] = current

    # An archived evening edition should not use balances disclosed the following morning.
    points, gaps = margin_history(transport, date.fromisoformat(prev))
    latest = points[-1]
    ratios = [p.ratio for p in points]
    if len(ratios) < 1000 or latest.day.isoformat() < sessions[-6]:
        raise DataUnavailable("两融五年有效日期不足或最新数据滞后超过五个交易日")
    margin = {
        "day": str(latest.day), "balance": latest.balance, "cap": latest.market_cap,
        "ratio": latest.ratio, "percentile": 100 * sum(x <= latest.ratio for x in ratios) / len(ratios),
        "previous_day": str(points[-2].day), "balance_change": latest.balance - points[-2].balance,
        "ratio_change_bp": (latest.ratio - points[-2].ratio) * 100,
        "history": [{"day": str(p.day), "ratio": p.ratio, "balance": p.balance,
                     "cap": p.market_cap, "shanghai": p.shanghai_close} for p in points],
        "missing": [str(d) for d in gaps],
    }
    history = [history_row(service, d, closes, members if d == day else None)
               for d in monthly_days(sessions, end)]
    for v in PRODUCTS:
        eligible = [r[v] for r in history if v in r]
        if any(sum(row.get(field) is not None for row in eligible) < .9 * len(eligible)
               for field in ("rate", "net")):
            raise DataUnavailable(f"{v} 月末持仓或基差缺失超过一成，需补齐历史数据")
    title = (f"中信期指{position_words(citic['previous'], citic['net'])}，"
             f"两融占比处于近五年 {margin['percentile']:.1f}% 分位")
    return {"title": title, "day": day, "previous_day": prev, "citic": citic, "members": members,
            "totals": totals, "basis": basis, "history": history, "margin": margin}



def leverage_report(directory, service, now, requested=None, refresh=False):
    data = leverage_data(service, now, requested, refresh)
    html, markdown = render_article(data)
    stem = directory / f"leverage-{data['day']}"
    documents = {
        ".html": html, ".md": markdown,
        ".json": json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False),
    }
    for suffix, body in documents.items():
        write_bytes(stem.with_suffix(suffix), body.encode("utf-8"))
    prune_reports(directory, date.fromisoformat(data["day"]), ("leverage",), 2)
    return [stem.with_suffix(suffix) for suffix in documents]
