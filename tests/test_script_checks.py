"""Script quality checks: one-listen clarity, the owner's no-sources rule, invented advice, endings and the plan
contract (validate.check_script and its helpers)."""
import json

import test_core
from test_core import BF, PLAN, _dossier

from newsreels import validate as V
from newsreels.util import all_numbers, spelled_numbers, write_json
from newsreels.validate import check_script

FACTS = [{"id": "F1", "text": "Jio plans 1,600 satellites", "sources": ["a1", "a2"], "status": "confirmed"},
         {"id": "F2", "text": "Talks with ISRO began", "sources": ["a1"], "status": "single"}]
FILLER = "More detail here. " * 7


story = test_core.story  # the same story-folder fixture


def _seg(role, text, facts, media="m01", on="SHORT TEXT"):
    return {"role": role, "text": text, "onscreen": on, "facts": facts, "media": media}


def _segs():
    return [_seg("hook", "Jio plans 1,600 satellites for India.", ["F1"]),
            _seg("beat", "Talks with ISRO began, reports say. " + FILLER, ["F2"], "m02"),
            _seg("beat", "More detail here. " + FILLER, ["F1"]),
            _seg("outro", "Would you switch?", [], "m02")]


def _check(story, segs=None, facts=None, plan=PLAN, bf=BF, dossier=None, blocking=True, **script):
    write_json(story.p("dossier.json"), {**_dossier(), "facts": facts or FACTS, **(dossier or {})})
    write_json(story.p("script.json"), {"segments": segs or _segs(), "plan": plan, **script})
    errs, warns, _ = check_script(story, {"m01", "m02"}, bf, picture_blocking=blocking)
    return errs, warns


def test_base_script_is_clean(story):
    assert _check(story) == ([], [])


def test_reportedly_credits_a_single_source_fact_and_per_or_expected_do_not(story):
    segs = _segs()
    segs[1]["text"] = "Talks with ISRO reportedly began. " + FILLER
    errs, _ = _check(story, segs)
    assert not [e for e in errs if "attribute" in e]
    for line in ("Talks with ISRO began at two rupees per kilogram. ", "Talks with ISRO are expected to begin. "):
        segs[1]["text"] = line + FILLER
        errs, _ = _check(story, segs)
        hint = [e for e in errs if "attribute it once" in e]
        assert hint and "reportedly" in hint[0] and "according to Reuters" not in hint[0]


def test_single_source_explainer_needs_no_credit(story):
    segs = _segs()
    segs[1]["text"] = "That warrant directs police to arrest him and bring him to court. " + FILLER
    explained = {"id": "F2", "status": "single", "sources": ["a1"],
                 "text": "Business Standard explains that a non-bailable warrant directs police to arrest a person"}
    errs, _ = _check(story, segs, facts=[FACTS[0], explained])
    assert not [e for e in errs if "attribute it once" in e]
    restated = {**explained, "text": "A non-bailable warrant directs police to arrest a person and produce them"}
    dossier = {"explainers": {"non-bailable warrant": "A court order directing police to arrest a person and "
                                                      "bring them before court"}}
    errs, _ = _check(story, segs, facts=[FACTS[0], restated], dossier=dossier)
    assert not [e for e in errs if "attribute it once" in e]
    errs, _ = _check(story, segs, facts=[FACTS[0], restated])
    assert [e for e in errs if "attribute it once" in e]


def test_unknown_fact_id_is_reported_not_raised(story):
    segs = _segs()
    segs[1]["facts"] = ["F2", "F99"]
    segs[1]["text"] = "Talks with ISRO began. " + FILLER
    errs, _ = _check(story, segs)
    assert any("unknown fact ids ['F99']" in e for e in errs)
    assert any("attribute it once" in e for e in errs)


def test_fact_without_verified_status_is_an_error(story):
    facts = [FACTS[0], {"id": "F2", "text": "Talks with ISRO began", "sources": ["a1"]}]
    errs, _ = _check(story, facts=facts)
    assert any("['F2'] have no verified status" in e for e in errs)


def test_long_sentences_are_sent_back_then_kept_as_warnings(story):
    segs = _segs()
    segs[0]["text"] = ("Jio plans 1,600 satellites to bring fast internet to villages and towns across India very "
                       "soon. Big.")
    segs[2]["text"] = ("More detail here about the plan and the many villages and towns across the country that it "
                       "could reach. More detail here. More detail here.")
    errs, warns = _check(story, segs)
    assert any("hook's first sentence is 16 words" in e for e in errs)
    assert any("sentence of 19 words" in e for e in errs)
    errs, warns = _check(story, segs, blocking=False)  # the fix rounds are used up: never drop the story for style
    assert errs == []
    assert any("first sentence is 16 words" in w for w in warns) and any("sentence of 19" in w for w in warns)


def test_long_sentence_with_a_credit_clause_warns():
    assert V.CREDIT_CLAUSE.search("Apple could launch new iPhones in March, according to Bloomberg's Mark Gurman.")
    assert not V.CREDIT_CLAUSE.search("The court was reportedly told an earlier warrant went to the wrong address.")


def test_numbers_one_new_number_per_sentence_and_three_per_reel(story):
    segs = _segs()
    facts = FACTS + [{"id": "F3", "text": "The Sensex fell 1,483 points or 1.77 percent, its 14th fall; 62 firms",
                      "sources": ["a1", "a2"], "status": "confirmed"}]
    segs[2] = _seg("beat", "It fell nearly 1,500 points, or 1.77 percent. " + FILLER, ["F3"])
    _, warns = _check(story, segs, facts)
    assert any("2 new numbers in one sentence (1.77, 1500)" in w for w in warns)
    segs[2] = _seg("beat", "The Sensex fell 1,483 points. It was the 14th fall. And 62 firms. " + FILLER, ["F3"])
    _, warns = _check(story, segs, facts)
    assert any("4 different numbers" in w for w in warns)
    assert any("'1,483' takes long to say" in w for w in warns)
    assert V.claim_numbers("Motorola's Edge 70 Neo costs about 41,000 rupees in 2026.") == {"41000"}
    assert V.long_number_problems("It costs forty thousand nine hundred and ninety nine rupees.")
    assert not V.long_number_problems("It costs about 41,000 rupees, nearly 1,483 more.")


def test_owner_rule_no_sources_on_screen_title_or_caption(story):
    segs = _segs()
    segs[1]["onscreen"] = "Analyst outlook | Source: Mint"
    segs[2]["onscreen"] = "Bonn: June 2027, per Firstpost"
    errs, _ = _check(story, segs, title="Reuters: Jio plans satellites",
                     caption="Jio plans satellites.\nTalks began, according to The Hindu.")
    joined = "\n".join(errs)
    assert "segment 2 (beat): onscreen 'Analyst outlook | Source: Mint' shows 'Mint', 'Source:'" in joined
    assert "'per Firstpost'" in joined and "title: shows 'Reuters'" in joined
    assert "caption: shows 'The Hindu', 'according to'" in joined
    names = ["Mint", "The Hindu", "Reuters", "Firstpost"]
    for ok in ("No injuries reported", "Limit of 20 per post", "Rs 2 per kg", "PER KG: RS 2", "Per capita income",
               "Mint-condition 1990 car", "The Hindu community marks Diwali", "Ani Sharma wins gold"):
        assert V.owner_rule_problems(ok, names + ["ANI"]) == [], ok
    assert V.owner_rule_problems("Mint reports gold rose", names)
    assert V.owner_rule_problems("Gold up, per Mint", names)


def test_outlet_names_come_from_settings_and_dossier_wires_not_officials():
    d = {"sources": [{"role": "wire", "outlet": "Republic World (ANI)"}, {"role": "wire", "outlet": "AFP (via WION)"},
                     {"role": "outlet", "outlet": "MacRumors (iPhone 18 roundup)"},
                     {"role": "outlet", "outlet": "Rediff.com"},
                     {"role": "official", "outlet": "Apple Newsroom India"}]}
    names = V.outlet_names(d)
    assert {"Republic World", "ANI", "AFP", "WION", "MacRumors", "Rediff", "Bloomberg"} <= set(names)
    assert "Apple Newsroom India" not in names and not any("iPhone" in n for n in names)
    assert "Apple Newsroom India" in V.outlet_names(d, roles=None)  # may still be credited aloud


def test_spoken_outlet_name_still_credits_but_warns(story):
    segs = _segs()
    segs[1]["text"] = "Reuters says talks with ISRO began. " + FILLER
    errs, warns = _check(story, segs)
    assert not [e for e in errs if "attribute" in e]
    assert any("names ['Reuters'] aloud" in w for w in warns)


def test_bare_pronoun_subject_warns():
    assert V.bare_subject("It also says Apple hasn't confirmed.") == "It"
    assert V.bare_subject("These offset taxes paid earlier.") == "These"
    assert V.bare_subject("This is a draft.") == "This"
    assert V.bare_subject("This week the court meets.") is None
    assert V.bare_subject("Apple has not confirmed it.") is None
    assert V.PRONOUN_SAYS.search("Smartprix sees a budget focus. It also says Apple hasn't confirmed.")


def test_short_forms_only_when_the_cited_fact_uses_them():
    assert V.short_form_problems("Only Bharat Stage Six cars", "Only BS-VI vehicles may enter")
    assert not V.short_form_problems("Only Bharat Stage Four cars", "Only BS-VI vehicles may enter")
    assert not V.short_form_problems("the state medical entrance exam", "Kerala's state entrance test results")
    assert V.short_form_problems("the medical entrance exam", "The NEET-UG results are out")
    assert "T20" in V.short_form_problems("in twenty-over cricket", "his T20 record")[0]


def test_hook_overlay_that_is_only_a_label_venue_or_day_warns():
    for bad in ("BREAKING", "Big news", "AT WANKHEDE STADIUM", "In Parliament", "Monday"):
        assert V.hook_overlay_problem(bad), bad
    for ok in ("Record 181 off 59 balls", "Sensex -1,483 (-1.77%)", "Stop switch for your bank", "24 NOV 2026"):
        assert V.hook_overlay_problem(ok) is None, ok  # a bare dated label is already an error elsewhere


def test_invented_advice_is_an_error_and_backed_advice_passes(story):
    facts = [{"id": "F1", "text": "Meta's AI app can read notifications on Android", "sources": ["a1", "a2"],
              "status": "confirmed"},
             {"id": "F7", "text": "Users are advised to update their app to access the expanded media limit.",
              "sources": ["a1", "a2"], "status": "confirmed"},
             {"id": "F6", "text": "The expanded media limit is available on X's web version", "sources": ["a1", "a2"],
              "status": "confirmed"}]
    support = " ".join(f["text"] for f in facts[1:])
    bad = "Before giving an AI assistant access, check whether you're letting it read your notifications."
    assert V.unsupported_actions(bad, facts[0]["text"]) == ["check whether you're letting it read your notifications"]
    assert V.unsupported_actions("Still seeing the old limit? Make sure your app is up to date.", support) == []
    assert V.unsupported_actions("Update the app, or try posting from the web.", support) == []
    assert V.unsupported_actions("Update the app, and turn off notifications from other apps.", support) == \
        ["turn off notifications from other apps"]
    for narration in ("Share prices fell 3% on Monday.", "Set to launch in March, the phone costs more.",
                      "Officials say check your account daily.", "Never before has the index fallen so fast.",
                      "Watch the final? It starts at 7 pm.", "Use of force was not allowed, the court said."):
        assert V.unsupported_actions(narration, "") == [], narration
    segs = _segs()
    segs[3] = _seg("outro", "Before you sign up, check your signal at home.", ["F1"], "m02")
    errs, _ = _check(story, segs)
    assert any("advice 'check your signal at home' is not in any cited fact" in e for e in errs)


def test_recap_and_dead_end_endings_warn():
    hook = {"role": "hook", "text": "Jensen Huang is back as Nvidia's chief executive.", "facts": ["F1"]}
    beat = {"role": "beat", "text": "Nvidia says an inquiry continues.", "facts": ["F7"]}
    w = lambda outro, facts=(): V.ending_warnings(  # noqa: E731
        [hook, beat, {"role": "outro", "text": outro, "facts": list(facts)}], BF, ["Firstpost"])
    assert "sums up" in " ".join(w("So Huang returns to leadership, but the inquiry continues."))
    assert "only recaps" in " ".join(w("Huang leads again while the inquiry continues.", ["F1", "F7"]))
    assert w("The board picks a new compliance chief by March 3.", ["F1", "F10"]) == []
    assert "procedure" in " ".join(w("Trading is scheduled to resume on Wednesday.", ["F9"]))
    assert "procedure" in " ".join(w("The deal is subject to regulatory approval.", ["F9"]))
    assert "credit" in " ".join(w("Talks resume in Bonn in June 2027, Firstpost reports.", ["F9"]))


def test_next_date_already_passed_when_the_reel_posts_ist():
    pub = "2026-11-24T10:30:00+05:30"
    assert V.stale_next_problems("The match starts at 9:00 am IST on November 24.", pub)
    assert V.stale_next_problems("The hearing is on November 24.", pub)
    assert V.stale_next_problems("Voting ended on 20 November.", pub)
    assert V.stale_next_problems("The match starts at 7:30 pm IST on November 24.", pub) == []
    assert V.stale_next_problems("The match starts at 2000 GMT on November 24.", "2026-11-24T23:00:00+05:30") == []
    assert V.stale_next_problems("Sales open on January 10.", pub) == []  # next year
    assert V.stale_next_problems("The next hearing is December 3.", pub) == []
    assert V.stale_next_problems("The hearing is on November 24.", None) == []


def test_party_court_submission_on_screen_warns(story):
    facts = FACTS + [{"id": "F15", "text": "PTI reports that Rathee's advocate submitted that he lives in Austria "
                                           "and came to India for protests", "sources": ["a1"], "status": "single"}]
    segs = _segs()
    segs[2] = _seg("beat", "His lawyer reportedly told the court he lives in Austria. " + FILLER, ["F15"],
                   on="Lives in Austria, came for protests")
    _, warns = _check(story, segs, facts)
    assert any("party's court submission (F15)" in w for w in warns)


def test_plan_contract(story):
    facts = {f["id"]: f for f in FACTS}
    segs = _segs()
    assert V.plan_problems(PLAN, facts, segs) == []
    assert V.plan_problems({**PLAN, "skipped": ["F2: no time"]}, facts, segs) == []  # accepted and ignored
    errs = " ".join(V.plan_problems({k: v for k, v in PLAN.items() if k not in ("takeaway", "stake_fact")}, facts,
                                    segs))
    assert "plan.takeaway" in errs and "plan.stake_fact must be a fact id" in errs
    assert "not a fact id in the dossier" in " ".join(V.plan_problems({**PLAN, "best_fact": "F99"}, facts, segs))
    late = [_seg("hook", "x", ["F1"]), _seg("beat", "y", ["F1"]), _seg("beat", "z", ["F2"]), _seg("outro", "w", [])]
    errs = V.plan_problems({**PLAN, "stake_fact": "F2"}, facts, late)
    assert errs == ["plan.stake_fact F2 is not cited in segment 1 or 2; use it early, or say in "
                    "plan.early_exception why it can't come first"]
    assert V.plan_problems({**PLAN, "stake_fact": "F2", "early_exception": "F2 needs F1 explained first"},
                           facts, late) == []
    warns = []
    old_hooks = {**PLAN, "hooks": [{"text": "a", "clear": 5}, {"text": "b"}, {"text": "c"}]}
    assert V.plan_problems(old_hooks, facts, segs, warns) == []  # untyped hooks: a warning, not an error
    assert any("type" in w for w in warns) and any("scroll" in w for w in warns)
    errs, _ = _check(story, plan={**PLAN, "best_fact": ["F1"]})  # odd values are reported, never raised
    assert any("plan.best_fact must be a fact id" in e for e in errs)


def test_spelled_numbers_a_hundred_and_stacked_scales():
    assert spelled_numbers("a hundred and eighty one") == {"181"}
    assert all_numbers("finished on a hundred and eighty one") == {"181"}
    assert spelled_numbers("a hundred and fourteen runs") == {"114"}
    assert spelled_numbers("fifteen thousand crore rupees") == {"15000"}
    assert spelled_numbers("one hundred and five people, two thousand five hundred cars") == {"105", "2500"}


def test_publish_at_is_the_run_start_in_ist(story):
    from newsreels.brief import publish_at
    write_json(story.run_dir / "run.json", {"created": "2026-11-24T07:13:11+00:00"})
    assert publish_at(story) == "2026-11-24T12:43:11+05:30"
    (story.run_dir / "run.json").unlink()
    assert publish_at(story).endswith("+05:30")


def test_allowed_short_forms_with_digits_are_not_number_claims(story):
    facts = [{"id": "F1", "text": "Only BS-VI vehicles may enter Delhi from 2026", "sources": ["a1", "a2"],
              "status": "confirmed"}] + FACTS[1:]
    segs = json.loads(json.dumps(_segs()))
    segs[0] = _seg("hook", "Only BS6 vehicles may enter Delhi.", ["F1"])
    errs, _ = _check(story, segs, facts, plan={**PLAN, "stake_fact": "F1", "best_fact": "F1"})
    assert not [e for e in errs if "number" in e], errs
