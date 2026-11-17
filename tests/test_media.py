from pathlib import Path

from newsreels import media
from newsreels.state import Story
from newsreels.util import write_json


def _story(tmp_path: Path, kept: list[dict], finished: bool = True, credits: list[str] | None = None) -> Story:
    d = tmp_path / "run" / "stories" / "01_x"
    f = d / "media" / "2026-11-17_x"
    (f / "_work").mkdir(parents=True)
    (f / "images").mkdir()
    write_json(d / "story.json", {"title": "x"})
    (d / "media" / ".current").write_text(str(f), encoding="utf-8")
    cands = {}
    for i, k in enumerate(kept):
        (f / k["path"]).write_bytes(b"jpg")
        cands[k["id"]] = {"credit": (credits or [])[i] if credits else "site.com", "rights": k.pop("rights"),
                          "w": 1200, "h": 800}
    write_json(f / "_work" / "state.json", {"kept": kept, "cands": cands, "clips": []})
    if finished:
        write_json(f / "manifest.json", {})
    return Story(d)


def test_third_party_photos_count_and_no_clip_demand_when_enough(tmp_path):
    kept = [{"id": f"c{i}", "shot": "market", "why": "", "path": f"images/{i}.jpg", "rights": "third_party"}
            for i in range(5)]
    st = _story(tmp_path, kept)
    assert [m["id"] for m in media.media_index(st)] == ["m01", "m02", "m03", "m04", "m05"]
    assert media.assess(st) == ([], [])


def test_watermarked_stock_previews_are_blocked_but_keep_their_ids(tmp_path):
    kept = [{"id": f"c{i}", "shot": "market", "why": "", "path": f"images/{i}.jpg", "rights": "third_party"}
            for i in range(4)]
    st = _story(tmp_path, kept, credits=["vecteezy.com", "Reuters", "istockphoto.com", "isro.gov.in"])
    idx = media.media_index(st)
    assert [m["id"] for m in idx] == ["m01", "m02", "m03", "m04"]
    assert [m["blocked"] for m in idx] == [True, False, True, False]
    problems, _ = media.assess(st)
    assert any("Only 2" in p for p in problems)  # blocked items don't count towards the reel


def test_too_little_media_asks_for_more(tmp_path):
    st = _story(tmp_path, [{"id": "c1", "shot": "a", "why": "", "path": "images/1.jpg", "rights": "official"}],
                finished=False)
    problems, asks = media.assess(st)
    assert any("Only 1" in p for p in problems) and any("finish" in p for p in problems)
    assert asks
