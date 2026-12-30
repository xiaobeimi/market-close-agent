"""Portable, editable technology articles with two inline illustrations."""

import base64
import io
from datetime import datetime, timedelta

from PIL import Image, ImageOps

from .publishing import _parse_cover
from .tech_layout import render_body
from .tech_radar import ZONE, similar

ARTICLE_FIELDS = [
    ("id", "INTEGER PRIMARY KEY", "稿件编号"),
    ("slot", "TEXT NOT NULL UNIQUE", "上海日期与采编时段"),
    ("topic", "TEXT NOT NULL", "选题来源标题"),
    ("url", "TEXT NOT NULL", "选题来源链接"),
    ("first_image", "BLOB NOT NULL", "第一幅正文配图"),
    ("second_image", "BLOB NOT NULL", "第二幅正文配图"),
]


def jpeg(data: bytes) -> bytes:
    with Image.open(io.BytesIO(data)) as image:
        image = ImageOps.exif_transpose(image).convert("RGB")
        image.thumbnail((1500, 1800))
        for quality in (92, 85, 75, 65):
            out = io.BytesIO()
            image.save(out, format="JPEG", quality=quality, optimize=True)
            if out.tell() < 990000:
                return out.getvalue()
    raise ValueError("请减小图片尺寸")


def images(conn, item_id):
    row = conn.execute("SELECT first_image,second_image FROM workbench_tech WHERE id=?",
                       (item_id,)).fetchone()
    return list(row) if row else []


def data_urls(photos):
    return ["data:image/jpeg;base64," + base64.b64encode(raw).decode("ascii") for raw in photos]


def recent(conn, now):
    since = (now - timedelta(days=7)).strftime("%Y-%m-%d-%H")
    return [(row[0], row[1]) for row in conn.execute(
        "SELECT url,topic FROM workbench_tech WHERE slot>=?", (since,)
    )]


def import_verified(db, row):
    """Import the exact server images and receipt together, without calling WeChat."""
    story, receipt = row["story"], row["receipt"]
    slot = receipt["slot"]
    date = datetime.strptime(slot, "%Y-%m-%d-%H").date().isoformat()
    if (receipt["status"] != "已回查" or receipt["title"] != story["title"]
            or receipt["topic_url"] != story["topic_url"]):
        raise ValueError("服务器稿件与回执不匹配")
    render_body(story["body"], ["figure-0", "figure-1"])
    cover, first, second = [_parse_cover(photo) for photo in row["photos"]]
    stamp = receipt["time"]
    with db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute("SELECT 1 FROM workbench_tech WHERE slot=?", (slot,)).fetchone():
            return 0
        number = conn.execute(
            "INSERT INTO workbench_item (title,col,status,priority,plan_date,note,body,sources,"
            "deliver_html,deliver_copy,deliver_images,draft_saved,updated_at) "
            "VALUES (?,'科技','待发布','高',?,?,?,?,1,1,1,1,?)",
            (story["title"], date, f"Dot 云端 · {slot[-2:]} 时档\n{story['reason']}",
             story["body"], "\n".join(story["sources"]), stamp),
        ).lastrowid
        conn.execute("INSERT INTO workbench_cover VALUES (?,?,?,?,?,?,?)", (number,*cover,stamp))
        conn.execute("INSERT INTO workbench_tech VALUES (?,?,?,?,?,?)",
                     (number,slot,story["title"],story["topic_url"],first[0],second[0]))
        conn.execute("INSERT INTO workbench_delivery VALUES (?, '已回查', '', '', 0, ?)",
                     (number,stamp))
    return 1


def register(db, slot, story, snapshot, cover, figures):
    title, body = story["title"].strip(), story["body"].strip()
    if not 1 <= len(title) <= 32 or len(body) < 800 or len(figures) != 2:
        raise ValueError("请检查标题长度、正文字数和两幅配图")
    if len(render_body(body, ["IMAGE"] * 2)) >= 19000:
        raise ValueError("排版后内容过长")
    candidate = next((item for item in snapshot["items"] if item["url"] == story["topic_url"]), None)
    if not candidate or candidate["used"]:
        raise ValueError("选题不在当期候选中或最近已使用")
    sources = story["sources"]
    if not isinstance(sources, list) or len(set(sources)) < 2 or candidate["url"] not in sources:
        raise ValueError("请保留至少两个不同来源，包含选题原文")
    if any(not url.startswith(("https://", "http://")) for url in sources):
        raise ValueError("来源应为可核对的网址")
    date = slot[:10]
    now = datetime.now(ZONE)
    timestamp = now.isoformat(timespec="seconds")
    cover_values = _parse_cover(base64.b64encode(jpeg(cover)).decode())
    first, second = map(jpeg, figures)
    if first == second:
        raise ValueError("正文图片重复")
    note = (f"{slot[-2:]} 时档 · {candidate['source']} · {candidate['score']} 分 · "
            f"{candidate['signal']}\n采集于 {snapshot['time']}\n{story['reason']}")
    with db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if any(candidate["url"] == u or similar(candidate["title"], t) for u, t in recent(conn, now)):
            raise ValueError("近七天已有相同或相近选题")
        for old in conn.execute("SELECT fingerprint FROM workbench_cover WHERE updated_at>=?",
                                ((now - timedelta(days=7)).isoformat(),)):
            if sum(a != b for a, b in zip(old[0], cover_values[2])) <= 6:
                raise ValueError("封面与最近七天的稿件相似，请重新设计")
        item_id = conn.execute(
            "INSERT INTO workbench_item (title,col,status,priority,plan_date,note,body,sources,"
            "deliver_html,deliver_copy,deliver_images,updated_at) "
            "VALUES (?,'科技','待发布','高',?,?,?,?,1,1,1,?)",
            (title, date, note, body, "\n".join(sources), timestamp),
        ).lastrowid
        conn.execute("INSERT INTO workbench_cover VALUES (?,?,?,?,?,?,?)",
                     (item_id, *cover_values, timestamp))
        conn.execute("INSERT INTO workbench_tech VALUES (?,?,?,?,?,?)",
                     (item_id, slot, candidate["title"], candidate["url"], first, second))
    return item_id
