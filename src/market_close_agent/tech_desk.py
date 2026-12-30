"""Entry points used by the local scheduled technology editor and manual retries."""

import argparse
import json
import re
from datetime import datetime
from pathlib import Path

from . import tech_article, tech_radar, wechat
from .ingest.database import ExchangeDatabase
from .outputs import wechat_article_shell


def current_slot(now):
    if now.hour < 7:
        raise ValueError("今天首个采编时段尚未开始")
    return now.strftime("%Y-%m-%d-") + next(h for h in ("19", "13", "07") if now.hour >= int(h))


def run(state: Path, action: str, slot: str) -> dict:
    if not re.fullmatch(r"\d{4}-\d\d-\d\d-(07|13|19)", slot):
        raise ValueError("时段应为 YYYY-MM-DD-07、13 或 19")
    now = datetime.now(tech_radar.ZONE)
    folder = state / "tech" / slot
    db = ExchangeDatabase(state / "exchange.sqlite3")
    with db.connect() as conn:
        row = conn.execute("SELECT id FROM workbench_tech WHERE slot=?", (slot,)).fetchone()
        recent = tech_article.recent(conn, now)
    if action == "collect":
        if row:
            return {"slot": slot, "existing": row[0]}
        if (folder / "article.html").exists():
            raise ValueError("本时段已有本地归档，跳过重复生成")
        snapshot = tech_radar.collect(state, recent)
        tech_radar.atomic_write(folder / "topics.json", json.dumps(snapshot, ensure_ascii=False, indent=2))
        return {"slot": slot, "path": str(folder), "feeds": snapshot["feeds"],
                "candidates": len(snapshot["items"]), "recent": recent}
    if row:
        item_id = row[0]
    elif action == "finish":
        story = json.loads((folder / "story.json").read_text())
        snapshot = json.loads((folder / "topics.json").read_text())
        if current_slot(datetime.fromisoformat(snapshot["time"])) != slot:
            raise ValueError("采集时间与采编时段不匹配")
        item_id = tech_article.register(
            db, slot, story, snapshot, (folder / "cover.jpg").read_bytes(),
            [(folder / name).read_bytes() for name in ("figure1.png", "figure2.png")],
        )
    else:
        raise ValueError("该时段还没有稿件")
    with db.connect() as conn:
        item = conn.execute("SELECT * FROM workbench_item WHERE id=?", (item_id,)).fetchone()
        photos = tech_article.images(conn, item_id)
        delivery = conn.execute("SELECT status FROM workbench_delivery WHERE id=?", (item_id,)).fetchone()
    body = tech_article.render_body(item["body"], tech_article.data_urls(photos))
    article = f'<section id="article" style="max-width:680px;margin:auto;background:white;padding:20px;">{body}</section>'
    tech_radar.atomic_write(folder / "article.html", wechat_article_shell(item["title"], article))
    result = {"slot": slot, "id": item_id, "title": item["title"], "html": str(folder / "article.html"),
              "preview": f"http://127.0.0.1:8765/#article-{item_id}", "figures": len(photos)}
    if item["draft_saved"] or (delivery and delivery[0] != "失败"):
        result["wechat"] = delivery[0] if delivery else "人工确认"
    elif not wechat.info(state)["configured"]:
        result["wechat"] = "未配置 AppSecret，已保留本地稿"
    else:
        try:
            wechat.deliver(db, state, item_id, now.isoformat(timespec="seconds"), item["revision"])
            result["wechat"] = "已回查"
        except ValueError as exc:
            with db.connect() as conn:
                receipt = conn.execute("SELECT status FROM workbench_delivery WHERE id=?",
                                       (item_id,)).fetchone()
            result["wechat"] = receipt[0] if receipt else "未提交"
            result["error"] = str(exc)
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("collect", "finish", "retry"))
    parser.add_argument("--slot")
    args = parser.parse_args()
    slot = args.slot or current_slot(datetime.now(tech_radar.ZONE))
    result = run(Path(".state"), args.action, slot)
    print(json.dumps(result, ensure_ascii=False))
    if result.get("error"):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
