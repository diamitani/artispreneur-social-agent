"""Brand-voice copy via any OpenAI-compatible chat API (OpenAI, xAI, OpenRouter...).
If no key is set, callers fall back to templates, so the pipeline never stalls on credits."""
from __future__ import annotations
import json
import os
import re
import requests

SYSTEM = """You write social copy for Artispreneur (artispreneur.com).
Positioning: Artispreneur helps artists become entrepreneurs. We provide independent musicians with an AI team to manage their business all in one workspace. Tagline: Art Means Business.
Voice: direct, warm, practical, peer-to-peer, no hype, no emoji spam (max 1), short lines.
Hard rules:
- Use ONLY facts given in the brief. Never invent numbers, quotes, names, results, testimonials, follower counts or outcomes.
- You may use the exact phrase "specialist label desks" when it appears in the brief (Artie delegates to specialist label desks). Do not use "desk" or "desks" in any other phrasing.
- Never say Artispreneur replaces a distributor. Never promise money, placements, or SESAC/GMR entry.
- Default CTA, unless the brief names another: Start Free at artispreneur.com.
- Do not include hashtags; they are added separately.
Return strict JSON only."""


def available() -> bool:
    return bool(os.environ.get("LLM_API_KEY"))


def chat_json(prompt: str, max_tokens: int = 700) -> dict | None:
    key = os.environ.get("LLM_API_KEY")
    if not key:
        return None
    base = os.environ.get("LLM_BASE_URL") or "https://api.openai.com/v1"
    model = os.environ.get("LLM_MODEL") or "gpt-4o-mini"
    try:
        r = requests.post(f"{base.rstrip('/')}/chat/completions", timeout=60,
                          headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                          json={"model": model, "temperature": 0.6, "max_tokens": max_tokens,
                                "messages": [{"role": "system", "content": SYSTEM},
                                             {"role": "user", "content": prompt}]})
        r.raise_for_status()
        txt = r.json()["choices"][0]["message"]["content"]
        m = re.search(r"\{.*\}", txt, re.S)
        return json.loads(m.group(0)) if m else None
    except Exception as e:
        print(f"[llm] falling back to templates: {e}")
        return None
