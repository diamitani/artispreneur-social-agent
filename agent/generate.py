"""Builds one slot's piece: media files + captions + a piece.json manifest. Never publishes."""
from __future__ import annotations
import json
import os
import re
import subprocess
from zoneinfo import ZoneInfo
from datetime import date, datetime
from pathlib import Path

from . import daily_video, design, llm, news, spotlight, video
import yaml

ROOT = Path(__file__).resolve().parent.parent


# ---------- guards ----------
def _numbers(s: str) -> set[str]:
    return set(re.findall(r"\d+(?:[.,]\d+)?", s or ""))


def safe(text: str, facts: str, cfg: dict) -> bool:
    """LLM text must not introduce numbers that aren't in the facts, nor banned phrases.
    Allowed phrases (e.g. 'specialist label desks') are stripped before the ban check,
    so a bare 'desk' is still rejected."""
    if not text:
        return False
    low = text.lower()
    scrubbed = low
    for phrase in cfg.get("allowed_phrases") or []:
        scrubbed = scrubbed.replace(phrase.lower(), " ")
    if any(b in scrubbed for b in cfg["banned_phrases"]):
        return False
    if "#" in text:
        return False
    return _numbers(text) <= _numbers(facts)


def cta(cfg: dict, key: str | None = None) -> tuple[str, str, str]:
    """Return (url, short, line) for a promo CTA key (home / shop / academy)."""
    links = cfg["links"]
    key = key or "home"
    url = links.get(key) or links.get("home") or links.get("shop")
    short = links.get(f"{key}_short") or links.get("home_short") or links.get("shop_short")
    line = cfg.get("cta_line") or f"Start Free at {short}"
    return url, short, line


def tags(cfg: dict, slot: str, network: str | None = None) -> str:
    """Hashtag block for a slot. Buffer's TikTok limit is 5 hashtags per post, so
    TikTok captions are capped at 5 (core tags first, then slot tags); Instagram
    keeps the configured max."""
    t = list(dict.fromkeys(cfg["hashtags"]["core"] + cfg["hashtags"].get(slot, [])))
    cap = 5 if network == "tiktok" else cfg["hashtags"]["max"]
    return " ".join(t[:cap])


def _first_sentences(s: str, limit: int = 230) -> str:
    out = ""
    for sent in re.split(r"(?<=[.!?])\s+", s):
        if len(out) + len(sent) > limit:
            break
        out = (out + " " + sent).strip()
    return out or (s[:limit].rsplit(" ", 1)[0] + "…")


# ---------- media library ----------
def library_clip(kind: str, slug: str) -> Path:
    """kind: 'reel-40s' | 'ad-15s'. Local dir (MEDIA_LIBRARY_DIR) or the repo's GitHub release."""
    name = f"v4-{kind}-{slug}.mp4"
    local = Path(os.environ.get("MEDIA_LIBRARY_DIR", ROOT / "media-library"))
    p = local / name
    if not p.exists():
        local.mkdir(parents=True, exist_ok=True)
        repo = os.environ.get("GITHUB_REPOSITORY", "diamitani/artispreneur-social-agent")
        subprocess.run(["gh", "release", "download", "media-library-v4", "-R", repo, "-p", name, "-D", str(local),
                        "--clobber"], check=True)
    return p


# ---------- rotation ----------
def day_index(cfg: dict, d: date) -> int:
    return (d - date.fromisoformat(str(cfg["start_date"]))).days


def calendar30(cfg: dict) -> dict | None:
    p = ROOT / (cfg.get("calendar30") or "config/calendar-30.yaml")
    return yaml.safe_load(p.read_text()) if p.exists() else None


def plan_for(cfg: dict, d: date) -> dict | None:
    """Today's entry of the 30-day calendar, looped by day-of-year from its start_date.
    Adds 'cycle' and the resolved course for course days."""
    cal = calendar30(cfg)
    if not cal:
        return None
    off = (d - date.fromisoformat(str(cal["start_date"]))).days
    if off < 0 or (cal.get("end_date") and d > date.fromisoformat(str(cal["end_date"]))):
        return None
    cycle, i = divmod(off, int(cal.get("cycle_days", 30)))
    day = dict(cal["days"][i])
    day["cycle"] = cycle
    f = dict(day["feature"])
    if f.get("kind") == "course":
        idx = f["course_index"] + cycle * int(cal.get("course_shift_per_cycle", 15))
        f["course"] = cfg["courses"][idx % len(cfg["courses"])]["slug"]
    day["feature"] = f
    return day


BLOCKED_DEFAULT = ("/ein", "/epk", "/workspace", "/academy")


def assert_links_ok(cfg: dict, text: str) -> None:
    """Captions may only link artispreneur.com, /start or /artist-shop."""
    for path in cfg.get("blocked_link_paths") or BLOCKED_DEFAULT:
        if re.search(rf"artispreneur\.com{re.escape(path)}(?![\w-])", text or ""):
            raise ValueError(f"blocked link artispreneur.com{path} in caption")


def used(state: dict, key: str) -> set[str]:
    return {p.get(key) for p in state.get("posts", []) if p.get(key)}


# ---------- pieces ----------
def build_news(cfg, d, out: Path, state) -> dict:
    b, links = cfg["brand"], cfg["links"]
    if cfg["news"].get("daily_video_repo_url"):
        got = daily_video.fetch(cfg, d, out)
        if got:
            return daily_video.piece(*got, d, cta(cfg, "home")[2], tags(cfg, "news"),
                                     tags(cfg, "news", network="tiktok"))
        tz = ZoneInfo(cfg["timezone"])
        hh, mm = map(int, cfg["news"].get("daily_video_fallback_time", "10:00").split(":"))
        if datetime.now(tz) < datetime(d.year, d.month, d.day, hh, mm, tzinfo=tz):
            raise daily_video.NotReady(f"daily video for {d.isoformat()} is not published yet")
        print("[news] no daily video by the fallback time; using the RSS news post instead")
    story = news.pick(cfg, used(state, "news_url"))
    if not story:
        print("[news] no fresh, relevant story; falling back to an Academy lesson")
        return build_course(cfg, d, out, state, slot="news")
    di = day_index(cfg, d)
    ig_type = "carousel" if di % 2 == 1 else "reel"
    facts = f"{story['title']}\n{story['summary']}"
    summary = _first_sentences(story["summary"]) or story["title"]
    gen = llm.chat_json(f"""Brief: today's music-business news post for independent artists.
Source: {story['source']}
Headline: {story['title']}
Feed summary: {story['summary']}
CTA: {cfg.get("cta_line") or "Start Free at artispreneur.com"} (Instagram: say "link in bio"). Positioning you may use: Artispreneur helps artists become entrepreneurs.
Write JSON with keys:
 hook (<= 12 words, a scroll-stopping line about the story, no new facts),
 takeaway (<= 30 words: what this means for an independent artist; opinion/advice is fine, facts only from the brief),
 ig_caption (3 short paragraphs: hook, the news in plain words, takeaway; then 'Source: {story['source']}' and the CTA),
 tiktok_caption (<= 300 chars, ends with 'Source: {story['source']}').""")
    hook = gen.get("hook") if gen and safe(gen.get("hook", ""), facts, cfg) else "Music business news for independent artists"
    takeaway = gen.get("takeaway") if gen and safe(gen.get("takeaway", ""), facts, cfg) else ""
    _, home_short, cta_line = cta(cfg, "home")
    ig_cap = gen.get("ig_caption") if gen and safe(gen.get("ig_caption", ""), facts + cta_line + home_short, cfg) else None
    tt_cap = gen.get("tiktok_caption") if gen and safe(gen.get("tiktok_caption", ""), facts + cta_line + home_short, cfg) else None
    credit = f"Source: {story['source']} — \"{story['title']}\"\n{story['url']}"
    if not ig_cap:
        ig_cap = (f"Today in the music business 📰\n\n{story['title']}\n\n{summary}\n\n"
                  f"Artispreneur helps artists become entrepreneurs. {cta_line} — link in bio.")
    if not tt_cap:
        tt_cap = f"Music business news for independent artists: {story['title']}"
    ig_cap = f"{ig_cap.strip()}\n\n{credit}\n\n{tags(cfg, 'news')}"
    tt_cap = f"{tt_cap.strip()}\n\nSource: {story['source']} {story['url']}\n{cta_line}\n\n{tags(cfg, 'news', network='tiktok')}"
    kicker = f"Music Business Daily · {d.strftime('%b %-d')}"
    body2 = takeaway or summary
    title2 = "What it means for you" if takeaway else "The details"
    foot = f"Source: {story['source']}"
    # 4:5 feed slides + 9:16 video slides
    feed = [design.card(out / "feed-1.jpg", 1080, 1350, b, kicker, story["title"], "", foot, 0, "1/3"),
            design.card(out / "feed-2.jpg", 1080, 1350, b, title2, hook if takeaway else "", body2, foot, 0, "2/3")
            if takeaway else design.card(out / "feed-2.jpg", 1080, 1350, b, title2, "From the report", body2, foot, 0, "2/3"),
            design.end_card(out / "feed-3.jpg", 1080, 1350, b, cta_line, "Artispreneur helps artists become entrepreneurs.")]
    tall = [design.card(out / "v-1.jpg", 1080, 1920, b, kicker, story["title"], "", foot),
            design.card(out / "v-2.jpg", 1080, 1920, b, title2, hook if takeaway else "From the report", body2, foot),
            design.end_card(out / "v-3.jpg", 1080, 1920, b, cta_line, "Artispreneur helps artists become entrepreneurs.")]
    vid = video.slideshow(tall, out / "news-reel.mp4", [5.5, 7.0, 3.5])
    alt = f"Artispreneur news card: {story['title']} (source: {story['source']})"
    outputs = []
    if ig_type == "carousel":
        outputs.append({"network": "instagram", "type": "post", "media": [str(p) for p in feed], "caption": ig_cap, "alt": alt})
    else:
        outputs.append({"network": "instagram", "type": "reel", "media": [str(vid)], "caption": ig_cap, "alt": alt})
    outputs.append({"network": "tiktok", "type": "video", "media": [str(vid)], "caption": tt_cap, "alt": alt})
    return {"kind": "news", "format": f"IG {ig_type} + TikTok video", "title": story["title"], "news_url": story["url"],
            "news_source": story["source"], "cover": str(feed[0] if ig_type == "carousel" else tall[0]),
            "llm_used": bool(gen), "outputs": outputs}


def build_course(cfg, d, out: Path, state, slot="feature", slug: str | None = None) -> dict:
    b, links = cfg["brand"], cfg["links"]
    courses = cfg["courses"]
    recent = [p.get("library") for p in state.get("posts", [])[-30:]]
    start = (day_index(cfg, d) // 2) % len(courses)
    if slug:
        start = next((i for i, c in enumerate(courses) if c["slug"] == slug), start)
    course = next((courses[(start + i) % len(courses)] for i in range(len(courses))
                   if f"reel-40s-{courses[(start + i) % len(courses)]['slug']}" not in recent), courses[start])
    src = library_clip("reel-40s", course["slug"])
    vid = video.prep_clip(src, out / "course-reel.mp4")
    cover = video.frame(vid, out / "cover.jpg", 2.5)
    _, _, cta_line = cta(cfg, "home")
    facts = (f"Artispreneur Academy lesson: {course['title']}. Artispreneur helps artists become entrepreneurs. "
             f"Start it. Run it. Grow it. {cta_line}")
    gen = llm.chat_json(f"""Brief: promote an Artispreneur Academy lesson video.
Lesson title: {course['title']}
Approved facts: {facts}
CTA: {cta_line} (Instagram: "link in bio").
Write JSON with keys: ig_caption (hook line + 2 short practical lines about why this topic matters for an independent artist + CTA; no stats), tiktok_caption (<= 250 chars).""")
    ig = gen.get("ig_caption") if gen and safe(gen.get("ig_caption", ""), facts, cfg) else None
    tt = gen.get("tiktok_caption") if gen and safe(gen.get("tiktok_caption", ""), facts, cfg) else None
    ig = ig or (f"Artispreneur Academy: {course['title']} 🎓\n\nStart it. Run it. Grow it. One workspace for independent musicians.\n\n"
                f"{cta_line} — link in bio.")
    tt = tt or f"Artispreneur Academy: {course['title']}. Start it. Run it. Grow it. {cta_line}"
    ig, tt = f"{ig.strip()}\n\n{tags(cfg, 'feature')}", f"{tt.strip()}\n\n{tags(cfg, 'feature', network='tiktok')}"
    alt = f"Artispreneur Academy lesson video: {course['title']}"
    return {"kind": "course", "format": "IG reel + TikTok video", "title": course["title"], "library": f"reel-40s-{course['slug']}",
            "cover": str(cover), "llm_used": bool(gen), "outputs": [
                {"network": "instagram", "type": "reel", "media": [str(vid)], "caption": ig, "alt": alt},
                {"network": "tiktok", "type": "video", "media": [str(vid)], "caption": tt, "alt": alt}]}


def _sent(t: str) -> str:
    t = t.strip()
    return t if t[-1:] in ".!?" else t + "."


def build_spotlight(cfg, d, out: Path, state, directory=None, research_log=print) -> dict:
    """Real Artist Spotlight: next unused verified directory artist (no repeat within 365
    days), facts re-verified from public pages at post time (>= 2 facts / 2 sources), a
    branded 3-slide carousel + story + TikTok video, caption @-tags the artist and credits
    the public sources. Falls back to an Academy reel when nobody verifies."""
    b = cfg["brand"]
    since = d.toordinal() - 365
    used_handles = {p["spotlight"] for p in state.get("posts", []) if p.get("spotlight") and not p.get("dry_run")
                    and date.fromisoformat(p["date"]).toordinal() >= since}
    res = spotlight.pick(set(used_handles), log=research_log, directory=directory)
    if not res:
        print("[spotlight] no artist verified; falling back to an Academy reel")
        return build_course(cfg, d, out, state)
    _, _, cta_line = cta(cfg, "home")
    name, handle = res["name"], res["handle"]
    facts = res["facts"]
    # every verified fact, fetched pages first, one line each (max 4), deduped
    ordered = sorted(facts, key=lambda f: f["source"] == "Instagram bio")
    lines, seen = [], set()
    for f in ordered:
        t = f["text"].strip().rstrip(".!")
        if not t or t.lower() in seen:
            continue
        seen.add(t.lower())
        label = {"city": "Based in {}", "genre": "Genre: {}", "latest": "Latest release: {}",
                 "press": "Featured: {}"}.get(f["kind"], "{}")
        lines.append(label.format(t) + f" ({f['source']}).")
        if len(lines) == 4:
            break
    srcs = list(dict.fromkeys(f["source"] for f in facts))
    src_line = "Sources: " + ", ".join(srcs)
    body = " ".join(_sent(l.rsplit(" (", 1)[0]) for l in lines[:3])
    feed = [design.card(out / "feed-1.jpg", 1080, 1350, b, "Artist Spotlight", name, f"@{handle}", "Art Means Business.", 2, "1/3"),
            design.card(out / "feed-2.jpg", 1080, 1350, b, "Why we're listening", name, body, src_line, 0, "2/3"),
            design.end_card(out / "feed-3.jpg", 1080, 1350, b, cta_line, f"Follow @{handle}. Independent artists, this is your workspace.")]
    tall = [design.card(out / "v-1.jpg", 1080, 1920, b, "Artist Spotlight", name, f"@{handle}", ""),
            design.card(out / "v-2.jpg", 1080, 1920, b, "Why we're listening", name, body, src_line),
            design.end_card(out / "v-3.jpg", 1080, 1920, b, cta_line, f"Follow @{handle}")]
    story = design.card(out / "story.jpg", 1080, 1920, b, "Artist Spotlight", name, f"Go follow @{handle}", "Art Means Business.", 2)
    vid = video.slideshow(tall, out / "spotlight.mp4", [4.0, 7.0, 3.5])
    tags_all = spotlight.hashtags(res, cfg["hashtags"]["core"], min(6, cfg["hashtags"]["max"]))
    tags_tt = " ".join(tags_all.split()[:5])
    fact_block = "\n".join(f"• {l}" for l in lines)
    credit = "Facts from public sources: " + "; ".join(f"{k} {v}" for k, v in list(res["sources"].items())[:4])
    ig = (f"Artist Spotlight: {name} @{handle} 🎤\n\n{fact_block}\n\nGo give @{handle} a follow and a listen.\n\n"
          f"{credit}\n\nArtispreneur helps artists become entrepreneurs. {cta_line} — link in bio.\n\n{tags_all}")
    tt_handle = res.get("tiktok") or handle
    tt = f"Artist Spotlight: {name} @{tt_handle}. {_sent(lines[0].rsplit(' (', 1)[0]) if lines else ''} Sources: {', '.join(srcs)}. {cta_line}\n\n{tags_tt}"
    alt = f"Artispreneur Artist Spotlight card for {name} (@{handle})"
    return {"kind": "spotlight", "format": "IG carousel + IG story + TikTok video", "title": f"Artist Spotlight: {name}",
            "spotlight": handle, "facts": facts, "cover": str(feed[0]), "llm_used": False, "outputs": [
                {"network": "instagram", "type": "post", "media": [str(p) for p in feed], "caption": ig, "alt": alt},
                {"network": "instagram", "type": "story", "media": [str(story)], "caption": "", "alt": alt,
                 "link": cfg["links"]["home"]},
                {"network": "tiktok", "type": "video", "media": [str(vid)], "caption": tt, "alt": alt}]}


def build_spotlight_nomination(cfg, d, out: Path, state) -> dict:
    b, links = cfg["brand"], cfg["links"]
    approved = [a for a in cfg["spotlights"]["approved"] if a.get("consent") is True]
    done = used(state, "spotlight")
    artist = next((a for a in approved if a["name"] not in done), None)
    if artist:
        head, body = artist["name"], artist.get("line", "")
        ig = f"Artist Spotlight: {artist['name']} {artist.get('handle', '')}\n\n{body}\n\nKnow an independent artist we should feature? Nominate them in the comments."
    else:
        head = "Who's the independent artist everyone should know?"
        body = "Tag them below, or nominate yourself. We only feature artists who say yes in writing."
        ig = ("Artist Spotlight nominations are open 🎤\n\nWho's the independent artist doing the music AND the business right? "
              "Tag them below or nominate yourself.\n\nWe only feature artists who say yes in writing.")
    tt = ig.split("\n\n")[0] + " Tag them or nominate yourself. We only feature artists who say yes in writing."
    _, _, cta_line = cta(cfg, "home")
    feed = [design.card(out / "feed-1.jpg", 1080, 1350, b, "Artist Spotlight", head, body, cta_line, 2)]
    tall = [design.card(out / "v-1.jpg", 1080, 1920, b, "Artist Spotlight", head, body, ""),
            design.end_card(out / "v-2.jpg", 1080, 1920, b, cta_line, "Nominate an independent artist in the comments")]
    vid = video.slideshow(tall, out / "spotlight.mp4", [7.0, 4.0])
    alt = "Artispreneur Artist Spotlight card"
    return {"kind": "spotlight", "format": "IG image post + TikTok video", "title": head, "spotlight": artist["name"] if artist else None,
            "cover": str(feed[0]), "llm_used": False, "outputs": [
                {"network": "instagram", "type": "post", "media": [str(feed[0])], "caption": f"{ig}\n\n{tags(cfg, 'feature')}", "alt": alt},
                {"network": "tiktok", "type": "video", "media": [str(vid)], "caption": f"{tt}\n\n{tags(cfg, 'feature', network='tiktok')}", "alt": alt}]}


def build_promo(cfg, d, out: Path, state, promo_id: str | None = None) -> dict:
    b, links = cfg["brand"], cfg["links"]
    promos = cfg["promos"]
    pr = next((p for p in promos if p["id"] == promo_id), None) or promos[day_index(cfg, d) % len(promos)]
    url, url_short, cta_line = cta(cfg, pr.get("cta") or "home")
    src = library_clip("ad-15s", pr["render"])
    vid = video.prep_clip(src, out / "ad-reel.mp4")
    story = design.card(out / "story.jpg", 1080, 1920, b, "Art Means Business.", pr["hook"], " · ".join(pr["card"]),
                        "Story link ↑  " + cta_line, 2)
    facts = f"{pr['hook']} {pr['body']} {' '.join(pr['card'])} {cta_line}"
    gen = llm.chat_json(f"""Brief: evening promo post for Artispreneur.
Approved copy (use only these claims, you may reorder/tighten): {pr['hook']} {pr['body']}
Tagline: Art Means Business.
CTA: {cta_line} (Instagram: "link in bio").
Write JSON with keys: ig_caption (hook, 2 short paragraphs, CTA), tiktok_caption (<= 250 chars, includes {cta_line}).""")
    ig = gen.get("ig_caption") if gen and safe(gen.get("ig_caption", ""), facts, cfg) else None
    tt = gen.get("tiktok_caption") if gen and safe(gen.get("tiktok_caption", ""), facts, cfg) else None
    first = pr["body"].split(". ")[0].rstrip(".")
    if pr["body"].lower().startswith(pr["hook"].lower()):
        ig = ig or f"{pr['body']}\n\nArt Means Business.\n{cta_line} — link in bio."
        tt = tt or f"{first}. {cta_line}"
    else:
        ig = ig or f"{pr['hook']}\n\n{pr['body']}\n\nArt Means Business.\n{cta_line} — link in bio."
        tt = tt or f"{pr['hook']} {first}. {cta_line}"
    ig, tt = f"{ig.strip()}\n\n{tags(cfg, 'promo')}", f"{tt.strip()}\n\n{tags(cfg, 'promo', network='tiktok')}"
    alt = f"Artispreneur: {pr['hook']}"
    cover = video.frame(vid, out / "cover.jpg", 4.0)
    return {"kind": "promo", "format": "IG reel + IG story (Shop Grid link) + TikTok video", "title": pr["hook"],
            "promo": pr["id"], "library": f"ad-15s-{pr['render']}", "cover": str(cover), "llm_used": bool(gen), "outputs": [
                {"network": "instagram", "type": "reel", "media": [str(vid)], "caption": ig, "alt": alt},
                {"network": "instagram", "type": "story", "media": [str(story)], "caption": "", "alt": alt, "link": url},
                {"network": "tiktok", "type": "video", "media": [str(vid)], "caption": tt, "alt": alt}]}


# ---------- approved calendar pack ----------
def calendar_entry(cfg: dict, d: date) -> dict | None:
    """Today's approved calendar entry from data/calendar.json, or None.
    Same-day only by construction: callers only ever ask for one specific date."""
    path = ROOT / (cfg.get("calendar", {}).get("file") or "data/calendar.json")
    if not path.exists():
        return None
    data = json.loads(path.read_text())
    return data.get(d.isoformat())


def build_calendar(cfg, d, out: Path, state) -> dict:
    """Build the day's approved pack entry: hosted media (URLs) + exact approved captions.
    No generation, no LLM: what Patrick approved is what posts. A pack story's
    story_text is wired as the story post's text (Buffer posts stories as plain
    images; there is no native question sticker, so the art itself carries the
    reply/comments call to action)."""
    entry = calendar_entry(cfg, d)
    if entry is None:
        raise ValueError(f"no calendar entry for {d.isoformat()}")
    media = entry["media"]
    kind = media["kind"]  # reel | carousel
    title = entry.get("title") or d.isoformat()
    alt = entry.get("alt") or f"Artispreneur Academy: {title}"
    outputs = []
    if kind == "reel":
        outputs.append({"network": "instagram", "type": "reel",
                        "media": [{"url": media["video_url"], "kind": "video"}],
                        "caption": entry["ig_caption"], "alt": alt,
                        "cover_url": media.get("cover_url")})
        outputs.append({"network": "tiktok", "type": "video",
                        "media": [{"url": media["video_url"], "kind": "video"}],
                        "caption": entry["tt_caption"], "alt": alt,
                        "cover_url": media.get("cover_url")})
    elif kind == "carousel":
        slides = [{"url": u, "kind": "image"} for u in media["image_urls"]]
        outputs.append({"network": "instagram", "type": "carousel", "media": slides,
                        "caption": entry["ig_caption"], "alt": alt})
        # TikTok photo slideshow: the same image assets in order. (Buffer payload shape
        # carries multiple image assets generically; live TikTok slideshow behaviour is
        # flagged for verification on the first live run.)
        outputs.append({"network": "tiktok", "type": "slideshow", "media": slides,
                        "caption": entry["tt_caption"], "alt": alt})
    else:
        raise ValueError(f"unknown calendar media kind: {kind}")
    if media.get("story_url"):
        story_text = media.get("story_text", "")
        outputs.append({"network": "instagram", "type": "story",
                        "media": [{"url": media["story_url"], "kind": "image"}],
                        "caption": story_text, "alt": alt,
                        "story_text": story_text})
    cover = media.get("cover_url") or (media.get("image_urls") or [None])[0]
    return {"kind": "calendar", "format": f"IG {kind} + TikTok" + (" + IG story" if media.get("story_url") else ""),
            "title": title, "cover": cover, "llm_used": False, "outputs": outputs}


def build(cfg: dict, d: date, slot: str, out_root: Path, state: dict) -> dict:
    out = out_root / d.isoformat() / slot
    out.mkdir(parents=True, exist_ok=True)
    plan = plan_for(cfg, d) or {}
    if slot == "news":
        piece = build_news(cfg, d, out, state)
    elif slot == "feature":
        kind = (plan.get("feature") or {}).get("kind") or ("course" if day_index(cfg, d) % 2 == 1 else "spotlight")
        if os.environ.get("FORCE_FEATURE") in ("spotlight", "course"):
            kind = os.environ["FORCE_FEATURE"]
        if kind == "course":
            piece = build_course(cfg, d, out, state, slug=(plan.get("feature") or {}).get("course"))
        else:
            piece = build_spotlight(cfg, d, out, state)
    elif slot == "promo":
        piece = build_promo(cfg, d, out, state, promo_id=(plan.get("promo") or {}).get("id"))
    elif slot == "calendar":
        piece = build_calendar(cfg, d, out, state)
    else:
        raise ValueError(slot)
    piece.update({"date": d.isoformat(), "slot": slot, "calendar_day": (plan or {}).get("day")})
    for o in piece["outputs"]:
        assert_links_ok(cfg, o.get("caption", ""))
        if o.get("link"):
            assert_links_ok(cfg, o["link"])
    (out / "piece.json").write_text(json.dumps(piece, indent=2, ensure_ascii=False))
    for o in piece["outputs"]:
        if o["caption"]:
            (out / f"caption-{o['network']}-{o['type']}.txt").write_text(o["caption"])
    return piece
