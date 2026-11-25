"""The owner's rule (no outlet names, 'Source:', 'per <Outlet>' or 'according to' on screen, in the title or in
the caption) and spoken-number parsing."""
import test_core
from test_core import BF, PLAN, _dossier

from newsreels import validate as V
from newsreels.util import all_numbers, spelled_numbers, write_json
from newsreels.validate import check_script

story = test_core.story
FACTS = [{"id": "F1", "text": "Jio plans 1,600 satellites", "sources": ["a1", "a2"], "status": "confirmed"},
         {"id": "F2", "text": "Talks with ISRO began", "sources": ["a1", "a2"], "status": "confirmed"}]
FILLER = "More detail here. " * 7


def _seg(role, text, facts, media="m01", on="SHORT TEXT"):
    return {"role": role, "text": text, "onscreen": on, "facts": facts, "media": media}


def test_owner_rule_no_sources_on_screen_title_or_caption(story):
    segs = [_seg("hook", "Jio plans 1,600 satellites for India.", ["F1"]),
            _seg("beat", "Talks with ISRO began. " + FILLER, ["F2"], "m02", on="Analyst outlook | Source: Mint"),
            _seg("beat", "More detail here. " + FILLER, ["F1"], on="Bonn: June 2027, per Firstpost"),
            _seg("outro", "Would you switch?", [], "m02")]
    write_json(story.p("dossier.json"), {**_dossier(), "facts": FACTS})
    write_json(story.p("script.json"), {"segments": segs, "plan": PLAN, "title": "Reuters: Jio plans satellites",
                                        "caption": "Jio plans satellites.\nTalks began, according to The Hindu."})
    joined = "\n".join(check_script(story, {"m01", "m02"}, BF)[0])
    assert "onscreen 'Analyst outlook | Source: Mint' shows 'Mint', 'Source:'" in joined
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
                     {"role": "outlet", "outlet": "Rediff.com"}, {"role": "official", "outlet": "Apple Newsroom India"}]}
    names = V.outlet_names(d)
    assert {"Republic World", "ANI", "AFP", "WION", "Rediff", "Bloomberg"} <= set(names)
    assert "Apple Newsroom India" not in names


def test_spelled_numbers_a_hundred_and_stacked_scales():
    assert spelled_numbers("a hundred and eighty one") == {"181"}
    assert all_numbers("finished on a hundred and eighty one") == {"181"}
    assert spelled_numbers("fifteen thousand crore rupees") == {"15000"}
    assert spelled_numbers("one hundred and five people, two thousand five hundred cars") == {"105", "2500"}
