"""Shared WeChat markup for desktop and cloud articles."""

import html
import re


def render_body(text: str, urls: list[str]) -> str:
    parts = ['<section style="background:#fff;color:#202935;line-height:1.85;'
             'font-size:16px;word-break:break-word;text-align:left;">']
    used = []
    section = 0
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line in ("[[图1]]", "[[图2]]"):
            index = int(line[3]) - 1
            if index >= len(urls):
                raise ValueError("缺少对应正文图片")
            used.append(index)
            parts.append(f'<img src="{html.escape(urls[index])}" alt="图{index+1}" '
                         'style="display:block;width:100%;height:auto;margin:24px 0 8px;">')
            continue
        heading, caption = line.startswith("## "), line.startswith("> ")
        value = html.escape(line[3:] if heading else line[2:] if caption else line)
        value = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", value)
        if heading:
            section += 1
            parts.append('<h2 style="font-size:19px;color:#132848;line-height:1.55;'
                         'margin:30px 0 15px;font-weight:700;">'
                         f'<span style="color:#e96534;">{section:02}　</span>{value}</h2>')
        elif caption:
            parts.append('<p style="font-size:13px;margin:0 0 16px;line-height:1.65;'
                         f'color:#68788c;word-break:break-all;">{value}</p>')
        else:
            parts.append(f'<p style="margin:0 0 17px;line-height:1.85;">{value}</p>')
    if sorted(used) != list(range(len(urls))):
        raise ValueError("请保留单独成行的 [[图1]] 与 [[图2]] 各一次")
    return "".join(parts) + "</section>"
