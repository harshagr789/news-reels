from datetime import date

from newsreels import gates
from newsreels.qc import rights_items, screen_review

EV = date(2026, 11, 22)


def _m(kind="image", rel=None, cat=None, **kw):
    m = {"kind": kind, **kw}
    if rel or cat:
        m["check"] = {"relevance": rel or "related", "category": cat or "other", "problems": []}
    return m


SEGS = [{"role": "hook", "text": "India beat Thailand seven nil to reach the semifinal.", "facts": ["F1"]},
        {"role": "beat", "text": "Navneet Kaur scored twice in the second half.", "facts": ["F2"]},
        {"role": "beat", "text": "The win keeps India unbeaten in the group.", "facts": ["F1", "F3"]},
        {"role": "outro", "text": "They play Japan next on Friday.", "facts": ["F4"]}]


def _plan(*items, seg_of=None, total=30.0):
    """Equal-length shots over `total` seconds; segment k gets shots in order (seg_of: list of segment indexes)."""
    n = len(items)
    seg_of = seg_of or [min(3, i * 4 // n) for i in range(n)]
    return [{"seg": s, "media": m, "start": total * i / n, "end": total * (i + 1) / n}
            for i, (m, s) in enumerate(zip(items, seg_of))]


def _codes(found, level=None):
    return {c for c, lv, _ in found if level is None or lv == level}


def _rich_index():
    return {"c1": _m("clip", "exact", "action", shot="India attack the circle", origin="news", credit="Star Sports"),
            "c2": _m("clip", "exact", "action", shot="Navneet Kaur scores", origin="news", credit="Star Sports"),
            "c3": _m("clip", "exact", "crowd", shot="Players celebrate", origin="official", credit="Hockey India"),
            "p1": _m("image", "related", "person", shot="Navneet Kaur portrait", origin="news", credit="PTI"),
            "p2": _m("image", "exact", "action", shot="Deepika dribbles", origin="news", credit="HT"),
            "b1": _m("image", "generic", "building", shot="Stadium exterior", origin="web", credit="Wiki"),
            "l1": _m("image", "related", "logo", shot="Hockey India logo", origin="official", credit="HI")}


def test_a_varied_well_matched_plan_passes():
    info = _rich_index()
    plan = _plan("c1", "p2", "c3", "c2", "p1", "c1", "c3", "p2", seg_of=[0, 0, 0, 1, 1, 2, 2, 3])
    errs, warns = gates.split(gates.evaluate(plan, info, SEGS, {"entities": {"people": ["Navneet Kaur"]}},
                                             event=EV))
    assert errs == [], errs


def test_variety_share_and_static_share():
    info = _rich_index()
    # 3 items over 30 s while 7 are usable; one stills 50%; buildings/logos 40%
    plan = _plan("c1", "b1", "l1", "c1", "c1", "l1", "b1", "c1", "c1", "c1", seg_of=[0, 1, 1, 1, 2, 2, 2, 3, 3, 3])
    found = gates.evaluate(plan, info, SEGS, {}, event=EV)
    msgs = " | ".join(m for _, _, m in found)
    assert {"distinct", "share", "static"} <= _codes(found, "fix")
    assert "show at least 5 different ones" in msgs and "c1 is on screen for 18s of 30s" in msgs
    # guessed buildings (no checker label) only warn
    for k in ("b1", "l1"):
        info[k].pop("check")
    info["b1"]["shot"] = "Stadium exterior"
    info["l1"]["shot"] = "Hockey India logo"
    found = gates.evaluate(plan, info, SEGS, {}, event=EV)
    assert ("static", "warn") in {(c, lv) for c, lv, _ in found}
    # a short narration (tests, teasers) is not judged on composition
    assert not _codes(gates.evaluate(_plan("c1", "c1", total=9.0), info, SEGS[:1], {}, event=EV)) & {"distinct", "share"}


def test_opening_shot():
    info = _rich_index()
    found = gates.evaluate(_plan("l1", "c1", "p2", "c2", "p1", "c3"), info, SEGS, {}, event=EV)
    hook = [(lv, m) for c, lv, m in found if c == "hook"]
    assert hook and hook[0][0] == "fix" and "opens on l1 (a logo)" in hook[0][1] and "c1" in hook[0][1]
    # nothing better available: advice only
    only = {k: info[k] for k in ("l1", "b1")}
    found = gates.evaluate(_plan("l1", "b1"), only, SEGS[:1], {}, event=EV)
    assert [lv for c, lv, _ in found if c == "hook"] == ["warn"]
    # a dark clip (nothing lit) does not open the reel
    info["c1"]["luma"] = 12
    found = gates.evaluate(_plan("c1", "p2", "c2", "p1", "c3", "c1"), info, SEGS, {}, event=EV)
    assert any(c == "hook" and "a dark frame" in m for c, _, m in found)
    # markets: generic b-roll is the norm, not a weak opening
    mk = {"g1": _m("clip", "generic", "action", shot="Traders at screens"), "g2": _m("image", "generic", "crowd")}
    assert "hook" not in _codes(gates.evaluate(_plan("g1", "g2"), mk, SEGS[:1], {}, event=EV, markets=True))
    assert "hook" in _codes(gates.evaluate(_plan("g1", "g2"), mk, SEGS[:1], {}, event=EV))


def test_cards_people_and_clips():
    info = _rich_index()
    plan = _plan("c1", "card", "p2", "c3", "card", seg_of=[0, 1, 1, 2, 3])
    found = gates.evaluate(plan, info, SEGS, {"entities": {"people": ["Navneet Kaur"]}}, event=EV)
    lv = {(c, x) for c, x, _ in found}
    assert ("card", "fix") in lv            # a card mid-reel while pictures exist
    assert ("card", "warn") in lv           # the outro card is only advice
    person = [m for c, _, m in found if c == "person"]
    assert person and "names Navneet Kaur" in person[0] and "c2" in person[0] and "p1" in person[0]
    # all stills although an exact clip exists
    found = gates.evaluate(_plan("p2", "p1", "b1", "l1", "p2", seg_of=[0, 1, 1, 2, 3]), info, SEGS, {}, event=EV)
    assert ("clip", "fix") in {(c, x) for c, x, _ in found}


def test_names_are_matched_conservatively():
    assert gates.names("Navneet Kaur scored twice", "Navneet Kaur")
    assert gates.names("Then Kaur's second goal sealed it", "Navneet Kaur")
    assert not gates.names("Harmanpreet Kaur scored twice", "Navneet Kaur")
    assert gates.names("PM Modi flagged off the train", "Narendra Modi")
    assert gates.names("India's Deepika scored a hat-trick", "Deepika")
    assert not gates.names("The modest win", "Narendra Modi")


def test_stale_and_generic_footage_under_the_event_line():
    info = _rich_index()
    info["c1"].update(published="2026-01-10")                   # labelled exact, but uploaded months before
    info["u1"] = _m("clip", shot="Old match", days_after_event=-40)  # unlabelled old upload
    found = gates.evaluate(_plan("c1", "u1", "p2", "c2", "p1", "c3", seg_of=[0, 0, 1, 1, 2, 3]), info, SEGS, {},
                           event=EV)
    stale = {(m.split(":")[1].split()[0], lv) for c, lv, m in found if c == "stale"}
    assert ("c1", "defect") in stale and ("u1", "warn") in stale
    errs, warns = gates.split(found, qc=True)
    assert any("c1 was published" in e for e in errs)   # QC fails stale footage presented as the event
    # related file footage of a person may illustrate the line
    info["p1"]["published"] = "2025-01-01"
    assert not [m for c, _, m in gates.evaluate(_plan("p1", "c2"), info, SEGS[:1], {}, event=EV) if c == "stale"]
    # generic b-roll opening the reel while event footage exists
    found = gates.evaluate(_plan("b1", "c1", "c2", "p2", "c3", "p1"), info, SEGS, {}, event=EV)
    assert ("generic", "fix") in {(c, lv) for c, lv, _ in found}


def test_source_risk():
    info = _rich_index()
    # one news clip held for 9 s in one go
    plan = [{"seg": 0, "media": "c2", "start": 0, "end": 4.5}, {"seg": 0, "media": "c2", "start": 4.5, "end": 9},
            {"seg": 1, "media": "p2", "start": 9, "end": 12}, {"seg": 2, "media": "c3", "start": 12, "end": 20}]
    found = gates.evaluate(plan, info, SEGS, {}, event=EV, dur=20)
    assert any(c == "long_clip" and "c2" in m and "9.0s" in m for c, _, m in found)
    assert not any(c == "long_clip" and "c3" in m for c, _, m in found)   # official footage may run long
    # one outlet's footage over half the reel: blocking only when another source has footage too
    plan = _plan("c1", "c2", "c1", "c2", "c3", "p2")
    assert ("source_share", "fix") in {(c, lv) for c, lv, _ in gates.evaluate(plan, info, SEGS, {}, event=EV)}
    no_alt = {k: v for k, v in info.items() if k != "c3"}
    plan = _plan("c1", "c2", "c1", "c2", "p2", "p1")
    found = gates.evaluate(plan, no_alt, SEGS, {}, event=EV)
    assert ("source_share", "note") in {(c, lv) for c, lv, _ in found}
    # ... a note is for the human (QC) only: the director would trade the match footage for stills
    assert not [m for m in sum(gates.split(found), []) if "one outlet" in m]
    assert [w for w in gates.split(found, qc=True)[1] if "one outlet" in w]
    # highlights montage: 4+ match clips in a row the voice doesn't talk about
    many = {f"h{i}": _m("clip", "exact", "action", shot=f"Penalty corner routine {i}", origin="news",
                        credit=f"Ch{i}") for i in range(5)}
    found = gates.evaluate(_plan(*many, seg_of=[0, 0, 0, 0, 0]), many, SEGS, {}, event=EV)
    assert "montage" in _codes(found, "warn")


def test_split_levels():
    found = [("hook", "fix", "a"), ("stale", "defect", "b"), ("distinct", "fix", "c"), ("dark", "warn", "d")]
    assert gates.split(found) == (["a", "b", "c"], ["d"])
    assert gates.split(found, blocking={"hook"}) == (["a", "b"], ["c", "d"])
    assert gates.split(found, qc=True) == (["b"], ["a", "c", "d"])


def test_framing_checks():
    info = {"a": _m("image", px=[300, 200], box=[0, 0, 1, 1]), "b": _m("clip", px=[1920, 1080]),
            "c": _m("image", px=[1600, 2400])}
    tl = {"duration": 12, "narrationEnd": 11, "shots": [
        {"kind": "image", "media": "a", "src": "a.jpg", "start": 0, "end": 3, "fit": "contain", "px": [300, 200],
         "box": [0, 0, 1, 1], "view": [0, 470, 1080, 640], "zoom": [1, 1.05]},
        {"kind": "video", "media": "b", "src": "b.mp4", "start": 3, "end": 6, "fit": "stack",
         "panels": [{"cam": [0.3, 0.4], "zoom": 1.0}], "px": [1920, 1080], "box": [0, 0, 1, 1]},
        {"kind": "image", "media": "c", "src": "c.jpg", "start": 6, "end": 9, "fit": "cover", "cam": [[0.5, 0.5]] * 2,
         "zoom": [1, 1.1]},
        {"kind": "image", "media": "c", "src": "c.jpg", "start": 9, "end": 12, "fit": "cover", "px": [1600, 2400],
         "box": [0, 0, 1.2, 1], "zoom": [1, 1.1]}]}
    found, metrics = gates.framing(tl, info)
    defects = [m for c, lv, m in found if lv == "defect"]
    assert any("split screen without 2 panels" in m for m in defects)
    assert any("no source size" in m for m in defects)
    assert any("outside 0-1" in m for m in defects)
    assert any(c == "hook_boxed" for c, _, _ in found)
    assert any(c == "upscale" and "shot(s) 1 (a 3.4x)" in m for c, _, m in found)   # 300x200 in a 1080x640 box: 3.2x x 1.05
    assert any(c == "low_res" and lv == "warn" and "1 (a 300x200 is thumbnail-sized" in m for c, lv, m in found)
    assert metrics["boxed_share"] > 0 and metrics["low_res_s"] == 3.0


def test_cover_pick_prefers_the_event_and_faces():
    info = {"l": _m("image", "related", "logo"), "p": _m("image", "exact", "action", faces=[[0.4, 0.2, 0.1, 0.1]]),
            "v": _m("clip", "exact", "action", faces=[[0.5, 0.3, 0.1, 0.1]])}
    tl = {"shots": [{"kind": "image", "media": "l", "src": "l.jpg", "start": 0, "end": 2, "seg": 0, "fit": "cover"},
                    {"kind": "card", "media": "card", "src": None, "start": 2, "end": 4, "seg": 1},
                    {"kind": "image", "media": "p", "src": "p.jpg", "start": 4, "end": 6, "seg": 1, "fit": "cover"},
                    {"kind": "video", "media": "v", "src": "v.mp4", "start": 6, "end": 9, "seg": 2, "fit": "contain",
                     "trim": 1.0, "clipLen": 8}]}
    assert gates.cover_pick(tl, info) == {"shot": 2, "at": 0.0}
    tl["shots"][3]["fit"] = "cover"
    tl["shots"][3]["seg"] = 0
    pick = gates.cover_pick(tl, info)
    assert pick["shot"] == 3 and 0 < pick["at"] <= 0.8
    # a strong opening shot (the director's choice) beats an equally strong clip frame later on
    tl["shots"][0] = {**tl["shots"][2], "start": 0, "end": 2, "seg": 0}
    tl["shots"][3]["seg"] = 1
    assert gates.cover_pick(tl, info)["shot"] == 0


def test_hook_headline_must_say_the_news():
    assert gates.hook_text_problem("24 Nov 2026")
    assert gates.hook_text_problem("Launched 23 November")
    assert gates.hook_text_problem("On Friday, 22nd")
    assert not gates.hook_text_problem("India 7-0 Thailand")
    assert not gates.hook_text_problem("Ayodhya-Janakpur train from Nov 23")
    assert not gates.hook_text_problem("Three straight wins")


def test_reviewer_notes_on_outlet_logos_and_length_do_not_fail_a_reel():
    v = {"ok": False, "issues": [
        "Seconds 0-2: a JioHotstar broadcast watermark is visible at the upper right.",
        "Seconds 25-32: the reel continues beyond the requested 20-25 seconds, running approximately 33 seconds."],
         "suggestions": ["Use clean, appropriately licensed footage without a broadcaster watermark."]}
    out = screen_review(v, length_ok=True)
    assert out["ok"] is True and out["issues"] == [] and len(out["ignored"]) == 3
    # a real problem stays, and so does a logo that fights our headline or a stock watermark
    v["issues"] += ["Seconds 5-6: the picture becomes an indistinct grey blur.",
                    "Seconds 6-7: the Indian Express watermark sits behind the headline.",
                    "Second 9: a Getty Images watermark crosses the photo."]
    out = screen_review(v, length_ok=True)
    assert out["ok"] is False and len(out["issues"]) == 3
    # length complaints stand when QC found the reel out of range
    assert len(screen_review({"ok": False, "issues": [v["issues"][1]]}, length_ok=False)["issues"]) == 1


def test_rights_items_list_every_non_official_item_with_its_source():
    media = [{"id": "x01", "path": "a.mp4", "kind": "clip", "credit": "Star Sports", "origin": "news",
              "rights": "publisher", "source_url": "https://youtu.be/x?t=95", "start": 95, "end": 105},
             {"id": "m01", "path": "b.jpg", "kind": "image", "credit": "Hockey India", "origin": "official",
              "rights": "official"},
             {"id": "m02", "path": "c.jpg", "kind": "image", "credit": "Wiki", "origin": "web", "rights": "cc"},
             {"id": "x02", "path": "d.jpg", "kind": "image", "credit": "PTI", "origin": "wire", "rights": "publisher"}]
    rows = rights_items(media, {"a.mp4", "b.jpg", "c.jpg"})
    assert [r["id"] for r in rows] == ["x01", "m02"]
    assert rows[0]["line"] == "Star Sports [news, clip 95-105s] https://youtu.be/x?t=95"


def test_repeats_only_warn_and_point_at_unused_items():
    info = {"p1": _m("image", "exact", "person", shot="Navneet Kaur portrait"),
            "p2": _m("image", "exact", "action", shot="Deepika dribbles"),
            "p3": _m("image", "related", "crowd", shot="Fans in the stands"),
            "c1": _m("clip", "exact", "action", shot="India attack", duration=6)}
    plan = _plan("p1", "p2", "p1", "c1", "c1", "c1", seg_of=[0, 1, 2, 3, 3, 3])
    found = gates.evaluate(plan, info, SEGS, event=EV)
    reps = [msg for c, lv, msg in found if c == "repeat"]
    assert any("p1 is shown 2 times" in r and "p3" in r for r in reps)        # names the unused photo
    assert any("c1 is a 6s clip" in r for r in reps)                          # 15 s of a 6 s clip replays
    errs, warns = gates.split(found)
    assert not [e for e in errs if "shown 2 times" in e or "plays twice" in e]  # never an error: no loops
    assert any("shown 2 times" in w for w in warns)
