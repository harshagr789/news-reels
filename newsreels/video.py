"""The video pass: a director agent plans the picture for an already-voiced script (video.json).

The narration is fixed by the time this runs; the director decides what the viewer SEES while it plays:
which media is on screen and on which spoken word it cuts, and a headline per segment that adds what the
voice does not say (a number, a date, a who-is-who). Animated text cards (lists, timelines, prices) are an
opt-in extra per story (`nr cards <story>` or "cards": true in story.json); by default the reel has none.
If the director fails, the timeline falls back to the script's own on-screen text and media."""
from __future__ import annotations

import copy
import re

from .agent import run_agent, skill_text
from .config import load_settings
from .state import Story
from .util import all_numbers, read_json, words, write_json

CARD_TYPES = ("list", "timeline", "price", "explain")
SKILL = "reel-director"
HEDGE = re.compile(r"\b(unconfirmed|not (?:a )?forecasts?|not confirmed|current models?|reference models?|"
                   r"for illustration|file (?:photo|image))\b", re.I)
POLISH = ("one item for", "plain text card", "highlights package", "opens on")  # warnings worth one more round


def cards_enabled(story: Story) -> bool:
    flag = story.spec.get("cards")
    return bool(load_settings().get("video.cards", False) if flag is None else flag)


def set_cards(story: Story, on: bool) -> None:
    spec = story.spec
    spec["cards"] = bool(on)
    write_json(story.p("story.json"), spec)


def _tok(t: str) -> str:
    return re.sub(r"[^\w]+", "", str(t).lower())


def spoken_in(seg_words: list[dict], anchor: str) -> float | None:
    """Start time of `anchor` (a word or short phrase) within one segment's words, or None."""
    want = [_tok(x) for x in str(anchor or "").split() if _tok(x)]
    toks = [_tok(w["text"]) for w in seg_words]
    for i in range(len(toks) - len(want) + 1):
        if want and all(toks[i + j] == want[j] or toks[i + j].rstrip("s") == want[j].rstrip("s")
                        for j in range(len(want))):
            return float(seg_words[i]["start"])
    return None


def narration(story: Story) -> dict:
    """What the director works from: each segment's spoken text with word timings, and the script's plan."""
    sc = read_json(story.p("script.json"), {}) or {}
    vo = read_json(story.p("audio", "words.json"), {}) or {}
    ws = vo.get("words", [])
    segs = []
    for i, g in enumerate(sc.get("segments", [])):
        sw = [w for w in ws if w.get("seg") == i]
        segs.append({"n": i + 1, "role": g.get("role"), "text": g.get("text"),
                     "start": round(sw[0]["start"], 2) if sw else None, "end": round(sw[-1]["end"], 2) if sw else None,
                     "words": " ".join(f"{w['text']}@{w['start']:.2f}" for w in sw),
                     "facts": g.get("facts", []), "script_onscreen": g.get("onscreen"),
                     "script_media": g.get("media"), "script_stat": g.get("stat")})
    return {"duration": vo.get("duration"), "cards": cards_enabled(story), "segments": segs}


def _seg_words(story: Story) -> list[list[dict]]:
    sc = read_json(story.p("script.json"), {}) or {}
    ws = (read_json(story.p("audio", "words.json"), {}) or {}).get("words", [])
    return [[w for w in ws if w.get("seg") == i] for i in range(len(sc.get("segments", [])))]


def _repeats(on: str, text: str) -> bool:
    ow = [w.lower() for w in words(on) if not re.search(r"\d", w)]
    spoken = {w.lower() for w in words(text)}
    return len(ow) >= 2 and len(ow) == len(words(on)) and sum(w in spoken for w in ow) / len(ow) >= 0.8


def check_video(story: Story, info: dict, cards: bool | None = None) -> tuple[list[str], list[str], dict | None]:
    """Validate video.json against the voiced script, the media list and the dossier facts."""
    s = load_settings()
    cards = cards_enabled(story) if cards is None else cards
    v = read_json(story.p("video.json"), None)
    sc = read_json(story.p("script.json"), {}) or {}
    segs = sc.get("segments", [])
    if not isinstance(v, dict) or not isinstance(v.get("segments"), list):
        return ["video.json is missing or has no 'segments' list"], [], None
    if len(v["segments"]) != len(segs):
        return [f"video.json has {len(v['segments'])} segments; the script has {len(segs)} (one per script "
                "segment, same order)"], [], None
    facts = {f["id"]: f for f in (read_json(story.p("dossier.json"), {}) or {}).get("facts", [])}
    usable = {k: m for k, m in info.items() if not m.get("blocked")}
    sw = _seg_words(story)
    max_on = int(s.get("script.max_onscreen_words", 5))
    errs, warns = [], []
    prev_last = None
    n_cards = 0
    plan: list[dict] = []
    dur = float((read_json(story.p("audio", "words.json"), {}) or {}).get("duration") or 0)
    for i, (g, vg) in enumerate(zip(segs, v["segments"]), 1):
        tag = f"segment {i} ({g.get('role')})"
        if not isinstance(vg, dict):
            errs.append(f"{tag}: must be an object")
            continue
        own = list(vg.get("facts") or []) + [f for c in vg.get("cards") or [] if isinstance(c, dict)
                                             for f in c.get("facts") or []]
        cited = list(dict.fromkeys(list(g.get("facts") or []) + own))
        if unknown := [f for f in own if f not in facts]:
            errs.append(f"{tag}: unknown fact ids {unknown}")
        fact_nums = all_numbers(" ".join(facts[f]["text"] for f in cited if f in facts))
        text = str(g.get("text", ""))
        words_i = sw[i - 1] if i - 1 < len(sw) else []
        seg_len = (words_i[-1]["end"] - words_i[0]["start"]) if words_i else 0.0

        on = str(vg.get("onscreen", "")).strip()
        limit = max_on + (1 if g.get("role") == "outro" else 0)
        if not on:
            errs.append(f"{tag}: 'onscreen' is empty")
        elif len(words(on)) > limit:
            errs.append(f"{tag}: onscreen '{on}' is over {limit} words")
        if re.search(r"[\"\u201c\u201d]", on) or re.search(r"\byour take\b", on, re.I):
            errs.append(f"{tag}: no quote marks or 'your take' in onscreen")
        if ";" in on or HEDGE.search(on):
            errs.append(f"{tag}: onscreen '{on}' reads like a disclaimer; give one engaging fact the voice does "
                        "not say (no semicolons, no 'unconfirmed' / 'not forecasts' / 'current models')")
        if bad := sorted(all_numbers(on) - fact_nums):
            errs.append(f"{tag}: onscreen number(s) {bad} must match a cited fact exactly (add the fact id to "
                        "this segment's 'facts')")
        if on and _repeats(on, text):
            errs.append(f"{tag}: onscreen '{on}' repeats the narration; show what the voice does not say (a "
                        "number, date, name, the plain meaning)")

        if "stat" in vg and vg["stat"]:
            st = vg["stat"]
            if not isinstance(st, dict) or not all_numbers(str(st.get("value", ""))):
                errs.append(f"{tag}: stat.value must be a number like '6.1%'")
            elif bad := sorted(all_numbers(str(st["value"])) - fact_nums):
                errs.append(f"{tag}: stat value {bad} must match a cited fact exactly")
            elif len(words(str(st.get("label", "")))) > 5:
                errs.append(f"{tag}: stat.label is over 5 words")

        shots = vg.get("shots")
        if not isinstance(shots, list) or not 1 <= len(shots) <= 5:
            errs.append(f"{tag}: give 1-5 shots")
            shots = []
        for k, sh in enumerate(shots):
            m = sh.get("media") if isinstance(sh, dict) else None
            if m != "card" and m not in info:
                errs.append(f"{tag} shot {k + 1}: media {m!r} is not an id from `nr media` (or 'card')")
            elif m != "card" and info[m].get("blocked"):
                errs.append(f"{tag} shot {k + 1}: media {m!r} is a watermarked stock preview")
            if k and not (sh.get("anchor") if isinstance(sh, dict) else None):
                errs.append(f"{tag} shot {k + 1}: needs an 'anchor' (the spoken word it cuts on)")
            elif k and spoken_in(words_i, sh["anchor"]) is None:
                errs.append(f"{tag} shot {k + 1}: anchor {sh['anchor']!r} is not spoken in this segment")
        ids = [sh.get("media") for sh in shots if isinstance(sh, dict)]
        times = [spoken_in(words_i, sh.get("anchor")) for sh in shots[1:] if isinstance(sh, dict)]
        if None not in times and times != sorted(times):
            warns.append(f"{tag}: shots are not in spoken order")
        if seg_len > 3.5 and len(usable) >= 4 and len({x for x in ids if x != "card"}) < 2:
            # honesty beats movement: one fitting item is re-framed by the renderer rather than cutting to
            # something unrelated
            warns.append(f"{tag}: one item for {seg_len:.1f}s; cut to a second one if anything else fits")
        if g.get("role") == "hook" and ids and info.get(ids[0], {}).get("graphic"):
            errs.append(f"{tag}: open the reel on a clip or real photo, not a screenshot/chart ({ids[0]})")
        if ids and ids[0] != "card" and ids[0] == prev_last and len(usable) >= 4:
            errs.append(f"{tag}: starts on {ids[0]}, the item the previous segment ended on; open on another one")
        prev_last = ids[-1] if ids else None
        # how long each item stays up: from its cue word to the next cut (or the next segment)
        s0 = words_i[0]["start"] if words_i else 0.0
        s1 = next((w[0]["start"] for w in sw[i:] if w), dur)
        cuts = [s0] + [spoken_in(words_i, sh.get("anchor")) or s0 for sh in shots[1:] if isinstance(sh, dict)]
        for k, m in enumerate(ids):
            a = 0.0 if i == 1 and k == 0 else cuts[k]
            b = cuts[k + 1] if k + 1 < len(cuts) else s1
            plan.append({"seg": i - 1, "media": m if m in info or m == "card" else "card", "start": a,
                         "end": max(a, b)})

        cs = vg.get("cards") or []
        if cs and not cards:
            errs.append(f"{tag}: text cards are OFF for this story; remove 'cards'")
            continue
        for k, c in enumerate(cs):
            ct = f"{tag} card {k + 1}"
            n_cards += 1
            if not isinstance(c, dict) or c.get("type") not in CARD_TYPES:
                errs.append(f"{ct}: type must be one of {', '.join(CARD_TYPES)}")
                continue
            if len(words(str(c.get("title", "")))) > 6:
                errs.append(f"{ct}: title is over 6 words")
            if c.get("anchor") and spoken_in(words_i, c["anchor"]) is None:
                errs.append(f"{ct}: anchor {c['anchor']!r} is not spoken in this segment")
            items = c.get("items") or []
            if c["type"] in ("list", "timeline") and not 2 <= len(items) <= 5:
                errs.append(f"{ct}: a {c['type']} card needs 2-5 items (one item is just a headline)")
            elif c["type"] == "price" and not 1 <= len(items) <= 4:
                errs.append(f"{ct}: give 1-4 prices")
            if c["type"] == "price" and any(not all_numbers(str(it.get("value", ""))) for it in items
                                            if isinstance(it, dict)):
                errs.append(f"{ct}: every price item needs a value with the number")
            shown = " ".join([str(c.get("title", "")), str(c.get("text", ""))] +
                             [f"{it.get('label', '')} {it.get('value', '')} {it.get('sub', '')}" for it in items
                              if isinstance(it, dict)])
            if bad := sorted(all_numbers(shown) - fact_nums):
                errs.append(f"{ct}: number(s) {bad} must match a cited fact exactly")
            for it in items:
                if isinstance(it, dict) and it.get("anchor") and spoken_in(words_i, it["anchor"]) is None:
                    errs.append(f"{ct}: item anchor {it['anchor']!r} is not spoken in this segment")
    if cards and not n_cards:
        warns.append("cards are ON but no segment has a card")
    from . import gates
    if v["segments"] and isinstance(v["segments"][0], dict) and (p := gates.hook_text_problem(
            str(v["segments"][0].get("onscreen", "")))):
        errs.append(f"segment 1 (hook): {p}")
    g_errs, g_warns = gates.split(gates.evaluate(plan, info, segs, read_json(story.p("dossier.json"), {}) or {},
                                                 **plan_context(story), dur=dur or None))
    return errs + g_errs, warns + g_warns, v


def plan_context(story: Story) -> dict:
    """Event date and markets flag for the gates (stale footage, generic b-roll)."""
    from .footage import beat_of, event_date
    s = load_settings()
    return {"event": event_date(story), "markets": beat_of(story) in (s.get("media.generic_beats") or ["markets"])}


def apply_video(script: dict, video: dict | None, cards: bool) -> dict:
    """The script as the timeline should draw it: the director's on-screen text, shots and (if on) cards."""
    sc = copy.deepcopy(script)
    vsegs = (video or {}).get("segments") or []
    for i, g in enumerate(sc.get("segments", [])):
        vg = vsegs[i] if i < len(vsegs) and isinstance(vsegs[i], dict) else None
        if vg:
            if vg.get("onscreen"):
                g["onscreen"] = vg["onscreen"]
                g.pop("onscreen_plain", None)
            if "stat" in vg:
                g["stat"] = vg["stat"]
            shots = [sh for sh in vg.get("shots") or [] if isinstance(sh, dict) and sh.get("media")]
            if shots:
                g["media"] = list(dict.fromkeys(sh["media"] for sh in shots))
                g["cues"] = [{"media": sh["media"], **({"anchor": sh["anchor"]} if k and sh.get("anchor") else {})}
                             for k, sh in enumerate(shots)]
            if cards and vg.get("cards"):
                g["visuals"] = vg["cards"]
        if not cards:
            g.pop("visuals", None)
    return sc


def make_video(story: Story, log) -> dict:
    """Run the director agent until video.json passes the check; on failure fall back to the script's plan."""
    s = load_settings()
    out = story.p("video.json")
    rejected = story.p("video.rejected.json")
    if not s.get("video.director", True):
        out.unlink(missing_ok=True)
        return {"skipped": "video.director is off"}
    cards = cards_enabled(story)
    info = {m["id"]: m for m in read_json(story.p("media_index.json"), []) or []}
    out.unlink(missing_ok=True)
    rejected.unlink(missing_ok=True)
    prompt = (skill_text(SKILL) + f"\n\n---\nTEXT CARDS: {'ON' if cards else 'OFF'} for this story.\n"
              "Your working folder is this story's folder. Start with `nr narration`, `nr media` and `nr dossier`. "
              "Write video.json, then run `nr check-video` until ok.")
    kw = dict(cwd=story.dir, log=story.p("logs", "video.log"), allow=["shell(nr:*)", f"write({out})"],
              timeout_min=float(s.get("agents.timeout_min.video", 8)), env={"NEWSREELS_STORY": story.dir})
    try:
        res = run_agent(prompt, name="video", **kw)
        errs, warns, v = check_video(story, info, cards)
        tries = 1
        while errs and tries < int(s.get("video.max_attempts", 3)):
            tries += 1
            log(f"video: {len(errs)} problem(s), sending them back", story.name)
            res = run_agent("The video check failed. Fix these problems in video.json and run `nr check-video` "
                            "until ok:\n- " + "\n- ".join(errs), resume=res.session_id, name=f"video-fix-{tries}",
                            **kw)
            errs, warns, v = check_video(story, info, cards)
        polish = [w for w in warns if any(k in w for k in POLISH) and "nothing stronger" not in w]
        if not errs and polish:
            log(f"video: polishing {len(polish)} weak spot(s)", story.name)
            good = out.read_text(encoding="utf-8")
            res = run_agent("video.json passes, but the picture can be better. Fix these where a fitting item "
                            "exists (keep everything else), then run `nr check-video` until ok:\n- "
                            + "\n- ".join(polish), resume=res.session_id, name="video-polish", **kw)
            errs, warns, v = check_video(story, info, cards)
            if errs:  # the polish broke it: keep the version that passed
                out.write_text(good, encoding="utf-8")
                errs, warns, v = check_video(story, info, cards)
    except Exception as e:  # noqa: BLE001  - the reel can still use the script's own plan
        errs, warns, v = [f"director failed: {type(e).__name__}: {e}"], [], None
    if errs:
        if out.exists():
            out.replace(rejected)
        log(f"video: using the script's plan ({errs[0][:120]})", story.name)
        return {"fallback": "script", "errors": errs[:4]}
    segs = v["segments"]
    return {"segments": len(segs), "shots": sum(len(g.get("shots") or []) for g in segs),
            "cards": sum(len(g.get("cards") or []) for g in segs), "cards_on": cards,
            "onscreen": [g.get("onscreen") for g in segs], "warnings": warns}
