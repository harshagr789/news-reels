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


BF = {"close_type": "question", "fresh": False, "sensitive": False, "recent_hooks": [], "recent_outros": []}
PLAN = {"angle": "Jio wants its own satellite network for India.", "viewer_stake": "F1: internet in villages",
        "takeaway": "Jio wants satellite internet for Indian villages.", "stake_fact": "F1", "best_fact": "F1",
        "hooks": [{"type": t, "text": t, "clear": 5, "interest": 4, "true": 5, "scroll": 4}
                  for t in ("you", "twist", "plain")]}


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
    filler = "More detail here. " * 7
    good = {"segments": [seg("hook", "Jio plans 1,600 satellites for India.", ["F1"]),
                         seg("beat", "Talks with ISRO began, reports say. " + filler, ["F2"], "m02"),
                         seg("beat", "More detail here. " + filler, ["F1"]),
                         seg("outro", "Would you switch?", [], "m02")], "plan": PLAN}
    write_json(story.p("script.json"), good)
    errs, _, _ = check_script(story, {"m01", "m02"}, BF)
    assert errs == [], errs

    bad = json.loads(json.dumps(good))
    bad["segments"][0]["text"] = "Jio plans 2,000 satellites, twenty three of them soon."
    bad["segments"][1]["text"] = "Talks with ISRO began. " + filler
    bad["segments"][3]["text"] = "What do you think?"
    bad["segments"][2]["media"] = "m09"
    write_json(story.p("script.json"), bad)
    errs = " ".join(check_script(story, {"m01", "m02"}, BF)[0])
    assert "['2000', '23']" in errs
    assert "attribute it once" in errs
    assert "generic engagement question" in errs
    assert "'m09'" in errs

    # a source credited once covers later lines that use the same source
    once = json.loads(json.dumps(good))
    once["segments"][2] = seg("beat", "Talks with ISRO began on time. " + filler, ["F2"])
    write_json(story.p("script.json"), once)
    assert not [e for e in check_script(story, {"m01", "m02"}, BF)[0] if "attribute" in e]

def test_script_rules_for_rounding_media_lists_hook_and_stats(story):
    from newsreels.validate import approximates
    assert approximates("pushing Nifty Bank over 62,000 points", "62000", {"62422"}, 0.12)
    assert not approximates("pushing Nifty Bank over 63,000 points", "63000", {"62422"}, 0.12)  # wrong direction
    assert approximates("nearly 40 lakh crore", "40", {"39.6"}, 0.12)
    assert not approximates("exactly 50,000", "50000", {"62422"}, 0.12)

    write_json(story.p("dossier.json"), {**_dossier(), "facts": [
        {"id": "F1", "text": "Jio plans 1,600 satellites", "sources": ["a1", "a2"], "status": "confirmed"},
        {"id": "F2", "text": "Nifty Bank hit a record 62,422", "sources": ["a1", "a2"], "status": "confirmed"}]})
    media = {"m01": {"graphic": True}, "m02": {}, "m03": {}}
    filler = "More detail here. " * 7
    seg = lambda role, text, facts, media, **kw: {"role": role, "text": text, "onscreen": "SHORT TEXT",  # noqa: E731
                                                 "facts": facts, "media": media, **kw}
    good = {"segments": [seg("hook", "Jio plans 1,600 satellites for India.", ["F1"], ["m02", "m01"]),
                         seg("beat", "Nifty Bank closed over 62,000. " + filler, ["F2"], ["m03", "m02"],
                             stat={"value": "62,422", "label": "Nifty Bank record", "direction": "up"}),
                         seg("beat", "More detail here. " + filler, ["F1"], "m03"),
                         seg("outro", "Would you switch?", [], ["card"])], "plan": PLAN}
    write_json(story.p("script.json"), good)
    errs, _, _ = check_script(story, media, BF)
    assert errs == [], errs

    bad = json.loads(json.dumps(good))
    bad["segments"][0]["media"] = ["m01", "m02"]                     # screenshot opens the reel
    bad["segments"][1]["stat"]["value"] = "62,000"                     # stat must be exact
    bad["segments"][2]["media"] = ["m02", "m03", "m02", "m03"]         # too many
    bad["segments"][3]["onscreen"] = 'SAY "NO"'
    write_json(story.p("script.json"), bad)
    errs = " ".join(check_script(story, media, BF)[0])
    assert "screenshot/chart" in errs and "stat value ['62000']" in errs
    assert "give 1-3 media ids" in errs and "no quote marks" in errs

def test_long_segments_need_several_media_when_available(story):
    write_json(story.p("dossier.json"), {**_dossier(), "facts": [
        {"id": "F1", "text": "Jio plans 1,600 satellites", "sources": ["a1", "a2"], "status": "confirmed"}]})
    filler = "word " * 12
    sc = {"segments": [{"role": "hook", "text": "Jio plans 1,600 satellites.", "onscreen": "BIG PLAN", "facts": ["F1"],
                        "media": ["m01"]},
                       {"role": "beat", "text": "Jio plans 1,600 satellites. " + filler, "onscreen": "MORE", "facts": ["F1"],
                        "media": ["m02"]},
                       {"role": "beat", "text": "Jio plans 1,600 satellites. " + filler, "onscreen": "MORE", "facts": ["F1"],
                        "media": ["m03", "m04"]},
                       {"role": "outro", "text": "Would you switch?", "onscreen": "YOUR TAKE?", "facts": [], "media": "m01"}]}
    write_json(story.p("script.json"), sc)
    errs = check_script(story, {f"m0{i}": {} for i in range(1, 5)}, BF)[0]
    assert [e for e in errs if "2-3 different media" in e] == [
        "segment 2 (beat): this segment runs over 3 seconds; give it 2-3 different media ids so the picture changes"]
    # with fewer than 4 media items available, one item per segment is acceptable
    assert not [e for e in check_script(story, {"m01": {}, "m02": {}, "m03": {}}, BF)[0] if "2-3 different" in e]


def test_spoken_rules_endings_and_plan():
    from newsreels.validate import ending_problems, plan_problems, spoken_problems
    ok = {"U19", "BJP"}
    j = lambda t, ft="", bf=BF, role="beat": " ".join(spoken_problems(t, ft, bf, role, ok))  # noqa: E731
    assert "'just'" in j("India just won the series.")
    assert j("India just won the series.", bf={**BF, "fresh": True}) == ""
    assert j("They won by just 22 runs.") == ""  # "just" meaning "only"
    assert "'Hours later'" in j("Hours later, he quit.") and j("Hours later, he quit.", "hours later he quit") == ""
    assert "loaded word" in j("A tough ruling.") and "can't say ['CFO', 'ODI']" in j("The CFO saw the ODI.")
    assert j("The U19 side and the BJP.") == "" and "three-one" in j("India won 3-1.")
    assert "headline" not in j("The ICC just locked in its calendar.", role="hook", bf={**BF, "fresh": True})
    assert "wire alert" in j("In a major move, the ICC locked in its calendar.", role="hook")
    assert "recent reel" in j("New Zealand had won 11 series.", bf={**BF, "recent_hooks": ["New Zealand lost."]},
                              role="hook")
    outro = lambda t, **kw: " ".join(ending_problems([{"role": "outro", "text": t}], {**BF, **kw}))  # noqa: E731
    assert "Should" in outro("Should courts listen?") and outro("Kohli or Gill: who leads?") == ""
    assert outro("The Supreme Court hears it on December 9.") == ""  # a statement ending is fine
    assert "generic" in outro("What do you think? Let us know.")
    assert "no question" in outro("Who is right?", sensitive=True)
    assert plan_problems(PLAN) == [] and "plan" in plan_problems(None)[0]
    assert "why_it_matters" in " ".join(plan_problems({**PLAN, "viewer_stake": "none"}))


def test_viewer_caption_drops_sources():
    from newsreels.pipeline import viewer_caption
    cap = "India ended the streak.\nWire sources expect more.\n\nSources: Reuters, The Hindu"
    assert viewer_caption(cap, ["#NewsBuddy"]) == "India ended the streak.\nWire sources expect more.\n\n#NewsBuddy"
    assert viewer_caption("One line. Source: ANI", []) == "One line."


def test_scout_needs_a_reason_to_care_and_enough_interest(tmp_path):
    from newsreels.validate import check_stories
    urls = ["https://www.reuters.com/x", "https://www.thehindu.com/y"]
    (tmp_path / "_search").mkdir()
    (tmp_path / "_search" / "seen.jsonl").write_text("".join(json.dumps({"url": u}) + "\n" for u in urls))
    base = {"angle": "a", "query": "fuel prices", "seed_urls": urls, "theme": "finance",
            "why_care": "Petrol and diesel get cheaper for every driver in India."}
    stories = [{**base, "title": "Fuel prices cut", "interest": 5},
               {**base, "title": "Bihar road report funded", "interest": 2},
               {**base, "title": "No reason given", "why_care": "", "interest": 4}]
    write_json(tmp_path / "_scout" / "stories.json", {"area": "x", "stories": stories})
    errs, _, _ = check_stories(tmp_path, 3)
    joined = " ".join(errs)
    assert "story 2: interest 2 is below 3" in joined and "story 3: 'why_care'" in joined
    assert not any(e.startswith("story 1") for e in errs)
    errs, warns, _ = check_stories(tmp_path, 4)  # fewer stories than reels: a warning, never padding
    assert "only 3 stories for 4 reels" in warns


def test_picture_rules_never_drop_a_story_once_fix_rounds_are_used(story, monkeypatch):
    from newsreels import validate
    write_json(story.p("dossier.json"), {**_dossier(), "facts": [
        {"id": "F1", "text": "Jio plans 1,600 satellites", "sources": ["a1", "a2"], "status": "confirmed"}]})
    filler = "More detail here. " * 7
    seg = lambda role, text, media: {"role": role, "text": text, "onscreen": "SHORT TEXT",  # noqa: E731
                                     "facts": ["F1"] if role != "outro" else [], "media": media}
    write_json(story.p("script.json"), {"segments": [
        seg("hook", "Jio plans 1,600 satellites for India and the rest of the world soon.", ["m02", "m01"]), seg("beat", "More. " + filler + filler, ["m01", "m02"]),
        seg("beat", "Detail. " + filler, ["m02", "m01"]), seg("outro", "Would you switch?", ["card"])], "plan": PLAN})
    hook = "segment 1 (hook): m02 is generic b-roll under a line that describes the event; show the event itself (m01)"
    monkeypatch.setattr(validate.gates, "split", lambda *a, **k: ([hook], []))
    media = {"m01": {"graphic": True}, "m02": {}}
    assert hook in check_script(story, media, BF)[0]
    errs, warns, _ = check_script(story, media, BF, picture_blocking=False)
    assert hook not in errs and hook in warns
