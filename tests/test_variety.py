"""More different pictures per reel: clips counted by camera scene, archive footage kept as file footage,
Wikimedia Commons photos, and maps/stats/cards covering thin media."""
from newsreels import footage, gates, media_check, timeline, video


def test_a_single_scene_clip_planned_twice_is_flagged_and_short_media_asks_for_a_card():
    info = {"c1": {"kind": "clip", "duration": 8, "shot": "Launch"},
            "c2": {"kind": "clip", "duration": 8, "shot": "Crowd", "cuts": [4.0]},
            "p1": {"kind": "image", "shot": "Stage"}}
    plan = [{"seg": 0, "media": "c1", "start": 0, "end": 3}, {"seg": 0, "media": "p1", "start": 3, "end": 6},
            {"seg": 1, "media": "c1", "start": 6, "end": 9}, {"seg": 1, "media": "c2", "start": 9, "end": 12},
            {"seg": 1, "media": "p1", "start": 12, "end": 14}, {"seg": 1, "media": "c2", "start": 14, "end": 16}]
    found = [m for _, _, m in gates.evaluate(plan, info, [{"role": "hook"}, {"role": "beat"}])]
    assert any("c1 has 1 camera scene(s) but comes back 2 times" in m for m in found)
    assert not any(m.startswith("c2 has") for m in found)             # two scenes: coming back once is new footage
    assert video._media_short(info, 30.0) == "4 different shots for ~11"
    assert video._media_short({f"p{i}": {"kind": "image"} for i in range(12)}, 30.0) == ""


def test_stale_archive_footage_stays_as_file_footage_but_never_under_the_hook():
    lab = {"relevance": "related", "category": "action", "problems": ["stale"]}
    assert media_check.verdict(lab) is None                          # kept (media.stale_blocks: false)
    assert media_check.verdict({**lab, "problems": ["other_event"]})  # other blocking problems still block
    info = {"f1": {"kind": "clip", "duration": 8, "file_only": True, "check": lab},
            "e1": {"kind": "clip", "duration": 8, "check": {"relevance": "exact", "category": "action"}}}
    plan = [{"seg": 0, "media": "e1", "start": 0, "end": 3}, {"seg": 0, "media": "f1", "start": 3, "end": 6},
            {"seg": 1, "media": "f1", "start": 6, "end": 9}]
    found = gates.evaluate(plan, info, [{"role": "hook", "facts": ["F1"]}, {"role": "beat", "facts": ["F2"]}])
    file_notes = [m for code, lvl, m in found if code == "file"]
    assert len(file_notes) == 1 and "segment 1" in file_notes[0]   # the hook only; context lines are fine
    assert not gates.event_fit(info["f1"], None)


def test_file_footage_under_an_event_line_gets_a_file_tag_once():
    shots = [{"kind": "video", "media": "f1", "seg": 0, "start": 0.0, "end": 3.0},
             {"kind": "video", "media": "f1", "seg": 0, "start": 3.0, "end": 5.0},
             {"kind": "image", "media": "p1", "seg": 1, "start": 5.0, "end": 8.0},
             {"kind": "video", "media": "f1", "seg": 1, "start": 8.0, "end": 11.0}]
    media = {"f1": {"kind": "clip", "file_only": True}, "p1": {"kind": "image", "published": "2020-01-01"}}
    script = {"segments": [{"role": "hook", "facts": ["F1"]}, {"role": "outro", "facts": ["F2"]}]}
    from datetime import date
    timeline._file_tags(shots, script, media, date(2026, 11, 20))
    tag = shots[0]["label"]
    assert tag["kind"] == "tag" and tag["title"] == "File footage" and tag["until"] == 4.9   # the whole run
    assert "label" not in shots[2] and "label" not in shots[3]       # context line; already tagged once


def test_commons_search_keeps_big_free_photos_with_author_and_licence():
    def page(i, w, h, mime="image/jpeg", lic="CC BY-SA 4.0"):
        return {"index": i, "title": f"File:P{i}.jpg", "imageinfo": [{
            "url": f"https://upload.wikimedia.org/p{i}.jpg?utm_source=x", "descriptionurl": f"https://c/File:P{i}",
            "width": w, "height": h, "mime": mime, "thumburl": f"https://thumb/p{i}.jpg",
            "extmetadata": {"Artist": {"value": "<a href='u'>Jane &amp; Co</a>"}, "LicenseShortName": {"value": lic},
                            "ImageDescription": {"value": "<b>Rail Bhavan</b>"}}}]}
    data = {"query": {"pages": {"1": page(1, 3000, 2000), "2": page(2, 800, 600), "3": page(3, 3000, 2000, "image/svg+xml"),
                                "4": page(4, 2400, 1600, lic="CC BY-NC 2.0"), "5": page(5, 2000, 1500, lic="GODL-India")}}}
    res = footage.commons_search(None, "Rail Bhavan", get=lambda url: data)
    assert [r["title"] for r in res["results"]] == ["P1.jpg", "P5.jpg"]    # too small, SVG, non-commercial dropped
    r = res["results"][0]
    assert r["url"] == "https://upload.wikimedia.org/p1.jpg" and r["credit"] == "Jane & Co / Wikimedia Commons (CC BY-SA 4.0)"
    assert r["description"] == "Rail Bhavan" and footage.RIGHTS["commons"] == "cc"


def test_wikimedia_gets_a_named_user_agent_and_a_polite_retry(monkeypatch):
    import requests
    calls = []

    class R:
        def __init__(self, code):
            self.status_code, self.headers, self.text = code, {"Retry-After": "0"}, "ok"

        def raise_for_status(self):
            if self.status_code >= 400:
                raise requests.HTTPError(str(self.status_code))

    codes = iter([429, 200])
    monkeypatch.setattr(requests, "get", lambda url, headers, cookies, timeout: calls.append(headers) or R(next(codes)))
    monkeypatch.setattr(footage.time, "sleep", lambda s: None)
    assert footage._get("https://upload.wikimedia.org/a.jpg") == "ok"
    assert len(calls) == 2 and calls[0]["User-Agent"].startswith("newsreels/")
    codes = iter([200])
    footage._get("https://example.com/a.jpg")
    assert calls[-1]["User-Agent"].startswith("Mozilla/")
