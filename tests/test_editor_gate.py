"""The editor gate in do_script: the last editor-requested rewrite gets one final review, and a worse final
version gives way to the one before it. No real agents run here."""
import types

import pytest

import newsreels.brief
from newsreels import pipeline
from newsreels.config import Settings
from newsreels.state import Story
from newsreels.util import read_json, write_json

GOOD = {"hook": 4, "clarity": 4, "stake": 4, "flow": 4, "spoken": 4, "onscreen": 4, "ending": 4, "balance": 4}


def verdict(ok=False, **low):
    return {"ok": ok, "scores": {**GOOD, **low}, "claims": [], "fixes": [{"segment": 1, "problem": "p",
                                                                          "suggestion": "s"}]}


@pytest.fixture
def gate(tmp_path, monkeypatch):
    """Writer writes script version 1, then 2, 3 ... on every call; check_script fails the versions in `bad`."""
    d = tmp_path / "run" / "stories" / "01_x"
    d.mkdir(parents=True)
    write_json(d / "story.json", {"title": "x", "theme": "tech"})
    story = Story(d)
    st = types.SimpleNamespace(version=0, bad=set(), fail_from=None, verdicts=[], editor_calls=0, on_editor=None,
                               logs=[], agents=[], on_agent=None)

    def fake_agent(prompt, cwd, log, allow, timeout_min, env, name, resume=None):
        st.agents.append(name)
        if st.on_agent:
            st.on_agent(name)
        st.version += 1
        write_json(story.p("script.json"), {"v": st.version, "segments": [{"text": f"version {st.version}"}]})
        return types.SimpleNamespace(session_id="s")

    def fake_check(story_, ids, bf, picture_blocking=True):
        sc = read_json(story_.p("script.json"))
        bad = sc["v"] in st.bad or (st.fail_from is not None and sc["v"] >= st.fail_from)
        return (["broken"] if bad else []), [], sc

    def fake_editor(story_, log):
        st.editor_calls += 1
        if st.on_editor:
            st.on_editor(st.editor_calls)
        v = st.verdicts.pop(0)
        write_json(story_.p("edit.json"), v)
        return v

    settings = Settings({"script": {"editor": True, "editor_rounds": 2, "max_attempts": 3,
                                    "min_voice_s": 20, "max_voice_s": 36}})
    monkeypatch.setattr(pipeline, "load_settings", lambda: settings)
    monkeypatch.setattr(pipeline, "skill_text", lambda name: "")
    monkeypatch.setattr(pipeline.media, "media_index", lambda story_: [])
    monkeypatch.setattr(newsreels.brief, "brief", lambda story_: {})
    monkeypatch.setattr(pipeline, "run_agent", fake_agent)
    monkeypatch.setattr(pipeline, "check_script", fake_check)
    monkeypatch.setattr(pipeline.voice, "measure", lambda sc, cache, theme: 25.0)
    monkeypatch.setattr(pipeline, "run_editor", fake_editor)
    st.run = lambda: pipeline.do_script(story, lambda msg, who=None: st.logs.append(msg))
    st.story = story
    return st


def test_final_review_runs_after_last_rewrite(gate):
    gate.verdicts = [verdict(stake=2), verdict(hook=3), verdict(ok=True)]
    out = gate.run()
    assert gate.editor_calls == 3
    assert out["editor_ok"] is True and out["kept"] == "final" and out["editor_rounds"] == 3
    assert read_json(gate.story.p("script.json"))["v"] == 3


def test_worse_final_restores_previous_version(gate):
    gate.verdicts = [verdict(stake=2), verdict(hook=3), verdict(hook=2, ending=2)]
    out = gate.run()
    assert out["kept"] == "previous" and out["editor_ok"] is False
    assert out["editor_scores"]["hook"] == 3
    assert read_json(gate.story.p("script.json"))["v"] == 2
    assert read_json(gate.story.p("script.rejected.json"))["v"] == 3
    assert read_json(gate.story.p("edit.json"))["scores"]["hook"] == 3


def test_better_but_failing_final_is_kept(gate):
    gate.verdicts = [verdict(stake=2), verdict(hook=2, ending=3), verdict(spoken=3)]
    out = gate.run()
    assert out["kept"] == "final" and out["editor_ok"] is False
    assert read_json(gate.story.p("script.json"))["v"] == 3


def test_at_most_one_extra_editor_call(gate):
    # the last rewrite fails the check once and is fixed: still one final review and never another rewrite
    gate.verdicts = [verdict(stake=2), verdict(hook=3), verdict(stake=3)]
    gate.on_editor = lambda n: gate.bad.add(3) if n == 2 else None
    gate.on_agent = lambda name: gate.bad.clear() if name.startswith("script-fix") else None
    out = gate.run()
    assert gate.agents == ["script", "script-edit-1", "script-edit-2", "script-fix-1"]
    assert gate.editor_calls == 3 and out["editor_rounds"] == 3


def test_restored_version_failing_check_keeps_final(gate):
    gate.verdicts = [verdict(stake=2), verdict(hook=3), verdict(hook=2, ending=2)]
    gate.on_editor = lambda n: gate.bad.add(2) if n == 3 else None  # media for version 2 went away meanwhile
    out = gate.run()
    assert out["kept"] == "final" and out["editor_scores"]["ending"] == 2
    assert read_json(gate.story.p("script.json"))["v"] == 3


def test_rewrite_that_never_passes_falls_back_to_previous(gate):
    gate.verdicts = [verdict(stake=2), verdict(hook=3)]
    gate.on_editor = lambda n: setattr(gate, "fail_from", 3) if n == 2 else None
    out = gate.run()
    assert gate.editor_calls == 2 and gate.agents[-1] == "script-fix-3"
    assert out["kept"] == "previous" and read_json(gate.story.p("script.json"))["v"] == 2


def test_verdict_rank_prefers_gates_then_claims_then_total():
    r = pipeline._verdict_rank
    assert r(verdict(hook=3)) > r(verdict(hook=3, stake=3))
    assert r(verdict(clarity=3)) > r({**verdict(), "claims": [{"verdict": "OVERCLAIM"}]})
    assert r(verdict(clarity=3)) < r(verdict())
