import pytest

from newsreels import clips


def _w(text, start, end, **kw):
    return {"text": text, "start": start, "end": end, **kw}


def test_json3_words_reads_word_times_and_speaker_turns():
    data = {"events": [
        {"tStartMs": 1000, "dDurationMs": 3000, "segs": [{"utf8": ">> Welcome"}, {"utf8": " back.", "tOffsetMs": 400}]},
        {"tStartMs": 3990, "dDurationMs": 10, "segs": [{"utf8": "\n"}]},
        {"tStartMs": 4000, "dDurationMs": 1000, "segs": [{"utf8": "We are here"}]},  # manual subs: one seg, 3 words
    ]}
    ws = clips.json3_words(data)
    assert [w["text"] for w in ws] == ["Welcome", "back.", "We", "are", "here"]
    assert ws[0]["turn"] and not ws[1].get("turn")
    assert ws[0]["start"] == 1.0 and ws[1]["start"] == 1.4 and ws[0]["end"] <= ws[1]["start"]
    assert ws[2]["start"] == 4.0 and ws[4]["end"] == 5.0


def test_caption_chunks_split_on_sentences_and_glue_split_words():
    ws = [_w("The", 0, .2), _w("startups", .2, .6), _w("are", .6, .8), _w("AI", .8, 1.0), _w("-native", 1.0, 1.4),
          _w("today.", 1.4, 1.8), _w("Talent", 2.0, 2.3), _w("will", 2.3, 2.5), _w("stay.", 2.5, 2.9)]
    ch = clips.caption_chunks(ws)
    assert [c["text"] for c in ch] == ["The startups are AI-native today.", "Talent will stay."]
    assert ch[0]["end"] <= ch[1]["start"]
    long = [_w(t, i * 0.3, i * 0.3 + 0.25) for i, t in enumerate(
        "your cities, the economic opportunity will come from applications. I joined".split())]
    assert clips.caption_chunks(long)[0]["text"].endswith("from applications.")  # no orphan last word
    sem = [_w(t, i * 0.25, i * 0.25 + 0.2) for i, t in enumerate(
        "We replaced aluminum with lead and we introduced antimony into the semiconductor. That".split())]
    texts = [c["text"] for c in clips.caption_chunks(sem)]
    assert texts[1].endswith("into the semiconductor.") and all(len(t.split()) >= 4 for t in texts[:2])


def test_subtitles_under_the_headline_are_dropped_or_delayed():
    ch = [{"start": 0.5, "end": 3.0, "text": "a"}, {"start": 2.6, "end": 3.9, "text": "b"},
          {"start": 3.6, "end": 6.0, "text": "c"}]
    out = clips.after_headline(ch, 3.4)
    assert [c["text"] for c in out] == ["…c"]
    assert out[0]["start"] == 3.6
    ended = [{"start": 0.5, "end": 3.0, "text": "A whole sentence."}, {"start": 3.6, "end": 6.0, "text": "Next one."}]
    assert [c["text"] for c in clips.after_headline(ended, 3.4)] == ["Next one."]


def test_headline_quotes_keep_apostrophes_and_must_be_verbatim(monkeypatch):
    assert clips.headline_quotes("‘We’re at the start of it’: Jensen Huang on AI") == ["We’re at the start of it"]
    words = [_w(t, i * 0.5, i * 0.5 + 0.4) for i, t in enumerate(
        "So I think we're at the start of it and every company will build one.".split())]
    m = {"start": 0, "end": 7.5, "headline": "‘We’re at the start of it’: Jensen Huang on AI factories",
         "quote": "every company will build one", "caption": "x" * 60, "hashtags": [],
         "beats": {"setup": 0, "claim": 2, "payoff": 7}}
    monkeypatch.setitem(clips.DEFAULTS, "min_s", 5)
    assert clips.check_moment(m, words, 100) == []
    bad = {**m, "headline": "‘Every firm will build AI factories’: Jensen Huang on what comes next"}
    assert any("not word for word" in e for e in clips.check_moment(bad, words, 100))


def test_moment_needs_a_clean_opening_and_its_payoff_inside(monkeypatch):
    monkeypatch.setitem(clips.DEFAULTS, "min_s", 1)
    words = [_w(t, i * 0.5, i * 0.5 + 0.4) for i, t in enumerate(
        "We froze hiring. Because we taught everyone AI first. It worked.".split())]
    base = {"headline": "Ramp CEO on why he froze hiring for a quarter to teach staff AI", "quote": "",
            "caption": "x" * 60, "hashtags": []}
    cold = {**base, "start": 1.5, "end": 5.4, "beats": {"setup": 1.5, "claim": 3, "payoff": 5}}
    assert any("opens on" in e for e in clips.check_moment(cold, words, 100))
    late = {**base, "start": 0, "end": 3.9, "beats": {"setup": 0, "claim": 1.5, "payoff": 5.2}}
    assert any("payoff" in e and "inside the clip" in e for e in clips.check_moment(late, words, 100))
    assert any("`beats`" in e for e in clips.check_moment({**base, "start": 0, "end": 5.4}, words, 100))


def test_moment_must_start_and_end_on_sentence_edges():
    words = [_w(t, i * 0.5, i * 0.5 + 0.4) for i, t in enumerate(
        "Thanks. As you go across regions, opportunity follows compute. Talent will stay where it is built.".split())]
    ok = clips.boundary_problems(words, 0.5, 4.45)         # "As you go ... compute."
    assert ok == []
    mid = clips.boundary_problems(words, 1.5, 4.45)        # starts at "go"
    assert len(mid) == 1 and "mid-sentence" in mid[0] and "As you" in mid[0]
    cut_end = clips.boundary_problems(words, 0.5, 6.0)     # ends at "stay"
    assert len(cut_end) == 1 and "where it is" in cut_end[0]
    # the program can fix both edges itself: back to "As", forward to "built."
    assert clips.sentence_snap(words, 1.5, 6.0, lo=2, hi=20) == (0.5, 7.9)
    assert clips.sentence_snap(words, 1.5, 6.0, lo=2, hi=3.0) is None  # would not fit the allowed length
    # a very short first word exactly at the start still counts as inside the clip
    short = [_w("question.", 0.0, 0.5), _w("Build", 0.5, 0.52), _w("it", 0.6, 0.8), _w("now.", 0.8, 1.2)]
    assert clips.boundary_problems(short, 0.5, 1.2) == []


def test_snap_drops_a_stray_fragment_of_the_next_sentence():
    words = [_w(t, i * 0.3, i * 0.3 + 0.25) for i, t in enumerate(
        "We validated the results of this other study. So for AlphaGenome these are the things we tackled.".split())]
    st, en = clips.snap(words, 0.0, 12 * 0.3 + 0.1)   # the editor's end runs into "So for AlphaGenome these"
    assert st == 0.0 and abs(en - (8 * 0.3 - 0.02)) < 1e-6  # ends after "study.", just before "So"


def test_cut_end_drops_a_trailing_fragment_by_whisper_punctuation():
    heard = [_w(t, i * 0.3, i * 0.3 + 0.25) for i, t in enumerate("cause they're all using AI. Like,".split())]
    e0 = clips.trim_trailing_fragment(heard, 0.0, 2.0, tail=0.45)
    assert 1.45 <= e0 <= 1.55 and heard[-1]["start"] >= e0 - 0.05  # ends after "AI.", "Like," is not shown
    full = [_w(t, i * 0.3, i * 0.3 + 0.25) for i, t in enumerate("they're all using AI.".split())]
    assert clips.trim_trailing_fragment(full, 0.0, 1.6, tail=0.45) == 1.6


def test_cut_widens_to_the_sentence_heard_in_the_cut():
    heard = [_w(t, i * 0.3, i * 0.3 + 0.25) for i, t in enumerate(
        "So. The raw input costs go down and the margins expand because of it. Next one".split())]
    # editor's passage: "The raw input costs go down" (ends mid-sentence by whisper's punctuation)
    s0, e0 = clips.heard_sentence_edges(heard, 0.3, 6 * 0.3 + 0.25, lead=0.1, tail=0.4, reach=5)
    assert s0 == 0.3  # already a sentence start: unchanged
    assert abs(e0 - (13 * 0.3 + 0.25 + 0.08)) < 1e-6 and e0 < heard[14]["start"] + 0.05  # through "of it."


def test_track_is_steady_and_jumps_only_on_cuts():
    fps = 5
    face_left = [[0.20, 0.3, 0.1, 0.15]]
    face_right = [[0.75, 0.3, 0.1, 0.15]]
    jitter = [[[0.20 + (0.01 if i % 2 else -0.01), 0.3, 0.1, 0.15]] for i in range(10)]
    samples = jitter + [[]] * 3 + [face_left] * 2 + [face_right] * 10
    keys = clips.track_from_samples(samples, {15}, fps, crop_w=0.316)
    before = [x for t, x in keys if t < 15 / fps]
    after = [x for t, x in keys if t >= 15 / fps + 0.5]
    assert max(before) - min(before) < 0.02          # small jitter does not move the camera
    assert all(abs(x - 0.8) < 0.03 for x in after)   # after the cut it sits on the new face
    assert min(before) >= 0.158                       # crop window stays inside the frame


def test_a_static_false_face_does_not_steal_the_crop():
    real = [0.47, 0.2, 0.2, 0.36]           # speaker, big, upper middle
    plant = [0.08, 0.7, 0.14, 0.26]         # false detection low on the left, in every frame
    samples = [[real, plant]] * 8 + [[plant]] * 2 + [[real, plant]] * 8   # the real face is missed twice
    keys = clips.track_from_samples(samples, set(), fps=5, crop_w=0.316)
    assert all(abs(x - 0.57) < 0.03 for _, x in keys)


def test_alternating_false_face_does_not_pull_the_crop_off_the_speaker():
    real = [0.61, 0.33, 0.12, 0.22]         # the speaker (centre 0.67)
    hand = [0.42, 0.38, 0.09, 0.16]         # a hand/bottle detected now and then (centre 0.465)
    samples = [[hand], [real], [], [hand], [hand], [], [], [real], [real], [real], [real], [real], [real]]
    keys = clips.track_from_samples(samples, set(), fps=5, crop_w=0.316)
    for t, cx in keys:
        assert cx - 0.158 <= 0.61 - 0.01 and 0.61 + 0.12 + 0.01 <= cx + 0.158  # face fully inside the crop


def test_two_shot_crops_on_the_talking_face_not_the_bigger_one():
    host = lambda m: [0.68, 0.3, 0.12, 0.2, m]    # bigger face, listening (mouth still)
    guest = lambda m: [0.26, 0.3, 0.1, 0.17, m]   # the speaker
    samples = [[host(1.5 + i % 3), guest(14.0 + 9 * (i % 2))] for i in range(20)]
    main = clips.main_faces(samples, set())
    assert all(abs(f[0] - 0.26) < 1e-6 for f in main)
    # both talk alike: the crop stays on one face (the bigger) for the whole shot, never flipping
    even = [[host(9.0 + i % 3), guest(9.5 + i % 2)] for i in range(20)]
    assert {round(f[0], 2) for f in clips.main_faces(even, set())} == {0.68}


def test_cue_fixes_rewrite_the_whole_line_matched_by_time_and_text():
    chunks = [{"start": 0.0, "end": 3.0, "text": "There's money in cricket,"},
              {"start": 3.0, "end": 6.0, "text": "my father coached kids."}]
    fixes = [{"at": 0.5, "heard": "There's money in cricket,", "write": "It's an expensive game,"},
             {"at": 3.2, "heard": "something said elsewhere entirely", "write": "nope"}]
    missed = clips.apply_cue_fixes(chunks, fixes)
    assert chunks[0]["text"] == "It's an expensive game," and chunks[1]["text"] == "my father coached kids."
    assert missed == ["something said elsewhere entirely"]
    # "|" splits a line where the speaker changes; the pieces share its time
    cues = [{"start": 4.0, "end": 9.0, "text": "98%. How many people did you test?"}]
    clips.apply_cue_fixes(cues, [{"at": 4.0, "heard": "98%. How many people did you test?",
                                  "write": "98%.|How many people did you test?"}])
    assert [c["text"] for c in cues] == ["98%.", "How many people did you test?"]
    assert cues[0]["start"] == 4.0 and cues[0]["end"] == cues[1]["start"] and cues[1]["end"] == 9.0
    assert 0.79 <= cues[0]["end"] - cues[0]["start"] < 2.5


def test_cover_is_a_frame_with_the_speaker_under_the_headline():
    face = [[0.4, 0.3, 0.1, 0.15]]
    samples = [[]] * 4 + [face] * 20                     # a title card for 0.8 s, then the speaker
    scenes = [[0.0, 4.8, "crop"]]
    assert clips.cover_frame(samples, scenes, fps=5, until=3.4, out_fps=30) == 24   # 0.8 s
    assert clips.cover_frame([[]] * 20, scenes, fps=5, until=3.4, out_fps=30) == 0  # no face: first frame
    host = [[0.6, 0.3, 0.1, 0.15]]
    flash = [host] * 8 + [face] * 22                     # the host for 1.6 s, then a cut to the speaker
    assert clips.cover_frame(flash, scenes, fps=5, until=3.4, out_fps=30, cuts={8}) == 48   # 1.6 s
    graphic_first = [[], []] + [face, []] * 10           # a 0.2 s graphic, then a wide stage shot (whole frame)
    wide = [[0.0, 3.2, "contain"]]
    assert clips.cover_frame(graphic_first, wide, fps=5, until=3.4, out_fps=30, cuts={1, 2, 16}) == 51


def test_shots_without_a_face_show_the_whole_frame():
    face = [[0.4, 0.3, 0.1, 0.15]]
    samples = [face] * 10 + [[]] * 10 + [face] * 10  # speaker, then a chart, then the speaker again
    scenes = clips.scene_layouts(samples, {10, 20}, fps=5, duration=6.0)
    assert scenes == [[0.0, 2.0, "crop"], [2.0, 4.0, "contain"], [4.0, 6.0, "crop"]]
    # inside one shot: a brief look-away stays cropped, a 2 s stretch without a face does not
    one = [face] * 5 + [[]] * 3 + [face] * 5 + [[]] * 10 + [face] * 10
    assert clips.scene_layouts(one, set(), fps=5, duration=6.6) == [
        [0.0, 2.6, "crop"], [2.6, 4.6, "contain"], [4.6, 6.6, "crop"]]


def test_layout_does_not_flip_back_and_forth():
    flicker = [[0, 5.8, "contain"], [5.8, 8.2, "crop"], [8.2, 10, "contain"], [10, 11.8, "crop"],
               [11.8, 12.4, "contain"], [12.4, 13.8, "crop"], [13.8, 17, "contain"], [17, 18.2, "crop"],
               [18.2, 22.8, "contain"], [22.8, 22.98, "crop"]]
    assert clips.steady_layouts(flicker, 22.98) == [[0, 5.8, "contain"], [5.8, 13.8, "crop"], [13.8, 22.98, "contain"]]
    choppy = [[i * 2.5, (i + 1) * 2.5, "crop" if i % 2 else "contain"] for i in range(8)]  # every 2.5 s
    assert clips.steady_layouts(choppy, 20) == [[0.0, 20, "contain"]]
    calm = [[0, 12, "crop"], [12, 12.5, "contain"], [12.5, 30, "crop"], [30, 40, "contain"]]
    assert clips.steady_layouts(calm, 40) == [[0, 30, "crop"], [30, 40, "contain"]]


def test_qc_warns_about_what_a_viewer_would_notice():
    tl = {"duration": 30, "headline": {"end": 3.4}, "scenes": [[0, 30, "crop"]],
          "captions": [{"start": 3.4, "end": 5, "text": "I"}, {"start": 5, "end": 7, "text": "think so too"}]}
    ws = [_w("costs", 0, 1), _w("go", 1, 2), _w("down", 2, 3), _w("and", 3, 4)]
    w = clips.content_warnings(ws, tl)
    assert any("mid-sentence" in x for x in w) and any("one-word" in x for x in w) and any("cover only" in x for x in w)
    good = {**tl, "captions": [{"start": 3.4, "end": 29, "text": "A whole sentence here."}]}
    assert clips.content_warnings([_w("done.", 0, 1)], good) == []


def test_several_moments_must_not_overlap(monkeypatch):
    monkeypatch.setitem(clips.DEFAULTS, "min_s", 1)
    words = [_w(t, i * 0.5, i * 0.5 + 0.4) for i, t in enumerate(
        "First point is here. Second point is there. Third point is everywhere now.".split())]
    base = {"headline": "Speaker makes three points about the place of things", "quote": "",
            "caption": "x" * 60, "hashtags": [], "beats": {"setup": 0, "claim": 0, "payoff": 0}}
    ms = [{**base, "start": 0, "end": 1.9}, {**base, "start": 0, "end": 3.9},
          {**base, "start": 4.0, "end": 6.4, "beats": {"setup": 4, "claim": 5, "payoff": 6}}]
    errs, good = clips.check_moments(ms, words, 100, 3)
    assert [m["start"] for m in good] == [0, 4.0] and any("moment 2: overlaps" in e for e in errs)
    assert clips.check_moments({"start": 0}, words, 100, 3)[0] == ["moments.json must be a JSON list of moment objects"]


def test_auto_takes_one_video_per_channel_before_repeating_one():
    rows = [{"channel": "All-In", "id": 1}, {"channel": "All-In", "id": 2}, {"channel": "a16z", "id": 3},
            {"channel": "All-In", "id": 4}, {"channel": "Sequoia", "id": 5}]
    assert [r["id"] for r in clips.spread(rows, 4)] == [1, 3, 5, 2]


def test_bot_check_refreshes_cookies_once_then_retries(monkeypatch):
    calls, refreshes = [], []

    class P:
        def __init__(self, ok):
            self.returncode, self.stdout = (0, '{"ok": 1}') if ok else (1, "")
            self.stderr = "" if ok else "ERROR: [youtube] x: Sign in to confirm you\u2019re not a bot."

    def run(cmd, **kw):
        calls.append(kw["env"]["NEWSREELS_YT_COOKIES"])
        return P(len(calls) > 1)
    monkeypatch.setattr(clips.subprocess, "run", run)
    monkeypatch.setattr(clips, "refresh_yt_cookies", lambda: refreshes.append(1) or len(refreshes) == 1)
    assert clips.ytdl("info", "u", retries=0) == {"ok": 1} and len(calls) == 2 and refreshes == [1]
    calls.clear()
    monkeypatch.setattr(clips.subprocess, "run", lambda cmd, **kw: calls.append(1) or P(False))
    try:
        clips.ytdl("info", "u", retries=0)
        raise AssertionError("expected a failure")
    except RuntimeError as e:
        assert "not a bot" in str(e) and len(calls) == 1


def test_scan_stops_reading_a_channel_at_its_first_old_upload(monkeypatch):
    from datetime import date, timedelta
    today, old = date.today().isoformat(), (date.today() - timedelta(days=30)).isoformat()
    vids = [{"id": f"v{i}", "url": f"u{i}", "duration": 600, "title": "t"} for i in range(4)]
    dates, asked = {"u0": today, "u1": old, "u2": today, "u3": today}, []

    def ytdl(job, *a, **kw):
        if job == "latest":
            return {"videos": vids}
        asked.append(a[0])
        return {"url": a[0], "upload_date": dates[a[0]], "duration": 600, "has_en_auto": True, "channel": "C"}
    monkeypatch.setattr(clips, "ytdl", ytdl)
    monkeypatch.setattr(clips, "seen_ids", dict)
    monkeypatch.setattr(clips, "load_targets", lambda: [{"name": "A", "channels": ["c"]},
                                                         {"name": "B", "channels": ["c"]}])
    rows = clips.scan(days=3, per=4, min_len=60)
    assert [r["url"] for r in rows] == ["u0"] and asked == ["u0", "u1"]


def test_burned_in_sponsor_bars_are_found_but_a_shelf_above_a_head_is_not():
    import numpy as np
    rng = np.random.default_rng(1)
    fr = rng.integers(90, 170, (8, 100, 64), dtype=np.uint8)   # moving picture
    fr[:, :15] = 30
    fr[:, 15:17] = 250                                          # "Presented by" bar + white line
    fr[:, 85:] = 30                                             # logo strip
    top, bottom = clips.banner_bands(fr)
    assert 0.16 <= top <= 0.21 and 0.80 <= bottom <= 0.86
    face_in_band = [[[0.4, 0.1, 0.2, 0.3, 5.0]]] * 8                 # DNN faces carry mouth motion too
    assert clips.banner_bands(fr, face_in_band) is None
    assert clips.banner_bands(rng.integers(0, 255, (8, 100, 64), dtype=np.uint8)) is None
    low = rng.integers(95, 125, (8, 100, 64), dtype=np.uint8)   # moving picture
    low[:, :6] = 101                                             # still strip, nearly the picture's brightness
    assert clips.banner_bands(low)[0] == pytest.approx(0.07, abs=0.011)
    slide = np.full((8, 100, 64), 200, np.uint8)
    slide[:, 40:60, 50:60] = rng.integers(0, 255, (8, 20, 10), dtype=np.uint8)   # a still slide + small inset
    assert clips.banner_bands(slide) is None


def test_hindi_clips_keep_devanagari_and_get_english_subtitles():
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(clips.__file__).parent))
    from ytdl_helper import spoken_lang, sub_lang
    assert clips.norm_text("हम UPI को free रखेंगे।") == "हम upi को free रखेंगे"
    assert clips.SENT_END.search("बहुत ज़रूरी है।")
    assert spoken_lang({"automatic_captions": {"hi-orig": [], "en": []}}) == "hi"
    assert spoken_lang({"language": "en-US"}) == "en"
    # auto-dubbed video: yt-dlp reports a dub's language; the audio track marked original wins
    dubbed = {"language": "ar", "automatic_captions": {"ar-orig": [], "en-orig": [], "hi-orig": []},
              "formats": [{"language": "ar", "acodec": "opus", "language_preference": -1, "format_note": "Arabic"},
                          {"language": "en-US", "acodec": "opus", "language_preference": 10,
                           "format_note": "English (US) original (default)"}]}
    assert spoken_lang(dubbed) == "en"
    assert sub_lang({}, {"hi": [], "hi-orig": [], "en": []}, "hi") == "hi"
    chunks = [{"start": 0, "end": 1, "text": "तो"}, {"start": 1, "end": 3, "text": "हमने बाइक बेच दी।"}]
    out = clips.apply_translation(chunks, ["", "So we sold the bike."])
    assert out == [{"start": 1, "end": 3, "text": "So we sold the bike."}]
    out = clips.apply_translation(list(reversed(chunks)), ["We sold the bike.", ""])
    assert out == [{"start": 1, "end": 1, "text": "We sold the bike."}]
    words = [_w(t, i * 0.5, i * 0.5 + 0.4) for i, t in enumerate("हमने बाइक बेच दी। फिर कंपनी बनी।".split())]
    m = {"start": 0, "end": 3.4, "headline": "‘We sold the bike’: founder on how his startup began in a garage",
         "quote": "हमने बाइक बेच दी", "caption": "x" * 60, "hashtags": [], "beats": {"setup": 0, "claim": 1, "payoff": 3}}
    errs = clips.check_moment(m, words, 100, lang="hi")
    assert not any("word for word" in e for e in errs) and any("Translated" in e for e in errs)
    assert not any("Translated" in e for e in clips.check_moment({**m, "caption": "x" * 60 + " Translated from Hindi."},
                                                                 words, 100, lang="hi"))


def test_audio_rhythm_lines_up_a_cut_in_any_language(tmp_path):
    import random
    import wave

    import numpy as np
    rnd = random.Random(3)
    words, t = [], 100.0
    while t < 160:
        dur = rnd.uniform(0.2, 0.6)
        words.append({"text": "शब्द", "start": t, "end": t + dur})
        t += dur + (rnd.uniform(0.6, 1.5) if rnd.random() < 0.25 else rnd.uniform(0.05, 0.15))
    a, true_off = 110.0, 2.7                       # the download really starts 2.7 s later than asked
    sr = 8000
    x = np.zeros(int(sr * 40), np.float32)
    for w in words:
        i0, i1 = int((w["start"] - a - true_off) * sr), int((w["end"] - a - true_off) * sr)
        if i1 > 0 and i0 < len(x):
            x[max(0, i0):min(len(x), i1)] = 0.3 * np.sin(np.arange(max(0, i0), min(len(x), i1)) * 0.3)
    x += np.float32(0.002) * np.random.default_rng(1).standard_normal(len(x)).astype(np.float32)
    f = tmp_path / "raw.wav"
    with wave.open(str(f), "wb") as wv:
        wv.setnchannels(1)
        wv.setsampwidth(2)
        wv.setframerate(sr)
        wv.writeframes((x * 32767).astype(np.int16).tobytes())
    delta = clips.audio_delta(f, words, a)
    assert delta is not None and abs(delta - (-(a + true_off))) <= 0.15


def test_cut_air_never_reaches_into_the_next_sentence():
    ws = [_w(t, 1880 + i * 0.3, 1880 + i * 0.3 + 0.3) for i, t in enumerate("मैं रिटायर हो गया। फिर हम बात करने लगे।".split())]
    st, en = clips.snap(ws, 1880.0, 1881.2)       # ends on "गया।"; "फिर" starts right after
    assert clips._within(ws[3], st, en) and not clips._within(ws[4], st, en)


def test_story_judge_sends_weak_moments_back_then_skips_the_video(tmp_path, monkeypatch):
    from newsreels.util import read_json, write_json
    monkeypatch.setitem(clips.DEFAULTS, "min_s", 1)
    monkeypatch.setitem(clips.DEFAULTS, "judge_rounds", 1)
    monkeypatch.setattr(clips, "log", lambda *a, **k: None)
    words = [_w(t, i * 0.5, i * 0.5 + 0.4) for i, t in enumerate("We froze hiring for a quarter. It worked.".split())]
    write_json(tmp_path / "clip.json", {"kind": "url", "target": "Eric Glyman", "overrides": {}})
    write_json(tmp_path / "source.json", {"title": "t", "duration": 100, "description": ""})
    write_json(tmp_path / "transcript.json", {"words": words})
    moment = {"start": 0, "end": 3.9, "headline": "Ramp CEO on why he froze hiring for a quarter to teach AI",
              "quote": "", "caption": "x" * 60, "hashtags": [], "beats": {"setup": 0, "claim": 1, "payoff": 3.5}}
    calls, verdicts = [], []

    class R:
        session_id = "s"

    def agent(prompt, *, cwd, log_file, writes, name, **kw):
        calls.append(name)
        write_json(writes[0], verdicts.pop(0) if name.startswith("clip-judge") else moment)
        return R()
    monkeypatch.setattr(clips, "clip_agent", agent)
    verdicts += [{"verdict": "retry", "score": 4, "problems": ["no payoff"]},
                 {"verdict": "retry", "score": 5, "problems": ["still niche"]}]
    with pytest.raises(clips.SkipVideo):
        clips.stage_moment(tmp_path)
    assert calls == ["clip-editor", "clip-judge 1", "clip-editor retry 1", "clip-judge 2"]
    calls.clear()
    verdicts += [{"verdict": "pass", "score": 8, "scores": {"who": 4}}]
    clips.stage_moment(tmp_path)
    assert calls == ["clip-editor", "clip-judge 1"] and read_json(tmp_path / "moment.json")["judge"]["score"] == 8


def test_judge_pass_needs_accuracy_and_a_standalone_story():
    ok = {"verdict": "pass", "score": 7, "scores": {"accuracy": 5, "standalone": 4}}
    assert clips.judge_passes(ok)
    assert not clips.judge_passes({**ok, "scores": {"accuracy": 4, "standalone": 5}})   # a known error left
    assert not clips.judge_passes({**ok, "scores": {"accuracy": 5, "standalone": 3}})
    assert not clips.judge_passes({**ok, "score": 6})


def test_subtitle_fixes_and_the_instagram_cut():
    fixes = [{"heard": "CRADM", "write": "kratom"}, {"heard": "the two word", "write": "the two worked"}]
    assert clips.apply_subtitle_fixes("We saw CRADM, and the two word fine.", fixes) == \
        "We saw kratom, and the two worked fine."
    near = clips.apply_subtitle_fixes("maybe you would say the two word,", [{"heard": "the two worked", "write": "the 2 worked"}])
    assert near == "maybe you would say the 2 worked,"
    missed = []
    clips.apply_subtitle_fixes("nothing here", [{"heard": "Sho", "write": "show"}], missed)
    assert missed == ["Sho"]
    tl = {"fps": 30, "coverFrame": 45, "duration": 55.0}
    m = {"ig_end": 1424.0, "cut": {"source_start": 1390.0}, "beats": {"payoff": 1420.0}}
    assert clips.instagram_post_yaml(tl, m) == "instagram:\n  thumb_offset: 1500\n  trim_to: 34.35\n"
    assert "trim_to" not in clips.instagram_post_yaml({**tl, "duration": 38.0}, m)
    late = clips.instagram_post_yaml(tl, {**m, "beats": {"payoff": 1440.0}})   # the cut would lose the payoff
    assert "trim_to" not in late and "platforms: [facebook]" in late
    words = [_w(t, i * 0.5, i * 0.5 + 0.4) for i, t in enumerate(("one " * 30 + "end. " + "two " * 60).split())]
    assert clips.snap_ig_end(words, 0.0, 14.0) == 15.4          # the nearest sentence end
    assert clips.snap_ig_end(words, 0.0, 35.0) is None          # none within reach: Facebook only


def test_a_cut_offset_from_the_chosen_passage_is_caught():
    src = [_w(t, i, i + .5) for i, t in enumerate(
        "So how do fossil fuels die? They don't get crushed, they get squeezed out by growth elsewhere.".split())]
    assert clips.drift_warnings(src, src) == []
    late = [_w(t, i, i + .5) for i, t in enumerate(
        "it doesn't get crushed they get squeezed out. So how do we keep clean energy growing faster?".split())]
    w = clips.drift_warnings(late, src)
    assert any("at the start" in x for x in w) and any("at the end" in x for x in w)


def test_another_outlets_reporting_is_not_cleared_for_reuse(monkeypatch):
    monkeypatch.setattr(clips, "load_targets", lambda: [
        {"name": "60 Minutes", "channels": ["https://www.youtube.com/@60minutes"], "rights": "newsroom"},
        {"name": "TED", "channels": ["https://www.youtube.com/@TED"]}])
    assert not clips._official({"channel": "60 Minutes", "handle": "@60minutes"})
    assert clips._official({"channel": "TED", "handle": "@TED"})


def test_one_word_leftovers_join_a_neighbour_and_split_words_still_match():
    ch = [{"start": 0, "end": 2, "text": "the largest AI lab at the time in 2009,"},
          {"start": 2.9, "end": 3.4, "text": "2010."}, {"start": 3.6, "end": 5, "text": "And that definition."}]
    assert [c["text"] for c in clips.merge_orphans(ch, 78)] == [
        "the largest AI lab at the time in 2009, 2010.", "And that definition."]
    ref = [_w(t, 0, 0) for t in "we've moved the goalpost.".split()]
    raw = [_w(t, i, i + 0.5) for i, t in enumerate("but we've moved the goal post you know".split())]
    assert clips.match_span(ref, raw, 1.0) == (1, 5)  # ends on "post", not "goal"


def test_alignment_skips_backchannels_and_far_away_repeats():
    ref = [_w(t, 249.8 + i * .3, 250 + i * .3) for i, t in enumerate("Mm-hmm. And so, you know, if".split())]
    far = [_w(t, 32.2 + i * .3, 32.4 + i * .3) for i, t in enumerate("And so you can, you know,".split())]
    assert clips.align_delta(ref, far, expected=-243.7) is None  # 25 s off: another sentence
    near = [_w(t, 6.6 + i * .3, 6.8 + i * .3) for i, t in enumerate("And so, you know, if you".split())]
    delta = clips.align_delta(ref, near + far, expected=-243.7)
    assert delta is not None and abs(delta - (6.6 - 250.1)) < 0.01


def test_smart_quotes():
    assert clips.smart_quotes("'Talent will stay': NVIDIA's \"AI\" plan") == "‘Talent will stay’: NVIDIA’s “AI” plan"
    assert clips.smart_quotes("'far more capable': David Silver") == "‘Far more capable’: David Silver"


def test_glossary_terms_fix_whisper_spellings():
    terms = clips.glossary("AlphaGenome 2: Teaching AI to read the genome", "So the Crick Institute and we",
                           names=("Google DeepMind",))
    assert {"Google DeepMind", "AlphaGenome", "AI"} <= set(terms) and "So" not in terms and "Crick" not in terms
    assert clips.fix_terms("with alpha genome 2 and nvidia, deep mind", ["AlphaGenome", "NVIDIA", "DeepMind"]) \
        == "with AlphaGenome 2 and NVIDIA, DeepMind"
    ws = [_w("with", 0, .2), _w("alpha", .2, .4), _w("-genome", .4, .6), _w("2,", .6, .8), _w("nvidia.", .8, 1)]
    fixed = clips.fix_word_terms(ws, ["AlphaGenome", "NVIDIA"])
    assert [w["text"] for w in fixed] == ["with", "AlphaGenome", "2,", "NVIDIA."] and fixed[1]["end"] == .6
    names = clips.proper_nouns("‘I’m still bullish’: Tyler Cowen questions Anthropic and OpenAI revenue forecasts",
                               "He said the numbers are false. Still, Cowen is bullish.")
    assert {"Cowen", "Anthropic", "OpenAI"} <= set(names) and "Still" not in names and "He" not in names
    assert clips.fix_terms("giving me for anthropic and open AI?", names) == "giving me for Anthropic and OpenAI?"
    bot = clips.proper_nouns("Roman Ugarte says his team gave an AI bot its own budget",
                             "They gave a bot access to Google Ads. Ugarte built Grok Bot with OpenAI.")
    assert "Bot" not in bot and "Ads" not in bot and "OpenAI" in bot and "Google Ads" in bot
    assert clips.fix_terms("access to google ads and", bot) == "access to Google Ads and"
    assert clips.fix_terms("roman ugarte said", ["Roman Ugarte"]) == "Roman Ugarte said"


def test_near_misses_of_the_editors_names_take_its_spelling():
    terms = ["Rubin HPC", "Rubin", "NVIDIA"]
    ws = [_w(t, i, i + .5) for i, t in enumerate("This is RubenHPC. Our Ruben's architecture, Rubber. These".split())]
    assert [w["text"] for w in clips.fix_word_terms(ws, terms)] == \
        ["This", "is", "Rubin HPC.", "Our", "Rubin's", "architecture,", "Rubber.", "These"]
    assert clips.near_term("ruben", terms) is None and clips.near_term("Rubric", ["Rubin"]) is None


def test_unpunctuated_whisper_text_gives_way_to_the_uploaders_captions():
    heard = [_w(t, i, i + .5) for i, t in enumerate("so that's for all of the video content all of the you know".split())]
    own = [_w(t, i, i + .5) for i, t in enumerate("So that's for all of the video content, all of the, you know,".split())]
    auto = [_w(t.lower(), i, i + .5) for i, t in enumerate("so that's for all of the video content all of".split())]
    assert clips.prefer_captions(heard, own) and not clips.prefer_captions(heard, auto)
    assert not clips.prefer_captions(own, own)


def test_consensus_takes_the_captions_word_for_a_single_mishearing():
    heard = [_w(t, i, i + .5) for i, t in enumerate("regulate this gene 290,000 base hairs away. Totally".split())]
    ref = [_w(t, i, i + .5) for i, t in enumerate("regulate this gene 290,000 base pairs away. totally".split())]
    assert [w["text"] for w in clips.consensus_fix(heard, ref)] == \
        ["regulate", "this", "gene", "290,000", "base", "pairs", "away.", "Totally"]
    other = [_w(t, i, i + .5) for i, t in enumerate("regulate this gene 290,000 base camp away.".split())]
    assert clips.consensus_fix(heard, other)[5]["text"] == "hairs"  # not similar: whisper's word stays


def test_event_date_beats_upload_date():
    assert clips.event_date({"date": "2026-11-18"}, {}) == "2026-11-18"
    assert clips.event_date({"date": "Nov 18"}, {}) is None  # not ISO: fall back to the upload date
    assert clips.event_date({"date": "2026-11-18"}, {"overrides": {"date": "2026-11-17"}}) == "2026-11-17"
    assert clips._nice_date(clips.event_date({}, {}) or "2026-11-19") == "Nov. 19, 2026"

# ------------------------------------------------------------------ phase 4: source quality, framing, layouts,
# covers, overlays, picker data, rights
def _an(samples, *, texts=None, gray=None, cuts=(), cut_times=None, tiny=None, w=1920, h=1080):
    import numpy as np
    n = len(samples)
    return {"fps": 5.0, "width": w, "height": h, "samples": samples, "cuts": set(cuts), "cut_times": cut_times or {},
            "texts": texts or [[] for _ in range(n)], "tiny": tiny or [[] for _ in range(n)],
            "gray": gray if gray is not None else np.zeros((n, 36, 64), np.uint8)}


def _two(left_mouth, right_mouth):
    return [[0.15, 0.3, 0.1, 0.18, left_mouth], [0.65, 0.3, 0.1, 0.18, right_mouth]]


def test_two_shot_frames_whoever_speaks_per_turn_and_holds_through_a_blip():
    from newsreels import clip_layout as cl
    # left speaks for 4 s (with a 0.4 s nod-like blip on the right), then the right person answers for 4 s
    samples = [_two(15.0, 1.0) for _ in range(20)] + [_two(1.0, 16.0) for _ in range(20)]
    samples[8], samples[9] = _two(2.0, 18.0), _two(2.0, 18.0)
    sx, switches = cl.speaker_turns(samples, set(), 5.0)
    assert all(abs(x - 0.2) < 0.01 for x in sx[:18]) and all(abs(x - 0.7) < 0.01 for x in sx[22:])
    assert len(switches) == 1 and 18 <= next(iter(switches)) <= 22
    # the transcript's speaker-change mark wins: the cut lands on its exact second
    sx, switches = cl.speaker_turns(samples, set(), 5.0, turns=[3.93])
    assert switches == {20: 3.93} and abs(sx[5] - 0.2) < 0.01 and abs(sx[30] - 0.7) < 0.01
    # the crop follows: on the left face first, then on the right face, jumping at the turn
    main = clips.main_faces(samples, set(), speaker_x=sx)
    keys = clips.track_from_samples([[f] for f in main], set(switches), 5.0, 0.316, cut_times=switches)
    assert all(abs(x - 0.2) < 0.03 for t, x in keys if t < 3.9) and all(abs(x - 0.7) < 0.03 for t, x in keys if t >= 3.93)


def test_crop_jumps_on_the_exact_cut_frame():
    face_l, face_r = [[0.2, 0.3, 0.1, 0.15]], [[0.75, 0.3, 0.1, 0.15]]
    keys = clips.track_from_samples([face_l] * 10 + [face_r] * 10, {10}, 5.0, 0.316, cut_times={10: 1.87})
    i = next(k for k, (t, x) in enumerate(keys) if abs(x - 0.8) < 0.03)
    assert keys[i][0] == 1.87 and keys[i - 1][1] < 0.3 and keys[i - 1][0] < 1.87   # not 2.0 s (0.13 s late)


def test_two_people_talking_get_a_stack_after_the_headline():
    from newsreels import clip_layout as cl
    samples = [_two(15.0 if (i // 15) % 2 == 0 else 1.0, 1.0 if (i // 15) % 2 == 0 else 15.0) for i in range(60)]
    plan = cl.plan_picture(_an(samples), 12.0, headline_s=3.4)
    assert [s[2] for s in plan["scenes"]] == ["crop", "stack"] and plan["scenes"][0][1] == pytest.approx(3.4, abs=0.25)
    top, bottom = plan["panels"][0]["boxes"]
    for box, face in ((top, samples[0][0]), (bottom, samples[0][1])):   # each panel holds its own person
        assert box[0] <= face[0] and face[0] + face[2] <= box[0] + box[2] and box[1] <= face[1]
        assert box[0] + box[2] <= 0.66 if box is top else box[0] >= 0.19   # ... and not the other one's face
    # one person talking, the other listening: no stack, the crop stays on the talker
    mono = [_two(15.0, 1.0) for _ in range(60)]
    plan = cl.plan_picture(_an(mono), 12.0, headline_s=3.4)
    assert {s[2] for s in plan["scenes"]} == {"crop"} and all(abs(x - 0.2) < 0.03 for _, x in plan["track"])


def _slide_frames(n=40, seed=3):
    """A slide (flat black, rows of white letters) on the left, a live camera (noise) on the right."""
    import numpy as np
    rng = np.random.default_rng(seed)
    g = np.zeros((n, 180, 320), np.uint8)
    g[:, :, 170:] = rng.integers(60, 200, (n, 180, 150), dtype=np.uint8)
    for row in range(5):
        y = 40 + row * 22
        for k in range(10):
            g[:, y:y + 8, 20 + k * 9:26 + k * 9] = 255
    return g


def test_slide_beside_a_small_speaker_gets_the_slide_layout():
    from newsreels import clip_layout as cl
    g = _slide_frames()
    texts = [cl.text_lines(x) for x in g]
    assert all(len(t) >= 4 for t in texts)   # the slide's lines read as text
    face = [0.78, 0.35, 0.03, 0.07, 6.0]
    plan = cl.plan_picture(_an([[face]] * 40, texts=texts, gray=g), 8.0, headline_s=3.4)
    assert [s[2] for s in plan["scenes"]] == ["slide"]          # also under the headline (headline on the slide)
    p = plan["panels"][0]
    assert p["slide"][0] + p["slide"][2] <= 0.56 and p["slide"][2] >= 0.3   # the slide, not the camera
    spk = p["speaker"]
    assert spk[0] <= face[0] and face[0] + face[2] <= spk[0] + spk[2] and spk[0] >= 0.5   # speaker panel: camera side
    # the same picture where the "speaker" never moves (a photo beside text) is not a slide
    still = g.copy()
    still[:, :, 170:] = still[0, :, 170:]
    plan = cl.plan_picture(_an([[face]] * 40, texts=texts, gray=still), 8.0, headline_s=3.4)
    assert "slide" not in {s[2] for s in plan["scenes"]}


def test_faceless_footage_is_cropped_but_graphics_stay_whole():
    from newsreels import clip_layout as cl
    face = [[0.4, 0.3, 0.1, 0.15]]
    lines = [(0.1, 0.1 + 0.1 * k, 0.5, 0.04) for k in range(4)]
    samples = [face] * 20 + [[]] * 20 + [[]] * 20
    texts = [[] for _ in range(40)] + [lines] * 20   # B-roll (no text), then a chart (text)
    plan = cl.plan_picture(_an(samples, texts=texts, cuts={20, 40}), 12.0, headline_s=3.4)
    assert [s[2] for s in plan["scenes"]] == ["crop", "broll", "contain"]


def test_text_lines_and_burned_in_captions_and_pop_ups():
    import numpy as np
    from newsreels import clip_layout as cl
    g = np.full((180, 320), 30, np.uint8)
    for k in range(12):
        g[160:168, 100 + k * 9:106 + k * 9] = 240                   # a subtitle line low in the frame
    (line,) = cl.text_lines(g)
    assert 0.85 <= line[1] <= 0.9 and line[2] > 0.3
    rng = np.random.default_rng(0)
    assert cl.text_lines(np.tile(np.linspace(0, 255, 320).astype(np.uint8), (180, 1))) == []
    assert len(cl.text_lines(rng.integers(0, 255, (180, 320), dtype=np.uint8))) <= 1
    # the source's subtitles: centred, low, steady height, changing width, most of the clip
    caps = [[(0.5 - w / 2, 0.88, w, 0.045)] if i % 10 < 8 else [] for i, w in
            enumerate(0.2 + 0.25 * ((i // 7) % 3) / 2 for i in range(50))]
    c = cl.burned_captions(caps, 5.0)
    assert c and c["box"][1] < 0.88 and c["box"][1] + c["box"][3] > 0.925 and c["spans"][0][0] == 0.0
    assert cl.burned_captions([[(0.4, 0.88, 0.2, 0.045)]] * 50, 5.0) is None   # a still line: a logo, not captions
    # a banner that pops up mid-shot (and sits still) is a pop-up; scene text there the whole shot is not
    banner = (0.3, 0.86, 0.4, 0.05)
    texts = [[] for _ in range(10)] + [[banner]] * 15 + [[] for _ in range(15)]
    pops = cl.popups(texts, 5.0)
    assert len(pops) == 1 and pops[0]["from"] == 2.0 and pops[0]["to"] == 5.0
    assert cl.popups([[banner]] * 15 + [[]] * 25, 5.0, cuts={15}) == []


def test_a_pop_up_the_crop_would_cut_is_covered_but_captions_mask_the_whole_clip():
    from newsreels import clip_layout as cl
    face = [0.6, 0.3, 0.1, 0.18, 5.0]
    banner = (0.15, 0.86, 0.6, 0.05)          # wider than the 9:16 crop: cut in half
    texts = [[] for _ in range(10)] + [[banner]] * 15 + [[] for _ in range(15)]
    plan = cl.plan_picture(_an([[face]] * 40, texts=texts), 8.0, headline_s=3.4)
    (m,) = [m for m in plan["masks"] if "pop-up" in m["why"]]
    assert m["from"] <= 2.0 and m["to"] >= 5.0 and m["box"][0] == 0.0 and m["box"][1] + m["box"][3] == 1.0
    tag = (0.45, 0.8, 0.2, 0.04)               # a lower third narrower than the crop: kept whole, not covered
    texts = [[] for _ in range(10)] + [[tag]] * 15 + [[] for _ in range(15)]
    plan = cl.plan_picture(_an([[face]] * 40, texts=texts), 8.0, headline_s=3.4)
    assert not plan["masks"]
    assert all(cx - 0.158 <= 0.45 and 0.65 <= cx + 0.158 for t, cx in plan["track"] if 2.3 <= t <= 4.7)


def test_cover_prefers_a_big_sharp_talking_face_with_open_eyes_and_no_text():
    from newsreels import clip_layout as cl
    face = lambda h, eyes=10.0, sharp=300.0, mouth=8.0: [0.45, 0.25, h * 0.6, h, mouth, eyes, sharp]
    main = ([face(0.2)] * 10 + [face(0.35)] * 4 + [face(0.4, eyes=3.0)] * 2      # 0-2 s small, 2-3.2 s blink
            + [face(0.4, sharp=60.0)] * 4 + [face(0.4)] * 4 + [face(0.4)] * 6)      # 3.2 s blurry, 4 s sharp, 4.8 text
    texts = [[] for _ in range(24)] + [[(0.4, 0.5, 0.2, 0.04)] * 3] * 6
    an = {"fps": 5.0, "cuts": set(), "texts": texts}
    plan = {"main": main, "scenes": [[0.0, 6.0, "crop"]], "track": [[0, 0.5]], "crop_w": 0.316, "masks": [],
            "source": {"width": 1920, "height": 1080}, "switches": {}}
    frame, why = cl.best_cover(plan, an, 6.0, 30, headline_s=3.4)
    assert 4.0 <= frame / 30 < 4.8 and why["eyes"] == 1.0 and why["text_lines"] == 0
    listener = [face(0.4, mouth=0.5)] * 15 + [face(0.25)] * 15   # a cut to a silent listener, then the speaker
    plan.update(main=listener)
    frame, _ = cl.best_cover(plan, {**an, "cuts": {15}, "texts": [[] for _ in range(30)]}, 6.0, 30)
    assert frame / 30 >= 3.0


def test_downloads_ask_for_up_to_2160p(monkeypatch, tmp_path):
    import sys
    import types
    from newsreels import ytdl_helper as yh
    fmts = [{"format_id": "sb0", "width": 320, "height": 180, "vcodec": "none"},
            {"format_id": "137", "width": 1920, "height": 1080, "vcodec": "avc1"},
            {"format_id": "313", "width": 3840, "height": 2160, "vcodec": "vp9"},
            {"format_id": "571", "width": 7680, "height": 4320, "vcodec": "av01"},
            {"format_id": "140", "vcodec": "none", "acodec": "mp4a"}]
    assert yh.available_height(fmts, 2160) == 2160 and yh.available_height(fmts[:2], 2160) == 1080
    seen = {}

    class YDL:
        def __init__(self, opts):
            seen.update(opts)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def extract_info(self, url, download):
            (tmp_path / "raw_00010s.mp4").write_bytes(b"x")
    utils = types.ModuleType("yt_dlp.utils")
    utils.download_range_func = lambda chapters, ranges: ranges
    monkeypatch.setitem(sys.modules, "yt_dlp", types.ModuleType("yt_dlp"))
    monkeypatch.setitem(sys.modules, "yt_dlp.utils", utils)
    sources = types.SimpleNamespace(COOKIEFILE=None, _ydl=lambda opts, cookies=True: YDL(opts))
    res = yh._cut(sources, "u", 10.0, 40.0, tmp_path, "raw")
    assert res["file"].endswith("raw_00010s.mp4") and seen["download_ranges"] == [(10.0, 40.0)]
    assert seen["format"].startswith("bv*[height<=2160]+ba")


def _rights_env(monkeypatch, tmp_path):
    monkeypatch.setattr(clips, "load_targets", lambda: [
        {"name": "Elon Musk", "channels": ["https://www.youtube.com/@tesla"], "match": ["Elon", "Musk"]},
        {"name": "60 Minutes", "channels": ["https://www.youtube.com/@60minutes"], "rights": "newsroom"},
        {"name": "TED", "channels": ["https://www.youtube.com/@TED"]}])
    monkeypatch.setattr(clips, "load_rights", lambda: {**clips.RIGHTS_DEFAULTS, "newsrooms": ["CNBC Television"],
                                                       "reuploaders": ["@KnownReposter"]})


def test_re_uploads_are_blocked_and_newsroom_footage_is_held(monkeypatch, tmp_path):
    _rights_env(monkeypatch, tmp_path)
    rc = clips.rights_check
    assert rc({"channel": "TED", "handle": "@TED"})["action"] == "allow"
    assert rc({"channel": "60 Minutes", "handle": "@60minutes"}) == {
        "status": "newsroom", "action": "review", "why": "60 Minutes: another newsroom's footage"}
    assert rc({"channel": "CNBC Television", "title": "Elon Musk full interview"})["status"] == "newsroom"
    assert rc({"channel": "Reposts", "handle": "@KnownReposter"})["action"] == "block"
    elon = {"channel": "Matt on Tesla Stock & Money", "title": "Elon Musk Just Laid Out the Next 18 Months (Full New "
            "Interview)", "description": "Elon Musk's full interview at the TomorrowX Summit."}
    assert rc(elon)["status"] == "reupload" and rc(elon)["action"] == "block"
    assert rc({"channel": "Startup Clips", "title": "Best advice", "description": "Copyright Disclaimer under "
               "Section 107: fair use"})["action"] == "block"
    # a podcast's own channel with a famous guest is not a re-upload
    assert rc({"channel": "The Neon Show", "title": "Elon Musk on hiring | Ep. 12"})["action"] == "allow"
    # make: a re-upload is refused before anything is downloaded, unless a person clears it
    monkeypatch.setattr(clips, "clips_dir", lambda: tmp_path)
    monkeypatch.setattr(clips, "ytdl", lambda job, *a, **kw: {**elon, "id": "abcdefghijk", "url": a[0]})
    with pytest.raises(clips.RightsBlocked):
        clips.new_clip("https://www.youtube.com/watch?v=abcdefghijk", None, {}, name="x")
    assert clips.read_json(tmp_path / "x" / "clip.json")["status"].startswith("blocked: ")
    d = clips.new_clip("https://www.youtube.com/watch?v=abcdefghijk", None, {"rights_ok": True}, name="y")
    assert clips.check_rights(d)["status"] == "reupload"


def test_exact_cut_lands_on_the_cut_frame_between_the_samples_ffmpeg_kept():
    import numpy as np
    from newsreels import clip_layout as cl
    assert [cl._last_frame(i, 5.0, 30) for i in (0, 1, 113)] == [2, 8, 680]   # fps=5 keeps frame 6i + 2
    diff = np.zeros(900)
    diff[680 - 1] = 50.0                 # the picture changes into frame 680 (22.667 s), shown as sample 113
    assert cl.cut_frames(diff, {113}, 5.0) == {113: 22.667}
    diff[:] = 0
    diff[675 - 1] = 50.0                 # a cut right after sample 112 (frame 674) is still sample 113's cut
    assert cl.cut_frames(diff, {113}, 5.0) == {113: 22.5}
    # the crop jumps on the cut frame even when it comes after the sample's nominal time (113 / 5 = 22.6 s)
    keys = clips.track_from_samples([[[0.2, 0.3, 0.1, 0.15]]] * 113 + [[[0.75, 0.3, 0.1, 0.15]]] * 10, {113}, 5.0,
                                    0.316, cut_times={113: 22.667})
    assert next(t for t, x in keys if abs(x - 0.8) < 0.03) == 22.667


def test_scan_keeps_shorts_listed_without_a_duration(monkeypatch):
    from datetime import date
    today = date.today().isoformat()
    monkeypatch.setitem(clips.DEFAULTS, "scan_shorts", True)
    monkeypatch.setitem(clips.DEFAULTS, "scan_format_tags", False)

    def ytdl(job, *a, **kw):
        if job == "latest":
            return {"videos": [] if a[2] == "videos" else [{"id": "s1", "url": "s1"}, {"id": "s2", "url": "s2"}]}
        return {"url": a[0], "upload_date": today, "duration": {"s1": 45, "s2": 600}[a[0]], "has_en_auto": True,
                "channel": "C", "width": 1080, "height": 1920}
    monkeypatch.setattr(clips, "ytdl", ytdl)
    monkeypatch.setattr(clips, "seen_ids", dict)
    monkeypatch.setattr(clips, "load_targets", lambda: [{"name": "A", "channels": ["c"]}])
    rows = clips.scan(days=3, per=4)
    assert [(r["url"], r["short"], r["height"]) for r in rows] == [("s1", True, 1080)]   # s2: too long for a Short


def test_logo_hold_respects_rights_ok_and_the_uploaders_own_bug():
    info = {"channel": "CNBC Television", "handle": "@CNBCtelevision"}
    rights = {"status": "newsroom", "action": "review"}
    c = {"kind": "url", "overrides": {}}
    assert "another source's logo (TomorrowX)" in clips.logo_hold("TomorrowX", info, c, rights).replace(" on screen", "")
    assert clips.logo_hold("CNBC", info, c, rights) is None                     # its own bug
    assert clips.logo_hold("TomorrowX", info, {**c, "overrides": {"rights_ok": True}}, rights) is None
    assert clips.logo_hold("TomorrowX", info, c, {"status": "official"}) is None
    assert "Uploaded by: CNBC Television (@CNBCtelevision)" in clips.uploader_note(info)
