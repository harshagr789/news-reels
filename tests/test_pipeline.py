from newsreels import pipeline
from newsreels.state import Story
from newsreels.util import write_json


def test_workers_make_one_reel_each_and_use_reserves_only_on_failure(tmp_path, monkeypatch):
    run = tmp_path / "run"
    write_json(run / "run.json", {"area": "x", "since": "1d", "stories_wanted": 2})
    stories = []
    for i in range(1, 6):
        d = run / "stories" / f"{i:02d}_s"
        write_json(d / "story.json", {"title": f"s{i}", "rank": i})
        st = Story(d)
        st.set_status("queued" if i <= 2 else "reserve")
        stories.append(st)
    processed = []

    def fake_process(st, *a, **k):
        processed.append(st.name)
        if st.name == "01_s":
            raise RuntimeError("too few sources")
        st.set_status("done")

    monkeypatch.setattr(pipeline, "scout", lambda *a, **k: stories)
    monkeypatch.setattr(pipeline, "process_story", fake_process)
    done = pipeline.run_area(run, pipeline.Logger(run), review=False)
    assert sorted(s.name for s in done) == ["02_s", "03_s"]
    assert sorted(processed) == ["01_s", "02_s", "03_s"]
    assert stories[0].status == "dropped"
    assert stories[3].status == "reserve"


def test_fallback_results_are_redone_on_next_run(tmp_path):
    d = tmp_path / "run" / "stories" / "01_s"
    write_json(d / "story.json", {"title": "s"})
    st = Story(d)
    runs = []
    fn = lambda: runs.append(1) or {"provider": "edge", "fallback_from": ["sarvam: no key"]}  # noqa: E731
    pipeline.run_stage(st, "voice", fn, [d / "story.json"], [], pipeline.Logger(tmp_path))
    pipeline.run_stage(st, "voice", lambda: runs.append(2) or {"provider": "sarvam"}, [d / "story.json"], [],
                       pipeline.Logger(tmp_path))
    pipeline.run_stage(st, "voice", lambda: runs.append(3), [d / "story.json"], [], pipeline.Logger(tmp_path))
    assert runs == [1, 2]  # the fallback result was redone; the good one is kept


def test_failed_review_sends_notes_back_once(tmp_path, monkeypatch):
    d = tmp_path / "run" / "stories" / "01_s"
    write_json(d / "story.json", {"title": "s"})
    st = Story(d)
    st.set_stage("qc", status="done", result={"review_ok": False})
    write_json(d / "render" / "review.json", {"ok": False, "issues": ["wrong subject in frame 5"],
                                              "suggestions": ["use the SpaceX clip"]})
    (d / "render" / "reel.mp4").write_bytes(b"v1")
    calls = []
    monkeypatch.setattr(pipeline, "process_story", lambda story, *a, **k: calls.append(k.get("start")))
    pipeline._maybe_revise(st, pipeline.Logger(tmp_path), {}, None, True)
    assert calls == ["script"]
    assert "wrong subject in frame 5" in (d / "render" / "review_feedback.txt").read_text()
    assert (d / "render" / "reel.rev0.mp4").read_bytes() == b"v1"
    pipeline._maybe_revise(st, pipeline.Logger(tmp_path), {}, None, True)  # max_revisions = 1
    assert calls == ["script"]
