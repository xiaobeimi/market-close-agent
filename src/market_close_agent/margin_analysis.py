"""Five-year margin leverage ratios versus the Shanghai Composite."""

import json
from dataclasses import asdict, dataclass
from datetime import date, timedelta
from io import BytesIO
from pathlib import Path

import matplotlib.dates as mdates
from matplotlib.backends.backend_svg import FigureCanvasSVG
from matplotlib.figure import Figure
from matplotlib.ticker import MaxNLocator

from .douyin import chinese_font
from .market_analysis import daily_index_value, five_years_before, write_analysis_summary
from .models import DataUnavailable
from .outputs import RISK_NOTICE, write_bytes
from .providers import Requests, numeric

MARGIN_URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"
TITLE = "两融余额与交易额占比"


@dataclass(frozen=True)
class MarginPoint:
    day: date
    financing: float
    lending: float
    financing_buy: float
    lending_sell: float
    margin_trade: float
    balance_ratio: float
    trade_ratio: float
    shanghai_close: float

    @property
    def balance(self):
        return self.financing + self.lending


def ratio_percentile(values: list[float], percent: float) -> float:
    ordered = sorted(values)
    if not ordered:
        raise DataUnavailable("两融占比没有可计算分位的记录")
    if len(ordered) == 1:
        return ordered[0]
    rank = (len(ordered) - 1) * percent / 100
    low = int(rank)
    high = min(low + 1, len(ordered) - 1)
    weight = rank - low
    return ordered[low] * (1 - weight) + ordered[high] * weight


def _positive(value: float | None) -> bool:
    return value is not None and value > 0


def margin_statistics(transport: Requests, start: date, end: date) -> dict[date, MarginPoint]:
    values = {}
    page, pages, expected = 1, 1, None
    while page <= pages:
        response = transport.get("eastmoney", MARGIN_URL, {
            "reportName": "RPT_MARGIN_DATASTATISTICS", "columns": "ALL", "source": "WEB",
            "sortColumns": "TRADE_DATE", "sortTypes": "-1",
            "pageNumber": page, "pageSize": 500,
            "filter": f"(TRADE_DATE>='{start}')(TRADE_DATE<='{end}')",
        })
        try:
            payload = response.json()
            result = payload["result"]
            if not payload["success"] or not result["data"]:
                raise ValueError("未返回两融市场统计")
            if expected is None:
                pages, expected = int(result["pages"]), int(result["count"])
                if not 1 <= pages <= 100 or expected <= 0:
                    raise ValueError("分页信息无效")
            elif int(result["count"]) != expected or int(result["pages"]) != pages:
                raise ValueError("分页期间历史记录发生变化，请重试")
            for row in result["data"]:
                day = date.fromisoformat(row["TRADE_DATE"][:10])
                financing, lending, total = (
                    numeric(row[key]) for key in ("FIN_BALANCE", "LOAN_BALANCE", "MARGIN_BALANCE")
                )
                buy, sell, trade = (
                    numeric(row[key]) for key in ("FIN_BUY_AMT", "LOAN_SELL_AMT", "MARGIN_BALANCE_TRADE")
                )
                balance_ratio, trade_ratio, close = (
                    numeric(row[key]) for key in ("MARGIN_A_RATIO", "MARGIN_A_TRADE", "CLOSE_PRICE")
                )
                if (
                    row.get("MARKET") != "三市"
                    or day in values
                    or not start <= day <= end
                    or not _positive(financing)
                    or lending is None or lending < 0
                    or not _positive(total)
                    or abs(financing + lending - total) > 1
                    or not _positive(buy)
                    or sell is None or sell < 0
                    or not _positive(trade)
                    or abs(buy + sell - trade) > 1
                    or not _positive(balance_ratio)
                    or not _positive(trade_ratio)
                    or not _positive(close)
                ):
                    raise ValueError(f"{day} 两融统计重复、口径不符或字段无效")
                values[day] = MarginPoint(
                    day, financing, lending, buy, sell, trade,
                    balance_ratio, trade_ratio, close,
                )
        except (ValueError, TypeError, KeyError) as error:
            raise DataUnavailable(f"两融市场统计无法解析：{error}") from error
        page += 1
    if len(values) != expected:
        raise DataUnavailable("两融市场统计分页不完整")
    return values


def margin_history(transport: Requests, end: date) -> tuple[list[MarginPoint], list[date]]:
    start = five_years_before(end) - timedelta(days=31)
    statistics = margin_statistics(transport, start, end)
    closes = daily_index_value(transport, "000001", "close", start, end)
    days = sorted(day for day in statistics if day in closes)
    if not days:
        raise DataUnavailable("两融统计和上证指数没有共同日期")
    cutoff = five_years_before(days[-1])
    days = [day for day in days if day >= cutoff]
    if days[0] > cutoff + timedelta(days=10):
        raise DataUnavailable("共同数据不足近五年")
    missing = {day for day in closes if days[0] <= day <= days[-1]} - set(days)
    points = []
    for day in days:
        row = statistics[day]
        points.append(MarginPoint(
            day, row.financing, row.lending, row.financing_buy, row.lending_sell,
            row.margin_trade, row.balance_ratio, row.trade_ratio, closes[day],
        ))
    return points, sorted(missing)


def _series_percentiles(points, attr: str) -> tuple[float, float]:
    values = [getattr(point, attr) for point in points]
    return ratio_percentile(values, 30), ratio_percentile(values, 70)


def margin_commentary(points, missing=()):
    latest, first = points[-1], points[0]
    balance_p30, balance_p70 = _series_percentiles(points, "balance_ratio")
    trade_p30, trade_p70 = _series_percentiles(points, "trade_ratio")
    gap_note = ("历史部分交易日缺少同日统计，图中断线展示，统计仅涵盖共同日期。\n\n"
                if missing else "")
    return (
        f"# {TITLE}\n\n"
        f"截至 **{latest.day}**，沪深北两融余额为 **{latest.balance / 1e8:,.2f} 亿元**，"
        f"占 A 股流通市值 **{latest.balance_ratio:.2f}%**。"
        f"当日两融交易额为 **{latest.margin_trade / 1e8:,.2f} 亿元**，"
        f"其中融资买入额 {latest.financing_buy / 1e8:,.2f} 亿元，"
        f"融券卖出额 {latest.lending_sell / 1e8:,.2f} 亿元，"
        f"占 A 股成交额 **{latest.trade_ratio:.2f}%**。"
        f"上证指数收于 **{latest.shanghai_close:,.2f} 点**。\n\n"
        f"与 {first.day} 相比，余额占比由 {first.balance_ratio:.2f}% 变为 "
        f"**{latest.balance_ratio:.2f}%**，交易额占比由 {first.trade_ratio:.2f}% 变为 "
        f"**{latest.trade_ratio:.2f}%**；同期上证指数涨跌幅为 "
        f"**{(latest.shanghai_close / first.shanghai_close - 1) * 100:+.2f}%**。\n\n"
        f"近五年共同日期内，余额占比的 30% 分位为 **{balance_p30:.2f}%**，"
        f"70% 分位为 **{balance_p70:.2f}%**；"
        f"交易额占比的 30% 分位为 **{trade_p30:.2f}%**，"
        f"70% 分位为 **{trade_p70:.2f}%**。\n\n"
        "两融交易额按融资买入额与融券卖出额合计。"
        "占比采用东方财富沪深北三市统计，上证指数为同日收盘点位。"
        "两融数据存在披露时差，图表截至统计与指数的最新共同日期。\n\n"
        f"{gap_note}{RISK_NOTICE}\n"
    )


def margin_chart(points, missing=()):
    latest = points[-1]
    ink, muted, ratio_color, index_color = "#222222", "#555555", "#1F4E79", "#7A7A7A"
    fonts = [*chinese_font(), "DejaVu Sans"]
    fig = Figure(figsize=(7.4, 6.8), dpi=150, facecolor="white")
    canvas = FigureCanvasSVG(fig)
    by_day = {point.day: point for point in points}
    days = sorted(set(by_day) | set(missing))
    index_values = [by_day[day].shanghai_close if day in by_day else float("nan") for day in days]
    panels = (
        (0.56, "A  两融余额 / A股流通市值", "balance_ratio", "余额占比（%）"),
        (0.14, "B  两融交易额 / A股成交额", "trade_ratio", "交易额占比（%）"),
    )
    fig.text(0.08, 0.955, TITLE, fontsize=14, color=ink, fontfamily=fonts, weight="bold")
    fig.text(
        0.08, 0.915,
        f"{points[0].day} 至 {latest.day}    日频    上证指数收盘",
        fontsize=9, color=muted, fontfamily=fonts,
    )
    for bottom, title, attr, ylabel in panels:
        values = [getattr(by_day[day], attr) if day in by_day else float("nan") for day in days]
        p30, p70 = _series_percentiles(points, attr)
        axis = fig.add_axes((0.10, bottom, 0.74, 0.30), facecolor="white")
        right = axis.twinx()
        axis.plot(days, values, lw=1.05, color=ratio_color, label=ylabel)
        right.plot(days, index_values, lw=0.9, color=index_color, label="上证指数（点）")
        axis.axhline(p30, color="#8A8A8A", lw=0.8, ls="--")
        axis.axhline(p70, color="#8A8A8A", lw=0.8, ls=":")
        axis.set_title(title, loc="left", fontsize=11, color=ink, fontfamily=fonts, pad=8)
        axis.set_ylabel(ylabel, fontsize=9, color=ratio_color, fontfamily=fonts)
        right.set_ylabel("上证指数（点）", fontsize=9, color=index_color, fontfamily=fonts)
        axis.set_xlim(days[0], days[-1])
        axis.xaxis.set_major_locator(mdates.YearLocator())
        axis.xaxis.set_major_formatter(mdates.DateFormatter("%Y"))
        axis.yaxis.set_major_locator(MaxNLocator(nbins=5))
        right.yaxis.set_major_locator(MaxNLocator(nbins=5))
        axis.grid(axis="y", color="#E6E6E6", lw=0.6)
        axis.set_axisbelow(True)
        for current, color in ((axis, ratio_color), (right, index_color)):
            current.tick_params(axis="y", colors=color, labelsize=8, direction="in", length=3)
            current.tick_params(axis="x", colors=muted, labelsize=8, direction="in", length=3)
            current.spines["top"].set_visible(False)
            for spine in current.spines.values():
                spine.set_color("#444444")
                spine.set_linewidth(0.7)
        axis.legend(
            handles=[
                axis.plot([], [], color=ratio_color, lw=1.05, label=ylabel)[0],
                right.plot([], [], color=index_color, lw=0.9, label="上证指数")[0],
                axis.plot([], [], color="#8A8A8A", lw=0.8, ls="--",
                          label=f"30% 分位 {p30:.2f}%")[0],
                axis.plot([], [], color="#8A8A8A", lw=0.8, ls=":",
                          label=f"70% 分位 {p70:.2f}%")[0],
            ],
            loc="upper left", frameon=False, fontsize=8, prop={"family": fonts, "size": 8},
        )
    note = "沪深北三市  ·  两融交易额 = 融资买入额 + 融券卖出额"
    if missing:
        note += "  ·  缺少同日统计的日期断线展示"
    fig.text(0.08, 0.045, note, fontsize=8, color=muted, fontfamily=fonts)
    fig.text(0.08, 0.018, "股市有风险，投资需谨慎。", fontsize=8, color=muted, fontfamily=fonts)
    output = BytesIO()
    canvas.print_svg(output)
    return output.getvalue()


def margin_report(
    directory: Path, transport: Requests, end: date, *, sections: list[str] | None = None
) -> list[Path]:
    points, missing = margin_history(transport, end)
    stem = directory / f"margin-balance-{points[-1].day}"
    svg, archive = stem.with_suffix(".svg"), stem.with_suffix(".json")
    balance_p30, balance_p70 = _series_percentiles(points, "balance_ratio")
    trade_p30, trade_p70 = _series_percentiles(points, "trade_ratio")
    content = {
        "title": TITLE, "start": str(points[0].day), "end": str(points[-1].day),
        "missing_dates": [str(day) for day in missing],
        "balance_ratio_percentile_30": balance_p30,
        "balance_ratio_percentile_70": balance_p70,
        "trade_ratio_percentile_30": trade_p30,
        "trade_ratio_percentile_70": trade_p70,
        "units": {
            "financing": "CNY", "lending": "CNY", "balance": "CNY",
            "financing_buy": "CNY", "lending_sell": "CNY", "margin_trade": "CNY",
            "balance_ratio": "%", "trade_ratio": "%", "shanghai_close": "index points",
        },
        "points": [
            dict(asdict(point), day=str(point.day), balance=point.balance) for point in points
        ],
    }
    write_bytes(svg, margin_chart(points, missing))
    write_bytes(archive, json.dumps(content, ensure_ascii=False, indent=2, allow_nan=False).encode())
    return [svg, archive, *write_analysis_summary(
        stem.with_suffix(".md"), margin_commentary(points, missing), sections)]
