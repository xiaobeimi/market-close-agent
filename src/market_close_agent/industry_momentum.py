"""Cross-sectional price momentum for Shenwan level-1 industry indices."""

import json
from base64 import b64encode
from datetime import date, datetime, timedelta
from decimal import Decimal
from html import escape
from pathlib import Path
from statistics import median

import akshare as ak

from .industry_charts import draw_industry_charts
from .models import DataUnavailable
from .outputs import RISK_NOTICE, wechat_article_shell, write_bytes
from .providers import Requests, numeric
from .service import CLOSE_READY, MarketService

WINDOWS = (5, 10, 20)
# SW 2021 level-1 universe. Reject partial publications even if dates omit the same sector.
INDUSTRIES = {
    "801010": "农林牧渔", "801030": "基础化工", "801040": "钢铁",
    "801050": "有色金属", "801080": "电子", "801110": "家用电器",
    "801120": "食品饮料", "801130": "纺织服饰", "801140": "轻工制造",
    "801150": "医药生物", "801160": "公用事业", "801170": "交通运输",
    "801180": "房地产", "801200": "商贸零售", "801210": "社会服务",
    "801230": "综合", "801710": "建筑材料", "801720": "建筑装饰",
    "801730": "电力设备", "801740": "国防军工", "801750": "计算机",
    "801760": "传媒", "801770": "通信", "801780": "银行",
    "801790": "非银金融", "801880": "汽车", "801890": "机械设备",
    "801950": "煤炭", "801960": "石油石化", "801970": "环保", "801980": "美容护理",
}


def industry_closes(transport: Requests, day: str) -> dict[str, float]:
    def load():
        stamp = day.replace("-", "")
        frame = ak.index_analysis_daily_sw(
            symbol="一级行业", start_date=stamp, end_date=stamp
        )
        closes = {}
        fields = ["指数代码", "指数名称", "发布日期", "收盘指数"]
        for code, name, observed, price in frame[fields].itertuples(index=False, name=None):
            close = numeric(price)
            if str(observed) != day or code not in INDUSTRIES or INDUSTRIES[code] != name:
                raise DataUnavailable(f"{day} 申万行业或日期不匹配：{code} {name} {observed}")
            if code in closes or close is None or close <= 0:
                raise DataUnavailable(f"{day} {name} 重复或收盘指数无效")
            closes[code] = close
        missing = INDUSTRIES.keys() - closes.keys()
        if missing:
            raise DataUnavailable(f"{day} 申万一级行业缺失：{', '.join(sorted(missing))}")
        return closes

    return transport.call("swsresearch", load)


def momentum_data(transport: Requests, sessions: list[str]) -> dict:
    days = sessions[-21:]
    if len(days) != 21 or days != sorted(set(days)):
        raise DataUnavailable("需要连续且有序的 21 个交易日")
    end = days[-1]
    latest = industry_closes(transport, end)
    periods = []
    for window in WINDOWS:
        start = days[-window - 1]
        base = industry_closes(transport, start)
        # Rank on unrounded price ratios. Equal returns share their competition rank.
        ratios = {
            code: Decimal(str(latest[code])) / Decimal(str(base[code]))
            for code in INDUSTRIES
        }
        rows = []
        previous = None
        for i, code in enumerate(sorted(ratios, key=lambda k: (-ratios[k], k)), 1):
            if ratios[code] != previous:
                rank = i
            previous = ratios[code]
            rows.append({
                "code": code, "name": INDUSTRIES[code], "rank": rank,
                "start_close": base[code], "end_close": latest[code],
                "return_pct": float((ratios[code] - 1) * 100),
            })
        periods.append({
            "window": window, "start": start, "rows": rows,
            "advancing": sum(row["return_pct"] > 0 for row in rows),
            "median_pct": median(row["return_pct"] for row in rows),
        })

    ranks = [{r["name"]: r["rank"] for r in p["rows"]} for p in periods]
    common = [name for name in ranks[0] if all(r[name] <= 5 for r in ranks)]
    common_ten = [name for name in ranks[0] if all(r[name] <= 10 for r in ranks)]
    positive = set.intersection(*(
        {row["name"] for row in p["rows"] if row["return_pct"] > 0} for p in periods
    ))
    gaps = {name: ranks[-1][name] - ranks[0][name] for name in ranks[0]}
    comments = [
        f"三个周期涨跌幅均为正的行业有 {len(positive)} 个。",
        "三个周期均排前五的行业有" + "、".join(common) + "。"
        if common else "没有行业在三个周期均排前五。"
    ]
    if not common and common_ten:
        comments.append("三个周期均排前十的行业有" + "、".join(common_ten) + "。")
    for gap in dict.fromkeys((max(gaps.values()), min(gaps.values()))):
        if gap:
            direction = "高" if gap > 0 else "低"
            names = "、".join(name for name, value in gaps.items() if value == gap)
            comments.append(f"{names}的 5 日排名比 20 日排名{direction} {abs(gap)} 位。")
    return {
        "trade_date": end, "sessions": days, "periods": periods,
        "common_top5": common, "common_top10": common_ten, "comments": comments,
        "source": "申万宏源研究 · 一级行业指数日行情",
    }


def industry_report(
    directory: Path, service: MarketService, transport: Requests, now: datetime, end: date | None
) -> list[Path]:
    cutoff = now.date() if now.time() >= CLOSE_READY else now.date() - timedelta(days=1)
    if end and end > now.date():
        raise DataUnavailable("截止日期不能晚于今天")
    sessions = service.sessions(min(end or cutoff, cutoff), now.date())
    data = momentum_data(transport, sessions)
    charts = draw_industry_charts(data)
    title = f"申万一级行业动量排名 · {data['trade_date']}"
    note = (
        "按行业价格指数近 5、10、20 个交易日的累计涨跌幅分别降序排名。"
        "各期使用同一收盘日，按未舍入收益率排序，相同收益率并列。"
        "跨周期名次差反映不同观察窗口的相对强弱。"
    )
    lines = [f"# {title}", "", *data["comments"], "", note, "",
             "## 各期前三名跨周期对照", "",
             "| 行业 | 5 日 | 10 日 | 20 日 |", "| --- | ---: | ---: | ---: |"]
    cover = b64encode(charts["overview"]).decode("ascii")
    html = [
        '<div id="article" style="max-width:760px;margin:auto;background:white;padding:20px;'
        'font:16px/1.7 system-ui;color:#162036">',
        f'<h1 style="font-size:25px">{title}</h1>',
        f'<img style="width:100%;height:auto" alt="行业动量概览" src="data:image/png;base64,{cover}">',
        f'<p>{escape("".join(data["comments"]))}</p>', f'<p>{note}</p>',
        '<h2 style="font-size:19px">各期前三名跨周期对照</h2>',
        '<table style="width:100%;text-align:center;border-collapse:collapse;font-size:14px">'
        '<tr style="background:#eff4fa"><th>行业</th><th>5 日</th><th>10 日</th><th>20 日</th></tr>',
    ]
    by_period = [{row["name"]: row for row in p["rows"]} for p in data["periods"]]
    leaders = dict.fromkeys(
        name for period in by_period for name, row in period.items() if row["rank"] <= 3
    )
    for name in leaders:
        cells = [f"第 {p[name]['rank']} 名 {p[name]['return_pct']:+.2f}%" for p in by_period]
        lines.append("| " + " | ".join([name, *cells]) + " |")
        columns = "".join(f"<td>{cell.replace('名 ', '名<br>')}</td>" for cell in cells)
        html.append(f'<tr style="border-bottom:1px solid #dee5ef"><th>{name}</th>{columns}</tr>')
    html.append("</table>")
    for period in data["periods"]:
        rows = period["rows"]
        heading = f"近 {period['window']} 日 · {period['start']} 至 {data['trade_date']}"
        highlights = "、".join(
            f"{r['name']} {r['return_pct']:+.2f}%" for r in rows if r["rank"] <= 3
        )
        summary = (
            f"{period['advancing']} 个行业上涨，涨跌幅中位数为 {period['median_pct']:+.2f}%。"
            f"前三名为{highlights}。"
        )
        lines.extend(["", f"## {heading}", "", summary, "",
                      "| 排名 | 行业 | 指数代码 | 涨跌幅 |", "| ---: | --- | --- | ---: |"])
        lines.extend(
            f"| {r['rank']} | {r['name']} | {r['code']} | {r['return_pct']:+.2f}% |"
            for r in rows
        )
        html.append(f'<h2 style="font-size:19px">{heading}</h2><p>{summary}</p>')
        encoded = b64encode(charts[f"rank-{period['window']}d"]).decode("ascii")
        html.append(f'<img style="width:100%;height:auto" alt="{heading}" src="data:image/png;base64,{encoded}">')
    lines.extend(["", RISK_NOTICE, ""])
    html.append(f'<p style="font-size:13px;color:#526174">{RISK_NOTICE.strip("*")}</p></div>')
    files = {
        "html": wechat_article_shell(title, "\n".join(html)).encode(),
        "md": "\n".join(lines).encode(),
        "json": json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False).encode(),
    }
    stem = directory / f"industry-momentum-{data['trade_date']}"
    outputs = {stem.with_suffix("." + ext): content for ext, content in files.items()}
    outputs.update({directory / f"{stem.name}-{key}.png": png for key, png in charts.items()})
    for path, content in outputs.items():
        write_bytes(path, content)
    return list(outputs)
