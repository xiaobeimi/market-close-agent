"""Daily-report analysis data and compact, article-width trend charts."""

import json
import logging
from datetime import date
from io import BytesIO
from pathlib import Path
from statistics import median
from typing import Any

from bs4 import BeautifulSoup
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.dates import AutoDateLocator, DateFormatter
from matplotlib.figure import Figure
from matplotlib.ticker import FuncFormatter

from .douyin import chinese_font
from .market_analysis import (
    COPPER_OIL_TITLE, HSI_VALUATION, PB_LEVELS, TITLE,
    copper_oil_history, csi1000_pb_history, hsi_pb_percentile_history, spread_history,
)
from .models import DataUnavailable
from .providers import Requests, numeric
from .store import Store


def series(label: str, unit: str, dates, values) -> dict[str, Any]:
    return {
        "label": label, "unit": unit,
        "points": [{"date": str(day)[:10], "value": float(value)}
                   for day, value in zip(dates, values)],
    }


def unavailable_summary(error: Exception) -> str:
    message = str(error).lower()
    if "timed out" in message or "timeout" in message or "time out" in message:
        return "数据源请求超时"
    if "ssl" in message or "connection" in message or "proxy" in message:
        return "数据源连接失败"
    if "未返回" in str(error) or "没有" in str(error):
        return "数据源未返回所需数据"
    return "数据源暂不可用"


def analysis_cache_kind(title: str) -> str:
    return f"daily_market_analysis:{title}"


def latest_cached_analysis(
    store: Store | None,
    directory: Path | None,
    title: str,
    end: date,
) -> tuple[str, dict[str, Any]] | None:
    candidates: list[tuple[str, dict[str, Any]]] = []
    if store is not None:
        cached = store.date_range(
            analysis_cache_kind(title), "0000-00-00", end.isoformat()
        )
        candidates.extend(
            (key, item) for key, item in cached.items() if item.get("primary")
        )
    if directory is not None and directory.exists():
        for path in directory.glob("daily-*.json"):
            try:
                report_day = date.fromisoformat(path.stem.removeprefix("daily-"))
                if report_day > end:
                    continue
                report = json.loads(path.read_text())
            except (OSError, ValueError, TypeError):
                continue
            for item in report.get("market_analysis", []):
                if (
                    item.get("title") == title
                    and item.get("primary")
                    and not item.get("fallback")
                ):
                    candidates.append((report_day.isoformat(), item))
    return max(candidates, key=lambda pair: pair[0]) if candidates else None


def fallback_analysis(
    item: dict[str, Any],
    requested: date,
    available_for: str,
    error: Exception,
) -> dict[str, Any]:
    reason = unavailable_summary(error)
    heading, body = item["markdown"].split("\n", 1)
    if available_for == requested.isoformat():
        note = f"> 注：本次实时抓取失败（{reason}），沿用 {available_for} 上一次成功获取的数据。"
    else:
        note = (
            f"> 注：{requested} 数据暂不可用（{reason}），"
            f"以下使用上一可用交易日（{available_for}）的数据。"
        )
    result = dict(item)
    result["fallback"] = {
        "requested_date": requested.isoformat(),
        "available_for": available_for,
        "reason": str(error),
    }
    result["markdown"] = f"{heading}\n\n{note}\n\n{body.strip()}"
    return result


def spread_data(transport: Requests, end: date) -> dict[str, Any]:
    points = spread_history(transport, end)
    latest = points[-1]
    days = [point.day for point in points]
    middle = median(point.spread for point in points)
    return {
        "title": TITLE,
        "markdown": f"# {TITLE}\n\n截至 **{latest.day}**，股债收益差为 **{latest.spread:.2f} 个百分点**，"
                    f"近10年中位数为 **{middle:.2f} 个百分点**。同日上证指数收于 **{latest.shanghai_close:.2f} 点**。",
        "primary": series("股债收益差", "百分点", days, [p.spread for p in points]),
        "secondary": series("上证指数", "点", days, [p.shanghai_close for p in points]),
        "levels": [{"label": "近10年中位数", "value": middle}],
    }


def csi1000_data(transport: Requests, end: date) -> dict[str, Any]:
    history = csi1000_pb_history(transport, end)
    latest = float(history.iloc[-1])
    rank = float((history <= latest).mean())
    observed = history.index[-1].date()
    return {
        "title": "中证1000市净率走势",
        "markdown": "# 中证1000市净率走势\n\n"
                    f"截至 **{observed}**，中证1000市净率为 **{latest:.2f} 倍**，"
                    f"位于近10年 **{rank:.1%} 分位**。历史取月末，未结束月份取最新值。",
        "primary": series("中证1000 PB", "倍", history.index, history.to_numpy()),
        "levels": [{"label": f"{level}% 分位线", "value": float(history.quantile(level / 100))}
                   for level in PB_LEVELS],
    }


def hsi_data(transport: Requests, end: date) -> dict[str, Any]:
    page = BeautifulSoup(transport.get("baifenwei", HSI_VALUATION).text, "html.parser")
    try:
        observed = page.select_one(".index-meta").find(string=lambda text: "估值数据日" in text)
        day = date.fromisoformat(observed.parent.strong.get_text(strip=True))
        card = next(card for card in page.select("article.metric-card")
                    if card.select_one(".metric-name").get_text(strip=True) == "PB · 市净率")
        pb = numeric(card.select_one(".metric-value").get_text(strip=True))
        percentile = card.select_one(".metric-sub")
        rank_text = percentile.strong.get_text(strip=True)
        rank = numeric(rank_text[:-1])
        if ("近10年百分位" not in "".join(percentile.get_text().split())
                or not rank_text.endswith("%") or pb is None or pb <= 0
                or rank is None or not 0 <= rank <= 100):
            raise ValueError("PB或近10年分位无效")
        if day > end:
            raise ValueError(f"最新估值日期{day}晚于日报截止日{end}")
        history = hsi_pb_percentile_history(page, day)
    except (AttributeError, StopIteration, TypeError, ValueError, KeyError) as error:
        raise DataUnavailable(f"恒生指数PB指标无法解析：{error}") from error
    days, ranks = zip(*history)
    return {
        "title": "恒生指数PB分位",
        "markdown": "# 恒生指数PB分位\n\n"
                    f"截至 **{day}**，恒生指数市净率为 **{pb:.2f} 倍**，"
                    f"处于近10年 **{rank:.1f}% 分位**。"
                    f"历史走势图截至 **{days[-1]}**。",
        "primary": series("恒生指数PB分位", "%", days, ranks),
        "levels": [{"label": f"{level}% 分位线", "value": level} for level in PB_LEVELS],
        "ylim": [0, 100],
    }


def copper_oil_data(transport: Requests, end: date) -> dict[str, Any]:
    points = copper_oil_history(transport, end)
    latest = points[-1]
    days = [point.day for point in points]
    return {
        "title": COPPER_OIL_TITLE,
        "markdown": f"# {COPPER_OIL_TITLE}\n\n截至 **{latest.day}**，铜油比为 **{latest.ratio:.2f}**，"
                    f"近5年中位数为 **{median(p.ratio for p in points):.2f}**。"
                    f"同日沪深300收于 **{latest.csi300:.2f} 点**。",
        "primary": series("沪深300", "点", days, [p.csi300 for p in points]),
        "secondary": series("铜油比", "", days, [p.ratio for p in points]),
    }


def daily_market_analysis(
    transport: Requests,
    end: date,
    *,
    store: Store | None = None,
    directory: Path | None = None,
) -> list[dict[str, Any]]:
    analyses = []
    for title, collect in (
        (TITLE, spread_data), ("中证1000市净率走势", csi1000_data),
        ("恒生指数PB分位", hsi_data), (COPPER_OIL_TITLE, copper_oil_data),
    ):
        try:
            result = collect(transport, end)
            if store is not None:
                store.put(analysis_cache_kind(title), end.isoformat(), result)
            analyses.append(result)
        except (DataUnavailable, OSError) as error:
            cached = latest_cached_analysis(store, directory, title, end)
            if cached is not None:
                available_for, item = cached
                logging.getLogger(__name__).warning(
                    "%s unavailable; using data from %s: %s",
                    title, available_for, error,
                )
                analyses.append(fallback_analysis(item, end, available_for, error))
            else:
                logging.getLogger(__name__).warning("%s unavailable: %s", title, error)
                analyses.append({
                    "title": title,
                    "markdown": f"# {title}\n\n数据暂不可用（{unavailable_summary(error)}）。",
                    "unavailable_reason": str(error),
                })
    return analyses


def daily_analysis_figure(analysis: dict[str, Any]) -> Figure:
    fonts = [*chinese_font(), "DejaVu Sans"]
    figure = Figure(figsize=(7.2, 4.4), dpi=170, layout="constrained", facecolor="white")
    axis = figure.subplots()
    axes = [axis]
    lines = []
    for key, color in (("primary", "#1761C1"), ("secondary", "#996011")):
        if key not in analysis:
            continue
        target = axis if key == "primary" else axis.twinx()
        if target is not axis:
            axes.append(target)
        data = analysis[key]
        days = [date.fromisoformat(p["date"]) for p in data["points"]]
        values = [p["value"] for p in data["points"]]
        label = data["label"] + (f"（{data['unit']}）" if data["unit"] else "")
        lines += target.plot(days, values, color=color, lw=1.5, label=label)
        target.scatter(days[-1], values[-1], color=color, s=18, zorder=3)
        target.set_ylabel(label, color=color, fontfamily=fonts)
        target.yaxis.set_major_formatter(
            FuncFormatter(lambda value, _pos: f"{value:g}"))
        target.tick_params(axis="y", colors=color)
        target.spines["top"].set_visible(False)
    for level, color in zip(analysis.get("levels", []), ("#64748B", "#996011", "#7C3AED")):
        line = axis.axhline(level["value"], color=color, ls="--", lw=1,
                            label=f"{level['label']} {level['value']:.2f}")
        lines.append(line)
    if "ylim" in analysis:
        axis.set_ylim(*analysis["ylim"])
    locator = AutoDateLocator(minticks=4, maxticks=6)
    axis.xaxis.set_major_locator(locator)
    axis.xaxis.set_major_formatter(DateFormatter("%Y-%m"))
    axis.grid(axis="y", color="#E2E8F0", lw=0.7)
    axis.set_title(analysis["title"], loc="left", fontfamily=fonts, fontsize=12)
    figure.legend(lines, [line.get_label() for line in lines], loc="outside lower center",
                  ncol=2, frameon=False, prop={"family": fonts, "size": 9})
    for target in axes:
        for label in [*target.get_xticklabels(), *target.get_yticklabels()]:
            label.set_fontfamily(fonts)
    return figure


def daily_analysis_png(analysis: dict[str, Any]) -> bytes:
    if not analysis.get("primary"):
        return b""
    output = BytesIO()
    FigureCanvasAgg(daily_analysis_figure(analysis)).print_png(output)
    return output.getvalue()
