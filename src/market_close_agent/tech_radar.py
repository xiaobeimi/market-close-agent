"""Public technology feeds. Scores compare signals within each source first."""

import json
import math
import os
import re
import tempfile
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from difflib import SequenceMatcher
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

ZONE = ZoneInfo("Asia/Shanghai")
HN = "Hacker News"
GH = "GitHub Trending"
FEEDS = {
    HN: "https://hn.algolia.com/api/v1/search?tags=front_page&hitsPerPage=35",
    GH: "https://github.com/trending?since=daily",
    "V2EX": "https://www.v2ex.com/api/topics/hot.json",
    "IT之家": "https://www.ithome.com/rss/",
    "开源中国": "https://www.oschina.net/news/rss",
    "爱范儿": "https://www.ifanr.com/feed",
    "少数派": "https://sspai.com/feed",
    "36氪": "https://www.36kr.com/feed",
}


def atomic_write(path: Path, value: str):
    path.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False, encoding="utf-8") as f:
        f.write(value)
    os.replace(f.name, path)


def parse(source: str, data: bytes):
    if source == HN:
        for hit in json.loads(data)["hits"]:
            page = "https://news.ycombinator.com/item?id=" + str(hit["objectID"])
            yield dict(title=hit["title"], url=hit.get("url") or page, discussion=page,
                       points=hit.get("points") or 0, comments=hit.get("num_comments") or 0,
                       timestamp=hit["created_at_i"])
    elif source == GH:
        for row in BeautifulSoup(data, "html.parser").select("article.Box-row"):
            link = row.select_one("h2 a[href]")
            match = re.search(r"([\d,]+) stars? today", row.get_text(" ", strip=True))
            if not link or not match:
                continue
            name = link["href"].strip("/")
            summary = row.find("p")
            yield dict(title=name, url="https://github.com/" + name,
                       summary=summary.get_text(" ", strip=True)[:220] if summary else "",
                       stars=int(match[1].replace(",", "")))
    elif source == "V2EX":
        for hit in json.loads(data):
            node = hit["node"]["name"]
            if node in ("life", "promotions", "deals", "all4all", "jobs"):
                continue
            yield dict(title=hit["title"], url=hit["url"], comments=hit["replies"],
                       timestamp=hit["created"], summary=hit["content"][:200])
    else:
        for item in ET.fromstring(data).findall("./channel/item")[:60]:
            try:
                stamp = parsedate_to_datetime(item.findtext("pubDate", ""))
            except (TypeError, ValueError):
                try:
                    stamp = datetime.strptime(item.findtext("pubDate", ""), "%Y-%m-%d %H:%M:%S %z")
                except ValueError:
                    continue
            yield dict(title=item.findtext("title", "").strip(),
                       url=item.findtext("link", "").split("?utm_")[0].strip(),
                       timestamp=stamp.timestamp())


def _feed(source: str) -> tuple[list, str]:
    try:
        result = requests.get(FEEDS[source], timeout=(5, 12),
                              headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/132.0.0.0 Safari/537.36"})
        result.raise_for_status()
        items = list(parse(source, result.content))
        return items, "" if items else "未解析到内容"
    except (requests.RequestException, ET.ParseError, KeyError, ValueError, TypeError, AttributeError) as exc:
        return [], type(exc).__name__


def similar(a: str, b: str) -> bool:
    def normalize(s):
        return re.sub(r"[\W_]", "", s.lower())[:160]
    a, b = normalize(a), normalize(b)
    return bool(a and b) and SequenceMatcher(None, a, b).ratio() >= .72


def rank(feeds: dict, now: datetime, recent: list[tuple[str, str]]) -> list[dict]:
    result = []
    seen = set()
    for source, rows in feeds.items():
        for index, entry in enumerate(rows):
            title, url = entry["title"], entry["url"]
            if not title or not url.startswith(("https://", "http://")) or not urlsplit(url).netloc:
                continue
            hours = (now.timestamp() - entry.get("timestamp", now.timestamp())) / 3600
            if hours > 48 or hours < -1 or url in seen:
                continue
            seen.add(url)
            # Comments are a discussion signal, not evidence of opposing views.
            comments = entry.get("comments", 0)
            points = entry.get("points", 0)
            stars = entry.get("stars", 0)
            position = 1 - index / max(1, len(rows))
            if source == HN:
                interest = .45 * math.log1p(points) / math.log(1501) + .55 * math.log1p(comments) / math.log(501)
                signal = f"{points} 分 · {comments} 条评论"
            elif source == GH:
                interest = math.log1p(stars) / math.log(2501)
                signal = f"今日新增 {stars} Star"
            elif source == "V2EX":
                interest = math.log1p(comments) / math.log(201)
                signal = f"{comments} 条回复"
            else:
                interest = .32 * position
                signal = "资讯流 · 无互动数据"
            row = dict(entry, source=source, signal=signal, position=index+1,
                       age=round(max(hours, 0), 1),
                       score=60 * min(interest, 1) + 15 * position + 20 * 2 ** (-max(hours, 0) / 18))
            row["used"] = any(url == u or similar(title, t) for u, t in recent)
            result.append(row)
    for row in result:
        # Only compare headlines with sufficient shared text. Similarity is a lead for review.
        corroboration = {other["source"] for other in result
                         if other["source"] != row["source"] and
                         len(other["title"]) >= 8 and
                         similar(row["title"], other["title"])}
        row["also"] = sorted(corroboration)
        row["score"] = round(row["score"] + min(5, 3 * len(corroboration)), 1)
    return sorted(result, key=lambda r: -r["score"])


def collect(state: Path, recent: list[tuple[str, str]]) -> dict:
    with ThreadPoolExecutor(max_workers=len(FEEDS)) as pool:
        responses = dict(zip(FEEDS, pool.map(_feed, FEEDS)))
    now = datetime.now(ZONE)
    ranked = rank({k: v[0] for k, v in responses.items()}, now, recent)
    counts = {k: {"count": sum(item["source"] == k for item in ranked), "error": v[1]}
              for k, v in responses.items()}
    snapshot = {"time": now.isoformat(timespec="seconds"), "feeds": counts, "items": ranked}
    if not ranked:
        raise ValueError("本轮没有可用资讯，未覆盖上次结果")
    atomic_write(state / "tech/latest.json", json.dumps(snapshot, ensure_ascii=False, indent=2))
    return snapshot
