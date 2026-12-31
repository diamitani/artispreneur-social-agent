import pytest
from agent import qc


def piece(path, caption="Music business news today."):
    return {"kind": "news", "date": "2026-12-31",
            "outputs": [{"network": "tiktok", "type": "video", "media": [str(path)], "caption": caption}]}


def test_bad_piece_is_retried_twice_then_held(tmp_path):
    calls = []
    def build(*a):
        calls.append(1)
        return piece(tmp_path / "missing.mp4", "Hello {name}")
    with pytest.raises(qc.Held):
        qc.checked_build(build, {}, "2026-12-31", "news", tmp_path, {"posts": []})
    assert len(calls) == 3


def test_same_video_never_posts_on_a_second_day(tmp_path):
    f = tmp_path / "a.mp4"
    f.write_bytes(b"0" * 20_000)
    state = {"posts": [{"date": "2026-12-30", "video_sha": qc.video_hash(piece(f))}]}
    assert any("already posted" in p for p in qc.problems(piece(f), state))
