"""Read fixed JSON paths in a bare repository. Never check out or run its contents."""

import base64
import fcntl
import hashlib
import json
import os
import secrets
import string
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(ROOT), str(ROOT / "lib")]
from bs4 import BeautifulSoup

import tech_radar
import wechat_draft
from dot_art import artwork
from tech_layout import render_body

ARCHIVE = ROOT / "archive"
GIT = ROOT / "mailbox.git"
BRANCH = "refs/heads/master"
APPID = "wxf8b91a610ec41984"


def write(path, obj):
    tech_radar.atomic_write(path, json.dumps(obj, ensure_ascii=False, indent=2))


def git(*args, data=None):
    env = dict(
        os.environ,
        GIT_SSH_COMMAND=(
            f"ssh -F /dev/null -o BatchMode=yes -o StrictHostKeyChecking=yes -o CheckHostIP=no "
            f"-o UserKnownHostsFile={ROOT}/dot_hosts -o IdentitiesOnly=yes "
            f"-o ConnectTimeout=12 -i {ROOT}/dot_deploy"
        ),
    )
    return subprocess.run(
        [
            "git",
            "-c",
            "user.name=WeChat Desk",
            "-c",
            "user.email=desk@localhost",
            *args,
        ],
        cwd=GIT,
        env=env,
        input=data,
        stdout=subprocess.PIPE,
        check=True,
        timeout=60,
    ).stdout


def fetch():
    git("fetch", "--quiet", "--no-tags", "origin", BRANCH)
    return git("rev-parse", "FETCH_HEAD").decode().strip()


def read_file(head, path):
    ref = head + ":" + path
    if not git("ls-tree", head, "--", path):
        return None
    if int(git("cat-file", "-s", ref)) > 64000:
        raise ValueError("文件超过 64 KB")
    return git("cat-file", "blob", ref)


def push(head, path, obj):
    # Only the one known JSON blob is included, even if the server holds credentials.
    payload = json.dumps(obj, ensure_ascii=False, indent=2).encode()
    git("read-tree", head)
    blob = git("hash-object", "-w", "--stdin", data=payload).decode().strip()
    git("update-index", "--add", "--cacheinfo", "100644", blob, path)
    tree = git("write-tree").decode().strip()
    message = "".join(
        secrets.choice(string.ascii_letters + string.digits) for _ in range(16)
    )
    commit = git("commit-tree", tree, "-p", head, "-m", message).decode().strip()
    git("push", "--quiet", "origin", commit + ":" + BRANCH)
    git("update-ref", BRANCH, commit)


def current(now):
    for hour in (7, 13, 19):
        start = now.replace(hour=hour, minute=0, second=0, microsecond=0)
        delta = (now - start).total_seconds()
        if -900 <= delta < 4 * 3600:
            return start.strftime("%Y-%m-%d-%H"), delta
    return None, None


def recent(slot):
    since = (datetime.strptime(slot, "%Y-%m-%d-%H") - timedelta(days=7)).strftime(
        "%Y-%m-%d-%H"
    )
    entries = json.loads((ROOT / "seeds.json").read_text())
    for f in ARCHIVE.glob("????-??-??-??/receipt.json"):
        if since <= f.parent.name < slot:
            row = json.loads(f.read_text())
            if row["status"] in ("已回查", "待核对"):
                entries.append(row)
    return [
        {k: r[k] for k in ("slot", "title", "topic_url")}
        for r in entries
        if since <= r["slot"] < slot
    ]


def board(slot, folder):
    prior = recent(slot)
    snap = tech_radar.collect(ARCHIVE, [(r["topic_url"], r["title"]) for r in prior])
    write(folder / "topics.json", snap)
    candidates = []
    counts = {}
    for row in snap["items"]:
        src = row["source"]
        if row["used"] or counts.get(src, 0) >= (
            7 if src in ("Hacker News", "GitHub Trending", "V2EX") else 3
        ):
            continue
        counts[src] = counts.get(src, 0) + 1
        candidates.append(
            {k: row[k] for k in ("source", "title", "url", "signal", "score")}
        )
    return dict(
        slot=slot,
        time=snap["time"],
        feeds=snap["feeds"],
        recent=prior,
        candidates=candidates,
    )


def validate(s, prior):
    def label(v, n):
        if (
            not isinstance(v, str)
            or not v.strip()
            or len(v) > n
            or any(ord(c) < 32 for c in v)
        ):
            raise ValueError(f"检查单行字段，最多 {n} 字")

    label(s["title"], 32)
    label(s["cover"], 14)
    sources = s["sources"]
    if (
        not isinstance(sources, list)
        or not 2 <= len(set(sources)) <= 12
        or s["topic_url"] not in sources
        or any(
            urlsplit(u).scheme not in ("http", "https") or not urlsplit(u).hostname
            for u in sources
        )
    ):
        raise ValueError("请保留选题原文和独立来源网址")
    for row in prior:
        if row["topic_url"].split("#")[0] == s["topic_url"].split("#")[
            0
        ] or tech_radar.similar(row["title"], s["title"]):
            raise ValueError("近期已有同题稿件")
    if not s["reason"].strip() or not 800 <= len(s["body"]) <= 5200:
        raise ValueError("检查正文字数与选题依据")
    html = render_body(s["body"], ["figure-0", "figure-1"])
    if len(html) >= 19000 or html.index('src="figure-0"') > html.index(
        'src="figure-1"'
    ):
        raise ValueError("请检查排版长度与图号顺序")
    if (
        not isinstance(s["figures"], list)
        or len(s["figures"]) != 2
        or s["figures"][0] == s["figures"][1]
    ):
        raise ValueError("需要两幅不同的图")
    for fig in s["figures"]:
        if not isinstance(fig, list) or len(fig) != 4:
            raise ValueError("每幅图需要标题和三条说明")
        label(fig[0], 22)
        for line in fig[1:]:
            a, _, b = line.partition("|")
            label(a, 10)
            label(b, 40)
    return html


def prepare(s, prior, slot, folder):
    markup = validate(s, prior)
    images = artwork(s, slot)
    write(folder / "story.json", s)
    for name, photo in zip(("cover", "figure1", "figure2"), images):
        (folder / (name + ".jpg")).write_bytes(photo)
    cover, *figures = [base64.b64encode(raw).decode() for raw in images]
    preview = render_body(
        s["body"], ["data:image/jpeg;base64," + img for img in figures]
    )
    tech_radar.atomic_write(
        folder / "article.html",
        '<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        '<main style="max-width:680px;margin:auto">' + preview + "</main>",
    )
    return dict(
        action="draft",
        appid=APPID,
        title=s["title"],
        content=markup,
        cover=cover,
        figures=figures,
    )


def verified(request, response):
    if not response.get("ok") or not response.get("media_id"):
        return False
    saved = response["saved"]
    actual = BeautifulSoup(saved["content"], "html.parser")
    expected = BeautifulSoup(request["content"], "html.parser")
    pictures = actual.find_all("img")
    return (
        saved["title"] == request["title"]
        and saved["thumb_media_id"] == response["thumb"]
        and "".join(actual.get_text().split()) == "".join(expected.get_text().split())
        and len(pictures) == 2
        and all(
            (i.get("src") or i.get("data-src") or "").startswith(
                ("http://", "https://")
            )
            for i in pictures
        )
    )


def process(raw, slot, folder, previous):
    digest = hashlib.sha256(raw).hexdigest()
    result = dict(slot=slot, status="需修订", digest=digest)
    try:
        story = json.loads(raw)
        request = prepare(story, recent(slot), slot, folder)
    except (KeyError, TypeError, AttributeError, ValueError) as exc:
        result["detail"] = (
            str(exc)[:100] if type(exc) is ValueError else "检查 JSON 字段格式"
        )
        return result
    result.update(
        title=story["title"],
        topic_url=story["topic_url"],
        status="待核对",
        attempts=previous.get("attempts", 0) + 1,
    )
    # A crash or an ambiguous add response must never cause a second draft.
    write(folder / "receipt.json", result)
    response = wechat_draft.handle(request)
    if response.get("media_id"):
        tech_radar.atomic_write(folder / "media_id", response["media_id"])
    if verified(request, response):
        result["status"] = "已回查"
    elif not response.get("uncertain") and not response.get("media_id"):
        result.update(status="失败", detail=response.get("error", "服务器拒绝请求"))
    result["time"] = datetime.now(tech_radar.ZONE).isoformat(timespec="seconds")
    return result


def tick(now):
    slot, elapsed = current(now)
    if not slot:
        return
    folder = ARCHIVE / slot
    folder.mkdir(parents=True, exist_ok=True)
    receipt = folder / "receipt.json"
    done = folder / "reported"
    if done.exists():
        return
    previous = json.loads(receipt.read_text()) if receipt.exists() else {}
    if not (folder / "board.sent").exists() and not previous:
        try:
            snapshot = board(slot, folder)
        except ValueError:
            snapshot = dict(
                slot=slot, recent=recent(slot), candidates=[], error="采集失败"
            )
        push(fetch(), "board.json", snapshot)
        write(folder / "board.sent", True)
    if elapsed < 0:
        return
    head = fetch()
    target = "receipts/" + slot + ".json"
    if (
        previous.get("status") in ("待核对", "已回查")
        or previous.get("attempts", 0) >= 3
    ):
        push(head, target, previous)
        write(done, True)
        return
    raw = read_file(head, "inbox/" + slot + ".json")
    if not raw:
        return
    if (
        previous.get("status") == "需修订"
        and previous["digest"] == hashlib.sha256(raw).hexdigest()
    ):
        if not (folder / "revision.sent").exists():
            push(head, target, previous)
            write(folder / "revision.sent", True)
        return
    if (
        previous.get("status") == "失败"
        and now.timestamp() - receipt.stat().st_mtime < 180
    ):
        return
    result = process(raw, slot, folder, previous)
    write(receipt, result)
    (folder / "revision.sent").unlink(missing_ok=True)
    push(head, target, result)
    if result["status"] in ("已回查", "待核对") or result.get("attempts", 0) >= 3:
        write(done, True)
    elif result["status"] == "需修订":
        write(folder / "revision.sent", True)


def export(request):
    if request.get("appid") != APPID or request.get("action") != "sync":
        return {"error": "请核对云端账号"}
    articles = []
    for path in sorted(ARCHIVE.glob("????-??-??-??/receipt.json")):
        folder = path.parent
        if folder.name in request["known"]:
            continue
        receipt = json.loads(path.read_text())
        if receipt["status"] != "已回查":
            continue
        if len(articles) >= 6:
            return dict(ok=True, articles=articles, more=True)
        photos = [
            base64.b64encode((folder / name).read_bytes()).decode()
            for name in ("cover.jpg", "figure1.jpg", "figure2.jpg")
        ]
        articles.append(
            dict(
                story=json.loads((folder / "story.json").read_text()),
                receipt=receipt,
                photos=photos,
            )
        )
    return dict(ok=True, articles=articles, more=False)


if __name__ == "__main__" and sys.argv[1:] == ["--export"]:
    print(json.dumps(export(json.load(sys.stdin))))
elif __name__ == "__main__":
    os.umask(0o077)
    with (ROOT / "dot.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        tick(datetime.now(tech_radar.ZONE))
