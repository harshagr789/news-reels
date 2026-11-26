import os
import re
from datetime import datetime, timezone
from pathlib import Path

import cv2
import numpy as np
import pytest

from newsreels import footage, media, media_check
from newsreels.state import Story
from newsreels.util import read_json, write_json

NOW = datetime(2026, 11, 24, 12, 0, tzinfo=timezone.utc)


def _story(tmp_path, theme="politics", dossier=None) -> Story:
    d = tmp_path / "run" / "stories" / "01_x"
    d.mkdir(parents=True)
    write_json(d / "story.json", {"title": "x", "theme": theme})
    write_json(tmp_path / "run" / "run.json", {"created": "2026-11-24T07:00:00+00:00"})
    write_json(d / "dossier.json", dossier or {"headline": "Modi flags off train", "event_date": "2026-11-23"})
    return Story(d)


def _vr(vid, title, channel, handle, published, length="3:54", views="27,918 views", verified=True):
    return {"videoRenderer": {
        "videoId": vid, "title": {"runs": [{"text": title}]},
        "ownerText": {"runs": [{"text": channel, "navigationEndpoint": {"browseEndpoint": {
            "canonicalBaseUrl": f"/{handle}"}}}]},
        "lengthText": {"simpleText": length}, "publishedTimeText": {"simpleText": published},
        "viewCountText": {"simpleText": views},
        "ownerBadges": [{"metadataBadgeRenderer": {"style": "BADGE_STYLE_TYPE_VERIFIED"}}] if verified else []}}


def _page(*items):
    return {"contents": {"twoColumnSearchResultsRenderer": {"primaryContents": {"sectionListRenderer": {
        "contents": [{"itemSectionRenderer": {"contents": list(items)}}]}}}}}


def test_relative_upload_ages():
    assert footage.parse_age("3 hours ago") == pytest.approx(0.125)
    assert footage.parse_age("Streamed 10h ago") == pytest.approx(10 / 24)
    assert footage.parse_age("1d ago") == 1
    assert footage.parse_age("2 weeks ago") == 14
    assert footage.parse_age("1mo ago") == 30
    assert footage.parse_age("5m ago") == pytest.approx(5 / 1440)
    assert footage.parse_age("3 years ago") == 3 * 365
    assert footage.parse_age("") is None


def test_search_results_parse_both_layouts_and_shorts():
    lockup = {"lockupViewModel": {
        "contentId": "QTd4k4pMb58", "contentType": "LOCKUP_CONTENT_TYPE_VIDEO",
        "contentImage": {"thumbnailViewModel": {"overlays": [{"thumbnailBottomOverlayViewModel": {"badges": [
            {"thumbnailBadgeViewModel": {"text": "1:03"}}]}}]}},
        "metadata": {"lockupMetadataViewModel": {
            "title": {"content": "Modi, Balendra Shah Flag Off Saryu-Kamala Express"},
            "metadata": {"contentMetadataViewModel": {"metadataRows": [
                {"metadataParts": [{"text": {"content": "NDTV", "commandRuns": [{"onTap": {"innertubeCommand": {
                    "browseEndpoint": {"canonicalBaseUrl": "/@NDTV"}}}}]}}]},
                {"metadataParts": [{"text": {"content": "12K views"}}, {"text": {"content": "1 day ago"}}]}]}}}}}}
    short = {"shortsLockupViewModel": {"onTap": {"innertubeCommand": {"reelWatchEndpoint": {"videoId": "DHmgHjia10Q"}}},
                                       "overlayMetadata": {"primaryText": {"content": "Inside the train"},
                                                           "secondaryText": {"content": "13K views"}}}}
    rows = footage.parse_results(_page(_vr("PRlqR3SjpoY", "Train reaches Janakpur", "ANI News", "@ANINewsIndia",
                                           "Streamed 10h ago"), lockup, short))
    by = {r["id"]: r for r in rows}
    assert by["PRlqR3SjpoY"]["handle"] == "@ANINewsIndia" and by["PRlqR3SjpoY"]["duration_s"] == 234
    assert by["PRlqR3SjpoY"]["live"] and by["PRlqR3SjpoY"]["verified"]
    assert by["QTd4k4pMb58"]["channel"] == "NDTV" and by["QTd4k4pMb58"]["duration_s"] == 63
    assert by["QTd4k4pMb58"]["views"] == 12000 and by["QTd4k4pMb58"]["age_days"] == 1
    assert by["DHmgHjia10Q"]["short"] and by["DHmgHjia10Q"]["url"].endswith("/shorts/DHmgHjia10Q")


def test_search_drops_blocked_channels_flags_stale_and_dates_against_the_event(tmp_path):
    st = _story(tmp_path)
    page = _page(_vr("a" * 11, "Flag-off", "ANI News", "@ANINewsIndia", "1 day ago"),
                 _vr("b" * 11, "Old train video", "Some Traveller", "@trav", "1 year ago"),
                 _vr("c" * 11, "Flag-off", "DD News", "@DDNewsLive", "1 day ago"),
                 _vr("d" * 11, "Train highlights", "Cricket Highlights Today", "@cht", "2 hours ago"),
                 _vr("e" * 11, "Janakpur", "Tiny Channel", "@tiny", "3 hours ago", views="12 views", verified=False))
    res = footage.youtube_search(st, "Saryu Kamala Express", fetch=lambda url: page, now=NOW)
    ids = [r["id"] for r in res["results"]]
    assert ids[-1] == "b" * 11 and len(ids) == 3  # stale goes last; DD News and the re-uploader are dropped
    assert {d["channel"] for d in res["blocked_dropped"]} == {"DD News", "Cricket Highlights Today"}
    ani = res["results"][0]
    assert ani["source"] == "wire" and ani["days_after_event"] == 0 and ani["flags"] == []
    old = res["results"][-1]
    assert old["flags"][0].startswith("STALE") and old["source"] == "unlisted"
    assert any("few views" in f for f in res["results"][1]["flags"])
    assert res["event_date"] == "2026-11-23"


def test_search_urls_sort_by_upload_date_or_search_inside_a_channel():
    assert footage.search_url("gold price", sort="date").endswith("search_query=gold+price&sp=CAI%253D&hl=en")
    assert footage.search_url("Janakpur", channel="ANINewsIndia") == \
        "https://www.youtube.com/@ANINewsIndia/search?query=Janakpur&hl=en"


def test_overlay_credit_parameters_are_stripped_from_photo_urls():
    u = "https://www.91mobiles.com/hub/wp-content/uploads/edge.jpg?tr=w-1200,l-text,i-Image%20source,l-end"
    assert footage.strip_overlay_params(u) == "https://www.91mobiles.com/hub/wp-content/uploads/edge.jpg"
    assert footage.strip_overlay_params("https://ik.imagekit.io/x/tr:w-800,l-text,i-Credit,l-end/a.jpg") == \
        "https://ik.imagekit.io/x/a.jpg"
    assert footage.strip_overlay_params("https://cdn.example.com/a.jpg?w=800") == "https://cdn.example.com/a.jpg?w=800"


def test_page_media_finds_embedded_video_posts_files_and_credited_photos():
    html = """<html><head><meta property="og:image" content="https://img.site.com/lead.jpg"></head><body><article>
      <iframe src="https://www.youtube.com/embed/PRlqR3SjpoY?rel=0"></iframe>
      <blockquote class="twitter-tweet"><a href="https://twitter.com/alecqfong/status/2124938191761555517">post</a>
      </blockquote>
      <video src="/original_videos/AIM_Credit_Card.mp4"></video>
      <figure><img data-src="https://img.site.com/flagoff.jpg" alt="Modi"><figcaption>PM Modi flags off the train
        in Ayodhya. (PTI Photo)</figcaption></figure>
      <figure><img src="https://img.site.com/old.jpg"><figcaption>Representative image (File)</figcaption></figure>
    </article></body></html>"""
    res = footage.parse_page(html, "https://blog.google/products/x/")
    assert res["youtube"] == ["https://www.youtube.com/watch?v=PRlqR3SjpoY"]
    assert res["x_posts"] == ["https://x.com/alecqfong/status/2124938191761555517"]
    assert res["video_files"] == ["https://blog.google/original_videos/AIM_Credit_Card.mp4"]
    photos = {p["url"].rsplit("/", 1)[1]: p for p in res["photos"]}
    assert photos["flagoff.jpg"]["credit"] == "PTI Photo" and not photos["flagoff.jpg"]["file_or_representative"]
    assert photos["old.jpg"]["file_or_representative"] and "lead.jpg" in photos


def test_credit_lines():
    assert footage.credit_from("Image Credit: Bloomberg") == "Bloomberg"
    assert footage.credit_from("Players celebrate. (AP Photo/Rafiq Maqbool)") == "AP Photo/Rafiq Maqbool"
    assert footage.credit_from("REUTERS/Adnan Abidi") == "REUTERS/Adnan Abidi"
    assert footage.credit_from("Photo: X/@getpeid") == "X/@getpeid"


def _jpg(path, seed=0, size=(1200, 800), logo=False):
    rng = np.random.default_rng(seed)
    img = cv2.resize(rng.integers(0, 255, (12, 18, 3), dtype=np.uint8), size, interpolation=cv2.INTER_CUBIC)
    if logo:
        cv2.rectangle(img, (size[0] - 150, 10), (size[0] - 10, 80), (255, 255, 255), -1)
    path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(path), img)
    return path


def _clip(path, seed=0, logo=False, frames=50):
    rng = np.random.default_rng(seed)
    base = rng.integers(0, 255, (9, 16, 3), dtype=np.uint8)
    path.parent.mkdir(parents=True, exist_ok=True)
    w = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), 10, (320, 180))
    for i in range(frames):
        fr = cv2.resize(np.roll(base, i // 10, axis=1), (320, 180), interpolation=cv2.INTER_CUBIC)
        if logo:
            cv2.putText(fr, "ANI", (260, 25), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
            cv2.rectangle(fr, (0, 160), (320, 180), (0, 0, 200), -1)  # a ticker along the bottom
        w.write(fr)
    w.release()
    return path


def _extra(st, *items):
    write_json(st.p("media", "extra", "extra.json"), {"items": list(items), "pages": {}})


def _x(xid, kind, path, **kw):
    return {"id": xid, "kind": kind, "path": path, "shot": kw.pop("shot", "flag-off"), "why": kw.pop("why", ""),
            "credit": kw.pop("credit", "ANI News"), "rights": kw.pop("rights", "publisher"),
            "origin": kw.pop("origin", "wire"), "channel": kw.pop("channel", "ANI News"), "duration": 5.0,
            "width": 320, "height": 180, **kw}


def _nm_folder(st, kept=(), clips=()):
    f = st.p("media", "2026-11-23_x")
    (f / "_work").mkdir(parents=True, exist_ok=True)
    st.p("media", ".current").write_text(str(f), encoding="utf-8")
    cands = {}
    for i, k in enumerate(kept):
        _jpg(f / k["path"], seed=100 + i)  # deterministic and distinct (str hashes change per process)
        cands[k["id"]] = {"credit": "pmindia.gov.in", "rights": "official", "w": 1200, "h": 800,
                          "title": k.get("title", "")}
    for c in clips:
        _clip(f / c["path"], seed=99)
    write_json(f / "_work" / "state.json", {"kept": list(kept), "cands": cands, "clips": list(clips), "videos": {}})
    write_json(f / "manifest.json", {})
    return f


def test_extras_merge_after_nm_items_with_stable_ids_and_source_fields(tmp_path):
    st = _story(tmp_path)
    _nm_folder(st, kept=[{"id": "c1", "shot": "Modi portrait", "why": "", "path": "images/01.jpg"}],
               clips=[{"video": "v1", "path": "clips/01_ani.mp4", "start": 3, "end": 8, "shot": "flag-off",
                       "why": "x", "channel": "ANINewsIndia", "rights": "official", "source_url": ""}])
    _clip(st.p("media", "extra", "clips", "x01.mp4"), seed=1)
    _jpg(st.p("media", "extra", "images", "x03.jpg"), seed=3)
    _extra(st, _x("x01", "clip", "media/extra/clips/x01.mp4", published="2026-11-23T10:00+00:00"),
           _x("x02", "clip", "media/extra/clips/gone.mp4", removed=True),
           _x("x03", "image", "media/extra/images/x03.jpg", credit="PTI", origin="wire", generic=True))
    idx = media.media_index(st)
    assert [m["id"] for m in idx] == ["m01", "m02", "x01", "x03"]
    m01, m02, x01, x03 = idx
    assert m01["origin"] == "official" and m01["rights"] == "official"
    assert (m02["origin"], m02["rights"]) == ("wire", "publisher")  # an ANI clip saved through `nm clip`
    assert x01["published"].startswith("2026-11-23") and x01["kind"] == "clip" and x01["origin"] == "wire"
    assert x03["generic"] and x03["credit"] == "PTI"
    assert read_json(st.p("media_index.json"))[2]["id"] == "x01"


def test_checker_labels_block_wrong_items_and_keep_their_ids(tmp_path):
    st = _story(tmp_path)
    _nm_folder(st)
    for i in (1, 2, 3):
        _jpg(st.p("media", "extra", "images", f"x0{i}.jpg"), seed=10 + i)
    _extra(st, *[_x(f"x0{i}", "image", f"media/extra/images/x0{i}.jpg") for i in (1, 2, 3)])
    idx = {m["id"]: m for m in media.media_index(st)}
    media_check.set_label(st, idx["x01"], "exact", "action", [], "yes", "flag-off")
    media_check.set_label(st, idx["x02"], "related", "action", ["other_event"], "no", "scorebug says v HAR")
    media_check.set_label(st, idx["x03"], "generic", "building", ["unrelated_ticker"], "none")
    idx = {m["id"]: m for m in media.media_index(st)}
    assert not idx["x01"].get("blocked") and idx["x01"]["check"]["category"] == "action"
    assert idx["x02"]["blocked"] and "other_event" in idx["x02"]["blocked_why"]
    assert not idx["x03"].get("blocked")  # a ticker is a warning, not a rejection
    with pytest.raises(SystemExit):
        media_check.set_label(st, idx["x01"], "exact", "selfie", [], "yes")


def test_same_feed_from_two_channels_counts_once_and_the_wire_copy_stays(tmp_path):
    st = _story(tmp_path)
    _nm_folder(st)
    _clip(st.p("media", "extra", "clips", "x01.mp4"), seed=5)              # creator re-upload
    _clip(st.p("media", "extra", "clips", "x02.mp4"), seed=5, logo=True)   # ANI's own copy with logo + ticker
    _clip(st.p("media", "extra", "clips", "x03.mp4"), seed=6)              # different footage
    _jpg(st.p("media", "extra", "images", "x04.jpg"), seed=7)
    _jpg(st.p("media", "extra", "images", "x05.jpg"), seed=7, size=(1600, 1066), logo=True)
    _extra(st, _x("x01", "clip", "media/extra/clips/x01.mp4", origin="creator", credit="Some Vlogger",
                  channel="Some Vlogger"),
           _x("x02", "clip", "media/extra/clips/x02.mp4"),
           _x("x03", "clip", "media/extra/clips/x03.mp4"),
           _x("x04", "image", "media/extra/images/x04.jpg", origin="news", credit="HT"),
           _x("x05", "image", "media/extra/images/x05.jpg", origin="wire", credit="PTI"))
    idx = {m["id"]: m for m in media.media_index(st)}
    assert idx["x01"]["duplicate_of"] == "x02" and idx["x01"]["blocked"]
    assert not idx["x02"].get("duplicate_of") and not idx["x03"].get("duplicate_of")
    assert idx["x04"]["duplicate_of"] == "x05"


def test_non_overlapping_cuts_of_one_video_are_not_duplicates(tmp_path):
    st = _story(tmp_path)
    _nm_folder(st)
    for i in (1, 2, 3):
        _clip(st.p("media", "extra", "clips", f"x0{i}.mp4"), seed=5)  # same-looking set (creator backdrop)
    u = "https://www.youtube.com/watch?v=r8zl3-Z52hE"
    _extra(st, _x("x01", "clip", "media/extra/clips/x01.mp4", source_url=u + "&t=83s", start=83, end=88),
           _x("x02", "clip", "media/extra/clips/x02.mp4", source_url=u + "&t=97s", start=97, end=102),
           _x("x03", "clip", "media/extra/clips/x03.mp4", source_url=u + "&t=85s", start=85, end=90))
    idx = {m["id"]: m for m in media.media_index(st)}
    assert not idx["x02"].get("duplicate_of") and idx["x03"]["duplicate_of"] == "x01"


def test_assess_asks_for_event_video_people_and_the_event_moment(tmp_path, monkeypatch):
    from test_media import _limits
    _limits(monkeypatch, **{"media.target_units": 6, "media.min_clips": 1})
    st = _story(tmp_path, dossier={"headline": "Modi and Balendra Shah flag off train", "event_date": "2026-11-23",
                                   "what_happened": "The two PMs flagged off the Saryu-Kamala Express.",
                                   "entities": {"people": ["Narendra Modi", "Balendra Shah"]}})
    _nm_folder(st, kept=[{"id": f"c{i}", "shot": "Narendra Modi portrait", "why": "", "path": f"images/0{i}.jpg"}
                         for i in range(6)])
    problems, asks = media.assess(st)
    assert "0 usable video clip(s); the reel needs at least 1." in problems and "Nothing shows Balendra Shah." in problems
    assert any("nr page-media" in a for a in asks) and any("Balendra Shah" in a for a in asks)
    _clip(st.p("media", "extra", "clips", "x01.mp4"), seed=1)
    _extra(st, _x("x01", "clip", "media/extra/clips/x01.mp4", shot="Balendra Shah at the flag-off"))
    idx = {m["id"]: m for m in media.media_index(st)}
    for m in idx.values():
        media_check.set_label(st, m, "related", "person", [], "none")
    problems, asks = media.assess(st)
    assert problems == ["Nothing shows the event itself (the checker rated no item an exact match)."]
    media_check.set_label(st, idx["x01"], "exact", "action", [], "yes")
    assert media.assess(st) == ([], [])


def test_markets_stories_ask_for_generic_b_roll_not_event_footage(tmp_path, monkeypatch):
    from test_media import _limits
    _limits(monkeypatch, **{"media.target_units": 6})
    st = _story(tmp_path, theme="finance", dossier={"headline": "Sensex falls 600 points", "event_date": "2026-11-23"})
    _nm_folder(st, kept=[{"id": f"c{i}", "shot": "BSE building", "why": "", "path": f"images/0{i}.jpg"}
                         for i in range(6)])
    problems, asks = media.assess(st)
    assert problems == ["0 usable video clip(s); the reel needs at least 1."] and "--generic" in asks[0]
    assert "MARKETS/ECONOMY" in media.brief(st) and "Reuters" in media.brief(st)
    for m in media.media_index(st):
        media_check.set_label(st, m, "generic", "building", [], "none")
    problems, asks = media.assess(st)
    assert "6 of 6 usable items are buildings or logos." in problems and any("dealing room" in a for a in asks)


def test_add_photo_keeps_the_page_credit_and_rejects_small_images(tmp_path, monkeypatch):
    st = _story(tmp_path)
    write_json(st.p("media", "extra", "extra.json"), {"items": [], "pages": {"https://www.rediff.com/a.htm": {
        "official": False, "photos": [{"url": "https://im.rediff.com/flag.jpg", "credit": "ANI Photo",
                                       "caption": "PM at the flag-off. (ANI Photo)"}]}}})
    big = cv2.imencode(".jpg", np.full((800, 1200, 3), 128, np.uint8))[1].tobytes()
    small = cv2.imencode(".jpg", np.full((300, 400, 3), 128, np.uint8))[1].tobytes()
    it = footage.add_photo(st, "https://im.rediff.com/flag.jpg", "flag-off", "PM waves the flag",
                           page="https://www.rediff.com/a.htm", get=lambda u: big)
    assert (it["id"], it["credit"], it["origin"], it["rights"]) == ("x01", "ANI Photo", "news", "publisher")
    assert st.p(it["path"]).exists()
    with pytest.raises(RuntimeError, match="too small"):
        footage.add_photo(st, "https://im.rediff.com/tiny.jpg", "x", "y", get=lambda u: small)
    assert [x["id"] for x in footage.load_extra(st)["items"]] == ["x01"]


def test_storyboard_tiles_are_cut_and_timed():
    from PIL import Image
    mosaic = Image.new("RGB", (3 * 160, 2 * 90), (200, 30, 30))
    buf = __import__("io").BytesIO()
    mosaic.save(buf, "JPEG")
    sb = {"rows": 2, "columns": 3, "width": 160, "height": 90,
          "fragments": [{"url": "u1", "duration": 60}, {"url": "u2", "duration": 60}]}
    tiles = footage.storyboard_tiles(sb, 20, 80, 4, get=lambda u: buf.getvalue())
    assert [round(t) for t, _ in tiles] == [20, 30, 40, 50]
    assert tiles[0][1].size == (160, 90)


def test_blocked_and_listed_sources():
    assert footage.classify("DD News", "@DDNewsLive")["blocked"].startswith("Prasar Bharati")
    assert footage.classify("PIB India", "@PIBIndia")["blocked"]
    assert footage.classify("Cricket Highlights Today", "")["blocked"]
    c = footage.classify("Tennis TV", "@TennisTV")
    assert (c["origin"], c["rights"]) == ("official", "official")
    assert footage.classify("", "@ANINewsIndia")["origin"] == "wire"
    assert footage.classify("Trakin Tech", "")["rights"] == "third_party"
    assert footage.classify("Random Vlogs", "@random") == {"listed": False}


# ------------------------------------------------------------------ review fixes
def _fake_video(monkeypatch, info=None):
    info = info or {"url": "https://www.youtube.com/watch?v=c_E8tGicR64", "id": "c_E8tGicR64",
                    "channel": "ANI News", "handle": "@ANINewsIndia", "duration_s": 400, "title": "t",
                    "published": "2026-11-23T08:55+00:00"}
    monkeypatch.setattr(footage, "video_info", lambda story, url, refresh=False: dict(info))
    monkeypatch.setattr(footage, "probe", lambda p: {"width": 1920, "height": 1080, "duration": 8.0})


def test_parallel_extra_writes_keep_every_clip_page_and_drop(tmp_path, monkeypatch):
    st = _story(tmp_path)
    _fake_video(monkeypatch)
    url = "https://www.youtube.com/watch?v=c_E8tGicR64"
    _extra(st, _x("x01", "image", "media/extra/images/x01.jpg"))

    def inner(tmp, s, e):  # while the outer download runs, other `nr` calls change extra.json
        tmp.with_suffix(".mp4").write_bytes(b"inner")
        with footage.extra_txn(st) as data:
            data["pages"]["https://a.com/x"] = {"photos": [], "official": False}
        footage.drop_extra(st, "x01", "wrong photo")

    def outer(tmp, s, e):
        footage.cut_clip(st, url, 30, 8, "second", "w", download=inner)
        tmp.with_suffix(".mp4").write_bytes(b"outer")

    item = footage.cut_clip(st, url, 2, 8, "first", "w", download=outer)
    data = footage.load_extra(st)
    assert [x["id"] for x in data["items"]] == ["x01", "x02", "x03"] and item["id"] == "x03"
    assert data["items"][0]["removed"] and "https://a.com/x" in data["pages"]
    assert st.p(data["items"][1]["path"]).read_bytes() == b"inner"
    assert st.p(data["items"][2]["path"]).read_bytes() == b"outer"
    assert data["items"][2]["path"].endswith("x03_first.mp4")
    assert not list(st.p("media", "extra", "clips").glob("_tmp_*"))


def test_a_lock_left_by_a_killed_process_is_broken_at_once(tmp_path):
    import subprocess
    import sys
    import time
    from newsreels.util import file_lock, pid_alive
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    lock = tmp_path / "youtube.lock"
    lock.write_text(str(p.pid))
    assert pid_alive(os.getpid()) and not pid_alive(p.pid)
    t = time.monotonic()
    with file_lock(lock, timeout=600):
        assert lock.read_text() == str(os.getpid())
    assert time.monotonic() - t < 5 and not lock.exists()


def test_storyboard_paths_never_come_from_the_url_or_extractor_id(tmp_path, monkeypatch):
    st = _story(tmp_path)
    from PIL import Image
    _fake_video(monkeypatch, {"url": "https://news.example.com/v", "id": "../../../pwn:*", "duration_s": 60,
                              "storyboard": {"rows": 1, "columns": 1, "width": 8, "height": 8, "fragments": []}})
    monkeypatch.setattr(footage, "storyboard_tiles", lambda *a, **k: [(0, Image.new("RGB", (16, 9), "red"))])
    res = footage.storyboard(st, "https://news.example.com/..%2F..%2Fpwn:*?v=1")
    out = Path(res["sheet_to_look_at"]).resolve()
    assert st.p("media", "extra", "_work").resolve() in out.parents
    assert re.fullmatch(r"sb_u[0-9a-f]{12}_0-60\.jpg", out.name)
    assert footage.media_key("https://youtu.be/c_E8tGicR64") == "c_E8tGicR64"
    assert footage.media_key("https://twitter.com/alecqfong/status/2124938191761555517") == "x2124938191761555517"


def test_prasar_bharati_and_pib_are_blocked_by_domain(tmp_path):
    st = _story(tmp_path)
    assert footage.classify(url="https://pib.gov.in/PressReleasePage.aspx?PRID=1")["blocked"].startswith("PIB")
    assert footage.classify(url="https://static.pib.gov.in/WriteReadData/a.jpg")["blocked"]
    assert footage.classify(url="https://ddnews.gov.in/en/x")["blocked"].startswith("Prasar Bharati")
    assert "blocked" not in footage.classify(url="https://notpib.gov.in.example.com/x")
    with pytest.raises(RuntimeError, match="blocked"):
        footage.add_photo(st, "https://static.pib.gov.in/a.jpg", "x", "y", page="https://pib.gov.in/p",
                          get=lambda u: pytest.fail("must not download"))
    res = footage.page_media(st, "https://www.newsonair.gov.in/story", fetch=lambda u: "<img src='a.jpg'>")
    assert res["blocked"] and res["photos"] == []
    _nm_folder(st)
    _jpg(st.p("media", "extra", "images", "x01.jpg"), seed=1)
    _extra(st, _x("x01", "image", "media/extra/images/x01.jpg", credit="Some Outlet", channel="someoutlet.com",
                  source_url="https://sansadtv.nic.in/photo"))
    idx = {m["id"]: m for m in media.media_index(st)}
    assert idx["x01"]["blocked"] and "Prasar Bharati" in idx["x01"]["blocked_why"]


def test_nr_drops_terminal_hyperlink_remnants_from_urls():
    from newsreels.tools import _clean_arg
    u = "https://sportstar.thehindu.com/cricket/a.ece"
    assert _clean_arg(f"8;id=md-3lgjik;{u}") == u
    assert _clean_arg(f"\x1b]8;id=x;{u}\x1b\\{u}\x1b]8;;\x1b\\") == u
    assert _clean_arg("India A UAE 2026") == "India A UAE 2026"


# ------------------------------------------------------------------ picture quality (newsreels.media_quality)
def _detailed(w, h, seed=0):
    """A photo-like picture with fine detail (shrinking it loses information) and large structure (it can be found
    again after resizing)."""
    from PIL import Image
    rng = np.random.default_rng(seed)
    coarse = cv2.resize(rng.integers(0, 255, (h // 60 + 2, w // 60 + 2, 3), dtype=np.uint8), (w, h),
                        interpolation=cv2.INTER_CUBIC).astype(np.int16)
    fine = cv2.GaussianBlur(rng.integers(-60, 60, (h, w, 3)).astype(np.float32), (0, 0), 0.8).astype(np.int16)
    return Image.fromarray(np.clip(coarse + fine, 0, 255).astype(np.uint8))


def _bytes(im, fmt="JPEG"):
    import io
    buf = io.BytesIO()
    im.save(buf, fmt, quality=92)
    return buf.getvalue()


def test_bigger_renditions_are_guessed_from_known_cdn_patterns():
    from newsreels.media_quality import upgrade_candidates as up
    assert "https://www.hindustantimes.com/ht-img/img/2026/11/26/1600x900/a_1.jpg" in \
        up("https://www.hindustantimes.com/ht-img/img/2026/11/26/550x309/a_1.jpg")
    assert up("https://th-i.thgim.com/public/x/article1.ece/alternates/LANDSCAPE_1200/a.jpg")[0] == \
        "https://th-i.thgim.com/public/x/article1.ece/alternates/FREE_1200/a.jpg"   # uncropped original
    a = up("https://cf-images.assettype.com/nie%2Fa.jpg?w=1200&ar=40%3A21&mode=crop&enlarge=true")
    assert a[0] == "https://cf-images.assettype.com/nie%2Fa.jpg?w=3840&ar=40%3A21&mode=crop"  # never enlarge=true
    assert "https://cf-images.assettype.com/nie%2Fa.jpg" in a
    w = up("https://upload.wikimedia.org/wikipedia/commons/thumb/3/3a/Basin.jpg/1280px-Basin.jpg")
    assert w[0].endswith("/thumb/3/3a/Basin.jpg/3840px-Basin.jpg") and \
        w[-1] == "https://upload.wikimedia.org/wikipedia/commons/3/3a/Basin.jpg"
    assert "https://static.cricbuzz.com/a/img/v1/1920x1081/i1/c1/x.jpg" in \
        up("https://static.cricbuzz.com/a/img/v1/1080x608/i1/c1/x.jpg", (1080, 608))
    assert "https://images.news18.com/ibnlive/uploads/2026/09/modi-pti.jpg" in \
        up("https://images.news18.com/ibnlive/uploads/2026/09/modi-pti-1200x675.jpg", (1200, 675))
    assert up("https://www.kafd.sa/_next/image?url=https%3A%2F%2Fopti.kafd.sa%2Fa.jpg&w=1920&q=75")[0] == \
        "https://opti.kafd.sa/a.jpg"
    assert "https://www.aoc.gov/sites/default/files/2020-08/dome.jpg" in \
        up("https://www.aoc.gov/sites/default/files/styles/x_large_3_2/public/2020-08/dome.jpg.webp?itok=BE9x")
    assert "https://pbs.twimg.com/media/HX8Z?format=jpg&name=orig" in up("https://pbs.twimg.com/media/HX8Z?format=webp")
    assert "https://images.cnbctv18.com/uploads/a.jpg" in \
        up("https://images.cnbctv18.com/uploads/a.jpg?im=FitAndFill,width=1200,height=675")
    assert up("https://example.com/plain.jpg") == []


def test_an_upgrade_must_be_the_same_picture_with_real_detail():
    from PIL import Image
    from newsreels.media_quality import verify_upgrade
    big = _detailed(2400, 1350)
    small = big.resize((1200, 675), Image.LANCZOS)
    assert verify_upgrade(small, big)[0]
    ok, why = verify_upgrade(small, small.resize((2400, 1350), Image.BICUBIC))  # a CDN enlarging the small file
    assert not ok and "enlargement" in why
    ok, why = verify_upgrade(small, _detailed(2400, 1350, seed=5))
    assert not ok and "different picture" in why
    assert not verify_upgrade(small, small)[0]
    tall = _detailed(1200, 1366, seed=2)                              # The Hindu: 16:9 crop -> uncropped FREE_1200
    assert verify_upgrade(tall.crop((0, 300, 1200, 975)), tall)[0]


def test_add_photo_saves_the_biggest_verified_rendition(tmp_path):
    from PIL import Image
    st = _story(tmp_path)
    big = _detailed(2400, 1600, seed=3)
    small = _bytes(big.resize((1200, 800), Image.LANCZOS))
    asked = []

    def get(u):
        asked.append(u)
        if "w=3840" in u:
            return _bytes(big)
        if u.endswith("w=1200"):
            return small
        raise RuntimeError("404")
    it = footage.add_photo(st, "https://cf-images.assettype.com/outlook/a.jpg?w=1200", "x", "y",
                           page="https://www.outlookindia.com/a", get=get)
    assert (it["width"], it["height"], it["upgraded_from"]) == (2400, 1600, "1200x800")
    assert it["image_url_hq"].endswith("w=3840") and it["image_url"].endswith("w=1200")
    assert Image.open(st.p(it["path"])).size == (2400, 1600)
    assert asked[1].endswith("w=3840")


def test_clips_are_cut_sharp_and_a_low_res_fallback_is_only_a_last_resort(tmp_path, monkeypatch):
    st = _story(tmp_path)
    _fake_video(monkeypatch)
    monkeypatch.setattr(footage, "probe", lambda p: {"width": 640, "height": 360, "duration": 8.0, "kbps": 900,
                                                     "fps": 25})
    calls = []

    def ytdlp(args, url, timeout=900):
        calls.append(args)
        if len(calls) == 1:  # a client that only offers its 360p fallback
            raise RuntimeError("ERROR: [youtube] c_E8tGicR64: Requested format is not available")
        Path(args[args.index("-o") + 1].replace(".%(ext)s", ".mp4")).write_bytes(b"mp4")
    monkeypatch.setattr(footage, "ytdlp", ytdlp)
    it = footage.cut_clip(st, "https://www.youtube.com/watch?v=c_E8tGicR64", 30, 8, "flag-off", "w")
    strict, loose = calls
    assert strict[strict.index("-f") + 1] == "bv*[height>=?720][width>=?720]+ba/b[height>=?720][width>=?720]"
    assert loose[loose.index("-f") + 1] == "bv*+ba/b"
    assert strict[strict.index("-S") + 1] == "res:2160,hdr:sdr,fps:30"
    enc = strict[strict.index("--downloader-args") + 1]
    assert enc.startswith("ffmpeg_o:") and "-crf 17" in enc and "-pix_fmt yuv420p" in enc
    assert it["low_res"].startswith("640x360") and it["kbps"] == 900
    _fake_video(monkeypatch, {"url": "https://www.youtube.com/watch?v=c_E8tGicR64", "duration_s": 400,
                              "max_height": 480, "channel": "European Parliament"})
    calls.clear()
    calls.append(None)  # no failure this time: this video's best is 480p, so 480p is asked for, not refused
    footage.cut_clip(st, "https://www.youtube.com/watch?v=c_E8tGicR64", 60, 8, "vote", "w")
    assert calls[1][calls[1].index("-f") + 1].startswith("bv*[height>=?480][width>=?480]")
    assert footage.with_event_age(st, {"max_height": 480, "url": "u"})["quality_warning"].startswith("LOW-RES")
