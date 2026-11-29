from newsreels import video
from newsreels.state import Story
from newsreels.util import write_json


def _story(tmp_path, cards=None, step=0.5):
    d = tmp_path / "run" / "stories" / "01_x"
    spec = {"title": "Apple launches", "theme": "tech"}
    if cards is not None:
        spec["cards"] = cards
    write_json(d / "story.json", spec)
    write_json(d / "dossier.json", {"facts": [
        {"id": "F1", "text": "Apple may launch the iPhone 18 and an iPad by March 2027.", "status": "single"},
        {"id": "F2", "text": "The iPhone 17e launched at Rs 64,900.", "status": "confirmed"}]})
    segs = ["Apple may launch a new iPhone and an iPad by March", "Last year the cheaper iPhone came first"]
    words, t = [], 0.0
    for si, text in enumerate(segs):
        for w in text.split():
            words.append({"text": w, "seg": si, "start": round(t, 2), "end": round(t + 0.3, 2)})
            t += step
    write_json(d / "audio" / "words.json", {"duration": t, "words": words})
    write_json(d / "script.json", {"segments": [
        {"role": "hook", "text": segs[0], "onscreen": "APPLE LAUNCH", "facts": ["F1"], "media": ["m1"]},
        {"role": "outro", "text": segs[1], "onscreen": "LAST YEAR", "facts": ["F2"], "media": ["m2"],
         "visuals": [{"type": "list", "items": [{"label": "x"}]}]}]})
    return Story(d)


INFO = {"m1": {"kind": "clip"}, "m2": {"kind": "image"}, "m3": {"kind": "image", "graphic": True},
        "m4": {"kind": "image", "blocked": True}, "m5": {"kind": "clip"}}


def _video(st, segs):
    write_json(st.p("video.json"), {"segments": segs})
    return video.check_video(st, INFO)


def test_good_plan_passes(tmp_path):
    st = _story(tmp_path)
    errs, _, _ = _video(st, [
        {"onscreen": "iPhone 18 by Mar 2027", "shots": [{"media": "m1"}, {"media": "m2", "anchor": "iPad"}]},
        {"onscreen": "From 64,900", "shots": [{"media": "m1"}, {"media": "m3", "anchor": "cheaper iPhone"}]}])
    assert errs == []


def test_plan_problems_are_caught(tmp_path):
    st = _story(tmp_path, cards=False)
    errs, _, _ = _video(st, [
        {"onscreen": "Apple may launch iPad", "shots": [{"media": "m3"}, {"media": "m4", "anchor": "iPad"},
                                                        {"media": "m2", "anchor": "MacBook"}, {"media": "m1"}]},
        {"onscreen": "From 69,900", "shots": [{"media": "m2"}],
         "cards": [{"type": "price", "items": [{"label": "17e", "value": "64,900"}]}]}])
    text = "\n".join(errs)
    assert "repeats the narration" in text
    assert "screenshot/chart (m3)" in text            # hook opens on a graphic
    assert "watermarked" in text                       # m4 is blocked
    assert "'MacBook' is not spoken" in text
    assert "shot 4: needs an 'anchor'" in text
    assert "['69900'] must match" in text             # number not in any cited fact
    assert "cards are OFF" in text


def test_cards_checked_when_on(tmp_path):
    st = _story(tmp_path, cards=True)
    errs, _, _ = _video(st, [
        {"onscreen": "iPhone 18 by Mar 2027", "shots": [{"media": "m1"}, {"media": "m2", "anchor": "iPad"}]},
        {"onscreen": "Spring launch first", "shots": [{"media": "m1"}, {"media": "m2", "anchor": "cheaper"}],
         "cards": [{"type": "price", "title": "Launch price", "anchor": "cheaper",
                    "items": [{"label": "iPhone 17e", "value": "From 64,900", "anchor": "iPhone"}]},
                   {"type": "chart", "items": []}]}])
    assert errs == ["segment 2 (outro) card 2: type must be one of list, timeline, price, explain"]


def test_apply_video_uses_director_plan_and_cards_only_when_on(tmp_path):
    st = _story(tmp_path)
    script = {"segments": [{"role": "hook", "text": "a", "onscreen": "OLD", "onscreen_plain": "Old", "media": ["m1"],
                            "stat": {"value": "1"}, "visuals": [{"type": "list"}]}]}
    plan = {"segments": [{"onscreen": "New headline", "stat": None,
                          "shots": [{"media": "m2"}, {"media": "m1", "anchor": "iPad"}, {"media": "m2", "anchor": "x"}],
                          "cards": [{"type": "price", "items": []}]}]}
    off = video.apply_video(script, plan, cards=False)["segments"][0]
    assert off["onscreen"] == "New headline" and "onscreen_plain" not in off and off["stat"] is None
    assert off["media"] == ["m2", "m1"]
    assert off["cues"] == [{"media": "m2"}, {"media": "m1", "anchor": "iPad"}, {"media": "m2", "anchor": "x"}]
    assert "visuals" not in off
    on = video.apply_video(script, plan, cards=True)["segments"][0]
    assert on["visuals"] == [{"type": "price", "items": []}]
    assert script["segments"][0]["onscreen"] == "OLD"  # input untouched
    # no director plan: script as written, minus cards unless switched on
    assert "visuals" not in video.apply_video(script, None, cards=False)["segments"][0]
    assert video.cards_enabled(st) is True            # on by default (settings video.cards), at most 2 per reel
    video.set_cards(st, False)
    assert video.cards_enabled(st) is False


def test_disclaimer_headlines_and_text_card_shots(tmp_path):
    st = _story(tmp_path)
    errs, warns, _ = _video(st, [
        {"onscreen": "Current models; plans unconfirmed", "shots": [{"media": "m1"}, {"media": "m2", "anchor": "iPad"}]},
        {"onscreen": "Spring first", "shots": [{"media": "card"}, {"media": "m2", "anchor": "cheaper"}]}])
    assert len(errs) == 1 and "reads like a disclaimer" in errs[0]
    assert any("plain text card" in w for w in warns)


def test_one_item_filling_the_reel_and_thin_cards(tmp_path):
    st = _story(tmp_path, cards=True, step=2.0)  # a reel-length (36 s) narration
    info = {**INFO, "m6": {"kind": "clip"}}
    write_json(st.p("video.json"), {"segments": [
        {"onscreen": "iPhone 18 by Mar 2027", "shots": [{"media": "m1"}, {"media": "m2", "anchor": "iPhone"}],
         "cards": [{"type": "list", "title": "RAM", "items": [{"label": "Working memory"}]}]},
        {"onscreen": "Spring first", "shots": [{"media": "m2"}, {"media": "m1", "anchor": "iPhone"}]}]})
    errs, _, _ = video.check_video(st, info)
    text = "\n".join(errs)
    assert "m2 is on screen for" in text
    assert "starts on m2" in text
    assert "needs 2-5 items" in text


def test_picture_gates_in_the_director_check(tmp_path):
    st = _story(tmp_path, step=2.0)
    info = {"b1": {"kind": "image", "shot": "Apple Park exterior", "check": {"relevance": "generic", "category": "building"}},
            "c1": {"kind": "clip", "shot": "iPhone 18 on stage", "check": {"relevance": "exact", "category": "product"}},
            "p1": {"kind": "image", "shot": "iPad on a desk", "check": {"relevance": "related", "category": "product"}}}
    write_json(st.p("video.json"), {"segments": [
        {"onscreen": "24 Nov 2026", "shots": [{"media": "b1"}, {"media": "p1", "anchor": "iPad"}]},
        {"onscreen": "Spring first", "shots": [{"media": "card"}, {"media": "p1", "anchor": "iPhone"}]}]})
    errs, _, _ = video.check_video(st, info)
    text = "\n".join(errs)
    assert "opens on b1 (a building)" in text and "c1" in text     # a stronger opener exists
    assert "only a date" in text                                    # hook headline = cover headline
    assert "no video on screen although clips of the story exist (c1)" in text
    assert "generic b-roll under a line that describes the event" in text


def test_script_check_blocks_only_the_scriptwriters_picture_rules(tmp_path):
    from newsreels.validate import SCRIPT_GATES
    from newsreels import gates
    found = [("distinct", "fix", "a"), ("hook", "fix", "b"), ("share", "fix", "c")]
    assert gates.split(found, blocking=SCRIPT_GATES) == (["b"], ["a", "c"])
