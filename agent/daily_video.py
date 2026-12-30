"""The 9 AM news post: artistdailynews.com's native 9:16 daily video (IG Reel + TikTok).

The video job commits today's manifest and vertical mp4 to its repo. The post is built
only when the manifest is dated for the slot's day, so an old video is never reposted."""
from __future__ import annotations
from datetime import date
from pathlib import Path

import requests


class NotReady(ValueError):
    """The video for this date is not published yet; a later wake tries again."""


def fetch(cfg: dict, d: date, out: Path) -> tuple[dict, Path] | None:
    base = cfg["news"]["daily_video_repo_url"].rstrip("/")
    try:
        r = requests.get(f"{base}/src/data/daily-video.json", timeout=30)
        r.raise_for_status()
        manifest = r.json()
        rel = manifest.get("verticalVideoUrl")
        if manifest.get("dateKey") != d.isoformat() or not rel:
            return None
        v = requests.get(f"{base}/public{rel}", timeout=120)
        v.raise_for_status()
    except (requests.RequestException, ValueError) as e:
        print(f"[news] daily video unavailable: {e}")
        return None
    path = out / f"daily-news-{d.isoformat()}.mp4"
    path.write_bytes(v.content)
    return manifest, path


def stories(manifest: dict) -> list[str]:
    return [f"{c['headline']} ({c['sourceName']})"
            for c in manifest.get("chapters", []) if str(c.get("id", "")).startswith("story-")]


def piece(manifest: dict, video: Path, d: date, cta_line: str, ig_tags: str, tt_tags: str) -> dict:
    title = f"Music business news, {d.strftime('%b')} {d.day}"
    listing = "\n".join(f"• {s}" for s in stories(manifest))
    ig = (f"{title} 📰\n\n{listing}\n\nFull source-linked reports at artistdailynews.com\n\n"
          f"Artispreneur helps artists become entrepreneurs. {cta_line} (link in bio).\n\n{ig_tags}")
    tt = f"{title}\n\n{listing}\n\nFull reports: artistdailynews.com\n{cta_line}\n\n{tt_tags}"
    alt = f"Artist Daily News video briefing for {d.isoformat()}"
    return {"kind": "news", "format": "IG reel + TikTok video (Artist Daily News)", "title": title,
            "news_url": None, "news_source": "artistdailynews.com", "cover": "", "llm_used": False,
            "outputs": [
                {"network": "instagram", "type": "reel", "media": [str(video)], "caption": ig[:2200], "alt": alt},
                {"network": "tiktok", "type": "video", "media": [str(video)], "caption": tt[:2200], "alt": alt}]}
