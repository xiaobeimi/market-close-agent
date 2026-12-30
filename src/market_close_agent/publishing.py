"""Local article metadata and cover checks for the publishing desk."""

import base64
import binascii
import io
import sqlite3
from datetime import date

from PIL import Image, ImageOps

from .ingest.database import ExchangeDatabase

STATUSES = ("选题中", "写作中", "待排版", "待发布", "已发布")
ITEM_FIELDS = [
    ("body", "TEXT NOT NULL DEFAULT ''", "手写正文"),
    ("sources", "TEXT NOT NULL DEFAULT ''", "来源与核对记录"),
    ("draft_saved", "INTEGER NOT NULL DEFAULT 0", "人工确认已存微信草稿"),
    ("published_on", "TEXT NOT NULL DEFAULT ''", "本地登记为已发布的日期"),
    ("report_date", "TEXT NOT NULL DEFAULT ''", "自动生成的收盘日报交易日"),
    ("revision", "INTEGER NOT NULL DEFAULT 0", "稿件修改版本"),
]
COVER_FIELDS = [
    ("id", "INTEGER PRIMARY KEY", "所属稿件编号"),
    ("image", "BLOB NOT NULL", "用户上传的封面原图"),
    ("mime", "TEXT NOT NULL", "封面格式"),
    ("fingerprint", "TEXT NOT NULL", "封面灰度差值指纹"),
    ("width", "INTEGER NOT NULL", "封面宽度"),
    ("height", "INTEGER NOT NULL", "封面高度"),
    ("updated_at", "TEXT NOT NULL", "封面上传时间"),
]


def _parse_cover(value: str) -> tuple:
    try:
        data = base64.b64decode(value, validate=True)
        if len(data) > 5 * 1024 * 1024:
            raise ValueError
        with Image.open(io.BytesIO(data), formats=("JPEG", "PNG", "WEBP")) as image:
            if image.width * image.height > 24_000_000 or getattr(image, "is_animated", False):
                raise ValueError
            mime = Image.MIME[image.format]
            oriented = ImageOps.exif_transpose(image)
            thumb = oriented.convert("L").resize((9, 8), Image.Resampling.LANCZOS)
            bits = "".join(
                "1" if thumb.getpixel((x, y)) > thumb.getpixel((x+1, y)) else "0"
                for y in range(8) for x in range(8)
            )
            return data, mime, bits, oriented.width, oriented.height
    except (OSError, ValueError, binascii.Error, Image.DecompressionBombError) as exc:
        raise ValueError("请上传 5 MB、2400 万像素以内的 JPG、PNG 或 WebP 静图") from exc


def save_article(db: ExchangeDatabase, payload: dict, now: str) -> dict:
    row = {key: str(payload[key] or "") for key in
           ("title", "col", "note", "status", "priority", "plan_date", "body", "sources")
           if key in payload}
    if "title" in row or not payload.get("id"):
        row["title"] = row.get("title", "").strip()
        if not row["title"]:
            raise ValueError("请填写稿件标题")
    if row.get("status", STATUSES[0]) not in STATUSES:
        raise ValueError("未知稿件状态")
    if row.get("priority", "中") not in ("高", "中", "低"):
        raise ValueError("未知优先级")
    if row.get("plan_date"):
        row["plan_date"] = date.fromisoformat(row["plan_date"]).isoformat()
    for key in ("deliver_html", "deliver_copy", "deliver_images", "draft_saved"):
        if key in payload:
            row[key] = int(bool(payload[key]))
    cover = _parse_cover(payload["cover_data"]) if payload.get("cover_data") else None
    row["updated_at"] = now
    with db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        item_id = payload.get("id")
        previous = {}
        if item_id:
            old = conn.execute(
                "SELECT * FROM workbench_item WHERE id = ?", (item_id,)
            ).fetchone()
            if not old:
                raise ValueError("稿件已删除，请刷新页面")
            previous = dict(old)
            if conn.execute("SELECT 1 FROM workbench_tech WHERE id=?", (item_id,)).fetchone():
                from .tech_article import render_body
                render_body(row.get("body", old["body"]), ["IMAGE", "IMAGE"])
            delivery = conn.execute(
                "SELECT status FROM workbench_delivery WHERE id=?", (item_id,)
            ).fetchone()
            if delivery and delivery["status"] == "提交中":
                raise ValueError("正在写入微信草稿，稍后再编辑")
            if delivery and delivery["status"] == "已回查":
                if "cover_data" in payload or any(row.get(k, old[k]) != old[k] for k in ("body", "title")):
                    raise ValueError("已存微信草稿，请在微信中编辑，或复制为新稿")
                row["draft_saved"] = 1
            if payload.get("revision", old["revision"]) != old["revision"]:
                raise ValueError("稿件已在其他窗口更新，请先保留当前内容再刷新")
        if row.get("status") == "已发布" and previous.get("status") != "已发布":
            row["published_on"] = now[:10]
        elif "status" in row and row["status"] != "已发布":
            row["published_on"] = ""
        if item_id:
            assignments = ", ".join(f"{key} = ?" for key in row)
            conn.execute(
                f"UPDATE workbench_item SET {assignments}, revision = revision + 1 WHERE id = ?",
                [*row.values(), item_id],
            )
        else:
            item_id = conn.execute(
                f"INSERT INTO workbench_item ({', '.join(row)}) "
                f"VALUES ({', '.join('?' for _ in row)})", list(row.values())
            ).lastrowid
        if "cover_data" in payload:
            conn.execute("DELETE FROM workbench_cover WHERE id = ?", (item_id,))
            if cover:
                conn.execute("INSERT INTO workbench_cover VALUES (?,?,?,?,?,?,?)",
                             (item_id, *cover, now))
    return {"ok": True, "id": item_id}


def articles(conn: sqlite3.Connection) -> list[dict]:
    records = [dict(row) for row in conn.execute("SELECT * FROM workbench_item ORDER BY id")]
    covers = {row["id"]: dict(row) for row in conn.execute(
        "SELECT id, width, height, fingerprint, updated_at FROM workbench_cover"
    )}
    for article in records:
        cover = covers.get(article["id"])
        if cover:
            article["cover"] = cover
    return records


def import_sources(db: ExchangeDatabase, entries: list, now: str) -> dict:
    if not isinstance(entries, list) or not 1 <= len(entries) <= 500:
        raise ValueError("每次可导入 1 至 500 条来源")
    added = 0
    with db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        for entry in entries:
            name = entry["name"].strip()
            url = entry["location"].strip()
            if not name or not url.startswith(("https://", "http://")):
                raise ValueError("请提供标题和网页链接")
            added += conn.execute(
                "INSERT INTO workbench_asset (name, kind, location, note, origin, ready, updated_at) "
                "SELECT ?, '资讯', ?, ?, ?, 1, ? WHERE NOT EXISTS "
                "(SELECT 1 FROM workbench_asset WHERE location = ?)",
                (name, url, entry.get("note", ""), entry.get("origin", ""), now, url),
            ).rowcount
    return {"ok": True, "added": added}
