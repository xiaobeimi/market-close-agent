"""Render only plain labels and geometric illustrations from editorial input."""

import hashlib
import io
import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

FONT = Path(__file__).with_name("NotoSansCJKsc-Bold.otf")
PALETTES = [
    ("#143252", "#15a59c", "#ebf6f2", "#ffbf65"),
    ("#402853", "#c7543c", "#fff4eb", "#f6b15f"),
    ("#123d3b", "#16715c", "#f4f8e3", "#daef75"),
    ("#202c4c", "#465ab7", "#f1f2fe", "#81dafa"),
    ("#422233", "#b54665", "#fff2f2", "#ffc39d"),
]


def fitted(draw, box, text, size, color, lines=1, center=False):
    x, y, width, height = box
    for pt in range(size, 21, -2):
        font = ImageFont.truetype(str(FONT), pt)
        rows = [""]
        for char in text:
            if font.getlength(rows[-1] + char) > width - 6:
                rows.append("")
            rows[-1] += char
        if len(rows) <= lines and len(rows) * pt * 1.35 <= height:
            break
    else:
        raise ValueError("图中文字太长，请缩短")
    for i, row in enumerate(rows):
        cy = y + height / 2 + (i - (len(rows) - 1) / 2) * pt * 1.35
        draw.text(
            (x + width / 2 if center else x, cy),
            row,
            fill=color,
            font=font,
            anchor="mm" if center else "lm",
        )


def jpeg(image):
    buf = io.BytesIO()
    image.save(buf, format="JPEG", quality=92, optimize=True)
    return buf.getvalue()


def artwork(story, slot):
    seed = int(hashlib.sha256(story["title"].encode()).hexdigest()[:8], 16)
    variant = {"07": 0, "13": 1, "19": 2}[slot[-2:]]
    ink, accent, paper, gold = PALETTES[(int(slot[8:10]) + variant * 2) % len(PALETTES)]
    cover = Image.new("RGB", (1410, 600), ink)
    d = ImageDraw.Draw(cover)
    for side in (0, 1):
        x = 130 + side * 1150
        if variant == 0:
            for n in range(24):
                r = 60 + n * 13
                d.arc(
                    (x - r, 300 - r, x + r, 300 + r),
                    seed % 360 + n * 8,
                    seed % 360 + n * 8 + 232,
                    fill=gold if n % 7 == 0 else accent,
                    width=6,
                )
        elif variant == 1:
            for i in range(7):
                for j in range(11):
                    a, b = x - 166 + i * 49, 35 + j * 53
                    r = 5 + int(14 * abs(math.sin(i * 0.7 + j * 0.38 + seed)))
                    d.rounded_rectangle(
                        (a - r, b - r, a + r, b + r),
                        radius=5,
                        fill=gold if (i + j + seed) % 7 == 0 else accent,
                    )
        else:
            for i in range(23):
                offset = (i - 11) * 24
                y = 300 + int(65 * math.sin(i * 0.3 + seed))
                amplitude = 28 + int(190 * abs(math.cos(i * 0.24 + seed)))
                d.rounded_rectangle(
                    (x + offset, y - amplitude, x + offset + 14, y + amplitude),
                    radius=7,
                    fill=gold if i % 5 == 0 else accent,
                )
    fitted(
        d,
        (430, 58, 550, 80),
        "TECH   /   " + slot[:10].replace("-", "."),
        33,
        gold,
        center=True,
    )
    lines = [s.strip() for s in story["cover"].split("|") if s.strip()]
    if len(lines) == 2:
        for i, line in enumerate(lines):
            fitted(d, (424, 137 + i * 151, 562, 151), line, 99, paper, center=True)
    else:
        fitted(d, (424, 137, 562, 302), story["cover"], 99, paper, 2, True)
    fitted(
        d,
        (444, 455, 522, 78),
        ["科技早读", "技术实践", "晚间观察"][variant],
        35,
        gold,
        center=True,
    )
    output = [jpeg(cover)]
    for k, (title, *entries) in enumerate(story["figures"]):
        canvas = Image.new("RGB", (1080, 900), ink if k else paper)
        d = ImageDraw.Draw(canvas)
        fitted(
            d,
            (54, 30, 966, 58),
            ["01    /    关键事实", "02    /    判断路径"][k],
            31,
            gold if k else accent,
        )
        fitted(d, (52, 91, 978, 110), title, 58, paper if k else ink)
        for i, entry in enumerate(entries):
            label, note = entry.split("|", 1)
            y = 226 + i * 213
            if k:
                if i < 2:
                    d.line((98, y + 93, 98, y + 306), accent, 7)
                d.ellipse((48, y + 43, 148, y + 143), fill=gold)
                fitted(d, (48, y + 43, 100, 100), str(i + 1), 44, ink, center=True)
                fitted(d, (193, y, 832, 70), label, 44, gold)
                fitted(d, (193, y + 70, 828, 120), note, 40, paper, 2)
            else:
                d.rounded_rectangle((44, y, 1036, y + 190), radius=20, fill="white")
                d.rounded_rectangle((44, y + 22, 55, y + 168), radius=5, fill=accent)
                fitted(d, (77, y + 12, 249, 164), label, 45, accent, 2, True)
                fitted(d, (356, y + 10, 649, 170), note, 40, ink, 3)
        output.append(jpeg(canvas))
    return output
