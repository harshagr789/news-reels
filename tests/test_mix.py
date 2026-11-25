"""Final mix: master loudnorm parsing, the shared music ducking curve, and the audio QC warnings."""
from pathlib import Path

from newsreels import audio_assets, qc, render

LOUDNORM_LOG = """[Parsed_loudnorm_0 @ 0000] 
{
	"input_i" : "-16.62",
	"input_tp" : "-4.10",
	"input_lra" : "4.00",
	"input_thresh" : "-26.90",
	"output_i" : "-14.02",
	"output_tp" : "-1.50",
	"output_lra" : "3.90",
	"output_thresh" : "-24.30",
	"normalization_type" : "linear",
	"target_offset" : "0.02"
}
"""

EBUR_LOG = """[Parsed_ebur128_0 @ 0000] t: 33.0  TARGET:-23 LUFS    M: -40.1 S: -30.2     I: -70.0 LUFS
[Parsed_ebur128_0 @ 0000] Summary:

  Integrated loudness:
    I:         -14.1 LUFS
    Threshold: -24.3 LUFS

  Loudness range:
    LRA:         4.2 LU
    Threshold: -34.4 LUFS
    LRA low:   -17.0 LUFS
    LRA high:  -12.8 LUFS

  True peak:
    Peak:       -1.3 dBFS
"""


def test_loudnorm_json_and_ebur128_summary_are_parsed():
    m = render._loudnorm_json("frame=1\n" + LOUDNORM_LOG + "\nsize=N/A")
    assert m["input_i"] == "-16.62" and m["normalization_type"] == "linear"
    assert render._loudnorm_json("no json here") == {}
    # the per-frame "I: -70.0" lines before the summary must not be read as the result
    assert qc.parse_ebur128(EBUR_LOG) == {"I": -14.1, "LRA": 4.2, "TP": -1.3}
    assert qc.parse_ebur128("") == {"I": None, "LRA": None, "TP": None}


def test_master_failure_keeps_the_reel_and_records_the_error(tmp_path, monkeypatch):
    reel = tmp_path / "reel.mp4"
    reel.write_bytes(b"x" * 5000)

    class P:
        returncode, stderr = 1, "Invalid data found when processing input"
    monkeypatch.setattr(render.subprocess, "run", lambda *a, **k: P())
    res = render.master_audio(reel, log=lambda m: None)
    assert "error" in res and reel.read_bytes() == b"x" * 5000
    assert (tmp_path / "reel.master.json").exists()


def test_music_curve_ducks_under_speech_and_swells_on_the_end_card():
    tl = {"duration": 12.0, "narrationEnd": 10.0, "speech": [[0.0, 4.0], [5.0, 9.0]],
          "music": {"volume": 0.3, "duck": 0.12, "ramp": 0.25, "tail": 1.4}}
    assert abs(render.music_gain(tl, 2.0) - 0.12) < 1e-9          # under speech
    assert abs(render.music_gain(tl, 4.1) - 0.12) < 1e-9          # 0.1 s hold after the span
    assert abs(render.music_gain(tl, 4.5) - 0.3) < 1e-9           # full level in the pause
    mid = render.music_gain(tl, 4.2)                               # on the ramp, continuous
    assert 0.12 < mid < 0.3
    assert abs(render.music_gain(tl, 10.5) - 0.3 * 1.4) < 1e-9    # closing card
    assert render.music_gain(tl, 12.0) == 0                       # faded out


def test_music_staging_gain_reaches_reference_without_clipping():
    assert audio_assets.music_gain_db(-14.9, -1.0, -16) == -1.1
    assert audio_assets.music_gain_db(-20.0, -2.0, -16) == 1.0     # peak ceiling -1 dBTP limits the boost
    assert audio_assets.music_gain_db(None, None, -16) == 0.0


def test_speech_without_captions_is_found():
    log = ("[silencedetect] silence_start: 4.2\n[silencedetect] silence_end: 4.6 | silence_duration: 0.4\n"
           "[silencedetect] silence_start: 12.0\n")
    speech = qc.speech_from_silencedetect(log, 13.0)
    assert speech == [[0.0, 4.2], [4.6, 12.0]]
    words = [{"start": 0.1, "end": 0.5}, {"start": 0.6, "end": 4.1}, {"start": 4.7, "end": 7.0},
             {"start": 10.6, "end": 11.9}]
    assert qc.uncaptioned_speech(speech, words) == [[7.3, 10.3]]
    assert qc.uncaptioned_speech(speech, words + [{"start": 8.0, "end": 9.5}]) == []
    # a lost sentence is several short phrases with pauses between them: one stretch, not three short ones
    phrases = [[22.75, 24.27], [24.7, 26.02], [26.99, 27.56]]
    assert qc.uncaptioned_speech(phrases, [{"start": 21.4, "end": 21.66}]) == [[22.75, 27.56]]


def test_mix_warnings_are_advisory_and_specific():
    cfg = {"lufs_tolerance": 1.0, "max_true_peak": -0.5, "min_voice_margin_db": 12}
    ok = qc.mix_warnings({"I": -14.2, "TP": -1.2}, {"margin_db": 18.5}, [], -14, cfg)
    assert ok == []
    bad = qc.mix_warnings({"I": -16.6, "TP": -0.2}, {"margin_db": 9.0}, [[22.7, 26.0]], -14, cfg)
    assert len(bad) == 4
    assert any("-16.6 LUFS" in w for w in bad) and any("true peak" in w for w in bad)
    assert any("9.0 dB under the voice" in w for w in bad) and any("22.7-26.0s" in w for w in bad)
    # a voice that does not fit the voice-over (dropped audio) is reported as such, not as loud music
    off = qc.mix_warnings({"I": -14.0, "TP": -1.5}, {"margin_db": -13.0, "voice_gain": 0.27}, [], -14, cfg)
    assert len(off) == 1 and "does not line up" in off[0]
