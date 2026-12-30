from datetime import datetime, date
from zoneinfo import ZoneInfo
import json
from pathlib import Path

from agent.main import due_slot, due_slots, load_cfg, publish, channel_feed_posts
from agent.generate import safe, plan_for, assert_links_ok
from agent.news import on_brand
from agent import spotlight

CT = ZoneInfo("America/Chicago")
ROOT = Path(__file__).resolve().parent.parent


def test_due_slots():
    cfg, st = load_cfg(), {"posts": []}
    assert due_slot(cfg, datetime(2026, 12, 14, 8, 0, tzinfo=CT), st) is None
    assert due_slot(cfg, datetime(2026, 12, 14, 9, 4, tzinfo=CT), st) == "news"
    assert due_slot(cfg, datetime(2026, 12, 14, 13, 20, tzinfo=CT), st) == "feature"
    assert due_slot(cfg, datetime(2026, 12, 14, 17, 31, tzinfo=CT), st) == "promo"
    st = {"posts": [{"date": "2026-12-14", "slot": "news", "dry_run": False}]}
    assert due_slot(cfg, datetime(2026, 12, 14, 10, 0, tzinfo=CT), st) is None
    # summer time: 14:00 UTC = 09:00 CDT
    assert due_slot(cfg, datetime(2027, 6, 1, 14, 0, tzinfo=ZoneInfo("UTC")).astimezone(CT), {"posts": []}) == "news"


def test_catchup_never_backfills():
    cfg, st = load_cfg(), {"posts": []}
    # more than 2h late: skipped, never posted late
    assert due_slot(cfg, datetime(2026, 12, 14, 11, 1, tzinfo=CT), st) is None
    assert due_slot(cfg, datetime(2026, 12, 14, 10, 59, tzinfo=CT), st) == "news"
    # a late wake at 23:00 must not dump the whole day's backlog
    assert due_slots(cfg, datetime(2026, 12, 14, 23, 0, tzinfo=CT), st) == []
    # never more than one slot per wake
    for h in range(24):
        for m in (0, 30):
            assert len(due_slots(cfg, datetime(2026, 12, 14, h, m, tzinfo=CT), st)) <= 1


def test_season_window():
    cfg = load_cfg()
    assert due_slot(cfg, datetime(2027, 12, 12, 9, 5, tzinfo=CT), {"posts": []}) == "news"
    assert due_slot(cfg, datetime(2027, 12, 13, 9, 5, tzinfo=CT), {"posts": []}) is None


def test_daily_channel_cap(monkeypatch):
    cfg = load_cfg()
    monkeypatch.setenv("DRY_RUN", "false")
    st = {"posts": [{"date": "2026-12-14", "slot": s, "dry_run": False,
                     "outputs_done": ["instagram/reel", "tiktok/video", "instagram/story"]} for s in ("a", "b", "c")]}
    assert channel_feed_posts(st, "2026-12-14", "instagram") == 3

    class FakeBuf:
        calls = []

        def create_post(self, *a, **k):
            FakeBuf.calls.append(a)
            return {"id": "x", "status": "sent"}

    piece = {"date": "2026-12-14", "slot": "promo", "outputs": [
        {"network": "instagram", "type": "reel", "media": ["https://x/y.mp4"], "caption": "c"},
        {"network": "instagram", "type": "story", "media": ["https://x/y.jpg"], "caption": ""}]}
    import agent.main as m
    monkeypatch.setattr(m, "save_state", lambda s: None)
    publish(cfg, piece, st, buffer_factory=FakeBuf, exit_on_incomplete=False)
    assert [c[1] for c in FakeBuf.calls] == ["story"]   # reel blocked by cap, story allowed


def test_calendar_loop():
    cfg = load_cfg()
    d1 = plan_for(cfg, date(2026, 12, 12))
    assert d1["day"] == 1 and d1["feature"]["kind"] == "spotlight"
    assert plan_for(cfg, date(2027, 1, 11))["day"] == 1           # 30 days later loops
    assert plan_for(cfg, date(2027, 1, 12))["feature"]["course"] != plan_for(cfg, date(2026, 12, 13))["feature"]["course"]
    assert plan_for(cfg, date(2027, 12, 12)) is not None
    assert plan_for(cfg, date(2027, 12, 13)) is None
    spot = sum(1 for i in range(30) if plan_for(cfg, date.fromordinal(date(2026, 12, 12).toordinal() + i))["feature"]["kind"] == "spotlight")
    assert 13 <= spot <= 17
    ids = {p["id"] for p in cfg["promos"]}
    assert {"free-ein-setup", "free-pro-setup", "free-epk-builder", "start-run-grow", "meet-artie", "readiness-checklist"} <= ids


def test_links_guard():
    cfg = load_cfg()
    assert_links_ok(cfg, "Start Free at artispreneur.com/start or artispreneur.com/artist-shop")
    for bad in ("artispreneur.com/ein", "artispreneur.com/epk", "artispreneur.com/workspace", "https://www.artispreneur.com/academy"):
        try:
            assert_links_ok(cfg, f"go to {bad} now")
            assert False, bad
        except ValueError:
            pass
    text = json.dumps(cfg["links"]) + json.dumps(cfg["promos"])
    for path in ("/ein", "/epk", "/workspace", "/academy"):
        assert f"artispreneur.com{path}\"" not in text


def test_off_brand_news():
    cfg = load_cfg()
    ob, mt = cfg["news"]["off_brand"], cfg["news"]["music_terms"]
    assert not on_brand("Your AI news in 3 minutes: OpenAI's Cyber model shipped", ob, mt)
    assert not on_brand("The NSA says it's not slowing AI, Anthropic bars", ob, mt)
    assert on_brand("Spotify changes royalty payouts for independent artists", ob, mt)


def test_directory_public_only():
    d = json.loads((ROOT / "data" / "artist-directory.json").read_text())
    assert d["count"] == len(d["artists"]) > 0
    for a in d["artists"]:
        blob = json.dumps(a)
        assert not any(k in a for k in ("email", "email_2", "followers", "follower_count", "full_bio"))
        assert a["handle"] and a["instagram"].startswith("https://www.instagram.com/")
        import re
        assert not re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", blob), a["handle"]


def test_spotlight_hashtags_max6():
    res = {"genre": "Hip-Hop", "facts": [{"kind": "city", "text": "Chicago, IL"}]}
    tags = spotlight.hashtags(res, ["#IndependentArtist", "#MusicBusiness", "#Artispreneur"], 6).split()
    assert len(tags) <= 6 and "#ArtistSpotlight" in tags


def test_guard():
    cfg = load_cfg()
    assert safe("Streaming payouts are shifting. Know your rights.", "payouts rose 12%", cfg)
    assert not safe("Payouts rose 40%", "payouts rose 12%", cfg)
    assert not safe("Meet your new label desk", "", cfg)
    assert safe("Artie delegates to specialist label desks.", "specialist label desks", cfg)


def test_schedule_ahead_queues_once_and_never_backfills(monkeypatch, tmp_path):
    import agent.main as m
    cfg, st = load_cfg(), {"posts": []}
    monkeypatch.setenv("DRY_RUN", "false")
    monkeypatch.setattr(m, "save_state", lambda s: None)
    monkeypatch.setattr(m, "slot_needs_upload", lambda c, s: False)
    monkeypatch.setitem(cfg["buffer"], "media_host", None)
    calls = []

    class FakeBuf:
        def create_post(self, *a, **k):
            calls.append((a[0], a[1], k.get("due_at")))
            return {"id": "x", "status": "scheduled"}

    def build(c, d, slot, out, state):
        return {"date": d.isoformat(), "slot": slot, "outputs": [
            {"network": "tiktok", "type": "video", "media": ["https://x/y.mp4"], "caption": slot}]}

    now = datetime(2026, 12, 30, 16, 0, tzinfo=CT)   # 9:00 and 13:00 are past: no back-fill
    m.run_due(cfg, st, now, tmp_path, buffer_factory=FakeBuf, build_fn=build)
    assert [d.strftime("%d %H:%M") for _, _, d in calls] == ["30 17:30", "31 09:00"] or \
           [d.strftime("%d %H:%M") for _, _, d in calls] == ["30 17:30"]
    n = len(calls)
    m.run_due(cfg, st, now, tmp_path, buffer_factory=FakeBuf, build_fn=build)
    assert len(calls) == n                            # second wake adds nothing
    m.run_due(cfg, st, datetime(2026, 12, 30, 17, 40, tzinfo=CT), tmp_path, buffer_factory=FakeBuf, build_fn=build)
    assert [s for s in st["posts"] if s["date"] == "2026-12-30" and s["slot"] == "promo"].__len__() == 1


def test_daily_video_replaces_rss_news_and_waits_for_todays_file(monkeypatch, tmp_path):
    from datetime import date
    from agent import daily_video, generate, main

    cfg = main.load_cfg()
    manifest = {"chapters": [{"id": "intro"}, {"id": "story-1", "headline": "A", "sourceName": "B"}]}
    clip = tmp_path / "v.mp4"
    monkeypatch.setattr(daily_video, "fetch", lambda *a: (manifest, clip))
    monkeypatch.setattr(generate.news, "pick", lambda *a, **k: (_ for _ in ()).throw(AssertionError("RSS used")))
    p = generate.build_news(cfg, date(2099, 1, 1), tmp_path, {"posts": []})
    assert [o["network"] + "/" + o["type"] for o in p["outputs"]] == ["instagram/reel", "tiktok/video"]

    monkeypatch.setattr(daily_video, "fetch", lambda *a: None)
    try:
        generate.build_news(cfg, date(2099, 1, 1), tmp_path, {"posts": []})
    except daily_video.NotReady:
        return
    raise AssertionError("expected NotReady before the fallback time")
