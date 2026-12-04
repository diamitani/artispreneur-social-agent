"""Builds one slot's piece: media files + captions + a piece.json manifest. Never publishes."""
from __future__ import annotations
import json
import os
import re
import subprocess
from datetime import date
from pathlib import Path

from . import design, llm, news, video

ROOT = Path(__file__).resolve().parent.parent


# ---------- guards ----------
def _numbers(s: str) -> set[str]:
    return set(re.findall(r"\d+(?:[.,]\d+)?", s or ""))


def safe(text: str, facts: str, cfg: dict) -> bool:
    """LLM text must not introduce numbers that aren't in the facts, nor banned phrases."""
    if not text:
        return False
    low = text.lower()
    if any(b in low for b in cfg["banned_phrases"]):
        return False
    if "#" in text:
        return False
    return _numbers(text) <= _numbers(facts)


def tags(cfg: dict, slot: str) -> str:
    t = list(dict.fromkeys(cfg["hashtags"]["core"] + cfg["hashtags"].get(slot, [])))
    return " ".join(t[: cfg["hashtags"]["max"]])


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
    return (d - date.fromisoformat(cfg["start_date"])).days


def used(state: dict, key: str) -> set[str]:
    return {p.get(key) for p in state.get("posts", []) if p.get(key)}


# ---------- pieces ----------
def build_news(cfg, d, out: Path, state) -> dict:
    b, links = cfg["brand"], cfg["links"]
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
CTA: free agents for the business side at {links['shop_short']} (Instagram: say "link in bio").
Write JSON with keys:
 hook (<= 12 words, a scroll-stopping line about the story, no new facts),
 takeaway (<= 30 words: what this means for an independent artist; opinion/advice is fine, facts only from the brief),
 ig_caption (3 short paragraphs: hook, the news in plain words, takeaway; then 'Source: {story['source']}' and the CTA),
 tiktok_caption (<= 300 chars, ends with 'Source: {story['source']}').""")
    hook = gen.get("hook") if gen and safe(gen.get("hook", ""), facts, cfg) else "Music business news for independent artists"
    takeaway = gen.get("takeaway") if gen and safe(gen.get("takeaway", ""), facts, cfg) else ""
    ig_cap = gen.get("ig_caption") if gen and safe(gen.get("ig_caption", ""), facts + links["shop_short"], cfg) else None
    tt_cap = gen.get("tiktok_caption") if gen and safe(gen.get("tiktok_caption", ""), facts + links["shop_short"], cfg) else None
    credit = f"Source: {story['source']} — \"{story['title']}\"\n{story['url']}"
    if not ig_cap:
        ig_cap = (f"Today in the music business 📰\n\n{story['title']}\n\n{summary}\n\n"
                  f"Want the business side handled while you make the music? Free agents for independent artists, link in bio → {links['shop_short']}")
    if not tt_cap:
        tt_cap = f"Music business news for independent artists: {story['title']}"
    ig_cap = f"{ig_cap.strip()}\n\n{credit}\n\n{tags(cfg, 'news')}"
    tt_cap = f"{tt_cap.strip()}\n\nSource: {story['source']} {story['url']}\n{links['shop_short']}\n\n{tags(cfg, 'news')}"
    kicker = f"Music Business Daily · {d.strftime('%b %-d')}"
    body2 = takeaway or summary
    title2 = "What it means for you" if takeaway else "The details"
    foot = f"Source: {story['source']}"
    # 4:5 feed slides + 9:16 video slides
    feed = [design.card(out / "feed-1.jpg", 1080, 1350, b, kicker, story["title"], "", foot, 0, "1/3"),
            design.card(out / "feed-2.jpg", 1080, 1350, b, title2, hook if takeaway else "", body2, foot, 0, "2/3")
            if takeaway else design.card(out / "feed-2.jpg", 1080, 1350, b, title2, "From the report", body2, foot, 0, "2/3"),
            design.end_card(out / "feed-3.jpg", 1080, 1350, b, links["shop_short"], "Free agents for the business side of music")]
    tall = [design.card(out / "v-1.jpg", 1080, 1920, b, kicker, story["title"], "", foot),
            design.card(out / "v-2.jpg", 1080, 1920, b, title2, hook if takeaway else "From the report", body2, foot),
            design.end_card(out / "v-3.jpg", 1080, 1920, b, links["shop_short"], "Free agents for the business side of music")]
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


def build_course(cfg, d, out: Path, state, slot="feature") -> dict:
    b, links = cfg["brand"], cfg["links"]
    courses = cfg["courses"]
    recent = [p.get("library") for p in state.get("posts", [])[-30:]]
    start = (day_index(cfg, d) // 2) % len(courses)
    course = next((courses[(start + i) % len(courses)] for i in range(len(courses))
                   if f"reel-40s-{courses[(start + i) % len(courses)]['slug']}" not in recent), courses[start])
    src = library_clip("reel-40s", course["slug"])
    vid = video.prep_clip(src, out / "course-reel.mp4")
    cover = video.frame(vid, out / "cover.jpg", 2.5)
    facts = f"Artispreneur Academy lesson: {course['title']}. Free Academy courses and eBooks at {links['academy_short']}."
    gen = llm.chat_json(f"""Brief: promote an Artispreneur Academy lesson video.
Lesson title: {course['title']}
Approved facts: {facts}
CTA: watch the full lesson at {links['academy_short']} (Instagram: "link in bio").
Write JSON with keys: ig_caption (hook line + 2 short practical lines about why this topic matters for an independent artist + CTA; no stats), tiktok_caption (<= 250 chars).""")
    ig = gen.get("ig_caption") if gen and safe(gen.get("ig_caption", ""), facts, cfg) else None
    tt = gen.get("tiktok_caption") if gen and safe(gen.get("tiktok_caption", ""), facts, cfg) else None
    ig = ig or (f"Artispreneur Academy: {course['title']} 🎓\n\nThe business side is part of the art. Here's the lesson "
                f"in under a minute.\n\nFree Academy courses and eBooks, link in bio → {links['academy_short']}")
    tt = tt or f"Artispreneur Academy: {course['title']}. Free Academy courses and eBooks at {links['academy_short']}"
    ig, tt = f"{ig.strip()}\n\n{tags(cfg, 'feature')}", f"{tt.strip()}\n\n{tags(cfg, 'feature')}"
    alt = f"Artispreneur Academy lesson video: {course['title']}"
    return {"kind": "course", "format": "IG reel + TikTok video", "title": course["title"], "library": f"reel-40s-{course['slug']}",
            "cover": str(cover), "llm_used": bool(gen), "outputs": [
                {"network": "instagram", "type": "reel", "media": [str(vid)], "caption": ig, "alt": alt},
                {"network": "tiktok", "type": "video", "media": [str(vid)], "caption": tt, "alt": alt}]}


def build_spotlight(cfg, d, out: Path, state) -> dict:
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
    feed = [design.card(out / "feed-1.jpg", 1080, 1350, b, "Artist Spotlight", head, body, links["shop_short"], 2)]
    tall = [design.card(out / "v-1.jpg", 1080, 1920, b, "Artist Spotlight", head, body, ""),
            design.end_card(out / "v-2.jpg", 1080, 1920, b, links["shop_short"], "Nominate an independent artist in the comments")]
    vid = video.slideshow(tall, out / "spotlight.mp4", [7.0, 4.0])
    alt = "Artispreneur Artist Spotlight card"
    return {"kind": "spotlight", "format": "IG image post + TikTok video", "title": head, "spotlight": artist["name"] if artist else None,
            "cover": str(feed[0]), "llm_used": False, "outputs": [
                {"network": "instagram", "type": "post", "media": [str(feed[0])], "caption": f"{ig}\n\n{tags(cfg, 'feature')}", "alt": alt},
                {"network": "tiktok", "type": "video", "media": [str(vid)], "caption": f"{tt}\n\n{tags(cfg, 'feature')}", "alt": alt}]}


def build_promo(cfg, d, out: Path, state) -> dict:
    b, links = cfg["brand"], cfg["links"]
    promos = cfg["promos"]
    pr = promos[day_index(cfg, d) % len(promos)]
    url_short = links["shop_short"] if pr["cta"] == "shop" else links["academy_short"]
    url = links["shop"] if pr["cta"] == "shop" else links["academy"]
    src = library_clip("ad-15s", pr["render"])
    vid = video.prep_clip(src, out / "ad-reel.mp4")
    story = design.card(out / "story.jpg", 1080, 1920, b, "Artispreneur", pr["hook"], " · ".join(pr["card"]),
                        "Tap the link ↑  " + url_short, 2)
    facts = f"{pr['hook']} {pr['body']} {' '.join(pr['card'])}"
    gen = llm.chat_json(f"""Brief: evening promo post for Artispreneur.
Approved copy (use only these claims, you may reorder/tighten): {pr['hook']} {pr['body']}
CTA: {url_short} (Instagram: "link in bio").
Write JSON with keys: ig_caption (hook, 2 short paragraphs, CTA), tiktok_caption (<= 250 chars, includes {url_short}).""")
    ig = gen.get("ig_caption") if gen and safe(gen.get("ig_caption", ""), facts + url_short, cfg) else None
    tt = gen.get("tiktok_caption") if gen and safe(gen.get("tiktok_caption", ""), facts + url_short, cfg) else None
    ig = ig or f"{pr['hook']}\n\n{pr['body']}\n\nLink in bio → {url_short}"
    tt = tt or f"{pr['hook']} {pr['body'].split('. ')[0]}. {url_short}"
    ig, tt = f"{ig.strip()}\n\n{tags(cfg, 'promo')}", f"{tt.strip()}\n\n{tags(cfg, 'promo')}"
    alt = f"Artispreneur: {pr['hook']}"
    cover = video.frame(vid, out / "cover.jpg", 4.0)
    return {"kind": "promo", "format": "IG reel + IG story (link sticker) + TikTok video", "title": pr["hook"],
            "promo": pr["id"], "library": f"ad-15s-{pr['render']}", "cover": str(cover), "llm_used": bool(gen), "outputs": [
                {"network": "instagram", "type": "reel", "media": [str(vid)], "caption": ig, "alt": alt},
                {"network": "instagram", "type": "story", "media": [str(story)], "caption": "", "alt": alt, "link": url},
                {"network": "tiktok", "type": "video", "media": [str(vid)], "caption": tt, "alt": alt}]}


def build(cfg: dict, d: date, slot: str, out_root: Path, state: dict) -> dict:
    out = out_root / d.isoformat() / slot
    out.mkdir(parents=True, exist_ok=True)
    if slot == "news":
        piece = build_news(cfg, d, out, state)
    elif slot == "feature":
        piece = build_course(cfg, d, out, state) if day_index(cfg, d) % 2 == 1 else build_spotlight(cfg, d, out, state)
    elif slot == "promo":
        piece = build_promo(cfg, d, out, state)
    else:
        raise ValueError(slot)
    piece.update({"date": d.isoformat(), "slot": slot})
    (out / "piece.json").write_text(json.dumps(piece, indent=2, ensure_ascii=False))
    for o in piece["outputs"]:
        if o["caption"]:
            (out / f"caption-{o['network']}-{o['type']}.txt").write_text(o["caption"])
    return piece
