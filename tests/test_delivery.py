import json

from newsreels import delivery, pipeline
from newsreels.agent import AgentResult
from newsreels.state import Story
from newsreels.util import read_json, write_json
from newsreels.validate import delivery_problems, script_hash

SCRIPT = {"segments": [
    {"role": "hook", "text": "India's women's hockey team has reached fifth in the world rankings, its highest ever."},
    {"role": "beat", "text": "The rise followed a 6-2 win over China in Bhopal, led by Deepika."},
    {"role": "beat", "text": "The BJP government says it will reward the"},
    {"role": "outro", "text": "players before the final against Japan."}]}


def good() -> dict:
    return {"tone": "upbeat", "segments": [
        {"seg": 0, "text": "India's women's hockey team has reached FIFTH in the world rankings — its highest ever."},
        {"seg": 1, "text": "The rise followed a 6-2 win over China in Bhopal, led by Deepika."},
        {"seg": 2, "text": "The BJP government says it will reward the"},
        {"seg": 3, "text": "players before the FINAL against Japan."}],
        "names": {"Deepika": "ˈdiːpɪkaː"}, "notes": "record: upbeat"}


def with_text(seg: int, text: str, **kw) -> dict:
    d = good()
    d["segments"][seg]["text"] = text
    d.update(kw)
    return d


def test_valid_delivery_passes_and_initialisms_are_not_emphasis():
    assert delivery_problems(SCRIPT, good()) == []
    assert delivery_problems(SCRIPT, {**good(), "script_hash": script_hash(SCRIPT)}) == []


def test_words_must_match_the_script():
    d = with_text(1, "The rise followed a six to two win over China in Bhopal, led by Deepika.")
    assert any("exactly the script's, in order" in p for p in delivery_problems(SCRIPT, d))
    d = with_text(3, "players before the big final against Japan.")
    assert any("'-' -> 'big'" in p for p in delivery_problems(SCRIPT, d))
    d = with_text(1, "The rise followed a 6 — 2 win over China in Bhopal, led by Deepika.")
    assert any("exactly the script's, in order" in p for p in delivery_problems(SCRIPT, d))


def test_caps_limits_per_segment_and_reel():
    d = with_text(0, "India's women's hockey team has REACHED FIFTH in the world rankings, its highest ever.")
    assert any("at most one word in CAPS per segment" in p for p in delivery_problems(SCRIPT, d))
    d = good()
    d["segments"][1]["text"] = "The rise followed a 6-2 WIN over China in Bhopal, led by Deepika."
    d["segments"][2]["text"] = "The BJP government says it will REWARD the"
    assert any("at most 3 CAPS words per reel" in p for p in delivery_problems(SCRIPT, d))
    d = with_text(1, "The rise followed a 6-2 win over China in Bhopal, led by DEEPIKA.")
    assert any("has an IPA pronunciation" in p for p in delivery_problems(SCRIPT, d))


def test_only_newsreader_punctuation_and_no_tags():
    probs = delivery_problems(SCRIPT, with_text(3, "players before the final against Japan!"))
    assert any("only commas, full stops" in p and "!" in p for p in probs)
    probs = delivery_problems(SCRIPT, with_text(3, "players before the final against Japan?"))
    assert any("'?' only where" in p for p in probs)
    probs = delivery_problems(SCRIPT, with_text(0, "[excited] India's women's hockey team has reached fifth in the "
                                                    "world rankings, its highest ever."))
    assert any("no audio tags" in p for p in probs)
    d = with_text(0, "India's women's hockey team — has reached fifth — in the world rankings, its highest ever.")
    assert any("one em dash per segment" in p for p in delivery_problems(SCRIPT, d))
    d = good()
    d["segments"][0]["text"] = "India's women's hockey team has reached fifth in the world rankings... its highest ever."
    d["segments"][1]["text"] = "The rise followed a 6-2 win over China in Bhopal... led by Deepika."
    assert any("'...' at most once" in p for p in delivery_problems(SCRIPT, d))


def test_structure_tone_and_names():
    assert any("tone must be" in p for p in delivery_problems(SCRIPT, {**good(), "tone": "excited"}))
    d = good()
    d["segments"] = d["segments"][:3]
    assert any("one entry per script segment" in p for p in delivery_problems(SCRIPT, d))
    d = good()
    d["segments"][1]["seg"] = 2
    assert any("segment 2: must be" in p for p in delivery_problems(SCRIPT, d))
    probs = delivery_problems(SCRIPT, {**good(), "names": {"Raheja": "rəˈɦeːdʒɑː", "Bhopal": "/bʱoːˈpaːl/",
                                                            "Japan": " "}})
    assert any("'Raheja' is not written that way" in p for p in probs)
    assert any("'Bhopal': write the IPA without slashes" in p for p in probs)
    assert any("'Japan' needs an IPA" in p for p in probs)
    assert any("does not match" in p for p in delivery_problems(SCRIPT, {**good(), "script_hash": "x"}))
    assert any("marked this delivery as invalid" in p for p in delivery_problems(SCRIPT, {**good(), "problems": ["x"]}))


def _story(tmp_path) -> Story:
    d = tmp_path / "run" / "stories" / "01_s"
    write_json(d / "story.json", {"title": "hockey", "theme": "sports"})
    write_json(d / "script.json", SCRIPT)
    return Story(d)


def _agent(drafts: list, calls: list):
    def fake(prompt, **kw):
        calls.append((kw.get("name"), prompt))
        d = drafts.pop(0)
        if d is not None:
            (kw["cwd"] / "audio" / "delivery.draft.json").write_text(json.dumps(d, ensure_ascii=False),
                                                                    encoding="utf-8")
        return AgentResult(0, False, "sid", kw["log"], 1.0)
    return fake


def test_make_delivery_writes_hash_and_reuses_it(tmp_path, monkeypatch):
    st, calls = _story(tmp_path), []
    monkeypatch.setattr(delivery, "run_agent", _agent([{**good(), "script_hash": "agent-made"}], calls))
    res = delivery.make_delivery(st)
    out = read_json(st.p("audio", "delivery.json"))
    assert out["script_hash"] == script_hash(SCRIPT) and delivery_problems(SCRIPT, out) == []
    assert res["tone"] == "upbeat" and res["emphasis"] == ["FIFTH", "FINAL"] and res["names"] == ["Deepika"]
    assert "6-2 win" in calls[0][1] and not st.p("audio", "delivery.draft.json").exists()
    assert delivery.make_delivery(st)["reused"] is True and len(calls) == 1
    write_json(st.p("script.json"), {"segments": SCRIPT["segments"][:3] + [{"text": "players before Japan."}]})
    monkeypatch.setattr(delivery, "run_agent", _agent([None, None], calls))
    res = delivery.make_delivery(st)  # a changed script is directed again
    assert len(calls) == 3 and res["fallback"] == "plain script"


def test_make_delivery_one_fix_round_then_falls_back_without_raising(tmp_path, monkeypatch):
    st, calls = _story(tmp_path), []
    bad = with_text(3, "players before the big final against Japan!")
    monkeypatch.setattr(delivery, "run_agent", _agent([bad, bad], calls))
    res = delivery.make_delivery(st)
    assert [c[0] for c in calls] == ["voice-director", "voice-director-fix"]
    assert "big" in calls[1][1] and res["fallback"] == "plain script" and res["warnings"]
    out = read_json(st.p("audio", "delivery.json"))
    assert out["problems"] and delivery_problems(SCRIPT, out)  # voice.py ignores it

    calls.clear()
    monkeypatch.setattr(delivery, "run_agent", _agent([bad, good()], calls))
    assert delivery.make_delivery(st)["rounds"] == 2 and delivery_problems(SCRIPT, read_json(
        st.p("audio", "delivery.json"))) == []

    def boom(*a, **k):
        raise RuntimeError("Copilot CLI not found")
    monkeypatch.setattr(delivery, "run_agent", boom)
    st.p("audio", "delivery.json").unlink()
    assert "Copilot CLI" in delivery.make_delivery(st)["warnings"][0]


def test_make_delivery_drops_only_bad_names(tmp_path, monkeypatch):
    st, calls = _story(tmp_path), []
    d = {**good(), "names": {"Deepika": "ˈdiːpɪkaː", "Raheja": "rəˈɦeːdʒɑː"}}
    monkeypatch.setattr(delivery, "run_agent", _agent([d, d], calls))
    res = delivery.make_delivery(st)
    assert res["names"] == ["Deepika"] and "rounds" in res


def test_director_switched_off_removes_old_delivery(tmp_path, monkeypatch):
    st = _story(tmp_path)
    write_json(st.p("audio", "delivery.json"), good())
    real_get = delivery.load_settings().get
    monkeypatch.setattr(delivery.load_settings(), "get",
                        lambda k, default=None: False if k == "voice.director.enabled" else real_get(k, default))
    assert "skipped" in delivery.make_delivery(st) and not st.p("audio", "delivery.json").exists()


def test_voice_stage_directs_before_voicing(tmp_path, monkeypatch):
    st, order = _story(tmp_path), []
    monkeypatch.setattr(pipeline.delivery, "make_delivery",
                        lambda story, log=None: order.append("direct") or {"fallback": "plain script",
                                                                           "warnings": ["timed out"]})
    monkeypatch.setattr(pipeline.voice, "make_voice", lambda story: order.append("voice") or {"provider": "x"})
    res = pipeline.do_voice(st, pipeline.Logger(tmp_path))
    assert order == ["direct", "voice"] and res["delivery"]["fallback"] == "plain script"
    assert res["warnings"] == ["voice director: timed out"]
