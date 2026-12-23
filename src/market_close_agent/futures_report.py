"""Standalone IH/IF/IC/IM position report with three-year comparison charts."""

import json
import logging
from base64 import b64encode
from datetime import date, datetime, timedelta
from html import escape
from io import BytesIO
from pathlib import Path
from typing import Any

import akshare as ak
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.dates import DateFormatter, MonthLocator
from matplotlib.figure import Figure

from .cffex import FUTURES_INDEX_CODES, VARIETIES, RankPosition, aggregate_positions, parse_rank_table
from .douyin import chinese_font
from .models import DataUnavailable, compact
from .outputs import RISK_NOTICE, prune_reports, wechat_article_shell, write_bytes
from .service import CLOSE_READY, MarketService

LOG = logging.getLogger(__name__)
HISTORY_YEARS = 3
VARIETY_LABELS = {
    "IH": "上证50",
    "IF": "沪深300",
    "IC": "中证500",
    "IM": "中证1000",
}
INDEX_COLOR = "#1761C1"
CITIC_COLOR = "#B42318"
OTHER_COLOR = "#996011"


def three_years_before(day: date) -> date:
    return day.replace(year=day.year - HISTORY_YEARS, day=28 if (day.month, day.day) == (2, 29) else day.day)


def signed_hands(value: int | None) -> str:
    return "暂无" if value is None else f"{value:+,}"


def signed_pct(value: float | None) -> str:
    return "暂无" if value is None else f"{value:+.2f}%"


def _cached_ranks(service: MarketService, day: str, variety: str) -> list[RankPosition] | None:
    cached = service.store.get("cffex_ranks", f"{day}:{variety}")
    if not cached:
        return None
    return [RankPosition(*row) for row in cached]


def _store_ranks(service: MarketService, day: str, variety: str, ranks: list[RankPosition]) -> None:
    service.store.put("cffex_ranks", f"{day}:{variety}", ranks)


def load_session_ranks(
    service: MarketService, day: date, refresh: bool
) -> dict[str, list[RankPosition]]:
    key = day.isoformat()
    loaded: dict[str, list[RankPosition]] = {}
    missing = []
    for variety in VARIETIES:
        cached = None if refresh else _cached_ranks(service, key, variety)
        if cached:
            loaded[variety] = cached
        else:
            missing.append(variety)
    if not missing:
        return loaded
    try:
        frame = service.providers.transport.call(
            "cffex",
            lambda: ak.futures_rank_table_cffex(
                date=compact(day), symbols=",".join(missing)
            ),
        )
        for variety in list(missing):
            try:
                ranks = parse_rank_table(frame, day, variety)
            except DataUnavailable as error:
                LOG.warning("CFFEX table ranks unavailable for %s %s: %s", key, variety, error)
                continue
            _store_ranks(service, key, variety, ranks)
            loaded[variety] = ranks
            missing.remove(variety)
    except DataUnavailable as error:
        LOG.warning("CFFEX table unavailable for %s: %s", key, error)
    for variety in missing:
        ranks = service.cached_daily_data(
            "cffex_ranks",
            f"{key}:{variety}",
            lambda variety=variety: service.providers.futures_ranks(day, variety),
            True,
        )
        if ranks:
            loaded[variety] = [RankPosition(*row) for row in ranks]
    return loaded


def session_complete(ranks: dict[str, list[RankPosition]]) -> bool:
    return all(variety in ranks and ranks[variety] for variety in VARIETIES)


def resolve_report_day(
    service: MarketService, now: datetime, requested: date | None, refresh: bool
) -> tuple[date, list[str]]:
    if requested and requested > now.date():
        raise DataUnavailable("报告日期不能晚于今天")
    cutoff = now.date() if now.time() >= CLOSE_READY else now.date() - timedelta(days=1)
    end = min(requested or cutoff, cutoff)
    sessions = [
        day for day in service.sessions(end, now.date()) if day <= end.isoformat()
    ]
    if not sessions:
        raise DataUnavailable(f"交易日历未覆盖 {end}")
    for session in reversed(sessions):
        day = date.fromisoformat(session)
        ranks = load_session_ranks(service, day, refresh and day == end)
        if session_complete(ranks):
            if day != (requested or end):
                LOG.warning("Futures ranks incomplete for %s, using %s", requested or end, day)
            return day, sessions
        if requested is not None:
            raise DataUnavailable(f"{requested} 的 IH、IF、IC、IM 持仓排名尚未齐全")
    raise DataUnavailable("最近交易日的股指期货持仓排名尚未齐全")


def index_closes(
    service: MarketService, start: date, end: date
) -> dict[str, dict[str, float]]:
    closes = {}
    for variety, code in FUTURES_INDEX_CODES.items():
        try:
            prices = service.providers.index_closes(code, start, end)
        except DataUnavailable as error:
            LOG.warning("Index closes unavailable for %s: %s", code, error)
            prices = {}
        if end.isoformat() not in prices:
            try:
                quotes = service.providers.index_quotes(end)
            except DataUnavailable as error:
                LOG.warning("Live index quotes unavailable for %s: %s", end, error)
                quotes = {}
            if code in quotes:
                prices = {**prices, end.isoformat(): quotes[code]}
        closes[variety] = prices
    return closes


def build_history(
    service: MarketService,
    sessions: list[str],
    report_day: date,
    refresh: bool,
) -> dict[str, Any]:
    start = three_years_before(report_day)
    window = [day for day in sessions if start.isoformat() <= day <= report_day.isoformat()]
    if not window or window[-1] != report_day.isoformat():
        raise DataUnavailable(f"交易日历未覆盖报告日 {report_day}")
    LOG.info("Loading CFFEX ranks for %s sessions through %s", len(window), report_day)
    closes = index_closes(service, start - timedelta(days=10), report_day)
    history = {variety: [] for variety in VARIETIES}
    missing_days = []
    for index, session in enumerate(window, start=1):
        day = date.fromisoformat(session)
        ranks = load_session_ranks(service, day, refresh and day == report_day)
        if index == 1 or index == len(window) or index % 40 == 0:
            LOG.info("CFFEX ranks progress %s/%s (%s)", index, len(window), session)
        if not session_complete(ranks):
            missing_days.append(session)
            continue
        previous = window[index - 2] if index > 1 else None
        for variety in VARIETIES:
            groups = {row["scope"]: row for row in aggregate_positions(ranks[variety])}
            close = closes[variety].get(session)
            prev_close = closes[variety].get(previous) if previous else None
            change = (
                (close / prev_close - 1) * 100
                if close is not None and prev_close
                else None
            )
            history[variety].append({
                "trade_date": session,
                "index_close": close,
                "index_change_pct": change,
                "citic": groups["中信期货代客合计"],
                "other": groups["其他机构合计"],
            })
    latest = {}
    for variety in VARIETIES:
        rows = history[variety]
        if not rows or rows[-1]["trade_date"] != report_day.isoformat():
            raise DataUnavailable(f"{report_day} 的 {variety} 持仓或指数数据不完整")
        latest[variety] = rows[-1]
    return {
        "schema_version": 1,
        "report_date": report_day.isoformat(),
        "history_start": window[0],
        "history_years": HISTORY_YEARS,
        "missing_days": missing_days,
        "latest": latest,
        "history": history,
        "source": "中国金融期货交易所会员持仓排名；指数收盘来自腾讯、新浪或中证指数",
    }


def futures_chart_png(variety: str, rows: list[dict[str, Any]]) -> bytes:
    fonts = [*chinese_font(), "DejaVu Sans"]
    figure = Figure(figsize=(7.2, 4.6), dpi=160, layout="constrained", facecolor="white")
    axis = figure.subplots()
    right = axis.twinx()
    days = [date.fromisoformat(row["trade_date"]) for row in rows]
    index_days = [day for day, row in zip(days, rows) if row["index_close"] is not None]
    index_values = [row["index_close"] for row in rows if row["index_close"] is not None]
    lines = []
    if index_days:
        lines += axis.plot(index_days, index_values, color=INDEX_COLOR, lw=1.5, label=f"{VARIETY_LABELS[variety]}收盘")
        axis.scatter(index_days[-1], index_values[-1], color=INDEX_COLOR, s=16, zorder=3)
    lines += right.plot(
        days, [row["citic"]["net"] for row in rows],
        color=CITIC_COLOR, lw=1.4, label="中信期货代客净持仓",
    )
    lines += right.plot(
        days, [row["other"]["net"] for row in rows],
        color=OTHER_COLOR, lw=1.4, label="其他机构净持仓",
    )
    axis.set_ylabel("指数点位", color=INDEX_COLOR, fontfamily=fonts)
    right.set_ylabel("净持仓（手）", color="#334155", fontfamily=fonts)
    axis.tick_params(axis="y", colors=INDEX_COLOR)
    axis.spines["top"].set_visible(False)
    right.spines["top"].set_visible(False)
    if len(days) >= 8:
        axis.xaxis.set_major_locator(MonthLocator(interval=6))
        axis.xaxis.set_major_formatter(DateFormatter("%Y-%m"))
    else:
        axis.xaxis.set_major_formatter(DateFormatter("%m-%d"))
    axis.grid(axis="y", color="#E2E8F0", lw=0.7)
    axis.set_title(
        f"{variety} {VARIETY_LABELS[variety]}：净持仓与指数",
        loc="left", fontfamily=fonts, fontsize=12,
    )
    figure.legend(
        lines, [line.get_label() for line in lines],
        loc="outside lower center", ncol=2, frameon=False,
        prop={"family": fonts, "size": 9},
    )
    for target in (axis, right):
        for label in [*target.get_xticklabels(), *target.get_yticklabels()]:
            label.set_fontfamily(fonts)
    output = BytesIO()
    FigureCanvasAgg(figure).print_png(output)
    return output.getvalue()


def variety_summary(variety: str, row: dict[str, Any]) -> str:
    return (
        f"{variety}（{VARIETY_LABELS[variety]}）当日指数{signed_pct(row['index_change_pct'])}，"
        f"中信期货代客净持仓 {signed_hands(row['citic']['net'])} 手，"
        f"较上日 {signed_hands(row['citic']['net_change'])} 手；"
        f"其他机构净持仓 {signed_hands(row['other']['net'])} 手，"
        f"较上日 {signed_hands(row['other']['net_change'])} 手。"
    )


def futures_markdown(report: dict[str, Any]) -> str:
    lines = [
        f"# {report['report_date']} 股指期货持仓观察",
        "",
        (
            f"统计 IH、IF、IC、IM 有效近月和远月合约。"
            f"中信指中信期货代客席位，历史榜单上的“中信期货”“中信期货(经纪)”按同一口径计入。"
            f"其他机构为中金所榜单上除中信期货外的会员。"
            f"净持仓为多单减空单，净增减为多单增减减空单增减，单位为手。"
            f"下图对照过去约 {report['history_years']} 年的净持仓与标的指数收盘。"
        ),
        "",
        "## 当日摘要",
        "",
    ]
    for variety in VARIETIES:
        lines.append(f"- {variety_summary(variety, report['latest'][variety])}")
    if report["missing_days"]:
        lines.extend([
            "",
            f"历史样本中有 {len(report['missing_days'])} 个交易日排名缺失，图中按已取得的交易日连接。",
        ])
    for variety in VARIETIES:
        row = report["latest"][variety]
        lines.extend([
            "",
            f"## {variety} {VARIETY_LABELS[variety]}",
            "",
            variety_summary(variety, row),
            "",
            "| 席位 | 多单 | 空单 | 净持仓 | 净增减 |",
            "| --- | ---: | ---: | ---: | ---: |",
            (
                f"| 中信期货代客 | {row['citic']['long']:,} | {row['citic']['short']:,} | "
                f"{row['citic']['net']:+,} | {row['citic']['net_change']:+,} |"
            ),
            (
                f"| 其他机构 | {row['other']['long']:,} | {row['other']['short']:,} | "
                f"{row['other']['net']:+,} | {row['other']['net_change']:+,} |"
            ),
        ])
    lines.extend(["", f"数据来源：{report['source']}。", "", RISK_NOTICE, ""])
    return "\n".join(lines)


def futures_html(report: dict[str, Any], charts: dict[str, bytes]) -> str:
    cards = []
    for variety in VARIETIES:
        row = report["latest"][variety]
        cards.append(
            '<div style="flex:1 1 150px;min-width:148px;background:#f6f8fb;'
            'border:1px solid #e4ebf3;border-radius:10px;padding:10px 12px;">'
            f'<div style="font-size:12px;color:#5d6670;">{variety} · {VARIETY_LABELS[variety]}</div>'
            f'<div style="margin-top:4px;font-size:18px;font-weight:700;color:#173354;">'
            f'{signed_pct(row["index_change_pct"])}</div>'
            f'<div style="margin-top:6px;font-size:13px;line-height:1.55;">'
            f'中信净持仓 {signed_hands(row["citic"]["net"])}<br>'
            f'中信净增减 {signed_hands(row["citic"]["net_change"])}<br>'
            f'其他净持仓 {signed_hands(row["other"]["net"])}<br>'
            f'其他净增减 {signed_hands(row["other"]["net_change"])}</div></div>'
        )
    sections = [
        '<section id="article" style="box-sizing:border-box;max-width:760px;margin:auto;'
        "padding:18px 16px 30px;background:#fff;color:#26344a;"
        "font-family:system-ui,'PingFang SC','Microsoft YaHei',sans-serif;"
        'font-size:15px;line-height:1.75;">',
        f'<h1 style="margin:0 0 8px;color:#173354;font-size:24px;line-height:1.4;">'
        f'{escape(report["report_date"])} 股指期货持仓观察</h1>',
        '<p style="margin:0 0 14px;color:#5d6670;font-size:13px;">'
        "适用于手机阅读，可复制到微信公众号和今日头条。</p>",
        '<p style="margin:8px 0 14px;">汇总 IH、IF、IC、IM 有效近月和远月合约。'
        "中信指中信期货代客席位，历史榜单上的“中信期货”“中信期货(经纪)”按同一口径计入。"
        "其他机构为中金所公开榜单上除中信期货外的会员。"
        "净持仓为多单减空单，单位为手。下图把过去约三年的净持仓和标的指数收盘放在同一张图里对照。</p>",
        '<div style="display:flex;flex-wrap:wrap;gap:8px;margin:12px 0 18px;">',
        *cards,
        "</div>",
    ]
    if report["missing_days"]:
        sections.append(
            f'<p style="margin:8px 0 14px;color:#5d6670;font-size:13px;">'
            f'历史样本中有 {len(report["missing_days"])} 个交易日排名缺失，图中按已取得的交易日连接。</p>'
        )
    for variety in VARIETIES:
        row = report["latest"][variety]
        image = b64encode(charts[variety]).decode("ascii")
        sections.extend([
            f'<h2 style="margin:22px 0 9px;color:#173354;font-size:19px;line-height:1.45;">'
            f"{variety} {VARIETY_LABELS[variety]}</h2>",
            f'<p style="margin:8px 0 14px;">{escape(variety_summary(variety, row))}</p>',
            '<p style="margin:12px 0 16px;"><img style="display:block;width:100%;height:auto;" '
            f'src="data:image/png;base64,{image}" alt="{variety}净持仓与指数对比"></p>',
            '<table style="border-collapse:collapse;width:100%;font-size:12px;margin:8px 0 16px;'
            'table-layout:fixed;overflow-wrap:anywhere;">',
            '<tr>'
            '<th style="border:1px solid #d9e2ee;padding:6px 3px;background:#edf3fb;">席位</th>'
            '<th style="border:1px solid #d9e2ee;padding:6px 3px;background:#edf3fb;">多单</th>'
            '<th style="border:1px solid #d9e2ee;padding:6px 3px;background:#edf3fb;">空单</th>'
            '<th style="border:1px solid #d9e2ee;padding:6px 3px;background:#edf3fb;">净持仓</th>'
            '<th style="border:1px solid #d9e2ee;padding:6px 3px;background:#edf3fb;">净增减</th>'
            "</tr>",
            "<tr>"
            '<td style="border:1px solid #d9e2ee;padding:6px 3px;white-space:nowrap;">中信期货代客</td>'
            f'<td style="border:1px solid #d9e2ee;padding:6px 3px;text-align:right;">{row["citic"]["long"]:,}</td>'
            f'<td style="border:1px solid #d9e2ee;padding:6px 3px;text-align:right;">{row["citic"]["short"]:,}</td>'
            f'<td style="border:1px solid #d9e2ee;padding:6px 3px;text-align:right;">{row["citic"]["net"]:+,}</td>'
            f'<td style="border:1px solid #d9e2ee;padding:6px 3px;text-align:right;">{row["citic"]["net_change"]:+,}</td>'
            "</tr>",
            "<tr>"
            '<td style="border:1px solid #d9e2ee;padding:6px 3px;white-space:nowrap;">其他机构</td>'
            f'<td style="border:1px solid #d9e2ee;padding:6px 3px;text-align:right;">{row["other"]["long"]:,}</td>'
            f'<td style="border:1px solid #d9e2ee;padding:6px 3px;text-align:right;">{row["other"]["short"]:,}</td>'
            f'<td style="border:1px solid #d9e2ee;padding:6px 3px;text-align:right;">{row["other"]["net"]:+,}</td>'
            f'<td style="border:1px solid #d9e2ee;padding:6px 3px;text-align:right;">{row["other"]["net_change"]:+,}</td>'
            "</tr>",
            "</table>",
        ])
    sections.extend([
        f'<p style="margin:8px 0 14px;color:#5d6670;font-size:13px;">数据来源：{escape(report["source"])}。</p>',
        '<p style="padding:12px;background:#fff6e5;color:#6b4a10;font-size:13px;">'
        f"{escape(RISK_NOTICE.strip('*'))}</p>",
        "</section>",
    ])
    return wechat_article_shell(f"{report['report_date']} 股指期货持仓观察", "\n".join(sections))


def futures_report(
    directory: Path,
    service: MarketService,
    now: datetime,
    requested: date | None = None,
    refresh: bool = False,
) -> list[Path]:
    report_day, sessions = resolve_report_day(service, now, requested, refresh)
    report = build_history(service, sessions, report_day, refresh)
    charts = {
        variety: futures_chart_png(variety, report["history"][variety])
        for variety in VARIETIES
    }
    stem = directory / f"futures-{report['report_date']}"
    paths = [stem.with_suffix(".json"), stem.with_suffix(".md"), stem.with_suffix(".html")]
    write_bytes(
        paths[0],
        (json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode(),
    )
    write_bytes(paths[1], futures_markdown(report).encode())
    write_bytes(paths[2], futures_html(report, charts).encode())
    prune_reports(directory, report_day, ("futures",), 2)
    return paths
