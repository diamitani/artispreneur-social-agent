"""Build data/artist-directory.json: a clean, PUBLIC-ONLY snapshot of real independent musicians
from Patrick's Instagram artist directory (Artist Prospecting export, /workspace/IG_Artist_Prospect_List_full.csv).

Kept fields (all public): handle, name, instagram URL, the public link in their IG bio, type, genre,
city and a short bio descriptor. Never kept: emails, phones, follower stats, raw bios.
Filters: independent (not flagged major), profile ok, 500-250K followers, 20+ posts, has a public link,
a musician role in type/bio, and no business / non-musician keywords (tattoo, studio, label, venue ...).

  python scripts/build_directory.py [SRC.csv] [--verify N] [--threads 24]
--verify runs agent.spotlight.research on the first N candidates and keeps only artists that pass
(>= 2 public facts from >= 2 sources). That verified set is what gets committed."""
from __future__ import annotations
import argparse, csv, json, random, re, sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
OUT = ROOT / "data" / "artist-directory.json"
GENRES = [("hip hop", "Hip-Hop"), ("hip-hop", "Hip-Hop"), ("rap", "Hip-Hop"), ("rapper", "Hip-Hop"), ("r&b", "R&B"), ("rnb", "R&B"),
          ("neo-soul", "Neo-Soul"), ("soul", "Soul"), ("gospel", "Gospel"), ("jazz", "Jazz"), ("country", "Country"),
          ("metal", "Metal"), ("punk", "Punk"), ("rock", "Rock"), ("techno", "Techno"), ("house", "House"),
          ("edm", "EDM"), ("afrobeat", "Afrobeats"), ("reggae", "Reggae"), ("latin", "Latin"), ("lo-fi", "Lo-Fi"),
          ("lofi", "Lo-Fi"), ("folk", "Folk"), ("indie", "Indie"), ("pop", "Pop"), ("producer", "Production"), ("dj", "DJ")]
EMAIL = re.compile(r"\S+@\S+")
PHONE = re.compile(r"\+?\d[\d\s().-]{7,}\d")
MUSIC_ROLE = re.compile(r"(?i)\b(music|musician|band|singer|songwriter|rapper|producer|dj|artist|vocalist|composer|mc|duo|trio)\b")
NON_MUSIC = re.compile(r"(?i)\b(tattoo|tattoos|ink|barber|salon|nails|lashes|photograph\w*|videograph\w*|clothing|apparel|boutique|"
                       r"shop|store|merch co|realtor|real estate|coach|fitness|church|ministry|centre|center|venue|studio|studios|"
                       r"records|recordings|label|festival|entertainment|management|mgmt group|academy|school|magazine|radio|"
                       r"podcast|agency|collective|events|promotions|official page of|fan ?page|painter|illustrat\w*|"
                       r"visual artist|makeup|mua|model|comedian|chef|bakery|restaurant|bar & grill|lounge|club|distillery|brewery|"
                       r"winery|wine|coffee|products|gluten|cosmetics|skincare|jewel\w*|candles|realty|insurance|church)\b")


def followers(s):
    m = re.match(r"([\d.]+)([KM]?)", (s or "").replace(",", "").strip().upper())
    return float(m.group(1)) * {"": 1, "K": 1e3, "M": 1e6}[m.group(2)] if m else 0


def clean_segments(bio):
    out = []
    for seg in re.split(r"\s*/\s*|\s*\|\s*|\n", bio or ""):
        seg = EMAIL.sub("", PHONE.sub("", seg))
        seg = re.sub(r"https?://\S+|#\S+|@\S+", "", seg)
        seg = re.sub(r"[^\w\s&'’.,!:-]", " ", seg)
        seg = re.sub(r"\s+", " ", seg).strip(" -:.,")
        low = seg.lower()
        if len(seg) < 4 or any(k in low for k in ("booking", "inquir", "enquir", "contact", "email", "mgmt", "management", "dm ", "txt", "text ")):
            continue
        if re.search(r"\d", seg) or any(k in low for k in ("award", "grammy", "platinum", "gold", "number one", "chart", "million", "streams", "nominat", "winner", "best ")):
            continue
        out.append(seg)
    return out


def city(bio):
    m = re.search(r"📍\s*([A-Za-z .'-]{3,40}?)(?:\s*[/|•,\n]|$)", bio or "")
    if m:
        return m.group(1).strip()
    m = re.search(r"\bbased in ([A-Z][A-Za-z .'-]{2,30})", bio or "")
    return m.group(1).strip() if m else ""


def genre(row):
    text = f" {row['artist_type']} {row['full_bio']} ".lower()
    for k, g in GENRES:
        if re.search(rf"(?<![a-z]){re.escape(k)}(?![a-z])", text):
            return g
    return ""


def candidates(src: Path) -> list[dict]:
    rows = []
    for r in csv.DictReader(src.open()):
        t = r["artist_type"].lower()
        if r.get("is_major") != "no" or r.get("profile_status") != "ok" or "major" in t or "visual" in t:
            continue
        if not (500 <= followers(r["follower_count"]) <= 250_000) or int(r["posts_count"] or 0) < 20 or not r["external_url"]:
            continue
        bio = r.get("full_bio") or ""
        if NON_MUSIC.search(r["name"]) or NON_MUSIC.search(bio[:300]) or not MUSIC_ROLE.search(f"{t} {bio}"):
            continue
        ext = r["external_url"].strip()
        if EMAIL.search(ext) or ext.startswith("mailto:"):
            continue
        segs = clean_segments(bio)
        rows.append({"handle": r["handle"].strip().lstrip("@"), "name": re.sub(r"\s+", " ", r["name"]).strip(),
                     "instagram": f"https://www.instagram.com/{r['handle'].strip().lstrip('@')}/",
                     "external_url": ext, "type": re.sub(r"\s*\(.*\)", "", r["artist_type"]).strip(),
                     "genre": genre(r), "city": city(bio),
                     "descriptor": (segs[0] if len(segs[0]) <= 90 else segs[0][:90].rsplit(" ", 1)[0]) if segs else ""})
    seen, out = set(), []
    for a in rows:
        if a["handle"].lower() not in seen:
            seen.add(a["handle"].lower()); out.append(a)
    random.Random(2026).shuffle(out)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("src", nargs="?", default="/workspace/IG_Artist_Prospect_List_full.csv")
    ap.add_argument("--verify", type=int, default=0)
    ap.add_argument("--threads", type=int, default=24)
    ap.add_argument("--offset", type=int, default=0, help="start verifying at this candidate index")
    ap.add_argument("--append", action="store_true", help="add newly verified artists to the existing file")
    a = ap.parse_args()
    rows = candidates(Path(a.src))
    print(f"{len(rows)} candidate independent musicians after filters")
    if a.verify:
        from agent import spotlight
        batch = rows[a.offset: a.offset + a.verify]
        with ThreadPoolExecutor(a.threads) as ex:
            res = list(ex.map(lambda r: spotlight.research(r, log=lambda *_: None), batch))
        kept = []
        for r, v in zip(batch, res):
            if v["verified"]:
                r = dict(r)
                r["tiktok"] = v.get("tiktok") or ""
                r["spotify"] = v.get("spotify") or ""
                r["verified_sources"] = sorted(v["sources"].keys())
                kept.append(r)
        if a.append and OUT.exists():
            prev = json.loads(OUT.read_text())["artists"]
            have = {x["handle"].lower() for x in prev}
            kept = prev + [x for x in kept if x["handle"].lower() not in have]
        rows = kept
        print(f"{len(rows)} of {len(batch)} passed the 2-fact / 2-source check")
    from agent.spotlight import PROFANITY
    rows = [r for r in rows if not PROFANITY.search(f"{r['name']} {r['descriptor']}")]
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps({"generated": date.today().isoformat(),
                               "source": "Artispreneur Instagram artist directory (public profile fields only)",
                               "rule": "independent musicians only; public fields only; facts re-verified at post time",
                               "count": len(rows), "artists": rows}, indent=1, ensure_ascii=False) + "\n")
    print(f"{len(rows)} artists -> {OUT}")


if __name__ == "__main__":
    main()
