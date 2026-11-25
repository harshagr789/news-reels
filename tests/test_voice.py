import base64
import json
import subprocess

import pytest

from newsreels import voice
from newsreels.state import Story
from newsreels.util import read_json, write_json


def _wav(seconds: float) -> bytes:
    return subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"sine=frequency=300:duration={seconds}",
                           "-ar", "24000", "-ac", "1", "-f", "wav", "-"], capture_output=True, check=True).stdout


class FakeResp:
    def __init__(self, status, body):
        self.status_code, self._body, self.text = status, body, json.dumps(body)

    def json(self):
        return self._body


@pytest.fixture
def sarvam(monkeypatch):
    calls = []

    def post(url, json=None, headers=None, timeout=None):
        calls.append(json)
        assert headers["api-subscription-key"] == "test-key"
        secs = 0.5 + 0.05 * len(json["text"].split())
        return FakeResp(200, {"request_id": "r", "audios": [base64.b64encode(_wav(secs)).decode()]})

    monkeypatch.setattr(voice, "_sarvam_key", lambda: "test-key")
    monkeypatch.setattr(voice.requests, "post", post)
    monkeypatch.setattr(voice, "provider_order", lambda: ["sarvam", "edge", "sapi"])  # Sarvam as the narrator

    def no_whisper(_):
        raise RuntimeError("offline")
    monkeypatch.setattr(voice, "whisper_words", no_whisper)  # offline: Whisper -> Vosk -> estimated
    monkeypatch.setattr(voice, "vosk_model_path", lambda: None)
    return calls


SCRIPT = {"segments": [{"text": "RBI may hike rates again."}, {"text": "Inflation hit six point one percent."},
                       {"text": "Will your EMI rise?"}]}


def test_sarvam_voice_is_cached_segmented_and_timed(tmp_path, sarvam):
    d = tmp_path / "run" / "stories" / "01_x"
    write_json(d / "story.json", {"title": "x"})
    write_json(d / "script.json", SCRIPT)
    st = Story(d)

    dur = voice.measure(SCRIPT, st.p("audio", "cache"))
    assert len(sarvam) == 3 and sarvam[0]["model"] == voice.sarvam_config()["model"]
    res = voice.make_voice(st)
    assert len(sarvam) == 3  # the voice stage reused the segments paid for by the length check
    assert res["provider"] == "sarvam" and res["timing"] == "estimated"
    data = read_json(st.p("audio", "words.json"))
    ws = data["words"]
    assert [w["text"] for w in ws] == "RBI may hike rates again. Inflation hit six point one percent. Will your EMI rise?".split()
    # each segment's words sit inside that segment's audio window, in order
    gap = voice.sarvam_config()["gap_s"]
    first_seg_end = 0.5 + 0.05 * 5
    assert max(w["end"] for w in ws if w["seg"] == 0) <= first_seg_end + 0.01
    assert min(w["start"] for w in ws if w["seg"] == 1) >= first_seg_end + gap - 0.01
    assert all(a["start"] <= b["start"] for a, b in zip(ws, ws[1:]))
    assert abs(dur - data["duration"]) < 0.3


def test_sarvam_errors_are_clear(monkeypatch):
    monkeypatch.setattr(voice.requests, "post", lambda *a, **k: FakeResp(403, {"error": {"message": "bad key"}}))
    with pytest.raises(voice.TTSError, match="rejected the API key"):
        voice._sarvam_request("hi", voice.sarvam_config(), "k")
    monkeypatch.setattr(voice.requests, "post", lambda *a, **k: FakeResp(402, {"error": {"message": "no credits"}}))
    with pytest.raises(voice.TTSError, match="credits exhausted"):
        voice._sarvam_request("hi", voice.sarvam_config(), "k")


def test_missing_key_falls_back(tmp_path, monkeypatch):
    monkeypatch.delenv("SARVAM_API_KEY", raising=False)
    monkeypatch.setattr(voice, "_sarvam_key", lambda: "")
    with pytest.raises(voice.TTSError, match="SARVAM_API_KEY is not set"):
        voice.sarvam_segments(SCRIPT, tmp_path)
    order = voice.provider_order()
    s = voice.load_settings()
    assert order[:2] == [s.get("voice.provider"), s.get("voice.fallback")] and order[-1] == "sapi"


def test_respellings_only_change_tts_text():
    assert voice.tts_text("ICRA's chief and FIIs bought; EMIs rise", "sarvam") == "Ikra's chief and F I Is bought; E M Is rise"
    assert voice.tts_text("PICRAM and ICRAX stay", "sarvam") == "PICRAM and ICRAX stay"
    assert voice.spoken_text({"segments": [{"text": "GDP grew."}]}, "kokoro") == "G D P grew."
    # ElevenLabs has its own table: no letter-by-letter initialisms; IPA names only on v4
    assert voice.tts_text("ICRA's CEO and FIIs met Raheja's team.", "elevenlabs", "eleven_v4") == \
        "Ikra's CEO and FIIs met /rəˈheːdʒɑːz/ team."
    assert voice.tts_text("ICRA's CEO met Raheja.", "elevenlabs", "eleven_multilingual_v2") == "Ikra's CEO met Raheja."
    # the director's per-story IPA wins over the table; slashes in it are tolerated
    assert voice.tts_text("Raheja and Sindarov", "elevenlabs", "eleven_v4", {"Sindarov": "/sɪnˈdɑːrəf/",
                                                                           "Raheja": "rəˈɦeːdʒaː"}) == \
        "/rəˈɦeːdʒaː/ and /sɪnˈdɑːrəf/"


def test_pronunciation_flags_ignore_near_misses_numbers_and_known_names(monkeypatch, tmp_path):
    script = {"segments": [{"text": "Jio rose twenty one percent past Skyroot and borrowers."}]}
    heard = [{"text": t, "start": i * 0.3, "end": i * 0.3 + 0.25} for i, t in enumerate(
        "Geo rose 21% past Skyroad and potholes.".split())]
    monkeypatch.setattr(voice, "whisper_words", lambda p: heard)
    monkeypatch.setattr(voice, "sarvam_heard", lambda p: None)
    p = tmp_path / "a.wav"
    p.write_bytes(_wav(3.0))
    _, method, heard_txt, flags = voice.segment_word_times(script, [p], [(0.0, 3.0)])
    assert method == "whisper" and heard_txt[0].startswith("Geo rose")
    assert flags == ["borrowers"]  # Jio (heard_ok), number words and Skyroot~Skyroad are not flagged
    # Sarvam's recogniser, when available, judges pronunciation; split words ("Chat GPT") still match
    script = {"segments": [{"text": "ChatGPT and Kejriwal and borrowers."}]}
    monkeypatch.setattr(voice, "sarvam_heard", lambda p: "Chat GPT and Kejriwal and potholes.")
    _, _, heard_txt, flags = voice.segment_word_times(script, [p], [(0.0, 3.0)])
    assert heard_txt[0].startswith("Chat GPT") and flags == ["borrowers"]
    from newsreels.themes import story_theme
    assert story_theme({"theme": "politics", "area": "AI/Tech", "title": "US chip rules"}) == "ai"
    assert story_theme({"theme": "tech", "area": "AI/Tech"}) == "tech"
    mixed = "Top news for Indian audiences: politics, markets, sports, tech and AI"
    assert story_theme({"theme": "sports", "area": mixed}) == "sports"      # a mixed run keeps each story's theme
    assert story_theme({"theme": "politics", "area": mixed}) == "politics"
    assert story_theme({"theme": "politics", "area": "Sports: Indian cricket first"}) == "sports"


def test_theme_picks_voice_and_pace(tmp_path, sarvam):
    from newsreels.themes import classify, story_theme
    assert classify("Sensex, Nifty rally to 9-month highs on FII inflows") == "finance"
    assert classify("Kohli century as India win the T20 series") == "sports"
    assert classify("Lok Sabha passes bill amid opposition protest") == "politics"
    assert classify("OpenAI releases new GPT model") == "ai"
    assert story_theme({"title": "Rain in Delhi", "theme": "sports"}) == "sports"
    assert story_theme({"title": "Rain in Delhi", "theme": "weather"}) == "other"

    d = tmp_path / "run" / "stories" / "01_x"
    write_json(d / "story.json", {"title": "India clinch T20 series", "theme": "sports"})
    write_json(d / "script.json", SCRIPT)
    res = voice.make_voice(Story(d))
    narrator = voice.sarvam_config()
    assert res["theme"] == "sports" and narrator["speaker"] in res["voice"]
    assert {c["speaker"] for c in sarvam} == {narrator["speaker"]} and {c["pace"] for c in sarvam} == {narrator["pace"]}
    # one narrator, at natural speed, for every theme
    assert all(voice.sarvam_config(t) == narrator for t in ("sports", "politics", "ai", "finance", "other"))
    assert narrator["pace"] == 1.0


def test_kokoro_reads_the_whole_script_in_one_take(tmp_path, monkeypatch):
    import sys, types
    import numpy as np
    takes = []

    class FakeKokoro:
        def __init__(self, *a):
            pass

        def create(self, text, voice, speed, lang):
            takes.append(text)
            return np.zeros(int(24000 * 0.05 * len(text.split())), dtype="float32"), 24000

    monkeypatch.setitem(sys.modules, "kokoro_onnx", types.SimpleNamespace(Kokoro=FakeKokoro))
    monkeypatch.setattr(voice, "_kokoro_model", None)
    monkeypatch.setattr(voice, "kokoro_config", lambda: {"model": str(tmp_path / "m.onnx"), "voices": str(tmp_path / "v.bin"),
                                                         "voice": "af_heart", "speed": 0.92, "lang": "en-us"})
    (tmp_path / "m.onnx").write_bytes(b"x"); (tmp_path / "v.bin").write_bytes(b"x")
    monkeypatch.setattr(voice, "provider_order", lambda: ["kokoro", "edge", "sapi"])
    monkeypatch.setattr(voice, "whisper_words", lambda p: [{"text": w, "start": i * 0.25, "end": i * 0.25 + 0.2}
                                                            for i, w in enumerate(voice.spoken_text(SCRIPT, "kokoro").split())])
    d = tmp_path / "run" / "stories" / "01_x"
    write_json(d / "story.json", {"title": "x"})
    write_json(d / "script.json", SCRIPT)
    st = Story(d)
    voice.measure(SCRIPT, st.p("audio", "cache"))
    res = voice.make_voice(st)
    assert len(takes) == 1 and takes[0] == voice.spoken_text(SCRIPT, "kokoro")  # one take, reused by the voice stage
    assert res["provider"] == "kokoro" and "af_heart" in res["voice"] and res["timing"] == "engine"
    ws = read_json(st.p("audio", "words.json"))["words"]
    assert [w["seg"] for w in ws][-1] == 2 and all(a["start"] <= b["start"] for a, b in zip(ws, ws[1:]))


def test_external_take_is_used_and_elevenlabs_needs_a_key(tmp_path, monkeypatch):
    d = tmp_path / "run" / "stories" / "01_x"
    write_json(d / "story.json", {"title": "x"})
    write_json(d / "script.json", SCRIPT)
    st = Story(d)
    st.p("audio").mkdir(parents=True)
    st.p("audio", "voice_external.mp3").write_bytes(_wav(3.0))
    write_json(st.p("audio", "voice_external.json"), {"voice": "elevenlabs / Adarsh"})  # metadata, not audio
    monkeypatch.setattr(voice, "provider_order", lambda: ["elevenlabs", "sapi"])
    monkeypatch.setattr(voice, "whisper_words", lambda p: [{"text": w, "start": i * 0.2, "end": i * 0.2 + 0.15}
                                                            for i, w in enumerate(voice.spoken_text(SCRIPT).split())])
    res = voice.make_voice(st)
    assert res["provider"] == "external" and res["voice"] == "elevenlabs / Adarsh"
    monkeypatch.setattr(voice, "_elevenlabs_key", lambda: "")
    with pytest.raises(voice.TTSError, match="ELEVENLABS_API_KEY is not set"):
        voice.elevenlabs_audio("hi", tmp_path)


# ------------------------------------------------------------------ ElevenLabs: engine timing, delivery, QA
def _alignment(text: str, step: float = 0.06, stop_pause: float = 0.4, pause_after: str | None = None) -> dict:
    """Fake /with-timestamps alignment: every character takes `step`; sentence ends (and `pause_after`) add a pause."""
    chars, st, en, t = [], [], [], 0.0
    for i, c in enumerate(text):
        chars.append(c)
        st.append(round(t, 3))
        t += step
        en.append(round(t, 3))
        if c in ".!?" and i + 1 < len(text):
            t += stop_pause
        if pause_after and text[:i + 1].endswith(pause_after):
            t += 0.9
    return {"characters": chars, "character_start_times_seconds": st, "character_end_times_seconds": en}


def test_speakable_rules():
    sp = voice.speakable
    assert sp("India made 287/6 (49.3 ov).") == "India made 287 for 6 in 49 point three overs."
    assert sp("after 18.4 overs") == "after 18 point four overs"
    assert sp("open 24/7, 50/50 call") == "open twenty-four seven, 50/50 call"  # not cricket scores
    assert sp("a ₹500 crore deal") == "a 500 crore rupees deal"
    assert sp("₹2.5 lakh crore and Rs 500 and ₹40 cr") == "2 point five lakh crore rupees and 500 rupees and 40 crore rupees"
    assert sp("$3.2 billion, $1") == "3 point two billion dollars, 1 dollar"
    assert sp("salary of 1,20,000 and 10,00,000 and 120,000") == \
        "salary of 1 lakh 20 thousand and 10 lakh and 120,000"
    assert sp("up 6.1% and 5 %") == "up 6 point one percent and 5 percent"
    assert sp("1st, 2nd, 23rd and 40th") == "first, second, twenty-third and fortieth"
    assert sp("on 12-10-2026") == "on twelfth October 2026"   # day first; the score rule must not touch dates
    assert sp("on 12 Oct 2026 and Oct 3") == "on twelfth October 2026 and October third"
    assert sp("FY26 and FY2025-26, Q3FY26 and Q4") == "F Y twenty-six and F Y twenty-five twenty-six, Q three F Y twenty-six and Q four"
    assert sp("at 10.30 am IST") == "at 10:30 a.m. Indian Standard Time"
    assert sp("Pakistan A beat India A. The A team") == "Pakistan-A beat India-A. The A team"
    assert sp("India vs Australia & England, 3-1") == "India versus Australia and England, three-one"
    assert sp("It rose — to a record") == "It rose, to a record"                       # other engines: comma
    assert sp("It rose — to a record", keep_dash=True) == "It rose — to a record"     # v4: a beat before the payoff
    assert voice.tts_text("It rose — again", "elevenlabs", "eleven_v4") == "It rose — again"
    assert voice.tts_text("It rose — again", "elevenlabs", "eleven_multilingual_v2") == "It rose, again"


def test_engine_timing_maps_script_words_through_a_different_tts_text():
    script = {"segments": [{"text": "Raheja's India made 287/6 to finish fifth."},
                           {"text": "Fans cheered — loudly, in Gurugram."}]}
    seg_texts = ["Raheja's India made 287/6 to finish FIFTH.", "Fans cheered — loudly, in Gurugram."]
    cfg = dict(voice.elevenlabs_config(), model="eleven_v4")
    text = voice.elevenlabs_tts_text(seg_texts, cfg, "serious")
    assert text.startswith("[serious] /rəˈheːdʒɑːz/ India made 287 for 6 to finish FIFTH.") and "/ˈɡʊrʊɡrɑːm/" in text
    tw = voice.engine_words(_alignment(text))
    assert [w["text"] for w in tw][:2] == ["/rəˈheːdʒɑːz/", "India"]          # the tag is not a word
    assert any(w["text"] == "cheered—" for w in tw)                           # a lone dash rides on its word
    tokens = voice.script_tokens(script)
    ws = voice.map_tokens(tokens, tw, 20.0)
    assert [w["text"] for w in ws] == [t["text"] for t in tokens] and [w["seg"] for w in ws] == [t["seg"] for t in tokens]
    by = {w["text"]: w for w in ws}
    tws = {w["text"]: w for w in tw}
    assert by["India"]["start"] == tws["India"]["start"] and by["fifth."]["start"] == tws["FIFTH."]["start"]
    assert by["Raheja's"]["start"] == tws["/rəˈheːdʒɑːz/"]["start"]
    # "287/6" covers "287 for 6"
    assert by["287/6"]["start"] == tws["287"]["start"] and by["287/6"]["end"] == tws["6"]["end"]
    assert by["Gurugram."]["end"] == tws["/ˈɡʊrʊɡrɑːm/."]["end"]
    assert all(a["start"] <= b["start"] and a["start"] < a["end"] for a, b in zip(ws, ws[1:]))
    assert by["Fans"]["start"] > by["fifth."]["end"] + 0.3                     # the sentence pause stays a pause
    # the v2 fallback config: no tag, no IPA, no em dash; style/speed only sent to v2-type models
    v2 = dict(cfg, model="eleven_multilingual_v2")
    assert voice.elevenlabs_tts_text(seg_texts, v2, "serious").startswith("Raheja's India made 287 for 6")
    assert set(voice.voice_settings(v2)) == {"stability", "similarity_boost", "style", "speed"}
    assert set(voice.voice_settings(cfg)) == {"stability", "similarity_boost"}


def test_timing_qa_finds_mid_sentence_pauses_and_names_not_heard():
    text = "Javokhir Sindarov beat the champion. Fans cheered."
    tw = voice.engine_words(_alignment(text, pause_after="beat"))
    qa = voice.timing_qa(tw, 7)
    assert [m["after"] for m in qa["mid_pauses"]] == ["beat"] and qa["longest_mid_pause_s"] > 0.6
    assert qa["sentence_pause_median_s"] >= 0.39 and 0 < qa["silence_ratio"] < 1
    names = voice.name_tokens({"segments": [{"text": text}, {"text": "The BCCI and Tilak Varma's side won."}]})
    assert names == ["Javokhir", "Sindarov", "Fans", "Tilak", "Varma"]         # no initialisms or sentence starters
    assert voice.misheard_names(names, "Yavakar Sindarov beat the champion. Fans cheered. Tilakwama's side") == \
        ["Javokhir", "Tilak", "Varma"]
    assert voice.misheard_names(["Sindarov", "Deepika"], "Sindarov's win, Deepika") == []
    assert voice.serious(dict(qa, misheard=[])) and not voice.serious({"wpm": 160, "misheard": [], "longest_mid_pause_s": 0.4})
    # with the audio analysed, pauses are the real silences (a gap the alignment invents is not a pause)
    tw = voice.engine_words(_alignment(text, pause_after="beat"))
    beat = next(w for w in tw if w["text"] == "beat")
    qa = voice.timing_qa(tw, 7, silences=[(0.0, 0.3), (beat["end"] + 0.1, beat["end"] + 0.3)])
    assert qa["mid_pauses"] == [] and qa["sentence_pause_median_s"] == 0.0
    qa = voice.timing_qa(tw, 7, silences=[(beat["end"], beat["end"] + 0.8), (tw[4]["end"], tw[4]["end"] + 0.5)])
    assert [m["after"] for m in qa["mid_pauses"]] == ["beat"] and qa["sentence_pause_median_s"] == 0.5


def _story(tmp_path, script):
    d = tmp_path / "run" / "stories" / "01_x"
    write_json(d / "story.json", {"title": "x", "theme": "sports"})
    write_json(d / "script.json", script)
    return Story(d)


@pytest.fixture
def eleven(monkeypatch):
    calls = []

    class Resp(FakeResp):
        headers = {"request-id": "req", "character-cost": "10"}

    def post(url, json=None, params=None, headers=None, timeout=None):
        calls.append(json)
        assert url.endswith("/with-timestamps") and headers["xi-api-key"] == "k"
        al = _alignment(json["text"], pause_after="beat" if len(calls) == 1 else None)
        dur = al["character_end_times_seconds"][-1] + 0.3
        return Resp(200, {"audio_base64": base64.b64encode(_wav(dur)).decode(), "alignment": al,
                          "normalized_alignment": al})

    def heard(audio, prompt=None):  # take 1 mishears the name, take 2 says it right
        meta = read_json(audio.with_suffix(".json"))
        first = meta["seed"] == voice.take_seed(meta["text"])
        said = {"/dʒɑvɔˈxiːr/": "Yavakar" if first else "Javokhir", "/sɪnˈdɑːrəf/": "Sindarov"}
        assert prompt and "Javokhir" in prompt
        return [dict(w, text=said.get(w["text"], w["text"])) for w in voice.engine_words(meta["alignment"])]

    monkeypatch.setattr(voice, "_elevenlabs_key", lambda: "k")
    monkeypatch.setattr(voice.requests, "post", post)
    monkeypatch.setattr(voice, "whisper_words", heard)
    monkeypatch.setattr(voice, "provider_order", lambda: ["elevenlabs", "sapi"])
    return calls


ESCRIPT = {"segments": [{"text": "Javokhir Sindarov beat the champion in 41 moves."},
                        {"text": "He is the youngest winner — at nineteen."}]}


def test_elevenlabs_measure_estimates_then_reuses_the_real_take(tmp_path, eleven):
    st = _story(tmp_path, ESCRIPT)
    dur, kind = voice.measure_ex(ESCRIPT, st.p("audio", "cache"))
    assert kind == "estimate" and 4 < dur < 9 and eleven == []                # nothing paid for the length check
    long = {"segments": [{"text": " ".join(["Sindarov beat the champion in Chennai."] * 12)}]}
    assert 25 < voice.estimate_seconds(long) < 35                             # ~70 words: a 24-32 s reel
    v2 = dict(voice.elevenlabs_config(), model="eleven_multilingual_v2")
    assert voice.estimate_seconds(long, v2) > voice.estimate_seconds(long) + 5  # the old voice is much slower
    voice.make_voice(st)
    dur2, kind2 = voice.measure_ex(ESCRIPT, st.p("audio", "cache"))
    assert kind2 == "take" and abs(dur2 - read_json(st.p("audio", "words.json"))["duration"]) < 0.2


def test_elevenlabs_take_is_engine_timed_checked_and_retried_once(tmp_path, eleven):
    st = _story(tmp_path, ESCRIPT)
    write_json(st.p("audio", "delivery.json"), {
        "script_hash": voice.script_hash(ESCRIPT), "tone": "upbeat", "notes": "x",
        "segments": [{"seg": 0, "text": "Javokhir Sindarov beat the CHAMPION in 41 moves."},
                     {"seg": 1, "text": "He is the youngest winner — at nineteen."}],
        "names": {"Sindarov": "sɪnˈdɑːrəf"}})
    res = voice.make_voice(st)
    assert len(eleven) == 2 and eleven[0]["text"] == eleven[1]["text"] and eleven[0]["seed"] != eleven[1]["seed"]
    body = eleven[0]
    assert body["model_id"] == "eleven_v4" and set(body["voice_settings"]) == {"stability", "similarity_boost"}
    assert body["text"].startswith("[upbeat] /dʒɑvɔˈxiːr/ /sɪnˈdɑːrəf/ beat the CHAMPION in 41 moves.")
    data = read_json(st.p("audio", "words.json"))
    assert data["timing"] == "engine" and data["delivery"] is True and data["tts_text"] == body["text"]
    assert [t["chosen"] for t in data["takes"]] == [False, True]               # the take that says the name right
    assert data["takes"][0]["issues"] and data["qa"]["misheard"] == [] and data["possibly_mispronounced"] == []
    assert [w["text"] for w in data["words"]] == [t["text"] for t in voice.script_tokens(ESCRIPT)]
    assert all(a["start"] <= b["start"] for a, b in zip(data["words"], data["words"][1:]))
    assert data["words"][-1]["end"] <= data["duration"] and res["wpm"] == data["qa"]["wpm"]
    voice.make_voice(st)
    assert len(eleven) == 2                                                    # both takes cached: nothing paid again


def test_delivery_is_used_only_for_this_script_and_its_words(tmp_path):
    ad = tmp_path
    good = {"script_hash": voice.script_hash(ESCRIPT), "tone": "serious", "names": {},
            "segments": [{"seg": 0, "text": "Javokhir Sindarov beat the CHAMPION, in 41 moves."},
                         {"seg": 1, "text": "He is the youngest winner... at nineteen."}]}
    write_json(ad / "delivery.json", good)
    d, note = voice.load_delivery(ad, ESCRIPT)
    assert d and not note
    write_json(ad / "delivery.json", dict(good, script_hash="0" * 16))
    d, note = voice.load_delivery(ad, ESCRIPT)
    assert d is None and "another script version" in note
    bad = dict(good, segments=[{"seg": 0, "text": "Javokhir Sindarov crushed the CHAMPION in 41 moves."},
                               {"seg": 1, "text": "[excited] He is the YOUNGEST WINNER at nineteen?"}])
    probs = voice._delivery_problems(ESCRIPT, bad)
    assert any("words differ" in p for p in probs) and any("tags" in p for p in probs)
    assert any("more than one CAPS" in p for p in probs) and any("'?' added" in p for p in probs)
    write_json(ad / "delivery.json", bad)
    assert voice.load_delivery(ad, ESCRIPT)[0] is None
    assert voice.load_delivery(tmp_path / "none", ESCRIPT) == (None, "")


def test_qa_score_prefers_fewer_misheard_names_then_pauses_then_pace():
    qc = voice.qa_config()
    a = {"misheard": ["Raheja"], "mid_pauses": [], "wpm": 160}
    b = {"misheard": [], "mid_pauses": [{"gap_s": 0.9}, {"gap_s": 0.7}], "wpm": 125}
    assert voice.qa_score(a, qc) == 3 and voice.qa_score(b, qc) == 3
    assert voice.qa_score({"misheard": [], "mid_pauses": [{"gap_s": 0.5}], "wpm": 140}, qc) == 0


def test_engine_timing_is_snapped_to_heard_words_but_survives_a_skipped_sentence():
    w = lambda t, s: {"text": t, "start": s, "end": s + 0.2}  # noqa: E731
    engine = [w("China.", 1.0), w("Next", 2.0), w("comes", 2.4), w("/dʒəˈpɑːn/", 2.8), w("in", 3.2),
              w("Delhi.", 3.6), w("Fans", 5.0), w("cheered.", 5.4)]
    heard = [{"text": t, "start": s, "end": s + 0.3} for t, s in
             [("China.", 1.0), ("Next", 1.6), ("comes", 2.0), ("Japan", 2.3), ("in", 2.8), ("Delhi.", 3.2),
              ("cheered.", 7.0)]]  # "Fans" not heard; "cheered" far off (a wrong match) is ignored
    out, n = voice.refine_with_asr(engine, heard)
    st = {x["text"]: x["start"] for x in out}
    assert n == 5 and st["Next"] == 1.6 and st["in"] == 2.8 and st["China."] == 1.0
    assert st["/dʒəˈpɑːn/"] == 2.4                        # unmatched word moves with its neighbours (-0.4)
    assert st["Fans"] == 4.6 and st["cheered."] == 5.0    # after the last anchor: same shift, not the far match
    assert all(a["start"] <= b["start"] and a["end"] <= b["start"] + 1e-9 for a, b in zip(out, out[1:]))
    assert voice.refine_with_asr(engine, []) == (engine, 0)
    closed = voice.close_gaps(engine[:3], [(1.5, 1.9)])
    assert [x["end"] for x in closed] == [1.5, 2.4, 2.6]   # silence after "China.", "Next" runs into "comes"
