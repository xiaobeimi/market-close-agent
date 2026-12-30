"""WeChat-ready article rendered from the current valuation board."""

from html import escape
from typing import Any

from .outputs import wechat_article_shell

FONT = (
    "-apple-system,BlinkMacSystemFont,'Segoe UI','PingFang SC',"
    "'Microsoft YaHei',sans-serif"
)
COLUMNS = ("指数", "PE", "PB", "指数温度", "判断")
JUDGMENTS = (
    (20, "低估", "#1a9e54"),
    (50, "合理偏低", "#7bc47f"),
    (80, "合理偏高", "#e8912d"),
    (100, "高估", "#d64541"),
)


def _judgment(value: float | None) -> tuple[str, str]:
    if value is None:
        return "待接入", "#999999"
    for ceiling, label, color in JUDGMENTS:
        if value <= ceiling:
            return label, color
    return JUDGMENTS[-1][1], JUDGMENTS[-1][2]


def _percent(value: float | None) -> str:
    return "—" if value is None else f"{float(value):.1f}%"


def _bar(value: float | None) -> str:
    if value is None:
        return ""
    left = max(0.0, min(100.0, float(value)))
    _label, color = _judgment(left)
    return (
        '<section style="height:6px;line-height:6px;font-size:0;'
        "margin:3px 0 0;background-color:#e8edf3;border-radius:3px;"
        'box-sizing:border-box;">'
        f'<span style="display:inline-block;width:{left:.1f}%;max-width:100%;'
        f'height:6px;line-height:6px;background-color:{color};'
        f'border-radius:3px;">&nbsp;</span></section>'
    )


def _metric_cell(row: dict[str, Any], key: str) -> str:
    value = row.get(f"{key}_value")
    if not value:
        return "—"
    return (
        f'<strong style="color:#10243e;font-size:10px;white-space:nowrap;">'
        f"{escape(str(value))}</strong><br>"
        '<span style="color:#6b7684;font-size:9px;line-height:1.55;">'
        f"5年分位 {_percent(row.get(f'{key}_pct_5y'))}<br>"
        f"10年分位 {_percent(row.get(f'{key}_pct_10y'))}</span>"
    )


def _section_rows(rows: list[dict[str, Any]]) -> list[tuple[str, list[dict[str, Any]]]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        if row.get("pe_value") or row.get("pb_value"):
            grouped.setdefault(str(row.get("section") or "其他"), []).append(row)
    result = []
    for section, entries in grouped.items():
        if section != "A股核心宽基":
            entries.sort(
                key=lambda row: (
                    row.get("temperature_10y")
                    if row.get("temperature_10y") is not None
                    else 999
                )
            )
        result.append((section, entries))
    return result


def render_valuation_article(
    rows: list[dict[str, Any]],
    settings: dict[str, str],
) -> str:
    sections = _section_rows(rows)
    dates = [row["data_date"] for row in rows if row.get("data_date")]
    latest_date = max(dates) if dates else ""
    title = "全球主要指数估值与A股行业估值观察表"
    section_html = []
    for section, entries in sections:
        body = []
        for row in entries:
            label, color = _judgment(row.get("temperature_10y"))
            name = escape(str(row.get("full_name") or row.get("name") or ""))
            identity = escape(str(row.get("fund_code") or row.get("code") or ""))
            p10 = _percent(row.get("temperature_10y"))
            body.append(
                "<tr>"
                '<td style="box-sizing:border-box;padding:7px 4px;'
                'border-bottom:1px solid #e6ebf1;'
                'vertical-align:top;word-break:break-word;">'
                f'<strong style="color:#10243e;font-size:11px;line-height:1.35;">'
                f"{name}</strong><br>"
                '<span style="color:#7a8797;font-size:9px;line-height:1.3;">'
                f"{identity}</span></td>"
                '<td style="box-sizing:border-box;padding:7px 3px;'
                'border-bottom:1px solid #e6ebf1;border-left:1px solid #eef2f6;'
                f'vertical-align:top;line-height:1.45;">{_metric_cell(row, "pe")}</td>'
                '<td style="box-sizing:border-box;padding:7px 3px;'
                'border-bottom:1px solid #e6ebf1;border-left:1px solid #eef2f6;'
                f'vertical-align:top;line-height:1.45;">{_metric_cell(row, "pb")}</td>'
                '<td style="box-sizing:border-box;padding:7px 3px;'
                'border-bottom:1px solid #e6ebf1;'
                'border-left:1px solid #eef2f6;vertical-align:top;'
                'color:#10243e;font-size:11px;">'
                f'<strong>{p10}</strong>{_bar(row.get("temperature_10y"))}</td>'
                '<td style="box-sizing:border-box;padding:7px 3px;'
                'border-bottom:1px solid #e6ebf1;'
                'border-left:1px solid #eef2f6;vertical-align:top;">'
                '<span style="display:inline-block;max-width:100%;box-sizing:border-box;'
                f'padding:1px 5px;border-radius:8px;background-color:{color};'
                'color:#ffffff;font-size:9px;line-height:1.5;word-break:break-all;">'
                f'<span style="color:#ffffff;">{label}</span></span></td>'
                "</tr>"
            )
        head_html = "".join(
            '<th bgcolor="#10243e" style="box-sizing:border-box;padding:6px 2px;text-align:left;'
            "vertical-align:middle;background-color:#10243e;color:#ffffff;"
            "font-size:10px;font-weight:bold;line-height:1.35;white-space:normal;"
            "border-right:1px solid #2e4661;word-break:break-word;"
            '"><span style="color:#ffffff;font-weight:bold;">'
            f"{label}</span></th>"
            for label in COLUMNS
        )
        section_html.append(
            '<section style="margin:24px 0 10px;padding:10px 14px;'
            'background-color:#10243e;border-radius:6px;box-sizing:border-box;">'
            '<p style="margin:0;color:#ffffff;font-size:16px;font-weight:bold;'
            f'line-height:1.5;">{escape(section)}</p></section>'
            '<section style="margin:0 0 14px;border:1px solid #d9e2ee;'
            'border-radius:8px;width:100%;max-width:100%;overflow-x:auto;'
            '-webkit-overflow-scrolling:touch;background-color:#ffffff;'
            'box-sizing:border-box;">'
            '<table style="width:100%;min-width:680px;border-collapse:collapse;'
            'table-layout:fixed;background-color:#ffffff;font-size:11px;line-height:1.45;">'
            '<colgroup><col style="width:28%"><col style="width:18%">'
            '<col style="width:18%"><col style="width:22%"><col style="width:14%">'
            "</colgroup>"
            f'<thead><tr>{head_html}</tr></thead><tbody>'
            + "".join(body)
            + "</tbody></table></section>"
        )

    rates = []
    rates.append(f"中国10年国债 {escape(settings.get('cn10y') or '—')}")
    rates.append(f"美国10年国债 {escape(settings.get('us10y') or '—')}")
    rates.append(f"中美利差 {escape(settings.get('spread') or '—')}")
    bands = (
        ("低估", "分位≤20%", "分批买入"),
        ("合理偏低", "20%–50%", "可定投"),
        ("合理偏高", "50%–80%", "持有或小幅调仓"),
        ("高估", "≥80%", "分批止盈"),
    )
    band_html = "".join(
        '<p style="margin:0 0 4px;color:#3f4b5b;font-size:13px;line-height:1.8;">'
        f'<strong style="color:#10243e;">{label}</strong>（{span}）：{action}</p>'
        for label, span, action in bands
    )
    date_html = (
        '<p style="margin:6px 0 18px;color:#6b7684;font-size:13px;line-height:1.6;">'
        f"数据日期 {escape(latest_date)}</p>"
        if latest_date
        else '<p style="margin:0 0 14px;line-height:1.6;">&nbsp;</p>'
    )
    article = f"""<section id="article" style="width:100%;max-width:760px;margin:0 auto;padding:22px 14px 30px;box-sizing:border-box;background-color:#ffffff;color:#1d2733;font-family:{FONT};font-size:15px;line-height:1.75;word-break:break-word;">
<h1 style="margin:0;padding:0;color:#10243e;font-size:24px;font-weight:bold;line-height:1.4;">{escape(title)}</h1>
{date_html}
{''.join(section_html)}
<section style="margin-top:22px;padding:14px 16px;border:1px solid #d9e2ee;border-radius:8px;background-color:#f6f8fb;box-sizing:border-box;">
<p style="margin:0 0 10px;color:#10243e;font-size:16px;font-weight:bold;line-height:1.6;">四档判断与操作参考</p>
<section style="margin:0 0 10px;padding:10px 12px;border-left:4px solid #2f5d50;border-radius:4px;background-color:#ffffff;box-sizing:border-box;">{band_html}</section>
<section style="margin:0;padding:10px 12px;border-left:4px solid #5d6f82;border-radius:4px;background-color:#ffffff;box-sizing:border-box;">
<p style="margin:0 0 4px;color:#3f4b5b;font-size:13px;line-height:1.8;"><strong style="color:#10243e;">无风险利率参考：</strong></p>
<p style="margin:0 0 3px;color:#3f4b5b;font-size:13px;line-height:1.8;">{rates[0]}</p>
<p style="margin:0 0 3px;color:#3f4b5b;font-size:13px;line-height:1.8;">{rates[1]}</p>
<p style="margin:0;color:#3f4b5b;font-size:13px;line-height:1.8;">{rates[2]}</p>
</section>
</section>
</section>"""
    return wechat_article_shell(title, article)
