"""Voice direction: before the narration is voiced, a voice-director agent turns the approved script into a
performance - one tone for the reel, at most one stressed (CAPS) word per segment, newsreader punctuation and
IPA for hard names - written to audio/delivery.json.

The words never change: validate.delivery_problems checks the text against script.json, and voice.py uses the
file only when its script_hash matches and it passes that check. Directing never blocks a story: on any failure
the file records its problems and the voice reads the plain script."""
from __future__ import annotations

import hashlib
import json
import time

from .agent import run_agent, skill_text
from .config import SKILLS, load_settings
from .state import Story
from .themes import story_theme
from .util import read_json, write_json
from .validate import _caps, _perf_tokens, delivery_problems, script_hash

SKILL = "voice-director"
DRAFT = "audio/delivery.draft.json"


def skill_fp() -> str:
    """Changes when the director's instructions change (a stored delivery is then directed again)."""
    p = SKILLS / SKILL / "SKILL.md"
    return hashlib.sha1(p.read_bytes()).hexdigest()[:12] if p.exists() else ""


def emphasis(script: dict, delivery: dict) -> list[str]:
    """The words the director put in CAPS (initialisms already in capitals in the script don't count)."""
    out = []
    for g, dg in zip(script.get("segments") or [], delivery.get("segments") or []):
        a, b = _perf_tokens(g.get("text", "")), _perf_tokens((dg or {}).get("text", ""))
        out += [y for x, y in zip(a, b) if x.lower() == y.lower() and _caps(y) and not _caps(x)]
    return out


def read_draft(story: Story) -> tuple[dict | None, list[str]]:
    """The agent's draft (the script_hash is ours to add) and its problems."""
    script = read_json(story.p("script.json"), {}) or {}
    try:
        d = read_json(story.p(*DRAFT.split("/")), None)
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        return None, [f"{DRAFT} is not valid JSON: {e}"]
    if not isinstance(d, dict):
        return None, [f"no delivery written to {DRAFT}"]
    d.pop("script_hash", None)
    d.setdefault("names", {})
    return d, delivery_problems(script, d)


def _prompt(story: Story, script: dict) -> str:
    spec = story.spec
    dossier = read_json(story.p("dossier.json"), {}) or {}
    ents = dossier.get("entities") or {}
    names = [str(x) for k in ("people", "places", "organisations", "products") for x in ents.get(k) or []][:30]
    segs = [{"seg": i, "role": g.get("role"), "text": g.get("text", "")}
            for i, g in enumerate(script.get("segments") or [])]
    return (skill_text(SKILL) + "\n\n---\nYOUR REEL\n"
            f"TITLE: {script.get('title') or spec.get('title', '')}\n"
            f"THEME: {story_theme(spec)}\n"
            f"SENSITIVITY: {dossier.get('sensitivity') or 'none'}\n"
            f"NAMES IN THE DOSSIER (people, places, organisations): {'; '.join(names) or 'none listed'}\n"
            "SCRIPT SEGMENTS (approved; the words are final):\n"
            + json.dumps(segs, ensure_ascii=False, indent=1) +
            f"\n\nYour working folder is this story's folder. Write {DRAFT}, run `nr check-delivery` and fix "
            "it until ok. Do nothing else.")


def _summary(script: dict, d: dict, **extra) -> dict:
    return {"tone": d.get("tone"), "emphasis": emphasis(script, d), "names": sorted(d.get("names") or {}), **extra}


def make_delivery(story: Story, log=None) -> dict:
    """Direct the voice for this story's script (audio/delivery.json). Never raises: a failure is a warning
    in the returned summary and the voice falls back to the plain script."""
    say = log or (lambda m: None)
    s = load_settings()
    out = story.p("audio", "delivery.json")
    draft = story.p(*DRAFT.split("/"))
    if not s.get("voice.director.enabled", True):
        out.unlink(missing_ok=True)
        return {"skipped": "voice.director.enabled is off"}
    t0 = time.monotonic()
    script, h, fp = {}, "", ""
    try:
        script = read_json(story.p("script.json"), {}) or {}
        h, fp = script_hash(script), skill_fp()
        old = read_json(out, None)
        if (isinstance(old, dict) and old.get("script_hash") == h and old.get("director") == fp
                and not delivery_problems(script, old)):
            say(f"voice director: reusing delivery.json (tone {old.get('tone')})")
            return _summary(script, old, reused=True)
        out.unlink(missing_ok=True)
        draft.unlink(missing_ok=True)
        draft.parent.mkdir(parents=True, exist_ok=True)
        kw = dict(cwd=story.dir, log=story.p("logs", "voice-director.log"),
                  allow=["shell(nr:*)", f"write({draft})"], env={"NEWSREELS_STORY": story.dir},
                  timeout_min=float(s.get("voice.director.timeout_min", 6)))
        res = run_agent(_prompt(story, script), name="voice-director", **kw)
        d, probs = read_draft(story)
        rounds = 1
        if probs:
            rounds = 2
            say(f"voice director: {len(probs)} problem(s), one correction round")
            res = run_agent(f"`nr check-delivery` reports these problems. Fix them in {DRAFT} (same words as the "
                            "script, only CAPS and punctuation change), then run `nr check-delivery` until ok:\n- "
                            + "\n- ".join(probs), resume=res.session_id, name="voice-director-fix", **kw)
            d, probs = read_draft(story)
        if d is not None and probs and all(p.startswith("names: ") for p in probs):
            # only some IPA entries are bad: keep the performance, drop those names
            d["names"] = {k: v for k, v in (d.get("names") or {}).items()
                          if isinstance(k, str) and not any(p.startswith(f"names: '{k}'") for p in probs)}
            dropped = probs
            probs = delivery_problems(script, d)
            if not probs:
                d["notes"] = (str(d.get("notes") or "") + f" [dropped names: {'; '.join(dropped)}]").strip()
    except Exception as e:  # noqa: BLE001 - directing is an extra: the plain script can always be voiced
        d, probs, rounds = None, [f"director failed: {type(e).__name__}: {str(e)[:200]}"], 0
    secs = round(time.monotonic() - t0)
    try:
        if probs:
            write_json(out, {"script_hash": h, "tone": "neutral",
                             "segments": [{"seg": i, "text": g.get("text", "")}
                                          for i, g in enumerate(script.get("segments") or [])],
                             "names": {}, "notes": "director output rejected: the voice reads the plain script",
                             "director": fp, "problems": probs, "rejected": d})
        else:
            write_json(out, {"script_hash": h, "tone": d["tone"], "segments": d["segments"],
                             "names": d.get("names") or {}, "notes": str(d.get("notes") or ""), "director": fp})
        draft.unlink(missing_ok=True)
    except Exception as e:  # noqa: BLE001
        probs = probs + [f"could not write delivery.json: {e}"]
    if probs:
        say(f"voice director: plain script ({probs[0][:120]})")
        return {"fallback": "plain script", "seconds": secs, "warnings": probs[:4]}
    summ = _summary(script, d, seconds=secs, rounds=rounds)
    say(f"voice director: tone {summ['tone']}, emphasis {summ['emphasis'] or 'none'}, "
        f"{len(summ['names'])} IPA name(s) in {secs}s")
    return summ
