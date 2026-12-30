"""Read-only time series for the workbench. Nothing here triggers ingestion."""

import math
import sqlite3
from contextlib import closing
from pathlib import Path

from .ingest.a_share_turnover import BSE_START
from .ingest.ths_market import market_table
from .ingest.ths_valuation import TABLES

BSE_MARGIN_START = "2023-02-13"
BENCHMARKS = {"szzs": "上证指数", "hs300": "沪深300", "zz1000": "中证1000",
              "cyb": "创业板指", "spx": "标普500"}
Series = dict[str, float]


class History:
    def __init__(self, db: sqlite3.Connection):
        self.db = db
        self.tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}

    def read(self, table, column, *, code=None, monthly=False) -> Series:
        # Identifiers are fixed by the definitions below, never taken from the URL.
        if table not in self.tables:
            return {}
        day = "month" if monthly else "trade_date"
        query = f"SELECT {day}, {column} FROM {table}"
        params = ()
        if code:
            key = "contract_code" if table == "cffex_futures_daily" else "series_code"
            query += f" WHERE {key}=?"
            params = (code,)
        return {d: v for d, v in self.db.execute(query + f" ORDER BY {day}", params)
                if v is not None and math.isfinite(v)}

    def market(self, field):
        # Historical totals may have been stored without Beijing during partial updates.
        return self.read("a_share_market_daily",
                         f"CASE WHEN trade_date < '{BSE_START}' OR beijing_{field} IS NOT NULL "
                         f"THEN total_{field} END")

    def sessions(self):
        return [r[0] for r in self.db.execute(
            "SELECT trade_date FROM market_calendar WHERE cn_open=1 ORDER BY trade_date"
        )] if "market_calendar" in self.tables else []


def _history(values):
    # Keep a buffer for different end dates across trading calendars.
    if not values:
        return {}
    end = max(values)
    start = str(int(end[:4]) - 11) + end[4:]
    return {d: v for d, v in values.items() if d >= start}


def _metric(name, unit, values, note, **extra):
    return {"name": name, "unit": unit, "values": _history(values), "note": note, **extra}


def _ratio(a, b, scale=1):
    return {day: value / b[day] * scale for day, value in a.items() if b.get(day, 0) > 0}


def _difference(a, b):
    return {day: value - b[day] for day, value in a.items() if day in b}


def _scaled(values, divisor):
    return {day: value / divisor for day, value in values.items()}


def _mean20(values, days):
    result = {}
    for i in range(19, len(days)):
        window = days[i - 19:i + 1]
        if all(day in values for day in window):
            result[days[i]] = math.fsum(values[day] for day in window) / 20
    return result


def _margin(h):
    fields = ("margin_balance", "financing_balance", "lending_balance", "financing_buy",
              "financing_repay")
    markets = []
    for venue in ("sse", "szse", "bse"):
        table = f"{venue}_margin_summary"
        markets.append({row[0]: row[1:] for row in h.db.execute(
            f"SELECT trade_date, {', '.join(fields)} FROM {table}"
        )} if table in h.tables else {})
    totals = [{} for _ in fields]
    for day in sorted(markets[0].keys() & markets[1].keys()):
        active = markets if day >= BSE_MARGIN_START else markets[:2]
        if any(day not in market for market in active):
            continue
        for series, amounts in zip(totals, zip(*(market[day] for market in active))):
            if all(n is not None and math.isfinite(n) for n in amounts):
                series[day] = sum(amounts)
    balance, financing, lending, buy, repay = totals
    amount, cap = h.market("amount"), h.market("float_cap")
    participation = _ratio(buy, amount, 100)
    days = sorted(set(h.sessions()).union(amount, balance, *markets))
    return [
        _metric("两融余额占流通市值", "%", _ratio(balance, cap, 100),
                "观察杠杆规模。流通市值下跌也会推高占比，可与两融余额对照。", denominator="流通市值"),
        _metric("两融余额 / A股成交额", "倍", _ratio(balance, amount),
                "余额相当于当日成交额的多少倍。缩量会放大倍数，可对照下方 20 日口径。", denominator="当日成交额"),
        _metric("两融余额 / 20 日均成交额", "倍", _ratio(balance, _mean20(amount, days)),
                "分母取含当日的 20 个交易日 A 股日均成交额，减少单日放量、缩量的影响。"),
        _metric("融资净买入额", "亿元", _scaled(_difference(buy, repay), 1e8),
                "融资买入额减偿还额。正值表示净买入，负值表示净偿还。"),
        _metric("融资买入占成交额", "%", participation,
                "当日融资买入额与 A 股成交额之比，反映杠杆交易活跃度。"),
        _metric("融资买入占比 · 20 日均值", "%", _mean20(participation, days),
                "对每日融资买入占比取 20 个交易日的算术平均，观察持续性。"),
        _metric("两融余额", "亿元", _scaled(balance, 1e8), "融资余额与融券余额合计，反映未了结的杠杆规模。", key="balance"),
        _metric("融资余额", "亿元", _scaled(financing, 1e8), "未偿还的融资金额，可结合净买入额判断增减方向。"),
        _metric("融券余额", "亿元", _scaled(lending, 1e8), "未偿还融券的市值，同时受价格及余量影响。"),
        _metric("融券余额占两融", "%", _ratio(lending, balance, 100), "观察两融结构变化，跨期比较需留意融券规则调整。"),
    ]


def _liquidity(h):
    amount, cap = h.market("amount"), h.market("float_cap")
    shares = {}
    if {"etf_catalog", "etf_shares_daily"} <= h.tables:
        shares = dict(h.db.execute("""
            SELECT trade_date, SUM(shares)/1e8 FROM etf_shares_daily JOIN etf_catalog USING(etf_code)
            GROUP BY trade_date HAVING COUNT(shares)=(SELECT COUNT(*) FROM etf_catalog)
            ORDER BY trade_date
        """))
    days = sorted(set(h.sessions()).union(shares, amount))
    change = {b: shares[b] - shares[a] for a, b in zip(days, days[1:])
              if a in shares and b in shares}
    return [
        _metric("A股成交额", "亿元", _scaled(amount, 1e8), "沪深京 A 股当日成交金额合计。"),
        _metric("成交额占流通市值", "%", _ratio(amount, cap, 100), "用成交金额衡量全市场换手强度。"),
        _metric("A股流通市值", "万亿元", _scaled(cap, 1e12), "沪深京 A 股流通股本对应的市值。"),
        _metric("宽基 ETF 份额净变化", "亿份", change, "跟踪清单内全部 ETF 的份额合计较上一交易日的变化，不代表资金金额。"),
        *[_metric(name, "点", h.read("index_" + code, "close"), "指数收盘点位，可切换基准对照大小盘走势。")
          for code, name in (("hs300", "沪深300"), ("zz1000", "中证1000"), ("cyb", "创业板指"), ("kc50", "科创50"))],
    ]


def _valuation(h, ths_path):
    pe = h.read("index_hs300", "pe_ttm")
    earnings = {d: 100 / v for d, v in pe.items() if v > 0}
    spread = _difference(earnings, h.read("cn_treasury_10y", "yield_pct"))
    cards = [
        _metric("沪深300 股债收益差", "百分点", spread, "沪深300 盈利收益率减中国 10 年期国债收益率。"),
        _metric("沪深300 PE-TTM", "倍", pe, "与股债收益差使用同一条沪深300 滚动市盈率序列。"),
    ]
    metrics = (("中证1000 PB", TABLES["000852"], "pb_mrq"),
               ("恒生指数 PB", market_table("HSI.GI"), "pb"),
               ("中证红利 PE-TTM", TABLES["000922"], "pe_ttm"),
               ("创业板指 PE-TTM", TABLES["399006"], "pe_ttm"))
    values = [{} for _ in metrics]
    if ths_path and ths_path.is_file():
        with closing(sqlite3.connect(ths_path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            ths = History(db)
            values = [ths.read(table, field) for _, table, field in metrics]
    for (name, _, field), data in zip(metrics, values):
        title = {"pb": "基金估值市净率", "pb_mrq": "简况市净率（MRQ）", "pe_ttm": "简况滚动市盈率"}[field]
        cards.append(_metric(name, "倍", data, f"同花顺{title}。分位越高，估值在所选区间内越靠上。"))
    return cards


def _basis(h):
    return [_metric(f"{code} · {name}基差率", "%", h.read("cffex_futures_daily", "basis_pct", code=code),
                    "主连收盘相对现货的升贴水率。负值为贴水，换月可能造成跳变。")
            for code, name in (("IF", "沪深300"), ("IH", "上证50"), ("IC", "中证500"), ("IM", "中证1000"))]


def _rates(h):
    cn, us = (h.read(f"{country}_treasury_10y", "yield_pct") for country in ("cn", "us"))
    spread = {day: points * 100 for day, points in _difference(cn, us).items()}
    return [
        _metric("中国 10 年期国债", "%", cn, "长期无风险利率的参考指标。"),
        _metric("美国 10 年期国债", "%", us, "观察美元长期利率环境。"),
        _metric("中美 10 年期国债利差", "BP", spread, "中国收益率减美国收益率，100 BP 等于 1 个百分点。"),
        _metric("美元兑人民币", "元", h.read("global_indicator_daily", "close", code="USDCNY"), "报价上行表示人民币相对美元贬值。"),
        _metric("美元指数", "点", h.read("global_indicator_daily", "close", code="DXY"), "美元相对一篮子货币的强弱。"),
    ]


def _global(h):
    copper, oil = (h.read("commodity_daily", "close", code=code) for code in ("LME_CU_CASH", "BRENT"))
    return [
        _metric("VIX 波动率指数", "点", h.read("global_indicator_daily", "close", code="VIX"), "观察美股期权市场的预期波动。"),
        _metric("铜油比", "桶/吨", _ratio(copper, oil), "LME 铜现货结算价除以布伦特原油连续收盘价。"),
        _metric("黄金", "美元/盎司", h.read("global_indicator_daily", "close", code="GOLD"), "美元计价的黄金价格。"),
        _metric("LME 铜", "美元/吨", copper, "伦敦金属交易所铜现货结算价。"),
        _metric("布伦特原油", "美元/桶", oil, "布伦特原油连续收盘价。"),
        *[_metric(name, "点", h.read("index_" + code, "close"), "按当地交易日记录收盘点位。")
          for code, name in (("spx", "标普500"), ("ndx", "纳斯达克100"), ("dji", "道琼斯"), ("hsi", "恒生指数"))],
    ]


def _macro(h):
    return [_metric(name, unit, h.read(f"cn_{table}_monthly", field, monthly=True), note)
            for name, unit, table, field, note in (
                ("制造业 PMI", "点", "pmi", "manufacturing_pmi", "50 为扩张与收缩的分界。"),
                ("非制造业 PMI", "点", "pmi", "non_manufacturing_pmi", "观察非制造业商务活动变化，临界点为 50。"),
                ("CPI 同比", "%", "cpi", "national_yoy_pct", "居民消费价格较上年同月的变化。"),
                ("PPI 同比", "%", "ppi", "yoy_pct", "工业生产者出厂价格较上年同月的变化。"),
                ("M1 同比", "%", "money", "m1_yoy_pct", "狭义货币供应量同比增速，跨期比较需留意统计口径调整。"),
                ("M2 同比", "%", "money", "m2_yoy_pct", "广义货币供应量同比增速。"),
            )]


GROUPS = {
    "margin": ("两融分析", _margin),
    "liquidity": ("量价与资金", _liquidity),
    "valuation": ("估值与股债", _valuation),
    "basis": ("期指基差", _basis),
    "rates": ("利率与汇率", _rates),
    "global": ("海外与商品", _global),
    "macro": ("宏观经济", _macro),
}


def research_data(db: sqlite3.Connection, group: str, ths_path: Path | None = None) -> dict:
    h = History(db)
    build = GROUPS[group][1]
    cards = build(h, ths_path) if group == "valuation" else build(h)
    benchmarks = {}
    if group != "macro":
        for code, name in BENCHMARKS.items():
            closes = h.read("index_" + code, "close")
            if closes:
                benchmarks[code] = {"name": name, "values": _history(closes)}
    return {"cards": cards, "benchmarks": benchmarks, "monthly": group == "macro"}
