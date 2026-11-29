import pytest

from newsreels import timeline
from newsreels.state import Story
from newsreels.util import write_json


def _story(tmp_path):
    run = tmp_path / "run"
    write_json(run / "run.json", {"area": "India business", "created": "2026-11-17T10:00:00+00:00"})
    d = run / "stories" / "01_x"
    write_json(d / "story.json", {"title": "Sensex rally", "theme": "finance"})
    write_json(d / "dossier.json", {"sources": [{"id": "a1", "outlet": "Mint"}]})
    # one long segment with a single wide photo (face on the right), one short segment with a clip
    words = []
    t = 0.0
    for i, w in enumerate(("Sensex and Nifty just surged to a nine month high as banks led the gains today "
                           "and foreign funds kept buying").split()):
        words.append({"text": w, "seg": 0, "start": round(t, 2), "end": round(t + 0.35, 2)})
        t += 0.4
    for w in "Will it last?".split():
        words.append({"text": w, "seg": 1, "start": round(t, 2), "end": round(t + 0.35, 2)})
        t += 0.4
    write_json(d / "audio" / "words.json", {"audio": "audio/voiceover.wav", "duration": round(t, 2), "words": words})
    write_json(d / "media_index.json", [
        {"id": "m01", "kind": "image", "path": "media/a.jpg", "credit": "x", "rights": "cc", "aspect": 1.5,
         "focus": [0.8, 0.4], "faces": [[0.75, 0.3, 0.1, 0.12]], "graphic": False},
        {"id": "m02", "kind": "clip", "path": "media/b.mp4", "credit": "y", "rights": "official", "duration": 10},
        {"id": "m03", "kind": "image", "path": "media/c.jpg", "credit": "z", "rights": "cc", "aspect": 1.6,
         "graphic": True}])
    write_json(d / "script.json", {"segments": [
        {"role": "hook", "text": " ".join(w["text"] for w in words if w["seg"] == 0), "onscreen": 'NINE-MONTH "HIGH"',
         "media": ["m01"], "stat": {"value": "62,422", "label": "Nifty Bank", "direction": "up"}},
        {"role": "outro", "text": "Will it last?", "onscreen": "RALLY OR CORRECTION?", "media": ["m02", "m03"]}]})
    return Story(d)


def test_long_segments_are_split_and_photos_cropped_to_the_subject(tmp_path):
    tl = timeline.build_timeline(_story(tmp_path))
    hook_shots = [s for s in tl["shots"] if s["seg"] == 0]
    assert len(hook_shots) >= 3                                       # ~8 s of hook -> several shots
    assert all(s["end"] - s["start"] <= 3.3 for s in tl["shots"][:-1])
    assert len({s["media"] for s in hook_shots}) == len(hook_shots)   # no picture shown twice: unused items fill in
    assert hook_shots[0]["fit"] == "cover" and hook_shots[0]["pos"][0] > 0.7  # crop follows the face (right)
    assert hook_shots[0]["transition"] == "none" and hook_shots[1]["transition"] == "cut"
    outro = [s for s in tl["shots"] if s["seg"] == 1]
    assert outro[0]["kind"] == "video" and outro[0]["transition"] == "fade"
    assert outro[-1]["fit"] == "contain"                              # charts are shown whole
    assert tl["shots"][-1]["end"] == tl["duration"] > tl["narrationEnd"]  # closing card after the voice
    assert tl["segments"][0]["onscreen"] == "NINE-MONTH HIGH"
    assert tl["segments"][0]["stat"]["value"] == "62,422"
    assert tl["kicker"] == "MARKETS" and tl["brand"]["accent"] != "#FFD400" and tl["badge"] == ""
    assert tl["music"]["src"].startswith("audio/music") and any(x["src"].endswith("pop.wav") for x in tl["sfx"])
    assert tl["speech"][0][0] == 0.0


def test_plain_headlines_use_sentence_case_with_names_from_the_narration():
    n = "Nifty Bank hit a record. ISRO and Kohli shone at the ICC event in Las Vegas. Sehwag's son was the star."
    assert timeline.plain_case("SEHWAG'S SON, NEXT BIG THING", n) == "Sehwag's son, next big thing"
    assert timeline.plain_case("ISRO TO THE RESCUE", n) == "ISRO to the rescue"
    assert timeline.plain_case("F1 IN VEGAS BY FEB 2037", n) == "F1 in Vegas by Feb 2037"
    assert timeline.plain_case("Already Mixed Case", n) == "Already Mixed Case"


# ------------------------------------------------------------------ say/show anchors
def _ws(*segs):
    out, t = [], 0.0
    for si, text in enumerate(segs):
        for w in text.split():
            out.append({"text": w, "seg": si, "start": round(t, 2), "end": round(t + 0.3, 2)})
            t += 0.5
    return out


def test_anchor_time_matches_phrase_in_segment_then_falls_back():
    ws = _ws("Two new iPhones arrive", "and two MacBooks, too.")
    assert timeline.anchor_time(ws, 1, "MacBook", 0.0) == 3.0  # plural/punctuation tolerant
    assert timeline.anchor_time(ws, 0, "new iPhones", 9.9) == 0.5
    assert timeline.anchor_time(ws, 0, "MacBooks", 9.9) == 3.0  # not in seg 0 -> whole script
    assert timeline.anchor_time(ws, 0, "iPad", 9.9) == 9.9
    assert timeline.anchor_time(ws, 0, None, 1.5) == 1.5


def test_resolve_visuals_times_cards_and_items_on_spoken_words():
    ws = _ws("Apple may launch an iPhone and an iPad soon", "Last year prices were high")
    script = {"segments": [
        {"visuals": [{"type": "list", "title": "Lineup", "anchor": "launch",
                      "items": [{"label": "iPhone 18", "anchor": "iPhone"}, {"label": "iPad", "anchor": "iPad"}]}]},
        {"visuals": [{"type": "price", "title": "Prices", "anchor": "prices", "items": [{"label": "x", "value": "1"}]}]}]}
    vis = timeline.resolve_visuals(script, ws, [(0.0, 4.9), (4.9, 7.5)], 7.5)
    assert [v["type"] for v in vis] == ["list", "price"]
    lst, price = vis
    assert lst["start"] == 0.85 and [i["at"] for i in lst["items"]] == [1.9, 3.4]
    assert "anchor" not in lst["items"][0]
    assert lst["end"] == 4.9 and price["start"] == 5.35  # card leaves with its segment
    assert price["end"] == 7.5


def test_cue_bounds_cuts_media_when_named():
    ws = _ws("A new iPhone and then a MacBook appear here today")
    g = {"cues": [{"media": "m1"}, {"media": "m2", "anchor": "MacBook"}]}
    assert timeline.cue_bounds(g, 0, ws, 0.0, 5.0) == [("m1", 0.0, 2.9), ("m2", 2.9, 5.0)]
    assert timeline.cue_bounds({}, 0, ws, 0.0, 5.0) is None

# ------------------------------------------------------------------ framing and repeats
def test_repeated_photo_becomes_a_relevant_other_item_or_one_longer_shot():
    media = {"m1": {"kind": "image", "shot": "Sensex board"}, "m2": {"kind": "image", "shot": "Bank stocks fall"},
             "m3": {"kind": "image", "shot": "Cricket stadium"}, "m4": {"kind": "image", "shot": "Bank tower",
                                                                       "blocked": True}}
    plan = [("m1", 0.0, 2.0, 0, 3), ("m1", 2.0, 4.0, 1, 3), ("m1", 4.0, 6.0, 2, 3)]
    out = timeline._vary(plan, media, "Bank shares dragged the market", [], {})
    assert [p[0] for p in out] == ["m1", "m2", "m3"]          # unused items first (relevant first); never blocked m4
    merged = timeline._vary(plan[:2], {"m1": media["m1"]}, "Bank shares", [], {})
    assert merged == [("m1", 0.0, 4.0, 0, 2, None)]           # nothing else left: one continuous move
    soft = {**media, "m2": {**media["m2"], "px": [640, 360]}, "m5": {"kind": "image", "shot": "Bank results",
                                                                     "px": [2400, 1600]}}
    assert [p[0] for p in timeline._vary(plan[:2], soft, "Bank shares dragged the market", [], {})] == ["m1", "m5"]


def test_small_sources_are_not_blown_up_and_clips_are_framed_on_their_subject():
    small = {"kind": "image", "path": "a.jpg", "aspect": 1.5, "px": [1200, 800], "focus": [0.5, 0.4]}
    tiny = {**small, "px": [480, 320]}
    big = {**small, "px": [3000, 2000]}
    punch = timeline._variant(small, 1, 0, 2.0, 3)
    assert punch["fit"] == "cover" and max(punch["zoom"]) * timeline._upscale(small) <= 2.5 + 1e-6
    assert timeline._variant(big, 1, 0, 2.0, 3)["zoom"] == [1.28, 1.36]
    assert timeline._variant(tiny, 0, 0, 2.0, 1)["fit"] == "contain"
    clip = {"kind": "clip", "path": "b.mp4", "duration": 8, "aspect": 16 / 9, "px": [1920, 1080], "focus": [0.8, 0.4]}
    v = timeline._variant(clip, 0, 0, 2.0, 1)
    assert v["kind"] == "video" and v["fit"] == "cover" and v["pos"][0] > 0.8   # crop follows the subject
    assert timeline._variant({**clip, "graphic": True}, 0, 0, 2.0, 1)["fit"] == "contain"
    assert timeline._variant({**clip, "px": [320, 240], "aspect": 4 / 3}, 0, 0, 2.0, 1)["fit"] == "contain"


def test_clip_shots_skip_the_seconds_the_media_checker_flags():
    clip = {"kind": "clip", "path": "b.mp4", "duration": 8, "check": {
        "note": "Leaders jointly wave green flag; avoid split-screen train montage at 6-7 seconds."}}
    assert timeline.avoid_ranges(clip) == [[6.0, 7.5]]
    late = timeline._variant(clip, 1, 0, 3.0, 2)        # would start at 4 s and run into the montage
    assert late["trim"] + 3.0 <= 6.0 and not late["loop"]
    studio = {**clip, "check": {"note": "Curved display alternates with studio presenter at 0:00, 0:05-0:06 and 0:08."}}
    assert timeline.avoid_ranges(studio) == [[5.0, 6.5], [0.0, 1.0], [7.7, 8.0]]
    assert timeline._variant(studio, 0, 0, 3.0, 1)["trim"] == 1.0
    plain = {**clip, "check": {"note": "BSE bull and signage; 2024 archive context."}}
    assert timeline.avoid_ranges(plain) == [] and timeline._variant(plain, 1, 0, 3.0, 2)["trim"] == 4.0


def test_ffmpeg_fallback_photo_shots_last_their_full_length(tmp_path):
    import subprocess

    import cv2
    import numpy as np

    from newsreels.render import _shot_video
    from newsreels.state import Story
    d = tmp_path / "s"
    d.mkdir()
    cv2.imwrite(str(d / "a.jpg"), np.random.default_rng(0).integers(0, 255, (200, 300, 3)).astype(np.uint8))
    base = {"kind": "image", "src": "a.jpg", "px": [300, 200], "box": [0, 0, 1, 1], "zoom": [1.0, 1.04]}
    shots = {"stack": {**base, "fit": "stack", "panels": [{"cam": [0.3, 0.4], "zoom": 1.2},
                                                           {"cam": [0.7, 0.4], "zoom": 1.2}]},
             "cover": {**base, "fit": "cover", "cam": [[0.5, 0.5], [0.5, 0.5]]},
             "contain": {**base, "fit": "contain", "view": [0, 80, 216, 120]}}
    for name, sh in shots.items():
        out = d / f"{name}.mp4"
        _shot_video(Story(d), sh, 1.0, out, 10, 216, 384)  # (boxblur needs frames about this big)
        n = subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0", "-show_entries",
                            "stream=nb_read_frames", "-of", "csv=p=0", str(out)], capture_output=True,
                           text=True).stdout.strip()
        assert int(n) == 10, (name, n)


def test_small_speakers_in_clips_get_a_closer_crop_and_stats_avoid_faces():
    m = {"kind": "clip", "path": "c.mp4", "duration": 10, "px": [1920, 1080], "box": [0, 0, 1, 1],
         "track": [[0, 0.5, 0.6], [10, 0.5, 0.6]], "subj": [[t, 0.47, 0.55, 0.06, 0.08] for t in range(10)],
         "fs": [[t, [[0.47, 0.55, 0.06, 0.08]]] for t in range(10)], "faces": [[0.47, 0.55, 0.06, 0.08]]}
    shot = timeline._variant(m, 0, 0, 3.0, 1)
    assert shot["fit"] == "cover" and shot["zoom"][0] > 1.3           # face 8% of the height -> move in
    assert max(shot["zoom"]) * timeline._upscale(m) <= 2.5 + 1e-6       # never past the upscale cap
    assert timeline._variant({**m, "fs": []}, 0, 0, 3.0, 1)["zoom"][0] == 1.0
    assert timeline._has_face(m, shot) and not timeline._has_face(m, {"kind": "video", "fit": "contain"})


def test_clips_continue_into_unseen_seconds_and_reuse_is_allowed_when_nothing_is_left():
    media = {"c1": {"kind": "clip", "duration": 9, "shot": "Rocket launch"},
             "p1": {"kind": "image", "shot": "Rocket on the pad"}}
    cursor, uses = {}, {}
    seg1 = timeline._vary([("c1", 0.0, 3.0, 0, 1)], media, "The rocket launch", [], uses, cursor=cursor)
    seg2 = timeline._vary([("c1", 3.0, 6.0, 0, 1)], media, "The rocket launch", ["c1"], uses, cursor=cursor)
    seg3 = timeline._vary([("c1", 6.0, 9.0, 0, 1)], media, "Rocket", ["c1"], uses, cursor=cursor)
    assert [p[5] for p in seg1 + seg2 + seg3] == [0.0, 3.0, 6.0]          # later shots continue the clip
    seg4 = timeline._vary([("c1", 9.0, 12.0, 0, 1)], media, "rocket", ["c1"], uses, cursor=cursor)
    assert seg4[0][0] == "p1"                                             # used up: an unused item takes over
    seg5 = timeline._vary([("p1", 12.0, 14.0, 0, 1)], media, "rocket", ["p1"], uses, cursor=cursor)
    assert seg5[0][0] in ("p1", "c1")                                     # nothing new left: reuse, no error


def test_a_clip_comes_back_only_with_a_camera_scene_not_shown_yet():
    media = {"c1": {"kind": "clip", "duration": 9, "shot": "Rocket launch"},                 # one continuous scene
             "c2": {"kind": "clip", "duration": 9, "shot": "Rocket crowd", "cuts": [4.5]},   # two scenes
             "p1": {"kind": "image", "shot": "Rocket on the pad"}, "p2": {"kind": "image", "shot": "Rocket team"}}
    cursor, uses, shown = {}, {}, {}
    out = timeline._vary([("c1", 0.0, 3.0, 0, 1), ("p1", 3.0, 6.0, 0, 1)], media, "The rocket", [], uses,
                         cursor=cursor, shown=shown)
    back = timeline._vary([("c1", 6.0, 9.0, 0, 1)], media, "The rocket", [x[0] for x in out], uses, cursor=cursor,
                          shown=shown)
    assert back[0][0] != "c1"                    # its unseen seconds are the same scene: another item instead
    media2 = {k: media[k] for k in ("c2", "p2")}
    cursor, uses, shown = {}, {}, {}
    out = timeline._vary([("c2", 9.0, 12.0, 0, 1), ("p2", 12.0, 15.0, 0, 1)], media2, "rocket", [], uses,
                         cursor=cursor, shown=shown)
    again = timeline._vary([("c2", 15.0, 18.0, 0, 1)], media2, "rocket", ["p2"], uses, cursor=cursor, shown=shown)
    assert again[0][0] == "c2" and again[0][5] >= 4.5   # its second scene, not more of the first


# ------------------------------------------------------------------ clean captions (newsreels/captions.py)
def _cap(text, start=0.0, end=2.0, seg=0):
    ws = text.split()
    return {"start": start, "end": end, "seg": seg,
            "words": [{"text": w, "start": start + i * 0.2, "end": start + i * 0.2 + 0.15} for i, w in enumerate(ws)]}


def _photo_shot(faces=None, end=4.0, **kw):
    sh = {"kind": "image", "src": "media/a.png", "media": "p", "start": 0.0, "end": end, "seg": 0,
          "transition": "none", "fit": "cover", "px": [1080, 1920], "box": [0, 0, 1, 1],
          "cam": [[0.5, 0.5], [0.5, 0.5]], "zoom": [1.0, 1.0], **kw}
    return sh, {"p": {"id": "p", "kind": "image", "faces": faces or []}}


_SEG = [{"role": "beat", "start": 0.0, "end": 4.0, "onscreen": "Short", "onscreenPlain": "Short"}]


def test_clean_captions_sit_low_with_the_bottom_edge_at_1540():
    from newsreels import captions as cx
    caps = [_cap("India cooperates with the US")]
    sh, media = _photo_shot()
    cx.place(caps, [sh], media, _SEG, [], 30)
    assert caps[0]["lines"] == 1 and caps[0]["top"] == round(1540 - cx.block_h(1))
    caps = [_cap("India cooperates with the US")]
    cx.place(caps, [{**sh, "kind": "card", "src": None}], {}, _SEG, [], 30)   # cards: low too
    assert caps[0]["top"] + cx.block_h(1) == pytest.approx(1540, abs=1)


def test_clean_captions_move_above_a_low_face_only_where_nothing_else_is():
    from newsreels import captions as cx
    # a face from y 1152 to 1536 (the low caption would cover the mouth): 40 px above its top
    sh, media = _photo_shot([[0.35, 0.6, 0.3, 0.2]])
    caps = [_cap("India cooperates with the US")]
    warn = cx.place(caps, [sh], media, _SEG, [], 30)
    assert caps[0]["top"] == round(1152 - 40 - cx.block_h(1)) and not warn
    # ... unless that would cover the stat card (820-1006): low, with a warning
    seg = [{**_SEG[0], "stat": {"value": "5%", "label": "x", "direction": "up", "at": 0.0}}]
    sh2, media2 = _photo_shot([[0.35, 0.56, 0.3, 0.24]])          # face top 1075 -> above = 947, on the card
    caps = [_cap("India cooperates with the US")]
    warn = cx.place(caps, [sh2], media2, seg, [], 30)
    assert caps[0]["top"] == round(1540 - cx.block_h(1)) and warn
    # ... or the headline (three lines from y 210), or the tag zone above y 330
    text = "Deportations from the US reach a record high for the year"
    hook = [{**_SEG[0], "role": "hook", "onscreen": text, "onscreenPlain": text}]
    assert cx.headline_bottom(hook[0], "plain", "JUST IN") > 506 + cx.CLEAR    # badge + three big lines
    sh3, media3 = _photo_shot([[0.3, 0.33, 0.4, 0.5]])            # face top 634 -> above = 506
    for segs, want in ((hook, round(1540 - cx.block_h(1))), (_SEG, round(633.6 - 40 - cx.block_h(1)))):
        caps = [_cap("India cooperates with the US")]
        cx.place(caps, [sh3], media3, segs, [], 30, "plain", "JUST IN")
        assert caps[0]["top"] == want
    sh4, media4 = _photo_shot([[0.3, 0.2, 0.4, 0.62]])            # face top 384 -> above = 256 < 330
    caps = [_cap("India cooperates with the US")]
    cx.place(caps, [sh4], media4, _SEG, [], 30)
    assert caps[0]["top"] == round(1540 - cx.block_h(1))


def test_clean_captions_go_80px_under_a_letterboxed_picture():
    from newsreels import captions as cx
    sh = {"kind": "video", "src": "media/c.mp4", "media": "c", "start": 0.0, "end": 4.0, "seg": 0,
          "transition": "none", "fit": "contain", "px": [1920, 1080], "box": [0, 0, 1, 1],
          "view": [0, 470, 1080, 640], "zoom": [1.0, 1.03]}
    caps = [_cap("India cooperates with the US")]
    cx.place(caps, [sh], {"c": {"kind": "clip", "fs": []}}, _SEG, [], 30)
    pic_bottom = 470 + 320 + 1080 * 1080 / 1920 * 1.03 / 2          # at its largest (end of the zoom)
    assert caps[0]["top"] == round(pic_bottom + 80)
    # a compact chart above a stat card: under it would cover the card, so low
    seg = [{**_SEG[0], "stat": {"value": "5%", "label": "x", "direction": "up", "at": 0.0}}]
    caps = [_cap("India cooperates with the US")]
    cx.place(caps, [{**sh, "view": [0, 490, 1080, 300]}], {"c": {"kind": "clip"}}, seg, [], 30)
    assert caps[0]["top"] == round(1540 - cx.block_h(1))


def test_stat_card_low_position_stays_clear_of_two_line_captions():
    from newsreels import captions as cx
    for style in ("plain", "bold"):
        assert cx.stat_low(style) + cx.STAT_H[style] <= 1540 - cx.block_h(2) - cx.CLEAR


def test_backing_is_decided_per_shot_and_never_on_bright_or_plain_backgrounds():
    from newsreels import captions as cx
    # shot A: 2 of 3 lines need it -> all three (but not the one over a bright background); shot B: 1 of 3 -> none
    need = [True, True, False, True, False, False]
    never = [False, False, True, False, False, False]
    assert cx.per_shot(need, never, [[0, 1, 2], [3, 4, 5]]) == [True, True, False, False, False, False]
    assert cx.per_shot([True, False], [False, False], [[0, 1]]) == [True, True]   # half is enough


def test_backing_measures_the_picture_behind_the_line(tmp_path):
    import numpy as np
    from PIL import Image

    from newsreels import captions as cx
    (tmp_path / "media").mkdir()
    stripes = np.zeros((1920, 1080), np.uint8)
    stripes[:, ::6] = 230                                  # dark with bright clutter (a lit logo wall)
    Image.fromarray(stripes).save(tmp_path / "media" / "dark.png")
    Image.fromarray(np.full((1920, 1080), 250, np.uint8)).save(tmp_path / "media" / "bright.png")
    Image.fromarray(np.full((1920, 1080), 40, np.uint8)).save(tmp_path / "media" / "plain_dark.png")
    for name, want in (("dark", True), ("bright", False), ("plain_dark", False)):
        sh, media = _photo_shot(src=f"media/{name}.png")
        caps = [_cap("India cooperates with the US", 0.0, 2.0), _cap("on deportations", 2.0, 4.0)]
        cx.place(caps, [sh], media, _SEG, [], 30)
        assert cx.backing(caps, [sh], media, 30, tmp_path) == [want, want], (name, [c.get("bg") for c in caps])
    sh, media = _photo_shot(src="media/dark.png")
    caps = [_cap("India cooperates with the US")]
    cx.place(caps, [{**sh, "kind": "card", "src": None}], {}, _SEG, [], 30)
    assert cx.backing(caps, [{**sh, "kind": "card", "src": None}], {}, 30, tmp_path) == [False]


def test_clean_caption_chunks_never_wrap_past_two_lines():
    from newsreels import captions as cx
    long = _cap("The government said on Tuesday that the new rules for exporters would apply from January "
                "and cover every shipment sent to the United States", 0.0, 6.0)
    out = cx.split_long([long])
    assert len(out) > 1 and all(len(cx.caption_lines(cx.text_of(c))) <= 2 for c in out)
    assert [w["text"] for c in out for w in c["words"]] == [w["text"] for w in long["words"]]
    assert all(a["end"] == b["start"] for a, b in zip(out, out[1:]))


def test_timeline_places_clean_captions_and_keeps_the_stat_card_clear(tmp_path):
    from newsreels import captions as cx
    tl = timeline.build_timeline(_story(tmp_path))
    assert tl["captionStyle"] == "clean"
    for c in tl["captions"]:
        assert 330 <= c["top"] and c["top"] + cx.block_h(c["lines"]) <= 1540 + 1
    st = tl["segments"][0]["stat"]
    assert st["top"] == cx.stat_low("plain")                    # the face in m01 sits where the card goes
    assert not any(w.endswith("under the captions") for w in tl["warnings"])


def test_classic_caption_style_keeps_the_old_captions(tmp_path, monkeypatch):
    real_get = timeline.load_settings().get
    monkeypatch.setattr(timeline.load_settings(), "get",
                        lambda k, default=None: "classic" if k == "render.caption_style" else real_get(k, default))
    tl = timeline.build_timeline(_story(tmp_path))
    assert tl["captionStyle"] == "classic" and not any("top" in c for c in tl["captions"])
    assert tl["segments"][0]["stat"]["top"] == timeline.STAT_LOW
