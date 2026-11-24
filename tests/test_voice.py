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

    monkeypatch.setenv("SARVAM_API_KEY", "test-key")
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
    assert voice.tts_text("ICRA's chief and FIIs bought; EMIs rise") == "Ikra's chief and F I Is bought; E M Is rise"
    assert voice.tts_text("PICRAM and ICRAX stay") == "PICRAM and ICRAX stay"
    assert voice.spoken_text({"segments": [{"text": "GDP grew."}]}) == "G D P grew."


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
                                                            for i, w in enumerate(voice.spoken_text(SCRIPT).split())])
    d = tmp_path / "run" / "stories" / "01_x"
    write_json(d / "story.json", {"title": "x"})
    write_json(d / "script.json", SCRIPT)
    st = Story(d)
    voice.measure(SCRIPT, st.p("audio", "cache"))
    res = voice.make_voice(st)
    assert len(takes) == 1 and takes[0] == voice.spoken_text(SCRIPT)  # one take, reused by the voice stage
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
