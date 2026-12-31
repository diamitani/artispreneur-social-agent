"""CLI.
  python -m agent.main run-due              # cron entry: publishes every slot due now (CT), calendar first
  python -m agent.main run --slot news      # build + publish one slot now (manual)
  python -m agent.main preview --date 2026-12-04   # build all slots for a date + contact sheet, never posts
  python -m agent.main check                # verify the Buffer key, channels and scopes, never posts
DRY_RUN defaults to true: nothing reaches Buffer unless DRY_RUN=false is set explicitly.
Dry-run makes no Buffer calls: the exact createPost payloads are printed instead.
Dry-run is Buffer-free, not network-free: building generated slots (news/feature/promo)
may still fetch RSS feeds, call the LLM, and download release clips. The calendar slot
build is local-only (data/calendar.json + hosted media URLs)."""
from __future__ import annotations
import argparse
import json
import os
import sys
from datetime import datetime, date, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

from . import design, generate, hosting, qc
from .daily_video import NotReady
from .buffer import Buffer, build_create_post_input, url_asset

ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / "state" / "posted.json"

# Slots whose media is generated locally (files on disk). In URL media mode they can
# never post (Buffer would need an upload, which needs the assets:write scope), so a
# wake marks them done-as-skipped for the day instead of retrying them forever.
GENERATED_SLOTS = ("news", "feature", "promo")
SKIP_REASON = "skipped: requires upload mode (Buffer key lacks assets:write)"
# Per-wake loop cap: 4 slots exist, so 10 iterations is generous headroom while still
# guaranteeing the wake terminates even if state handling regresses.
MAX_WAKE_ITERATIONS = 10
LOCAL_FILE_MARKER = "media_mode=url cannot post local file"


def load_cfg():
    return yaml.safe_load((ROOT / "config" / "agent.yaml").read_text())


def load_state():
    return json.loads(STATE.read_text()) if STATE.exists() else {"posts": []}


def save_state(s):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(s, indent=2, ensure_ascii=False) + "\n")


def dry_run() -> bool:
    return os.environ.get("DRY_RUN", "true").strip().lower() != "false"


def media_mode(cfg) -> str:
    return (cfg.get("buffer", {}).get("media_mode") or "url").strip().lower()


def media_host(cfg) -> str | None:
    return (cfg.get("buffer", {}).get("media_host") or "").strip().lower() or None


def slot_needs_upload(cfg, slot: str) -> bool:
    """True when the slot's media is local files and the configured Buffer mode cannot
    post local files (URL mode). Calendar media is hosted by URL, so it never needs
    an upload; in upload mode every slot can post."""
    return slot in GENERATED_SLOTS and media_mode(cfg) == "url" and not media_host(cfg)


def output_key(o) -> str:
    return f"{o['network']}/{o['type']}"


def done_outputs(state, day: str, slot: str) -> set[str]:
    """Output keys (e.g. 'instagram/reel') already posted for date+slot.
    Legacy entries (no outputs_done) count as fully done only when they recorded no errors."""
    done: set[str] = set()
    for p in state.get("posts", []):
        if p.get("date") != day or p.get("slot") != slot or p.get("dry_run"):
            continue
        if p.get("outputs_done") is not None:
            done.update(p["outputs_done"])
        elif not p.get("errors"):
            done.add("*")  # legacy clean entry: whole slot done
    return done


def slot_done(state, day: str, slot: str) -> bool:
    """A slot is done when it completed, or when it was marked done-as-skipped for the
    day (URL-mode generated slots). Dry-run entries never count."""
    done = done_outputs(state, day, slot)
    if "*" in done:
        return True
    for p in state.get("posts", []):
        if p.get("date") == day and p.get("slot") == slot and not p.get("dry_run"):
            if p.get("complete") or p.get("skipped_reason"):
                return True
    return False


def max_late(cfg) -> int:
    return int(cfg.get("max_late_minutes", 120))


def in_season(cfg, d: date) -> bool:
    """Posting runs from start_date through end_date (the 365-day loop) unless extended."""
    start = date.fromisoformat(str(cfg.get("start_date", "2000-01-01")))
    end = date.fromisoformat(str(cfg["end_date"])) if cfg.get("end_date") else None
    return d >= start and (end is None or d <= end)


def channel_feed_posts(state, day: str, network: str) -> int:
    """Live feed outputs (stories excluded) already posted to one network on one day."""
    n = 0
    for p in state.get("posts", []):
        if p.get("date") != day or p.get("dry_run"):
            continue
        for k in p.get("outputs_done") or []:
            net, _, typ = k.partition("/")
            if net == network and typ != "story":
                n += 1
    return n


def due_slots(cfg, now: datetime, state) -> list[str]:
    """Every unfinished slot due at `now`, in wake priority order: calendar FIRST, then
    generated slots most-recent-first. A generated slot is due within
    catchup_window_minutes of its start (GitHub cron often starts hours late; a strict
    window would silently skip the day). The calendar slot is same-day only: today's
    approved entry is due any time from its start until 23:59 CT, and a past day's
    entry is never due. Slots already done or done-as-skipped are excluded."""
    today = now.date().isoformat()
    if not in_season(cfg, now.date()):
        return []
    # Never back-fill: anything more than max_late_minutes (2h) past its time is skipped.
    catchup = min(int(cfg.get("catchup_window_minutes", max_late(cfg))), max_late(cfg))
    calendar_entry = generate.calendar_entry(cfg, now.date())
    due = []
    for s in cfg["slots"]:
        hh, mm = map(int, s["time"].split(":"))
        start = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if slot_done(state, today, s["id"]):
            continue
        if s["id"] == "calendar":
            if calendar_entry is None:
                continue
            if start <= now < start + timedelta(minutes=catchup):
                due.append((start, s["id"]))
        elif start <= now < start + timedelta(minutes=catchup):
            due.append((start, s["id"]))
    calendar_first = [sid for _, sid in due if sid == "calendar"]
    generated = [sid for _, sid in sorted(due, reverse=True) if sid != "calendar"]
    return (calendar_first + generated)[: int(cfg.get("max_slots_per_wake", 1))]


def upcoming_slots(cfg, now: datetime, state) -> list[tuple[datetime, str]]:
    """Unfinished slots still ahead of `now` (today or tomorrow) that are close enough to
    hand to Buffer as scheduled posts (schedule_ahead_hours per slot id). GitHub starts
    cron runs hours late, so waiting for a slot's own time misses it; any earlier wake
    queues it instead and Buffer publishes it on time."""
    lead = cfg.get("schedule_ahead_hours") or {}
    out = []
    for offset in (0, 1):
        day = now.date() + timedelta(days=offset)
        if not in_season(cfg, day):
            continue
        for s in cfg["slots"]:
            hours = lead.get(s["id"])
            if not hours or s["id"] == "calendar":
                continue
            hh, mm = map(int, s["time"].split(":"))
            start = datetime(day.year, day.month, day.day, hh, mm, tzinfo=now.tzinfo)
            if now < start <= now + timedelta(hours=hours) and not slot_done(state, day.isoformat(), s["id"]):
                out.append((start, s["id"]))
    return sorted(out)


def checked(build_fn, cfg, day, slot, out, state):
    """qc.checked_build for the real builder; test doubles are passed straight through."""
    if build_fn is generate.build:
        return qc.checked_build(build_fn, cfg, day, slot, out, state)
    return build_fn(cfg, day, slot, out, state)


def due_slot(cfg, now: datetime, state) -> str | None:
    """The highest-priority due slot (first of due_slots), or None. Kept for callers
    and tests that ask for a single slot; run-due processes the full due_slots list."""
    slots = due_slots(cfg, now, state)
    return slots[0] if slots else None


def mark_skipped(cfg, state, day: str, slot: str, now: datetime, reason: str = SKIP_REASON) -> dict:
    """Record a slot as done-as-skipped for the day (state carries skipped_reason), so
    no later wake retries it and it can never starve the calendar slot."""
    entry = {"date": day, "slot": slot, "kind": None, "title": None, "news_url": None,
             "news_source": None, "library": None, "promo": None, "spotlight": None}
    entry["dry_run"] = dry_run()
    entry["posted_at"] = now.isoformat(timespec="seconds")
    entry["buffer_posts"] = []
    entry["outputs_done"] = []
    entry["errors"] = []
    entry["complete"] = True
    entry["skipped"] = True
    entry["skipped_reason"] = reason
    state["posts"].append(entry)
    save_state(state)
    return entry


def _dry_payload(cfg, o, due_at=None) -> dict:
    """createPost payload for one output without any Buffer call (DRY_RUN printing)."""
    assets = []
    for m in o["media"]:
        if isinstance(m, dict) and m.get("url"):
            assets.append(url_asset(m, o.get("alt", "")))
        elif isinstance(m, str) and m.startswith(("http://", "https://")):
            assets.append(url_asset(m, o.get("alt", "")))
        else:
            assets.append({"local_file": str(m), "note": "upload mode would upload this file first"})
    return build_create_post_input(cfg["buffer"], o["network"], o["type"], o["caption"], assets, o.get("link"), due_at)


def publish(cfg, piece, state, buffer_factory=None, now: datetime | None = None,
            exit_on_incomplete: bool = True, due_at: datetime | None = None):
    """Publish a piece output by output. State is saved after EACH successful output, and
    a slot counts as done only when every output succeeded (or was already posted), so a
    partial failure retries just the missing outputs on the next wake. `now` (the wake's
    simulated clock when --now is given) stamps posted_at. With exit_on_incomplete the
    process exits 1 on a partial failure (manual runs); run-due passes False so one
    slot's failure never blocks the remaining due slots in the same wake. In URL mode,
    a slot whose outputs all fail only because they are local files is converted to
    done-as-skipped instead of retrying forever."""
    day, slot = piece["date"], piece["slot"]
    already = done_outputs(state, day, slot)
    entry = {k: piece.get(k) for k in ("date", "slot", "kind", "title", "news_url", "news_source", "library", "promo", "spotlight")}
    entry["dry_run"] = dry_run()
    if qc.video_hash(piece):
        entry["video_sha"] = qc.video_hash(piece)
    stamp = now or datetime.now(ZoneInfo(cfg["timezone"]))
    entry["posted_at"] = stamp.isoformat(timespec="seconds")
    entry["buffer_posts"] = []
    if due_at:
        entry["scheduled_for"] = due_at.isoformat(timespec="seconds")
    entry["outputs_done"] = sorted(k for k in already if k != "*")
    entry["errors"] = []
    entry["complete"] = False
    state["posts"].append(entry)

    if dry_run():
        for o in piece["outputs"]:
            print(f"[publish] DRY_RUN payload {output_key(o)}:")
            print(json.dumps(_dry_payload(cfg, o, due_at), indent=2, ensure_ascii=False))
        entry["complete"] = True  # dry entries never count toward dedup (dry_run flag guards that)
        save_state(state)
        return entry

    buf = (buffer_factory or (lambda: Buffer(cfg)))()
    posted_before = set(entry["outputs_done"])
    cap = int(cfg.get("daily_channel_cap", 3))
    hosted = media_host(cfg) == "github_branch" and buffer_factory is None
    branch = cfg.get("buffer", {}).get("media_branch", "media")
    for o in piece["outputs"]:
        key = output_key(o)
        if "*" in already or key in already:
            print(f"[publish] skip {key} (already posted)")
            continue
        if o["type"] != "story" and channel_feed_posts(state, day, o["network"]) >= cap:
            entry["outputs_done"].append(key)   # never exceed the per-channel daily cap
            print(f"[publish] skip {key}: {o['network']} already has {cap} feed posts today")
            continue
        try:
            media = o["media"]
            if hosted:
                media = hosting.host_media(media, f"{day}/{slot}/{stamp:%H%M%S}", branch)
            post = buf.create_post(o["network"], o["type"], o["caption"], media, o.get("alt", ""), o.get("link"),
                                   **({"due_at": due_at} if due_at else {}))
            entry["buffer_posts"].append({"network": o["network"], "type": o["type"], "id": post["id"], "status": post.get("status")})
            entry["outputs_done"].append(key)
            print(f"[publish] {key} -> {post['id']} ({post.get('status')})")
        except Exception as e:
            entry["errors"].append(f"{key}: {e}")
            print(f"[publish] FAILED {entry['errors'][-1]}", file=sys.stderr)
        save_state(state)  # persist progress after every output, success or failure

    wanted = {output_key(o) for o in piece["outputs"]}
    entry["complete"] = wanted <= set(entry["outputs_done"])
    if (not entry["complete"] and media_mode(cfg) == "url"
            and set(entry["outputs_done"]) == posted_before and entry["errors"]
            and all(LOCAL_FILE_MARKER in e for e in entry["errors"])):
        # Nothing posted and every failure is the URL-mode local-file wall: this slot
        # can never succeed today. Mark it done-as-skipped rather than retrying.
        entry["skipped"] = True
        entry["skipped_reason"] = SKIP_REASON
        entry["complete"] = True
        print(f"[publish] slot {slot}: {SKIP_REASON}")
        save_state(state)
        return entry
    save_state(state)
    if not entry["complete"]:
        print(f"[publish] slot {slot} incomplete: done={sorted(entry['outputs_done'])} "
              f"missing={sorted(wanted - set(entry['outputs_done']))}; will retry next wake", file=sys.stderr)
        if exit_on_incomplete:
            sys.exit(1)
    return entry


def run_due(cfg, state, now: datetime, out: Path, buffer_factory=None, build_fn=None) -> int:
    """One cron wake: process ALL due unfinished slots in priority order (calendar
    first), looping until none remain due. URL-mode generated slots are marked
    done-as-skipped without building (dry-run mirrors live behaviour here; use
    `run --slot <generated>` in dry-run to preview one). A slot that fails to build
    or publish is logged and the wake moves on to the next due slot. Returns the
    number of failed slots."""
    build_fn = build_fn or generate.build
    day = now.date()
    attempted: set[str] = set()
    processed: list[str] = []
    failures = 0
    for _ in range(MAX_WAKE_ITERATIONS):
        due = [s for s in due_slots(cfg, now, state) if s not in attempted]
        if not due:
            break
        slot = due[0]
        attempted.add(slot)
        processed.append(slot)
        try:
            if slot_needs_upload(cfg, slot):
                print(f"[run-due] slot={slot} date={day}: {SKIP_REASON}")
                mark_skipped(cfg, state, day.isoformat(), slot, now)
                continue
            print(f"[run] slot={slot} date={day} dry_run={dry_run()}")
            piece = checked(build_fn, cfg, day, slot, out, state)
            entry = publish(cfg, piece, state, buffer_factory=buffer_factory, now=now,
                            exit_on_incomplete=False)
            if not entry.get("complete"):
                failures += 1
        except NotReady as e:
            print(f"[run-due] slot {slot}: {e}; will retry next wake")
        except Exception as e:
            failures += 1
            print(f"[run-due] slot {slot} failed: {e}; continuing with remaining due slots",
                  file=sys.stderr)
    for start, slot in upcoming_slots(cfg, now, state):
        day_ahead = start.date()
        try:
            if slot_needs_upload(cfg, slot):
                continue
            print(f"[run] slot={slot} date={day_ahead} scheduled_for={start:%H:%M} dry_run={dry_run()}")
            piece = checked(build_fn, cfg, day_ahead, slot, out, state)
            entry = publish(cfg, piece, state, buffer_factory=buffer_factory, now=now,
                            exit_on_incomplete=False, due_at=start)
            processed.append(slot)
            if not entry.get("complete"):
                failures += 1
        except NotReady as e:
            print(f"[run-due] {e}; not queuing {slot} yet")
        except Exception as e:
            failures += 1
            print(f"[run-due] scheduled slot {slot} {day_ahead} failed: {e}", file=sys.stderr)
    if not processed:
        print(f"[run-due] nothing due at {now:%Y-%m-%d %H:%M %Z}")
    return failures


def manual_calendar_guard(d: date, today: date, live: bool, allow_backpost: bool) -> str | None:
    """Same-day guard for manual calendar runs: in live mode a past (or future) date
    is refused unless --allow-backpost is given explicitly. Dry-run previews of other
    dates stay allowed. Returns the refusal message, or None when the run may proceed."""
    if not live or allow_backpost or d == today:
        return None
    when = "back-post" if d < today else "post a future"
    return (f"[run] refusing to {when} calendar entry for {d.isoformat()} (today is "
            f"{today.isoformat()} CT): the calendar slot is same-day only. "
            f"Re-run with --allow-backpost to override.")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["run-due", "run", "preview", "check"])
    ap.add_argument("--slot", choices=["news", "feature", "promo", "calendar"])
    ap.add_argument("--date")
    ap.add_argument("--now", help="ISO datetime override for run-due (testing/simulation)")
    ap.add_argument("--allow-backpost", action="store_true",
                    help="manual calendar run only: allow a live post for a date other than today")
    ap.add_argument("--out", default=str(ROOT / "out"))
    a = ap.parse_args()
    cfg, state = load_cfg(), load_state()
    tz = ZoneInfo(cfg["timezone"])
    now = datetime.fromisoformat(a.now).astimezone(tz) if a.now else datetime.now(tz)
    d = date.fromisoformat(a.date) if a.date else now.date()
    out = Path(a.out)

    if a.cmd == "check":
        print(json.dumps(Buffer(cfg).check(), indent=2))
        return
    if a.cmd == "preview":
        items = []
        for s in cfg["slots"]:
            if s["id"] == "calendar" and generate.calendar_entry(cfg, d) is None:
                continue
            try:
                p = generate.build(cfg, d, s["id"], out, state)
            except NotReady as e:
                print(f"[preview] {e}")
                continue
            cover = str(p.get("cover") or "")
            if cover and not cover.startswith(("http://", "https://")):
                items.append((f"{s['time']} CT · {s['label']} · {p['format']}", Path(cover)))
            if p["kind"] == "promo":
                items.append(("17:30 CT · IG story (Shop Grid link)", Path(p["outputs"][1]["media"][0])))
            if p["kind"] == "news" and p["outputs"][0]["type"] == "post":
                for m in p["outputs"][0]["media"][1:]:
                    items.append(("09:00 CT · carousel slide", Path(m)))
        if items:
            sheet = design.contact_sheet(items, out / d.isoformat() / "contact-sheet.png")
            print(f"[preview] {sheet}")
        else:
            print("[preview] no local covers to sheet (calendar media is hosted by URL)")
        return
    if a.cmd == "run-due":
        if run_due(cfg, state, now, out):
            sys.exit(1)
        return
    # manual run of one slot
    slot = a.slot
    if not slot:
        print("[run] --slot is required for a manual run (news|feature|promo|calendar)",
              file=sys.stderr)
        sys.exit(2)
    if slot == "calendar":
        refusal = manual_calendar_guard(d, now.date(), live=not dry_run(),
                                        allow_backpost=a.allow_backpost)
        if refusal:
            print(refusal, file=sys.stderr)
            sys.exit(2)
        if generate.calendar_entry(cfg, d) is None:
            print(f"[run] no calendar entry for {d.isoformat()}; nothing to post",
                  file=sys.stderr)
            sys.exit(1)
    if slot_needs_upload(cfg, slot):
        if dry_run():
            print(f"[run] note: live URL mode would mark slot {slot} {SKIP_REASON}; "
                  "dry-run builds it for preview")
        else:
            print(f"[run] slot={slot} date={d}: {SKIP_REASON}")
            mark_skipped(cfg, state, d.isoformat(), slot, now)
            return
    print(f"[run] slot={slot} date={d} dry_run={dry_run()}")
    try:
        piece = checked(generate.build, cfg, d, slot, out, state)
    except (ValueError, qc.Held) as e:
        print(f"[run] {e}", file=sys.stderr)
        sys.exit(1)
    publish(cfg, piece, state, now=now)


if __name__ == "__main__":
    main()
