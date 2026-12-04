# Artispreneur social agent

A self-running content engine for **@theartispreneur** on Instagram and TikTok. It runs on
GitHub Actions, so it keeps going without anyone in a chat. Three pieces a day (America/Chicago):

| Slot | Time (CT) | What | Formats |
|---|---|---|---|
| `news` | 9:00 AM | Music-business news for independent artists, picked from public RSS (Music Business Worldwide, Digital Music News, Music Ally, CMU, Billboard Business). Headline quoted, source credited and linked. | IG carousel (odd days) or IG reel (even days) + TikTok video |
| `feature` | 1:00 PM | Alternates: Academy lesson reel (from the 74 rendered course clips) / Artist Spotlight | IG reel or IG image post + TikTok video |
| `promo` | 5:30 PM | Miscellaneous / ad, rotating through approved claims in `config/agent.yaml` | IG reel + IG story with link sticker + TikTok video |

## How it works
1. `agent/news.py` pulls the feeds and scores stories for artist relevance (last 48 h, not already used).
2. `agent/generate.py` designs the media: branded Pillow cards (1080×1350 feed, 1080×1920 vertical,
   Playfair Display + Inter, obsidian/editorial cream/gold/crimson from the Art Means Business landing page), ffmpeg 9:16 slideshow reels with a
   generated ambient pad (no music-rights questions), or a clip from the `media-library-v4` release.
3. Captions come from any OpenAI-compatible LLM (`LLM_API_KEY`). Guardrails reject LLM text that adds
   numbers not in the source/approved copy, uses banned positioning ("desk", "guaranteed", …) or adds
   hashtags, or a bare "desk" (the landing-page phrase "specialist label desks" is allowed). If there is no key or the LLM fails, built-in templates are used, so posting never stalls.
   Hashtags: 3 core + slot tags, max 6. Default CTA: Start Free at artispreneur.com.
4. `agent/buffer.py` uploads each file to Buffer (`uploads.buffer.com`, tus single request) and calls the
   Buffer GraphQL `createPost` mutation (`https://api.buffer.com`) with `mode: shareNow`. Posting just in
   time means the free plan's 10-scheduled-post cap is never touched.
5. `state/posted.json` is the dedup log (no reused news URL, no slot posted twice a day). The workflow
   commits it back after a live run.

Spotlights: no artist is ever named unless they are added to `spotlights.approved` with
`consent: true` (written consent). Until then the slot posts nomination cards. Podcast-archive audio and
guest names are not used.

## Running
```bash
pip install -r requirements.txt            # plus ffmpeg
python -m agent.main preview --date 2026-12-04   # builds all 3 slots + out/<date>/contact-sheet.png, never posts
python -m agent.main check                 # verifies BUFFER_API_KEY + channel ids, never posts
DRY_RUN=false python -m agent.main run --slot news   # build + publish one slot now
```
Locally, set `MEDIA_LIBRARY_DIR` to a folder with the `v4-*.mp4` renders; otherwise they are downloaded
from this repo's `media-library-v4` release with `gh`.

## GitHub setup
Secrets (Settings → Secrets and variables → Actions → Secrets):
- `BUFFER_API_KEY` (required): Buffer → https://publish.buffer.com/settings/api → create a key **with
  the `assets:write` and `assets:read` scopes** (needed for media uploads).
- `LLM_API_KEY` (optional, recommended): an OpenAI-compatible key (OpenAI, xAI, OpenRouter…).

Variables (same page → Variables):
- `DRY_RUN` = `false` to go live. Until it is set, scheduled runs only build previews (artifacts).
- `LLM_BASE_URL` (optional, default `https://api.openai.com/v1`; e.g. `https://api.x.ai/v1`)
- `LLM_MODEL` (optional, default `gpt-4o-mini`)

Manual run: Actions → social-agent → Run workflow (choose slot, dry_run).

## Limits to know
- Buffer Free plan API: 150 req/15 min, 600/day, 1,000 per channel per 30 days (up to 3,000). This agent
  uses roughly 10–14 requests a day.
- GitHub cron can start 5–30 minutes late; each slot has a 150-minute due window.
- Brand colours and typefaces follow the Art Means Business landing page (obsidian, editorial cream, gold, crimson; Playfair Display + Inter) in `config/agent.yaml`. Approved claims and the ad rotation live in the same file.
