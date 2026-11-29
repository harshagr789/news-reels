"""Maps, lower-third labels, headline highlights, transitions and picture effects (blur masks, lifts)."""
import numpy as np

from newsreels import maps, timeline, video
from newsreels.state import Story
from newsreels.util import write_json

PLACES = {"surat, gujarat, india": {"lnglat": [72.83, 21.21], "name": "Surat", "bbox": None},
          "bilimora, gujarat, india": {"lnglat": [72.97, 20.77], "name": "Bilimora", "bbox": None},
          "mumbai, india": {"lnglat": [72.86, 19.06], "name": "Mumbai", "bbox": None},
          "ahmedabad, india": {"lnglat": [72.58, 23.02], "name": "Ahmedabad", "bbox": None},
          "srinagar, india": {"lnglat": [74.80, 34.08], "name": "Srinagar", "bbox": None},
          "nowhere at all": {}}


def _cache(tmp_path, monkeypatch):
    settings = maps.load_settings()
    monkeypatch.setattr(type(settings), "runs_dir", property(lambda self: tmp_path / "runs"))
    write_json(tmp_path / "runs" / "_cache" / "geocode.json", PLACES)


def _story(tmp_path):
    run = tmp_path / "run"
    write_json(run / "run.json", {"area": "India politics"})
    d = run / "stories" / "01_x"
    write_json(d / "story.json", {"title": "Bullet train trials", "theme": "politics"})
    write_json(d / "dossier.json", {"event_date": "2026-11-23", "facts": [
        {"id": "F1", "text": "Railway Minister Ashwini Vaishnaw targets trials by May 2027.", "status": "confirmed"},
        {"id": "F2", "text": "Testing is planned on the 50-km Surat-Bilimora section.", "status": "confirmed"},
        {"id": "F3", "text": "The Mumbai-Ahmedabad corridor is 508 km long.", "status": "confirmed"}]})
    segs = ["Bullet train trials are targeted for May next year says railway minister Ashwini Vaishnaw while the "
            "first passenger service is planned later and the corridor work goes on",
            "Testing is planned between Surat and Bilimora in Gujarat",
            "The Mumbai to Ahmedabad line aims to cut travel time"]
    words, t = [], 0.0
    for si, text in enumerate(segs):
        for w in text.split():
            words.append({"text": w, "seg": si, "start": round(t, 2), "end": round(t + 0.3, 2)})
            t += 0.45
    write_json(d / "audio" / "words.json", {"audio": "audio/voiceover.wav", "duration": round(t, 2), "words": words})
    write_json(d / "script.json", {"segments": [
        {"role": "hook", "text": segs[0], "onscreen": "Trials by May 2027", "facts": ["F1"], "media": ["x1"]},
        {"role": "beat", "text": segs[1], "onscreen": "50-km test section", "facts": ["F2"], "media": ["m1"]},
        {"role": "outro", "text": segs[2], "onscreen": "508 km in all", "facts": ["F3"], "media": ["m2"]}]})
    media = [{"id": "x1", "kind": "image", "path": "media/x1.jpg", "shot": "Ashwini Vaishnaw speaking", "px": [800, 600],
              "aspect": 1.33, "faces": [[0.4, 0.2, 0.2, 0.3]], "published": "2025-01-01", "luma": 200},
             {"id": "m1", "kind": "clip", "origin": "official", "path": "media/m1.mp4", "shot": "Overhead wires at Navsari", "duration": 8,
              "px": [1920, 1080], "aspect": 1.78, "luma": 40, "masks": [{"from": 1.0, "to": 3.0,
                                                                          "box": [0.3, 0.4, 0.7, 0.6]}], "masks_v": 2},
             {"id": "m2", "kind": "clip", "origin": "official", "path": "media/m2.mp4", "shot": "Train coach assembly", "duration": 8,
              "px": [1920, 1080], "aspect": 1.78, "luma": 180, "graphic": True,
              "masks": [{"from": 0.0, "to": 8.0, "box": [0.1, 0.8, 0.9, 0.95]}], "masks_v": 2}]
    write_json(d / "media_index.json", media)
    return Story(d), {m["id"]: m for m in media}


GOOD = [
    {"onscreen": "Trials by May 2027", "highlight": "May 2027", "facts": ["F1"],
     "shots": [{"media": "x1", "label": {"name": "Ashwini Vaishnaw", "role": "Railway Minister"}},
               {"media": "m1", "anchor": "passenger"}]},
    {"onscreen": "50-km test section", "facts": ["F2"],
     "shots": [{"media": "m1"}, {"media": "map", "anchor": "Surat"}],
     "map": {"places": [{"name": "Surat", "query": "Surat, Gujarat, India", "anchor": "Surat"},
                        {"name": "Bilimora", "query": "Bilimora, Gujarat, India", "anchor": "Bilimora"}],
             "route": "line", "tag": "Test section · 50 km"}},
    {"onscreen": "508 km in all", "facts": ["F3"], "shots": [{"media": "map"}],
     "map": {"places": [{"name": "Mumbai", "query": "Mumbai, India", "anchor": "Mumbai"},
                        {"name": "Ahmedabad", "query": "Ahmedabad, India", "anchor": "Ahmedabad"}]}}]


def test_map_label_highlight_plan_passes_and_becomes_one_map_shot(tmp_path, monkeypatch):
    _cache(tmp_path, monkeypatch)
    st, info = _story(tmp_path)
    write_json(st.p("video.json"), {"segments": GOOD})
    errs, warns, _ = video.check_video(st, info)
    assert errs == []
    assert any("Surat -> 21.210N 72.830E" in w for w in warns)      # the director sees where each place landed
    tl = timeline.build_timeline(st)
    maps_ = [sh for sh in tl["shots"] if sh["kind"] == "map"]
    assert len(maps_) == 1                                           # segments 2 and 3 share one moving map
    m = maps_[0]["map"]
    assert [p["name"] for p in m["places"]] == ["Surat", "Bilimora", "Mumbai", "Ahmedabad"]
    surat = m["places"][0]
    assert surat["at"] == 14.4                                         # pops in when "Surat" is spoken (word 33)
    assert len(m["cams"]) == 3 and m["cams"][2]["at"] < tl["segments"][2]["start"]   # pulls back before "Mumbai"
    assert m["lines"][-1]["color"] == "accent" and m["tags"][0]["text"] == "Test section · 50 km"
    assert m["note"] == "Route approximate" and m["hideStates"] is False
    assert tl["segments"][0]["highlight"] == "May 2027"
    lb = tl["shots"][0]["label"]
    assert lb["kind"] == "person" and lb["title"] == "Ashwini Vaishnaw"
    assert lb["sub"] == "Railway Minister · File"                     # published long before: file photo


def test_map_and_extras_problems_are_caught(tmp_path, monkeypatch):
    _cache(tmp_path, monkeypatch)
    st, info = _story(tmp_path)
    bad = [
        {"onscreen": "Trials by May 2027", "highlight": "June", "transition": "slide", "facts": ["F1"],
         "shots": [{"media": "map"}, {"media": "x1", "anchor": "Vaishnaw",
                                      "label": {"name": "Narendra Modi", "role": "Prime Minister"}},
                   {"media": "m1", "anchor": "while"}],
         "map": {"places": [{"name": "Atlantis", "query": "Nowhere at all"}]}},
        {"onscreen": "50-km test section", "facts": ["F2"], "transition": "zoom",
         "shots": [{"media": "m1"}, {"media": "map", "anchor": "Surat"}]},
        {"onscreen": "508 km in all", "facts": ["F3"], "shots": [{"media": "m2"}],
         "map": {"places": [{"name": "Mumbai", "query": "Mumbai, India"}], "tag": "600 km"}}]
    write_json(st.p("video.json"), {"segments": bad})
    errs, _, _ = video.check_video(st, info)
    text = "\n".join(errs)
    assert "opens on the map" in text
    assert "OpenStreetMap does not know 'Nowhere at all'" in text
    assert "none of the map's places is spoken" in text
    assert "highlight 'June' must be words of this segment's onscreen" in text
    assert "first segment has no transition" in text
    assert "transition must be one of fade, cut, slide, wipe" in text
    assert "does not name Narendra Modi" in text                    # labels only name who the item shows
    assert "on screen for only 0.5s; a label needs 2.2s" in text     # too short to read
    assert "a shot shows the map but the segment has no 'map'" in text
    assert "has a 'map' but no shot shows it" in text


def test_map_borders_hidden_near_disputed_areas_and_long_routes_curve(tmp_path, monkeypatch):
    _cache(tmp_path, monkeypatch)
    spec = maps.build([{"start": 0.0, "end": 4.0, "times": {0: 0.5, 1: 1.5},
                        "map": {"places": [{"name": "Delhi", "query": "Ahmedabad, India"},
                                           {"name": "Srinagar", "query": "Srinagar, India"}], "route": "arc"}}], None)
    assert spec["hideStates"] is True
    assert len(spec["lines"][0]["coords"]) > 10                        # great circle, not a straight segment
    a, b = [72.58, 23.02], [74.80, 34.08]
    assert maps.km(a, b) > 1000


def test_picture_effects_blur_burned_text_and_lift_dark_items():
    s = maps.load_settings()
    sh = {"kind": "video", "trim": 0.5, "start": 10.0, "end": 12.0}
    timeline._picture_fx(sh, {"kind": "clip", "luma": 40, "masks": [{"from": 1.0, "to": 3.0, "box": [0, 0, 1, 1]},
                                                                     {"from": 6.0, "to": 8.0, "box": [0, 0, 1, 1]}]}, s)
    assert [m["from"] for m in sh["masks"]] == [1.0]                   # only text within the seconds shown
    assert 1.0 < sh["grade"]["exposure"] <= 1.5
    chart = {"kind": "video", "trim": 0.0, "start": 0.0, "end": 2.0}
    timeline._picture_fx(chart, {"kind": "clip", "graphic": True, "luma": 40,
                                 "masks": [{"from": 0.0, "to": 3.0, "box": [0, 0, 1, 1]}]}, s)
    assert "masks" not in chart and "grade" not in chart              # a chart's text is what it shows
    bright = {"kind": "image", "start": 0.0, "end": 2.0}
    timeline._picture_fx(bright, {"kind": "image", "luma": 200}, s)
    assert "grade" not in bright


def test_still_graphic_over_moving_footage_is_found_but_scene_is_not():
    from newsreels.media_analysis import _still_overlays
    rng = np.random.default_rng(1)
    world = rng.integers(0, 255, (240, 1400), dtype=np.uint8)
    frames = []
    for i in range(30):                                                # a camera pan over a detailed scene
        fr = world[:, i * 20:i * 20 + 640].copy()
        fr[100:150, 220:420] = 30                                      # a graphic box with text that stays put
        for x in range(230, 410, 18):
            fr[112:138, x:x + 9] = 240
        frames.append(fr)
    found = _still_overlays(np.stack(frames), 5.0)
    assert found and all(0.3 < b[0] + b[2] / 2 < 0.7 and 0.35 < b[1] + b[3] / 2 < 0.6 for _, _, b in found)
    still = np.stack([world[:, :640]] * 30)                            # a still shot: nothing to tell apart
    assert _still_overlays(still, 5.0) == []


def test_subtitles_keep_clear_of_a_lower_third():
    from newsreels import captions as cx
    cap = {"start": 0.0, "end": 2.0, "seg": 0, "words": [{"text": "Hello", "start": 0.0, "end": 0.3}]}
    shots = [{"label": {"at": 0.5, "until": 3.0}}]
    assert cx.LABEL_ZONE in cx.obstacles(cap, [], [], "plain", "", shots)
    assert cx.LABEL_ZONE not in cx.obstacles({**cap, "start": 3.5, "end": 4.0}, [], [], "plain", "", shots)
