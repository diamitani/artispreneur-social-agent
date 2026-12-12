"""Host generated media at a public URL so Buffer can fetch it (the Buffer key has no
assets:write scope). Files go to this public repo's 'media' branch via the GitHub contents
API and are served by jsDelivr. Live runs only; DRY_RUN never uploads."""
from __future__ import annotations
import base64
import os
from pathlib import Path

import requests

API = "https://api.github.com"


def _repo() -> str:
    return os.environ.get("GITHUB_REPOSITORY", "diamitani/artispreneur-social-agent")


def public_url(rel: str, branch: str = "media") -> str:
    return f"https://cdn.jsdelivr.net/gh/{_repo()}@{branch}/{rel}"


def host_file(path: Path, rel: str, branch: str = "media") -> str:
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if not token:
        raise RuntimeError("GH_TOKEN is not set; cannot host media for Buffer")
    h = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}
    url = f"{API}/repos/{_repo()}/contents/{rel}"
    body = {"message": f"media: {rel}", "branch": branch,
            "content": base64.b64encode(Path(path).read_bytes()).decode()}
    r = requests.get(url, params={"ref": branch}, headers=h, timeout=30)
    if r.status_code == 200:
        body["sha"] = r.json()["sha"]
    r = requests.put(url, json=body, headers=h, timeout=120)
    if r.status_code >= 300:
        raise RuntimeError(f"media host HTTP {r.status_code}: {r.text[:300]}")
    return public_url(rel, branch)


def host_media(media: list, prefix: str, branch: str = "media") -> list:
    """Local file paths -> [{url, kind}] (URLs and dicts pass through unchanged)."""
    out = []
    for m in media:
        if isinstance(m, dict) or (isinstance(m, str) and m.startswith(("http://", "https://"))):
            out.append(m)
            continue
        p = Path(m)
        kind = "video" if p.suffix.lower() in (".mp4", ".mov", ".m4v") else "image"
        out.append({"url": host_file(p, f"{prefix}/{p.name}", branch), "kind": kind})
    return out
