"""Step 2: photos and official video, by driving news-media-agent with a Copilot CLI agent and a
supervisor that checks the result and sends follow-ups for missing shots."""
from __future__ import annotations

import re
import shutil
from pathlib import Path

from .agent import run_agent
from .config import load_settings
from .state import Story
from .util import read_json, write_json

MEDIA_PROMPT = """You are the photo and video editor for a news reel. Collect media for ONE story by
following the news-media skill in .claude/skills/news-media/SKILL.md (read it first, then follow it).

Differences from the skill text, because you run inside an automated pipeline:
- Run the tools as `nm <command> ...` instead of `python tools.py <command> ...` (same arguments).
  Only `nm` commands are allowed. Write channel handles as `@name` (never `/@name`, which is read as a
  file path and refused).
- "Read the grid image" means: open the `grid_to_look_at` file with your file viewing tool and look at it.
- Do not ask questions; nobody is watching. Decide, and note doubts in the finish summary.
- The story has already been researched from several sources (below). Do NOT run `nm news`.
  Read 2-3 of the article URLs below (in the order given). If a read fails or is thin, go to the next URL.
- Register every official site below with `nm official-site <domain>` BEFORE reading its pages.

STORY: {headline}
SUMMARY: {summary}
CENTRAL PEOPLE: {people}
CENTRAL ORGANISATIONS / PRODUCTS / PLACES: {orgs}
OFFICIAL SITES: {official_sites}
OFFICIAL PAGES ABOUT THIS STORY: {official_urls}
ARTICLE URLS (best first): 
{urls}
SUGGESTED SHOTS (adapt them): 
{shots}

Start with: nm start "{title}"
Finish with: nm finish --summary "..."  (always call finish, even if some shots are missing)."""

FOLLOWUP_PROMPT = """The pipeline supervisor checked your media folder:
{problems}

Keep working in the same story folder (do NOT run `nm start` again). {asks}
Remember: real photos only, no watermarks, official footage only for video.
When done, run `nm finish --summary "..."` again."""


def media_root(story: Story) -> Path:
    return story.p("media")


def media_folder(story: Story) -> Path | None:
    cur = media_root(story) / ".current"
    if cur.exists():
        p = Path(cur.read_text(encoding="utf-8").strip())
        return p if p.exists() else None
    found = sorted(media_root(story).glob("*/_work/state.json"))
    return found[-1].parent.parent if found else None


def media_index(story: Story) -> list[dict]:
    """Every kept photo and clip as m01, m02 ... (paths relative to the story folder)."""
    f = media_folder(story)
    if not f:
        return []
    st = read_json(f / "_work" / "state.json", {}) or {}
    rel = f.relative_to(story.dir).as_posix()
    items = []
    for k in st.get("kept", []):
        c = st.get("cands", {}).get(k["id"], {})
        if not (f / k["path"]).exists():
            continue
        items.append({"kind": "image", "path": f"{rel}/{k['path']}", "shot": k["shot"], "why": k.get("why", ""),
                      "credit": c.get("credit", ""), "rights": c.get("rights", "third_party"),
                      "width": c.get("w", 0), "height": c.get("h", 0), "source_url": c.get("url", "")})
    for c in st.get("clips", []):
        it = _clip_item(f, rel, c, c.get("shot", ""), c.get("channel", ""), c.get("rights", "official"))
        if it:
            items.append(it)
    if not items:
        items = _manifest_items(f, rel)
    for i, it in enumerate(items, 1):
        it["id"] = f"m{i:02d}"
    _annotate(story, items)
    write_json(story.p("media_index.json"), items)
    return items


def _clip_item(f: Path, rel: str, c: dict, shot: str, credit: str, rights: str) -> dict | None:
    """A kept clip. The original (landscape) cut is preferred: the reel reframes it around its subject, which
    beats the media agent's fixed centre crop; the 9:16 copy is the fallback."""
    p = next((x for x in (c.get("path"), c.get("vertical")) if x and (f / x).exists()), None)
    if not p:
        return None
    return {"kind": "clip", "path": f"{rel}/{p}", "shot": shot or c.get("why", "").split(":")[0],
            "why": c.get("why", ""), "credit": credit, "rights": rights,
            "duration": round(float(c["end"]) - float(c["start"]), 2), "vertical": p == c.get("vertical"),
            "source_url": c.get("source_url", "")}


def _manifest_items(f: Path, rel: str) -> list[dict]:
    """Fallback when the agent's work state lost its kept list (seen when a follow-up restarted the
    workspace): `nm finish` already wrote every saved photo and clip to manifest.json."""
    out = []
    for a in (read_json(f / "manifest.json", {}) or {}).get("assets", []):
        if a.get("status") != "saved":
            continue
        reason = str(a.get("reason", ""))
        shot = (a.get("scores") or {}).get("shot") or reason.split(":")[0] or a.get("title", "")
        why = reason.split(":", 1)[1].strip() if ":" in reason else reason
        if a.get("kind") == "image":
            if a.get("path") and (f / a["path"]).exists():
                out.append({"kind": "image", "path": f"{rel}/{a['path']}", "shot": shot, "why": why,
                            "credit": a.get("credit", ""), "rights": a.get("rights", "third_party"),
                            "width": a.get("width", 0), "height": a.get("height", 0),
                            "source_url": a.get("url", "")})
            continue
        for c in a.get("clips") or []:
            it = _clip_item(f, rel, c, "", a.get("credit", ""), a.get("rights", "official"))
            if it:
                out.append(it)
    return out


def _annotate(story: Story, items: list[dict]) -> None:
    """Faces, subject, crop track/layouts and the screenshot/chart flag for each item (newsreels.reframe; cached
    by file size + mtime + analysis version)."""
    from .media_analysis import analyze_clip, analyze_image
    from .reframe import VERSION
    keys = ("faces", "focus", "graphic", "aspect", "px", "box", "bg", "subject", "layout", "panels", "product",
            "track", "layouts", "subj", "fs", "focus0")
    cache_p = story.p("media", "analysis.json")
    cache = read_json(cache_p, {}) or {}
    for it in items:
        p = story.p(it["path"])
        key = f"{it['path']}|{p.stat().st_size}|{int(p.stat().st_mtime)}"
        if (cache.get(key) or {}).get("v") != VERSION:
            hint = f"{it.get('shot', '')} {it.get('why', '')}"
            try:
                cache[key] = (analyze_image if it["kind"] == "image" else analyze_clip)(p, hint)
            except Exception as e:  # noqa: BLE001 - analysis is an enhancement, never a blocker
                cache[key] = {"faces": [], "focus": [0.5, 0.45], "graphic": False, "error": str(e)[:120],
                              "v": VERSION}
        it.update({k: cache[key][k] for k in keys if cache[key].get(k) is not None})
        it["blocked"] = _blocked(it)
    write_json(cache_p, cache)


def _blocked(it: dict) -> bool:
    """Stock-site previews are watermarked by design; such items stay in the index (ids are stable) but may
    not be used."""
    from .util import domain
    s = load_settings()
    doms = [d.lower() for d in s.get("media.blocked_domains", []) or []]
    hay = f"{it.get('credit', '')} {domain(it.get('source_url', ''))}".lower()
    return any(d in hay or d.split(".")[0] in hay.split() for d in doms)


def assess(story: Story) -> tuple[list[str], list[str]]:
    """(problems, asks) for the supervisor; empty problems = good enough."""
    s = load_settings()
    items = media_index(story)
    d = read_json(story.p("dossier.json"), {}) or {}
    problems, asks = [], []
    f = media_folder(story)
    if not f:
        return ["No media folder exists: `nm start` was never run."], ["Start the story and collect media."]
    # every kept item counts for the reel (non-official rights are flagged at QC), except watermarked stock
    usable = [x for x in items if not x.get("blocked")]
    need = int(s.get("media.min_items", 4))
    if len(usable) < need:
        problems.append(f"Only {len(usable)} photos/clips are kept; the reel needs at least {need}.")
        if not any(x["kind"] == "clip" for x in items):
            asks.append("Check the official sites' pages and the organisations' verified channels for footage "
                        "of this event, and clip 2-3 moments if any exists.")
    covered = " ".join(x["shot"].lower() for x in items)
    missing = [sh for sh in d.get("shot_ideas", []) if not _overlap(sh, covered)]
    if missing and len(usable) < need:
        asks.append("Shots still uncovered: " + "; ".join(missing[:4]) + ". Try different, more visual queries.")
    if not (f / "manifest.json").exists():
        problems.append("`nm finish` was not called (run it with a summary).")
    return problems, asks


def _overlap(shot: str, covered: str) -> bool:
    terms = [t for t in re.findall(r"[a-z0-9]+", shot.lower()) if len(t) > 3]
    return bool(terms) and sum(t in covered for t in terms) >= max(1, len(terms) // 2)


def brief(story: Story) -> str:
    d = read_json(story.p("dossier.json"), {}) or {}
    from .articles import sources as list_sources
    good = {x["id"]: x for x in list_sources(story) if x["status"] == "ok"}
    order = {"official": 0, "primary": 0, "wire": 1, "outlet": 2}
    ranked = sorted(d.get("sources", []), key=lambda x: order.get(x.get("role"), 3))
    urls = [good[x["id"]]["url"] for x in ranked if x["id"] in good][:6]
    ent = d.get("entities", {}) or {}
    return MEDIA_PROMPT.format(
        headline=d.get("headline", story.spec.get("title", "")), summary=d.get("summary", ""),
        people=", ".join(ent.get("people", [])[:3]) or "-",
        orgs=", ".join((ent.get("organisations", []) + ent.get("products", []) + ent.get("places", []))[:6]) or "-",
        official_sites=", ".join(d.get("official_sites", [])) or "(none found)",
        official_urls="\n".join(d.get("official_urls", [])) or "(none found)",
        urls="\n".join(f"- {u}" for u in urls), shots="\n".join(f"- {x}" for x in d.get("shot_ideas", [])) or "-",
        title=d.get("headline", story.spec.get("title", ""))[:70].replace('"', "'"))


def run_media(story: Story, log) -> dict:
    """Run the media agent, then supervise: up to N follow-ups for missing material."""
    s = load_settings()
    nma = s.path("news_media_agent")
    root = media_root(story)
    root.mkdir(parents=True, exist_ok=True)
    profile = story.p("_chrome_profile")
    env = {"NEWSMEDIA_OUT": root, "NEWSMEDIA_PROFILE": profile, "NEWS_MEDIA_AGENT": nma,
           "NEWSMEDIA_PYTHON": s.get("paths.media_python", "python")}
    allow = ["shell(nm:*)"]
    timeout = float(s.get("agents.timeout_min.media", 45))
    logf = story.p("logs", "media.log")
    session = story.stage("media").get("session")
    if session and media_folder(story):
        res = run_agent(FOLLOWUP_PROMPT.format(problems="The previous run was interrupted.",
                                               asks="Continue where you stopped."),
                        cwd=nma, log=logf, allow=allow, add_dirs=[root], timeout_min=timeout, env=env,
                        resume=session, name="media")
    else:
        res = run_agent(brief(story), cwd=nma, log=logf, allow=allow, add_dirs=[root], timeout_min=timeout,
                        env=env, name="media")
    story.set_stage("media", session=res.session_id)
    rounds = 0
    problems, asks = assess(story)
    while problems and rounds < int(s.get("media.max_followups", 2)):
        rounds += 1
        log(f"media supervisor round {rounds}: {' '.join(problems)}")
        res = run_agent(FOLLOWUP_PROMPT.format(problems="\n".join(f"- {p}" for p in problems),
                                               asks=" ".join(asks) or "Fill the gaps you can."),
                        cwd=nma, log=logf, allow=allow, add_dirs=[root], timeout_min=timeout / 2, env=env,
                        resume=res.session_id, name=f"media-followup-{rounds}")
        problems, asks = assess(story)
    shutil.rmtree(profile, ignore_errors=True)
    items = media_index(story)
    return {"items": len(items), "clips": sum(x["kind"] == "clip" for x in items), "followups": rounds,
            "open_problems": problems}
