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
HUIJIN_TABLE_ORDER = {
    code: index
    for index, code in enumerate((
        "510300", "510310", "510330", "159919",  # 沪深300
        "159915", "588080", "512100", "510500", "512500",  # 创业板、科创50、中证1000、中证500
        "510050", "510180",  # 上证50、上证180
    ))
}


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


def prune_old_daily_reports(
    directory: Path, keep_date: date
) -> list[Path]:
    """Delete daily-report files older than the latest report date.

    Only ``daily-YYYY-MM-DD.{html,md,json,png}`` files are touched;
    morning/huijin/other reports and data files are never removed.
    """
    removed = []
    for path in directory.iterdir() if directory.exists() else ():
        if path.suffix not in {".md", ".json", ".html", ".png"}:
            continue
        match = re.fullmatch(r"daily-(\d{4}-\d{2}-\d{2})", path.stem)
        if match is None:
            continue
        try:
            report_date = date.fromisoformat(match[1])
        except ValueError:
            continue
        if report_date < keep_date:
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
    return f"""<h2 style="margin:24px 0 8px;font-size:18px;">{BUFFETT_TITLE}</h2>
    <p><strong>{escape(buffett_summary(report['buffett_indicator']))}</strong></p>
    <p style="font-size:13px;color:#5d6670;">{BUFFETT_NOTE}</p>
    {buffett_chart_html(buffett_trend_png(report.get('buffett_trend', {})))}"""


def buffett_report(directory: Path, report: dict[str, Any]) -> list[Path]:
    report_date = report["report_date"]
    path = directory / f"buffett-{report_date}.html"
    title = f"{report_date} {BUFFETT_TITLE}"
    article = f"""<div id="article" style="max-width:760px;margin:auto;padding:28px 22px;background:#fff;box-sizing:border-box;color:#20242a;font-family:system-ui,sans-serif;line-height:1.75;">
    <h1 style="margin:0 0 8px;font-size:28px;">特色数据汇总</h1>
    <p style="margin:0;color:#5d6670;font-size:13px;">交易日期 {escape(report_date)}</p>
    {buffett_html(report)}
    <p style="margin-top:24px;color:#5d6670;font-size:13px;">{escape(RISK_NOTICE.strip("*"))}</p>
  </div>"""
    write_bytes(path, wechat_article_shell(title, article).encode())
    return [path]


def buffett_trend_png(trend: dict[str, Any], *, chinese: bool = False) -> bytes:
    closes = trend.get("sse_closes", {})
    ratios = trend.get("ratios", [])
    if len(closes) < 2 or len(ratios) < 2:
        return b""

    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.dates import AutoDateLocator, DateFormatter
    from matplotlib.figure import Figure
    from matplotlib.ticker import FuncFormatter, PercentFormatter

    figure = Figure(
        figsize=(7.2, 4.4 if chinese else 3.5),
        dpi=170,
        layout="constrained",
        facecolor="white",
    )
    axis = figure.subplots()
    right = axis.twinx()
    blue, orange = "#2458a6", "#a14a16"
    family = None
    if chinese:
        from .douyin import chinese_font

        family = chinese_font()
    dates = sorted(closes)
    axis.plot([date.fromisoformat(day) for day in dates], [closes[day] for day in dates],
              color=blue, linewidth=1.3)
    right.plot([date.fromisoformat(row["date"]) for row in ratios],
               [row["percent"] for row in ratios], color=orange,
               linewidth=1.5, marker="o", markersize=2.6)
    axis.set_ylabel(
        "上证指数（点）" if chinese else "SSE Composite (points)",
        color=blue, fontfamily=family,
    )
    right.set_ylabel(
        "A股市值 / GDP" if chinese else "A-share market cap / GDP",
        color=orange, fontfamily=family,
    )
    right.yaxis.set_major_formatter(PercentFormatter(100, decimals=0))
    axis.yaxis.set_major_formatter(
        FuncFormatter(lambda value, _pos: f"{value:g}"))
    axis.tick_params(axis="y", colors=blue)
    right.tick_params(axis="y", colors=orange)
    locator = AutoDateLocator(minticks=4, maxticks=6)
    axis.xaxis.set_major_locator(locator)
    axis.xaxis.set_major_formatter(DateFormatter("%Y-%m"))
    axis.set_xlim(date.fromisoformat(dates[0]), date.fromisoformat(dates[-1]))
    axis.grid(axis="y", color="#e2e8f0", linewidth=0.7)
    axis.set_title(
        "上证指数与A股资产证券化率" if chinese
        else "SSE Composite and A-share Buffett Indicator",
        loc="left", fontfamily=family,
    )
    png = io.BytesIO()
    canvas = FigureCanvasAgg(figure)
    if family:
        # Tick labels only exist after the first draw with the date locator applied.
        canvas.draw()
        for tick_axis in (axis.xaxis, axis.yaxis, right.yaxis):
            for label in tick_axis.get_ticklabels():
                label.set_fontfamily(family)
    canvas.print_png(png)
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


def metric_with_unit(value: float | None, unit: str) -> str:
    return "暂无" if value is None else f"{value:.2f}{unit}"


def valuation_tables(valuation: dict[str, Any], trade_date: str) -> list[str]:
    lines = [
        "### 指数估值",
        "",
        "| 指数 | 滚动市盈率 | PE日期 | 近5年分位 | 近10年分位 | 样本起始 | 股息率 | 股息率日期 |",
        "| --- | ---: | --- | ---: | ---: | --- | ---: | --- |",
    ]
    for index in valuation["indices"]:
        lines.append(
            f"| {index['name']} | {metric_with_unit(index.get('pe_ttm'), '倍')} | "
            f"{index.get('pe_date') or '—'} | "
            f"{metric_with_unit(index.get('pe_percentile_5y'), '%')} | "
            f"{metric_with_unit(index.get('pe_percentile_10y'), '%')} | "
            f"{index.get('pe_history_start') or '—'} | "
            f"{metric_with_unit(index.get('dividend_yield_pct'), '%')} | "
            f"{index.get('dividend_date') or '—'} |"
        )
    lines.extend(
        [
            "",
            "分位为当前市盈率在近5年/近10年历史读数中的位置，样本不足10年的指数"
            "按样本起始至今计算；市盈率取本地库中证指数官方滚动市盈率"
            "（创业板指数、深证成指为乐咕乐股日频滚动市盈率；深证成指本地"
            "历史缺失时取国证指数当期公布值，分位样本不足留空），"
            "股息率为中证指数当期公布值，无公布值的指数留空。",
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
            "", "## 汇金持仓估算", "",
            huijin_waterline_text(waterline, report_date=report["report_date"]), "",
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
    html_title = f"中央汇金（国家队）宽基ETF份额跟踪（{report['report_date']}）"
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


def huijin_waterline_text(waterline: dict[str, Any], *, report_date: str | None = None) -> str:
    def chinese_date(value: str) -> str:
        day = date.fromisoformat(value)
        return f"{day.year} 年 {day.month} 月 {day.day} 日"

    target = waterline["target_date"]
    prefix = ""
    if target and report_date:
        prefix = "截至今日，" if target == report_date else "截至上一交易日，"
    rows = waterline["rows"]
    years = {row["baseline_date"][:4] for row in rows}
    ends = {row["estimate_date"] for row in rows if row["estimate_date"]}
    if not years:
        lead = prefix + "暂无已发布并可用于计算的汇金具名持仓。"
    else:
        baseline = f"{next(iter(years))} 年末" if len(years) == 1 else "各只 ETF 基准年末"
        start = f"{prefix}以年报披露的 {baseline}汇金持有量为起点，"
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
    for row in sorted(
        rows, key=lambda row: HUIJIN_TABLE_ORDER.get(row["code"], len(HUIJIN_TABLE_ORDER))
    ):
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


def huijin_estimate_html(waterline: dict[str, Any], *, report_date: str | None = None) -> str:
    lead = huijin_waterline_text(waterline, report_date=report_date)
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
    return huijin_estimate_html(waterline, report_date=report_date)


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


def huijin_report(directory: Path, report: dict[str, Any]) -> list[Path]:
    stem = directory / f"huijin-{report['report_date']}"
    target = report.get("huijin_waterline", {}).get("target_date")
    json_path, html_path = stem.with_suffix(".json"), stem.with_suffix(".html")
    write_bytes(
        json_path,
        (
            json.dumps(public_huijin_report(report), ensure_ascii=False, indent=2, allow_nan=False)
            + "\n"
        ).encode(),
    )

    article = f"""<div id="article" style="max-width:760px;margin:0 auto;background:#ffffff;padding:28px 22px 36px;box-sizing:border-box;color:#20242a;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI','PingFang SC','Microsoft YaHei',sans-serif;line-height:1.75;">
    <h1 style="margin:0 0 8px;font-size:28px;line-height:1.35;color:#171b20;">中央汇金（国家队）宽基ETF份额跟踪</h1>
    <p style="margin:0 0 22px;color:#7a828c;font-size:13px;">
      报告日期 {escape(report["report_date"])} · 份额日期 {escape(target or "待核对")}
    </p>
    <div style="height:1px;background:#e1e5e9;margin-bottom:24px;"></div>
    {morning_huijin_html(report["report_date"], report.get("huijin_waterline"))}
    {huijin_trends_html(report.get("huijin_trends", []))}
    <p style="margin:26px 0 0;padding-top:16px;border-top:1px solid #e1e5e9;color:#8a929b;font-size:12px;">
      数据来源：上海证券交易所、深圳证券交易所每日夜间公开的ETF份额数据。
    </p>
    <p style="margin:16px 0 0;color:#334155;">{escape(HUIJIN_CLOSING_NOTE)}</p>
    <div style="padding:13px 16px;background:#fff8e6;border-left:4px solid #c58b2a;color:#6b4a10;font-size:14px;margin-top:24px;">
      <strong>股市有风险，投资需谨慎。</strong>本文仅提供客观数据参考，不构成任何投资建议。
    </div>
  </div>"""
    html = wechat_article_shell(
        f'{report["report_date"]} 中央汇金（国家队）宽基ETF份额跟踪', article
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
            f"| {row['scope']} | {row['long']} | {row['short']} | {row['net']:+} | "
            f"{row['long_change']:+} | {row['short_change']:+} | {row['net_change']:+} |"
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
                f"{group[field]:+}"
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

    ranks = tracking["index_rankings"]
    by_name: dict[str, dict[str, float | None]] = {}
    for window in ("5", "20", "60"):
        for row in ranks.get(window, []):
            by_name.setdefault(row["name"], {})[window] = row["percent"]
    shared_leaders = {
        row["name"] for row in ranks.get("5", [])[:3]
        if row["percent"] is not None
    } & {
        row["name"] for row in ranks.get("20", [])[:3]
        if row["percent"] is not None
    }
    ordered = sorted(
        by_name.items(),
        key=lambda item: (
            item[1].get("20") is not None,
            item[1].get("20") or 0.0,
        ),
        reverse=True,
    )
    lines = [
        "## 宽基指数涨跌幅",
        "",
        "按近20日涨跌幅从高到低排序，看最近资金更关注哪类宽基；"
        "近5日与近20日同时排进前三的指数加粗标红。",
        "",
        "| 20日排名 | 指数 | 近5日 | 近20日 | 近60日 |",
        "| ---: | --- | ---: | ---: | ---: |",
    ]
    for rank, (name, values) in enumerate(ordered, start=1):
        label = f"**{name}**" if name in shared_leaders else name
        shown_rank = rank if values.get("20") is not None else "—"
        lines.append(
            f"| {shown_rank} | {label} | {percent(values.get('5'))} | "
            f"{percent(values.get('20'))} | {percent(values.get('60'))} |"
        )
    lines.extend(
        [
            "",
            "涨跌幅为价格指数收盘点位变化，不含股息。",
            "",
            "## “国家队”宽基ETF份额观察",
            "",
            "**备注** 交易所接口已改为凌晨前公布当日ETF份额数据，明早的文章会跟踪国家队宽基ETF持仓。",
        ]
    )
    return lines


def futures_basis_section(basis: dict[str, Any] | None) -> list[str]:
    if not basis or not basis.get("rows"):
        note = (basis or {}).get("note") or "数据暂无。"
        return ["### 期货基差（升贴水）", "", note]
    lines = [
        "### 期货基差（升贴水）",
        "",
        "基差 = 期货主力连续合约收盘价 − 现货指数收盘点位。期货比现货便宜叫贴水，"
        "贴得越深，通常说明拿期货对冲、偏谨慎的资金越多；期货比现货贵叫升水，"
        "短线情绪相对积极。",
        "",
        "| 品种 | 标的指数 | 日期 | 期货收盘 | 指数收盘 | 基差（点） | 基差率 |",
        "| --- | --- | --- | ---: | ---: | ---: | ---: |",
    ]
    for row in basis["rows"]:
        def num(value: float | None, digits: int = 2) -> str:
            return "暂无" if value is None else f"{value:.{digits}f}"

        rate = row.get("basis_pct")
        lines.append(
            f"| {row['contract']} | {row['index_name']} | {row['trade_date']} | "
            f"{num(row.get('close'))} | {num(row.get('index_close'))} | "
            f"{num(row.get('basis'))} | "
            f"{'暂无' if rate is None else f'{rate:+.2f}%'} |"
        )
    lines.extend(["", basis.get("note") or ""])
    return lines


def wechat_article_shell(title: str, article: str) -> str:
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{escape(title)}</title></head>
<body style="margin:0;background:#f5f6f8;">
<div style="box-sizing:border-box;max-width:680px;margin:auto;padding:12px 16px;font-family:system-ui,sans-serif;">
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


def daily_wechat_html(
    lines: list[str], png: bytes, analyses: list[dict[str, Any]] | None = None,
) -> str:
    from .daily_analysis import daily_analysis_png

    analysis_images = {
        item["title"]: b64encode(daily_analysis_png(item)).decode("ascii")
        for item in analyses or [] if item.get("primary")
    }
    title = lines[0].lstrip("# ").strip() if lines else "A股收盘日报"
    return article_html(title, lines, analysis_images, png, eyebrow="")


def daily_title(report: dict[str, Any]) -> str:
    """Feature-led headline naming the report's signature modules."""
    day = date.fromisoformat(str(report["trade_date"]))
    return (
        "每日数据复盘：宽基估值、两融比例、股债利差、股指期货等"
        f"（{day.year}年{day.month}月{day.day}日更新）"
    )


def article_html(
    page_title: str, lines: list[str], analysis_images: dict[str, str], png: bytes = b"",
    *, highlight_changes: bool = False, eyebrow: str = "每日数据复盘",
) -> str:
    navy = "#1d3a5f"
    ink = "#2b2b2b"
    muted = "#8a919c"

    def inline(value: str) -> str:
        return re.sub(
            r"\*\*(.+?)\*\*",
            r'<strong style="color:#161616;font-weight:700;">\1</strong>',
            escape(value),
        )

    def signed(value: str) -> str:
        match = re.fullmatch(r"([+-])([\d.]+)(%| BP)?", value)
        if not match or not float(match[2]):
            return value.lstrip("+-") if match else value
        color = "#c0392b" if match[1] == "+" else "#1e8449"
        return f'<span style="color:{color};font-weight:600;">{value}</span>'

    def table_row(line: str, heading: bool, row_index: int) -> str:
        tag = "th" if heading else "td"
        zebra = "" if heading or row_index % 2 else "background:#f6f8fb;"

        def cell_content(cell: str) -> str:
            raw = cell.strip()
            rendered = inline(raw)
            if re.fullmatch(r"[+-][\d.]+(?:%| BP)?", raw):
                return signed(raw)
            if ranking_table:
                rendered = rendered.replace(
                    '<strong style="color:#161616;font-weight:700;">',
                    '<strong style="color:#c0392b;font-weight:700;">',
                )
            return rendered

        def styled_cell(index: int, cell: str) -> str:
            align = "left" if index == 0 else "right"
            if heading:
                style = (
                    f"background:{navy};color:#fff;font-weight:600;"
                    f"padding:8px 9px;white-space:nowrap;text-align:{align};"
                    "font-size:12.5px;letter-spacing:.02em;"
                )
            else:
                weight = "font-weight:600;color:#1f2a3a;" if index == 0 else ""
                style = (
                    "border-bottom:1px solid #e9edf2;padding:8px 9px;"
                    f"white-space:nowrap;text-align:{align};{zebra}{weight}"
                )
            return f'<{tag} style="{style}">{cell_content(cell)}</{tag}>'

        cells = "".join(
            styled_cell(index, cell)
            for index, cell in enumerate(line.strip("|").split("|"))
        )
        return f"<tr>{cells}</tr>"

    note_prefixes = (
        "图：", "分位为", "涨跌幅为", "涨跌家数与", "口径", "注：",
        "数据来源", "样本", "备注",
    )
    sections = []
    table = False
    ranking_table = False
    row_index = 0
    seen_title = False
    seen_overview = False
    for line in [*lines, ""]:
        if line.startswith("|"):
            if not table:
                ranking_table = line.startswith("| 20日排名 |")
                columns = len(line.strip("|").split("|"))
                min_width = max(320, columns * 84)
                row_index = 0
                sections.append(
                    '<div style="overflow-x:auto;-webkit-overflow-scrolling:touch;'
                    'margin:12px 0 16px;border:1px solid #e3e9f0;border-radius:8px;">'
                    '<table style="border-collapse:collapse;width:100%;'
                    f'min-width:{min_width}px;font-size:13px;line-height:1.5;'
                    'color:#333;">'
                )
            if not re.fullmatch(r"[|\s:\-]+", line):
                sections.append(table_row(line, heading=row_index == 0,
                                          row_index=row_index))
                row_index += 1
            table = True
            continue
        if table:
            sections.append("</table></div>")
            table = False
        if line == RISK_NOTICE:
            sections.append(
                '<p style="margin:26px 0 0;padding:12px 14px;background:#faf7f0;'
                'border:1px solid #efe6d4;border-radius:8px;color:#7a6f57;'
                f'font-size:12.5px;line-height:1.7;">{inline(line)}</p>'
            )
        elif line.startswith("#"):
            marker, title = line.split(" ", 1)
            level = len(marker)
            if level == 1:
                seen_title = True
                eyebrow_html = (
                    '<p style="margin:0 0 8px;color:#2e6da4;font-size:12px;'
                    f'font-weight:700;letter-spacing:.35em;">{escape(eyebrow)}</p>'
                    if eyebrow else ""
                )
                sections.append(
                    eyebrow_html
                    + f'<h1 style="margin:0 0 14px;color:#161616;font-size:21px;'
                    f'line-height:1.45;font-weight:800;">{inline(title)}</h1>'
                    '<p style="margin:0 0 18px;border-bottom:3px solid '
                    f'{navy};width:44px;"></p>'
                )
            elif level == 2:
                sections.append(
                    f'<h2 style="margin:30px 0 12px;padding:0 0 8px;'
                    f'border-bottom:1px solid #dfe6ee;color:{navy};'
                    'font-size:17px;line-height:1.4;font-weight:800;">'
                    f'<span style="color:#2e6da4;">▎</span>{inline(title)}</h2>'
                )
            else:
                sections.append(
                    f'<h3 style="margin:20px 0 8px;color:#2c4a73;'
                    'font-size:15px;line-height:1.45;font-weight:700;">'
                    f'{inline(title)}</h3>'
                )
                if title in analysis_images:
                    sections.append(
                        '<p style="margin:10px 0 14px;"><img style="display:block;'
                        'width:100%;height:auto;border:1px solid #e3e9f0;'
                        'border-radius:8px;" '
                        f'src="data:image/png;base64,{escape(analysis_images[title], quote=True)}" '
                        f'alt="{escape(title, quote=True)}"></p>'
                    )
        elif line:
            plain = line.replace("**", "")
            if seen_title and not seen_overview:
                seen_overview = True
                body = re.sub(
                    r"(\d[\d.]*\s*(?:万亿元|万亿|亿元|%|家)?)",
                    r'<strong style="color:#161616;font-weight:700;">\1</strong>',
                    inline(line),
                )
                sections.append(
                    '<p style="margin:0 0 16px;padding:14px 16px;'
                    'background:#f2f6fb;border-left:4px solid #2e6da4;'
                    f'border-radius:0 8px 8px 0;color:{ink};'
                    f'font-size:15.5px;line-height:1.75;">{body}</p>'
                )
            elif plain.startswith(note_prefixes) or line.startswith("**备注**"):
                sections.append(
                    '<p style="margin:10px 0 16px;padding:10px 12px;'
                    'background:#f7f8fa;border-radius:6px;'
                    f'color:{muted};font-size:12.5px;line-height:1.7;">'
                    f'{inline(line)}</p>'
                )
            else:
                sections.append(
                    f'<p style="margin:9px 0 13px;color:{ink};'
                    f'font-size:15px;line-height:1.78;">{inline(line)}</p>'
                )
                if line == BUFFETT_NOTE:
                    sections.append(buffett_chart_html(png))
    article = "\n".join(sections)
    wrapped = (
        '<section id="article" style="box-sizing:border-box;max-width:680px;'
        "margin:auto;padding:24px 18px 34px;background:#fff;color:#2b2b2b;"
        "font-family:-apple-system,BlinkMacSystemFont,'PingFang SC',"
        "'Hiragino Sans GB','Microsoft YaHei','Noto Sans SC',sans-serif;"
        'font-size:15px;line-height:1.78;word-break:break-word;">\n'
        f"{article}\n</section>"
    )
    return wechat_article_shell(page_title, wrapped)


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
        return f"{value}" if isinstance(value, int) else f"{value:.2f}"

    metrics = report["metrics"]
    previous = report["previous_session"] or {}
    turnover = metrics["total_turnover_cny"]
    turnover_text = "暂无" if turnover is None else f"{turnover / 1e12:.2f}万亿元"
    previous_turnover = (
        None if metrics["missing_turnover"] else previous.get("turnover_cny")
    )
    comparison = turnover_change(turnover, previous_turnover)
    limits = report["closing_limits"]
    breadth = (
        f"上涨{metrics['advancing']}家，下跌{metrics['declining']}家"
        f"，平盘{metrics['unchanged']}家"
    )
    middle = metrics["median_return_pct"]
    median_return = "暂无" if middle is None else f"{middle:.2f}%"
    limit_summary = (
        "涨停、跌停家数暂无"
        if limits is None
        else f"涨停{limits['up']}家，跌停{limits['down']}家"
    )
    overview = (
        f"今天A股成交量{turnover_text}，{comparison}。"
        f"个股涨跌幅中位数{median_return}，{breadth}，{limit_summary}。"
    )
    from .daily_modules import MARGIN_INTRO

    modules = report.get("daily_modules") or {}
    analyses = [
        modules[key] for key in ("erp", "margin", "copper_oil")
        if isinstance(modules.get(key), dict)
    ] or report.get("market_analysis", [])

    def analysis_section(key: str, heading: str) -> list[str]:
        item = modules.get(key)
        if not isinstance(item, dict):
            return []
        body = item["markdown"].split("\n", 1)[1].strip().splitlines()
        return ["", f"## {heading}", "", f"### {item['title']}", "", *body]

    lines = [
        f"# {daily_title(report)}",
        "",
        overview,
        "",
    ]
    valuation = report.get("valuation")
    if valuation is not None:
        if modules.get("valuation_indices"):
            valuation = {**valuation, "indices": modules["valuation_indices"]}
        lines.extend(
            [
                "## 市场估值锚",
                "",
                *valuation_tables(valuation, report["trade_date"]),
            ]
        )
    lines.extend(analysis_section("erp", "股债性价比"))
    if (tracking := report.get("benchmark_tracking")) is not None:
        lines.extend(["", *benchmark_sections(tracking)])
    margin = modules.get("margin")
    if isinstance(margin, dict):
        body = margin["markdown"].split("\n", 1)[1].strip().splitlines()
        lines.extend([
            "", "## 两融数据", "", MARGIN_INTRO, "",
            f"### {margin['title']}", "", *body,
        ])
    lines.extend(["", "## 股指期货数据", ""])
    lines.extend(futures_basis_section(modules.get("futures_basis")))
    if "futures_positions" in report:
        lines.extend(
            [
                "",
                "### 股指期货持仓",
                "",
                *futures_position_table(report["futures_positions"]),
            ]
        )
        if history := report.get("futures_positions_history"):
            lines.extend(["", *futures_comparison_table(history)])
        if frequencies := report.get("futures_position_frequencies"):
            lines.extend(["", *futures_frequency_table(frequencies)])
    lines.extend(analysis_section("copper_oil", "铜油比与巴菲特指数"))
    if valuation is not None and "buffett_indicator" in valuation:
        lines.extend([
            "", f"### {BUFFETT_TITLE}", "",
            f"**{buffett_summary(valuation['buffett_indicator'])}**", "",
            BUFFETT_NOTE,
        ])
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
    lines.extend(["", RISK_NOTICE])
    write_bytes(paths[1], ("\n".join(lines) + "\n").encode())
    png = buffett_trend_png(report.get("buffett_trend", {}))
    html_path = stem.with_suffix(".html")
    write_bytes(html_path, daily_wechat_html(lines, png, analyses).encode())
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
