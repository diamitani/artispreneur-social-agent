"""CLI.
  python -m agent.main run-due              # cron entry: builds + publishes whichever slot is due now (CT)
  python -m agent.main run --slot news      # build + publish one slot now (manual)
  python -m agent.main preview --date 2026-12-04   # build all 3 slots for a date + contact sheet, never posts
  python -m agent.main check                # verify the Buffer key and channel ids, never posts
DRY_RUN defaults to true: nothing reaches Buffer unless DRY_RUN=false is set explicitly."""
from __future__ import annotations
import argparse
import json
import os
import sys
from datetime import datetime, date, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

from . import design, generate
from .buffer import Buffer

ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / "state" / "posted.json"


def load_cfg():
    return yaml.safe_load((ROOT / "config" / "agent.yaml").read_text())


def load_state():
    return json.loads(STATE.read_text()) if STATE.exists() else {"posts": []}


def save_state(s):
    STATE.write_text(json.dumps(s, indent=2, ensure_ascii=False) + "\n")


def dry_run() -> bool:
    return os.environ.get("DRY_RUN", "true").strip().lower() != "false"


def due_slot(cfg, now: datetime, state) -> str | None:
    today = now.date().isoformat()
    done = {(p["date"], p["slot"]) for p in state["posts"] if not p.get("dry_run")}
    for s in cfg["slots"]:
        hh, mm = map(int, s["time"].split(":"))
        start = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if start <= now < start + timedelta(minutes=cfg["due_window_minutes"]) and (today, s["id"]) not in done:
            return s["id"]
    return None


def publish(cfg, piece, state):
    entry = {k: piece.get(k) for k in ("date", "slot", "kind", "title", "news_url", "news_source", "library", "promo", "spotlight")}
    entry["dry_run"] = dry_run()
    entry["posted_at"] = datetime.now(ZoneInfo(cfg["timezone"])).isoformat(timespec="seconds")
    entry["buffer_posts"] = []
    if dry_run():
        print("[publish] DRY_RUN: would create", [f"{o['network']}/{o['type']}" for o in piece["outputs"]])
    else:
        buf = Buffer(cfg)
        errors = []
        for o in piece["outputs"]:
            try:
                post = buf.create_post(o["network"], o["type"], o["caption"], [Path(m) for m in o["media"]], o["alt"], o.get("link"))
                entry["buffer_posts"].append({"network": o["network"], "type": o["type"], "id": post["id"], "status": post.get("status")})
                print(f"[publish] {o['network']}/{o['type']} -> {post['id']} ({post.get('status')})")
            except Exception as e:
                errors.append(f"{o['network']}/{o['type']}: {e}")
                print(f"[publish] FAILED {errors[-1]}", file=sys.stderr)
        entry["errors"] = errors
    state["posts"].append(entry)
    save_state(state)
    if not dry_run() and entry.get("errors") and not entry["buffer_posts"]:
        sys.exit(1)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["run-due", "run", "preview", "check"])
    ap.add_argument("--slot", choices=["news", "feature", "promo"])
    ap.add_argument("--date")
    ap.add_argument("--out", default=str(ROOT / "out"))
    a = ap.parse_args()
    cfg, state = load_cfg(), load_state()
    tz = ZoneInfo(cfg["timezone"])
    now = datetime.now(tz)
    d = date.fromisoformat(a.date) if a.date else now.date()
    out = Path(a.out)

    if a.cmd == "check":
        print(json.dumps(Buffer(cfg).check(), indent=2))
        return
    if a.cmd == "preview":
        items = []
        for s in cfg["slots"]:
            p = generate.build(cfg, d, s["id"], out, state)
            items.append((f"{s['time']} CT · {s['label']} · {p['format']}", Path(p["cover"])))
            if p["kind"] == "promo":
                items.append(("17:30 CT · IG story (link sticker)", Path(p["outputs"][1]["media"][0])))
            if p["kind"] == "news" and p["outputs"][0]["type"] == "post":
                for m in p["outputs"][0]["media"][1:]:
                    items.append(("09:00 CT · carousel slide", Path(m)))
        sheet = design.contact_sheet(items, out / d.isoformat() / "contact-sheet.png")
        print(f"[preview] {sheet}")
        return
    slot = a.slot if a.cmd == "run" else due_slot(cfg, now, state)
    if not slot:
        print(f"[run-due] nothing due at {now:%Y-%m-%d %H:%M %Z}")
        return
    print(f"[run] slot={slot} date={d} dry_run={dry_run()}")
    piece = generate.build(cfg, d, slot, out, state)
    publish(cfg, piece, state)


if __name__ == "__main__":
    main()
