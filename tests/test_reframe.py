import numpy as np

from newsreels import reframe, timeline
from newsreels.media_analysis import analyze_image


def _inside_all(m, shot, steps=11):
    """Every subject face fully inside the picture at every moment of the shot's move (renderer geometry)."""
    for k in range(steps):
        p = k / (steps - 1)
        z = shot["zoom"][0] + (shot["zoom"][1] - shot["zoom"][0]) * p
        (a, b) = shot["cam"]
        cam = [a[0] + (b[0] - a[0]) * p, a[1] + (b[1] - a[1]) * p]
        r = reframe.view_rect(shot["px"], shot["box"], cam, z)
        for (x, y, w, h) in m["faces"]:
            if reframe.inside(r, [x, y, x + w, y + h]) < 0.999:
                return False
    return True


# ------------------------------------------------------------------ subject choice
def test_two_distant_faces_are_never_averaged():
    left, right = [0.1, 0.2, 0.08, 0.15], [0.8, 0.22, 0.08, 0.15]
    pick = reframe.choose_faces([left, right], win_w=0.316)
    assert pick["layout"] == "stack"                      # one panel each, not a crop of the gap between them
    assert [round(p[0], 2) for p in pick["panels"]] == [0.14, 0.84]
    small = [[0.1, 0.2, 0.04, 0.07], [0.5, 0.2, 0.04, 0.07], [0.85, 0.2, 0.04, 0.07]]
    assert reframe.choose_faces(small, win_w=0.316)["layout"] == "contain"   # a group: show everyone


def test_main_face_wins_over_background_faces_and_close_faces_are_framed_together():
    main, extra = [0.6, 0.2, 0.1, 0.2], [0.05, 0.3, 0.03, 0.05]
    pick = reframe.choose_faces([extra, main], win_w=0.316)
    assert pick["layout"] == "cover" and pick["faces"] == [main]
    a, b = [0.4, 0.2, 0.06, 0.12], [0.5, 0.22, 0.06, 0.12]
    pick = reframe.choose_faces([a, b], win_w=0.316)
    assert pick["layout"] == "cover" and pick["subject"][0] < 0.4 and pick["subject"][2] > 0.56


# ------------------------------------------------------------------ photos: faces stay in frame through the move
def test_photo_moves_keep_the_chosen_faces_inside_for_the_whole_shot():
    faces = [[0.62, 0.12, 0.08, 0.16], [0.74, 0.14, 0.08, 0.16]]
    m = {"kind": "image", "path": "a.jpg", "px": [3000, 2000], "aspect": 1.5, "box": [0, 0, 1, 1], "faces": faces,
         "subject": reframe.union(reframe.pad_face(f) for f in faces), "focus": [0.7, 0.2], "layout": "cover"}
    for v in range(3):
        shot = timeline._variant(m, v, 0, 2.5, 3)
        assert shot["fit"] == "cover" and _inside_all(m, shot), shot
    pan = timeline._variant(m, 2, 0, 2.5, 3)
    assert pan["style"] == "pan" and pan["cam"][0] != pan["cam"][1]   # it still moves


def test_photo_layouts_from_analysis_reach_the_timeline():
    base = {"kind": "image", "path": "a.jpg", "px": [2400, 1600], "aspect": 1.5, "box": [0, 0, 1, 1],
            "faces": [[0.1, 0.2, 0.08, 0.18], [0.8, 0.2, 0.08, 0.18]]}
    st = timeline._variant({**base, "layout": "stack", "panels": [[0.14, 0.29, 0.18], [0.84, 0.29, 0.18]]}, 0, 0, 2, 1)
    assert st["fit"] == "stack" and len(st["panels"]) == 2
    for p, face_x in zip(st["panels"], (0.14, 0.84)):
        r = reframe.view_rect(base["px"], base["box"], p["cam"], p["zoom"], 1080, 960)
        assert r[0] < face_x < r[2] and reframe.cover_scale(base["px"], base["box"], 1080, 960) * p["zoom"] <= 2.5 + 1e-6
    group = timeline._variant({**base, "layout": "contain"}, 0, 0, 2, 1)
    assert group["fit"] == "contain" and group["view"][2] == 1080          # full width, not a small box


# ------------------------------------------------------------------ product on white
def _product(w=1200, h=900):
    """A rendered/photographed object on a white studio background: shading and reflections in every channel."""
    img = np.full((h, w, 3), 255, np.uint8)
    yy, xx = np.mgrid[0:h, 0:w]
    blob = ((xx - w * 0.5) / (w * 0.18)) ** 2 + ((yy - h * 0.55) / (h * 0.3)) ** 2 <= 1
    chans = (40 + 160 * xx / w, 40 + 160 * yy / h, 120 + 80 * np.sin(xx / 23.0) * np.cos(yy / 31.0))
    for c, v in enumerate(chans):
        img[..., c][blob] = np.clip(v, 0, 255).astype(np.uint8)[blob]
    return img


def _chart(w=1200, h=900):
    import cv2
    img = np.full((h, w, 3), 255, np.uint8)
    for i in range(12):
        cv2.line(img, (100 + i * 80, 800), (140 + i * 80, 300 + (i * 37) % 400), (30, 30, 200), 3)
        cv2.putText(img, f"{i * 7}%", (90 + i * 80, 850), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 0), 1)
    cv2.line(img, (80, 820), (1120, 820), (0, 0, 0), 2)
    return img


def test_product_on_white_is_a_photo_shown_large_and_a_chart_stays_a_graphic(tmp_path):
    a = analyze_image(tmp_path / "x.jpg", "", img=_product())
    assert a["product"] and not a["graphic"]
    assert a["box"][2] - a["box"][0] < 0.5 and a["bg"] == "#ffffff"         # flat border trimmed
    shot = timeline._variant({"kind": "image", "path": "x.jpg", **a}, 0, 0, 2.0, 1)
    assert shot["fit"] == "contain" and shot["bg"] == "#ffffff" and shot["view"][3] >= 1000  # big, on white
    c = analyze_image(tmp_path / "c.jpg", "", img=_chart())
    assert c["graphic"] and not c["product"]


# ------------------------------------------------------------------ clips: letterbox, bands, track, layouts
def test_letterbox_bars_are_outside_the_box():
    rng = np.random.default_rng(1)
    fr = rng.integers(40, 220, (6, 90, 160)).astype(np.uint8)
    fr[:, :12] = 0
    fr[:, -12:] = 0
    box = reframe.letterbox(fr)
    assert abs(box[1] - 12 / 90) < 0.02 and abs(box[3] - 78 / 90) < 0.02 and box[0] == 0 and box[2] == 1


def test_a_persistent_ticker_band_is_cropped_off():
    import cv2
    rng = np.random.default_rng(2)
    fr = np.stack([cv2.resize(rng.integers(40, 220, (9, 16)).astype(np.uint8), (320, 180))
                   for _ in range(8)])                            # a changing picture
    fr[:, 155:] = 20                                               # a dark ticker strip ...
    fr[:, 160:170, ::7] = 230                                      # ... with changing text in it
    for i in range(8):
        fr[i, 160:170] = np.roll(fr[i, 160:170], i * 5, axis=1)
    top, bottom = reframe.text_bands(fr, [0, 0, 1, 1])
    assert top == 0 and 0.8 < bottom < 155 / 180 + 0.01


def _samples(n, faces_at):
    return [[list(f) + [None] for f in faces_at(i)] for i in range(n)]


def test_track_follows_the_subject_steadily_and_jumps_only_at_a_cut():
    rng = np.random.default_rng(3)
    s = _samples(40, lambda i: [[(0.15 if i < 20 else 0.7) + rng.normal(0, 0.004), 0.2, 0.06, 0.12]])
    plan = reframe.plan_clip(s, {20}, 4.0, 10.0, (1920, 1080), [0, 0, 1, 1])
    tr = plan["track"]
    before = [k[1] for k in tr if k[0] < 4.99]
    after = [k[1] for k in tr if k[0] >= 5.0]
    assert max(before) - min(before) < 0.01                      # jitter doesn't move the camera
    assert all(abs(x - 0.18) < 0.03 for x in before) and all(abs(x - 0.73) < 0.03 for x in after)
    jump = [k for k in tr if 4.99 <= k[0] <= 5.0]
    assert len(jump) == 2 and abs(jump[0][1] - jump[1][1]) > 0.4   # a cut, not a slow pan across the room
    assert plan["layouts"] == [[0.0, 10.0, "cover"]]


def test_two_shots_get_stacked_and_groups_shown_whole():
    two = _samples(24, lambda i: [[0.1, 0.2, 0.08, 0.16], [0.8, 0.2, 0.08, 0.16]])
    plan = reframe.plan_clip(two, set(), 4.0, 6.0, (1920, 1080), [0, 0, 1, 1])
    assert plan["layouts"][0][2] == "stack" and len(plan["layouts"][0][3]) == 2
    three = _samples(24, lambda i: [[0.05, 0.2, 0.05, 0.08], [0.45, 0.2, 0.05, 0.08], [0.85, 0.2, 0.05, 0.08]])
    lay3 = reframe.plan_clip(three, set(), 4.0, 6.0, (1920, 1080), [0, 0, 1, 1])["layouts"][0]
    assert lay3[2] == "contain" and lay3[3][1] < 0.15 and lay3[3][3] < 0.7     # just the people, so bigger
    shot = timeline._variant({"kind": "clip", "path": "c.mp4", "duration": 6, "px": [1920, 1080], "aspect": 16 / 9,
                              "layouts": [lay3], "track": [[0, 0.5, 0.5]]}, 0, 0, 2.0, 1)
    assert shot["fit"] == "contain" and shot["box"] == lay3[3]


def test_a_reflection_is_not_a_second_person():
    import cv2
    rng = np.random.default_rng(4)
    face = cv2.resize(rng.integers(0, 255, (6, 6)).astype(np.uint8), (40, 40))
    other = cv2.resize(rng.integers(0, 255, (6, 6)).astype(np.uint8), (40, 40))
    grays = np.full((4, 180, 320), 120, np.uint8)
    for g in grays:
        g[40:80, 40:80] = face
        g[40:80, 220:260] = cv2.GaussianBlur(face[:, ::-1], (5, 5), 0)     # the mirrored, softer copy
    fa, fb = [40 / 320, 40 / 180, 40 / 320, 40 / 180, None], [220 / 320, 40 / 180, 40 / 320, 40 / 180, None]
    out = reframe.drop_reflections(grays, [[fa, fb]] * 4, set())
    assert all(s == [fa] for s in out)
    for g in grays:
        g[40:80, 220:260] = other
    assert reframe.drop_reflections(grays, [[fa, fb]] * 4, set()) == [[fa, fb]] * 4


def test_faceless_window_commits_to_one_subject_instead_of_the_gap():
    left, right = np.zeros(160), np.zeros(160)
    left[20:45] = 1.0       # a car on the left
    right[115:140] = 1.0    # another on the right; frame by frame either one looks a little stronger
    cols = [left * 1.2 + right * 0.8 if i % 2 else left * 0.8 + right * 1.2 for i in range(12)]
    assert reframe.best_window(cols[0], 0.316)[0] != reframe.best_window(cols[1], 0.316)[0]
    path = reframe.steady_path(cols, 0.316, 4.0)
    assert all(abs(x - path[0]) < 1e-6 for x in path)            # no hopping
    assert path[0] < 0.35 or path[0] > 0.65                       # on a car, not between them


def test_timeline_passes_the_played_part_of_the_track_and_the_shot_layout():
    clip = {"kind": "clip", "path": "b.mp4", "duration": 10, "aspect": 16 / 9, "px": [1920, 1080],
            "box": [0, 0, 1, 0.9], "focus": [0.5, 0.5],
            "track": [[0.0, 0.2, 0.5], [4.999, 0.2, 0.5], [5.0, 0.7, 0.5], [10.0, 0.7, 0.5]],
            "layouts": [[0.0, 5.0, "cover"], [5.0, 10.0, "stack", [[0.3, 0.3, 0.2], [0.7, 0.3, 0.2]]]],
            "subj": [[t / 2, 0.17, 0.3, 0.06, 0.12] for t in range(10)]}
    first = timeline._variant(clip, 0, 0, 2.0, 2)
    assert first["fit"] == "cover" and first["trim"] == 0 and first["box"] == [0, 0, 1, 0.9]
    assert first["track"][0] == [0.0, 0.2, 0.5] and first["track"][-1][0] == 2.0
    second = timeline._variant(clip, 1, 0, 2.0, 2)
    assert second["trim"] == 5.0 and second["fit"] == "stack" and len(second["panels"]) == 2
    punch = timeline._variant(clip, 1, 0, 2.0, 4)   # punch-in on a tracked clip: the subject stays in
    assert punch["fit"] == "cover" and max(punch["zoom"]) <= reframe.track_zoom(clip, clip["track"], 2.5, 4.5,
                                                                                  clip["box"]) + 1e-6


# ------------------------------------------------------------------ review fixes
def test_saliency_columns_stay_where_the_object_is_inside_a_box():
    import cv2
    rng = np.random.default_rng(5)
    grays = np.full((6, 90, 160), 90, np.uint8)
    for g in grays:
        g[30:60, 64:80] = cv2.resize(rng.integers(0, 255, (6, 4)).astype(np.uint8), (16, 30))  # object at 0.40-0.50
    cols, _ = reframe.saliency(grays, set(), [0.25, 0.0, 0.75, 1.0])
    peak = (int(np.argmax(cols[0])) + 0.5) / 160
    assert 0.38 < peak < 0.52 and cols[0][:40].sum() == 0 and cols[0][120:].sum() == 0


def test_rotated_phone_clips_are_probed_portrait(monkeypatch):
    import json
    import subprocess

    def fake(entry):
        class R:
            stdout = json.dumps({"streams": [entry], "format": {"duration": "4.0"}})
        return lambda *a, **k: R()
    monkeypatch.setattr(subprocess, "run", fake({"width": 1920, "height": 1080,
                                                 "side_data_list": [{"rotation": -90}]}))
    assert reframe.probe("x.mp4") == (1080, 1920, 4.0)
    monkeypatch.setattr(subprocess, "run", fake({"width": 1920, "height": 1080, "tags": {"rotate": "270"}}))
    assert reframe.probe("x.mp4")[:2] == (1080, 1920)
    monkeypatch.setattr(subprocess, "run", fake({"width": 1920, "height": 1080,
                                                 "side_data_list": [{"rotation": 180}]}))
    assert reframe.probe("x.mp4")[:2] == (1920, 1080)


def test_simplified_track_stays_within_tolerance_of_every_key_and_keeps_jumps():
    keys = [[i / 4, round(0.3 + 0.2 * (i / 40) ** 2, 4), 0.5] for i in range(41)]
    keys += [[10.0 - 0.001 + 0.001, 0.3, 0.5]]
    keys[-2:] = [[9.999, keys[-2][1], 0.5], [10.0, 0.8, 0.5]]   # a jump at a cut
    out = reframe.simplify(keys, 0.004)
    assert len(out) < len(keys) and [9.999, keys[-2][1], 0.5] in out and out[-1] == [10.0, 0.8, 0.5]
    for k in keys[:-1]:
        x, _ = reframe.track_at(out, k[0])
        assert abs(x - k[1]) <= 0.004 + 1e-9
