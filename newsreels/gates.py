"""Visual quality, accuracy and risk gates for a reel's picture (what is on screen, when, and how it is framed).

A *plan* is a list of shots {"seg": i, "media": id | "card", "start": s, "end": s}. The same checks run on
- the scriptwriter's media lists (approximate times; `plan_from_script`, validate.check_script),
- the director's video.json (cut times from the spoken anchors; video.check_video),
- the built timeline (`plan_from_timeline`, qc.run_qc), plus framing checks only a timeline has (`framing`).

Every finding is (code, level, message). Levels:
- "defect": a clear defect (blocked item on screen, broken shot, stale footage presented as the event): an error
  for the script/video agents and a QC failure.
- "fix": the agent can fix it with items the index already has: an error for script/video (the agent re-plans),
  a warning in QC (a finished reel is not thrown away for it).
- "warn": advice - nothing better exists, or the check is a heuristic: a warning everywhere.
- "note": for the human only (a QC warning, never shown to the agents): e.g. one outlet's match footage filling
  the reel when nobody else has footage - telling the director would only trade the match for stills.

Media fields used (media_index.json): kind, graphic, faces, luma, origin, rights, credit/channel, source_url,
published/days_after_event, generic, blocked, and the checker's `check` {relevance, category, problems}. Items
without a checker label fall back to guesses from their `shot` text; guesses never block. Thresholds live in
settings.yaml `gates:`."""
from __future__ import annotations

import re
from datetime import date

from .config import load_settings

DEFAULTS = {
    "min_reel_s": 15.0, "min_distinct": 5, "max_item_share": 0.30, "max_static_share": 0.30, "dark_luma": 22.0,
    "max_nonofficial_clip_s": 6.0, "max_source_share": 0.50, "max_match_run": 3,
    "max_upscale_warn": 2.7, "max_upscale_fail": 4.0, "max_boxed_share": 0.45, "max_subject_lost": 0.25,
    "max_dark_s": 2.0,
}
STATIC = {"logo", "building"}
FLAT = {"chart", "document", "screen"}
NOT_A_PERSON = STATIC | FLAT
SOFT_PROBLEMS = {"heavy_overlay", "low_quality", "tiny_subject", "unrelated_ticker"}
STATIC_GUESS = re.compile(r"\b(logos?|wordmark|emblem|signage|signboard|headquarters|HQ|building|exterior|facade)\b",
                          re.I)
DATE_WORDS = re.compile(r"^(?:\d{1,4}(?:st|nd|rd|th)?|jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|"
                        r"july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?|"
                        r"mon(?:day)?|tue(?:sday)?|wed(?:nesday)?|thu(?:rsday)?|fri(?:day)?|sat(?:urday)?|"
                        r"sun(?:day)?|on|from|since|till|until|by|the|of)$", re.I)


def cfg(key: str):
    v = load_settings().get(f"gates.{key}", DEFAULTS[key])
    return DEFAULTS[key] if v is None else v


# ------------------------------------------------------------------ what an item is
def label(m: dict | None) -> dict:
    return (m or {}).get("check") or {}


def category(m: dict | None) -> tuple[str | None, bool]:
    """(category, labelled). Unlabelled items: 'chart' for detected graphics, a static guess from the shot text."""
    c = label(m).get("category")
    if c:
        return c, True
    if not m:
        return None, False
    if m.get("graphic"):
        return "chart", False
    g = STATIC_GUESS.search(str(m.get("shot", "")))
    if g:
        return ("building" if g.group(1).lower() in ("headquarters", "hq", "building", "exterior", "facade")
                else "logo"), False
    return None, False


def relevance(m: dict | None) -> str | None:
    r = label(m).get("relevance")
    return r or ("generic" if (m or {}).get("generic") else None)


def is_generic(m: dict | None) -> bool:
    return bool((m or {}).get("generic")) or relevance(m) == "generic"


def origin(m: dict) -> str:
    return m.get("origin") or ("official" if m.get("rights") in ("official", "cc") else "web")


def days_after(m: dict, event: date | None) -> int | None:
    d = m.get("days_after_event")
    if d is None and event and m.get("published"):
        try:
            d = (date.fromisoformat(str(m["published"])[:10]) - event).days
        except ValueError:
            d = None
    return d


def stale_days() -> float:
    return float(load_settings().get("footage.stale_days_before", 1))


def is_stale(m: dict, event: date | None) -> bool:
    d = days_after(m, event)
    return d is not None and d < -stale_days()


def is_dark(m: dict | None) -> bool:
    lu = (m or {}).get("luma")
    return lu is not None and float(lu) < float(cfg("dark_luma"))


def weak(m: dict | None, markets: bool = False) -> tuple[str | None, bool]:
    """Why an item makes a weak opening (None if it doesn't), and whether that is certain (measured or labelled)
    rather than guessed."""
    if m is None:
        return "a plain text card", True
    if m.get("graphic"):
        return "a screenshot/chart", True
    c, labelled = category(m)
    if c in STATIC | FLAT:
        return f"a {c}", labelled
    if is_dark(m):
        return "a dark frame", True
    if is_generic(m) and not markets:
        return "generic b-roll, not the event", True
    return None, False


def strength(m: dict | None, markets: bool = False) -> float:
    """How strong an item is as an opening shot or cover: the event itself, people and action, faces, motion."""
    if m is None:
        return -10.0
    s = 0.0
    why, certain = weak(m, markets)
    if why:
        s -= 3.0 if certain else 1.5
    s += {"exact": 2.0, "related": 1.0, None: 0.5}.get(relevance(m), 0.0)
    s += {"action": 2.0, "person": 1.5, "crowd": 1.0, "product": 1.0}.get(category(m)[0], 0.0)
    s += 1.0 if m.get("faces") else 0.0
    s += 0.5 if m.get("kind") == "clip" else 0.0
    s -= 0.75 * len(SOFT_PROBLEMS & set(label(m).get("problems") or []))
    from .media_quality import quality_of
    s -= {"low": 0.75, "poor": 1.5}.get(quality_of(m).get("tier") or "good", 0.0)  # soft: a weak opening/cover
    return s


def event_fit(m: dict, event: date | None, markets: bool = False) -> bool:
    """May sit under a line that describes the event itself."""
    return not m.get("blocked") and not m.get("file_only") and not is_stale(m, event) and (markets or not is_generic(m))


def hook_fit(m: dict, event: date | None, markets: bool = False) -> bool:
    return event_fit(m, event, markets) and not weak(m, markets)[0] and relevance(m) != "wrong"


def hook_text_problem(onscreen: str) -> str | None:
    """A hook headline that is only a date ("24 Nov 2026", "Launched 23 November") says nothing about the news
    (it is also the cover headline)."""
    ws = re.findall(r"[A-Za-z0-9]+", str(onscreen or ""))
    if ws and all(DATE_WORDS.match(w) or STATUS_WORDS.match(w) for w in ws) and any(re.search(r"\d", w) for w in ws):
        return (f"the hook headline '{onscreen}' is only a date; say the news in 2-5 words (who did what, the "
                "score, the number); it is also the cover headline")
    return None


STATUS_WORDS = re.compile(r"^(launched|launches|announced|reported|confirmed|released|opened|opens|started|starts|"
                          r"begins?|began|ends?|ended|set|due|expected|scheduled|today|tomorrow|tonight|now|live|"
                          r"updated?)$", re.I)


# ------------------------------------------------------------------ people named in a line
def _name_keys(name: str) -> tuple[str, str]:
    parts = [p for p in re.findall(r"[A-Za-z][A-Za-z'.-]*", name) if len(p) > 1]
    if not parts:
        return "", ""
    return (parts[0] if len(parts) > 1 else ""), parts[-1]


def names(text: str, person: str) -> bool:
    """True when `text` names `person`: the full name, or the surname not preceded by another capitalised name
    ("Kaur" counts for Navneet Kaur, "Harmanpreet Kaur" does not)."""
    first, last = _name_keys(person)
    if len(last) < 4 and not first:
        return False
    raw = re.findall(r"[A-Za-z][A-Za-z'\u2019.-]*|[^\sA-Za-z]", str(text or ""))
    toks = [re.sub(r"['\u2019]s$", "", t.rstrip(".'-\u2019")) for t in raw]
    for i, t in enumerate(toks):
        if t.lower() != last.lower().rstrip("."):
            continue
        prev = toks[i - 1] if i else ""
        if not prev or not prev[:1].isupper() or (first and prev.lower() == first.lower()) or \
                prev.lower().rstrip(".") in TITLES or prev.lower() in SENTENCE_STARTS or \
                re.search(r"['\u2019]s$", raw[i - 1]):  # "India's Deepika"
            return True
    return False


SENTENCE_STARTS = {"then", "but", "and", "so", "when", "after", "as", "while", "now", "later", "also", "with", "for",
                   "meanwhile", "there", "here", "it", "that", "this", "the", "a", "an", "in", "on", "at", "by"}
TITLES = {"pm", "cm", "mr", "mrs", "ms", "dr", "president", "minister", "chief", "captain", "coach", "ceo", "judge",
          "justice", "senator", "governor", "sir", "shri", "smt", "skipper", "chairman", "founder", "general"}


# ------------------------------------------------------------------ plans
def plan_from_script(sc: dict, wps: float = 2.5) -> list[dict]:
    """Approximate shots from script.json media lists: each segment lasts its words / `wps` seconds, split
    evenly between its items (as the timeline does without cues)."""
    plan, t = [], 0.0
    for i, g in enumerate(sc.get("segments") or []):
        n = len(str(g.get("text", "")).split())
        d = max(0.5, n / wps)
        ms = g.get("media") if isinstance(g.get("media"), list) else [g.get("media")]
        ms = [x for x in ms if x] or ["card"]
        for k, m in enumerate(ms):
            plan.append({"seg": i, "media": m, "start": round(t + d * k / len(ms), 3),
                         "end": round(t + d * (k + 1) / len(ms), 3)})
        t += d
    return plan


def plan_from_timeline(tl: dict) -> list[dict]:
    end_all = float(tl.get("narrationEnd") or tl.get("duration") or 0)
    out = []
    for sh in tl.get("shots") or []:
        e = min(float(sh["end"]), end_all) if end_all else float(sh["end"])
        if e > sh["start"]:
            out.append({"seg": sh.get("seg", 0), "media": sh.get("media") or "card", "start": float(sh["start"]),
                        "end": e})
    return out


def _runs(plan: list[dict]) -> list[dict]:
    """Consecutive shots of the same item merged (what the viewer sees as one continuous shot)."""
    out: list[dict] = []
    for p in plan:
        if out and out[-1]["media"] == p["media"] and abs(out[-1]["end"] - p["start"]) < 0.05:
            out[-1] = {**out[-1], "end": p["end"]}
        else:
            out.append(dict(p))
    return out


def _words(t: str) -> set[str]:
    return {w.rstrip("s") for w in re.findall(r"[a-z0-9]+", str(t).lower()) if len(w) > 3}


def _source(m: dict) -> str:
    from .util import domain
    return (str(m.get("channel") or m.get("credit") or "").strip().lower()
            or domain(str(m.get("source_url") or "")) or "?")


def _ids(xs, n: int = 4) -> str:
    xs = list(xs)
    return ", ".join(xs[:n]) + (" ..." if len(xs) > n else "")


def evaluate(plan: list[dict], info: dict[str, dict], segs: list[dict], dossier: dict | None = None, *,
             event: date | None = None, markets: bool = False, dur: float | None = None) -> list[tuple[str, str, str]]:
    """Findings (code, level, message) for a shot plan. `segs`: the script segments (role, text, facts)."""
    out: list[tuple[str, str, str]] = []
    seen: set[str] = set()

    def add(code: str, level: str, msg: str) -> None:
        if msg not in seen:
            seen.add(msg)
            out.append((code, level, msg))

    shots = [p for p in plan if p["end"] > p["start"]]
    if not shots:
        return out
    dur = float(dur or max(p["end"] for p in shots))
    usable = {k: m for k, m in info.items() if not m.get("blocked")}
    secs: dict[str, float] = {}
    for p in shots:
        if p["media"] != "card" and p["media"] in info:
            secs[p["media"]] = secs.get(p["media"], 0.0) + min(p["end"], dur) - min(p["start"], dur)
    used = [k for k in secs if k in usable]
    roles = [g.get("role") for g in segs]
    hook_i = roles.index("hook") if "hook" in roles else 0
    hook_facts = set((segs[hook_i].get("facts") or []) if segs else [])
    event_segs = {hook_i} | {i for i, g in enumerate(segs) if hook_facts & set(g.get("facts") or [])}
    long_enough = dur >= float(cfg("min_reel_s"))

    # -------- composition: variety, one item hogging the reel, buildings and logos
    n_use = len(usable)
    if long_enough and n_use >= 2:
        need = min(int(cfg("min_distinct")), max(1, n_use - 1))
        if len(used) < need:
            spare = [k for k in usable if k not in secs]
            add("distinct", "fix", f"only {len(used)} different photos/clips are on screen but {n_use} usable items "
                f"exist; show at least {need} different ones (unused: {_ids(spare)})")
        limit = max(float(cfg("max_item_share")), round(1 / n_use + 0.1, 2))
        for k, t in sorted(secs.items(), key=lambda x: -x[1]):
            if t > limit * dur + 0.3:
                add("share", "fix", f"{k} is on screen for {t:.0f}s of {dur:.0f}s ({t / dur:.0%}); keep any one item "
                    f"under {limit:.0%} of the reel: cut to other items (footage of the same company, place or "
                    "product family fits too)")
    static = {k: t for k, t in secs.items() if category(info[k])[0] in STATIC}
    st_share = sum(static.values()) / dur if dur else 0.0
    if long_enough and st_share > float(cfg("max_static_share")):
        movers = [k for k, m in usable.items() if category(m)[0] not in STATIC | FLAT and not m.get("graphic")]
        labelled = all(category(info[k])[1] for k in static)
        doable = len(movers) * max(float(cfg("max_item_share")), 1 / max(1, n_use) + 0.1) >= \
            1 - float(cfg("max_static_share"))
        add("static", "fix" if labelled and doable else "warn",
            f"buildings/logos ({_ids(static)}) fill {st_share:.0%} of the reel (limit "
            f"{float(cfg('max_static_share')):.0%}); show people, action, the product or the place in use instead"
            + (f" ({_ids(k for k in movers if k not in secs)})" if any(k not in secs for k in movers) else ""))
    unl = [k for k in used if not label(info[k])]
    if unl and any(label(m) for m in info.values()):
        add("unlabelled", "note", f"no checker label for {_ids(unl)}: relevance/category gates are guesses")

    # -------- motion: a clip of the story exists but the reel is all stills
    if not any(info[k].get("kind") == "clip" for k in used):
        good = [k for k, m in usable.items() if m.get("kind") == "clip" and relevance(m) in ("exact", "related")]
        maybe = [k for k, m in usable.items() if m.get("kind") == "clip" and relevance(m) is None
                 and not is_dark(m) and not m.get("graphic")]
        if good:
            add("clip", "fix", f"no video on screen although clips of the story exist ({_ids(good)}); show the "
                "best one where the voice describes that moment")
        elif maybe:
            add("clip", "warn", f"no video on screen; unchecked clips exist ({_ids(maybe)})")

    # -------- the opening shot
    first = shots[0]
    m0 = info.get(first["media"]) if first["media"] != "card" else None
    why, certain = weak(m0, markets)
    if first["media"] == "map":  # refused by the video check directly ("opens on the map")
        why = None
    if why and not (m0 or {}).get("graphic"):  # graphics: refused by the script/video checks and QC directly
        better = sorted((k for k, m in usable.items() if hook_fit(m, event, markets)),
                        key=lambda k: -strength(usable[k], markets))
        add("hook", "fix" if certain and better else "warn",
            f"the reel opens on {first['media']} ({why}); open on a person, action or the event itself"
            + (f": {_ids(better, 3)}" if better else " (nothing stronger is available)"))

    # -------- text-only cards while pictures exist
    for i, g in enumerate(segs):
        if not any(p["media"] == "card" and p["seg"] == i for p in shots):
            continue
        fits = [k for k, m in usable.items() if (event_fit(m, event, markets) if i in event_segs else True)]
        if not fits:
            continue
        tag = f"segment {i + 1} ({g.get('role')})"
        add("card", "warn" if g.get("role") == "outro" else "fix",
            f"{tag} shows the plain text card while photos/clips exist; use the closest related item "
            f"(same product family, the company, the person, the place): {_ids(fits, 3)}")

    # -------- named people are shown when a picture of them exists
    people = [p for p in ((dossier or {}).get("entities") or {}).get("people") or [] if isinstance(p, str)]
    for i, g in enumerate(segs):
        on_screen = {p["media"] for p in shots if p["seg"] == i}
        for person in people:
            if not names(g.get("text", ""), person):
                continue
            of_p = [k for k, m in usable.items() if names(m.get("shot", ""), person)
                    and category(m)[0] not in NOT_A_PERSON]
            if of_p and not on_screen & set(of_p):
                add("person", "fix", f"segment {i + 1} ({g.get('role')}) names {person} but never shows them; cut to "
                    f"{_ids(of_p, 3)} on their name")

    # -------- accuracy: stale or generic footage where the voice describes the event
    for p in shots:
        m = info.get(p["media"])
        i = p["seg"]
        if not m or i not in event_segs:
            continue
        g = segs[i] if i < len(segs) else {}
        if m.get("file_only") and i == hook_i:
            fits = [k for k, x in usable.items() if event_fit(x, event, markets)]
            add("file", "fix" if fits else "warn",
                f"segment {i + 1} ({g.get('role')}): {p['media']} is archive/file footage (the checker's note); "
                "never under the hook" + (f": use {_ids(fits, 3)}" if fits else ""))
            continue
        tag = f"segment {i + 1} ({g.get('role')})"
        if is_stale(m, event) and not is_generic(m) and relevance(m) != "related":
            d = days_after(m, event)
            # labelled `exact` (presented as the event) but uploaded before it: a contradiction worth blocking;
            # unlabelled old uploads are usually file footage of the person/place, so only a warning
            level = ("defect" if i == hook_i else "fix") if relevance(m) == "exact" else "warn"
            add("stale", level,
                f"{tag}: {p['media']} was published {-d} days before the event ({event}), so it cannot show it; "
                "never use it where the voice describes what happened")
        elif is_generic(m) and not markets:
            fits = [k for k, x in usable.items() if event_fit(x, event, markets)]
            add("generic", "fix" if i == hook_i and fits else "warn",
                f"{tag}: {p['media']} is generic b-roll under a line that describes the event; show the event "
                "itself" + (f" ({_ids(fits, 3)})" if fits else ""))

    # -------- source risk: long non-official clips, one outlet's footage dominating, highlight montages
    runs = _runs(shots)
    for r in runs:
        m = info.get(r["media"])
        if not m or m.get("kind") != "clip" or origin(m) == "official" or n_use < 2:
            continue
        ln = min(r["end"], dur) - r["start"]
        if ln > float(cfg("max_nonofficial_clip_s")):
            add("long_clip", "fix", f"{r['media']} ({origin(m)} footage, {m.get('credit') or '?'}) runs {ln:.1f}s "
                f"in one go; keep each stretch of non-official footage under {float(cfg('max_nonofficial_clip_s')):.0f}s:"
                " cut away to another item and come back")
    by_src: dict[str, float] = {}
    for k, t in secs.items():
        if origin(info[k]) != "official" and info[k].get("rights") != "cc":
            by_src[_source(info[k])] = by_src.get(_source(info[k]), 0.0) + t
    for src, t in by_src.items():
        if long_enough and t > float(cfg("max_source_share")) * dur:
            others = [k for k, m in usable.items() if origin(m) == "official" or _source(m) != src]
            # blocking only when other sources have footage too: trading a match clip for stills is worse
            moving = [k for k in others if usable[k].get("kind") == "clip"]
            add("source_share", "fix" if moving else "note",
                f"{t / dur:.0%} of the reel is pictures/footage from one outlet ({src}); keep it under "
                f"{float(cfg('max_source_share')):.0%}" + (f" with {_ids(others, 3)}" if others else
                                                          " (no other source has material; fine for a one-off)"))
    run = 0
    for r in runs:
        m = info.get(r["media"]) or {}
        g = segs[r["seg"]] if r["seg"] < len(segs) else {}
        match = m.get("kind") == "clip" and origin(m) != "official" and category(m)[0] in ("action", "crowd")
        narrated = bool(_words(m.get("shot", "")) & _words(g.get("text", "")))
        run = run + 1 if match and not narrated else 0
        if run > int(cfg("max_match_run")):
            add("montage", "warn", f"{run} match/event clips in a row that the voice does not talk about (to "
                f"{r['end']:.0f}s) looks like a highlights package; cut to what is being said")
    # -------- repeats: every shot should show something new. Warnings only: when the material runs out, reuse
    # is allowed (nobody is sent round again for it)
    spare = [k for k, m in usable.items() if k not in secs and not m.get("run_reuse")]
    appear: dict[str, int] = {}
    for r in runs:
        if r["media"] in usable:
            appear[r["media"]] = appear.get(r["media"], 0) + 1
    hint = f"; show unused items instead ({_ids(spare)})" if spare else ""
    for k, n in appear.items():
        m = usable[k]
        if m.get("kind") == "clip":
            clip_len = float(m.get("duration") or 0)
            from .media import clip_scenes
            scenes = len(clip_scenes(m)) or 1
            if clip_len and secs.get(k, 0.0) > clip_len + 0.5:
                add("repeat", "warn", f"{k} is a {clip_len:.0f}s clip on screen for {secs[k]:.0f}s, so some of its "
                    f"footage plays twice{hint}")
            elif n > scenes:
                add("repeat", "warn", f"{k} has {scenes} camera scene(s) but comes back {n} times: the same scene "
                    f"again reads as the same video{hint}")
        elif n > 1:
            add("repeat", "warn", f"{k} is shown {n} times{hint}")
    for k in secs:
        if (usable.get(k) or {}).get("run_reuse"):
            add("repeat", "warn", f"{k} is also used in another reel of this run ({usable[k]['run_reuse']}); prefer "
                "material of this story only")
    return out


def split(findings: list[tuple[str, str, str]], blocking: set[str] | None = None,
          qc: bool = False) -> tuple[list[str], list[str]]:
    """(errors, warnings). For agents (qc=False) 'defect' and 'fix' findings are errors (only codes in `blocking`
    when given); for QC only defects are."""
    errs, warns = [], []
    for code, level, msg in findings:
        if level == "note" and not qc:
            continue
        hard = level == "defect" or (level == "fix" and not qc and (blocking is None or code in blocking))
        (errs if hard else warns).append(msg)
    return errs, warns


# ------------------------------------------------------------------ framing (timeline only)
def shot_upscale(sh: dict, m: dict) -> float:
    """How much the shot enlarges the source's pixels at its tightest (stack panels and contain views too)."""
    from .reframe import STACK_H, cover_scale
    from .timeline import H, W, _upscale
    zs = max(sh.get("zoom") or [1.0])
    if sh.get("fit") == "stack" and sh.get("px") and sh.get("panels"):
        return cover_scale(sh["px"], sh.get("box") or [0, 0, 1, 1], W, STACK_H) * \
            max(p.get("zoom", 1.0) for p in sh["panels"]) * zs
    if sh.get("fit") == "contain":
        px = sh.get("px") or m.get("px")
        if not px:
            return 1.0
        b = sh.get("box") or [0, 0, 1, 1]
        vx, vy, vw, vh = sh.get("view") or [0, 470, W, 640]
        return min(vw / (px[0] * (b[2] - b[0])), vh / (px[1] * (b[3] - b[1]))) * zs
    return _upscale(m) * zs


def malformed(sh: dict) -> str | None:
    if sh.get("kind") == "card" or (sh.get("media") or "card") == "card":
        return None
    if sh.get("kind") == "map":
        return None if (sh.get("map") or {}).get("cams") else "is a map without a camera (no places found)"
    if not sh.get("src"):
        return "has no source file"
    if float(sh.get("end", 0)) <= float(sh.get("start", 0)):
        return "ends before it starts"
    framed = any(sh.get(k) for k in ("cam", "track", "panels", "view", "box"))
    if framed and not sh.get("px"):
        return "has framing (cam/track/view/panels) but no source size (px)"
    b = sh.get("box")
    if b is not None and not (len(b) == 4 and 0 <= b[0] < b[2] <= 1 and 0 <= b[1] < b[3] <= 1):
        return f"box {b} is outside 0-1"
    if sh.get("fit") == "stack" and len(sh.get("panels") or []) < 2:
        return "is a split screen without 2 panels"
    for c in sh.get("cam") or []:
        if not (len(c) == 2 and all(-0.01 <= v <= 1.01 for v in c)):
            return f"camera {c} is outside the picture"
    return None


def framing(tl: dict, info: dict[str, dict]) -> tuple[list[tuple[str, str, str]], dict]:
    """Findings and metrics for a built timeline: broken shots, faces cut by the crop, clip subjects lost,
    enlargement, boxed (contain/stack) share, a boxed or dark opening."""
    from .bench import _shot_quality
    from .media_quality import quality_of, tier
    out: list[tuple[str, str, str]] = []
    shots = tl.get("shots") or []
    total = float(tl.get("duration") or 0) or 1.0
    narr = float(tl.get("narrationEnd") or total)
    boxed = dark = low_s = 0.0
    low_ids: set[str] = set()
    worst_up, cut_faces, lost, samples = 1.0, 0, 0, 0
    soft: dict[str, list[str]] = {}
    for j, sh in enumerate(shots):
        end = sh["end"] if j + 1 < len(shots) else total
        d = max(0.0, min(end, narr) - sh["start"])
        mid = sh.get("media") or "card"
        tag = f"shot {j + 1} ({mid}, {sh['start']:.1f}s)"
        bad = malformed(sh)
        if bad:
            out.append(("malformed", "defect", f"{tag} {bad}"))
            continue
        if sh.get("kind") in ("card", "map") or mid == "card":
            continue
        m = info.get(mid)
        if not m:
            out.append(("malformed", "defect", f"{tag}: {mid} is not in media_index.json"))
            continue
        if m.get("blocked"):
            out.append(("blocked", "defect", f"{tag}: {mid} is blocked ({m.get('blocked_why') or 'blocked'}) but "
                        "is on screen"))
        if sh.get("fit") in ("contain", "stack"):
            boxed += d
        dark += d if is_dark(m) else 0.0
        up = shot_upscale(sh, m)
        worst_up = max(worst_up, up)
        t = tier(m)
        if t in ("low", "poor") and (t == "poor" or sh.get("fit") != "contain"):
            low_s += d
            if mid not in low_ids:
                low_ids.add(mid)
                soft.setdefault("low_res", []).append(f"{j + 1} ({mid} {quality_of(m).get('why') or 'blurry'})")
        if up > float(cfg("max_upscale_fail")):
            out.append(("upscale", "defect", f"{tag} enlarges its source {up:.1f}x (blocky); limit "
                        f"{float(cfg('max_upscale_fail')):.1f}x"))
        elif up > float(cfg("max_upscale_warn")):
            soft.setdefault("upscale", []).append(f"{j + 1} ({mid} {up:.1f}x)")
        try:
            q = _shot_quality(sh, m, d)
        except Exception:  # noqa: BLE001 - a scoring hiccup must not stop QC
            continue
        cut_faces += q["cut"]
        if q["cut"]:
            soft.setdefault("face_cut", []).append(f"{j + 1} ({mid}, {q['cut']})")
        if sh.get("kind") == "video" and sh.get("fit", "cover") == "cover" and q["n"]:
            lost += q["lost"]
            samples += q["n"]
            if q["n"] >= 2 and q["lost"] / q["n"] > float(cfg("max_subject_lost")):
                soft.setdefault("subject_lost", []).append(f"{j + 1} ({mid}, {q['lost'] / q['n']:.0%})")
    # per-shot soft findings: one line each, listing the shots (a crowd clip repeated 4 times is one note)
    what = {"upscale": f"source enlarged more than {float(cfg('max_upscale_warn')):.1f}x (may look soft) in shot(s)",
            "low_res": "low-resolution source on screen (soft on a phone; a sharper photo/clip would be better) in "
                       "shot(s)",
            "face_cut": "face(s) cut off by the crop in shot(s)",
            "subject_lost": "the clip's subject is outside the crop for much of shot(s)"}
    for code, rows in soft.items():
        out.append((code, "warn", f"{what[code]} {', '.join(rows)}"))
    if narr and boxed / narr > float(cfg("max_boxed_share")):
        out.append(("boxed", "warn", f"{boxed / narr:.0%} of the reel shows boxed (contain/split-screen) pictures; "
                    f"keep it under {float(cfg('max_boxed_share')):.0%} with full-frame photos/clips"))
    first = next((sh for sh in shots if sh.get("kind") not in ("card", "map")), None)
    if first is not None and shots and first is shots[0] and first.get("fit") == "contain":
        out.append(("hook_boxed", "warn", "the opening shot is boxed (shown whole over a blurred copy); a "
                    "full-frame picture hooks better"))
    if dark > float(cfg("max_dark_s")):
        out.append(("dark", "warn", f"{dark:.1f}s of dark footage on screen"))
    metrics = {"max_upscale": round(worst_up, 2), "boxed_share": round(boxed / narr, 3) if narr else 0.0,
               "faces_cut": cut_faces, "subject_lost": round(lost / samples, 3) if samples else 0.0,
               "dark_s": round(dark, 1), "low_res_s": round(low_s, 1)}
    return out, metrics


def composition(plan: list[dict], info: dict[str, dict], dur: float) -> dict:
    secs: dict[str, float] = {}
    for p in plan:
        if p["media"] != "card":
            secs[p["media"]] = secs.get(p["media"], 0.0) + p["end"] - p["start"]
    st = sum(t for k, t in secs.items() if category(info.get(k))[0] in STATIC)
    vid = sum(t for k, t in secs.items() if (info.get(k) or {}).get("kind") == "clip")
    cards = sum(p["end"] - p["start"] for p in plan if p["media"] == "card")
    return {"distinct": len(secs), "top_share": round(max(secs.values(), default=0) / dur, 3) if dur else 0,
            "static_share": round(st / dur, 3) if dur else 0, "video_share": round(vid / dur, 3) if dur else 0,
            "card_share": round(cards / dur, 3) if dur else 0}


# ------------------------------------------------------------------ cover
def cover_pick(tl: dict, info: dict[str, dict], markets: bool = False) -> dict | None:
    """The shot whose frame makes the strongest cover: the event, a face or action, full frame; never a card,
    logo, building or chart when anything better exists. The opening shot (the director's deliberate choice, and
    a still shows exactly what was planned) wins unless another shot is clearly stronger; a clip's frame is a
    gamble (it may show the other team), so motion earns nothing here. {"shot": index, "at": seconds into it}."""
    best, key = None, None
    for j, sh in enumerate(tl.get("shots") or []):
        if sh.get("kind") == "card" or not sh.get("src"):
            continue
        m = info.get(sh.get("media")) or {}
        k = strength(m, markets) - (0.5 if m.get("kind") == "clip" else 0.0) \
            + {"cover": 1.0, "stack": -0.5, "contain": -1.5}.get(sh.get("fit", "cover"), 0.0) \
            + (1.5 if j == 0 else 0.5 if sh.get("seg") == 0 else 0.0) - (2.0 if sh.get("graphic") else 0.0)
        if key is None or k > key + 1e-9:
            best, key = j, k
    if best is None:
        return None
    sh = tl["shots"][best]
    at = 0.0
    if sh.get("kind") == "video":
        room = float(sh.get("clipLen") or 0) - float(sh.get("trim") or 0)
        at = round(max(0.0, min(0.8, room / 2, (sh["end"] - sh["start"]) / 2)), 2)
    return {"shot": best, "at": at}
