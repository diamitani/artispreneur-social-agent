"""Checks that can fail, run on every piece before it is posted. Rules only, no AI credits."""
from __future__ import annotations
import hashlib
import re
import subprocess
from pathlib import Path

PLACEHOLDER = re.compile(r"\{[a-z_]*\}|\[(insert|name|link|date|todo)[^\]]*\]|lorem ipsum|\bTODO\b|\bundefined\b", re.I)
RETRIES = 2


class Held(RuntimeError):
    """A piece failed its checks three times and was not posted."""


def _paths(piece):
    for o in piece.get("outputs", []):
        for m in o.get("media", []):
            item = m.get("path") or m.get("url") if isinstance(m, dict) else str(m)
            yield o, item


def video_hash(piece) -> str:
    for _, item in _paths(piece):
        if item and str(item).endswith(".mp4") and Path(str(item)).is_file():
            return hashlib.sha256(Path(str(item)).read_bytes()).hexdigest()
    return ""


def problems(piece: dict, state: dict) -> list[str]:
    found = []
    if not piece.get("outputs"):
        return ["nothing to post"]
    for o in piece["outputs"]:
        key = f"{o['network']}/{o['type']}"
        caption = (o.get("caption") or "").strip()
        if not o.get("media"):
            found.append(f"{key}: no media")
        if o["type"] != "story" and not caption:
            found.append(f"{key}: empty caption")
        if PLACEHOLDER.search(caption):
            found.append(f"{key}: unfilled placeholder in the caption")
    for o, item in _paths(piece):
        item = str(item or "")
        if item.startswith(("http://", "https://")):
            continue
        path = Path(item)
        if not path.is_file() or path.stat().st_size < 10_000:
            found.append(f"missing or empty file: {path.name}")
        elif path.suffix == ".mp4":
            r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0",
                                str(path)], capture_output=True, text=True)
            kinds = r.stdout.split()
            if "video" not in kinds:
                found.append(f"{path.name}: not a playable video")
            elif piece.get("kind") == "news" and "audio" not in kinds:
                found.append(f"{path.name}: daily news video has no sound")
    # One post per video: the same file never goes out on a second day.
    digest = video_hash(piece)
    if digest and any(p.get("video_sha") == digest and p.get("date") != piece.get("date") and not p.get("dry_run")
                      for p in state.get("posts", [])):
        found.append("this exact video was already posted on another day")
    return found


def checked_build(build_fn, cfg, day, slot, out, state):
    """Build, check, and rebuild only this slot up to twice more. Then hold it."""
    found: list[str] = []
    for attempt in range(1 + RETRIES):
        piece = build_fn(cfg, day, slot, out, state)
        found = problems(piece, state)
        if not found:
            return piece
        print(f"[qc] {slot} {day} attempt {attempt + 1} failed: {'; '.join(found)}")
    raise Held(f"{slot} {day} held after {1 + RETRIES} tries: {'; '.join(found)}")
