"""Standalone charts and commentary for market analysis."""

import json
import re
from dataclasses import dataclass
from datetime import date, timedelta
from io import BytesIO, StringIO
from pathlib import Path
from statistics import median

import akshare as ak
import matplotlib.dates as mdates
import pandas as pd
from bs4 import BeautifulSoup
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from matplotlib.ticker import MaxNLocator

from .douyin import chinese_font
from .models import DataUnavailable
from .outputs import write_bytes
from .providers import Requests, numeric

CSI_HISTORY = "https://www.csindex.com.cn/csindex-home/perf/index-perf"
BOND_HISTORY = "https://yield.chinabond.com.cn/cbweb-pbc-web/pbc/historyQuery"
BOND_SOURCE = "https://yield.chinabond.com.cn/cbweb-pbc-web/pbc/more?locale=cn_zh"
TITLE = "股债收益性价比（沪深300指数）"
FORMULA = "100 ÷ 沪深300滚动市盈率 − 中债10年期国债到期收益率（%）"
PB_LEVELS = (20, 50, 80)
HSI_VALUATION = "https://baifenwei.com/index/hsi/"
SINA_FOREIGN_HISTORY = (
    "https://stock2.finance.sina.com.cn/futures/api/jsonp.php/"
    "var%20_market_close=/"
    "GlobalFuturesService.getGlobalFuturesDailyKLine"
)
WESTMETALL_MARKET_DATA = "https://www.westmetall.com/en/markdaten.php"
COPPER_OIL_TITLE = "铜油比与沪深300"
COPPER_OIL_FORMULA = (
    "LME铜现货结算价（美元/吨） ÷ 布伦特原油连续收盘价（美元/桶）"
)


@dataclass(frozen=True)
class SpreadPoint:
    day: date
    pe: float
    bond_yield: float
    shanghai_close: float

    @property
    def earnings_yield(self) -> float:
        return 100 / self.pe

    @property
    def spread(self) -> float:
        return self.earnings_yield - self.bond_yield


@dataclass(frozen=True)
class CopperOilPoint:
    day: date
    copper: float
    oil: float
    csi300: float

    @property
    def ratio(self) -> float:
        return self.copper / self.oil


def ten_years_before(day: date) -> date:
    return day.replace(year=day.year - 10, day=28 if (day.month, day.day) == (2, 29) else day.day)


def five_years_before(day: date) -> date:
    return day.replace(year=day.year - 5, day=28 if (day.month, day.day) == (2, 29) else day.day)


def daily_index_value(
    transport: Requests, index_code: str, field: str, start: date, end: date
) -> dict[date, float]:
    response = transport.get("csindex", CSI_HISTORY, {
        "indexCode": index_code,
        "startDate": start.strftime("%Y%m%d"),
        "endDate": end.strftime("%Y%m%d"),
    })
    try:
        values = {}
        for row in response.json()["data"]:
            day = date.fromisoformat(str(row["tradeDate"]))
            value = numeric(row[field])
            if start < day <= end and value is not None and value > 0:
                values[day] = value
        return values
    except (ValueError, TypeError, KeyError) as error:
        raise DataUnavailable(f"中证指数 {index_code} 日频数据无法解析：{error}") from error


def daily_bond_yield(transport: Requests, start: date, end: date) -> dict[date, float]:
    values = {}
    while start <= end:
        # The public history query accepts at most one year per request.
        stop = min(end, date(start.year, 12, 31))
        response = transport.get("chinabond", BOND_HISTORY, {
            "startDate": start.isoformat(), "endDate": stop.isoformat(),
            "gjqx": "10", "qxId": "hzsylqx", "locale": "cn_ZH",
        })
        try:
            tables = pd.read_html(StringIO(response.text), match="曲线名称", header=0)
            table = next(t for t in tables if {"曲线名称", "日期", "10年"} <= set(t.columns))
            rates = table.loc[table["曲线名称"] == "中债国债收益率曲线", ["日期", "10年"]]
            for raw_day, raw_rate in rates.itertuples(index=False, name=None):
                day = date.fromisoformat(raw_day)
                rate = numeric(raw_rate)
                if start <= day <= stop and rate is not None:
                    values[day] = rate
        except (StopIteration, ValueError, TypeError) as error:
            raise DataUnavailable(f"中债10年国债收益率数据无法解析（{start} 至 {stop}）") from error
        start = stop + timedelta(days=1)
    return values


def spread_history(transport: Requests, end: date) -> list[SpreadPoint]:
    # Fetch a buffer because the latest common session can precede the requested end.
    start = ten_years_before(end) - timedelta(days=31)
    pe = daily_index_value(transport, "000300", "peg", start, end)
    if not pe:
        raise DataUnavailable("中证指数未返回沪深300滚动市盈率")
    closes = daily_index_value(transport, "000001", "close", start, end)
    if not closes:
        raise DataUnavailable("中证指数未返回上证指数收盘点位")
    yields = daily_bond_yield(transport, min(pe), max(pe))
    days = sorted(pe.keys() & yields.keys() & closes.keys())
    if not days or days[0] > ten_years_before(days[-1]) + timedelta(days=10):
        raise DataUnavailable("沪深300估值、中债收益率与上证指数的共同日期不足以绘制近10年走势")
    cutoff = ten_years_before(days[-1])
    return [SpreadPoint(day, pe[day], yields[day], closes[day]) for day in days if day >= cutoff]


def spread_commentary(points: list[SpreadPoint]) -> str:
    latest = points[-1]
    middle = median(p.spread for p in points)
    gap = latest.spread - middle
    comparison = "与历史中位数持平" if round(gap, 2) == 0 else (
        f"比历史中位数{'高' if gap > 0 else '低'} {abs(gap):.2f} 个百分点"
    )
    return (
        f"# {TITLE}\n\n"
        f"截至 **{latest.day}**，沪深300滚动市盈率为 **{latest.pe:.2f} 倍**，"
        f"对应盈利收益率 **{latest.earnings_yield:.2f}%**。同期中债10年期国债到期收益率为 "
        f"**{latest.bond_yield:.2f}%**，两者相差 **{latest.spread:.2f} 个百分点**。"
        f"同日上证指数收于 **{latest.shanghai_close:,.2f} 点**。\n\n"
        f"在 {points[0].day} 至 {latest.day} 的 {len(points):,} 个共同交易日中，"
        f"股债收益差的中位数为 {middle:.2f} 个百分点，最新值{comparison}。\n\n"
        f"计算口径：{FORMULA}。图中上证指数采用日收盘点位，三条原始序列按交易日匹配。"
        "盈利收益率由市盈率倒数换算，仅供估值比较。\n\n"
        f"数据来源：[中证指数](https://www.csindex.com.cn/#/indices/family/detail?indexCode=000300)"
        f"、[中国债券信息网]({BOND_SOURCE})。\n"
    )


def spread_chart(points: list[SpreadPoint]) -> bytes:
    navy, muted, blue = "#142641", "#465C74", "#1761C1"
    amber = "#996011"
    fonts = ["DejaVu Sans", *chinese_font()]
    fig = Figure(figsize=(7.2, 12.8), dpi=150, facecolor="#F3F7FC")
    canvas = FigureCanvasAgg(fig)
    latest = points[-1]
    days = [p.day for p in points]
    spreads = [p.spread for p in points]
    middle = median(spreads)

    def label(x, y, value, size=14, color=navy, **kwargs):
        fig.text(x, y, value, fontsize=size, color=color, fontfamily=fonts, **kwargs)

    label(.08, .94, "近10年 · 日频", 16, blue, weight="bold")
    label(.08, .884, "股债收益性价比", 32, weight="bold")
    label(.08, .846, "（沪深300指数）", 21, weight="bold")
    label(.08, .81, f"{days[0]}  至  {latest.day}", 15, muted)
    label(.08, .766, "最新收益差", 16, muted)
    label(.08, .701, f"{latest.spread:.2f}", 48, blue, weight="bold")
    label(.35, .713, "个百分点", 15, blue)
    label(.61, .766, "上证指数收盘", 16, muted)
    label(.61, .713, f"{latest.shanghai_close:,.2f} 点", 22, amber, weight="bold")
    label(.08, .662, f"沪深300盈利收益率  {latest.earnings_yield:.2f}%", 16)
    label(.08, .631, f"中债10年期国债到期收益率  {latest.bond_yield:.2f}%", 16)

    label(.105, .587, "左轴  股债收益差（百分点）", 13, blue)
    label(.89, .587, "右轴  上证指数（点）", 13, amber, ha="right")
    ax = fig.add_axes((.105, .298, .785, .267), facecolor="white")
    index_ax = ax.twinx()
    index_ax.spines[["top", "right", "left", "bottom"]].set_visible(False)
    index_ax.tick_params(axis="y", length=0, pad=7, labelsize=12, colors=amber)
    index_ax.yaxis.set_major_locator(MaxNLocator(nbins=5, steps=[1, 2, 5, 10]))
    index_ax.yaxis.set_major_formatter("{x:,.0f}")
    index_ax.set_zorder(1)
    ax.set_zorder(2)
    ax.patch.set_visible(False)
    index_ax.patch.set_visible(True)
    index_ax.patch.set_facecolor("white")
    index_ax.plot(days, [p.shanghai_close for p in points], color=amber, lw=1.15, alpha=.8)
    index_ax.scatter(latest.day, latest.shanghai_close, color=amber, edgecolors="white", s=53, zorder=3)
    ax.grid(axis="y", color="#E0E8F1")
    ax.set_axisbelow(True)
    ax.spines[["top", "right", "left", "bottom"]].set_visible(False)
    ax.tick_params(axis="x", length=0, pad=9, labelsize=13, colors=muted)
    ax.tick_params(axis="y", length=0, pad=7, labelsize=13, colors=blue)
    ax.yaxis.set_major_locator(MaxNLocator(integer=True, nbins=5))
    ax.xaxis.set_major_locator(mdates.YearLocator(2))
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%Y"))
    ax.set_xlim(days[0], days[-1] + timedelta(days=75))
    ax.axhline(middle, color="#64788F", lw=1.2, linestyle="--")
    ax.plot(days, spreads, color=blue, lw=1.45)
    ax.scatter(latest.day, latest.spread, color=blue, edgecolors="white", s=65, zorder=3)
    label(.105, .241, f"虚线为近10年收益差中位数  {middle:.2f} 个百分点", 14, muted)
    label(.08, .177, "计算口径", 16, weight="bold")
    label(.08, .143, "沪深300盈利收益率（100 ÷ 滚动市盈率）", 14, muted)
    label(.08, .117, "减去中债10年期国债到期收益率", 14, muted)
    label(.08, .085, "来源  中证指数 · 中国债券信息网", 14, muted)
    label(.08, .038, "仅供估值比较，不构成投资建议。", 12, muted)
    label(.92, .038, "01 / 01", 12, muted, ha="right")
    output = BytesIO()
    canvas.print_png(output)
    return output.getvalue()


def write_analysis_summary(path: Path, text: str, sections: list[str] | None) -> list[Path]:
    if sections is not None:
        sections.append(text.rstrip())
        return []
    write_bytes(path, text.encode("utf-8"))
    return [path]


def market_analysis_report(
    directory: Path, transport: Requests, end: date, *, sections: list[str] | None = None
) -> list[Path]:
    points = spread_history(transport, end)
    stem = f"equity-bond-spread-{points[-1].day}"
    chart, text = directory / f"{stem}.png", directory / f"{stem}.md"
    write_bytes(chart, spread_chart(points))
    return [chart, *write_analysis_summary(text, spread_commentary(points), sections)]


def foreign_futures_history(
    transport: Requests, symbol: str, end: date, label: str
) -> dict[date, float]:
    response = transport.get(
        "sina", SINA_FOREIGN_HISTORY, {"symbol": symbol, "source": "web"}
    )
    try:
        marker = response.text.find("([")
        if marker < 0:
            raise ValueError("响应中缺少 JSONP 数据")
        rows, _ = json.JSONDecoder().raw_decode(response.text, marker + 1)
        values = {}
        for row in rows:
            day = date.fromisoformat(str(row["date"])[:10])
            close = numeric(row["close"])
            if day <= end and close is not None and close > 0:
                values[day] = close
        return values
    except (AttributeError, TypeError, ValueError, KeyError) as error:
        raise DataUnavailable(f"{label}日频数据无法解析：{error}") from error


def lme_copper_cash_history(
    transport: Requests, start: date, end: date
) -> dict[date, float]:
    months = {
        name: number
        for number, name in enumerate(
            (
                "January", "February", "March", "April", "May", "June",
                "July", "August", "September", "October", "November", "December",
            ),
            start=1,
        )
    }
    values = {}
    for year in range(start.year, end.year + 1):
        response = transport.get(
            "westmetall",
            WESTMETALL_MARKET_DATA,
            {"action": "table", "field": "LME_Cu_cash", "year": str(year)},
        )
        try:
            page = BeautifulSoup(response.text, "html.parser")
            table = page.find("table")
            if table is None:
                raise ValueError("页面缺少数据表")
            for row in table.find_all("tr"):
                cells = [cell.get_text(" ", strip=True) for cell in row.find_all("td")]
                if len(cells) < 2:
                    continue
                match = re.fullmatch(r"(\d{1,2})\.\s+([A-Za-z]+)\s+(\d{4})", cells[0])
                if match is None:
                    continue
                day_number, month_name, year_text = match.groups()
                day = date(int(year_text), months[month_name], int(day_number))
                cash = numeric(cells[1].replace(",", ""))
                if start <= day <= end and cash is not None and cash > 0:
                    values[day] = cash
        except (AttributeError, TypeError, ValueError, KeyError) as error:
            raise DataUnavailable(f"LME铜现货结算价无法解析（{year}）：{error}") from error
    return values


def copper_oil_history(transport: Requests, end: date) -> list[CopperOilPoint]:
    start = five_years_before(end) - timedelta(days=45)
    copper = lme_copper_cash_history(transport, start, end)
    if not copper:
        raise DataUnavailable("Westmetall未返回LME铜现货结算价")
    oil = foreign_futures_history(
        transport, "OIL", end, "布伦特原油连续合约"
    )
    if not oil:
        raise DataUnavailable("新浪财经未返回布伦特原油历史行情")
    closes = daily_index_value(transport, "000300", "close", start, end)
    if not closes:
        raise DataUnavailable("中证指数未返回沪深300收盘点位")
    days = sorted(copper.keys() & oil.keys() & closes.keys())
    if not days:
        raise DataUnavailable("LME铜、布伦特原油与沪深300没有共同交易日")
    latest = days[-1]
    cutoff = five_years_before(latest)
    points = [
        CopperOilPoint(day, copper[day], oil[day], closes[day])
        for day in days
        if day >= cutoff
    ]
    if not points or points[0].day > cutoff + timedelta(days=31):
        raise DataUnavailable("LME铜、布伦特原油与沪深300的共同历史不足以覆盖近5年")
    return points


def copper_oil_commentary(points: list[CopperOilPoint]) -> str:
    latest = points[-1]
    ratios = [point.ratio for point in points]
    closes = [point.csi300 for point in points]
    middle = median(ratios)
    ratio_rank = sum(value <= latest.ratio for value in ratios) / len(ratios)
    csi_rank = sum(value <= latest.csi300 for value in closes) / len(closes)
    return (
        f"# {COPPER_OIL_TITLE}\n\n"
        f"截至 **{latest.day}**，LME铜现货结算价为 **{latest.copper:,.2f} 美元/吨**，"
        f"布伦特原油连续合约收于 **{latest.oil:.2f} 美元/桶**，"
        f"铜油比为 **{latest.ratio:.2f}**。同日沪深300收于 **{latest.csi300:,.2f} 点**。\n\n"
        f"在 {points[0].day} 至 {latest.day} 的 {len(points):,} 个共同交易日中，"
        f"铜油比中位数为 **{middle:.2f}**，最新值位于近5年 **{ratio_rank:.1%} 分位**；"
        f"沪深300收盘点位位于同期 **{csi_rank:.1%} 分位**。\n\n"
        f"计算口径：铜油比 = {COPPER_OIL_FORMULA}。"
        "两条序列均采用日收盘数据，并按日期取交集。铜油比与股指走势的对照仅用于观察跨资产关系。\n\n"
        "数据来源：[Westmetall](https://www.westmetall.com/en/markdaten.php)"
        "、[新浪财经外盘期货](https://finance.sina.com.cn/money/future/hf.html)"
        "、[中证指数](https://www.csindex.com.cn/#/indices/family/detail?indexCode=000300)。\n"
    )


def copper_oil_chart(points: list[CopperOilPoint]) -> bytes:
    navy, muted, blue, copper = "#142641", "#465C74", "#1761C1", "#A55A2A"
    red, green = "#D22B2B", "#17804A"
    fonts = ["DejaVu Sans", *chinese_font()]
    fig = Figure(figsize=(7.2, 12.8), dpi=150, facecolor="#F3F7FC")
    canvas = FigureCanvasAgg(fig)
    days = [point.day for point in points]
    ratios = [point.ratio for point in points]
    closes = [point.csi300 for point in points]
    latest, previous = points[-1], points[-2]
    ratio_middle = median(ratios)
    ratio_change = (latest.ratio / previous.ratio - 1) * 100
    csi_change = (latest.csi300 / previous.csi300 - 1) * 100

    def label(x, y, value, size=14, color=navy, **kwargs):
        fig.text(x, y, value, fontsize=size, color=color, fontfamily=fonts, **kwargs)

    def change_color(value):
        if value > 0:
            return red
        if value < 0:
            return green
        return muted

    label(.08, .94, "LME COPPER / BRENT  ·  近5年", 16, blue, weight="bold")
    label(.08, .883, COPPER_OIL_TITLE, 31, weight="bold")
    label(.08, .838, f"{days[0]}  至  {latest.day}", 16, muted)
    label(.08, .766, "最新铜油比", 16, muted)
    label(.32, .766, f"近5年分位  {sum(value <= latest.ratio for value in ratios) / len(ratios):.1%}", 13, muted)
    label(.08, .704, f"{latest.ratio:.2f}", 44, copper, weight="bold")
    label(.08, .661, f"日变动  {ratio_change:+.2f}%", 14, change_color(ratio_change), weight="bold")
    label(.58, .766, "沪深300", 16, muted)
    label(.58, .704, f"{latest.csi300:,.2f} 点", 29, blue, weight="bold")
    label(.58, .661, f"日变动  {csi_change:+.2f}%", 14, change_color(csi_change), weight="bold")
    label(.08, .622, f"LME铜现货  {latest.copper:,.2f} 美元/吨   ·   布伦特原油  {latest.oil:.2f} 美元/桶", 14, muted)

    label(.105, .591, "左轴  沪深300（点）", 13, blue)
    label(.89, .591, "右轴  铜油比", 13, copper, ha="right")
    csi_ax = fig.add_axes((.105, .300, .785, .267), facecolor="white")
    ratio_ax = csi_ax.twinx()
    ratio_ax.patch.set_visible(False)
    ratio_ax.spines[["top", "right", "left", "bottom"]].set_visible(False)
    csi_ax.spines[["top", "right", "left", "bottom"]].set_visible(False)
    csi_ax.grid(axis="y", color="#E0E8F1")
    csi_ax.set_axisbelow(True)
    csi_ax.tick_params(axis="x", length=0, pad=9, labelsize=13, colors=muted)
    csi_ax.tick_params(axis="y", length=0, pad=7, labelsize=13, colors=blue)
    ratio_ax.tick_params(axis="y", length=0, pad=7, labelsize=13, colors=copper)
    ratio_ax.yaxis.set_major_locator(MaxNLocator(nbins=5))
    ratio_ax.yaxis.set_major_formatter("{x:,.0f}")
    csi_ax.yaxis.set_major_locator(MaxNLocator(nbins=5, steps=[1, 2, 5, 10]))
    csi_ax.yaxis.set_major_formatter("{x:,.0f}")
    csi_ax.set_xticks(
        [
            date(year, 1, 1)
            for year in range(days[0].year, latest.day.year + 1)
            if date(year, 1, 1) >= days[0]
        ]
    )
    csi_ax.xaxis.set_major_formatter(mdates.DateFormatter("%Y"))
    csi_ax.set_xlim(days[0], days[-1] + timedelta(days=45))
    ratio_ax.axhline(
        ratio_middle, color=copper, lw=1.1, linestyle=(0, (3, 3)), alpha=.58
    )
    ratio_ax.plot(days, ratios, color=copper, lw=1.35)
    csi_ax.plot(days, closes, color=blue, lw=1.35)
    ratio_ax.scatter(latest.day, latest.ratio, color=copper, edgecolors="white", s=56, zorder=4)
    csi_ax.scatter(latest.day, latest.csi300, color=blue, edgecolors="white", s=56, zorder=4)
    label(.105, .245, f"虚线为近5年铜油比中位数  {ratio_middle:.2f}", 14, muted)
    label(.08, .178, "计算口径", 16, weight="bold")
    label(.08, .145, f"铜油比 = {COPPER_OIL_FORMULA}", 12.5, muted)
    label(.08, .117, "沪深300采用中证指数日收盘点位，两条序列仅保留共同交易日。", 13, muted)
    label(.08, .083, "来源  Westmetall · 新浪财经外盘期货 · 中证指数", 14, muted)
    label(.08, .038, "仅供跨资产走势对照，不构成投资建议。", 12, muted)
    label(.92, .038, "01 / 01", 12, muted, ha="right")
    output = BytesIO()
    canvas.print_png(output)
    return output.getvalue()


def copper_oil_report(
    directory: Path, transport: Requests, end: date, *, sections: list[str] | None = None
) -> list[Path]:
    points = copper_oil_history(transport, end)
    stem = f"copper-oil-csi300-{points[-1].day}"
    chart, text = directory / f"{stem}.png", directory / f"{stem}.md"
    write_bytes(chart, copper_oil_chart(points))
    return [chart, *write_analysis_summary(text, copper_oil_commentary(points), sections)]


def csi1000_pb_history(transport: Requests, end: date) -> pd.Series:
    def load() -> pd.Series:
        frame = ak.stock_index_pb_lg(symbol="中证1000").sort_values("日期")
        dates = pd.to_datetime(frame["日期"])
        pb = pd.to_numeric(frame["市净率"], errors="coerce")
        valid = (dates <= pd.Timestamp(end)) & (pb > 0) & (pb < float("inf"))
        monthly = pd.Series(pb[valid].to_numpy(), index=pd.DatetimeIndex(dates[valid]))
        monthly = monthly[~monthly.index.to_period("M").duplicated(keep="last")]
        if monthly.empty:
            raise DataUnavailable("乐咕乐股未返回中证1000市净率")
        cutoff = ten_years_before(monthly.index[-1].date())
        history = monthly.loc[pd.Timestamp(cutoff):]
        if len(history) < 120:
            raise DataUnavailable("中证1000市净率不足以覆盖近10年月度样本")
        return history

    return transport.call("legulegu", load)


def csi1000_pb_chart(history: pd.Series, levels: pd.Series, rank: float) -> bytes:
    navy, muted, blue = "#142641", "#465C74", "#1761C1"
    colors = ("#15736F", "#52647D", "#90611A")
    fonts = ["DejaVu Sans", *chinese_font()]
    fig = Figure(figsize=(7.2, 12.8), dpi=150, facecolor="#F3F7FC")
    canvas = FigureCanvasAgg(fig)

    def label(x, y, value, size=14, color=navy, **kwargs):
        fig.text(x, y, value, fontsize=size, color=color, fontfamily=fonts, **kwargs)

    latest = history.iloc[-1]
    start, end = (stamp.date() for stamp in (history.index[0], history.index[-1]))
    label(.08, .94, "000852  /  近10年估值", 16, blue, weight="bold")
    label(.08, .883, "中证1000市净率走势", 31, weight="bold")
    label(.08, .838, f"{start}  至  {end}", 16, muted)
    label(.08, .766, "最新市净率", 16, muted)
    label(.08, .704, f"{latest:.2f} 倍", 37, blue, weight="bold")
    label(.58, .766, "近10年分位", 16, muted)
    label(.58, .704, f"{rank:.1%}", 37, blue, weight="bold")
    label(.08, .642, "历史取月末，未结束月份取最新值", 15, muted)
    label(.105, .595, "市净率（倍）", 15, muted)

    ax = fig.add_axes((.105, .32, .805, .255), facecolor="white")
    ax.grid(axis="y", color="#E0E8F1")
    ax.set_axisbelow(True)
    ax.spines[["top", "right", "left", "bottom"]].set_visible(False)
    ax.tick_params(axis="both", length=0, pad=8, labelsize=13, colors=muted)
    ax.yaxis.set_major_locator(MaxNLocator(nbins=5))
    ax.xaxis.set_major_locator(mdates.YearLocator(2))
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%Y"))
    ax.set_xlim(start, end + timedelta(days=70))
    for index, (level, color) in enumerate(zip(PB_LEVELS, colors)):
        threshold = levels[level / 100]
        ax.axhline(threshold, color=color, linestyle="--", lw=1.25)
        x = .105 + index * .28
        label(x, .248, f"—  {level}% 分位线", 13, color)
        label(x, .216, f"{threshold:.2f} 倍", 17, color, weight="bold")
    ax.plot(history.index, history.to_numpy(), color=blue, lw=1.7)
    ax.scatter(end, latest, color=blue, edgecolors="white", s=56, zorder=3)
    label(.08, .114, "口径  成分股整体市净率", 14, muted)
    label(.08, .038, "仅供估值参考，不构成投资建议。", 12, muted)
    label(.92, .038, "01 / 01", 12, muted, ha="right")
    output = BytesIO()
    canvas.print_png(output)
    return output.getvalue()


def csi1000_pb_report(
    directory: Path, transport: Requests, end: date, *, sections: list[str] | None = None
) -> list[Path]:
    history = csi1000_pb_history(transport, end)
    latest = history.iloc[-1]
    levels = history.quantile([level / 100 for level in PB_LEVELS])
    rank = (history <= latest).mean()
    start, end = (stamp.date() for stamp in (history.index[0], history.index[-1]))
    thresholds = "，".join(f"{level}% 分位线为 {levels[level / 100]:.2f} 倍" for level in PB_LEVELS)
    summary = (
        "# 中证1000市净率走势\n\n"
        f"截至 **{end}**，中证1000（000852）市净率为 **{latest:.2f} 倍**，"
        f"位于近10年的 **{rank:.1%} 分位**。{thresholds}。\n\n"
        f"统计区间为 {start} 至 {end}。"
        "采用成分股整体市净率，历史取月末，未结束月份取最新值。\n"
    )
    stem = f"csi1000-pb-{end}"
    png_path, markdown_path = directory / f"{stem}.png", directory / f"{stem}.md"
    write_bytes(png_path, csi1000_pb_chart(history, levels, rank))
    return [png_path, *write_analysis_summary(markdown_path, summary, sections)]


def hsi_pb_report(
    directory: Path, transport: Requests, end: date, *, sections: list[str] | None = None
) -> list[Path]:
    response = transport.get("baifenwei", HSI_VALUATION)
    page = BeautifulSoup(response.text, "html.parser")
    try:
        meta = page.select_one(".index-meta")
        observed = meta.find(string=lambda text: "估值数据日" in text)
        day = date.fromisoformat(observed.parent.strong.get_text(strip=True))
        card = next(
            card for card in page.select("article.metric-card")
            if card.select_one(".metric-name").get_text(strip=True) == "PB · 市净率"
        )
        pb = numeric(card.select_one(".metric-value").get_text(strip=True))
        percentile = card.select_one(".metric-sub")
        rank_text = percentile.strong.get_text(strip=True)
        if "近10年百分位" not in "".join(percentile.get_text().split()) or not rank_text.endswith("%"):
            raise ValueError("缺少近10年PB分位")
        rank = numeric(rank_text[:-1])
        if pb is None or pb <= 0 or rank is None or not 0 <= rank <= 100:
            raise ValueError("PB或分位无效")
    except (AttributeError, StopIteration, TypeError, ValueError) as error:
        raise DataUnavailable(f"恒生指数PB指标无法解析：{error}") from error
    if day > end:
        raise DataUnavailable(f"恒生指数PB仅提供最新读数（{day}），晚于指定截止日 {end}")

    try:
        history = hsi_pb_percentile_history(page, day)
    except (ValueError, TypeError, KeyError) as error:
        raise DataUnavailable(f"恒生指数PB分位走势无法解析：{error}") from error
    path = directory / f"hsi-pb-{day}.md"
    chart = path.with_suffix(".png")
    text = (
        "# 恒生指数PB分位\n\n"
        f"截至 **{day}**，恒生指数（HSI）市净率为 **{pb:.2f} 倍**，"
        f"处于近10年 **{rank:.1f}% 分位**。\n\n"
        f"图中历史走势覆盖 {history[0][0]} 至 {history[-1][0]}。\n"
    )
    write_bytes(chart, hsi_pb_chart(history, day, pb, rank))
    return [chart, *write_analysis_summary(path, text, sections)]


def hsi_pb_percentile_history(page: BeautifulSoup, end: date) -> list[tuple[date, float]]:
    cutoff = ten_years_before(end)
    for script in page.find_all("script", string=lambda text: text and '"pb_pct"' in text):
        source = script.string
        if source is None:
            continue
        match = re.search(r"\bvar d\s*=\s*(?=\[)", source)
        if not match:
            continue
        rows, _ = json.JSONDecoder().raw_decode(source, match.end())
        values = {}
        for row in rows:
            day = date.fromisoformat(row["date"])
            rank = numeric(row["pb_pct"])
            if cutoff <= day <= end and rank is not None and 0 <= rank <= 100:
                values[day] = rank
        if len(values) > 1 and min(values) <= cutoff + timedelta(days=31):
            return sorted(values.items())
    raise ValueError("缺少完整近10年历史分位序列")


def hsi_pb_chart(
    history: list[tuple[date, float]], day: date, pb: float, rank: float
) -> bytes:
    navy, muted, blue = "#142641", "#465C74", "#1761C1"
    fonts = ["DejaVu Sans", *chinese_font()]
    fig = Figure(figsize=(7.2, 12.8), dpi=150, facecolor="#F3F7FC")
    canvas = FigureCanvasAgg(fig)
    days, ranks = zip(*history)

    def label(x, y, text, size=14, color=navy, **kwargs):
        fig.text(x, y, text, fontsize=size, color=color, fontfamily=fonts, **kwargs)

    label(.08, .94, "HSI  /  近10年估值", 16, blue, weight="bold")
    label(.08, .883, "恒生指数市净率分位", 31, weight="bold")
    label(.08, .838, f"历史走势  {days[0]}  至  {days[-1]}", 16, muted)
    label(.08, .766, "最新市净率", 16, muted)
    label(.08, .704, f"{pb:.2f} 倍", 37, blue, weight="bold")
    label(.58, .766, "近10年分位", 16, muted)
    label(.58, .704, f"{rank:.1f}%", 37, blue, weight="bold")
    label(.08, .642, f"最新估值日期  {day}", 15, muted)
    label(.105, .595, "市净率历史分位（%）", 15, muted)
    ax = fig.add_axes((.105, .236, .805, .336), facecolor="white")
    ax.grid(axis="y", color="#E0E8F1")
    ax.set_axisbelow(True)
    ax.spines[["top", "right", "left", "bottom"]].set_visible(False)
    ax.tick_params(axis="both", length=0, pad=8, labelsize=13, colors=muted)
    ax.xaxis.set_major_locator(mdates.YearLocator(2))
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%Y"))
    ax.set_xlim(days[0], days[-1] + timedelta(days=70))
    ax.set_ylim(0, 100)
    ax.set_yticks((0, 20, 50, 80, 100))
    for level in PB_LEVELS:
        ax.axhline(level, color="#64788F", linestyle="--", lw=1.1)
    ax.plot(days, ranks, color=blue, lw=1.5)
    ax.scatter(days[-1], ranks[-1], color=blue, edgecolors="white", s=52, zorder=3)
    label(.105, .164, "虚线  20% / 50% / 80% 分位水位", 15, muted)
    label(.08, .038, "仅供估值参考，不构成投资建议。", 12, muted)
    label(.92, .038, "01 / 01", 12, muted, ha="right")
    output = BytesIO()
    canvas.print_png(output)
    return output.getvalue()
