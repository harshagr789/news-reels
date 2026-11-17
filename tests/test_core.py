import json
from pathlib import Path

import pytest

from newsreels.state import Story
from newsreels.util import numbers_in, outlet_key, spelled_numbers, write_json
from newsreels.validate import check_dossier, check_script
from newsreels.voice import align, caption_chunks, script_tokens


def test_numbers_and_outlets():
    assert numbers_in("1,600 satellites, 4.50% and 2026.") == {"1600", "4.5", "2026"}
    assert outlet_key("https://www.bbc.co.uk/news/x") == outlet_key("https://bbc.com/y") == "bbc"
    assert outlet_key("https://economictimes.indiatimes.com/a") == "indiatimes"


def test_spelled_numbers():
    assert spelled_numbers("shares jumped twenty one percent, subscribed twenty-two times") == {"21", "22"}
    assert spelled_numbers("one hundred and five people, two thousand five hundred cars") == {"105", "2500"}
    assert spelled_numbers("one of the two biggest, a nine-month high, 9.5 billion dollars") == set()


def test_align_handles_split_merged_and_missing_words():
    script = {"segments": [{"text": "A high-speed U.S. rail line opens."}, {"text": "Would you ride it?"}]}
    bounds = [{"text": t, "start": i * 0.5, "end": i * 0.5 + 0.4} for i, t in enumerate(
        ["A", "high", "speed", "US", "line", "opens", "Would", "you", "ride", "it"])]  # "rail" not reported
    ws = align(script_tokens(script), bounds, 6.0)
    by = {w["text"]: w for w in ws}
    assert by["high-speed"]["start"] == 0.5 and by["high-speed"]["end"] == 1.4
    assert by["U.S."]["start"] == 1.5
    assert by["line"]["start"] == 2.0
    assert 1.5 < by["rail"]["start"] < 2.0  # interpolated between neighbours
    assert [w["seg"] for w in ws][-1] == 1
    assert all(a["start"] <= b["start"] for a, b in zip(ws, ws[1:]))


def test_caption_chunks_break_at_punctuation_and_segments():
    ws = [{"text": t, "seg": s, "start": i, "end": i + 0.9} for i, (t, s) in enumerate(
        [("One", 0), ("two.", 0), ("Three", 0), ("four", 1), ("five", 1)])]
    chunks = caption_chunks(ws)
    assert [[w["text"] for w in c["words"]] for c in chunks] == [["One", "two."], ["Three"], ["four", "five"]]


def _article(d: Path, aid: str, url: str, text: str, quality="ok"):
    (d / "research" / "articles").mkdir(parents=True, exist_ok=True)
    write_json(d / "research" / "articles" / f"001_x__{aid}.json",
               {"id": aid, "url": url, "title": "t", "text": text, "quality": quality, "word_count": 400})


@pytest.fixture
def story(tmp_path):
    d = tmp_path / "run" / "stories" / "01_x"
    d.mkdir(parents=True)
    write_json(d / "story.json", {"title": "x"})
    _article(d, "a1", "https://www.reuters.com/a", "Jio plans 1,600 satellites. Talks with ISRO began on Monday.")
    _article(d, "a2", "https://www.thehindu.com/b", "Jio wants about 1,600 satellites in orbit.")
    _article(d, "a3", "https://www.livemint.com/c", "SpaceX remains a backup option, people said.")
    _article(d, "a4", "https://www.msn.com/d", "Continue reading", quality="thin")
    return Story(d)


def _dossier(**kw):
    d = {"headline": "h", "summary": "s", "what_happened": "w", "why_it_matters": "m",
         "sources": [{"id": "a1", "role": "wire", "outlet": "Reuters"}, {"id": "a2", "role": "outlet"},
                     {"id": "a3", "role": "outlet"}],
         "facts": [{"id": "F1", "text": "Jio plans 1,600 satellites", "sources": ["a1", "a2"]},
                   {"id": "F2", "text": "Talks with ISRO began", "sources": ["a1"]},
                   {"id": "F3", "text": "SpaceX is a backup", "sources": ["a3"]},
                   {"id": "F4", "text": "x", "sources": ["a2"]}, {"id": "F5", "text": "y", "sources": ["a3"]}],
         "shot_ideas": ["Jio tower"]}
    d.update(kw)
    return d


def test_dossier_recomputes_status_and_rejects_bad_sources_and_numbers(story):
    write_json(story.p("dossier.json"), _dossier())
    errs, _, d = check_dossier(story)
    assert errs == []
    assert [f["status"] for f in d["facts"][:3]] == ["confirmed", "single", "single"]

    bad = _dossier(sources=_dossier()["sources"][:2] + [{"id": "a4", "role": "outlet"}])
    bad["facts"][0]["text"] = "Jio plans 2,000 satellites"
    write_json(story.p("dossier.json"), bad)
    errs, _, _ = check_dossier(story)
    joined = " ".join(errs)
    assert "a4 is 'thin'" in joined
    assert "['2000']" in joined
    assert "distinct outlets" in joined


def test_script_gate(story):
    write_json(story.p("dossier.json"), {**_dossier(), "facts": [
        {"id": "F1", "text": "Jio plans 1,600 satellites", "sources": ["a1", "a2"], "status": "confirmed"},
        {"id": "F2", "text": "Talks with ISRO began", "sources": ["a1"], "status": "single"}]})
    seg = lambda role, text, facts, media="m01", on="SHORT TEXT": {  # noqa: E731
        "role": role, "text": text, "onscreen": on, "facts": facts, "media": media}
    filler = "word " * 20
    good = {"segments": [seg("hook", "Jio plans 1,600 satellites for India.", ["F1"]),
                         seg("beat", "Talks with ISRO began, reports say. " + filler, ["F2"], "m02"),
                         seg("beat", "More detail here. " + filler, ["F1"]),
                         seg("outro", "Would you switch?", [], "m02")]}
    write_json(story.p("script.json"), good)
    errs, _, _ = check_script(story, {"m01", "m02"})
    assert errs == [], errs

    bad = json.loads(json.dumps(good))
    bad["segments"][0]["text"] = "Jio plans 2,000 satellites, twenty three of them soon."
    bad["segments"][1]["text"] = "Talks with ISRO began. " + filler
    bad["segments"][3]["text"] = "That is all."
    bad["segments"][2]["media"] = "m09"
    write_json(story.p("script.json"), bad)
    errs = " ".join(check_script(story, {"m01", "m02"})[0])
    assert "['2000', '23']" in errs
    assert "attribute it" in errs
    assert "end with a question" in errs
    assert "'m09'" in errs
