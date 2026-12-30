"""Buffer public API (GraphQL at https://api.buffer.com, uploads at https://uploads.buffer.com).
Docs: https://developers.buffer.com  (llms-full.txt). Auth: personal API key as a Bearer token.

Media modes (config buffer.media_mode):
- "url" (default): createPost references media by public URL ({"video": {"url": ...}} /
  {"image": {"url": ...}}). No upload happens, so no assets:write scope is needed. This is
  the mode that works with a key that lacks upload scopes; media must already be hosted
  somewhere public (the calendar pack lives in diamitani/artispreneur-assets via jsDelivr).
- "upload": files are pushed to uploads.buffer.com (tus) and referenced by asset id.
  Requires a key WITH the assets:write and assets:read scopes (scopes cannot be added to
  an existing key; create a fully-scoped replacement at publish.buffer.com/settings/api).
"""
from __future__ import annotations
import base64
import os
import time
from datetime import timezone
from pathlib import Path
import requests

CREATE_POST = """
mutation CreatePost($input: CreatePostInput!) {
  createPost(input: $input) {
    ... on PostActionSuccess { post { id status dueAt } }
    ... on MutationError { message }
  }
}"""

VIDEO_SUFFIXES = (".mp4", ".mov", ".m4v")

# Instagram metadata type per internal post_type. A multi-image "post" is a carousel;
# Buffer's Instagram type for that is "post" with several image assets.
IG_TYPES = {"reel": "reel", "post": "post", "carousel": "post", "story": "story"}


class BufferError(RuntimeError):
    pass


def _is_url(s) -> bool:
    return isinstance(s, str) and s.startswith(("http://", "https://"))


def _media_kind(item) -> str:
    """'video' or 'image' for a media item (URL string, Path, or {url|path, kind})."""
    if isinstance(item, dict):
        if item.get("kind") in ("video", "image"):
            return item["kind"]
        item = item.get("url") or item.get("path") or ""
    name = str(item).split("?")[0].lower()
    return "video" if name.endswith(VIDEO_SUFFIXES) else "image"


def url_asset(item, alt: str = "") -> dict:
    """Buffer asset input referencing hosted media by URL. Pure; no network."""
    url = item["url"] if isinstance(item, dict) else str(item)
    if _media_kind(item) == "video":
        return {"video": {"url": url}}
    img = {"url": url}
    if alt:
        img["metadata"] = {"altText": alt[:1000]}
    return {"image": img}


def build_create_post_input(buffer_cfg: dict, network: str, post_type: str, text: str,
                            assets: list[dict], link: str | None = None, due_at=None) -> dict:
    """Assemble the createPost input from ready asset dicts. Pure; no network.
    Used by create_post() and by DRY_RUN payload printing."""
    inp = {
        "channelId": buffer_cfg["channels"][network],
        "text": text,
        "schedulingType": "automatic",
        "mode": buffer_cfg.get("mode", "shareNow"),
        "assets": assets,
        "aiAssisted": True,
    }
    if due_at:
        inp["mode"] = "customScheduled"
        inp["dueAt"] = due_at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    if network == "instagram":
        ig_type = IG_TYPES.get(post_type, "post")
        ig = {"type": ig_type, "shouldShareToFeed": ig_type in ("reel", "post")}
        if ig_type == "story" and link:
            ig["link"] = link
        inp["metadata"] = {"instagram": ig}
    return inp


class Buffer:
    def __init__(self, cfg: dict, token: str | None = None):
        self.cfg = cfg["buffer"]
        self.token = token or os.environ.get("BUFFER_API_KEY", "")
        if not self.token:
            raise BufferError("BUFFER_API_KEY is not set")
        self._asset_cache: dict[str, str] = {}

    @property
    def media_mode(self) -> str:
        return (self.cfg.get("media_mode") or "url").strip().lower()

    def _h(self, extra=None):
        h = {"Authorization": f"Bearer {self.token}"}
        h.update(extra or {})
        return h

    def gql(self, query: str, variables: dict | None = None) -> dict:
        r = requests.post(self.cfg["api_url"], json={"query": query, "variables": variables or {}},
                          headers=self._h({"Content-Type": "application/json"}), timeout=60)
        if r.status_code >= 400:
            raise BufferError(f"GraphQL HTTP {r.status_code}: {r.text[:500]}")
        body = r.json()
        if body.get("errors"):
            raise BufferError(f"GraphQL errors: {body['errors']}")
        return body["data"]

    # ---------- health / scope probes ----------
    def _scope_probe(self) -> str:
        """Probe assets:read with a minimal, schema-valid assets query.
        AssetsInput requires `ids` ([AssetId!]!, 1-100) and `organizationId`, and the
        assets field returns an AssetsConnection, so the probe asks for one id that
        does not exist: ids that are not found are left out, which makes a scoped key
        return an empty connection and an unscoped key fail with insufficient_scope.
        Returns 'ok', 'missing' (insufficient_scope), or 'unknown' (probe inconclusive)."""
        org = self.cfg["organization_id"]
        query = ("query AssetsScopeProbe($input: AssetsInput!) { "
                 "assets(input: $input, first: 1) { edges { node { __typename } } } }")
        variables = {"input": {"organizationId": org, "ids": ["000000000000000000000000"]}}
        try:
            self.gql(query, variables)
            return "ok"
        except BufferError as e:
            msg = str(e).lower()
            if "insufficient_scope" in msg or "assets:read" in msg or "403" in msg:
                return "missing"
            return "unknown"

    def _upload_probe(self) -> str:
        """Upload-mode only: push a 1x1 PNG to prove assets:write. Returns ok/missing/unknown."""
        import tempfile
        png = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8Xw8AAwMCAO+ip1sAAAAASUVORK5CYII=")
        try:
            with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as fh:
                fh.write(png)
                path = Path(fh.name)
            try:
                self.upload(path)
                return "ok"
            finally:
                path.unlink(missing_ok=True)
        except BufferError as e:
            msg = str(e).lower()
            if "insufficient_scope" in msg or "assets:write" in msg or "403" in msg:
                return "missing"
            return "unknown"

    def check(self) -> dict:
        """Auth + channel + scope health check (used by the 'check' command, never posts).

        URL mode: channels must verify; missing upload scopes are warnings, not failures
        (URL posts need no upload scope). Upload mode: a missing assets:read/assets:write
        scope fails with a message naming the scope."""
        org = self.cfg["organization_id"]
        channels = self.gql('query { channels(input: {organizationId: "%s"}) { id name service } }' % org)
        result = {"channels": channels.get("channels", channels), "media_mode": self.media_mode,
                  "scopes": {}, "warnings": [], "ok": True}
        read_state = self._scope_probe()
        result["scopes"]["assets:read"] = read_state
        if self.media_mode == "upload":
            write_state = self._upload_probe()
            result["scopes"]["assets:write"] = write_state
            missing = [s for s, v in result["scopes"].items() if v == "missing"]
            if missing:
                result["ok"] = False
                raise BufferError(
                    f"Buffer key is missing scope(s): {', '.join(missing)}. Scopes cannot be added to an "
                    "existing key: create a fully-scoped key at https://publish.buffer.com/settings/api "
                    "(posts:write, posts:read, assets:write, assets:read, account:read) and replace the "
                    "BUFFER_API_KEY secret, or set buffer.media_mode: url to post hosted media by URL.")
            if "unknown" in result["scopes"].values():
                result["warnings"].append("scope probe inconclusive; upload may still fail with insufficient_scope")
        else:
            result["scopes"]["assets:write"] = "not probed (url mode)"
            if read_state == "missing":
                result["warnings"].append(
                    "key lacks assets:read (and likely assets:write): fine for URL-mode posting; "
                    "upload mode would need a fully-scoped replacement key")
            elif read_state == "unknown":
                result["warnings"].append("assets:read probe inconclusive")
        return result

    # ---------- upload mode ----------
    def _wait_ready(self, asset: dict) -> str:
        """Poll an uploaded asset until ready instead of a fixed sleep."""
        aid = asset["id"]
        if asset.get("status") in (None, "ready"):
            return aid
        deadline = time.time() + 120
        while time.time() < deadline:
            time.sleep(3)
            try:
                data = self.gql('query { asset(input: {id: "%s"}) { id status } }' % aid)
                status = (data.get("asset") or {}).get("status")
            except BufferError:
                break  # status query unavailable; fall through to the bounded wait below
            if status in (None, "ready"):
                return aid
        time.sleep(5)
        return aid

    def upload(self, path: Path) -> str:
        """Single-request tus upload (files <= 100 MB). Returns the Buffer asset id.
        Asset ids are cached by file path (+size) so retries don't re-upload."""
        path = Path(path)
        cache_key = f"{path.resolve()}:{path.stat().st_size}"
        if cache_key in self._asset_cache:
            return self._asset_cache[cache_key]
        size = path.stat().st_size
        if size > 100 * 1024 * 1024:
            raise BufferError(f"{path.name} is over 100 MB; trim it or add a chunked tus client")
        meta = ",".join(f"{k} {base64.b64encode(v.encode()).decode()}"
                        for k, v in {"filename": path.name, "organizationId": self.cfg["organization_id"]}.items())
        for attempt in range(3):
            with path.open("rb") as fh:
                r = requests.post(self.cfg["upload_url"], data=fh, timeout=600, headers=self._h({
                    "Tus-Resumable": "1.0.0", "Content-Type": "application/offset+octet-stream",
                    "Upload-Length": str(size), "Upload-Metadata": meta}))
            if r.status_code in (200, 201):
                aid = self._wait_ready(r.json())
                self._asset_cache[cache_key] = aid
                return aid
            if r.status_code in (429, 500, 502, 503, 504):
                time.sleep(10 * (attempt + 1))
                continue
            hint = ""
            if r.status_code == 403 and "insufficient_scope" in r.text:
                hint = (" — the BUFFER_API_KEY lacks the assets:write scope. Create a fully-scoped key at "
                        "https://publish.buffer.com/settings/api and replace the secret, or use "
                        "buffer.media_mode: url with hosted media.")
            raise BufferError(f"upload {path.name}: HTTP {r.status_code} {r.text[:300]}{hint}")
        raise BufferError(f"upload {path.name}: gave up after retries")

    # ---------- posting ----------
    def _assets_for(self, media, alt: str) -> list[dict]:
        assets = []
        for item in media:
            if isinstance(item, dict) and item.get("url"):
                assets.append(url_asset(item, alt))
            elif _is_url(item):
                assets.append(url_asset(item, alt))
            else:
                path = Path(item["path"] if isinstance(item, dict) else item)
                if self.media_mode != "upload":
                    raise BufferError(
                        f"media_mode=url cannot post local file {path.name}: host it and pass a URL, or set "
                        "buffer.media_mode: upload with a key that has the assets:write scope")
                aid = self.upload(path)
                if _media_kind(path) == "video":
                    assets.append({"video": {"id": aid}})
                else:
                    img = {"id": aid}
                    if alt:
                        img["metadata"] = {"altText": alt[:1000]}
                    assets.append({"image": img})
        return assets

    def create_post(self, network: str, post_type: str, text: str, media, alt: str,
                    link: str | None = None, due_at=None) -> dict:
        """media: list of URL strings, Paths, or {url|path, kind} dicts.
        post_type: reel | post | carousel | story (instagram); video | slideshow (tiktok)."""
        assets = self._assets_for(media, alt)
        inp = build_create_post_input(self.cfg, network, post_type, text, assets, link, due_at)
        res = self.gql(CREATE_POST, {"input": inp})["createPost"]
        if "post" not in res:
            raise BufferError(f"createPost {network}/{post_type}: {res.get('message')}")
        return res["post"]
