"""Quality gates. Agents write JSON; these checks decide whether it is good enough and say exactly
what to fix. Checks never trust the agent: fact status is recomputed from distinct outlets, numbers
must appear in the cited articles, and URLs must have come from a real search or fetch."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import gates
from .articles import article_files, load_article, art_status, story_texts
from .config import load_settings
from .search import norm_url, seen_urls
from .state import Story
from .themes import THEMES
from .util import all_numbers, numbers_in, outlet_key, read_json, spelled_numbers, words, write_json

ROLES = {"official", "primary", "wire", "outlet"}
# attribution words that credit who made a claim; "per" (per kilogram) and "expected" (is expected to) are not credit
ATTRIBUTION = re.compile(r"\b(according to|said|says|say|told|report(?:s|ed|edly)?|claim(?:s|ed)?|alleg\w*|"
                         r"announced|confirmed|estimates?|estimated|forecasts?|expects?|warns?|warned)\b", re.I)


# a credit clause that makes a long sentence hard to follow ("..., according to Bloomberg's Mark Gurman");
# a light "reportedly" is the recommended credit and is not counted
CREDIT_CLAUSE = re.compile(r"\b(according to|said|says|say|(?<!was )(?<!were )(?<!reportedly )told|reports|reported|"
                           r"claims?|claimed|alleges?|alleged|warns?|warned|announced)\b", re.I)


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
def check_script(story: Story, media_ids: set[str], bf: dict | None = None,
                 picture_blocking: bool = True) -> tuple[list[str], list[str], dict | None]:
    """Errors send the script back to the writer. `picture_blocking=False` (the fix rounds are used up) turns the
    style rules (sentence and hook-sentence length) and the picture rules into warnings, so they never cost the
    story; accuracy, the owner rule, length and the plan contract stay errors."""
    s = load_settings()
    p = story.p("script.json")
    sc = read_json(p)
    if not isinstance(sc, dict) or not isinstance(sc.get("segments"), list):
        return [f"{p.name} is missing or has no 'segments' list"], [], None
    d = read_json(story.p("dossier.json"), {}) or {}
    facts = {f["id"]: f for f in d.get("facts", []) if isinstance(f, dict) and "id" in f}
    names = outlet_names(d)
    credit_names = outlet_names(d, roles=None)  # naming any source ("FIFA named ...") credits it
    quotes = d.get("quotes") or []
    quote_text = " ".join(f"{q.get('text', '')} {q.get('speaker', '')}" for q in quotes if isinstance(q, dict))
    errs, warns = [], []
    style = errs if picture_blocking else warns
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
        errs.append(f"spoken text is {total} words; must be {lo}-{hi} for a 22-36 second reel")
    max_on = int(s.get("script.max_onscreen_words", 5))
    tol = float(s.get("script.approx_tolerance", 0.12))
    max_media = int(s.get("script.max_media_per_segment", 3))
    info = media_ids if isinstance(media_ids, dict) else {m: {} for m in media_ids}
    max_first = int(s.get("script.max_hook_first_sentence_words", 15))
    max_sent = int(s.get("script.max_sentence_words", 18))
    prev_media = None
    n_stats = 0
    attributed: set[str] = set()  # sources the narration has already credited; credit each one once, not every line
    cited_text = " ".join(str(facts[f].get("text", "")) for g in segs for f in (g.get("facts") or [])
                          if isinstance(f, str) and f in facts)  # advice may rest on any fact the reel cites
    seen_nums: set[str] = set()   # numbers already spoken (a sentence should bring at most one new one)
    reel_nums: set[str] = set()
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
        errs += [f"{tag}: onscreen '{on}' {x}" for x in owner_rule_problems(on, names)]
        if m := PRODUCTION_NOTE.search(on):
            warns.append(f"{tag}: onscreen '{on}' is a production/verification note ('{m.group(0)}'); show the "
                         "news, not notes about the pictures or the sources")
        if g.get("role") == "hook" and len(words(text)) > int(s.get("script.max_hook_words", 14)):
            errs.append(f"{tag}: hook is over {s.get('script.max_hook_words', 14)} words")
        sents = sentences(text)
        if g.get("role") == "hook" and sents and len(words(sents[0])) > max_first:
            style.append(f"{tag}: the hook's first sentence is {len(words(sents[0]))} words; land the news in "
                         f"{max_first} or fewer (a second short sentence can add the twist)")
        for sent in sents:
            n = len(words(sent))
            if n > max_sent:
                style.append(f"{tag}: sentence of {n} words ('{sent}'); split it: at most {max_sent} words, "
                             "aim for 14 or fewer")
            elif n >= 15 and CREDIT_CLAUSE.search(sent):
                warns.append(f"{tag}: '{sent}' has {n} words and a credit clause, which is hard to follow in "
                             "one listen; keep long sentences to one fact and no credit clause")
        if w := bare_subject(text):
            warns.append(f"{tag}: opens on a bare '{w}'; say who or what (a person, a named thing, or 'you')")
        elif m := PRONOUN_SAYS.search(text):
            warns.append(f"{tag}: '{m.group(0).lstrip('.!? ')}': say who; a pronoun as the one making a claim is "
                         "easy to pin on the wrong party")
        cited = [f for f in g.get("facts") or []]
        if g.get("role") in ("hook", "beat") and not cited:
            errs.append(f"{tag}: cite the dossier facts it states in 'facts'")
        if unknown := [f for f in cited if f not in facts]:
            errs.append(f"{tag}: unknown fact ids {unknown}")
        valid = [f for f in cited if f in facts]
        if unverified := [f for f in valid if facts[f].get("status") not in ("confirmed", "single", "disputed")]:
            errs.append(f"{tag}: {unverified} have no verified status (confirmed, single or disputed); don't use them")
        fact_text = " ".join(str(facts[f].get("text", "")) for f in valid)
        errs += [f"{tag}: {e}" for e in spoken_problems(text, fact_text, bf, g.get("role"), allowed)]
        fact_nums = all_numbers(fact_text)
        text_n, on_n = strip_initials(text, allowed), strip_initials(on, allowed)
        if bad := sorted(n for n in all_numbers(text_n) - fact_nums if not approximates(text_n, n, fact_nums, tol)):
            errs.append(f"{tag}: number(s) {bad} are not in its cited facts (round only with 'over', 'nearly', "
                        "'about'... and show the exact figure on screen)")
        if bad := sorted(all_numbers(on_n) - fact_nums):
            errs.append(f"{tag}: onscreen number(s) {bad} must match its cited facts exactly")
        for sent in sentences(text_n):
            nums = claim_numbers(sent)
            if len(new := nums - seen_nums) > 1:
                warns.append(f"{tag}: {len(new)} new numbers in one sentence ({', '.join(sorted(new))}); give one "
                             "number per sentence, with a comparison, and put the rest on screen")
            seen_nums |= nums
            reel_nums |= {n for n in nums if float(n) >= 11}
        warns += [f"{tag}: {x}" for x in long_number_problems(text_n)]
        weak = [f for f in valid if facts[f].get("status") in ("single", "disputed")
                and not is_explainer(facts[f], d.get("explainers"))]
        weak_srcs = {src for f in weak for src in facts[f].get("sources") or []}
        spoken_outlets = named_outlets(text, names)
        if ATTRIBUTION.search(text) or named_outlets(text, credit_names):
            attributed |= {src for f in valid for src in facts[f].get("sources") or []}
        elif weak and not (weak_srcs and weak_srcs <= attributed):
            errs.append(f"{tag}: cites a single-source or disputed fact; attribute it once in the narration "
                        "(\"reportedly\", or who made the claim: \"officials say\", \"the company says\"); later "
                        "lines from the same source need no repeat")
        if spoken_outlets:
            warns.append(f"{tag}: names {spoken_outlets} aloud; say 'reportedly' or who made the claim instead, and "
                         "name an outlet only when it is the origin (its own tests, a leak, an exclusive)")
        for f in valid:
            if on and PARTY_SUBMISSION.search(str(facts[f].get("text", ""))) and states_fact(on, facts[f]["text"]):
                warns.append(f"{tag}: onscreen '{on}' shows a party's court submission ({f}); keep it in the voice "
                             "with its owner ('his lawyer told the court'), never on screen")
        warns += [f"{tag}: {x}" for x in short_form_problems(text, fact_text)]
        for a in unsupported_actions(text, " ".join([fact_text, cited_text, quote_text])):
            errs.append(f"{tag}: advice '{a}' is not in any cited fact or quote; only tell viewers to do what a "
                        "source tells them to do, or drop it")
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
            style.append(
                f"{tag}: this segment runs over 3 seconds; give it 2-3 different media ids so the picture changes")
        for m in ms:
            if m != "card" and m not in info:
                errs.append(f"{tag}: media {m!r} is not a media id from `nr media` (or 'card')")
            elif m != "card" and info[m].get("blocked"):
                errs.append(f"{tag}: media {m!r} is a watermarked stock preview; pick another item")
        if g.get("role") == "hook" and ms and info.get(ms[0], {}).get("graphic"):
            style.append(
                f"{tag}: the hook's first shot is a screenshot/chart ({ms[0]}); open on a clip or a real photo")
        if ms and ms[0] != "card" and ms[0] == prev_media:
            warns.append(f"{tag}: starts on the same media the previous segment ended on")
        prev_media = ms[-1] if ms else None
    if n_stats > int(s.get("script.max_stats", 2)):
        errs.append(f"use at most {s.get('script.max_stats', 2)} stat cards")
    max_nums = int(s.get("script.max_spoken_numbers", 3))
    if len(reel_nums) > max_nums:
        warns.append(f"the voice says {len(reel_nums)} different numbers ({', '.join(sorted(reel_nums, key=float))}); "
                     f"keep it to {max_nums} so one listen is enough, and show the rest on screen")
    for name in ("title", "caption"):
        val = str(sc.get(name) or "")
        errs += [f"{name}: {x}" for x in owner_rule_problems(val, names)]
        if m := PRODUCTION_NOTE.search(val):
            warns.append(f"{name}: '{m.group(0)}' is a production/verification note; viewers don't need it")
    if segs and (x := hook_overlay_problem(str(segs[0].get("onscreen", "")))):
        warns.append(f"segment 1 (hook): {x}")
    errs += plan_problems(sc.get("plan"), facts, segs, warns)
    errs += ending_problems(segs, bf)
    warns += ending_warnings(segs, bf, names)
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


HOOK_TYPES = ("you", "twist", "plain")


def plan_problems(plan, facts: dict | None = None, segs: list[dict] | None = None,
                  warns: list[str] | None = None) -> list[str]:
    """The plan contract: what happened, why it matters, the takeaway, the stake and best facts (cited in
    segment 1 or 2 unless plan.early_exception says why not) and 3 typed hook candidates. `facts`/`segs` enable
    the fact-id checks; hook type/scroll problems go to `warns` (older plans have none)."""
    if not isinstance(plan, dict):
        return ["add a 'plan' object: what_happened, why_it_matters, takeaway, stake_fact, best_fact, 3 hooks "
                "(see Step 1)"]
    errs = []
    if len(words(str(plan.get("what_happened") or plan.get("angle") or ""))) < 5:
        errs.append("plan.what_happened must be one plain sentence: who did what, or what changed")
    stake = str(plan.get("why_it_matters") or plan.get("viewer_stake") or "").strip()
    if len(words(stake)) < 4 or stake.lower().rstrip(".") == "none":
        errs.append("plan.why_it_matters must say, in a sentence, what this means for people or why viewers "
                    "will care (cite a fact id)")
    hooks = plan.get("hooks")
    if not isinstance(hooks, list) or len(hooks) < 3:
        errs.append("plan.hooks needs 3 candidate hooks ('you', 'twist' and 'plain'), each scored "
                    "clear/interest/true/scroll")
    elif warns is not None:
        hs = [h if isinstance(h, dict) else {} for h in hooks]
        if any(h.get("type") not in HOOK_TYPES for h in hs):
            warns.append("plan.hooks: give each hook a type: 'you', 'twist' or 'plain'")
        if any(not isinstance(h.get("scroll"), (int, float)) or not 1 <= h["scroll"] <= 5 for h in hs):
            warns.append("plan.hooks: score each hook's 'scroll' 1-5 (would a stranger stop scrolling for it?)")
    if len(words(str(plan.get("takeaway") or ""))) < 5:
        errs.append("plan.takeaway must be the one sentence the viewer should remember")
    first_cited: dict[str, int] = {}
    for i, g in enumerate(segs or [], 1):
        fs = g.get("facts") if isinstance(g, dict) else None
        for f in fs if isinstance(fs, list) else []:
            if isinstance(f, str):
                first_cited.setdefault(f, i)
    early_exception = str(plan.get("early_exception") or "").strip()
    for key, what in (("stake_fact", "the fact that makes the viewer care"),
                      ("best_fact", "the most striking detail")):
        f = plan.get(key)
        if not isinstance(f, str) or not f.strip():
            errs.append(f"plan.{key} must be a fact id: {what} (e.g. \"F7\")")
        elif facts is not None and f not in facts:
            errs.append(f"plan.{key} {f!r} is not a fact id in the dossier")
        elif segs is not None and first_cited.get(f, 99) > 2 and not early_exception:
            errs.append(f"plan.{key} {f} is not cited in segment 1 or 2; use it early, or say in "
                        "plan.early_exception why it can't come first")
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


# ------------------------------------------------------------------ script: one-listen and owner rules
STOP = set("a an the and or but so of to in on at for from by with as is are was were be been it its this that "
           "these those you your their his her he she they we our not no yet than then up down over under into "
           "out about after before also just still only has have had will would could can may".split())


def sentences(text: str) -> list[str]:
    return [x for x in re.split(r"(?<=[.!?])\s+", (text or "").strip()) if x]


def content_words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z][a-z'-]+", (text or "").lower()) if w not in STOP and len(w) > 2}


def states_fact(surface: str, fact_text: str, min_shared: int = 2) -> bool:
    return len(content_words(surface) & content_words(fact_text)) >= min_shared \
        or bool(numbers_in(surface) & numbers_in(fact_text))


EXPLAINS = re.compile(r"\b(explains?|explained|defines?|defined)\b", re.I)


def is_explainer(fact: dict, explainers=None) -> bool:
    """A fact that explains a term or procedure ("Business Standard explains that a non-bailable warrant directs
    police to ..."), or restates one of the dossier's `explainers`, is not a claim: it needs no credit even when
    only one source carries it."""
    text = str(fact.get("text", ""))
    if EXPLAINS.search(text):
        return True
    fw = content_words(text)
    items = explainers.items() if isinstance(explainers, dict) else \
        [("", v) for v in explainers] if isinstance(explainers, list) else []
    for term, v in items:
        ew = content_words(str(v.get("text", "") if isinstance(v, dict) else v))
        need = 0.4 if term and str(term).lower() in text.lower() else 0.6
        if len(ew) >= 4 and len(ew & fw) / len(ew) >= need:
            return True
    return False


def strip_initials(text: str, allowed: set[str]) -> str:
    """Drop allowed short forms with digits (BS6, T20, F1): their digits are names, not claims."""
    return re.sub(r"\b[A-Z][A-Z0-9]*\d[A-Z0-9]*\b", lambda m: "" if m.group().upper() in allowed else m.group(),
                  text or "")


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


PRODUCTION_NOTE = re.compile(
    r"\b(current models? shown|visuals? shows?|file (?:photo|image|picture)s?|representational(?: image)?|"
    r"illustration|not independently (?:verified|confirmed|checked|audited)|no (?:implementation |launch |release |"
    r"revision |next |official )?(?:date|deadline|timeline|pricing|price|figures?|confirmation|details?)s? "
    r"(?:was |were |has been |have been )?(?:reported|given|announced|disclosed)|(?:date|price|pricing|details?) "
    r"not (?:yet )?(?:reported|disclosed))", re.I)


NAME_BEFORE = re.compile(r"\b(?!(?:Rs|INR|USD|US|Rupees|Dollars|Over|About|Nearly|Around|Under|Only|Just|At|By|"
                         r"In|On|To|For|And|But|With|From|The|A|An)\b)[A-Z][\w'-]*\s+$")


def claim_numbers(sentence: str) -> set[str]:
    """Numbers a sentence states as facts: not years, not small whole numbers (one to ten), not names or dates
    ('Edge 70', 'iPhone 18', 'November 22')."""
    out = set()
    for m in NUM_RE.finditer(sentence):
        raw = m.group().rstrip(".,")
        if re.fullmatch(r"(19|20)\d\d", raw) or NAME_BEFORE.search(sentence[:m.start()]):
            continue
        n = numbers_in(raw)
        out |= {x for x in n if "." in x or float(x) >= 11}
    return out | spelled_numbers(sentence)


NUM_WORD = (r"(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|"
            r"sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred|"
            r"thousand|lakhs?|crores?|million|billion)")
LONG_SPELLED = re.compile(rf"\b{NUM_WORD}(?:(?:[\s-]+(?:and\s+)?){NUM_WORD}){{4,}}\b", re.I)
NUM_RE = re.compile(r"\d[\d,]*(?:\.\d+)?")


def long_number_problems(text: str) -> list[str]:
    """Exact figures that take seconds to say ('forty thousand nine hundred and ninety nine')."""
    out = []
    for m in NUM_RE.finditer(text):
        raw = m.group().rstrip(".,")
        whole = re.sub(r"\D", "", raw.split(".")[0])
        if len(whole) >= 4 and not re.fullmatch(r"(19|20)\d\d", raw) and sum(c != "0" for c in whole) >= 4 \
                and not APPROX_ANY.search(text[:m.start()]) and not APPROX_UP.search(text[:m.start()]) \
                and not APPROX_DOWN.search(text[:m.start()]):
            out.append(f"'{raw}' takes long to say; round it in the voice ('about ...', 'nearly ...') and show the "
                       "exact figure on screen")
    for m in LONG_SPELLED.finditer(text):
        out.append(f"'{m.group()}' takes long to say; round it in the voice and show the exact figure on screen")
    return out


BARE_FOLLOW = set("is was are were has have had will would could can may might must should also means meant comes "
                  "came follows followed includes included makes made adds added says said shows showed marks marked "
                  "gives gave lets offset offsets affects affected matters happened happens puts leaves left isn't "
                  "wasn't aren't weren't won't doesn't didn't hasn't haven't just now still all alone brings brought "
                  "takes took raises raised cuts ends ended starts started sets keeps kept sends sent helps helped "
                  "needs needed covers covered applies applied remains remained stays stayed becomes became goes went "
                  "gets got tracks tracked counts uses used sees saw".split())


PRONOUN_SAYS = re.compile(r"(?:^|[.!?]\s+)(?:It|They|This|That)\s+(?:also\s+)?(?:says|said|claims|claimed|reports|"
                          r"reported|adds|added|notes|noted|alleges|alleged)\b")


def bare_subject(text: str) -> str | None:
    """A segment that opens on a pronoun with no noun ('It also says', 'These offset taxes'): after a cut the
    viewer has lost what it points to."""
    m = re.match(r"\s*(It|It's|They|They're|This|That|These|Those)\b(?:'s)?[,]?\s*([\w']*)", text or "")
    if not m:
        return None
    w, nxt = m.group(1), m.group(2).lower()
    if w in ("It", "It's", "They", "They're") or not nxt or nxt in BARE_FOLLOW:
        return w
    return None


SHORT_FORMS = [  # (spelled-out regex, short form, regex the cited facts must contain: same thing, not a guess)
    (r"\bbharat stage[- ](?:six|vi|6)\b", "BS6", r"\b(?:BS[- ]?(?:VI|6)|Bharat Stage[- ](?:VI|6|six))\b"),
    (r"\btwenty[- ]overs?\b", "T20", r"\bT20\b"),
    (r"\bgoods and services tax\b", "GST", r"\bGST\b"),
    (r"\bcompressed natural gas\b", "CNG", r"\bCNG\b"),
    (r"\b(?:national eligibility[- ]cum[- ]entrance test|medical entrance exam\w*)", "NEET", r"\bNEET\b"),
    (r"\b(?:joint entrance exam\w*|engineering entrance exam\w*)", "JEE", r"\bJEE\b"),
    (r"\bequated monthly instal+ments?\b", "EMI", r"\bEMIs?\b"),
    (r"\bunified payments interface\b", "UPI", r"\bUPI\b"),
    (r"\breserve bank of india\b", "RBI", r"\bRBI\b"),
]


def short_form_problems(text: str, fact_text: str) -> list[str]:
    return [f"say '{short}': viewers know it by that name, and the cited fact uses it"
            for exp, short, ident in SHORT_FORMS if re.search(exp, text, re.I) and re.search(ident, fact_text)]


PARTY_SUBMISSION = re.compile(r"\b(advocates?|lawyers?|counsel|attorneys?)\b.{0,80}\b(submitted|told the court|"
                              r"argued|contended|claimed|said in court)\b", re.I)


# ---- invented advice (C9): an instruction to the viewer that no cited fact or quote gives
ACTION_VERBS = set("""check update watch try download log avoid make turn switch wait buy use keep delete change call
report verify remove sell hold mix review enable disable install uninstall block share stop ask apply file pay claim
register link set post save visit contact click open book renew submit withdraw invest transfer carry""".split())
ACTION_OBJECT = set("""your the a an it its this that these those them out for with whether if on off up back all any my
our now again here online before ahead away carefully sure first both yourself each every instead early today
tomorrow regularly which what how where not into from at through over in to""".split())
NOT_ACTION = {("set", "to"), ("make", "in"), ("use", "of"), ("report", "on"), ("call", "for"), ("hold", "on")}
NEVER_AUX = set("has have had is was were be been before again once since did does do will would could can may".split())
SUBORDINATE = re.compile(r"^(before|after|if|when|until|once|while|whenever|unless|meanwhile|for now)\b", re.I)
LEADER = re.compile(r"^(?:then|so|and|but|or|just|also|always|please|now|first|instead)\s+", re.I)
MODAL_ADVICE = re.compile(r"\b(you should|you can|you need to|you'll want to|you must|remember to|don't forget to|"
                          r"it's worth)\s+(?:still\s+|now\s+|also\s+|just\s+)?([a-z']+)", re.I)
REPORTED = re.compile(r"\b(says?|said|told|tells|urged?|urges|asked|asks|advised?|advises|warned|warns|"
                      r"according to|wants?|wanted|recommend\w*|suggest\w*|appeal\w*|directed|ordered|instructed|"
                      r"reportedly)\b", re.I)
ACTION_SYNONYMS = {"mix": ["mix", "combin"], "update": ["updat", "up to date", "latest version"],
                   "check": ["check", "verif"], "verify": ["verif", "check"], "log": ["log out", "logout", "sign out"],
                   "remove": ["remov", "delet"], "delete": ["delet", "remov"], "turn": ["turn off", "turn on", "disabl",
                                                                                       "enabl"],
                   "watch": ["watch", "stream", "telecast", "broadcast", "live on"],
                   "book": ["book", "reserv", "ticket"], "file": ["fil", "submit"], "apply": ["appl", "registr"]}
CAPABILITY = {"try", "use", "post", "switch", "watch", "buy", "book", "pay", "apply"}
AVAILABLE = re.compile(r"\b(available|allows?|lets|advised|open|opens|enabled|rolling out|can|on sale|launch\w*)\b",
                       re.I)


def find_actions(text: str) -> list[dict]:
    """Instructions to the viewer: imperative clauses ('Check whether ...', 'Before X, update Y', 'Don't ...')
    and modal advice ('you should ...'). Questions and reported speech ('the bank says update your app') are
    not the reel's own advice."""
    found = []
    text = re.sub(r"[\"\u201c][^\"\u201d]*[\"\u201d]", "", (text or "").replace("\u2019", "'"))
    for sent in sentences(text):
        if sent.rstrip().endswith("?") or REPORTED.search(sent):
            continue
        clauses = [c.strip() for c in re.split(r"[,;:\u2014]|\s-\s", sent) if c.strip()]
        for i, c in enumerate(clauses):
            c0 = LEADER.sub("", c).strip().rstrip(".!")
            if i == 0 and len(clauses) > 1 and SUBORDINATE.match(c0):
                continue  # 'Before giving it access, check ...': the instruction follows the comma
            toks = re.findall(r"[A-Za-z']+", c0)
            if not toks:
                continue
            verb, rest = toks[0].lower(), [x.lower() for x in toks[1:]]
            if verb in ("don't", "never", "do") and rest:
                neg = verb
                if verb == "do":
                    if rest[0] != "not" or len(rest) < 2:
                        continue
                    rest = rest[1:]
                verb, rest = rest[0], rest[1:]
                if verb in NEVER_AUX or (neg == "never" and verb not in ACTION_VERBS):
                    continue  # 'Never before has ...' is narration, not an instruction
                found.append({"verb": verb, "clause": c0})
                continue
            if verb not in ACTION_VERBS or not rest:
                continue
            if rest[0] not in ACTION_OBJECT or (verb, rest[0]) in NOT_ACTION:
                continue  # 'Share prices fell', 'Set to launch': a noun or a participle, not an instruction
            if re.search(r"\band\b.*\b(would|will)\b", c0, re.I):
                continue  # 'Hit it and payments would stop' describes a consequence
            found.append({"verb": verb, "clause": c0})
        for m in MODAL_ADVICE.finditer(sent):
            if m.group(2).lower() in ACTION_VERBS:  # 'you can ...' describes what a change allows
                found.append({"verb": m.group(2).lower(), "clause": sent[m.start():].rstrip(".!"),
                              "capability": m.group(1).lower() == "you can"})
    return found


def _stem(v: str) -> str:
    return v[:-1] if len(v) > 3 and v[-1] in "ey" else v


def action_supported(action: dict, support: str) -> bool:
    st, clause, verb = support.lower(), action["clause"].lower(), action["verb"]
    stems = {_stem(verb)} | set(ACTION_SYNONYMS.get(verb, []))
    stems |= {x for k, xs in ACTION_SYNONYMS.items() for x in xs if any(y in clause for y in xs) and k != verb}
    if any(re.search(rf"\b{re.escape(x)}", st) for x in stems):
        return True
    # 'try posting from the web' <- 'available on X's web version'
    if (verb in CAPABILITY or action.get("capability")) and AVAILABLE.search(st):
        nouns = content_words(clause) - {verb}
        return any(re.search(rf"\b{re.escape(n.rstrip('s'))}", st) for n in nouns if len(n) > 3)
    return False


def unsupported_actions(text: str, support: str) -> list[str]:
    return [a["clause"] for a in find_actions(text) if not action_supported(a, support)]


# ---- the hook overlay is the cover headline: it should add the number, the twist or the stake
HOOK_LABEL = re.compile(r"^(?:breaking(?: news)?|big news|just in|news alert|alert|update|latest|developing|"
                        r"exclusive|explained|live|new|watch|today|tonight|this week|top story|news|big update|"
                        r"what happened)[\s!.:]*$", re.I)
VENUE = re.compile(r"^(?:(?:at|in|from|live from|inside|outside)\s+[A-Za-z][\w'.&-]*(?:\s+[A-Za-z][\w'.&-]*){0,3}|"
                   r"(?:[A-Za-z][\w'.&-]*\s+){0,3}(?:stadium|arena|ground|grounds|maidan|hall|centre|center|"
                   r"auditorium|bhavan|bhawan|secretariat|parliament|assembly|high court|supreme court|summit))"
                   r"[\s!.]*$", re.I)


def hook_overlay_problem(on: str) -> str | None:
    on = str(on or "").strip()
    if not on or gates.hook_text_problem(on):
        return None  # a bare date with digits is already an error
    ws = re.findall(r"[A-Za-z0-9']+", on)
    kind = None
    if HOOK_LABEL.match(on):
        kind = "a label"
    elif ws and all(gates.DATE_WORDS.match(w) or gates.STATUS_WORDS.match(w) or w.lower() in ("this", "next", "week")
                    for w in ws):
        kind = "a date"
    elif not re.search(r"\d", on) and VENUE.match(on):
        kind = "a venue"
    if not kind:
        return None
    return (f"the hook overlay '{on}' is only {kind}; show what the voice doesn't say: the number with a "
            "comparison, the twist, or what it means for the viewer")


# ---- endings
DEAD_END = re.compile(r"\b(awaits?|awaiting|scheduled to resume|subject to|resumes? (?:on|in|from)|"
                      r"asked\b.{0,40}\bfor (?:a |the )?reports?)\b", re.I)
MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
          "november", "december"]
DATE_WORD = re.compile(r"\b(" + "|".join(MONTHS) + r"|monday|tuesday|wednesday|thursday|friday|saturday|sunday|"
                       r"tomorrow|tonight|next week|next month|next year)\b", re.I)


def _adds_something(outro: str, earlier: str) -> bool:
    """A new number, date or name the earlier lines didn't have."""
    if all_numbers(outro) - all_numbers(earlier):
        return True
    if {m.lower() for m in DATE_WORD.findall(outro)} - {m.lower() for m in DATE_WORD.findall(earlier)}:
        return True
    def names_in(t: str, skip_first: bool) -> set[str]:
        out = set()
        for s in sentences(t):
            toks = re.findall(r"[A-Za-z][\w'-]*", s)
            out |= {re.sub(r"'s$", "", w) for w in toks[1 if skip_first else 0:] if re.match(r"[A-Z][a-z]", w)}
        return out
    return bool(names_in(outro, True) - names_in(earlier, False))


def ending_warnings(segs: list[dict], bf: dict, names: list[str]) -> list[str]:
    """Endings that trail off: a 'So ...' recap, only facts already used, a procedure or a credit as the last
    words, or a 'next' date that has already passed when the reel posts."""
    if not segs or segs[-1].get("role") != "outro":
        return []
    out = []
    outro = str(segs[-1].get("text", "")).strip()
    hook = str(segs[0].get("text", "")) if len(segs) > 1 else ""
    earlier = " ".join(str(g.get("text", "")) for g in segs[:-1])
    ow = content_words(outro)
    used = {f for g in segs[:-1] for f in (g.get("facts") or []) if isinstance(f, str)}
    ofacts = [f for f in segs[-1].get("facts") or [] if isinstance(f, str)]
    if re.match(r"\s*So\b", outro) and ow and (len(ow & content_words(hook)) / len(ow) > 0.4
                                               or not _adds_something(outro, earlier)):
        out.append("outro: 'So ...' sums up what the reel already said; end on something new: what changes for the "
                   "viewer and when, a record, or a line from the people involved")
    elif ofacts and set(ofacts) <= used and "?" not in outro and not _adds_something(outro, earlier):
        out.append("outro: it only recaps facts already used (no new date, number or name); end on a fact the reel "
                   "hasn't used yet")
    if (m := DEAD_END.search(outro)) and not re.search(r"\byou(?:r)?\b", outro, re.I):
        out.append(f"outro: ends on a procedure ('{m.group(0)}'); end on what changes for viewers, or the next date "
                   "and what it decides")
    last = " ".join(words(outro)[-5:])
    if re.search(r"\b(reports?|reported|reportedly)\b", last, re.I) or named_outlets(last, names):
        out.append("outro: the last words are a credit; put the credit earlier, end on the news")
    out += stale_next_problems(outro, bf.get("publish_at"))
    return out


IST = timezone(timedelta(hours=5, minutes=30))
ORDINALS = {w: i for i, w in enumerate("zeroth first second third fourth fifth sixth seventh eighth ninth tenth "
                                       "eleventh twelfth thirteenth fourteenth fifteenth sixteenth seventeenth "
                                       "eighteenth nineteenth twentieth".split())}
ORDINALS.update({f"twenty-{w}": 20 + ORDINALS[w] for w in ("first", "second", "third", "fourth", "fifth", "sixth",
                                                           "seventh", "eighth", "ninth")})
ORDINALS.update({"thirtieth": 30, "thirty-first": 31})
_MON = "|".join(MONTHS)
EVENT_DATE = re.compile(rf"\b(?:(\d{{1,2}})(?:st|nd|rd|th)?\s+({_MON})|({_MON})\s+(\d{{1,2}}|[a-z]+(?:-[a-z]+)?)"
                        rf"(?:st|nd|rd|th)?)\b(?:,?\s+((?:19|20)\d\d))?", re.I)
EVENT_TIME = re.compile(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)\s*(ist|gmt|utc)?\b|"
                        r"\b(\d{2})(\d{2})\s*(gmt|utc|ist)\b", re.I)


def stale_next_problems(outro: str, publish_at) -> list[str]:
    """The ending's date compared with the post time in IST: a date before the post day, the post day itself
    with no later time, or a time already gone is stale by the time viewers see it."""
    if not publish_at:
        return []
    try:
        pub = datetime.fromisoformat(str(publish_at))
    except ValueError:
        return []
    pub = (pub if pub.tzinfo else pub.replace(tzinfo=IST)).astimezone(IST)
    m = EVENT_DATE.search(outro or "")
    if not m:
        return []
    if m.group(1):
        day, month = int(m.group(1)), MONTHS.index(m.group(2).lower()) + 1
    else:
        month, d = MONTHS.index(m.group(3).lower()) + 1, m.group(4).lower()
        day = int(d) if d.isdigit() else ORDINALS.get(d, 0)
    year = int(m.group(5)) if m.group(5) else pub.year
    try:
        date = datetime(year, month, day).date()
        if not m.group(5) and (pub.date() - date).days > 90:  # "January 10" said in November means next year
            date = datetime(year + 1, month, day).date()
    except ValueError:
        return []
    at = None
    if t := EVENT_TIME.search(outro):
        if t.group(5):
            hh, mm, tz = int(t.group(5)), int(t.group(6)), t.group(7).lower()
        else:
            pm = t.group(3).lower().startswith("p")
            hh, mm, tz = int(t.group(1)) % 12 + (12 if pm else 0), int(t.group(2) or 0), (t.group(4) or "ist").lower()
        at = datetime(date.year, date.month, date.day, hh, mm, tzinfo=IST if tz == "ist" else timezone.utc)
        at = at.astimezone(IST)
        date = at.date()
    if date < pub.date():
        return [f"outro: its date ({date}) is before the reel posts ({pub.date()}, IST); end on what comes next"]
    if date == pub.date() and (at is None or at <= pub):
        return [f"outro: its date ({date}) is the day the reel posts (IST); by the time viewers see it, it may have "
                "happened. End on the next step after it"]
    return []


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
