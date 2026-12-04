from datetime import datetime
from zoneinfo import ZoneInfo
from agent.main import due_slot, load_cfg
from agent.generate import safe

CT = ZoneInfo("America/Chicago")


def test_due_slots():
    cfg, st = load_cfg(), {"posts": []}
    assert due_slot(cfg, datetime(2026, 12, 4, 8, 0, tzinfo=CT), st) is None
    assert due_slot(cfg, datetime(2026, 12, 4, 9, 4, tzinfo=CT), st) == "news"
    assert due_slot(cfg, datetime(2026, 12, 4, 13, 20, tzinfo=CT), st) == "feature"
    assert due_slot(cfg, datetime(2026, 12, 4, 17, 31, tzinfo=CT), st) == "promo"
    st = {"posts": [{"date": "2026-12-04", "slot": "news", "dry_run": False}]}
    assert due_slot(cfg, datetime(2026, 12, 4, 10, 0, tzinfo=CT), st) is None
    # summer time: 14:00 UTC = 09:00 CDT
    assert due_slot(cfg, datetime(2027, 6, 1, 14, 0, tzinfo=ZoneInfo("UTC")).astimezone(CT), {"posts": []}) == "news"


def test_guard():
    cfg = load_cfg()
    assert safe("Streaming payouts are shifting. Know your rights.", "payouts rose 12%", cfg)
    assert not safe("Payouts rose 40%", "payouts rose 12%", cfg)          # invented number
    assert not safe("Meet your new label desk", "", cfg)                    # bare "desk" still banned
    assert safe("Artie delegates to specialist label desks.", "specialist label desks", cfg)
