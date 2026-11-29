from pathlib import Path

from newsreels import media
from newsreels.state import Story
from newsreels.util import write_json


def _limits(monkeypatch, **over):
    """Run media.assess with other targets (keys like media.target_units)."""
    real = media.load_settings()

    class S:
        def get(self, k, d=None):
            return over[k] if k in over else real.get(k, d)

        def path(self, k):
            return real.path(k)
    monkeypatch.setattr(media, "load_settings", lambda *a, **k: S())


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


def test_third_party_photos_count_and_no_clip_demand_when_enough(tmp_path, monkeypatch):
    _limits(monkeypatch, **{"media.target_units": 7, "media.min_clips": 1})   # 6 photos + one single-scene clip
    kept = [{"id": f"c{i}", "shot": "market", "why": "", "path": f"images/{i}.jpg", "rights": "third_party"}
            for i in range(6)]
    st = _story(tmp_path, kept)
    f = st.dir / "media" / "2026-11-17_x"
    (f / "clips").mkdir()
    (f / "clips" / "01_mcx.mp4").write_bytes(b"mp4")
    state = media.read_json(f / "_work" / "state.json")
    state["clips"] = [{"video": "v", "path": "clips/01_mcx.mp4", "start": 1, "end": 9, "shot": "market",
                       "why": "", "channel": "MCX"}]
    write_json(f / "_work" / "state.json", state)
    assert [m["id"] for m in media.media_index(st)] == ["m01", "m02", "m03", "m04", "m05", "m06", "m07"]
    assert media.assess(st) == ([], [])


def test_watermarked_stock_previews_are_blocked_but_keep_their_ids(tmp_path):
    kept = [{"id": f"c{i}", "shot": "market", "why": "", "path": f"images/{i}.jpg", "rights": "third_party"}
            for i in range(4)]
    st = _story(tmp_path, kept, credits=["vecteezy.com", "Reuters", "istockphoto.com", "isro.gov.in"])
    idx = media.media_index(st)
    assert [m["id"] for m in idx] == ["m01", "m02", "m03", "m04"]
    assert [m["blocked"] for m in idx] == [True, False, True, False]
    problems, _ = media.assess(st)
    assert any("gives 2 different shots" in p for p in problems)  # blocked items don't count


def test_too_little_media_asks_for_more(tmp_path):
    st = _story(tmp_path, [{"id": "c1", "shot": "a", "why": "", "path": "images/1.jpg", "rights": "official"}],
                finished=False)
    problems, asks = media.assess(st)
    assert any("gives 1 different shots" in p for p in problems) and any("finish" in p for p in problems)
    assert asks


def test_lost_work_state_falls_back_to_the_finished_manifest(tmp_path):
    st = _story(tmp_path, [])
    f = st.dir / "media" / "2026-11-17_x"
    (f / "images" / "01_gold.jpg").write_bytes(b"jpg")
    (f / "clips").mkdir()
    (f / "clips" / "01_mcx.mp4").write_bytes(b"mp4")
    write_json(f / "manifest.json", {"assets": [
        {"kind": "image", "path": "images/01_gold.jpg", "status": "saved", "credit": "Reuters", "rights": "publisher",
         "reason": "Gold bars: close-up of bullion", "scores": {"shot": "Gold bars"}, "width": 1500, "height": 1000},
        {"kind": "image", "path": "images/02_gone.jpg", "status": "saved"},
        {"kind": "video", "status": "saved", "credit": "MCX", "rights": "official", "clips": [
            {"path": "clips/01_mcx.mp4", "vertical": "clips_9x16/01_mcx_9x16.mp4", "start": 10, "end": 18,
             "why": "Trading floor: dealers at screens"}]}]})
    idx = media.media_index(st)
    assert [(m["id"], m["kind"], m["shot"]) for m in idx] == [("m01", "image", "Gold bars"),
                                                             ("m02", "clip", "Trading floor")]
    assert idx[0]["why"] == "close-up of bullion" and idx[1]["path"].endswith("clips/01_mcx.mp4")
    assert idx[1]["duration"] == 8 and idx[1]["vertical"] is False


def test_media_target_counts_shot_units_and_items_other_reels_already_show(tmp_path, monkeypatch):
    _limits(monkeypatch, **{"media.target_units": 4, "media.min_clips": 0})
    kept = [{"id": f"c{i}", "shot": "market", "why": "", "path": f"images/{i}.jpg", "rights": "third_party"}
            for i in range(3)]
    st = _story(tmp_path, kept)
    f = st.dir / "media" / "2026-11-17_x"
    for i in range(3):
        (f / "images" / f"{i}.jpg").write_bytes(f"photo {i}".encode())
    # a clip counts once per camera scene (a 12 s continuous shot = 2, being 10 s+), not once per 3 s
    assert media.shot_units([{"kind": "image"}, {"kind": "clip", "duration": 12}, {"kind": "clip", "duration": 2}]) == 4
    assert media.shot_units([{"kind": "clip", "duration": 8, "cuts": [3.0, 3.25, 6.0]}]) == 3   # 0-3, 3-6, 6-8
    assert media.clip_scenes({"duration": 8, "cuts": [0.25, 7.5]}) == [(0.0, 8.0)]            # a flash at each end
    assert any("gives 3 different shots" in p for p in media.assess(st)[0])
    other = st.run_dir / "stories" / "02_y"                                   # another reel of the run shows photo 0
    (other / "media").mkdir(parents=True)
    (other / "media" / "a.jpg").write_bytes(b"photo 0")
    write_json(other / "media_index.json", [{"id": "m01", "kind": "image", "path": "media/a.jpg"}])
    idx = media.media_index(st)
    assert idx[0]["run_reuse"].startswith("y") and "run_reuse" not in idx[1] and not idx[0].get("blocked")
    assert any("gives 2 different shots" in p for p in media.assess(st)[0])  # it no longer counts


def test_low_resolution_items_count_less_and_the_supervisor_asks_for_sharper_ones(tmp_path, monkeypatch):
    from newsreels.media_quality import item_quality
    assert item_quality({"kind": "clip", "px": [1920, 1080]})["tier"] == "good"
    assert item_quality({"kind": "clip", "px": [1280, 720]})["tier"] == "low"       # 2.7x to fill 9:16
    assert item_quality({"kind": "clip", "px": [720, 1280]})["tier"] == "good"      # vertical 720p fills at 1.5x
    assert item_quality({"kind": "image", "px": [1200, 675]})["tier"] == "low"      # the usual social card
    assert item_quality({"kind": "image", "px": [640, 360]})["tier"] == "poor"
    assert item_quality({"kind": "image", "px": [1200, 675], "graphic": True})["tier"] == "good"  # shown whole
    assert item_quality({"kind": "clip", "px": [1920, 1080], "kbps": 150, "fps": 30})["tier"] == "low"
    assert item_quality({"kind": "image"}) == {}
    assert media.shot_units([{"kind": "image", "px": [2000, 1333]}, {"kind": "image", "px": [1200, 675]},
                             {"kind": "clip", "duration": 12, "px": [1280, 720]}, {"kind": "image"}]) == 3
    _limits(monkeypatch, **{"media.target_units": 4, "media.min_clips": 0})
    kept = [{"id": f"c{i}", "shot": "market", "why": "", "path": f"images/{i}.jpg", "rights": "third_party"}
            for i in range(4)]
    st = _story(tmp_path, kept)
    f = st.dir / "media" / "2026-11-17_x"
    state = media.read_json(f / "_work" / "state.json")
    state["cands"]["c0"].update(w=1200, h=675)
    write_json(f / "_work" / "state.json", state)
    problems, asks = media.assess(st)
    assert any("gives 3 different shots" in p for p in problems)
    assert any("m01 1200x675" in a and "sharper" in a for a in asks)
    write_json(st.p("media", "upgrades.json"), {f"media/2026-11-17_x/{kept[0]['path']}": {
        "url": "https://a/x.jpg?w=1200", "to": "https://a/x.jpg", "from_size": [1200, 675], "size": [2400, 1350]}})
    idx = media.media_index(st)
    assert (idx[0]["width"], idx[0]["height"], idx[0]["upgraded_from"]) == (2400, 1350, "1200x675")
    assert media.assess(st) == ([], [])


def test_generic_stock_fills_only_part_of_the_target(tmp_path, monkeypatch):
    _limits(monkeypatch, **{"media.target_units": 8, "media.min_clips": 0, "media.max_generic_share": 0.5})
    st = _story(tmp_path, [])
    gen = [{"id": f"g{i}", "kind": "image", "shot": "illustrative hands", "path": f"g{i}.jpg",
            "check": {"relevance": "generic", "category": "other"}} for i in range(10)]
    own = [{"id": "p1", "kind": "image", "shot": "the minister", "path": "p1.jpg"}]
    monkeypatch.setattr(media, "media_index", lambda story: gen + own)
    problems, asks = media.assess(st)
    assert any("gives 5 different shots" in p and "generic b-roll counts at most 4" in p for p in problems)
    assert any("material of THIS story" in a for a in asks)
