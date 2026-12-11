import csv
import io
import json
import os
import re
from base64 import b64encode
from datetime import date, timedelta
from html import escape
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

from .benchmarks import BENCHMARKS
from .huijin import holding_baselines, huijin_trend_start
from .models import VolumePoint
from .morning import MORNING_ETFS

RISK_NOTICE = (
    "**股市有风险，投资需谨慎。本文仅作为自己对市场理解的记录，"
    "不构成任何投资建议。投资者应自行承担投资风险。**"
)
HUIJIN_CLOSING_NOTE = (
    "如果您觉得以上数据对您有用，或者有意见或者建议给我，又或者有好的想法，请关注并私信我，"
    "我很愿意与您共同进步。"
)


def turnover_change(current: float | None, previous: float | None) -> str:
    if current is None or previous is None or previous <= 0:
        return "较上一交易日变化暂无"
    delta = current - previous
    if delta == 0:
        return "与上一交易日持平"
    direction = "增加" if delta > 0 else "减少"
    rate = "增幅" if delta > 0 else "降幅"
    amount = abs(delta)
    amount_text = (
        f"{amount / 1e12:.2f}万亿元" if amount >= 1e12 else f"{amount / 1e8:.2f}亿元"
    )
    return f"较上一交易日{direction}{amount_text}，{rate}{amount / previous:.2%}"


def write_bytes(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as staging:
        temp = Path(staging.name)
    try:
        temp.write_bytes(content)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def prune_daily_reports(
    directory: Path, trade_date: date, retention_days: int = 60
) -> list[Path]:
    return prune_reports(directory, trade_date, ("daily",), retention_days)


def prune_reports(
    directory: Path,
    trade_date: date,
    prefixes: tuple[str, ...] = ("daily", "morning"),
    retention_days: int = 60,
) -> list[Path]:
    cutoff = trade_date - timedelta(days=retention_days)
    removed = []
    for path in directory.iterdir() if directory.exists() else ():
        if path.suffix not in {".md", ".json", ".html", ".png"}:
            continue
        prefix = next(
            (value for value in prefixes if path.stem.startswith(f"{value}-")),
            None,
        )
        if prefix is None:
            continue
        raw_date = path.stem.removeprefix(f"{prefix}-")
        if path.suffix == ".png":
            match = re.fullmatch(r"(\d{4}-\d{2}-\d{2})-(?:buffett|douyin-\d{2})", raw_date)
            if match is None:
                continue
            raw_date = match[1]
        try:
            report_date = date.fromisoformat(raw_date)
        except ValueError:
            continue
        if report_date < cutoff:
            path.unlink(missing_ok=True)
            removed.append(path)
    return removed


BUFFETT_TITLE = "巴菲特指数（资产证券化率）"
BUFFETT_NOTE = (
    "分子为沪深北 A 股总市值，分母为中国大陆最近一个有数据的完整年度名义 GDP。"
    "分子不含港股（包括 H 股）、其他境外上市股份、B 股、新三板、基金及债券。"
    "GDP 涵盖未上市企业等经济活动，且年度数据更新慢于每日市值。"
    "上市覆盖率、行业结构及 IPO 等也会影响比率，跨市场比较时应核对口径，并把它作为估值参考之一。"
)


def buffett_summary(indicator: dict[str, Any] | None) -> str:
    indicator = indicator or {}
    percent = indicator.get("percent")
    ratio = f"{percent:.2f}%" if percent is not None else "暂无"
    cap = indicator.get("market_cap_cny")
    cap_text = (
        f"{cap / 1e12:.2f} 万亿元（{indicator['market_cap_date']}）"
        if cap is not None else "暂无"
    )
    gdp = indicator.get("gdp")
    gdp_text = f"{gdp['cny'] / 1e12:.2f} 万亿元（{gdp['year']} 年）" if gdp else "暂无"
    return f"{ratio} · A 股总市值 {cap_text} · 名义 GDP {gdp_text}"


def buffett_html(report: dict[str, Any]) -> str:
    if "buffett_indicator" not in report:
        return ""
    return f"""<h2 style="margin:24px 0 8px;font-size:18px;">{BUFFETT_TITLE}</h2>
    <p><strong>{escape(buffett_summary(report['buffett_indicator']))}</strong></p>
    <p style="font-size:13px;color:#5d6670;">{BUFFETT_NOTE}</p>
    {buffett_chart_html(buffett_trend_png(report.get('buffett_trend', {})))}"""


def buffett_trend_png(trend: dict[str, Any]) -> bytes:
    closes = trend.get("sse_closes", {})
    ratios = trend.get("ratios", [])
    if len(closes) < 2 or len(ratios) < 2:
        return b""

    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.dates import AutoDateLocator, ConciseDateFormatter
    from matplotlib.figure import Figure
    from matplotlib.ticker import PercentFormatter

    figure = Figure(figsize=(7.2, 3.5), dpi=170, layout="constrained", facecolor="white")
    axis = figure.subplots()
    right = axis.twinx()
    blue, orange = "#2458a6", "#a14a16"
    dates = sorted(closes)
    axis.plot([date.fromisoformat(day) for day in dates], [closes[day] for day in dates],
              color=blue, linewidth=1.3)
    right.plot([date.fromisoformat(row["date"]) for row in ratios],
               [row["percent"] for row in ratios], color=orange,
               linewidth=1.5, marker="o", markersize=2.6)
    axis.set_ylabel("SSE Composite (points)", color=blue)
    right.set_ylabel("A-share market cap / GDP", color=orange)
    right.yaxis.set_major_formatter(PercentFormatter(100, decimals=0))
    axis.tick_params(axis="y", colors=blue)
    right.tick_params(axis="y", colors=orange)
    locator = AutoDateLocator(minticks=4, maxticks=8)
    axis.xaxis.set_major_locator(locator)
    axis.xaxis.set_major_formatter(ConciseDateFormatter(locator))
    axis.set_xlim(date.fromisoformat(dates[0]), date.fromisoformat(dates[-1]))
    axis.grid(axis="y", color="#e2e8f0", linewidth=0.7)
    axis.set_title("SSE Composite and A-share Buffett Indicator", loc="left")
    png = io.BytesIO()
    FigureCanvasAgg(figure).print_png(png)
    return png.getvalue()


def buffett_chart_html(png: bytes) -> str:
    if not png:
        return ""
    return (
        '<p style="margin:16px 0 6px;"><img style="display:block;width:100%;height:auto;" '
        f'src="data:image/png;base64,{b64encode(png).decode()}" '
        'alt="近三年上证指数与 A 股资产证券化率对比"></p>'
        '<p style="margin:6px 0 18px;color:#526071;font-size:13px;">'
        '蓝线为上证指数日收盘价（左轴），橙线为沪深北 A 股资产证券化率（右轴）。'
        '橙色圆点为有数据的历史月末与本地收盘观测，连线用于查看趋势。'
        '历史月末市值取自深交所市场统计、清华证研院月报，以及沪深交易所和北交所研报。'
        '历史月末比率使用各观测年份的上一年名义 GDP 现行值。</p>'
    )


def valuation_tables(
    valuation: dict[str, Any], groups: dict[str, Any], trade_date: str
) -> list[str]:
    def display(value: float | None, unit: str) -> str:
        return "暂无" if value is None else f"{value:.2f}{unit}"

    lines = [
        "### 指数估值",
        "",
        "| 指数 | 滚动市盈率 | PE日期 | 市盈率历史分位 | 分位区间 | 股息率 | 股息率日期 |",
        "| --- | ---: | --- | ---: | --- | ---: | --- |",
    ]
    for index in valuation["indices"]:
        pe = display(index["pe_ttm"], "倍")
        pe_date = index.get("pe_date") or "—"
        percentile = index["pe_percentile_5y"]
        window = "近10年" if percentile is not None else "—"
        if (available := index.get("pe_percentile_available")) is not None:
            percentile = available
            window = f"自 {index['pe_history_start']} 起"
        dividend = display(index["dividend_yield_pct"], "%")
        dividend_date = index.get("dividend_date") or "—"
        lines.append(
            f"| {index['name']} | {pe} | {pe_date} | {display(percentile, '%')} | "
            f"{window} | {dividend} | {dividend_date} |"
        )
    lines.extend(
        [
            "",
            "### 利率与汇率",
            "",
            "| 指标 | 数值 | 观测日期 |",
            "| --- | ---: | --- |",
        ]
    )
    for code, name in (("cn", "中国10年期国债收益率"), ("us", "美国10年期国债收益率")):
        rate = valuation["treasury_10y"].get(code)
        value, observed = (
            (f"{rate['percent']:.2f}%", rate["date"]) if rate else ("暂无", "—")
        )
        lines.append(f"| {name} | {value} | {observed} |")
    if "usd_cny_parity" in valuation:
        rate = valuation["usd_cny_parity"]
        parity, observed = (
            (f"{rate:.4f}", trade_date) if rate is not None else ("暂无", "—")
        )
        lines.append(f"| 美元兑人民币中间价 | {parity} | {observed} |")
    if "buffett_indicator" in valuation:
        lines.extend([
            "", f"### {BUFFETT_TITLE}", "",
            f"**{buffett_summary(valuation['buffett_indicator'])}**", "", BUFFETT_NOTE,
        ])

    stock_rows = []
    if (hundred_yuan := groups.get("hundred_yuan")) is not None:
        change = display(hundred_yuan["median_return_pct"], "%")
        stock_rows.append(f"| 百元股 | {hundred_yuan['stocks']:,} | {change} | — |")
    if "microcaps" in groups:
        if (microcaps := groups["microcaps"]) is not None:
            change = display(microcaps["median_return_pct"], "%")
            cap = microcaps["median_market_cap_cny"] / 1e8
            stock_rows.append(
                f"| 微盘股 | {microcaps['stocks']:,} | {change} | {cap:.2f}亿元 |"
            )
        else:
            stock_rows.append("| 微盘股 | 暂无 | 暂无 | 暂无 |")
    if stock_rows:
        lines.extend(
            [
                "",
                "### 股票分组",
                "",
                "| 分组 | 家数 | 涨跌幅中位数 | 总市值中位数 |",
                "| --- | ---: | ---: | ---: |",
                *stock_rows,
                "",
                "按有成交A股统计。百元股收盘价达到100元，微盘股取总市值最小的400只。",
            ]
        )
    return lines


def public_huijin_report(report: dict[str, Any]) -> dict[str, Any]:
    waterline = report.get("huijin_waterline")
    if waterline is None:
        return report
    return {
        **report,
        "huijin_waterline": {key: waterline[key] for key in ("target_date", "rows")},
    }


def morning_report(directory: Path, report: dict[str, Any]) -> list[Path]:
    stem = directory / f"morning-{report['report_date']}"
    paths = [stem.with_suffix(suffix) for suffix in (".json", ".md", ".html")]
    write_bytes(
        paths[0],
        (
            json.dumps(public_huijin_report(report), ensure_ascii=False, indent=2, allow_nan=False)
            + "\n"
        ).encode(),
    )

    def quote_price(value: float | None, unit: str) -> str:
        return "暂无" if value is None else f"{value:,.2f} {unit}"

    def percent(value: float | None) -> str:
        return "暂无" if value is None else f"{value:+.2f}%"

    def shares(value: int | None, signed: bool = False) -> str:
        if value is None:
            return "暂无"
        amount = value / 1e8
        return f"{amount:+,.2f}" if signed else f"{amount:,.2f}"

    markets = report["markets"]
    quotes = [*markets["us_indices"], *markets["foreign"]]
    if markets.get("bitcoin") is not None:
        quotes.append(markets["bitcoin"])
    quote_rows = [
        (
            quote["name"],
            quote_price(quote["price"], quote["unit"]),
            percent(quote["change_pct"]),
            quote["quote_time"] or "暂无",
        )
        for quote in quotes
    ]
    etf_rows = [
        (
            etf["code"],
            etf["name"],
            etf["date"] or "暂无",
            shares(etf["shares"]),
            shares(etf["change"], signed=True),
        )
        for etf in report["etfs"]
    ]
    title = f"{report['report_date']} A股早报"
    quote_note = "比特币涨跌幅为近24小时变化，其余品种为当前交易日相对前结算价变化。"
    etf_note = "份额来自沪深交易所公布数据；交易所尚未更新时使用最近可得交易日。"
    lines = [
        RISK_NOTICE,
        "",
        f"# {title}",
        "",
        "## 全球市场",
        "",
        "| 资产 | 最新价 | 涨跌幅 | 行情时间 |",
        "| --- | ---: | ---: | --- |",
    ]
    lines.extend(f"| {' | '.join(row)} |" for row in quote_rows)
    lines.extend(
        [
            "",
            quote_note,
            "",
            "## 核心ETF份额",
            "",
            "| ETF | 名称 | 数据日期 | 最新份额（亿份） | 较前次（亿份） |",
            "| --- | --- | --- | ---: | ---: |",
        ]
    )
    lines.extend(f"| {' | '.join(row)} |" for row in etf_rows)
    lines.extend(["", etf_note])
    waterline = report.get("huijin_waterline")
    if waterline is not None:
        lines.extend([
            "", "## 汇金持仓估算", "", huijin_waterline_text(waterline), "",
            "| ETF | 估算日期 | 估算份额（亿份） | 较年末水位 | 状态 |",
            "| --- | --- | ---: | ---: | --- |",
        ])
        for row in waterline["rows"]:
            estimate, level = huijin_estimate_cells(row)
            lines.append(
                f"| {row['name']} {row['code']} | {row['estimate_date'] or '—'} | "
                f"{estimate} | {level} | {row['status'] or ''} |"
            )
    lines.extend(["", HUIJIN_CLOSING_NOTE])
    write_bytes(paths[1], ("\n".join(lines) + "\n").encode())
    html_title = f"中央汇金宽基ETF份额跟踪（{report['report_date']}）"
    huijin_section = morning_huijin_html(report["report_date"], waterline)
    trends = huijin_trends_html(report.get("huijin_trends", []))
    html = f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{escape(html_title)}</title>
</head>
<body style="margin:0;background:#f3f5f7;">
  <section style="max-width:760px;box-sizing:border-box;margin:0 auto;padding:24px 14px 32px;background:#fff;color:#20242a;font-family:-apple-system,BlinkMacSystemFont,'PingFang SC','Microsoft YaHei',sans-serif;line-height:1.75;">
    <p style="margin:0 0 22px;padding:12px 14px;border-left:4px solid #c58b2a;background:#fff8e6;color:#20242a;font-size:14px;">
      <strong>{escape(RISK_NOTICE.removeprefix("**").removesuffix("**"))}</strong>
    </p>
    <h1 style="margin:0 0 18px;padding-bottom:12px;border-bottom:1px solid #e1e5e9;font-size:26px;line-height:1.35;color:#171b20;">{escape(html_title)}</h1>
    {huijin_section}
    {trends}
    <p style="margin:24px 0 0;padding-top:14px;border-top:1px solid #e1e5e9;color:#334155;">{escape(HUIJIN_CLOSING_NOTE)}</p>
  </section>
</body>
</html>
"""
    write_bytes(paths[2], html.encode())
    return paths


def huijin_waterline_text(waterline: dict[str, Any]) -> str:
    def chinese_date(value: str) -> str:
        day = date.fromisoformat(value)
        return f"{day.year} 年 {day.month} 月 {day.day} 日"

    rows = waterline["rows"]
    years = {row["baseline_date"][:4] for row in rows}
    ends = {row["estimate_date"] for row in rows if row["estimate_date"]}
    if not years:
        lead = "截至上一交易日，暂无已发布并可用于计算的汇金具名持仓。"
    else:
        baseline = f"{next(iter(years))} 年末" if len(years) == 1 else "各只 ETF 基准年末"
        start = f"截至上一交易日，以年报披露的 {baseline}汇金持有量为起点，"
        lead = start + "跟踪汇金持仓。"
        if len(ends) == 1 and all(row["estimate_date"] for row in rows):
            lead = (
                f"{start}持仓估算更新至 {chinese_date(next(iter(ends)))}。"
            )
        elif ends:
            lead += f"各只 ETF 的更新进度有差异，最新估算日期为 {chinese_date(max(ends))}。"
        else:
            lead += "份额数据待补，暂缺持仓估算。"
    return lead


def huijin_estimate_cells(row: dict[str, Any]) -> tuple[str, str]:
    estimated, pct = row["estimated_shares"], row["waterline_pct"]
    return (
        "" if estimated is None else f"{estimated / 1e8:,.2f}",
        "" if pct is None else f"{pct:.2f}%",
    )


def huijin_overview_html(rows: list[dict[str, Any]], summary: str) -> str:
    years = "／".join(sorted({row["baseline_date"][:4] for row in rows}))
    headers = "".join(
        f'<th scope="col" style="width:{width};padding:8px 4px;background-color:#dce7f5;'
        f'color:#172033;">{label}</th>'
        for label, width in (
            ("宽基 ETF", "28%"), ("较上日", "19%"), ("申赎方向", "15%"),
            (f"{escape(years)}年末披露<br>持有比例", "19%"), ("当前水位<br>（估算）", "19%"),
        )
    )
    body = []
    cell = "padding:8px 4px;border-bottom:1px solid #a8b6c9;text-align:right;"
    for row in rows:
        change = row.get("daily_change_shares")
        if change is None:
            delta, direction, background, color = "—", "—", "#ffffff", "#334155"
        elif change > 0:
            delta = f"{change / 1e8:+,.4f}".rstrip("0").rstrip(".")
            direction, background, color = "净申购", "#fce8e8", "#961f25"
        elif change < 0:
            delta = f"{change / 1e8:+,.4f}".rstrip("0").rstrip(".")
            direction, background, color = "净赎回", "#e5f4ec", "#145c3c"
        else:
            delta, direction, background, color = "0.00", "持平", "#ffffff", "#334155"
        if change is not None:
            delta += "亿份"
        total = row.get("baseline_total_shares")
        named = row.get("baseline_named_shares")
        disclosed = f"{named / total:.2%}" if total and named is not None else "—"
        _, waterline = huijin_estimate_cells(row)
        delta_style = f"{cell}background-color:{background};color:{color};font-weight:700;"
        body.append(
            '<tr><th scope="row" style="padding:8px 4px;border-bottom:1px solid #a8b6c9;'
            f'text-align:left;">{escape(row["name"])}<br><span style="font-size:11px;'
            f'font-weight:400;color:#334155;">{escape(row["code"])}</span></th>'
            f'<td style="{delta_style}">{delta}</td><td style="{delta_style}">{direction}</td>'
            f'<td style="{cell}">{disclosed}</td>'
            f'<td style="{cell}font-weight:700;">{waterline}</td></tr>'
        )
    return f"""<h2 style="margin:18px 0 10px;padding-left:10px;border-left:4px solid #20242a;font-size:18px;">宽基 ETF 申赎与汇金仓位水位预测汇总</h2>
    {summary}
    <table width="100%" cellspacing="0" cellpadding="0" style="width:100%;border-collapse:collapse;table-layout:fixed;font-size:12px;background-color:#ffffff;color:#172033;">
      <thead><tr>{headers}</tr></thead>
      <tbody>{"".join(body)}</tbody>
    </table>
    <p style="margin:8px 0 18px;color:#334155;font-size:12px;">申赎方向按基金总份额的日变化判断。年末披露持有比例以同期基金总份额为分母；当前水位以对应年末的汇金具名持仓为 100%。</p>
"""


def huijin_estimate_html(waterline: dict[str, Any]) -> str:
    lead = huijin_waterline_text(waterline)
    rows = waterline["rows"]
    if not rows:
        return f"<p>{escape(lead)}</p>"
    full = (
        len(rows) == len(MORNING_ETFS)
        and len({row["baseline_date"] for row in rows}) == 1
        and all(
            row["estimated_shares"] is not None
            and row["estimate_date"] == waterline["target_date"]
            for row in rows
        )
    )
    summary = ""
    if full:
        aggregate = sum(row["estimated_shares"] for row in rows)
        baseline = sum(row["adjusted_baseline_shares"] for row in rows)
        year = escape(rows[0]["baseline_date"][:4])
        summary = (
            '<p style="margin:0 0 12px;padding:10px 12px;background-color:#eef4fb;'
            'border-left:3px solid #304f7b;color:#172033;font-size:14px;">'
            f'总结：汇金 {len(rows)} 只宽基 ETF 估算持仓合计 '
            f'<strong>{aggregate / 1e8:,.2f} 亿份</strong>，'
            f'相当于 {year} 年末基准的 <strong>{aggregate / baseline:.2%}</strong>。'
            '（备注：大家可以再打个 8 折作为安全边际）</p>'
        )
    return f"""<p>{escape(lead)}</p>
    {huijin_overview_html(rows, summary)}
"""


def morning_huijin_html(report_date: str, waterline: dict[str, Any] | None = None) -> str:
    if waterline is None:
        waterline = {"target_date": None, "rows": [
            {
                "code": code, "name": MORNING_ETFS[code]["name"],
                "baseline_date": baseline["date"], "estimate_date": None,
                "estimated_shares": None, "waterline_pct": None,
            }
            for code, baseline in holding_baselines(report_date).items()
        ]}
    return huijin_estimate_html(waterline)


def huijin_trend_png(
    points: list[dict[str, Any]], *, compare: bool = False
) -> str:
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    figure = Figure(figsize=(8.4, 3.05), dpi=132, layout="constrained", facecolor="#ffffff")
    axis = figure.subplots()
    x = range(len(points))
    ticks = sorted({*range(0, len(points), max(1, len(points) // 5)), len(points) - 1})
    if len(ticks) > 2 and ticks[-1] - ticks[-2] < len(points) / 12:
        ticks.pop(-2)
    axis.set_xticks(ticks, [points[i]["date"][2:] for i in ticks])
    axis.tick_params(axis="x", colors="#475569", labelsize=9, length=0)
    axis.grid(axis="y", color="#dde6f1", linewidth=0.8)
    axis.set_axisbelow(True)
    axis.spines[["top", "right"]].set_visible(False)
    axis.spines[["bottom", "left"]].set_color("#cbd5e1")
    left_color = "#5945a0" if compare else "#2458a6"
    values = [
        point["sse_close"] if compare else point["estimated_shares"] / 1e8 for point in points
    ]
    axis.plot(x, values, linewidth=1.65, color=left_color)
    axis.margins(x=0.012, y=0.13)
    axis.tick_params(axis="y", colors=left_color, labelsize=9, length=0)
    if compare:
        right = axis.twinx()
        right.plot(x, [point["fund_shares"] / 1e8 for point in points], linewidth=1.65, color="#b65a14")
        right.margins(y=0.13)
        right.tick_params(axis="y", colors="#b65a14", labelsize=9, length=0)
        right.spines[["top", "bottom", "left"]].set_visible(False)
        right.spines["right"].set_color("#cbd5e1")
    else:
        low, high = axis.get_ylim()
        axis.fill_between(x, values, low, color=left_color, alpha=0.12)
        axis.set_ylim(low, high)
    png = io.BytesIO()
    FigureCanvasAgg(figure).print_png(png)
    return b64encode(png.getvalue()).decode("ascii")


def huijin_trends_html(points: list[dict[str, Any]]) -> str:
    if len(points) < 2:
        return ""
    start = huijin_trend_start(points[-1]["date"])
    points = [point for point in points if point["date"] >= start]
    if len(points) < 2:
        return ""
    last = points[-1]
    aligned = [point for point in points if point["sse_close"] is not None]
    caption_style = "margin:8px 0 0;color:#475569;font-size:12px;"
    box = "margin:18px 0;padding:12px;border:1px solid #dce5ef;border-radius:8px;background:#fff;"
    image_style = "display:block;width:100%;height:auto;margin:6px 0;"
    title_style = "margin:0 0 6px;font-size:16px;color:#172033;"
    holdings = f"""<section style="{box}">
      <h2 style="{title_style}">汇金估算持仓合计走势（亿份）</h2>
      <p style="{caption_style}">{points[0]['date']} 至 {last['date']} · 最新 <strong>{last['estimated_shares'] / 1e8:,.2f} 亿份</strong></p>
      <img style="{image_style}" src="data:image/png;base64,{huijin_trend_png(points)}" alt="样本 ETF 汇金估算持仓合计走势">
    </section>"""
    if len(aligned) < 2:
        return holdings
    comparison_last = aligned[-1]
    return f"""{holdings}
    <section style="{box}">
      <h2 style="{title_style}">样本 ETF 总份额与上证指数走势</h2>
      <p style="{caption_style}"><strong style="color:#5945a0;">上证指数（左轴，点）</strong>　
        <strong style="color:#b65a14;">样本 ETF 总份额（右轴，亿份）</strong></p>
      <img style="{image_style}" src="data:image/png;base64,{huijin_trend_png(aligned, compare=True)}" alt="同交易日上证指数与样本 ETF 总份额对比">
      <p style="{caption_style}">{aligned[0]['date']} 至 {comparison_last['date']} · 上证指数 {comparison_last['sse_close']:,.2f} 点 · 样本总份额 {comparison_last['fund_shares'] / 1e8:,.2f} 亿份</p>
    </section>"""


def huijin_summary_cards(current: str, progress: str, gap: str) -> str:
    return f"""<table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="border-collapse:collapse;margin:0 0 26px;background:#f8fafb;border:1px solid #e5e9ed;">
      <tr>
        <td style="padding:12px 4px;text-align:center;border-right:1px solid #e5e9ed;">
          <div style="font-size:12px;color:#7a828c;">最新合计份额</div>
          <div style="font-size:17px;font-weight:700;color:#20242a;">{current}</div>
        </td>
        <td style="padding:12px 4px;text-align:center;border-right:1px solid #e5e9ed;">
          <div style="font-size:12px;color:#7a828c;">回到参考高点进度</div>
          <div style="font-size:17px;font-weight:700;color:#b33a3a;">{progress}</div>
        </td>
        <td style="padding:12px 4px;text-align:center;">
          <div style="font-size:12px;color:#7a828c;">还差份额</div>
          <div style="font-size:17px;font-weight:700;color:#4c82a8;">{gap}</div>
        </td>
      </tr>
    </table>
"""


def huijin_comparison_table(etfs: list[dict[str, Any]], baseline_year: int) -> str:
    def amount(value: float | None, signed: bool = False) -> str:
        if value is None:
            return "暂无"
        number = value / 1e8
        return f"{number:+,.2f}亿份" if signed else f"{number:,.2f}亿份"

    def percent(value: float | None) -> str:
        return "暂无" if value is None else f"{value:.2f}%"

    rows = []
    for etf in etfs:
        change = etf["change"]
        change_color = (
            "#961f25"
            if change is not None and change > 0
            else "#145c3c"
            if change is not None and change < 0
            else "#334155"
        )
        position = etf["position_pct"]
        bar_width = min(max(position or 0, 0), 100)
        if position is None or etf["gap_shares"] is None:
            gap = "暂无"
        elif position >= 100:
            gap = "已达到参考高点"
        else:
            gap = f"还差{amount(etf['gap_shares'])}"
        rows.append(
            f"""
            <tr style="background-color:#ffffff;color:#172033;">
              <td style="padding:12px 6px;border-bottom:1px solid #a8b6c9;text-align:left;width:35%;">
                <strong style="color:#172033;">{escape(etf["name"])}</strong><br>
                <span style="color:#334155;font-size:12px;">{escape(etf["code"])}</span><br>
                <span style="color:#334155;font-size:12px;">{escape(etf["date"] or "日期暂无")}</span>
              </td>
              <td style="padding:12px 6px;border-bottom:1px solid #a8b6c9;text-align:right;overflow-wrap:anywhere;width:23%;">
                <strong style="color:#172033;">{amount(etf["shares"])}</strong><br>
                <span style="color:{change_color};font-size:12px;font-weight:700;">{amount(change, signed=True)}</span>
              </td>
              <td style="padding:12px 7px;border-bottom:1px solid #a8b6c9;width:21%;">
                <div style="font-size:14px;font-weight:700;color:#172033;margin-bottom:5px;">{percent(position)}</div>
                <div style="height:8px;background-color:#e2e8f0;border:1px solid #64748b;border-radius:4px;overflow:hidden;">
                  <div style="height:8px;width:{bar_width:.2f}%;background-color:#1e40af;border-radius:3px;"></div>
                </div>
              </td>
              <td style="padding:12px 6px;border-bottom:1px solid #a8b6c9;text-align:right;width:21%;">
                <strong style="color:#172033;">{gap}</strong><br>
                <span style="color:#334155;font-size:12px;">参考高点 {amount(etf["peak_shares"])}</span><br>
                <span style="color:#334155;font-size:12px;">{escape(str(etf["peak_date"] or "日期暂无"))}</span>
              </td>
            </tr>
            """
        )
    return f"""<h2 style="margin:0 0 12px;padding-left:11px;border-left:4px solid #20242a;font-size:20px;line-height:1.4;">宽基ETF份额与{baseline_year}年高点对比</h2>
    <div style="margin:0 0 16px;padding:14px 16px;background-color:#f1f5f9;border-left:3px solid #1e40af;color:#172033;font-size:13px;">
      <strong>怎么看这张表：</strong>
      参考高点取各只ETF在{baseline_year}年的最高日度总份额。进度为当前份额占该高点的比例，差额为距该高点还差的份额。
    </div>
    <div style="overflow:hidden;">
      <table style="border-collapse:collapse;width:100%;font-size:13px;background-color:#ffffff;color:#172033;table-layout:fixed;">
        <thead>
          <tr>
            <th scope="col" style="padding:11px 6px;background-color:#dce7f5;color:#172033;text-align:left;font-weight:700;">ETF</th>
            <th scope="col" style="padding:11px 6px;background-color:#dce7f5;color:#172033;text-align:right;font-weight:700;">当前份额<br>日变化</th>
            <th scope="col" style="padding:11px 7px;background-color:#dce7f5;color:#172033;text-align:left;font-weight:700;">高点进度</th>
            <th scope="col" style="padding:11px 6px;background-color:#dce7f5;color:#172033;text-align:right;font-weight:700;">还差多少</th>
          </tr>
        </thead>
        <tbody>{"".join(rows)}</tbody>
      </table>
    </div>
"""


def huijin_report(directory: Path, report: dict[str, Any]) -> list[Path]:
    stem = directory / f"huijin-{report['report_date']}"
    json_path, html_path = stem.with_suffix(".json"), stem.with_suffix(".html")
    write_bytes(
        json_path,
        (
            json.dumps(public_huijin_report(report), ensure_ascii=False, indent=2, allow_nan=False)
            + "\n"
        ).encode(),
    )

    def amount(value: float | None, signed: bool = False) -> str:
        if value is None:
            return "暂无"
        number = value / 1e8
        return f"{number:+,.2f}" if signed else f"{number:,.2f}"

    def percent(value: float | None) -> str:
        return "暂无" if value is None else f"{value:.2f}%"

    summary = report["summary"]
    direction = "增加" if (summary["change"] or 0) >= 0 else "减少"
    leader = summary["leader"]
    leader_text = (
        f"变化最明显的是{escape(leader['name'])}，份额{direction}{amount(abs(leader['change']))}亿份。"
        if leader
        else "单项变动数据暂不完整。"
    )
    position_text = (
        f"当前跟踪的宽基ETF基金总份额为"
        f"{amount(summary['current_shares'])}亿份，"
        f"相当于去年参考高点的{percent(summary['position_pct'])}，"
        f"还差{amount(summary['gap_shares'])}亿份。"
        if summary["position_pct"] is not None
        else "当前份额暂无法与去年参考高点比较。"
    )
    baseline_year = report["baseline_year"]
    article = f"""<div id="article" style="max-width:760px;margin:0 auto;background:#ffffff;padding:28px 22px 36px;box-sizing:border-box;color:#20242a;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI','PingFang SC','Microsoft YaHei',sans-serif;line-height:1.75;">
    <div style="padding:13px 16px;background:#fff8e6;border-left:4px solid #c58b2a;color:#6b4a10;font-size:14px;margin-bottom:24px;">
      <strong>股市有风险，投资需谨慎。</strong>本文仅作为自己对市场理解的记录，不构成任何投资建议。投资者应自行承担投资风险。
    </div>
    <h1 style="margin:0 0 8px;font-size:28px;line-height:1.35;color:#171b20;">中央汇金宽基ETF份额跟踪</h1>
    <p style="margin:0 0 22px;color:#7a828c;font-size:13px;">
      {escape(report["report_date"])} · 各ETF交易所份额日期见下表
    </p>
    <div style="height:1px;background:#e1e5e9;margin-bottom:24px;"></div>
    {morning_huijin_html(report["report_date"], report.get("huijin_waterline"))}
    {huijin_trends_html(report.get("huijin_trends", []))}
    <h2 style="margin:24px 0 12px;font-size:18px;">ETF 基金总份额观察</h2>
    <p style="margin:0 0 14px;font-size:16px;">
      按各ETF最近一期数据汇总，11只核心宽基ETF合计份额{direction}
      <strong>{amount(abs(summary["change"] or 0))}亿份</strong>。{leader_text}
    </p>
    <p style="margin:0 0 24px;font-size:16px;">{position_text}</p>
    {huijin_summary_cards(amount(summary["current_shares"]) + "亿份", percent(summary["position_pct"]), amount(summary["gap_shares"]) + "亿份")}
    {huijin_comparison_table(report["etfs"], baseline_year)}
    <div style="margin-top:24px;padding:16px 18px;background:#f6f8fa;border:1px solid #e2e7eb;">
      <h3 style="margin:0 0 9px;font-size:16px;color:#20242a;">口径说明</h3>
      <p style="margin:0 0 8px;color:#5d6670;font-size:13px;">
        本报告用交易所ETF总份额变化观察大资金行为。交易所不披露持有人身份，因此这些数据只能说明ETF份额的增减，不能直接证明增减持来自中央汇金。
      </p>
      <p style="margin:0;color:#5d6670;font-size:13px;">{escape(report["methodology"])}</p>
    </div>
    <p style="margin:26px 0 0;padding-top:16px;border-top:1px solid #e1e5e9;color:#8a929b;font-size:12px;">
      数据来源：上海证券交易所、深圳证券交易所公开ETF份额数据。行情与份额可能因交易所发布时间不同而存在一个交易日的滞后。
    </p>
    {buffett_html(report)}
    <p style="margin:16px 0 0;color:#334155;">{escape(HUIJIN_CLOSING_NOTE)}</p>
  </div>"""
    html = wechat_article_shell(
        f'{report["report_date"]} 中央汇金宽基ETF份额跟踪', article
    )
    write_bytes(html_path, html.encode())
    return [json_path, html_path]


def futures_position_table(rows: list[dict[str, Any]] | None) -> list[str]:
    lines = [
        "汇总 IF、IC、IM、IH 的有效近月和远月合约。其他机构为中金所公开榜单上除中信期货外的会员，单位为手。",
        "",
    ]
    if rows is None:
        return [*lines, "当日持仓合计暂无。"]
    lines += [
        "| 席位 | 多单 | 空单 | 净持仓 | 多单增减 | 空单增减 | 净增减 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for row in rows:
        lines.append(
            f"| {row['scope']} | {row['long']:,} | {row['short']:,} | {row['net']:+,} | "
            f"{row['long_change']:+,} | {row['short_change']:+,} | {row['net_change']:+,} |"
        )
    return lines


def futures_comparison_table(rows: list[dict[str, Any]]) -> list[str]:
    lines = [
        "### 最近5个交易日持仓与标的指数涨跌",
        "",
        (
            "指数涨跌幅以该日收盘价相对上一交易日收盘价计算。净持仓为多单减空单，"
            "净增减为榜单上的多单增减减去空单增减，单位为手。"
        ),
        "",
        (
            "| 交易日 | 期货品种 | 标的指数 | 指数涨跌幅 | 中信期货代客净持仓 | "
            "中信期货代客净增减 | 其他机构净持仓 | 其他机构净增减 |"
        ),
        "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for row in rows:
        change = row["index_change_pct"]
        index_return = f"{change:+.2f}%" if change is not None else "暂无"
        positions = row["positions"]
        holdings = (
            [
                f"{group[field]:+,}"
                for group in positions
                for field in ("net", "net_change")
            ]
            if positions is not None
            else ["暂无"] * 4
        )
        lines.append(
            f"| {row['trade_date']} | {row['variety']} | {BENCHMARKS[row['index_code']]} | "
            f"{index_return} | " + " | ".join(holdings) + " |"
        )
    return lines


def futures_frequency_table(rows: list[dict[str, Any]]) -> list[str]:
    def frequency(counts: dict[str, int]) -> str:
        total = sum(counts.values())
        if not total:
            return "暂无样本"
        outcomes = [("up", "涨"), ("down", "跌")]
        if counts["flat"]:
            outcomes.append(("flat", "平"))
        return " · ".join(
            f"{label} {counts[key] / total:.1%}（{counts[key]}/{total}）"
            for key, label in outcomes
        )

    directions = {1: "净增", -1: "净减", 0: "持平"}
    scopes = {
        "中信期货代客合计": "中信期货代客",
        "其他机构合计": "其他上榜机构",
    }
    lines = [
        "### 净持仓变化与下一交易日指数涨跌频率",
        "",
        (
            "合并 IF、IC、IM、IH 的五日记录。每条记录匹配同一标的指数在下一交易日的涨跌，"
            "分母为满足持仓条件且截至报告日已有次日收盘结果的记录数。"
            "同日的不同指数可能联动，五日频率仅供参考。"
        ),
        "",
        "| 净持仓变化 | 下一交易日指数涨跌 |",
        "| --- | --- |",
    ]
    for row in rows:
        condition = "、".join(
            f"{scopes.get(item['scope'], item['scope'])}{directions[item['direction']]}"
            for item in row["conditions"]
        ) or "全部指数记录（基准）"
        lines.append(f"| {condition} | {frequency(row['next_session'])} |")
    return lines


def benchmark_sections(tracking: dict[str, Any]) -> list[str]:
    def percent(value: float | None) -> str:
        return f"{value:+.2f}%" if value is not None else "暂无"

    lines = [
        "## 宽基指数涨跌幅",
        "",
        "| 5日排名 | 指数 | 近5日涨跌幅 | 20日排名 | 指数 | 近20日涨跌幅 |",
        "| ---: | --- | ---: | ---: | --- | ---: |",
    ]
    ranks = tracking["index_rankings"]
    for rank, (short, long) in enumerate(zip(ranks["5"], ranks["20"]), start=1):
        short_rank = rank if short["percent"] is not None else "—"
        long_rank = rank if long["percent"] is not None else "—"
        lines.append(
            f"| {short_rank} | {short['name']} | {percent(short['percent'])} | "
            f"{long_rank} | {long['name']} | {percent(long['percent'])} |"
        )
    lines.extend(
        [
            "",
            "## “国家队”宽基ETF份额观察",
            "",
            "**备注** 交易所接口已改为次日上午公布当日ETF份额数据，见明日早评更新。",
        ]
    )
    return lines


def wechat_article_shell(title: str, article: str) -> str:
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{escape(title)}</title></head>
<body style="margin:0;background:#f3f6fa;">
<div style="max-width:760px;margin:auto;padding:12px 16px;font-family:system-ui,sans-serif;">
  <button type="button" id="copy" style="padding:8px 14px;cursor:pointer;">复制正文</button>
  <span id="copy-status" role="status" style="font-size:13px;margin-left:8px;"></span>
</div>
{article}
<script>
document.getElementById('copy').addEventListener('click', () => {{
  const selection = window.getSelection();
  const range = document.createRange();
  range.selectNodeContents(document.getElementById('article'));
  selection.removeAllRanges();
  selection.addRange(range);
  let copied = false;
  try {{ copied = document.execCommand('copy'); }} catch {{}}
  document.getElementById('copy-status').textContent = copied ? '正文已复制' : '正文已选中，请按 Ctrl+C 或 ⌘C';
}});
</script>
</body></html>"""


def daily_wechat_html(lines: list[str], png: bytes) -> str:
    def inline(value: str) -> str:
        return re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", escape(value))

    def table_row(line: str, heading: bool) -> str:
        tag = "th" if heading else "td"
        fill = "background:#edf3fb;font-weight:600;" if heading else ""
        cells = "".join(
            f'<{tag} style="border:1px solid #d9e2ee;padding:6px 4px;{fill}">'
            f"{inline(cell.strip())}</{tag}>"
            for cell in line.strip("|").split("|")
        )
        return f"<tr>{cells}</tr>"

    sections = []
    table = False
    for line in [*lines, ""]:
        if line.startswith("|"):
            if not table:
                sections.append('<table style="border-collapse:collapse;width:100%;font-size:12px;margin:10px 0 16px;table-layout:fixed;overflow-wrap:anywhere;">')
            if not re.fullmatch(r"[|\s:\-]+", line):
                sections.append(table_row(line, heading=not table))
            table = True
            continue
        if table:
            sections.append("</table>")
            table = False
        if line == RISK_NOTICE:
            sections.append(f'<p style="padding:12px;background:#fff6e5;color:#6b4a10;font-size:13px;">{inline(line)}</p>')
        elif line.startswith("#"):
            marker, title = line.split(" ", 1)
            level = len(marker)
            size = {1: 26, 2: 20, 3: 16}[level]
            sections.append(f'<h{level} style="margin:22px 0 9px;color:#173354;font-size:{size}px;line-height:1.45;">{inline(title)}</h{level}>')
        elif line:
            sections.append(f'<p style="margin:8px 0 14px;">{inline(line)}</p>')
            if line == BUFFETT_NOTE:
                sections.append(buffett_chart_html(png))
    article = "\n".join(sections)
    wrapped = (
        '<section id="article" style="box-sizing:border-box;max-width:760px;'
        "margin:auto;padding:18px 16px 30px;background:#fff;color:#26344a;"
        "font-family:system-ui,'PingFang SC','Microsoft YaHei',sans-serif;"
        f'font-size:15px;line-height:1.75;">\n{article}\n</section>'
    )
    return wechat_article_shell("公众号版 A 股收盘日报", wrapped)


def daily_report(directory: Path, report: dict[str, Any]) -> list[Path]:
    stem = directory / f"daily-{report['trade_date']}"
    paths = [stem.with_suffix(".json"), stem.with_suffix(".md")]
    write_bytes(
        paths[0],
        (
            json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        ).encode(),
    )

    def display(value: float | None) -> str:
        if value is None:
            return "暂无"
        return f"{value:,}" if isinstance(value, int) else f"{value:,.2f}"

    metrics = report["metrics"]
    previous = report["previous_session"] or {}
    turnover = metrics["total_turnover_cny"]
    turnover_text = "暂无" if turnover is None else f"{turnover / 1e12:.2f}万亿"
    previous_turnover = (
        None if metrics["missing_turnover"] else previous.get("turnover_cny")
    )
    comparison = turnover_change(turnover, previous_turnover)
    limits = report["closing_limits"]
    breadth = (
        f"上涨{metrics['advancing']:,}家，下跌{metrics['declining']:,}家"
        f"，平盘{metrics['unchanged']:,}家"
    )
    middle = metrics["median_return_pct"]
    median_return = "暂无" if middle is None else f"{middle:.2f}%"
    limit_summary = (
        "涨停、跌停家数暂无"
        if limits is None
        else f"涨停{limits['up']:,}家，跌停{limits['down']:,}家"
    )
    overview = (
        f"今天A股成交量{turnover_text}，{comparison}，"
        f"涨跌幅中位数{median_return}，{breadth}，{limit_summary}。"
    )
    lines = [
        RISK_NOTICE,
        "",
        f"# {report['trade_date']} A股收盘日报",
        "",
        overview,
    ]
    if (valuation := report.get("valuation")) is not None:
        lines.extend(
            [
                "",
                "## 市场估值锚",
                "",
                *valuation_tables(
                    valuation, report.get("stock_groups", {}), report["trade_date"]
                ),
            ]
        )
    if (tracking := report.get("benchmark_tracking")) is not None:
        lines.extend(["", *benchmark_sections(tracking)])
    if "futures_positions" in report:
        lines.extend(
            [
                "",
                "## 股指期货持仓",
                "",
                *futures_position_table(report["futures_positions"]),
            ]
        )
        if history := report.get("futures_positions_history"):
            lines.extend(["", *futures_comparison_table(history)])
        if frequencies := report.get("futures_position_frequencies"):
            lines.extend(["", *futures_frequency_table(frequencies)])
    if report["watchlist"]:
        lines.extend(["", "## 自选股", ""])
    for row in report["watchlist"]:
        if row.get("missing"):
            lines.append(f"- {row['symbol']} · 快照缺失")
        else:
            lines.append(
                f"- {row['symbol']} {row['name']} · 收盘价（元）{display(row['close_cny'])}"
                f" · 涨跌幅（%）{display(row['change_pct'])}"
                f" · 成交量（股）{display(row['volume_shares'])}"
            )
    write_bytes(paths[1], ("\n".join(lines) + "\n").encode())
    png = buffett_trend_png(report.get("buffett_trend", {}))
    html_path = stem.with_suffix(".html")
    write_bytes(html_path, daily_wechat_html(lines, png).encode())
    paths.append(html_path)
    return paths


def volume_chart(
    directory: Path, symbol: str | None, points: list[VolumePoint]
) -> list[Path]:
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    title = symbol or "SH/SZ/BJ A-shares"
    stem = (
        directory
        / f"volume-{symbol or 'market'}-{points[-1]['trade_date']}-{len(points)}"
    )
    paths = [stem.with_suffix(".csv"), stem.with_suffix(".png")]

    csv_file = io.StringIO(newline="")
    writer = csv.DictWriter(
        csv_file, fieldnames=["trade_date", "volume_shares", "source"]
    )
    writer.writeheader()
    writer.writerows(points)

    fig = Figure(figsize=(9, 4.5), layout="constrained")
    canvas = FigureCanvasAgg(fig)
    axes = fig.subplots()
    observed = {
        i: value
        for i, point in enumerate(points)
        if (value := point["volume_shares"]) is not None
    }
    missing = [i for i, point in enumerate(points) if point["volume_shares"] is None]
    scale, unit = (1e9, "billion shares") if symbol is None else (1e6, "million shares")
    axes.bar(
        list(observed), [value / scale for value in observed.values()], color="#206b8a"
    )
    if missing:
        axes.scatter(
            missing,
            [0] * len(missing),
            marker="x",
            color="#9b441f",
            label="Missing",
            zorder=3,
        )
        axes.legend(frameon=False)
    step = max(1, len(points) // 10)
    ticks = sorted({*range(0, len(points), step), len(points) - 1})
    axes.set_xticks(
        ticks, [points[i]["trade_date"] for i in ticks], rotation=35, ha="right"
    )
    axes.set_title(f"{title}  |  Trading volume over {len(points)} sessions")
    axes.set_ylabel(unit)
    axes.grid(axis="y", alpha=0.2)
    axes.set_axisbelow(True)
    png = io.BytesIO()
    canvas.print_png(png)
    write_bytes(paths[0], csv_file.getvalue().encode())
    write_bytes(paths[1], png.getvalue())
    return paths
