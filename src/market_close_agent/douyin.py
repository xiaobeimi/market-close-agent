"""Portrait cards rendered from the same data as the published reports."""

from base64 import b64decode
import logging
import re
from datetime import date
from io import BytesIO
from pathlib import Path
from typing import NamedTuple

from matplotlib import font_manager
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from matplotlib.font_manager import FontProperties
from matplotlib.image import imread
from matplotlib.patches import FancyBboxPatch, Rectangle

from .models import DataUnavailable
from .outputs import (
    BUFFETT_NOTE,
    buffett_trend_png,
    huijin_trend_png,
    turnover_change,
    write_bytes,
)
from .store import Store


class Style(NamedTuple):
    bg: str
    group: str
    label: str
    secondary: str
    separator: str
    accent: str
    inset: bool
    tiles: bool
    up: str
    down: str


class Page(NamedTuple):
    title: str
    subtitle: str
    rows: tuple = ()
    table: tuple | None = None  # (headers, rows, column weights)
    chart: bytes | None = None
    notes: tuple = ()
    tables: tuple = ()  # ((caption, headers, rows, weights), ...)


# A fixed light palette keeps every issue visually consistent.
STYLES = (
    Style(
        "#F5F5F7",
        "#FFFFFF",
        "#1D1D1F",
        "#6E6E73",
        "#E5E5EA",
        "#0071E3",
        True,
        True,
        "#D70015",
        "#1B7F3A",
    ),
)

INDEX_NAMES = {
    "000300": "沪深300",
    "000905": "中证500",
    "000852": "中证1000",
    "000016": "上证50",
}
CARD_WIDTH = 1080
CARD_HEIGHT = 1920
CARD_DPI = 100


def chinese_font():
    latin = None
    for family in ("Helvetica Neue", "SF Pro Text", "System Font"):
        try:
            font_manager.findfont(family, fallback_to_default=False)
        except ValueError:
            continue
        latin = family
        break
    for family in ("PingFang SC", "Hiragino Sans GB", "Noto Sans CJK SC", "Arial Unicode MS"):
        try:
            path = font_manager.findfont(family, fallback_to_default=False)
        except ValueError:
            continue
        if font_manager.get_font(path).get_char_index(ord("股")):
            return [f for f in (latin, family) if f]
    raise DataUnavailable("Douyin cards require a Chinese font such as PingFang SC")


def amount(value, divisor, suffix, *, signed=False):
    if value is None:
        return "暂无"
    return f"{value / divisor:{'+' if signed else ''},.2f}{suffix}"


def signed_int(value):
    return f"{value:+,}" if value is not None else "暂无"


def signed_color(value, style):
    match = re.search(r"(?<![0-9A-Za-z])([+-])\d[\d,]*(?:\.\d+)?%?", str(value))
    if match is None:
        return style.label
    return style.up if match.group(1) == "+" else style.down


def metric_color(label, value, style):
    if any(word in label for word in ("上涨", "涨停", "增加", "增幅")):
        return style.up
    if any(word in label for word in ("下跌", "跌停", "减少", "降幅")):
        return style.down
    return signed_color(value, style)


def wrap_note(text, width=40):
    lines = []
    start = 0
    while start < len(text):
        end = min(start + width, len(text))
        # Keep ASCII words such as GDP or ETF on one line.
        while (
            start < end < len(text)
            and text[end - 1].isascii()
            and text[end].isascii()
            and text[end - 1].isalnum()
            and text[end].isalnum()
        ):
            end -= 1
        if end == start:
            end = min(start + width, len(text))
        lines.append(text[start:end])
        start = end
    if len(lines) > 1 and len(lines[-1]) <= 3:
        tail = lines.pop()
        lines[-1] += tail
    return lines


def daily_pages(report):
    metrics = report["metrics"]
    valuation = report.get("valuation") or {}
    indicator = valuation.get("buffett_indicator") or {}
    limits = report.get("closing_limits")
    previous = report.get("previous_session") or {}
    turnover = metrics["total_turnover_cny"]
    previous_turnover = None if metrics["missing_turnover"] else previous.get("turnover_cny")
    yield Page(
        "A股收盘日报", "市场概况",
        rows=[
            ("市场成交额", amount(turnover, 1e12, " 万亿元")),
            ("个股涨跌幅中位数", amount(metrics["median_return_pct"], 1, "%", signed=True)),
            ("上涨家数", f'{metrics["advancing"]:,} 家'),
            ("下跌家数", f'{metrics["declining"]:,} 家'),
            ("平盘家数", f'{metrics["unchanged"]:,} 家'),
            ("涨停家数", f'{limits["up"]:,} 家' if limits else "暂无"),
            ("跌停家数", f'{limits["down"]:,} 家' if limits else "暂无"),
            ("A股资产证券化率", amount(indicator.get("percent"), 1, "%")),
        ],
        notes=[turnover_change(turnover, previous_turnover)]
        + wrap_note("涨跌家数与中位数按有成交且涨跌幅可用的A股统计。"),
    )

    valuation_tables = []
    valuation_notes = []
    if valuation.get("indices"):
        rows = []
        pe_dates = set()
        dividend_dates = set()
        for index in valuation["indices"]:
            percentile = index["pe_percentile_5y"]
            window = "近10年" if percentile is not None else "—"
            if (available := index.get("pe_percentile_available")) is not None:
                percentile = available
                window = f"自{index['pe_history_start']}起"
            if index.get("pe_date"):
                pe_dates.add(index["pe_date"])
            if index.get("dividend_date"):
                dividend_dates.add(index["dividend_date"])
            rows.append([
                index["name"],
                amount(index["pe_ttm"], 1, "倍"),
                amount(percentile, 1, "%"),
                amount(index["dividend_yield_pct"], 1, "%"),
                window,
            ])
        valuation_tables.append((
            "指数估值",
            ["指数", "PE(TTM)", "历史分位", "股息率", "分位区间"],
            rows, [0.23, 0.16, 0.17, 0.15, 0.29],
        ))
        valuation_notes += wrap_note(
            f"PE日期：{'、'.join(sorted(pe_dates)) or '暂无'}；"
            f"股息日期：{'、'.join(sorted(dividend_dates)) or '暂无'}。"
        )
        valuation_notes += wrap_note("分位为近10年滚动市盈率分位；历史不足时标注起始日期。")

    rate_rows = []
    for code, name in (("cn", "中国10年期国债"), ("us", "美国10年期国债")):
        rate = (valuation.get("treasury_10y") or {}).get(code)
        rate_rows.append([
            name,
            f"{rate['percent']:.2f}%" if rate else "暂无",
            rate["date"] if rate else "—",
        ])
    if "usd_cny_parity" in valuation:
        parity = valuation["usd_cny_parity"]
        rate_rows.append([
            "美元兑人民币中间价",
            f"{parity:.4f}" if parity is not None else "暂无",
            report["trade_date"],
        ])
    groups = report.get("stock_groups") or {}
    if (hundred := groups.get("hundred_yuan")) is not None:
        rate_rows.append([
            "百元股", f'{hundred["stocks"]:,}家',
            f'涨跌幅中位数 {amount(hundred["median_return_pct"], 1, "%", signed=True)}',
        ])
    if "microcaps" in groups:
        micro = groups["microcaps"]
        if micro is not None:
            rate_rows.append([
                "微盘股", f'{micro["stocks"]:,}家',
                (
                    f'中位数 {amount(micro["median_return_pct"], 1, "%", signed=True)}'
                    f' · 市值中位 {micro["median_market_cap_cny"] / 1e8:.2f}亿'
                ),
            ])
        else:
            rate_rows.append(["微盘股", "暂无", "暂无"])
    if rate_rows:
        valuation_tables.append((
            "利率汇率与股票分组", ["指标", "数值", "观测日期 / 口径"], rate_rows,
            [0.28, 0.20, 0.52],
        ))
        valuation_notes += wrap_note("百元股收盘价达到100元；微盘股取总市值最小的400只，按有成交A股统计。")
    if valuation_tables:
        yield Page(
            "估值与利率", "指数估值 · 利率汇率 · 股票分组",
            tables=tuple(valuation_tables), notes=valuation_notes,
        )

    rankings = (report.get("benchmark_tracking") or {}).get("index_rankings") or {}
    if rankings.get("5") and rankings.get("20"):
        rows = []
        for rank, (short, long) in enumerate(zip(rankings["5"], rankings["20"]), start=1):
            rows.append([
                str(rank) if short["percent"] is not None else "—", short["name"],
                amount(short["percent"], 1, "%", signed=True),
                str(rank) if long["percent"] is not None else "—", long["name"],
                amount(long["percent"], 1, "%", signed=True),
            ])
        yield Page(
            "宽基指数涨跌幅", "近5日与近20日排名",
            table=(
                ["5日排名", "指数", "近5日", "20日排名", "指数", "近20日"],
                rows, [0.12, 0.22, 0.16, 0.12, 0.22, 0.16],
            ),
            notes=wrap_note("涨跌幅为相对5个或20个交易日前收盘的价格涨幅。国家队宽基ETF份额由交易所次日上午公布，见早评更新。"),
        )

    futures_tables = []
    futures_notes = []
    if report.get("futures_positions"):
        rows = [
            [row["scope"], f'{row["long"]:,}', f'{row["short"]:,}', signed_int(row["net"]),
             signed_int(row["long_change"]), signed_int(row["short_change"]),
             signed_int(row["net_change"])]
            for row in report["futures_positions"]
        ]
        futures_tables.append((
            "股指期货当日持仓", ["席位", "多单", "空单", "净持仓", "多单增减", "空单增减", "净增减"],
            rows, [0.24, 0.12, 0.12, 0.13, 0.13, 0.13, 0.13],
        ))
        futures_notes += wrap_note("汇总IF、IC、IM、IH有效近月和远月合约，单位为手。其他机构为中金所榜单上除中信期货外的会员。")

    if report.get("futures_position_frequencies"):
        scopes = {"中信期货代客合计": "中信期货代客", "其他机构合计": "其他上榜机构"}
        directions = {1: "净增", -1: "净减", 0: "持平"}
        rows = []
        for row in report["futures_position_frequencies"]:
            condition = "、".join(
                scopes.get(item["scope"], item["scope"]) + directions[item["direction"]]
                for item in row["conditions"]
            ) or "全部记录（基准）"
            counts = row["next_session"]
            total = sum(counts.values())
            if total:
                result = (
                    f"涨 {counts['up'] / total:.1%}（{counts['up']}/{total}）"
                    f" · 跌 {counts['down'] / total:.1%}（{counts['down']}/{total}）"
                )
                if counts["flat"]:
                    result += f" · 平 {counts['flat']}/{total}"
            else:
                result = "暂无样本"
            rows.append([condition, result])
        futures_tables.append((
            "净持仓变化与次日涨跌", ["净持仓变化", "下一交易日指数涨跌"], rows, [0.40, 0.60],
        ))
        futures_notes += wrap_note("合并IF、IC、IM、IH五日记录，匹配同一标的指数下一交易日涨跌。样本较少，仅供参考。")
    if futures_tables:
        yield Page(
            "股指期货持仓", "当日持仓 · 净持仓变化与次日涨跌",
            tables=tuple(futures_tables), notes=futures_notes,
        )

    if report.get("futures_positions_history"):
        rows = []
        for row in report["futures_positions_history"]:
            change = row["index_change_pct"]
            positions = row["positions"]
            holdings = (
                [signed_int(group[field]) for group in positions for field in ("net", "net_change")]
                if positions is not None else ["暂无"] * 4
            )
            rows.append([
                row["trade_date"], f'{row["variety"]}\n{INDEX_NAMES[row["index_code"]]}',
                f"{change:+.2f}%" if change is not None else "暂无", *holdings,
            ])
        yield Page(
            "近5日持仓与指数涨跌", "数据明细",
            table=(
                ["交易日", "品种/指数", "指数涨跌", "中信净持", "中信增减", "其他净持", "其他增减"],
                rows, [0.17, 0.13, 0.12, 0.145, 0.145, 0.145, 0.145],
            ),
            notes=wrap_note("中信指中信期货代客合计。净持仓为多单减空单，净增减为多单增减减空单增减，单位为手。"),
        )

    if indicator:
        gdp = indicator.get("gdp")
        chart = buffett_trend_png(report.get("buffett_trend", {}), chinese=True)
        yield Page(
            "巴菲特指数", "资产证券化率 · 近三年走势",
            rows=[
                ("资产证券化率", amount(indicator.get("percent"), 1, "%")),
                ("A股总市值", amount(indicator.get("market_cap_cny"), 1e12, " 万亿元")),
                ("名义GDP", f"{gdp['cny'] / 1e12:.2f} 万亿元（{gdp['year']}年）" if gdp else "暂无"),
            ],
            chart=chart or None,
            notes=wrap_note(BUFFETT_NOTE)
            + wrap_note("蓝线为上证指数（左轴），橙线为A股证券化率（右轴）。"),
        )
    elif chart := buffett_trend_png(report.get("buffett_trend", {}), chinese=True):
        yield Page(
            "指数与证券化率", "近三年 A 股走势对比", chart=chart,
            notes=wrap_note("蓝线为上证指数日收盘价（左轴），橙线为A股证券化率（右轴）。橙色圆点为历史月末与本地收盘观测。"),
        )

    if report.get("watchlist"):
        rows = []
        for row in report["watchlist"]:
            if row.get("missing"):
                rows.append((row["symbol"], "快照缺失"))
            else:
                rows.append((
                    f'{row["symbol"]} {row["name"]}',
                    (
                        f'收盘 {row["close_cny"]}元 · 涨跌 {row["change_pct"]}%'
                        f' · 量 {row["volume_shares"]:,}股'
                    ),
                ))
        yield Page("自选股", "收盘快照", rows=rows)


def huijin_pages(report):
    summary = report["summary"]
    yield Page(
        "汇金持仓跟踪日报", "11只核心宽基 ETF · 最新份额观察",
        rows=[
            ("ETF最新合计总份额", amount(summary["current_shares"], 1e8, " 亿份")),
            ("较各基金前次合计变动", amount(summary["change"], 1e8, " 亿份", signed=True)),
            ("占历史参考高点", amount(summary["position_pct"], 1, "%")),
            ("距历史参考高点", amount(summary["gap_shares"], 1e8, " 亿份")),
        ],
        notes=[
            f"参考高点取各基金 {report['baseline_year']} 年披露的日度最高总份额。",
            "交易所总份额涵盖全部持有人，归因仍需基金披露。",
        ],
    )
    if report["etfs"]:
        dates = sorted({row["date"] for row in report["etfs"] if row.get("date")})
        period = " 至 ".join(dict.fromkeys((dates[0], dates[-1]))) if dates else "暂无"
        yield Page(
            "宽基ETF份额明细", "证券代码 · 较前次披露变动",
            rows=[(row["code"], amount(row["change"], 1e8, " 亿份", signed=True))
                  for row in report["etfs"]],
            notes=[f"份额观测日期 {period}", "数据来自沪深交易所公开 ETF 份额。"],
        )
    trend = report.get("huijin_trends", [])
    if len(trend) >= 2:
        yield Page(
            "汇金估算持仓走势", "跟踪样本合计 · 份额单位为亿份",
            chart=b64decode(huijin_trend_png(trend)),
            notes=["曲线使用各 ETF 均有记录的交易日。", "模型估算供观察，实际持仓以基金披露为准。"],
        )


def text_units(value):
    return sum(1.0 if ord(char) > 0x2E80 else 0.55 for char in str(value))


def cell_units(value):
    return max(text_units(line) for line in str(value).split("\n"))


def draw_page(page, observation, style_index, number, total, font):
    style = STYLES[style_index]
    figure = Figure(
        figsize=(CARD_WIDTH / CARD_DPI, CARD_HEIGHT / CARD_DPI),
        dpi=CARD_DPI,
        facecolor=style.bg,
    )
    axis = figure.add_axes((0, 0, 1, 1))
    axis.set_axis_off()

    def box(x, y, width, height, color):
        axis.add_patch(Rectangle((x, y), width, height, color=color, linewidth=0))

    def group(x, y, width, height, color=None):
        color = color or style.group
        if style.inset:
            axis.add_patch(FancyBboxPatch(
                (x, y), width, height,
                boxstyle=f"round,pad=0,rounding_size={20 / CARD_WIDTH}",
                mutation_aspect=CARD_WIDTH / CARD_HEIGHT,
                facecolor=color, linewidth=0,
            ))
        else:
            box(x, y, width, height, color)

    def hairline(y, x0, x1):
        box(x0, y, x1 - x0, 2 / CARD_HEIGHT, style.separator)

    def text(x, y, value, size, color, weight="regular", align="left"):
        axis.text(x, y, value, color=color, ha=align, va="center",
                  fontproperties=FontProperties(family=font, size=size, weight=weight),
                  transform=axis.transAxes)

    margin = 0.055 if style.inset else 0.0
    inner = margin + 0.028 if style.inset else 0.06
    width = 1 - 2 * margin
    text(inner, 0.952, observation, 17, style.accent, "medium")
    text(inner, 0.908, page.title, 46, style.label, "bold")
    text(inner, 0.862, page.subtitle, 19, style.secondary)

    note_top = 0.118 + 0.028 * max(len(page.notes) - 1, 0)
    content_bottom = note_top + 0.04
    content_top = 0.825
    def table_font(headers, data, weights):
        base = 24 if len(headers) <= 4 else 21 if len(headers) <= 6 else 19
        # Shrink the font until the widest cell in every column fits its width.
        size = base
        for column, weight in enumerate(weights):
            widest = max(cell_units(row[column]) for row in [headers, *data])
            allowed = (width * weight * CARD_WIDTH - 28) / widest * 0.72
            size = min(size, allowed)
        return max(size, 14)

    def render_table(top, headers, data, weights, row_h, header_h=0.045):
        size = table_font(headers, data, weights)
        table_h = header_h + row_h * len(data)
        group(margin, top - table_h, width, table_h)
        box(margin + 0.004, top - header_h, width - 0.008, header_h - 0.004, style.bg)
        left = inner
        for column, (cell, weight) in enumerate(zip(headers, weights)):
            col_w = (1 - 2 * inner) * weight
            if column == 0:
                text(left, top - header_h / 2, str(cell), 16, style.secondary, "medium")
            else:
                text(left + col_w, top - header_h / 2, str(cell), 16,
                     style.secondary, "medium", align="right")
            left += col_w
        for line, cells in enumerate(data):
            row_top = top - header_h - line * row_h
            left = inner
            for column, (cell, weight) in enumerate(zip(cells, weights)):
                col_w = (1 - 2 * inner) * weight
                if column == 0:
                    text(left, row_top - row_h / 2, str(cell), size, style.label, "medium")
                else:
                    text(left + col_w, row_top - row_h / 2, str(cell), size,
                         signed_color(cell, style), "medium", align="right")
                left += col_w
            if line < len(data) - 1:
                hairline(row_top - row_h, inner, 1 - inner)
        return table_h

    def render_chart(top_limit, bottom_limit):
        image = imread(BytesIO(page.chart), format="png")
        chart_w = width - 2 * (inner - margin)
        chart_h = chart_w * (CARD_WIDTH / CARD_HEIGHT) * (image.shape[0] / image.shape[1])
        available = top_limit - bottom_limit
        if chart_h + 0.07 > available:
            scale = (available - 0.07) / chart_h
            chart_w *= scale
            chart_h *= scale
        chart_top = bottom_limit + available / 2 + chart_h / 2
        left = margin + (width - chart_w) / 2
        group(margin, chart_top - chart_h - 0.035, width, chart_h + 0.07)
        chart_axis = figure.add_axes((left, chart_top - chart_h, chart_w, chart_h))
        chart_axis.imshow(image)
        chart_axis.set_axis_off()

    span = content_top - content_bottom
    if page.chart and page.rows:
        row_h = 0.062
        rows_h = row_h * len(page.rows)
        group(margin, content_top - rows_h, width, rows_h)
        for i, (label, value) in enumerate(page.rows):
            top = content_top - i * row_h
            text(inner, top - row_h / 2, label, 20, style.label)
            text(1 - inner, top - row_h / 2, value, 22,
                 metric_color(label, value, style), "bold", align="right")
            if i < len(page.rows) - 1:
                hairline(top - row_h, inner, 1 - inner)
        render_chart(content_top - rows_h - 0.03, content_bottom)
    elif page.chart:
        render_chart(content_top, content_bottom)
    elif page.tables:
        caption_h = 0.036
        header_h = 0.045
        gap = 0.024
        total_rows = sum(len(entry[2]) for entry in page.tables)
        overhead = len(page.tables) * (caption_h + header_h) + gap * (len(page.tables) - 1)
        row_h = min(0.07, (span - overhead) / max(total_rows, 1))
        total_h = overhead + row_h * total_rows
        y = content_top - max(0.0, span - total_h) / 2
        for caption, headers, data, weights in page.tables:
            text(inner, y - caption_h / 2, caption, 18, style.accent, "bold")
            y -= caption_h
            y -= render_table(y, headers, data, weights, row_h, header_h)
            y -= gap
    elif page.table:
        headers, data, weights = page.table
        header_h = 0.045
        row_h = min(0.078, (span - header_h) / max(len(data), 1))
        table_h = header_h + row_h * len(data)
        render_table(content_top - max(0.0, span - table_h) / 2,
                     headers, data, weights, row_h, header_h)
    else:
        short_values = all(len(value) <= 12 for _, value in page.rows)
        if style.tiles and len(page.rows) <= 8 and short_values:
            cols = 2
            lines = (len(page.rows) + 1) // 2
            gap = 0.022
            card_w = (width - gap) / 2
            card_h = min(0.16, (content_top - content_bottom - gap * (lines - 1)) / lines)
            for i, (label, value) in enumerate(page.rows):
                col, line = i % cols, i // cols
                left = margin + col * (card_w + gap)
                top = content_top - line * (card_h + gap)
                group(left, top - card_h, card_w, card_h)
                text(left + 0.028, top - 0.042, label, 18, style.secondary)
                text(
                    left + 0.028,
                    top - card_h + 0.052,
                    value,
                    34,
                    metric_color(label, value, style),
                    "bold",
                )
        else:
            row_h = min(0.1, (content_top - content_bottom) / max(len(page.rows), 1))
            rows_h = row_h * len(page.rows)
            rows_top = content_top - max(0.0, content_top - content_bottom - rows_h) / 2
            group(margin, rows_top - rows_h, width, rows_h)
            for i, (label, value) in enumerate(page.rows):
                top = rows_top - i * row_h
                text(inner, top - row_h / 2, label, 22, style.label)
                text(1 - inner, top - row_h / 2, value, 24,
                     metric_color(label, value, style), "bold", align="right")
                if i < len(page.rows) - 1:
                    hairline(top - row_h, inner, 1 - inner)

    for i, note in enumerate(page.notes):
        color = (
            style.up
            if "较上一交易日增加" in note
            else style.down
            if "较上一交易日减少" in note
            else style.secondary
        )
        text(inner, note_top - i * 0.028, note, 15, color)
    hairline(0.075, margin, 1 - margin)
    text(inner, 0.045, "市场与基金数据观察 · 投资需谨慎", 15, style.secondary)
    text(1 - inner, 0.045, f"{number:02d} / {total:02d}", 15, style.secondary, align="right")
    figure.canvas = FigureCanvasAgg(figure)
    buffer = BytesIO()
    figure.canvas.print_png(buffer, metadata={"Description": f"layout={style_index}"})
    return buffer.getvalue()


def douyin_cards(directory: Path, report: dict, kind: str, store: Store) -> list[Path]:
    # Hiragino Sans GB ships only W3/W6; matplotlib logs a fallback warning per weight.
    logging.getLogger("matplotlib.font_manager").setLevel(logging.ERROR)
    pages = list(daily_pages(report) if kind == "daily" else huijin_pages(report))
    observation = report["trade_date"] if kind == "daily" else report["report_date"]
    font = chinese_font()
    prefix = f"{kind}-{observation}-douyin"
    paths = [directory / f"{prefix}-{number:02d}.png" for number in range(1, len(pages) + 1)]
    with store.douyin_layout(date.fromisoformat(observation).toordinal(), len(STYLES)) as layout:
        images = [
            draw_page(page, observation, layout, number, len(pages), font)
            for number, page in enumerate(pages, start=1)
        ]
        for path, png in zip(paths, images):
            write_bytes(path, png)
        for stale in directory.glob(f"{prefix}-[0-9][0-9].png"):
            if stale not in paths:
                stale.unlink(missing_ok=True)
    return paths
