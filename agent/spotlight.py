"""Artist Spotlight research: real artists from the directory snapshot (data/artist-directory.json),
facts only from public pages, every fact tied to the page it came from.

Sources tried, in order:
  1. Instagram bio (from the directory snapshot; descriptor + city only, no stats/awards)
  2. The artist's own link page (external_url: linktr.ee, own site, set.bio ...)
  3. Platform pages the artist links to themselves: Apple Music (via the public iTunes lookup API),
     Bandcamp, Spotify / SoundCloud / YouTube (identity + name only)
  4. Web search (DuckDuckGo HTML, then Bing) for extra pages; a result only counts if the page itself
     links to or names the artist's Instagram handle.
Confidence rule: at least 2 facts from at least 2 different sources, else the artist is skipped."""
from __future__ import annotations
import base64
import csv
import html as htmllib
import json
import re
import subprocess
import time
import urllib.parse
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
DIRECTORY = ROOT / "data" / "artist-directory.json"
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
ROLE_WORDS = ("singer", "songwriter", "producer", "band", "rapper", "dj", "musician", "vocalist",
              "composer", "mc", "guitarist", "drummer", "pianist", "violinist", "beatmaker", "duo", "trio")
GENRE_TAGS = {"Hip-Hop": "#HipHop", "R&B": "#RnB", "Neo-Soul": "#NeoSoul", "Soul": "#SoulMusic", "Gospel": "#GospelMusic",
              "Jazz": "#Jazz", "Country": "#CountryMusic", "Metal": "#Metal", "Punk": "#PunkRock", "Rock": "#RockMusic",
              "Techno": "#Techno", "House": "#HouseMusic", "EDM": "#EDM", "Afrobeats": "#Afrobeats", "Reggae": "#Reggae",
              "Latin": "#MusicaLatina", "Lo-Fi": "#LoFi", "Folk": "#FolkMusic", "Indie": "#IndieMusic", "Pop": "#PopMusic",
              "Production": "#MusicProducer", "DJ": "#DJ"}
LINK_HOSTS = ("linktr.ee", "beacons.ai", "set.bio", "bio.site", "hoo.be", "lnk.bio", "solo.to", "carrd.co", "komi.io",
              "ffm.to", "fanlink.tv", "linkfire", "toneden.io", "hypeddit.com", "distrokid.com")
GENERIC_DESC = ("linktree", "discover and stream music", "linktr.ee", "make your link do more", "make your link do more", "listen on spotify", "links in bio",
                "official website", "home", "welcome")


PROFANITY = re.compile(r"(?i)\b(shit\w*|fuck\w*|bitch\w*|nigg\w*|cunt|whore|porn\w*|nsfw|onlyfans)\b")


class _Resp:
    def __init__(self, url, text, status_code):
        self.url, self.text, self.status_code = url, text, status_code

    def json(self):
        return json.loads(self.text)


def _get(url: str, timeout=15) -> _Resp | None:
    """Fetch with curl: several music sites (TikTok, Linktree) reject Python's TLS fingerprint."""
    try:
        p = subprocess.run(["curl", "-sL", "--compressed", "--max-time", str(timeout), "-A", UA,
                            "-H", "Accept-Language: en-US,en;q=0.9", "-w", "\n%{http_code} %{url_effective}", url],
                           capture_output=True, timeout=timeout + 5)
        body, _, tail = p.stdout.decode("utf-8", "replace").rpartition("\n")
        code, _, final = tail.partition(" ")
        return _Resp(final or url, body, int(code)) if code == "200" else None
    except Exception:
        return None


def _meta(page: str, prop: str) -> str:
    m = re.search(rf'<meta[^>]+(?:property|name)=["\']{re.escape(prop)}["\'][^>]*content=["\']([^"\']*)["\']', page, re.I) or \
        re.search(rf'<meta[^>]+content=["\']([^"\']*)["\'][^>]*(?:property|name)=["\']{re.escape(prop)}["\']', page, re.I)
    return htmllib.unescape(m.group(1)).strip() if m else ""


def _title(page: str) -> str:
    m = re.search(r"<title[^>]*>(.*?)</title>", page, re.S | re.I)
    return htmllib.unescape(re.sub(r"\s+", " ", m.group(1))).strip() if m else ""


def _links(page: str) -> list[str]:
    raw = re.findall(r'https?:\\?/\\?/[^\s"\'<>\\]+', page)
    return list(dict.fromkeys(u.replace("\\/", "/").rstrip(".,)") for u in raw))


def display_name(name: str, handle: str) -> str:
    n = re.split(r"\s+[|•·]\s+|\s+-\s+", name)[0].strip(" ~*☆")
    if not re.search(r"[A-Za-z0-9]", n) or len(n) > 40:
        n = handle
    return n


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def _mentions(page: str, artist: dict, name: str) -> bool:
    low = page.lower()
    h = artist["handle"].lower()
    return (f"instagram.com/{h}" in low or f"@{h}" in low or (len(_norm(name)) >= 4 and _norm(name) in _norm(page[:200000])))


def good_descriptor(d: str) -> bool:
    low = f" {d.lower()} "
    return bool(d) and len(d) >= 6 and any(f" {w}" in low for w in ROLE_WORDS + tuple(g.lower() for g in GENRE_TAGS)) \
        and not re.search(r"(?i)tix|tickets|out now|pre-?save|stream|link", d)


# ---------- sources ----------
def itunes_latest(artist_id: str) -> dict | None:
    r = _get(f"https://itunes.apple.com/lookup?id={artist_id}&entity=album&limit=50&sort=recent", 20)
    if not r:
        return None
    res = r.json().get("results", [])
    art = next((x for x in res if x.get("wrapperType") == "artist"), {})
    albums = sorted((x for x in res if x.get("wrapperType") == "collection" and x.get("releaseDate")),
                    key=lambda x: x["releaseDate"], reverse=True)
    out = {"artistName": art.get("artistName"), "genre": art.get("primaryGenreName"), "url": art.get("artistLinkUrl")}
    if albums:
        a = albums[0]
        out["latest"] = re.sub(r"\s+-\s+(Single|EP)$", r" (\1)", a["collectionName"])
        out["latest_date"] = a["releaseDate"][:10]
    return out


def bandcamp_facts(url: str, page: str) -> dict:
    out = {}
    m = re.search(r'<span class="location[^"]*">([^<]+)</span>', page)
    if m:
        out["location"] = htmllib.unescape(m.group(1)).strip()
    m = re.search(r'<p class="title">\s*([^<]+?)\s*(?:<br|</p>)', page)
    if m:
        out["latest"] = htmllib.unescape(m.group(1)).strip()
    elif "/album/" in url or "/track/" in url:
        t = _meta(page, "og:title")
        if t:
            out["latest"] = t.split(", by ")[0].strip()
    return out


def web_search(query: str) -> list[str]:
    """DuckDuckGo HTML first (no key), Bing HTML as a fallback. Returns result URLs."""
    urls = []
    r = None
    try:
        r = requests.post("https://html.duckduckgo.com/html/", data={"q": query}, headers={"User-Agent": UA}, timeout=15)
    except Exception:
        pass
    if r is not None and r.status_code == 200 and "anomaly" not in r.text[:20000].lower():
        for m in re.finditer(r'class="result__a"[^>]*href="([^"]+)"', r.text):
            u = htmllib.unescape(m.group(1))
            q = urllib.parse.parse_qs(urllib.parse.urlparse(u).query).get("uddg")
            urls.append(q[0] if q else u)
    if not urls:
        b = _get("https://www.bing.com/search?q=" + urllib.parse.quote(query))
        if b:
            for m in re.finditer(r'<li class="b_algo".*?<h2[^>]*>\s*<a[^>]*href="([^"]+)"', b.text, re.S):
                u = htmllib.unescape(m.group(1))
                q = urllib.parse.parse_qs(urllib.parse.urlparse(u).query).get("u")
                if q and q[0].startswith("a1"):
                    try:
                        s = q[0][2:]
                        u = base64.urlsafe_b64decode(s + "=" * (-len(s) % 4)).decode()
                    except Exception:
                        pass
                urls.append(u)
    return urls[:8]


# ---------- research ----------
def research(artist: dict, log=print) -> dict:
    name = display_name(artist["name"], artist["handle"])
    facts, sources, links_seen = [], {}, []

    def add(kind, text, src_label, src_url):
        if kind == "descriptor":
            parts = [x.strip() for x in re.split(r"(?<=[.!?])\s|\n", re.sub(r"[ \t]+", " ", text).strip())]
            text = next((x for x in parts if good_descriptor(x) and len(x.split()) >= 2), "")
            if not text:
                return
        if text and not any(f["kind"] == kind and f["source"] == src_label for f in facts):
            facts.append({"kind": kind, "text": text, "source": src_label, "url": src_url})
            sources[src_label] = src_url

    ig = f"https://www.instagram.com/{artist['handle']}/"
    if good_descriptor(artist.get("descriptor", "")):
        add("descriptor", artist["descriptor"], "Instagram bio", ig)
    if artist.get("city"):
        add("city", artist["city"], "Instagram bio", ig)

    # own link page
    ext = re.sub(r"^http://", "https://", artist.get("external_url", "").strip())
    if ext:
        r = _get(ext)
        if r:
            dom = urllib.parse.urlparse(r.url).netloc.replace("www.", "")
            own = any(h in dom for h in LINK_HOSTS) or _norm(artist["handle"])[:6] in _norm(dom) or \
                (len(_norm(name)) >= 4 and _norm(name)[:8] in _norm(dom))
            desc = _meta(r.text, "og:description") or _meta(r.text, "description")
            if own and desc and not any(g in desc.lower() for g in GENERIC_DESC) and _mentions(r.text, artist, name) \
                    and good_descriptor(desc) and not re.search(r"\d", desc) and len(desc) <= 160:
                add("descriptor", desc, dom, r.url)
            links_seen = _links(r.text)
    # platforms the artist links to themselves
    for u in links_seen:
        if "music.apple.com" in u and "/artist/" in u:
            m = re.search(r"/artist/[^/]+/(\d+)", u) or re.search(r"/artist/(\d+)", u)
            if m:
                it = itunes_latest(m.group(1))
                if it and it.get("artistName"):
                    if it.get("latest"):
                        add("latest", f"“{it['latest']}” ({it['latest_date'][:4]})", "Apple Music", it.get("url") or u)
                    if it.get("genre") and it["genre"] not in ("Music",):
                        add("genre", it["genre"], "Apple Music", it.get("url") or u)
                break
    for u in links_seen:
        if "bandcamp.com" in u:
            r = _get(u)
            if r and _mentions(r.text, artist, name):
                bf = bandcamp_facts(r.url, r.text)
                if bf.get("latest"):
                    add("latest", f"“{bf['latest']}”", "Bandcamp", r.url)
                if bf.get("location"):
                    add("city", bf["location"], "Bandcamp", r.url)
            break
    for u in links_seen + [ext]:
        if re.search(r"youtube\.com/(@|channel/|c/)", u):
            r = _get(u)
            if r:
                d = _meta(r.text, "og:description")
                t = _meta(r.text, "og:title")
                if d and t and good_descriptor(d) and not re.search(r"\d", d) and len(d) <= 200 and \
                        (_norm(t) in _norm(name) or _norm(name) in _norm(t) or _norm(artist["handle"]) in _norm(t)):
                    add("descriptor", d.split("\n")[0], "YouTube", r.url)
            break
    tiktok = next((re.search(r"tiktok\.com/@([\w.]+)", u).group(1) for u in links_seen + [ext]
                   if re.search(r"tiktok\.com/@([\w.]+)", u)), "")
    if tiktok:
        r = _get(f"https://tiktok.com/@{tiktok}")
        m = re.search(r'"signature":"((?:[^"\\]|\\.)*)"', r.text) if r else None
        if m:
            sig = json.loads(f'"{m.group(1)}"').split("\n")[0].strip()
            sig = re.sub(r"\S+@\S+|https?://\S+|[^\w\s&'’.,!:/-]", " ", sig)
            sig = re.sub(r"\s+", " ", sig).strip(" -:.,/")
            if good_descriptor(sig) and not re.search(r"\d", sig) and len(sig) <= 120:
                add("descriptor", sig, "TikTok bio", f"https://www.tiktok.com/@{tiktok}")
    sc = next((u for u in links_seen + [ext] if re.search(r"(?<!on\.)soundcloud\.com/[\w-]+/?$", u.split("?")[0])), "")
    if sc:
        r = _get(sc.split("?")[0])
        if r:
            d = _meta(r.text, "og:description")
            if d and good_descriptor(d) and not re.search(r"\d", d) and len(d) <= 160:
                add("descriptor", d, "SoundCloud", r.url)

    spotify = next((u for u in links_seen + [ext] if "open.spotify.com/artist/" in u), "")

    # web search for more (only pages that point back to the artist's Instagram count)
    if len(facts) < 2 or len(set(f["source"] for f in facts)) < 2:
        q = f"\"{name}\" {artist.get('genre') or artist.get('type') or 'musician'}"
        for u in web_search(q):
            dom = urllib.parse.urlparse(u).netloc.replace("www.", "")
            if any(x in dom for x in ("instagram.com", "facebook.com", "tiktok.com", "x.com", "twitter.com", "wikipedia.org")):
                continue
            r = _get(u)
            if not r or f"instagram.com/{artist['handle'].lower()}" not in r.text.lower():
                continue
            if "bandcamp.com" in dom:
                bf = bandcamp_facts(r.url, r.text)
                if bf.get("latest"):
                    add("latest", f"“{bf['latest']}”", "Bandcamp", r.url)
                if bf.get("location"):
                    add("city", bf["location"], "Bandcamp", r.url)
            else:
                t = _meta(r.text, "og:title") or _title(r.text)
                if t and _norm(name) in _norm(t):
                    add("press", f"{dom}: “{t[:90]}”", dom, r.url)
            if len(set(f["source"] for f in facts)) >= 2 and len(facts) >= 3:
                break
            time.sleep(1)

    music_fact = any(f["kind"] in ("latest", "genre") for f in facts) or \
        any(f["kind"] == "descriptor" and good_descriptor(f["text"]) for f in facts)
    clean = not any(PROFANITY.search(f["text"]) for f in facts) and not PROFANITY.search(name)
    fetched = any(f["source"] != "Instagram bio" for f in facts)
    verified = len(facts) >= 2 and len(set(f["source"] for f in facts)) >= 2 and music_fact and clean and fetched
    log(f"[spotlight] @{artist['handle']}: {len(facts)} facts from {len(set(f['source'] for f in facts))} sources -> "
        f"{'OK' if verified else 'skip'}")
    return {"handle": artist["handle"], "name": name, "genre": artist.get("genre", ""), "tiktok": tiktok, "spotify": spotify,
            "facts": facts, "sources": sources, "verified": verified}


def load_directory(path: Path | None = None) -> list[dict]:
    data = json.loads((path or DIRECTORY).read_text())
    return data["artists"] if isinstance(data, dict) else data


def pick(used_handles: set[str], attempts: int = 12, log=print, directory: list[dict] | None = None) -> dict | None:
    """Next unused artist in queue order whose facts pass the confidence check (>= 2 facts
    from >= 2 public sources, one of them a fetched page). A failed artist is skipped and
    the next one is tried automatically."""
    tried = 0
    used_handles = {h.lower().lstrip("@") for h in used_handles}
    for a in (directory if directory is not None else load_directory()):
        if a["handle"].lower() in used_handles:
            continue
        if a["handle"] in used_handles:
            continue
        res = research(a, log)
        tried += 1
        if res["verified"]:
            return res
        used_handles.add(a["handle"].lower())     # don't retry a failed artist in this run
        if tried >= attempts:
            break
    return None


def hashtags(res: dict, core: list[str], max_n: int = 6) -> str:
    tags = ["#ArtistSpotlight"] + core
    g = GENRE_TAGS.get(res.get("genre", ""))
    city = next((f["text"] for f in res["facts"] if f["kind"] == "city"), "")
    if g:
        tags.append(g)
    if city:
        c = re.sub(r"[^A-Za-z0-9]", "", city.split(",")[0])
        if 3 <= len(c) <= 20:
            tags.append(f"#{c}Music")
    tags.append("#NewMusic")
    return " ".join(list(dict.fromkeys(tags))[:max_n])
