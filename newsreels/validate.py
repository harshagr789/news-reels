"""Quality gates. Agents write JSON; these checks decide whether it is good enough and say exactly
what to fix. Checks never trust the agent: fact status is recomputed from distinct outlets, numbers
must appear in the cited articles, and URLs must have come from a real search or fetch."""
from __future__ import annotations

import difflib
import re
from pathlib import Path

from . import gates
from .articles import article_files, load_article, art_status, story_texts
from .config import load_settings
from .search import norm_url, seen_urls
from .state import Story
from .themes import THEMES
from .util import all_numbers, numbers_in, outlet_key, read_json, words, write_json

ROLES = {"official", "primary", "wire", "outlet"}
ATTRIBUTION = re.compile(r"\b(according to|said|says|say|told|report(?:s|ed|edly)?|claim(?:s|ed)?|alleg\w*|"
                         r"per|announced|confirmed|estimates?|estimated|forecasts?|expects?|expected)\b", re.I)


# ------------------------------------------------------------------ scout
def check_stories(run_dir: Path, need: int) -> tuple[list[str], list[str], dict | None]:
    p = run_dir / "_scout" / "stories.json"
    data = read_json(p)
    if not isinstance(data, dict) or not isinstance(data.get("stories"), list):
        return [f"{p} is missing or is not an object with a 'stories' list"], [], None
    errs, warns = [], []
    seen = seen_urls(run_dir)
    titles = set()
    min_interest = int(load_settings().get("scout.min_interest", 3))
    for i, s in enumerate(data["stories"], 1):
        tag = f"story {i}"
        for k in ("title", "angle", "query"):
            if not str(s.get(k, "")).strip():
                errs.append(f"{tag}: '{k}' is empty")
        if len(words(str(s.get("why_care", "")))) < 6:
            errs.append(f"{tag}: 'why_care' needs one full sentence: who is affected, or why our viewers would "
                        "want to know this")
        interest = s.get("interest")
        if not isinstance(interest, int) or not 1 <= interest <= 5:
            errs.append(f"{tag}: 'interest' must be a whole number from 1 to 5")
        elif i <= need and interest < min_interest:
            errs.append(f"{tag}: interest {interest} is below {min_interest}; replace it with a story more viewers "
                        "care about, or rank it as a reserve")
        t = re.sub(r"\W+", " ", str(s.get("title", "")).lower()).strip()
        if t in titles:
            errs.append(f"{tag}: duplicate title")
        titles.add(t)
        urls = s.get("seed_urls") or []
        bad = [u for u in urls if norm_url(u) not in seen]
        if bad:
            errs.append(f"{tag}: seed_urls not found by any search (never invent URLs): {bad[:3]}")
        if len({outlet_key(u) for u in urls}) < 2:
            errs.append(f"{tag}: needs seed_urls from at least 2 different outlets")
        if not re.search(r"\w{3,}", str(s.get("query", ""))):
            errs.append(f"{tag}: query needs at least one word of 3+ letters")
        if s.get("theme") and str(s["theme"]).lower() not in THEMES:
            errs.append(f"{tag}: theme must be one of {list(THEMES)}")
    if len(data["stories"]) < need:  # better fewer reels than padding with stories nobody wants
        warns.append(f"only {len(data['stories'])} stories for {need} reels")
    return errs, warns, data


# ------------------------------------------------------------------ dossier
def check_dossier(story: Story) -> tuple[list[str], list[str], dict | None]:
    s = load_settings()
    p = story.p("dossier.json")
    d = read_json(p)
    if not isinstance(d, dict):
        return [f"{p.name} is missing or not a JSON object"], [], None
    errs, warns = [], []
    for k in ("headline", "summary", "what_happened", "why_it_matters"):
        if not str(d.get(k, "")).strip():
            errs.append(f"'{k}' is empty")

    files = article_files(story)
    srcs = d.get("sources") or []
    good: dict[str, dict] = {}
    for sd in srcs:
        aid = str(sd.get("id", ""))
        if aid not in files:
            errs.append(f"source {aid!r} was never fetched (use ids from `nr sources`)")
            continue
        art = load_article(story, aid)
        if art_status(art) != "ok":
            errs.append(f"source {aid} is '{art_status(art)}' (too little text); cite full articles only")
            continue
        if sd.get("role") not in ROLES:
            errs.append(f"source {aid}: role must be one of {sorted(ROLES)}")
        good[aid] = {**sd, "outlet_key": outlet_key(art.get("final_url") or art["url"])}
    outlets = {v["outlet_key"] for v in good.values()}
    if len(good) < int(s.get("research.min_sources", 3)):
        errs.append(f"only {len(good)} usable sources; need {s.get('research.min_sources', 3)}. "
                    "Search with another angle and fetch more")
    if len(outlets) < int(s.get("research.min_outlets", 3)):
        errs.append(f"only {len(outlets)} distinct outlets ({', '.join(sorted(outlets))}); "
                    f"need {s.get('research.min_outlets', 3)}")
    if good and not any(v.get("role") in ("official", "primary", "wire") for v in good.values()):
        warns.append("no official/primary/wire source; prefer one if it exists")

    texts = story_texts(story, list(good))
    facts = d.get("facts") or []
    ids = set()
    for f in facts:
        fid = str(f.get("id", ""))
        if not re.fullmatch(r"F\d+", fid) or fid in ids:
            errs.append(f"fact id {fid!r} must be unique like F1, F2 ...")
        ids.add(fid)
        cited = [x for x in f.get("sources") or [] if x in good]
        if not cited:
            errs.append(f"{fid}: cites no usable source")
            continue
        if missing := [x for x in f.get("sources") if x not in good]:
            errs.append(f"{fid}: cites sources not in the dossier's sources list: {missing}")
        nums = all_numbers(f.get("text", ""))
        cited_nums = set().union(*(all_numbers(texts.get(x, "")) for x in cited))
        if bad := sorted(nums - cited_nums):
            errs.append(f"{fid}: number(s) {bad} do not appear in its cited sources")
        n_outlets = len({good[x]["outlet_key"] for x in cited})
        f["status"] = "disputed" if f.get("status") == "disputed" else ("confirmed" if n_outlets >= 2 else "single")
    if len(facts) < int(s.get("research.min_facts", 5)):
        errs.append(f"need at least {s.get('research.min_facts', 5)} facts, got {len(facts)}")
    if facts and sum(f.get("status") == "confirmed" for f in facts) < 2:
        warns.append("fewer than 2 facts are confirmed by 2+ outlets")

    kept_q = []
    for q in d.get("quotes") or []:
        src = texts.get(q.get("source", ""), "")
        if _squash(q.get("text", ""))[:60] and _squash(q.get("text", ""))[:60] in _squash(src):
            kept_q.append(q)
        else:
            warns.append(f"dropped quote not found word-for-word in its source: {q.get('text', '')[:60]!r}")
    d["quotes"] = kept_q
    d["official_sites"] = [re.sub(r"^https?://(www\.)?", "", x).strip("/") for x in d.get("official_sites") or []]
    if not d.get("shot_ideas"):
        warns.append("no shot_ideas for the media agent")
    d["sources"] = [{k: v for k, v in g.items() if k != "outlet_key"} | {"outlet_key": g["outlet_key"]}
                    for g in good.values()]
    return errs, warns, d


def _squash(t: str) -> str:
    t = t.replace("\u201c", '"').replace("\u201d", '"').replace("\u2019", "'").replace("\u2018", "'")
    return re.sub(r"[^\w]+", " ", t.lower()).strip()


# ------------------------------------------------------------------ script
# ------------------------------------------------------------------ owner rule: no sources on screen
# outlets whose names are everyday words or phrases ("mint", "the Hindu community", "India today"): matched only in
# their own capitalisation and next to a credit word ("Mint reports", "according to The Hindu")
AMBIGUOUS_OUTLETS = {"mint", "the hindu", "hindu", "india today", "times now", "india tv", "the print", "the week",
                     "the wire", "the quint", "the verge", "organiser", "tribune", "the tribune", "telegraph",
                     "the telegraph", "the statesman", "the pioneer", "outlook", "fortune", "the guardian",
                     "guardian", "express", "the express", "scroll"}
CREDIT_WORDS = r"(?i:according to|via|per|sources?:?|reports?|reported|says|said|writes|wrote|told|citing|cited by)"


def outlet_names(dossier: dict, roles: tuple[str, ...] | None = ("wire", "outlet")) -> list[str]:
    """News outlets this story could credit: settings `script.outlet_names` plus the dossier's wire/outlet sources
    ("Republic World (ANI)" -> Republic World, ANI; "AFP (via WION)" -> AFP, WION). Official and primary sources
    (a company, a ministry) are not outlets; `roles=None` takes every source (anyone the narration may credit)."""
    found = {str(x).strip() for x in load_settings().get("script.outlet_names", []) or [] if str(x).strip()}
    for src in dossier.get("sources") or []:
        if not isinstance(src, dict) or (roles is not None and src.get("role") not in roles):
            continue
        raw = str(src.get("outlet") or "")
        main, _, rest = raw.partition("(")
        parts = re.split(r"\s+/\s+|\bvia\b", main) + [x for x in re.split(r"[()]|\bvia\b", rest)
                                                       if not re.search(r"\d", x) and len(words(x)) <= 3]
        for x in parts:
            x = re.sub(r"\.(?:com|in|net|org)$", "", x.strip(" .,;:-"), flags=re.I).strip()
            if len(x) >= 3 and re.search(r"[A-Za-z]", x):
                found.add(x)
    return sorted(found, key=lambda x: (-len(x), x))


def named_outlets(text: str, names: list[str]) -> list[str]:
    out = []
    for n in names:
        esc = re.escape(n)
        if n.lower() in AMBIGUOUS_OUTLETS or (len(n) <= 5 and " " not in n and not n.isupper()):
            pat = "|".join(re.escape(v) for v in {n, n.upper()})
            hit = re.search(rf"{CREDIT_WORDS}\s+(?:(?i:the)\s+)?(?:{pat})(?![\w])", text) or \
                re.search(rf"(?<![\w])(?:{pat})(?:'s)?\s+{CREDIT_WORDS}\b", text)
        elif n.isupper():  # acronyms (PTI, ANI, BBC) in their own case: "Ani" is a name
            hit = re.search(rf"(?<![\w]){esc}(?![\w])", text)
        else:
            hit = re.search(rf"(?<![\w]){esc}(?![\w])", text, re.I)
        if hit and not any(n.lower() in o.lower() for o in out):
            out.append(n)
    return out


UNITS_AFTER_PER = (r"Litre|Liter|Kg|Kilo\w*|Gram|Day|Month|Year|Week|Hour|Minute|Cent|Capita|Person|Head|Share|"
                   r"Unit|Barrel|Ounce|Gallon|Annum|Tonne|Ton|Acre|Hectare|Km|Square|Sq|Match|Game|Post|User|Kwh|"
                   r"Mb|Gb|Episode|Seat|Ticket|Household|Family|Student|Child|Vehicle|Car")
SOURCE_LABEL = re.compile(r"\bsources?\s*:|\baccording to\b|\bper\s+(?!(?:" + UNITS_AFTER_PER +
                          r")\b)[A-Z][\w&.'-]*", re.I)
PER_LOWER = re.compile(r"^per\s", re.I)


def owner_rule_problems(text: str, names: list[str]) -> list[str]:
    """The owner's rule: no outlet names, 'Source:', 'per <Outlet>' or 'according to' on screen, in the title or
    in the caption. 'No injuries reported', '20 per post' and 'per kg' are fine."""
    found = [repr(x) for x in named_outlets(text, names)]
    for m in SOURCE_LABEL.finditer(text or ""):
        g = m.group(0)
        if PER_LOWER.match(g) and not re.match(r"per\s+[A-Z]", g):  # "per Firstpost" yes, "PER KG"/"per post" no
            continue
        found.append(repr(g.strip()))
    if not found:
        return []
    return [f"shows {', '.join(dict.fromkeys(found))}: no outlets or source credits on screen, in the title or in "
            "the caption (owner rule); credit in the voice only, with 'reportedly' or who made the claim"]


def check_script(story: Story, media_ids: set[str], bf: dict | None = None,
                 picture_blocking: bool = True) -> tuple[list[str], list[str], dict | None]:
    s = load_settings()
    p = story.p("script.json")
    sc = read_json(p)
    if not isinstance(sc, dict) or not isinstance(sc.get("segments"), list):
        return [f"{p.name} is missing or has no 'segments' list"], [], None
    d = read_json(story.p("dossier.json"), {}) or {}
    facts = {f["id"]: f for f in d.get("facts", [])}
    outlets = {str(x.get("outlet", "")).lower() for x in d.get("sources", []) if x.get("outlet")}
    outlet_list = outlet_names(d)
    errs, warns = [], []
    from .brief import brief
    bf = bf if bf is not None else brief(story)
    allowed = allowed_initials()
    segs = sc["segments"]
    roles = [g.get("role") for g in segs]
    if not segs or roles[0] != "hook":
        errs.append("first segment must have role 'hook'")
    if not segs or roles[-1] != "outro":
        errs.append("last segment must have role 'outro'")
    n_beats = roles.count("beat")
    if not s.get("script.min_beats", 2) <= n_beats <= s.get("script.max_beats", 4):
        errs.append(f"need {s.get('script.min_beats', 2)}-{s.get('script.max_beats', 4)} beats, got {n_beats}")
    total = sum(len(words(g.get("text", ""))) for g in segs)
    lo, hi = int(s.get("script.min_words", 50)), int(s.get("script.max_words", 78))
    if not lo <= total <= hi:
        errs.append(f"spoken text is {total} words; must be {lo}-{hi} for a 20-30 second reel")
    max_on = int(s.get("script.max_onscreen_words", 5))
    tol = float(s.get("script.approx_tolerance", 0.12))
    max_media = int(s.get("script.max_media_per_segment", 3))
    info = media_ids if isinstance(media_ids, dict) else {m: {} for m in media_ids}
    prev_media = None
    n_stats = 0
    attributed: set[str] = set()  # sources the narration has already credited; credit each one once, not every line
    for i, g in enumerate(segs, 1):
        tag = f"segment {i} ({g.get('role')})"
        text = str(g.get("text", "")).strip()
        if not text:
            errs.append(f"{tag}: empty text")
        on = str(g.get("onscreen", "")).strip()
        limit = max_on + (1 if g.get("role") == "outro" else 0)
        if not on:
            errs.append(f"{tag}: 'onscreen' is empty")
        elif len(words(on)) > limit:
            errs.append(f"{tag}: onscreen text '{on}' is over {limit} words")
        if re.search(r"[\"\u201c\u201d]", on) or re.search(r"(^|\s)['\u2018][^'\u2019]+['\u2019](\s|$|[,.?!])", on):
            errs.append(f"{tag}: no quote marks in onscreen text")
        if re.search(r"\byour take\b", on, re.I):
            errs.append(f"{tag}: never use 'YOUR TAKE?' on screen; show a fact, date or the either/or instead")
        errs += [f"{tag}: onscreen '{on}' {x}" for x in owner_rule_problems(on, outlet_list)]
        if g.get("role") == "hook" and len(words(text)) > int(s.get("script.max_hook_words", 14)):
            errs.append(f"{tag}: hook is over {s.get('script.max_hook_words', 14)} words")
        cited = [f for f in g.get("facts") or []]
        if g.get("role") in ("hook", "beat") and not cited:
            errs.append(f"{tag}: cite the dossier facts it states in 'facts'")
        if unknown := [f for f in cited if f not in facts]:
            errs.append(f"{tag}: unknown fact ids {unknown}")
        fact_text = " ".join(facts[f]["text"] for f in cited if f in facts)
        errs += [f"{tag}: {e}" for e in spoken_problems(text, fact_text, bf, g.get("role"), allowed)]
        fact_nums = all_numbers(fact_text)
        if bad := sorted(n for n in all_numbers(text) - fact_nums if not approximates(text, n, fact_nums, tol)):
            errs.append(f"{tag}: number(s) {bad} are not in its cited facts (round only with 'over', 'nearly', "
                        "'about'... and show the exact figure on screen)")
        if bad := sorted(all_numbers(on) - fact_nums):
            errs.append(f"{tag}: onscreen number(s) {bad} must match its cited facts exactly")
        weak = [f for f in cited if facts.get(f, {}).get("status") in ("single", "disputed")]
        weak_srcs = {src for f in weak for src in facts[f].get("sources") or []}
        if ATTRIBUTION.search(text) or any(o and o in text.lower() for o in outlets):
            attributed |= {src for f in cited if f in facts for src in facts[f].get("sources") or []}
        elif weak and not (weak_srcs and weak_srcs <= attributed):
            errs.append(f"{tag}: cites a single-source or disputed fact; attribute it once in the narration "
                        "(\"according to Reuters\", \"officials say\"); later lines from the same source need "
                        "no repeat")
        stat = g.get("stat")
        if stat:
            n_stats += 1
            val = str(stat.get("value", "")) if isinstance(stat, dict) else ""
            if not numbers_in(val):
                errs.append(f"{tag}: stat.value must be a number like '6.1%' or '$9.5B'")
            elif bad := sorted(numbers_in(val) - fact_nums):
                errs.append(f"{tag}: stat value {bad} must match its cited facts exactly")
            if isinstance(stat, dict) and len(words(str(stat.get("label", "")))) > 5:
                errs.append(f"{tag}: stat.label is over 5 words")
            if isinstance(stat, dict) and stat.get("direction", "none") not in ("up", "down", "none"):
                errs.append(f"{tag}: stat.direction must be up, down or none")
        ms = g.get("media")
        ms = ms if isinstance(ms, list) else [ms]
        if not ms or len(ms) > max_media:
            errs.append(f"{tag}: give 1-{max_media} media ids")
        distinct_real = [m for m in dict.fromkeys(ms) if m != "card"]
        if len(words(text)) >= 10 and len([m for m in info.values() if not m.get("blocked")]) >= 4 \
                and len(distinct_real) < 2:
            (errs if picture_blocking else warns).append(
                f"{tag}: this segment runs over 3 seconds; give it 2-3 different media ids so the picture changes")
        for m in ms:
            if m != "card" and m not in info:
                errs.append(f"{tag}: media {m!r} is not a media id from `nr media` (or 'card')")
            elif m != "card" and info[m].get("blocked"):
                errs.append(f"{tag}: media {m!r} is a watermarked stock preview; pick another item")
        if g.get("role") == "hook" and ms and info.get(ms[0], {}).get("graphic"):
            (errs if picture_blocking else warns).append(
                f"{tag}: the hook's first shot is a screenshot/chart ({ms[0]}); open on a clip or a real photo")
        if ms and ms[0] != "card" and ms[0] == prev_media:
            warns.append(f"{tag}: starts on the same media the previous segment ended on")
        prev_media = ms[-1] if ms else None
    if n_stats > int(s.get("script.max_stats", 2)):
        errs.append(f"use at most {s.get('script.max_stats', 2)} stat cards")
    for name in ("title", "caption"):  # the owner's rule: no sources shown anywhere but the voice
        errs += [f"{name}: {x}" for x in owner_rule_problems(str(sc.get(name) or ""), outlet_list)]
    errs += plan_problems(sc.get("plan"))
    errs += ending_problems(segs, bf)
    for g in segs:
        on, text = str(g.get("onscreen", "")), str(g.get("text", ""))
        ow = [w.lower() for w in words(on) if not re.search(r"\d", w)]
        if len(ow) >= 3 and sum(w in {x.lower() for x in words(text)} for w in ow) / len(ow) >= 0.8:
            warns.append(f"onscreen '{on}' repeats the narration; show a number, date or plain meaning instead")
    if media_ids and all(m == "card" for g in segs for m in (g.get("media") if isinstance(g.get("media"), list)
                                                            else [g.get("media")])):
        errs.append("media is available but every segment uses 'card'")
    if segs and (p := gates.hook_text_problem(str(segs[0].get("onscreen", "")))):
        errs.append(f"segment 1 (hook): {p}")
    if info and any(info.values()):
        from .video import plan_context
        g_errs, g_warns = gates.split(gates.evaluate(gates.plan_from_script(sc), info, segs, d,
                                                     **plan_context(story)), blocking=SCRIPT_GATES)
        if not picture_blocking:  # the fix rounds are used up: picture rules no longer cost the story
            g_warns, g_errs = g_errs + g_warns, []
        errs += g_errs
        warns += g_warns
    return errs, warns, sc


# picture rules the scriptwriter must meet; the rest (variety, shares, source mix) are the director's job and are
# warnings here
SCRIPT_GATES = {"hook", "card", "person", "stale", "generic", "clip"}


APPROX_UP = re.compile(r"\b(over|more than|above|at least|upwards of)\s*$", re.I)       # spoken <= fact
APPROX_DOWN = re.compile(r"\b(nearly|almost|under|below|close to|just under)\s*$", re.I)  # spoken >= fact
APPROX_ANY = re.compile(r"\b(about|around|roughly|some|approximately)\s*$", re.I)

TIME_WORDS = re.compile(r"\b(today|tonight|yesterday|this morning|this week|hours later|days later|"
                        r"minutes later|moments later)\b", re.I)
JUST_TIME = re.compile(r"\bjust\b(?!\s+(?:under|over|about|a\b|an\b|one\b|two\b|three\b|four\b|five\b|six\b|seven\b|"
                       r"eight\b|nine\b|ten\b|\d|days?\b|weeks?\b|months?\b|hours?\b|after\b|before\b|"
                       r"as\b|how\b|what\b|the start\b))", re.I)
INITIALS = re.compile(r"\b[A-Z][A-Z0-9]{1,5}s?\b")
SPOKEN_SCORE = re.compile(r"\b\d+\s*[-/\u2013]\s*\d+\b")
STOP_STARTS = {"the", "a", "an", "and", "but", "so", "now", "it", "this", "that"}
BAD_OPENERS = re.compile(r"^\s*(?:in an?\b|breaking\b|big news\b)", re.I)
GENERIC_CLOSE = re.compile(r"\b(what do you think|what are your thoughts|your thoughts|what's your take|"
                           r"let us know|comment below|tell us in the comments|what would you want)\b", re.I)


def allowed_initials() -> set[str]:
    import yaml

    from .config import ROOT
    s = load_settings()
    ok = {str(x).upper() for x in s.get("script.allowed_initials", []) or []}
    p = s.get("voice.pronunciations")
    if p:
        path = Path(p) if Path(p).is_absolute() else ROOT / p
        for f in (path, path.with_name(path.stem + ".learned.yaml")):
            if f.exists():
                ok |= {str(k).upper() for k in (yaml.safe_load(f.read_text(encoding="utf-8")) or {})}
    return ok


def spoken_problems(text: str, fact_text: str, bf: dict, role: str | None, allowed: set[str]) -> list[str]:
    """Narration rules: no unsupported time words or loaded adjectives, no initials or '3-1' the voice
    misreads, and a hook that isn't a headline."""
    s = load_settings()
    errs = []
    ft = fact_text.lower()
    for m in TIME_WORDS.finditer(text):
        if m.group(1).lower() not in ft:
            errs.append(f"'{m.group(1)}' is not backed by the cited facts; drop it or cite the fact with that timing")
    if JUST_TIME.search(text) and not bf.get("fresh") and " just " not in f" {ft} ":
        errs.append("'just' implies it happened in the last day or two, but the sources are older; drop 'just'")
    loaded = [w for w in s.get("script.banned_words", []) or []
              if re.search(rf"\b{re.escape(w)}\b", text, re.I) and w.lower() not in ft]
    if loaded:
        errs.append(f"loaded word(s) {loaded} not in the facts; use the facts' own neutral wording")
    bad = sorted({m.group().rstrip("s") if m.group().rstrip("s") in allowed else m.group()
                  for m in INITIALS.finditer(text)} - allowed - {"I", "A"})
    bad = [b for b in bad if b.rstrip("s") not in allowed]
    if bad:
        errs.append(f"the voice can't say {bad} well; write them the way people say them (U19 -> under-19, "
                    "ODI -> one-day, CFO -> finance chief) or name the thing")
    if m := SPOKEN_SCORE.search(text):
        errs.append(f"'{m.group()}' is read badly aloud; say it in words ('three-one', '252 for 8'); "
                    "keep the digits on screen")
    if role == "hook" and BAD_OPENERS.search(text):
        errs.append("the hook opens like a wire alert ('In a ...', 'Breaking'); say what happened, in plain words")
    if role == "hook":
        first = " ".join(w.lower() for w in words(text)[:2])
        if any(" ".join(w.lower() for w in words(h)[:2]) == first for h in bf.get("recent_hooks", [])):
            errs.append(f"the hook starts like a recent reel ('{first} ...'); start differently")
    return errs


def plan_problems(plan) -> list[str]:
    if not isinstance(plan, dict):
        return ["add a 'plan' object: what_happened, why_it_matters, context, 3 hooks, skipped (see Step 1)"]
    errs = []
    if len(words(str(plan.get("what_happened") or plan.get("angle") or ""))) < 5:
        errs.append("plan.what_happened must be one plain sentence: who did what, or what changed")
    stake = str(plan.get("why_it_matters") or plan.get("viewer_stake") or "").strip()
    if len(words(stake)) < 4 or stake.lower().rstrip(".") == "none":
        errs.append("plan.why_it_matters must say, in a sentence, what this means for people or why viewers "
                    "will care (cite a fact id)")
    hooks = plan.get("hooks")
    if not isinstance(hooks, list) or len(hooks) < 3:
        errs.append("plan.hooks needs 3 candidate hooks, each scored clear/interest/true")
    return errs


def ending_problems(segs: list[dict], bf: dict) -> list[str]:
    """The ending should land the story: what happens next, the takeaway, or a question that grows out of it.
    No forced or generic questions."""
    if not segs or segs[-1].get("role") != "outro":
        return []
    text = str(segs[-1].get("text", "")).strip()
    errs = []
    if re.match(r"\s*should\b", text, re.I) or re.search(r"[.!?]\s+should\b", text, re.I):
        errs.append("outro: don't use a 'Should ...?' question (our page overuses it)")
    if GENERIC_CLOSE.search(text):
        errs.append("outro: no generic engagement question; end on what happens next, the takeaway, or a question "
                    "that only makes sense for this story")
    if bf.get("sensitive") and "?" in text:
        errs.append("outro: sensitive story: end with the next date or step as a statement, no question")
    outro_start = " ".join(w.lower() for w in words(text)[:2])
    if outro_start and outro_start.split(" ")[0] not in STOP_STARTS and any(" ".join(w.lower() for w in words(o)[:2]) == outro_start
                           for o in bf.get("recent_outros", [])):
        errs.append(f"outro starts like a recent reel ('{outro_start} ...'); vary it")
    return errs


def approximates(text: str, num: str, fact_nums: set[str], tol: float) -> bool:
    """True when `num` appears in `text` as a rounded fact number ("over 62,000" for 62,422)."""
    try:
        v = float(num)
    except ValueError:
        return False
    facts = []
    for f in fact_nums:
        try:
            facts.append(float(f))
        except ValueError:
            pass
    for m in re.finditer(r"\d[\d,]*(?:\.\d+)?", text):
        if m.group().replace(",", "").rstrip(".").rstrip("0").rstrip(".") != num.rstrip("0").rstrip(".") \
                and m.group().replace(",", "") != num:
            continue
        before = re.sub(r"[$\u20b9]", "", text[:m.start()]).rstrip()
        for f in facts:
            if f == 0 or abs(v - f) / abs(f) > tol:
                continue
            if APPROX_UP.search(before) and v <= f:
                return True
            if APPROX_DOWN.search(before) and v >= f:
                return True
            if APPROX_ANY.search(before):
                return True
    return False


def save_normalized(path: Path, data: dict) -> None:
    write_json(path, data)


# ------------------------------------------------------------------ voice direction (audio/delivery.json)
DELIVERY_TONES = ("serious", "upbeat", "urgent", "warm", "neutral")
MAX_EMPHASIS_PER_REEL = 3
DELIVERY_PUNCT = {",", ".", "\u2014", "\u2026"}  # commas, full stops, em dash, ellipsis (also "...")
_PAUSES = re.compile(r"\u2014|\.\.\.|\u2026")
_EDGE_PUNCT = "\"'\u201c\u201d\u2018\u2019()[]{}<>,.;:!?*\u2014\u2013-\u2026"


def script_hash(script: dict) -> str:
    """Identity of the spoken script: delivery.json is only valid for the script it was directed from."""
    import hashlib
    import json
    texts = [g.get("text", "") for g in (script or {}).get("segments") or []]
    return hashlib.sha1(json.dumps(texts, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]


def _perf_tokens(text: str) -> list[str]:
    """The words of a line with punctuation around them dropped (pauses split words: "win—six")."""
    text = _PAUSES.sub(" ", str(text).replace("\u2019", "'"))
    return [t for t in (w.strip(_EDGE_PUNCT) for w in text.split()) if t]


def _caps(word: str) -> bool:
    letters = [c for c in word if c.isalpha()]
    return bool(letters) and all(c.isupper() for c in letters)


def delivery_problems(script: dict, delivery: dict) -> list[str]:
    """What is wrong with a voice director's delivery.json for this script (empty = usable). The performance
    text must say exactly the script's words in order; it may only add one CAPS word per segment (3 per reel)
    and newsreader punctuation (commas, full stops, an em dash before a payoff, one "..." per reel)."""
    if not isinstance(delivery, dict):
        return ["delivery is not a JSON object"]
    segs = (script or {}).get("segments") or []
    probs = []
    if delivery.get("problems"):
        probs.append("the director marked this delivery as invalid (it has 'problems')")
    if delivery.get("script_hash") is not None and delivery.get("script_hash") != script_hash(script):
        probs.append("script_hash does not match script.json (the script changed after directing)")
    if delivery.get("tone") not in DELIVERY_TONES:
        probs.append(f"tone must be one of {', '.join(DELIVERY_TONES)} (got {delivery.get('tone')!r})")
    dsegs = delivery.get("segments")
    if not isinstance(dsegs, list) or len(dsegs) != len(segs):
        probs.append(f"segments must have one entry per script segment ({len(segs)}), got "
                     f"{len(dsegs) if isinstance(dsegs, list) else type(dsegs).__name__}")
        dsegs = dsegs if isinstance(dsegs, list) else []
    names = delivery.get("names", {})
    if not isinstance(names, dict):
        probs.append("names must be an object {name as written in the script: IPA}")
        names = {}
    name_words = {w.lower() for k in names for w in _perf_tokens(k)}
    emphasis, ellipses, script_ellipses = [], 0, 0
    for i, (g, dg) in enumerate(zip(segs, dsegs)):
        n = i + 1
        if not isinstance(dg, dict) or dg.get("seg") != i or not isinstance(dg.get("text"), str) \
                or not dg["text"].strip():
            probs.append(f"segment {n}: must be {{\"seg\": {i}, \"text\": \"...\"}} in script order")
            continue
        src, txt = str(g.get("text", "")).replace("\u2019", "'"), dg["text"].replace("\u2019", "'")
        if re.search(r"[\[\]<>]", txt):
            probs.append(f"segment {n}: no audio tags, SSML or brackets in the text (the tone is set by 'tone')")
        a, b = _perf_tokens(src), _perf_tokens(txt)
        if [w.lower() for w in a] != [w.lower() for w in b]:
            sm = difflib.SequenceMatcher(None, [w.lower() for w in a], [w.lower() for w in b])
            diff = [f"'{' '.join(a[i1:i2]) or '-'}' -> '{' '.join(b[j1:j2]) or '-'}'"
                    for op, i1, i2, j1, j2 in sm.get_opcodes() if op != "equal"]
            probs.append(f"segment {n}: the words must be exactly the script's, in order ({'; '.join(diff[:3])})")
        else:
            caps = [y for x, y in zip(a, b) if _caps(y) and not _caps(x)]
            if len(caps) > 1:
                probs.append(f"segment {n}: at most one word in CAPS per segment (got {', '.join(caps)})")
            for w in caps:
                if w.lower() in name_words:
                    probs.append(f"segment {n}: '{w}' has an IPA pronunciation in names; don't put it in CAPS")
            emphasis += caps
        added = {c for c in txt if not c.isalnum() and not c.isspace()} - set(src)
        if "?" in added:
            probs.append(f"segment {n}: '?' only where the script already asks a question")
        bad = sorted(added - DELIVERY_PUNCT - {"?", "[", "]", "<", ">"})
        if bad:
            probs.append(f"segment {n}: only commas, full stops, an em dash or '...' may be added (got {' '.join(bad)})")
        if txt.count("\u2014") - src.count("\u2014") > 1:
            probs.append(f"segment {n}: at most one em dash per segment")
        ellipses += txt.count("...") + txt.count("\u2026")
        script_ellipses += src.count("...") + src.count("\u2026")
    if len(emphasis) > MAX_EMPHASIS_PER_REEL:
        probs.append(f"at most {MAX_EMPHASIS_PER_REEL} CAPS words per reel (got {', '.join(emphasis)})")
    if ellipses - script_ellipses > 1:
        probs.append("'...' at most once per reel")
    spoken = " ".join(str(g.get("text", "")) for g in segs).replace("\u2019", "'")
    for k, v in names.items():
        if not isinstance(k, str) or not k.strip() or not re.search(rf"(?<!\w){re.escape(k.strip())}(?!\w)", spoken):
            probs.append(f"names: '{k}' is not written that way in the script (use the script's exact spelling)")
        if not isinstance(v, str) or not v.strip():
            probs.append(f"names: '{k}' needs an IPA pronunciation")
        elif re.search(r"[/\[\]<>]", v):
            probs.append(f"names: '{k}': write the IPA without slashes or brackets")
    return probs
