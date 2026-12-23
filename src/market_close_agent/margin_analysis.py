"""Five-year margin balances and A-share total-capitalization comparison."""

import json
from dataclasses import asdict, dataclass
from datetime import date, timedelta
from io import BytesIO
from pathlib import Path

import akshare as ak
import matplotlib.dates as mdates
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from matplotlib.ticker import MaxNLocator

from .douyin import chinese_font
from .market_analysis import daily_index_value, five_years_before, write_analysis_summary
from .models import DataUnavailable
from .outputs import RISK_NOTICE, write_bytes
from .providers import Requests, numeric

MARGIN_URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"
TITLE = "两融余额与A股市值占比"


@dataclass(frozen=True)
class MarginPoint:
    day: date
    financing: float
    lending: float
    market_cap: float
    shanghai_close: float

    @property
    def balance(self):
        return self.financing + self.lending

    @property
    def ratio(self):
        return self.balance / self.market_cap * 100


def margin_balances(transport: Requests, start: date, end: date):
    values = {}
    page, pages, expected = 1, 1, None
    while page <= pages:
        response = transport.get("eastmoney", MARGIN_URL, {
            "reportName": "RPTA_RZRQ_LSHJ", "columns": "ALL", "source": "WEB",
            "sortColumns": "DIM_DATE", "sortTypes": "-1",
            "pageNumber": page, "pageSize": 500,
            "filter": f"(DIM_DATE>='{start}')(DIM_DATE<='{end}')",
        })
        try:
            payload = response.json()
            result = payload["result"]
            if not payload["success"] or not result["data"]:
                raise ValueError("未返回两融历史记录")
            if expected is None:
                pages, expected = int(result["pages"]), int(result["count"])
                if not 1 <= pages <= 100 or expected <= 0:
                    raise ValueError("分页信息无效")
            elif int(result["count"]) != expected or int(result["pages"]) != pages:
                raise ValueError("分页期间历史记录发生变化，请重试")
            for row in result["data"]:
                day = date.fromisoformat(row["DIM_DATE"][:10])
                financing, lending, total = (numeric(row[key]) for key in ("RZYE", "RQYE", "RZRQYE"))
                if (day in values or not start <= day <= end or
                    financing is None or financing <= 0 or lending is None or lending < 0 or
                    total is None or abs(financing + lending - total) > .02):
                    raise ValueError(f"{day} 两融余额重复、无效或分项不一致")
                values[day] = (financing, lending)
        except (ValueError, TypeError, KeyError) as error:
            raise DataUnavailable(f"两融历史数据无法解析：{error}") from error
        page += 1
    if len(values) != expected:
        raise DataUnavailable("两融历史分页不完整")
    return values


def margin_history(transport: Requests, end: date) -> tuple[list[MarginPoint], list[date]]:
    start = five_years_before(end) - timedelta(days=31)
    balances = margin_balances(transport, start, end)
    frame = transport.call("legulegu", ak.stock_buffett_index_lg)
    caps = {}
    try:
        for raw_day, raw_cap in frame[["日期", "总市值"]].itertuples(index=False, name=None):
            day = date.fromisoformat(str(raw_day))
            if not start <= day <= end:
                continue
            cap = numeric(raw_cap)
            if cap is None or cap <= 0 or (day in caps and caps[day] != cap * 1e8):
                raise ValueError(f"{day} A股总市值冲突或无效")
            # This series repeats some dates with identical caps. Conflicting caps must fail.
            # The Legulegu Buffett series publishes total capitalization in CNY 100 million.
            caps[day] = cap * 1e8
    except (ValueError, TypeError, KeyError) as error:
        raise DataUnavailable(f"A股总市值无法解析：{error}") from error
    closes = daily_index_value(transport, "000001", "close", start, end)
    days = sorted(balances.keys() & caps.keys() & closes.keys())
    if not days:
        raise DataUnavailable("两融余额、A股总市值和上证指数没有共同日期")
    cutoff = five_years_before(days[-1])
    days = [day for day in days if day >= cutoff]
    if days[0] > cutoff + timedelta(days=10):
        raise DataUnavailable("共同数据不足近五年")
    missing = {day for day in closes if days[0] <= day <= days[-1]} - set(days)
    return ([MarginPoint(day, *balances[day], caps[day], closes[day]) for day in days],
            sorted(missing))


def margin_commentary(points, missing=()):
    latest, first = points[-1], points[0]
    change = latest.balance - first.balance
    ratio_change = latest.ratio - first.ratio
    high, low = max(points, key=lambda p: p.balance), min(points, key=lambda p: p.balance)
    ratio_high = max(points, key=lambda p: p.ratio)
    ratio_low = min(points, key=lambda p: p.ratio)
    gap_note = ("历史部分交易日缺少同日市值，图中断线展示，统计仅涵盖共同日期。\n\n"
                if missing else "")
    return (
        f"# {TITLE}\n\n"
        f"截至 **{latest.day}**，两融余额为 **{latest.balance / 1e8:,.2f} 亿元**，"
        f"其中融资余额 {latest.financing / 1e8:,.2f} 亿元，融券余额 {latest.lending / 1e8:,.2f} 亿元。"
        f"同日 A 股总市值为 **{latest.market_cap / 1e12:.2f} 万亿元**，"
        f"两融余额占比 **{latest.ratio:.2f}%**，上证指数收于 **{latest.shanghai_close:,.2f} 点**。\n\n"
        f"与 {first.day} 相比，两融余额{'增加' if change >= 0 else '减少'} "
        f"**{abs(change) / 1e8:,.2f} 亿元**（{change / first.balance * 100:+.2f}%），"
        f"占比{'上升' if ratio_change >= 0 else '下降'} **{abs(ratio_change):.2f} 个百分点**；"
        f"同期上证指数涨跌幅为 **{(latest.shanghai_close / first.shanghai_close - 1) * 100:+.2f}%**。\n\n"
        f"近五年共同日期内，两融余额最高为 {high.balance / 1e8:,.2f} 亿元（{high.day}），"
        f"最低为 {low.balance / 1e8:,.2f} 亿元（{low.day}）。"
        f"市值占比最高为 {ratio_high.ratio:.2f}%（{ratio_high.day}），"
        f"最低为 {ratio_low.ratio:.2f}%（{ratio_low.day}）。\n\n"
        "统计口径为沪深北两融余额及沪深北 A 股总市值，采用同日收盘数据。"
        "两融数据存在披露时差，图表截至三个序列的最新共同日期。\n\n"
        f"{gap_note}{RISK_NOTICE}\n"
    )


def margin_chart(points, missing=()):
    latest = points[-1]
    navy, muted, blue, orange = "#172A46", "#53677F", "#146BD1", "#A96016"
    fonts = [*chinese_font(), "DejaVu Sans"]
    fig = Figure(figsize=(7.2, 12.8), dpi=150, facecolor="#F7F9FC")
    canvas = FigureCanvasAgg(fig)

    def label(x, y, text, size=14, color=navy, **kw):
        fig.text(x, y, text, fontsize=size, color=color, fontfamily=fonts, **kw)

    label(.075, .95, TITLE, 27, weight="bold")
    label(.075, .917, f"{points[0].day} — {latest.day}  ·  日频", 14, muted)
    label(.075, .866, "两融余额", 14, muted)
    label(.075, .826, f"{latest.balance / 1e8:,.2f} 亿元", 28, blue, weight="bold")
    label(.60, .866, "占A股总市值", 14, muted)
    label(.60, .826, f"{latest.ratio:.2f}%", 28, blue, weight="bold")
    label(.075, .785, f"上证指数  {latest.shanghai_close:,.2f} 点", 15, orange)
    by_day = {p.day: p for p in points}
    days = sorted(set(by_day) | set(missing))
    index_values = [by_day[d].shanghai_close if d in by_day else float("nan") for d in days]
    for bottom, title, values, unit in (
        (.475, "两融余额与上证指数",
         [by_day[d].balance / 1e8 if d in by_day else float("nan") for d in days], "两融余额（亿元）"),
        (.155, "两融市值占比与上证指数",
         [by_day[d].ratio if d in by_day else float("nan") for d in days], "两融占比（%）"),
    ):
        label(.075, bottom + .247, title, 17, weight="bold")
        axis = fig.add_axes((.14, bottom, .70, .209), facecolor="white")
        right = axis.twinx()
        axis.plot(days, values, lw=1.25, color=blue, label=unit)
        right.plot(days, index_values, lw=1.0,
                   color=orange, alpha=.8, label="上证指数（点）")
        axis.scatter(days[-1], values[-1], s=22, color=blue, zorder=4)
        axis.set_ylabel(unit, fontsize=12, color=blue, fontfamily=fonts)
        right.set_ylabel("上证指数（点）", fontsize=12, color=orange, fontfamily=fonts)
        axis.xaxis.set_major_locator(mdates.YearLocator())
        axis.xaxis.set_major_formatter(mdates.DateFormatter("%Y"))
        axis.set_xlim(days[0], days[-1])
        axis.grid(axis="y", color="#E2E9F2")
        axis.set_axisbelow(True)
        for ax, ink in ((axis, blue), (right, orange)):
            ax.tick_params(axis="y", colors=ink, labelsize=11, length=0)
            ax.tick_params(axis="x", colors=muted, labelsize=11, length=0, pad=8)
            ax.yaxis.set_major_locator(MaxNLocator(nbins=5))
            ax.spines[["top", "left", "right", "bottom"]].set_visible(False)
        label(.14, bottom - .043, f"蓝线  {unit}      棕线  上证指数", 12, muted)
    label(.075, .073, "沪深北两融余额 · 沪深北A股总市值 · 同日收盘", 12, muted)
    if missing:
        label(.075, .057, "缺少同日市值的日期断线展示", 11, muted)
    label(.075, .036, "股市有风险，投资需谨慎。", 12, muted)
    label(.925, .036, "01 / 01", 12, muted, ha="right")
    output = BytesIO()
    canvas.print_png(output)
    return output.getvalue()


def margin_report(
    directory: Path, transport: Requests, end: date, *, sections: list[str] | None = None
) -> list[Path]:
    points, missing = margin_history(transport, end)
    stem = directory / f"margin-balance-{points[-1].day}"
    png, archive = stem.with_suffix(".png"), stem.with_suffix(".json")
    content = {
        "title": TITLE, "start": str(points[0].day), "end": str(points[-1].day),
        "missing_dates": [str(day) for day in missing],
        "units": {"financing": "CNY", "lending": "CNY", "balance": "CNY",
                  "market_cap": "CNY", "ratio": "%", "shanghai_close": "index points"},
        "points": [dict(asdict(p), day=str(p.day), balance=p.balance, ratio=p.ratio) for p in points],
    }
    write_bytes(png, margin_chart(points, missing))
    write_bytes(archive, json.dumps(content, ensure_ascii=False, indent=2, allow_nan=False).encode())
    return [png, archive, *write_analysis_summary(
        stem.with_suffix(".md"), margin_commentary(points, missing), sections)]

