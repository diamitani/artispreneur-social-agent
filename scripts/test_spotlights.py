"""Local spotlight smoke test: builds N consecutive spotlights (no repeats), never posts.
  python scripts/test_spotlights.py [N] [--out out/spotlight-test]"""
import json, sys
from datetime import date, timedelta
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from agent.main import load_cfg
from agent import generate

n = int(sys.argv[1]) if len(sys.argv) > 1 else 3
cfg = load_cfg()
state = {"posts": []}
out_root = Path("out/spotlight-test")
d0 = date(2026, 12, 12)
for i in range(n):
    d = d0 + timedelta(days=2 * i)
    out = out_root / d.isoformat()
    out.mkdir(parents=True, exist_ok=True)
    p = generate.build_spotlight(cfg, d, out, state)
    for o in p["outputs"]:
        generate.assert_links_ok(cfg, o["caption"])
    state["posts"].append({"date": d.isoformat(), "slot": "feature", "spotlight": p.get("spotlight"), "dry_run": False})
    (out / "piece.json").write_text(json.dumps(p, indent=2, ensure_ascii=False))
    print(json.dumps({"date": d.isoformat(), "artist": p.get("spotlight"), "title": p["title"],
                      "facts": [(f["kind"], f["text"], f["source"]) for f in p.get("facts", [])],
                      "ig_caption": p["outputs"][0]["caption"], "tt_caption": p["outputs"][-1]["caption"],
                      "media": [m for o in p["outputs"] for m in o["media"]]}, ensure_ascii=False, indent=1))
