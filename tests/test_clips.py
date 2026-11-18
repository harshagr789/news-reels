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
    assert [c["text"] for c in out] == ["c"]
    assert out[0]["start"] == 3.6


def test_headline_quotes_keep_apostrophes_and_must_be_verbatim(monkeypatch):
    assert clips.headline_quotes("‘We’re at the start of it’: Jensen Huang on AI") == ["We’re at the start of it"]
    words = [_w(t, i * 0.5, i * 0.5 + 0.4) for i, t in enumerate(
        "So I think we're at the start of it and every company will build one.".split())]
    m = {"start": 0, "end": 7.5, "headline": "‘We’re at the start of it’: Jensen Huang on AI factories",
         "quote": "every company will build one", "caption": "x" * 60, "hashtags": []}
    monkeypatch.setitem(clips.DEFAULTS, "min_s", 5)
    assert clips.check_moment(m, words, 100) == []
    bad = {**m, "headline": "‘Every firm will build AI factories’: Jensen Huang on what comes next"}
    assert any("not word for word" in e for e in clips.check_moment(bad, words, 100))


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
    assert st == 0.0 and abs(en - (7 * 0.3 + 0.25 + clips.DEFAULTS["tail_s"])) < 1e-6  # ends after "study."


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


def test_cover_is_a_frame_with_the_speaker_under_the_headline():
    face = [[0.4, 0.3, 0.1, 0.15]]
    samples = [[]] * 4 + [face] * 20                     # a title card for 0.8 s, then the speaker
    scenes = [[0.0, 4.8, "crop"]]
    assert clips.cover_frame(samples, scenes, fps=5, until=3.4, out_fps=30) == 24   # 0.8 s
    assert clips.cover_frame([[]] * 20, scenes, fps=5, until=3.4, out_fps=30) == 0  # no face: first frame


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


def test_consensus_takes_the_captions_word_for_a_single_mishearing():
    heard = [_w(t, i, i + .5) for i, t in enumerate("regulate this gene 290,000 base hairs away. Totally".split())]
    ref = [_w(t, i, i + .5) for i, t in enumerate("regulate this gene 290,000 base pairs away. totally".split())]
    assert [w["text"] for w in clips.consensus_fix(heard, ref)] == \
        ["regulate", "this", "gene", "290,000", "base", "pairs", "away.", "Totally"]
    other = [_w(t, i, i + .5) for i, t in enumerate("regulate this gene 290,000 base camp away.".split())]
    assert clips.consensus_fix(heard, other)[5]["text"] == "hairs"  # not similar: whisper's word stays
