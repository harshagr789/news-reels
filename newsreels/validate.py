"""Quality gates. Agents write JSON; these checks decide whether it is good enough and say exactly
what to fix. Checks never trust the agent: fact status is recomputed from distinct outlets, numbers
must appear in the cited articles, and URLs must have come from a real search or fetch."""
from __future__ import annotations

import re
from pathlib import Path

from .articles import article_files, load_article, art_status, story_texts
from .config import load_settings
from .search import norm_url, seen_urls
from .state import Story
from .themes import THEMES
from .util import all_numbers, outlet_key, read_json, words, write_json

ROLES = {"official", "primary", "wire", "outlet"}
ATTRIBUTION = re.compile(r"\b(according to|said|says|say|told|report(?:s|ed|edly)?|claim(?:s|ed)?|alleg\w*|"
                         r"per|announced|confirmed|estimates?)\b", re.I)


# ------------------------------------------------------------------ scout
def check_stories(run_dir: Path, need: int) -> tuple[list[str], list[str], dict | None]:
    p = run_dir / "_scout" / "stories.json"
    data = read_json(p)
    if not isinstance(data, dict) or not isinstance(data.get("stories"), list):
        return [f"{p} is missing or is not an object with a 'stories' list"], [], None
    errs, warns = [], []
    seen = seen_urls(run_dir)
    titles = set()
    for i, s in enumerate(data["stories"], 1):
        tag = f"story {i}"
        for k in ("title", "angle", "query"):
            if not str(s.get(k, "")).strip():
                errs.append(f"{tag}: '{k}' is empty")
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
    if len(data["stories"]) < need:
        errs.append(f"need at least {need} stories, got {len(data['stories'])}")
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
def check_script(story: Story, media_ids: set[str]) -> tuple[list[str], list[str], dict | None]:
    s = load_settings()
    p = story.p("script.json")
    sc = read_json(p)
    if not isinstance(sc, dict) or not isinstance(sc.get("segments"), list):
        return [f"{p.name} is missing or has no 'segments' list"], [], None
    d = read_json(story.p("dossier.json"), {}) or {}
    facts = {f["id"]: f for f in d.get("facts", [])}
    outlets = {str(x.get("outlet", "")).lower() for x in d.get("sources", []) if x.get("outlet")}
    errs, warns = [], []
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
    prev_media = None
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
        if g.get("role") == "hook" and len(words(text)) > int(s.get("script.max_hook_words", 14)):
            errs.append(f"{tag}: hook is over {s.get('script.max_hook_words', 14)} words")
        if g.get("role") == "outro" and not text.rstrip().endswith("?"):
            errs.append(f"{tag}: outro must end with a question for the comments")
        cited = [f for f in g.get("facts") or []]
        if g.get("role") in ("hook", "beat") and not cited:
            errs.append(f"{tag}: cite the dossier facts it states in 'facts'")
        if unknown := [f for f in cited if f not in facts]:
            errs.append(f"{tag}: unknown fact ids {unknown}")
        fact_text = " ".join(facts[f]["text"] for f in cited if f in facts)
        if bad := sorted(all_numbers(text) - all_numbers(fact_text)):
            errs.append(f"{tag}: number(s) {bad} are not in its cited facts")
        if bad := sorted(all_numbers(on) - all_numbers(fact_text) - all_numbers(text)):
            errs.append(f"{tag}: onscreen number(s) {bad} are not in its cited facts")
        if any(facts.get(f, {}).get("status") in ("single", "disputed") for f in cited):
            if not ATTRIBUTION.search(text) and not any(o and o in text.lower() for o in outlets):
                errs.append(f"{tag}: cites a single-source or disputed fact; attribute it in the narration "
                            "(\"according to Reuters\", \"officials say\")")
        m = g.get("media")
        if m != "card" and m not in media_ids:
            errs.append(f"{tag}: media {m!r} is not a media id from `nr media` (or 'card')")
        if m and m != "card" and m == prev_media:
            warns.append(f"{tag}: same media as the previous segment")
        prev_media = m
    if media_ids and all(g.get("media") == "card" for g in segs):
        errs.append("media is available but every segment uses 'card'")
    return errs, warns, sc


def save_normalized(path: Path, data: dict) -> None:
    write_json(path, data)
