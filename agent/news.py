"""Pick one real, recent, artist-relevant story from public RSS feeds. Facts come only from the feed."""
from __future__ import annotations
import calendar
import html
import re
import time
import feedparser
import requests

UA = "ArtispreneurSocialAgent/1.0 (+https://www.artispreneur.com)"


def _clean(s: str) -> str:
    s = html.unescape(re.sub(r"<[^>]+>", " ", s or ""))
    s = re.sub(r"\s+", " ", s).strip()
    s = re.sub(r"The post .* appeared first on .*$", "", s).strip()
    s = re.sub(r"(\s*(…|\.\.\.)?\s*(Continued|Read more|Source))+\s*$", "", s).strip()
    return s


def fetch(cfg: dict) -> list[dict]:
    items = []
    for feed in cfg["news"]["feeds"]:
        try:
            r = requests.get(feed["url"], headers={"User-Agent": UA}, timeout=20)
            r.raise_for_status()
            parsed = feedparser.parse(r.content)
        except Exception as e:  # one dead feed should not stop the slot
            print(f"[news] {feed['name']}: {e}")
            continue
        for e in parsed.entries[:40]:
            ts = e.get("published_parsed") or e.get("updated_parsed")
            items.append({
                "source": feed["name"],
                "title": _clean(e.get("title", "")),
                "url": e.get("link", ""),
                "summary": _clean(e.get("summary", ""))[:900],
                "published": calendar.timegm(ts) if ts else 0,
            })
    return items


def pick(cfg: dict, used_urls: set[str], now: float | None = None) -> dict | None:
    now = now or time.time()
    max_age = cfg["news"]["max_age_hours"] * 3600
    kws = [k.lower() for k in cfg["news"]["keywords"]]
    avoid = [a.lower() for a in cfg["news"]["avoid"]]
    best, best_score = None, 0.0
    for it in fetch(cfg):
        if not it["title"] or not it["url"] or it["url"] in used_urls:
            continue
        age = now - it["published"] if it["published"] else max_age
        if age > max_age or age < -3600:
            continue
        text = f" {it['title']} {it['summary']} ".lower()
        if any(a in text for a in avoid):
            continue
        hits = sum(1 for k in kws if k in text)
        title_hits = sum(1 for k in kws if k in f" {it['title'].lower()} ")
        if hits == 0:
            continue
        score = hits + 2 * title_hits + 3 * (1 - age / max_age)
        if "independent" in text or "indie" in text or "songwriter" in text:
            score += 3
        if score > best_score:
            best, best_score = it, score
    return best
