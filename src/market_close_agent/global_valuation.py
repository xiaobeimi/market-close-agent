"""Compare official MSCI valuation snapshots on a common date."""

import json
from dataclasses import dataclass
from datetime import date
from io import BytesIO
from math import isfinite
from pathlib import Path

from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.colors import to_hex, to_rgb
from matplotlib.figure import Figure
from matplotlib.patches import FancyBboxPatch

from .douyin import chinese_font
from .market_analysis import write_analysis_summary
from .models import DataUnavailable
from .outputs import RISK_NOTICE, write_bytes
from .providers import Requests

TITLE = "全球核心指数估值"
BUNDLED = Path(__file__).with_name("global_valuation_snapshot.json")
METRICS = ("pe", "forward_pe", "pb", "dividend_yield")
HEADERS = ("市盈率", "预期市盈率", "市净率", "股息率")
BROAD_RULE = "宽基以 MSCI ACWI 为全球基准，另列新兴市场、美国、欧洲、日本、中国 A 股、中国香港及印度。"
SECTOR_RULE = (
    "行业采用 MSCI ACWI 的 GICS 一级行业指数。固定跟踪信息技术、金融、工业、"
    "可选消费、医疗保健和通信服务，另纳入能源观察商品周期。"
)


@dataclass(frozen=True)
class Index:
    code: str
    name: str
    slug: str

    @property
    def url(self) -> str:
        return f"https://www.msci.com/indexes/index/{self.code}/{self.slug}"


MARKETS = (
    Index("892400", "全球（ACWI）", "msci-acwi-index"),
    Index("891800", "新兴市场", "msci-em-emerging-markets-index-2"),
    Index("984000", "美国", "msci-usa-index"),
    Index("990500", "欧洲", "msci-europe-index"),
    Index("939200", "日本", "msci-japan-index"),
    Index("133333", "中国 A 股（在岸）", "msci-china-a-onshore-index"),
    Index("934400", "中国香港", "msci-hong-kong-index"),
    Index("935600", "印度", "msci-india-index"),
)
SECTORS = (
    Index("106752", "信息技术", "msci-acwi-information-technology-index"),
    Index("106751", "金融", "msci-acwi-financials-index"),
    Index("106747", "工业", "msci-acwi-industrials-index"),
    Index("106748", "可选消费", "msci-acwi-consumer-discretionary-index"),
    Index("106750", "医疗保健", "msci-acwi-health-care-index"),
    Index("106753", "通信服务", "msci-acwi-communication-services-index"),
    Index("106745", "能源", "msci-acwi-energy-index"),
)


@dataclass(frozen=True)
class Valuation:
    index: Index
    values: tuple[float, float, float, float]

    @property
    def pe(self) -> float:
        return self.values[0]


def load_snapshot(path: Path, end: date) -> tuple[date, dict[str, Valuation]]:
    try:
        snapshot = json.loads(path.read_text(encoding="utf-8"))
        day = date.fromisoformat(snapshot["as_of"])
        raw = snapshot["indexes"]
        if set(raw) != {index.code for index in (*MARKETS, *SECTORS)}:
            raise ValueError("指数代码与报告名单不一致")
        rows = {}
        for index in (*MARKETS, *SECTORS):
            values = tuple(raw[index.code][metric] for metric in METRICS)
            if any(type(v) not in (int, float) or not isfinite(v) for v in values):
                raise ValueError(f"{index.name} 估值数据无效")
            if min(values[:3]) <= 0 or not 0 <= values[3] <= 100:
                raise ValueError(f"{index.name} 估值超出口径范围")
            rows[index.code] = Valuation(index, values)
    except (OSError, ValueError, TypeError, KeyError, OverflowError) as error:
        raise DataUnavailable(f"全球估值快照无法读取（{path.name}）\n{error}") from error
    if day > end:
        raise DataUnavailable(f"可用估值快照日期 {day} 晚于所选截止日 {end}")
    return day, rows


def formatted(index: int, value: float) -> str:
    return f"{value:.2f}%" if index == 3 else f"{value:.2f}"


def markdown(day: date, markets: list[Valuation], sectors: list[Valuation]) -> str:
    world = markets[0]
    high, low = max(sectors, key=lambda row: row.pe), min(sectors, key=lambda row: row.pe)
    lines = [
        f"# {TITLE}", "",
        f"**估值日期 {day}**", "",
        f"MSCI ACWI 市盈率 **{world.pe:.2f} 倍**，"
        f"预期市盈率 **{world.values[1]:.2f} 倍**，市净率 **{world.values[2]:.2f} 倍**，"
        f"股息率 **{world.values[3]:.2f}%**。"
        f"本期所列行业中，{high.index.name}的市盈率最高（{high.pe:.2f} 倍），"
        f"{low.index.name}最低（{low.pe:.2f} 倍）。", "",
    ]
    for section, rule, group in (
        ("全球及主要市场宽基", BROAD_RULE, markets),
        ("全球行业", SECTOR_RULE, sectors),
    ):
        lines.extend([
            f"## {section}", "", rule, "",
            "| 指数 | 市盈率（倍） | 预期市盈率（倍） | 市净率（倍） | 股息率 |",
            "| --- | ---: | ---: | ---: | ---: |",
        ])
        for row in group:
            numbers = " | ".join(formatted(i, v) for i, v in enumerate(row.values))
            lines.append(f"| {row.index.name} | {numbers} |")
        lines.append("")
    lines.extend(["各项指标采用同日快照。预期市盈率反映盈利预测，各行业的估值水平也受行业结构影响。",
                  "", RISK_NOTICE, ""])
    return "\n".join(lines)


def tint(value: float, low: float, high: float) -> str:
    intensity = 0.16 + 0.72 * (value - low) / (high - low) if high > low else .16
    return to_hex(tuple(1 - intensity * (1 - channel) for channel in to_rgb("#B5D6F7")))


def chart(day: date, group: list[Valuation], world: Valuation, page: int) -> bytes:
    ink, muted, blue = "#162D49", "#48627C", "#14569A"
    fig = Figure(figsize=(7.2, 12.8), dpi=150, facecolor="#F6F9FD")
    canvas = FigureCanvasAgg(fig)
    fonts = [*chinese_font(), "DejaVu Sans"]

    def label(x, y, message, size, color=ink, **kwargs):
        fig.text(x, y, message, fontsize=size, color=color, fontfamily=fonts, va="center", **kwargs)

    def box(x, y, w, h, color):
        fig.add_artist(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0,rounding_size=.008",
                                     transform=fig.transFigure, fc=color, ec="none"))

    box(.065, .939, .012, .032, blue)
    label(.092, .955, TITLE, 27, weight="bold")
    subtitle = "全球及主要市场宽基" if page == 1 else "全球行业 · MSCI ACWI"
    label(.075, .911, subtitle, 19, blue, weight="bold")
    label(.075, .877, f"估值日期  {day}", 13, muted)
    positions = (.375, .514, .653, .792)
    box(.068, .806, .864, .046, "#E0EDF9")
    label(.084, .829, "指数", 12, blue, weight="bold")
    for x, header, unit in zip(positions, HEADERS, ("倍", "倍", "倍", "%"), strict=True):
        label(x+.066, .829, f"{header}\n（{unit}）", 11, blue, ha="center", weight="bold")
    bounds = [(min(column), max(column)) for column in zip(*(row.values for row in group))]
    for i, row in enumerate(group):
        y = .776 - i * .053
        box(.068, y-.022, .864, .045, "white")
        label(.084, y, row.index.name, 13, weight="bold")
        for j, (x, val, (low, high)) in enumerate(zip(positions, row.values, bounds, strict=True)):
            box(x, y-.018, .132, .036, tint(val, low, high))
            label(x+.119, y, formatted(j, val), 15, ha="right", weight="bold")
    label(.078, .363, "蓝色深浅表示本表同列数值高低", 11, muted)

    label(.075, .321, "市盈率相对全球基准", 17, weight="bold")
    label(.075, .291, f"以 MSCI ACWI 的 {world.pe:.2f} 倍为基准", 11, muted)
    comparables = [row for row in group if row.index != world.index]
    names = [row.index.name for row in comparables]
    diffs = [(row.pe / world.pe - 1) * 100 for row in comparables]
    axis = fig.add_axes((.31, .107, .60, .16), facecolor="none")
    axis.barh(names, diffs, height=.60, color=["#1765AD" if v > 0 else "#769BC4" for v in diffs])
    axis.invert_yaxis()
    axis.axvline(0, color="#526F8D", lw=.7)
    span = max((abs(v) for v in diffs), default=0) or 1
    axis.set_xlim(min(0, *diffs) - span * .35, max(0, *diffs) + span * .35)
    for i, value in enumerate(diffs):
        axis.annotate(f"{value:+.1f}%", (value, i), xytext=(4 if value >= 0 else -4, 0),
                      textcoords="offset points", ha="left" if value >= 0 else "right",
                      va="center", color=ink, fontsize=10)
    for tick in axis.get_yticklabels():
        tick.set(fontfamily=fonts, color=ink, fontsize=10)
    axis.tick_params(axis="y", length=0)
    axis.tick_params(axis="x", bottom=False, labelbottom=False)
    axis.spines[:].set_visible(False)
    label(.075, .075, "全球行业采用 GICS 一级分类。" if page == 2 else "宽基为 MSCI 大中盘指数。",
          11, muted)
    label(.075, .042, "股市有风险，投资需谨慎。", 11, muted)
    label(.925, .042, f"{page:02d} / 02", 11, muted, ha="right")
    out = BytesIO()
    canvas.print_png(out)
    return out.getvalue()


def global_valuation_report(
    directory: Path, _transport: Requests, end: date, *,
    snapshot: Path | None = None, sections: list[str] | None = None,
) -> list[Path]:
    day, rows = load_snapshot(snapshot or BUNDLED, end)
    markets = [rows[index.code] for index in MARKETS]
    sectors = [rows[index.code] for index in SECTORS]
    stem = directory / f"global-valuation-{day}"
    charts = [
        (directory / f"{stem.name}-{name}.png", chart(day, group, markets[0], page))
        for page, (name, group) in enumerate((("markets", markets), ("sectors", sectors)), 1)
    ]
    archive = stem.with_suffix(".json")
    payload = {
        "as_of": str(day),
        "indexes": {
            code: dict(zip(METRICS, row.values, strict=True)) for code, row in rows.items()
        },
        "sources": {code: row.index.url for code, row in rows.items()},
    }
    for path, png in charts:
        write_bytes(path, png)
    write_bytes(archive, json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"))
    summary = write_analysis_summary(stem.with_suffix(".md"), markdown(day, markets, sectors), sections)
    return [*(path for path, _ in charts), archive, *summary]

