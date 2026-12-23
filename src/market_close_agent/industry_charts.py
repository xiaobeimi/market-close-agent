"""Matplotlib charts for the 31 Shenwan industry indices."""

from io import BytesIO

from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from matplotlib.patches import FancyBboxPatch, Rectangle

from .douyin import chinese_font

INK = "#10182C"
GRAY = "#53627A"
RED = "#D61930"
GREEN = "#008455"
PALE = "#F0F4FA"


def color(value):
    return RED if value > 0 else GREEN if value < 0 else GRAY


class Page:
    def __init__(self, title, subtitle, page):
        self.figure = Figure(figsize=(7.2, 12.8), dpi=150, facecolor="white")
        self.canvas = FigureCanvasAgg(self.figure)
        self.fonts = [*chinese_font(), "DejaVu Sans"]
        self.rectangle((50, 46, 67, 130), RED)
        self.label(94, 82, title, 76, bold=True, width=945)
        self.label(51, 179, subtitle, 34, GRAY)
        self.rectangle((50, 1816, 1030, 1818), "#DCE3ED")
        self.label(50, 1860, "股市有风险，投资需谨慎。", 29, GRAY)
        self.label(1030, 1860, f"{page:02d} / 04", 29, GRAY, "rm", True)

    def rectangle(self, bounds, fill, radius=0, edge=None, line_width=1):
        left, top, right, bottom = bounds
        xy = left / 1080, 1 - bottom / 1920
        width, height = (right - left) / 1080, (bottom - top) / 1920
        if radius:
            patch = FancyBboxPatch(
                xy, width, height, boxstyle=f"round,pad=0,rounding_size={radius / 1920}",
                mutation_aspect=1080 / 1920,
            )
        else:
            patch = Rectangle(xy, width, height)
        patch.set(transform=self.figure.transFigure, facecolor=fill,
                  edgecolor=edge or fill, linewidth=line_width * 72 / 150, zorder=0)
        self.figure.add_artist(patch)

    def rounded_rectangle(self, bounds, radius, fill, edge=None, line_width=1):
        self.rectangle(bounds, fill, radius, edge, line_width)

    def label(self, x, y, text, size, fill=INK, anchor="lm", bold=False, width=None):
        artist = self.figure.text(
            x / 1080, 1 - y / 1920, text, fontsize=size * 72 / 150,
            fontfamily=self.fonts, fontweight="bold" if bold else "normal", color=fill,
            ha={"l": "left", "m": "center", "r": "right"}[anchor[0]],
            va="center", zorder=5,
        )
        if width:
            renderer = self.canvas.get_renderer()
            while artist.get_window_extent(renderer).width > width and size > 10:
                size -= 1
                artist.set_fontsize(size * 72 / 150)

    def tab(self, y, text):
        self.rounded_rectangle((50, y, 326, y + 72), 18, RED)
        self.label(188, y + 34, text, 38, "white", "mm", True)

    def png(self):
        output = BytesIO()
        self.canvas.print_png(output)
        return output.getvalue()


def overview(data):
    periods = data["periods"]
    page = Page("申万一级行业动量排名", f"截至 {data['trade_date']} 收盘   /   近 5、10、20 个交易日", 1)
    box = page.rounded_rectangle
    label = page.label
    leader = periods[-1]["rows"][0]
    box((50, 240, 1030, 692), 30, "#FFF6F6", "#FFC7CC", 3)
    page.tab(240, "核心结论")
    tied = sum(r["rank"] == 1 for r in periods[-1]["rows"])
    first = "排名第一" if tied == 1 else "并列第一"
    label(540, 379, f"{leader['name']}近 20 日{first}", 56, anchor="mm", bold=True)
    value = leader["return_pct"]
    label(540, 518, f"{value:+.2f}%", 144, color(value), "mm", True, 900)
    median = periods[-1]["median_pct"]
    label(540, 629, f"同期行业涨跌幅中位数  {median:+.2f}%", 38, GRAY, "mm")

    for i, period in enumerate(periods):
        x = 50 + i * 334
        box((x, 725, x + 312, 928), 24, PALE)
        label(x + 156, 776, f"{period['window']} 日上涨行业", 33, GRAY, "mm", True)
        label(x + 156, 862, f"{period['advancing']} / {len(period['rows'])}", 56, INK, "mm", True)

    page.tab(981, "动量前五")
    label(1030, 1014, "按区间涨跌幅排序", 30, GRAY, "rm")
    for i, period in enumerate(periods):
        x = 48 + i * 334
        label(x + 156, 1119, f"近 {period['window']} 日", 39, anchor="mm", bold=True)
        for j, row in enumerate(period["rows"][:5]):
            y = 1208 + j * 84
            if j % 2 == 0:
                box((x, y - 39, x + 316, y + 39), 12, "#F5F7FB")
            label(x + 8, y, row["name"], 34, bold=True, width=136)
            pct = row["return_pct"]
            label(x + 308, y, f"{pct:+.2f}%", 33, color(pct), "rm", True, 156)
    box((50, 1635, 1030, 1784), 21, PALE)
    common = data["common_top5"]
    heading = "三个周期均排前五"
    if not common and data["common_top10"]:
        heading = "三个周期均排前十"
        common = data["common_top10"]
    label(84, 1677, heading, 32, GRAY)
    names = "、".join(common[:5]) if common else "没有符合条件的行业"
    if len(common) > 5:
        names += f"等 {len(common)} 个行业"
    label(84, 1739, names, 42, bold=True, width=916)
    return page.png()


def ranking(data, period, number):
    rows = period["rows"]
    page = Page(
        f"近 {period['window']} 日行业动量排名",
        f"申万一级行业   /   {period['start']} 至 {data['trade_date']} 收盘",
        number,
    )
    label = page.label
    page.tab(224, "涨跌幅排名")
    label(368, 259, f"上涨 {period['advancing']} / {len(rows)}", 34, bold=True)
    middle = period["median_pct"]
    label(1030, 259, f"中位数 {middle:+.2f}%", 34, color(middle), "rm", True)
    values = [r["return_pct"] for r in rows]
    low, high = min(0, min(values)), max(0, max(values))
    axis = page.figure.add_axes((306 / 1080, 1 - 1727 / 1920, 480 / 1080, 1395 / 1920),
                                facecolor="none", zorder=2)
    axis.barh(range(len(rows)), values, height=.52, color=[color(v) for v in values])
    axis.axvline(0, color="#98A6BB", linewidth=.9)
    axis.set_xlim(low, high if high != low else low + 1)
    axis.set_ylim(len(rows) - .5, -.5)
    axis.set_axis_off()
    for i, row in enumerate(rows):
        y = 354.5 + i * 45
        pct = row["return_pct"]
        if i % 2 == 0:
            page.rectangle((46, y - 21, 1034, y + 23), "#F5F7FA")
        rank = row["rank"]
        label(102, y, str(rank), 30, RED if rank <= 3 else GRAY, "rm", True)
        label(132, y, row["name"], 34, bold=rank <= 5)
        label(1023, y, f"{pct:+.2f}%", 34, color(pct), "rm", True, 215)
    label(50, 1769, "竖线为 0%   /   红色上涨，绿色下跌", 29, GRAY)
    return page.png()


def draw_industry_charts(data: dict) -> dict[str, bytes]:
    charts = {"overview": overview(data)}
    for number, period in enumerate(data["periods"], 2):
        charts[f"rank-{period['window']}d"] = ranking(data, period, number)
    return charts
