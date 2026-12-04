"""Buffer public API (GraphQL at https://api.buffer.com, uploads at https://uploads.buffer.com).
Docs: https://developers.buffer.com  (llms-full.txt). Auth: personal API key as a Bearer token.
The key needs the assets:write and assets:read scopes for media uploads."""
from __future__ import annotations
import base64
import os
import time
from pathlib import Path
import requests

CREATE_POST = """
mutation CreatePost($input: CreatePostInput!) {
  createPost(input: $input) {
    ... on PostActionSuccess { post { id status dueAt } }
    ... on MutationError { message }
  }
}"""


class BufferError(RuntimeError):
    pass


class Buffer:
    def __init__(self, cfg: dict, token: str | None = None):
        self.cfg = cfg["buffer"]
        self.token = token or os.environ.get("BUFFER_API_KEY", "")
        if not self.token:
            raise BufferError("BUFFER_API_KEY is not set")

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

    def check(self) -> dict:
        """Cheap auth + channel check (used by the 'check' command, never posts)."""
        org = self.cfg["organization_id"]
        return self.gql('query { channels(input: {organizationId: "%s"}) { id name service } }' % org)

    def upload(self, path: Path) -> str:
        """Single-request tus upload (files <= 100 MB). Returns the Buffer asset id."""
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
                asset = r.json()
                if asset.get("status") not in (None, "ready"):
                    time.sleep(5)
                return asset["id"]
            if r.status_code in (429, 500, 502, 503, 504):
                time.sleep(10 * (attempt + 1))
                continue
            raise BufferError(f"upload {path.name}: HTTP {r.status_code} {r.text[:300]}")
        raise BufferError(f"upload {path.name}: gave up after retries")

    def create_post(self, network: str, post_type: str, text: str, media: list[Path], alt: str,
                    link: str | None = None) -> dict:
        assets = []
        for p in media:
            aid = self.upload(p)
            if p.suffix.lower() in (".mp4", ".mov", ".m4v"):
                assets.append({"video": {"id": aid}})
            else:
                assets.append({"image": {"id": aid, "metadata": {"altText": alt[:1000]}}})
        inp = {
            "channelId": self.cfg["channels"][network],
            "text": text,
            "schedulingType": "automatic",
            "mode": self.cfg.get("mode", "shareNow"),
            "assets": assets,
            "aiAssisted": True,
        }
        if network == "instagram":
            ig = {"type": post_type, "shouldShareToFeed": post_type != "story"}
            if post_type == "story" and link:
                ig["link"] = link
            inp["metadata"] = {"instagram": ig}
        res = self.gql(CREATE_POST, {"input": inp})["createPost"]
        if "post" not in res:
            raise BufferError(f"createPost {network}/{post_type}: {res.get('message')}")
        return res["post"]
