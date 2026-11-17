from newsreels import timeline
from newsreels.state import Story
from newsreels.util import write_json


def _story(tmp_path):
    run = tmp_path / "run"
    write_json(run / "run.json", {"area": "India business", "created": "2026-11-17T10:00:00+00:00"})
    d = run / "stories" / "01_x"
    write_json(d / "story.json", {"title": "Sensex rally", "theme": "finance"})
    write_json(d / "dossier.json", {"sources": [{"id": "a1", "outlet": "Mint"}]})
    # one long segment with a single wide photo (face on the right), one short segment with a clip
    words = []
    t = 0.0
    for i, w in enumerate(("Sensex and Nifty just surged to a nine month high as banks led the gains today "
                           "and foreign funds kept buying").split()):
        words.append({"text": w, "seg": 0, "start": round(t, 2), "end": round(t + 0.35, 2)})
        t += 0.4
    for w in "Will it last?".split():
        words.append({"text": w, "seg": 1, "start": round(t, 2), "end": round(t + 0.35, 2)})
        t += 0.4
    write_json(d / "audio" / "words.json", {"audio": "audio/voiceover.wav", "duration": round(t, 2), "words": words})
    write_json(d / "media_index.json", [
        {"id": "m01", "kind": "image", "path": "media/a.jpg", "credit": "x", "rights": "cc", "aspect": 1.5,
         "focus": [0.8, 0.4], "faces": [[0.75, 0.3, 0.1, 0.12]], "graphic": False},
        {"id": "m02", "kind": "clip", "path": "media/b.mp4", "credit": "y", "rights": "official", "duration": 10},
        {"id": "m03", "kind": "image", "path": "media/c.jpg", "credit": "z", "rights": "cc", "aspect": 1.6,
         "graphic": True}])
    write_json(d / "script.json", {"segments": [
        {"role": "hook", "text": " ".join(w["text"] for w in words if w["seg"] == 0), "onscreen": 'NINE-MONTH "HIGH"',
         "media": ["m01"], "stat": {"value": "62,422", "label": "Nifty Bank", "direction": "up"}},
        {"role": "outro", "text": "Will it last?", "onscreen": "RALLY OR CORRECTION?", "media": ["m02", "m03"]}]})
    return Story(d)


def test_long_segments_are_split_and_photos_cropped_to_the_subject(tmp_path):
    tl = timeline.build_timeline(_story(tmp_path))
    hook_shots = [s for s in tl["shots"] if s["seg"] == 0]
    assert len(hook_shots) >= 3                                       # ~8 s of hook -> several shots
    assert all(s["end"] - s["start"] <= 3.3 for s in tl["shots"][:-1])
    assert {s["style"] for s in hook_shots} >= {"push", "punch"}       # same photo, different framing
    assert hook_shots[0]["fit"] == "cover" and hook_shots[0]["pos"][0] > 0.7  # crop follows the face (right)
    assert hook_shots[0]["transition"] == "none" and hook_shots[1]["transition"] == "cut"
    outro = [s for s in tl["shots"] if s["seg"] == 1]
    assert outro[0]["kind"] == "video" and outro[0]["transition"] == "fade"
    assert outro[-1]["fit"] == "contain"                              # charts are shown whole
    assert tl["shots"][-1]["end"] == tl["duration"] > tl["narrationEnd"]  # closing card after the voice
    assert tl["segments"][0]["onscreen"] == "NINE-MONTH HIGH"
    assert tl["segments"][0]["stat"]["value"] == "62,422"
    assert tl["kicker"] == "MARKETS" and tl["brand"]["accent"] != "#FFD400" and tl["badge"] == ""
    assert tl["music"]["src"].startswith("audio/music") and any(x["src"].endswith("pop.wav") for x in tl["sfx"])
    assert tl["speech"][0][0] == 0.0


def test_plain_headlines_use_sentence_case_with_names_from_the_narration():
    n = "Nifty Bank hit a record. ISRO and Kohli shone at the ICC event in Las Vegas. Sehwag's son was the star."
    assert timeline.plain_case("SEHWAG'S SON, NEXT BIG THING", n) == "Sehwag's son, next big thing"
    assert timeline.plain_case("ISRO TO THE RESCUE", n) == "ISRO to the rescue"
    assert timeline.plain_case("F1 IN VEGAS BY FEB 2037", n) == "F1 in Vegas by Feb 2037"
    assert timeline.plain_case("Already Mixed Case", n) == "Already Mixed Case"
