"""Mobile evening article with inline Matplotlib figures."""

from base64 import b64encode
from datetime import date
from io import BytesIO
from statistics import quantiles

from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.dates import DateFormatter, YearLocator
from matplotlib.figure import Figure
from matplotlib.ticker import MaxNLocator

from .cffex import CITIC_CLIENT as CITIC
from .douyin import chinese_font
from .futures_report import VARIETY_LABELS
from .outputs import RISK_NOTICE, article_html

RED = "#BD2338"
INK = "#142339"
MUTED = "#50637B"
BLUE = "#155EAD"
NET = "中信期货代客净仓 · 近五年"
BASIS = "近月升贴水率 · 近五年"
RATIO = "两融占比与上证指数 · 近五年"


def plot(data, metric):
    margin = data["margin"]
    history = data["history"]
    products = list(data["basis"])
    if metric == "margin":
        indexed = {r["day"]: r for r in margin["history"]}
        days = sorted(set(indexed) | set(margin["missing"]))
        panels = [
            ("两融余额占 A 股总市值", "ratio", "%", RED),
            ("上证指数", "shanghai", " 点", BLUE),
        ]
    else:
        indexed = {r["day"]: r for r in history}
        days = list(indexed)
        panels = [(f"{v}  {VARIETY_LABELS[v]}", v, " 手" if metric == "net" else "%",
                   BLUE if metric == "net" else RED) for v in products]
    dates = list(map(date.fromisoformat, days))
    fonts = ["DejaVu Sans", *chinese_font()]
    figure = Figure(figsize=(7.2, len(panels) * 2.8 + .68), dpi=150, facecolor="#F7F9FC")
    canvas = FigureCanvasAgg(figure)
    axes = figure.subplots(len(panels), 1, sharex=True)
    figure.subplots_adjust(left=.165, right=.945, top=1-.57/figure.get_figheight(),
                           bottom=.51/figure.get_figheight(), hspace=.60)
    for axis, (name, key, unit, color) in zip(axes, panels, strict=True):
        if metric == "margin":
            values = [indexed.get(d, {}).get(key) for d in days]
        else:
            values = [r.get(key, {}).get(metric) for r in history]
        axis.set_facecolor("#F7F9FC")
        plotted = [x / 10000 if x is not None else None for x in values] if metric == "net" else values
        axis.plot(dates, plotted, lw=1.8, color=color)
        axis.scatter(dates[-1], plotted[-1], s=38, color=color, zorder=4, clip_on=False)
        if key == "ratio":
            low, _, high = quantiles([x for x in values if x is not None], n=4, method="inclusive")
            axis.axhspan(low, high, color="#DCE8F7", zorder=0)
        elif metric != "margin":
            axis.axhline(0, color="#8396AC", lw=.9, ls="--")
        if metric == "net":
            name += "（万手）"
        elif key == "ratio" or metric == "rate":
            name += "（%）"
        axis.set_title(name, loc="left", fontsize=16, fontfamily=fonts, weight="bold", color=INK)
        latest = f"{values[-1]:+,}" if metric == "net" else (
            f"{values[-1]:+.2f}" if metric == "rate" else f"{values[-1]:,.2f}")
        axis.set_title(latest + unit, loc="right", fontsize=15, fontfamily=fonts, color=color)
        axis.spines[:].set_visible(False)
        axis.set_xlim(dates[0], dates[-1])
        axis.margins(y=.12)
        axis.grid(axis="y", color="#DCE3EE", lw=.6)
        axis.yaxis.set_major_locator(MaxNLocator(nbins=3))
        axis.tick_params(length=0, colors=MUTED, labelsize=14, pad=5)
    axes[-1].xaxis.set_major_locator(YearLocator())
    axes[-1].xaxis.set_major_formatter(DateFormatter("%Y"))
    buffer = BytesIO()
    canvas.print_png(buffer)
    return b64encode(buffer.getvalue()).decode("ascii")


def basis_words(row):
    change = row["change_bp"]
    if change is None:
        return "上日无同合约报价"
    now, before = row["rate"], row["previous"]["rate"]
    if now == 0:
        return "期现平水"
    side = "升水" if now > 0 else "贴水"
    if now * before <= 0:
        return "转为" + side
    if round(change, 2) == 0:
        return side + "持平"
    return side + ("扩大" if abs(now) > abs(before) else "收窄")


def seat_table(data):
    members = data["members"]
    codes = list(members)
    names = {name for group in members.values() for name, row in group.items() if "delta" in row}

    def impact(name):
        return sum(abs(group.get(name, {}).get("delta", 0)) for group in members.values())

    lines = ["## 席位净仓变化明细", "",
             "单位为手。正数表示净仓向多方变化，负数表示向空方变化。"
             "仅列两日均有多空披露的可比项，缺项用“—”标记。"
             "中信置顶，其余按四品种变动绝对值之和排序。", "",
             "| 席位 | IF | IH | IC | IM |", "| --- | ---: | ---: | ---: | ---: |"]
    for name in sorted(names, key=lambda n: (n != CITIC, -impact(n), n)):
        values = [members[v].get(name, {}).get("delta") for v in codes]
        cells = ["—" if x is None else f"{x:+,}" for x in values]
        lines.append("| " + " | ".join([name.removesuffix("(代客)"), *cells]) + " |")
    return lines


def positioning(c):
    long, short = c["long_change"], c["short_change"]
    if c["delta"] != c["published_change"]:
        return "榜上净仓变动与增减栏合计相差 " + f"{abs(c['delta']-c['published_change']):,} 手。"
    if long > 0 and short > 0 and long != short:
        return f"多空双方都在增仓，{'多单' if long > short else '空单'}增加得更多。"
    if long < 0 and short < 0 and long != short:
        return f"多空双方都在减仓，{'多单' if long < short else '空单'}减少得更多。"
    return ""


def article_lines(data):
    c, basis, m = data["citic"], data["basis"], data["margin"]
    members = data["members"]
    strongest = max(members, key=lambda v: abs(members[v][CITIC]["delta"]))
    delta = members[strongest][CITIC]["delta"]
    net = c["net"]
    status = f"净{'多' if net > 0 else '空'} {abs(net):,} 手" if net else "净仓为零"
    lines = [
        "# " + data["title"], "",
        f"**期指与杠杆**　{data['day']} 晚报", "",
        f"期指持仓和基差截至 {data['day']}，两融数据截至 {m['day']}。", "",
        f"中信期货代客四品种合计**{status}**。当日变动最大的是"
        f" **{strongest}（{VARIETY_LABELS[strongest]}）**，净仓变化 **{delta:+,} 手**，"
        f"其余三个品种合计 {c['delta'] - delta:+,} 手。", "",
        "## 中信的净仓变化来自哪里", "",
        "| 品种 | 多单 | 空单 | 净仓 | 较上日 |", "| --- | ---: | ---: | ---: | ---: |",
    ]
    for v in members:
        row = members[v][CITIC]
        lines.append(f"| {v} | {row['long']:,} | {row['short']:,} | {row['net']:+,} | {row['delta']:+,} |")
    lines.extend([
        "", f"相较 {data['previous_day']}，榜上净仓由 **{c['previous']:+,} 手**变为"
        f" **{net:+,} 手**。按交易所当日榜单的增减栏，多单 {c['long_change']:+,} 手，"
        f"空单 {c['short_change']:+,} 手，净增减 {c['published_change']:+,} 手。{positioning(c)}", "",
        "净仓为榜上多单减空单。“较上日”取两日净仓之差，合约换月、进出榜会使它与增减栏合计出现差异。"
        "跨品种合计仅比较手数，各品种每手对应的金额有差别。", "",
        "### " + NET, "", "按月末取值，当月截至本期。负值代表净空。IM 从 2022 年 7 月上市后开始统计。", "",
        "## 前 20 名席位的多空变化", "",
        "| 品种 | 多单 | 空单 | 净仓 | 较上日 |", "| --- | ---: | ---: | ---: | ---: |",
    ])
    for v, row in data["totals"].items():
        lines.append(f"| {v} | {row['long']:,} | {row['short']:,} | {row['net']:+,} | {row['delta']:+,} |")
    lines.extend(["", "按各合约买、卖榜前 20 名分别加总，单位为手。多空榜成员会变动，"
                  "披露范围以当日上榜合约为准。代客持仓包含不同客户的交易，无法从席位辨认具体机构的套保意图。", ""])
    peers = [(name, row) for name, row in members[strongest].items()
             if name != CITIC and "delta" in row]
    if peers:
        name, row = max(peers, key=lambda item: abs(item[1]["delta"]))
        lines += [f"同看 {strongest}，其他可比席位中，{name}的净仓变动幅度最大，"
                  f"由 {row['previous']:+,} 手变为 {row['net']:+,} 手，变化 {row['delta']:+,} 手。", ""]
    lines += [
        "## 期货与现货的价差", "",
        "IF 对应沪深 300，IH 对应上证 50，IC 对应中证 500，IM 对应中证 1000。", "",
        "| 近月合约 | 基差点数 | 升贴水率 | 日变动 |", "| --- | ---: | ---: | ---: |",
    ]
    for row in basis.values():
        bp = row["change_bp"]
        change = f"{bp:+.2f} BP" if bp is not None else "—"
        lines.append(f"| {row['contract']} | {row['points']:+.2f} | {row['rate']:+.2f}% | {change} |")
    lines += ["", "取仍有成交和持仓的最近到期合约。期货收盘高于现货为升水，低于现货为贴水。"
              "日变动比较同一合约，100 BP 为 1 个百分点。", ""]
    moves = [v for v in basis if basis[v]["change_bp"] is not None]
    if moves:
        v = max(moves, key=lambda x: abs(basis[x]["change_bp"]))
        r = basis[v]
        group_moves = {}
        for code in moves:
            group_moves.setdefault(basis_words(basis[code]), []).append(code)
        directions = "，".join("、".join(codes) + direction for direction, codes in group_moves.items())
        lines += [f"{directions}。**{v}（{VARIETY_LABELS[v]}）** 的升贴水率变动幅度最大，"
                  f"从 {r['previous']['rate']:+.2f}% 变为 {r['rate']:+.2f}%。"
                  f"同期中信该品种净仓变化 {members[v][CITIC]['delta']:+,} 手。", ""]
        if r["rate"] < 0 and r["previous"]["rate"] < 0 and round(r["change_bp"], 2):
            direction = "更低，贴水带来的成本上升" if r["change_bp"] < 0 else "更接近现货，贴水带来的成本下降"
            lines += [f"对新建空头套保的投资者，若持有至期现收敛，其他条件相同，"
                      f"当前相对现货的卖出价{direction}。分红预期和剩余期限也会影响价差。", ""]
    lines += ["### " + BASIS, "", "月末近月合约的非年化升贴水率，虚线为平水。", "",
              "## 两融占比处在什么位置", "",
              f"截至 **{m['day']}**，沪深北两融余额 **{m['balance']/1e8:,.2f} 亿元**，"
              f"A 股总市值 {m['cap']/1e12:.2f} 万亿元。两融占比 **{m['ratio']:.3f}%**，"
              f"处在近五年 **{m['percentile']:.1f}% 分位**。", "",
              f"与 {m['previous_day']} 相比，余额变化 {m['balance_change']/1e8:+,.2f} 亿元，"
              f"占比变化 {m['ratio_change_bp']:+.2f} BP。", ""]
    if m["balance_change"] * m["ratio_change_bp"] < 0:
        reason = ("总市值降幅更大，推动占比上升" if m["balance_change"] < 0
                  else "总市值增幅更大，带动占比下降")
        lines += [f"余额与占比方向相反。{reason}。", ""]
    lines += ["### " + RATIO, "",
              f"从 {m['history'][0]['day']} 至 {m['day']}，有 {m['percentile']:.1f}% 的有效交易日"
              "两融占比不高于本期。浅蓝区域为中间 50% 的历史区间。缺失日期留空。", ""]
    return [*lines, *seat_table(data), "", RISK_NOTICE]


def render_article(data):
    lines = article_lines(data)
    images = {title: plot(data, metric) for title, metric in
              ((NET, "net"), (BASIS, "rate"), (RATIO, "margin"))}
    return article_html(data["title"], lines, images, highlight_changes=True), "\n".join(lines) + "\n"
