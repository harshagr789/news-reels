"""Orchestrator: area -> scout -> per story (in parallel): research -> media -> script -> voice ->
timeline -> render -> qc. Each stage reads and writes files in the story folder, records a fingerprint
of its inputs in state.json, and is skipped on re-runs when nothing changed."""
from __future__ import annotations

import shutil
import threading
import time
import traceback
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from . import articles, media, qc, render, search, timeline, video, voice
from .agent import run_agent, skill_text
from .config import ROOT, load_settings
from .state import Story
from .themes import story_theme
from .util import fingerprint, now_iso, read_json, slug, write_json
from .validate import check_dossier, check_script, check_stories

STORY_STAGES = ["research", "media", "script", "voice", "video", "timeline", "render", "qc"]
_print_lock = threading.Lock()


class StageFailed(RuntimeError):
    pass


class Logger:
    def __init__(self, run_dir: Path):
        self.path = run_dir / "pipeline.log"

    def __call__(self, msg: str, who: str = "run") -> None:
        line = f"[{datetime.now():%H:%M:%S}] {who:<28} {msg}"
        with _print_lock:
            print(line, flush=True)
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(line + "\n")


# ------------------------------------------------------------------ run setup
def new_run(area: str, since: str, n: int, name: str | None = None) -> Path:
    s = load_settings()
    run_dir = s.runs_dir / (name or f"{datetime.now():%Y-%m-%d_%H%M}_{slug(area, 32)}")
    run_dir.mkdir(parents=True, exist_ok=True)
    if not (run_dir / "run.json").exists():
        write_json(run_dir / "run.json", {"area": area, "since": since, "stories_wanted": n, "created": now_iso()})
    return run_dir


def agent_allow(*writes: Path) -> list[str]:
    return ["shell(nr:*)"] + [f"write({w})" for w in writes]


def _recent_reels_note(days: int = 7) -> str:
    """Stories exported in the last `days` days (first caption line), so the scout doesn't make them again."""
    from datetime import date, timedelta
    root = load_settings().path("exports")
    cut = (date.today() - timedelta(days=days)).isoformat()
    seen = []
    for d in sorted(root.glob("*/????-??-??_*"), key=lambda p: p.name, reverse=True):
        if d.parent.name == "clips" or d.name[:10] < cut or not (d / "caption.txt").exists():
            continue
        first = (d / "caption.txt").read_text(encoding="utf-8").strip().splitlines()[:1]
        if first:
            seen.append(f"{d.name[:10]}: {first[0][:140]}")
    if not seen:
        return ""
    return ("Reels already made in the last week - do not pick these stories again unless there is a clearly new "
            "development (then say what is new):\n- " + "\n- ".join(seen[:60]) + "\n")


# ------------------------------------------------------------------ step 1a: scout
def scout(run_dir: Path, log: Logger, force: bool = False) -> list[Story]:
    s = load_settings()
    run = read_json(run_dir / "run.json")
    need = int(run["stories_wanted"])
    reserves = int(s.get("reserves", 3))
    stories_file = run_dir / "_scout" / "stories.json"
    if not force and stories_file.exists() and not check_stories(run_dir, need)[0] and _story_dirs(run_dir):
        log("scout: reusing existing story list")
        return _story_dirs(run_dir)

    log(f"scout: collecting candidates for '{run['area']}' (last {run['since']})")
    rows = []
    try:
        search.save_feeds(run_dir, run["since"])
        rows += search.feed_matches(run_dir, run["area"], n=60)
    except Exception as e:  # noqa: BLE001
        log(f"scout: feeds failed ({e}); continuing with GDELT")
    res = search.search(run_dir, run["area"], run["since"], 75, ("bing", "gdelt"))
    rows += res["results"]
    if res["errors"]:
        log(f"scout: search errors {res['errors']}")
    lines = [f"# Candidates for AREA: {run['area']} (last {run['since']}). Use `nr search` for more.", ""]
    seen = set()
    for r in rows:
        if r["url"] in seen:
            continue
        seen.add(r["url"])
        summ = f" — {r['summary'][:160]}" if r.get("summary") else ""
        lines.append(f"[{len(seen)}] {r.get('when') or '?'} | {r['outlet']} | {r['title']}{summ} | {r['url']}")
    (run_dir / "_scout").mkdir(exist_ok=True)
    (run_dir / "_scout" / "candidates.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    log(f"scout: {len(seen)} candidates; asking the scout agent to pick {need} + {reserves} reserves")

    prompt = (skill_text("news-scout") + f"\n\n---\nAREA: {run['area']}\nTIME WINDOW: last {run['since']}\n"
              f"Pick {need + reserves} stories, best first (the first {need} become reels, the rest are reserves).\n"
              + _recent_reels_note() +
              "Your working folder is the run folder (it contains _scout/).")
    env = {"NEWSREELS_RUN": run_dir, "NEWSREELS_NEED": need}
    allow = agent_allow(stories_file)
    t = float(s.get("agents.timeout_min.scout", 15))
    res = run_agent(prompt, cwd=run_dir, log=run_dir / "logs" / "scout.log", allow=allow, timeout_min=t, env=env,
                    name="scout")
    errs, _, data = check_stories(run_dir, need)
    if errs:
        log(f"scout: fixing {len(errs)} problem(s)")
        run_agent("`nr check-stories` reports these problems; fix _scout/stories.json and re-check:\n- "
                  + "\n- ".join(errs), cwd=run_dir, log=run_dir / "logs" / "scout.log", allow=allow,
                  timeout_min=t / 2, env=env, resume=res.session_id, name="scout-fix")
        errs, _, data = check_stories(run_dir, need)
    shutil.rmtree(run_dir / "_profiles", ignore_errors=True)
    if data is None or not data.get("stories"):
        raise StageFailed("scout produced no stories: " + "; ".join(errs))
    if errs:  # keep only the stories that pass on their own
        log(f"scout: still has problems, keeping valid stories only: {errs[:3]}")
    min_interest = int(s.get("scout.min_interest", 3))
    picked = []
    for sp in data["stories"]:
        score = sp.get("interest")
        if isinstance(score, int) and score < min_interest:
            log(f"scout: skipping '{sp.get('title')}' (interest {score} < {min_interest})")
            continue
        picked.append(sp)
    if not picked:
        raise StageFailed(f"scout found no story with interest >= {min_interest}")
    out = []
    for i, sp in enumerate(picked, 1):
        d = run_dir / "stories" / f"{i:02d}_{slug(sp['title'], 40)}"
        d.mkdir(parents=True, exist_ok=True)
        spec = {**sp, "rank": i, "area": run["area"], "since": run["since"]}
        spec["theme"] = story_theme(spec)  # the scout's label, or keywords when it is missing
        write_json(d / "story.json", spec)
        st = Story(d)
        if not (d / "state.json").exists():
            st.set_status("queued" if i <= need else "reserve")
        out.append(st)
    log("scout: " + " | ".join(f"{x.spec['rank']}. {x.spec['title']}" for x in out))
    return out


def _story_dirs(run_dir: Path) -> list[Story]:
    d = run_dir / "stories"
    return [Story(p) for p in sorted(d.iterdir()) if (p / "story.json").exists()] if d.exists() else []


# ------------------------------------------------------------------ stage runner
def run_stage(story: Story, name: str, fn, inputs: list[Path], outputs: list[Path], log: Logger,
              force: bool = False, extra: str = ""):
    fp = fingerprint(*inputs, extra=name + extra)
    st = story.stage(name)
    degraded = bool((st.get("result") or {}).get("fallback_from"))  # e.g. voiced by the fallback provider
    if (not force and not degraded and st.get("status") == "done" and st.get("fp") == fp
            and all(Path(o).exists() for o in outputs)):
        log(f"{name}: up to date", story.name)
        return st.get("result")
    log(f"{name}: start", story.name)
    story.set_stage(name, status="running", started=now_iso(), error=None, story_status="active")
    t0 = time.monotonic()
    try:
        result = fn()
    except Exception as e:  # noqa: BLE001
        story.set_stage(name, status="failed", error=f"{type(e).__name__}: {e}",
                        trace=traceback.format_exc()[-2000:])
        log(f"{name}: FAILED {type(e).__name__}: {e}", story.name)
        raise
    story.set_stage(name, status="done", fp=fp, result=result, seconds=round(time.monotonic() - t0))
    log(f"{name}: done in {time.monotonic() - t0:.0f}s {result if result else ''}", story.name)
    return result


# ------------------------------------------------------------------ stages
def do_research(story: Story, log: Logger) -> dict:
    s = load_settings()
    spec = story.spec
    prompt = (skill_text("news-researcher") + "\n\n---\nYOUR STORY (also in story.json):\n"
              f"TITLE: {spec['title']}\nANGLE: {spec.get('angle', '')}\nQUERY: {spec.get('query', '')}\n"
              "SEED URLS:\n" + "\n".join(f"- {u}" for u in spec.get("seed_urls", []))
              + "\nYour working folder is this story's folder.")
    env = {"NEWSREELS_STORY": story.dir}
    allow = agent_allow(story.p("dossier.json"))
    t = float(s.get("agents.timeout_min.research", 25))
    res = run_agent(prompt, cwd=story.dir, log=story.p("logs", "research.log"), allow=allow, timeout_min=t, env=env,
                    name="research")
    errs, warns, d = check_dossier(story)
    tries = 1
    while errs and tries < int(s.get("research.max_attempts", 2)):
        tries += 1
        log(f"research: dossier has {len(errs)} problem(s), sending them back", story.name)
        res = run_agent("The dossier check failed. Fix these problems (search and fetch more sources if needed), "
                        "rewrite dossier.json and run `nr check-dossier` until ok:\n- " + "\n- ".join(errs),
                        cwd=story.dir, log=story.p("logs", "research.log"), allow=allow, timeout_min=t, env=env,
                        resume=res.session_id, name=f"research-fix-{tries}")
        errs, warns, d = check_dossier(story)
    if errs:
        raise StageFailed("dossier not good enough: " + "; ".join(errs[:4]))
    write_json(story.p("dossier.json"), d)
    articles.write_sources_md(story)
    shutil.rmtree(story.p("_chrome_profile_search"), ignore_errors=True)
    return {"sources": len(d["sources"]), "outlets": sorted({x["outlet_key"] for x in d["sources"]}),
            "facts": len(d["facts"]), "confirmed": sum(f["status"] == "confirmed" for f in d["facts"]),
            "warnings": warns}


def do_media(story: Story, log: Logger) -> dict:
    try:
        return media.run_media(story, lambda m: log(m, story.name))
    except Exception as e:  # noqa: BLE001  - a reel can still be made from text cards
        log(f"media: agent failed ({e}); continuing with whatever was collected", story.name)
        items = media.media_index(story)
        return {"items": len(items), "error": str(e)[:200]}


def run_editor(story: Story, log: Logger) -> dict | None:
    """The news-editor agent fact-checks script.json against the dossier and scores it; returns edit.json."""
    s = load_settings()
    out = story.p("edit.json")
    out.unlink(missing_ok=True)
    prompt = (skill_text("reel-editor") + "\n\n---\nYour working folder is this story's folder. Read script.json, "
              "then run `nr dossier`. Write edit.json.")
    run_agent(prompt, cwd=story.dir, log=story.p("logs", "editor.log"), allow=agent_allow(out),
              timeout_min=float(s.get("agents.timeout_min.editor", 6)), env={"NEWSREELS_STORY": story.dir},
              name="editor")
    v = read_json(out, None)
    if not isinstance(v, dict):
        log("editor: no verdict written", story.name)
        return None
    scores = v.get("scores") or {}
    bad_claims = _bad_claims(v)
    v["ok"] = bool(v.get("ok")) and not bad_claims and all(int(x) >= 4 for x in scores.values()
                                                            if isinstance(x, (int, float)))
    log(f"editor: {'ok' if v['ok'] else 'needs fixes'} {scores} ({len(bad_claims)} claim issue(s))", story.name)
    return v


EDITOR_GATES = ("stake", "hook", "ending")  # each must score 4+ (see the reel-editor skill)


def _bad_claims(v: dict) -> list:
    return [c for c in v.get("claims") or [] if isinstance(c, dict)
            and str(c.get("verdict", "")).upper() != "SUPPORTED"]


def _verdict_rank(v: dict) -> tuple:
    """Orders editor verdicts, higher is better: gates passed (clean claims, stake, hook, ending), then fewer
    claim issues, then the score total."""
    scores = {k: x for k, x in (v.get("scores") or {}).items() if isinstance(x, (int, float))}
    bad = len(_bad_claims(v))
    gates = (bad == 0) + sum(scores.get(k, 0) >= 4 for k in EDITOR_GATES)
    return gates, -bad, sum(scores.values())


def _editor_message(v: dict) -> str:
    lines = ["A senior news editor reviewed your script. Apply these fixes in script.json (only dossier facts; "
             "keep the length about the same), then run `nr check-script` until ok:"]
    for c in _bad_claims(v):
        lines.append(f"- segment {c.get('segment')}: {c.get('verdict')}: '{c.get('claim')}': {c.get('why')}")
    for f in v.get("fixes") or []:
        lines.append(f"- segment {f.get('segment')}: {f.get('problem')} -> {f.get('suggestion')}")
    low = {k: x for k, x in (v.get("scores") or {}).items() if isinstance(x, (int, float)) and x < 4}
    if low:
        lines.append(f"- weak scores to lift: {low}")
    heard = v.get("listener") if isinstance(v.get("listener"), dict) else {}
    if heard.get("lost") or heard.get("swipe") or not str(heard.get("why_me", "x")).strip():
        lines.append(f"- a first-time listener heard: why it matters to me: '{heard.get('why_me') or 'nothing'}'; "
                     f"lost at: {heard.get('lost') or 'nothing'}; would swipe at segment {heard.get('swipe') or '-'}")
    if v.get("better_hook"):
        lines.append(f"- a stronger hook to consider: {v['better_hook']}")
    return "\n".join(lines)


def _restore_script(story: Story, data: bytes, ids: dict, bf: dict, lo_s: float, hi_s: float):
    """Writes an earlier script version back to script.json and re-checks it (mechanical check and spoken length).
    Returns (errors, warnings, script, seconds)."""
    story.p("script.json").write_bytes(data)
    errs, warns, sc = check_script(story, ids, bf)
    dur = None
    if not errs:
        dur = voice.measure(sc, story.p("audio", "cache"), story_theme(story.spec))
        if not lo_s <= dur <= hi_s:
            errs = [f"the narration takes {dur:.1f}s when spoken; it must be {lo_s:.0f}-{hi_s:.0f}s"]
    return errs, warns, sc, dur


def do_script(story: Story, log: Logger) -> dict:
    s = load_settings()
    items = media.media_index(story)
    ids = {m["id"]: m for m in items}
    prompt = (skill_text("reel-scriptwriter") + "\n\n---\nYour working folder is this story's folder. "
              "Start with `nr dossier` (read `brief` first) and `nr media`.")
    feedback = story.p("render", "review_feedback.txt")
    if feedback.exists():
        prompt += ("\n\nA previous version of this reel was reviewed. Fix these problems in the new script "
                   "(e.g. pick media that shows what the narration says):\n" + feedback.read_text(encoding="utf-8"))
    env = {"NEWSREELS_STORY": story.dir}
    allow = agent_allow(story.p("script.json"))
    t = float(s.get("agents.timeout_min.script", 10))
    story.p("script.json").unlink(missing_ok=True)
    res = run_agent(prompt, cwd=story.dir, log=story.p("logs", "script.log"), allow=allow, timeout_min=t, env=env,
                    name="script")
    lo_s, hi_s = float(s.get("script.min_voice_s", 17)), float(s.get("script.max_voice_s", 28.5))
    from .brief import brief as _brief
    bf = _brief(story)
    attempts, dur, editor_rounds, verdict = 0, None, 0, None
    prev = None  # script.json and its verdict before the latest editor-requested rewrite, until that is reviewed
    kept = "final"
    while True:
        attempts += 1
        # the scriptwriter may add footage itself with the `nr` media tools: check against the current index
        ids = {m["id"]: m for m in media.media_index(story)} or ids
        errs, warns, sc = check_script(story, ids, bf)
        if not errs:
            # the gate passed; now check the real spoken length
            dur = voice.measure(sc, story.p("audio", "cache"), story_theme(story.spec))
            n = sum(len(g["text"].split()) for g in sc["segments"])
            wps = n / max(dur, 1)
            if dur > hi_s:
                errs = [f"the narration takes {dur:.1f}s when spoken; it must be under {hi_s:.0f}s. Cut it to about "
                        f"{int(hi_s * 0.95 * wps)} words (now {n}): drop the weakest beat or shorten sentences; "
                        "numbers take long to say"]
            elif dur < lo_s:
                errs = [f"the narration takes only {dur:.1f}s; it must be {lo_s:.0f}-{hi_s:.0f}s. Add your best "
                        f"unused fact to reach about {int((lo_s + 2.5) * wps)} words (now {n})"]
        if not errs and s.get("script.editor", True) and editor_rounds < int(s.get("script.editor_rounds", 2)):
            editor_rounds += 1
            verdict = run_editor(story, log)
            prev = None
            if verdict and not verdict["ok"]:
                prev = {"script": story.p("script.json").read_bytes(), "verdict": verdict}
                attempts = 0
                res = run_agent(_editor_message(verdict), cwd=story.dir, log=story.p("logs", "script.log"),
                                allow=allow, timeout_min=t, env=env, resume=res.session_id,
                                name=f"script-edit-{editor_rounds}")
                continue
        if not errs or attempts >= int(s.get("script.max_attempts", 3)) + 1:
            break
        log(f"script: {len(errs)} problem(s), sending them back", story.name)
        res = run_agent("The script check failed. Fix these problems in script.json and run `nr check-script` "
                        "until ok:\n- " + "\n- ".join(errs), cwd=story.dir, log=story.p("logs", "script.log"),
                        allow=allow, timeout_min=t, env=env, resume=res.session_id, name=f"script-fix-{attempts}")
    if errs:
        # picture rules make the scriptwriter try again, but never drop a story: once the rounds are used up
        # they become warnings and the director (video stage) gets another go at the picture
        e2, w2, sc2 = check_script(story, ids, bf, picture_blocking=False)
        if not e2 and sc2 is not None:
            log(f"script: picture rules still unmet after the fix rounds, kept as warnings: {'; '.join(errs[:2])}",
                story.name)
            errs, warns, sc = [], w2, sc2
            dur = voice.measure(sc, story.p("audio", "cache"), story_theme(story.spec))
            if not lo_s <= dur <= hi_s:
                errs = [f"the narration takes {dur:.1f}s when spoken; it must be {lo_s:.0f}-{hi_s:.0f}s"]
    if prev is not None:
        # the last editor-requested rewrite has not been reviewed yet: one final review (no further rewrite), and
        # if it is worse than the version before that rewrite, go back to that version. Never loop, never drop.
        final = story.p("script.json").read_bytes() if story.p("script.json").exists() else None

        def put_back_final():
            if final is None:
                story.p("script.json").unlink(missing_ok=True)
            else:
                story.p("script.json").write_bytes(final)

        if errs:
            e2, w2, sc2, d2 = _restore_script(story, prev["script"], ids, bf, lo_s, hi_s)
            if not e2:
                log(f"script: the last editor rewrite never passed the check ({errs[0][:100]}); "
                    "kept the previous version", story.name)
                story.p("script.rejected.json").write_bytes(final or b"")
                errs, warns, sc, dur, verdict, kept = [], w2, sc2, d2, prev["verdict"], "previous"
                write_json(story.p("edit.json"), verdict)
            else:
                put_back_final()
        else:
            editor_rounds += 1
            v = run_editor(story, log)
            verdict = v or {"ok": False, "scores": None}
            if v is not None and not v["ok"] and _verdict_rank(v) < _verdict_rank(prev["verdict"]):
                e2, w2, sc2, d2 = _restore_script(story, prev["script"], ids, bf, lo_s, hi_s)
                if e2:
                    put_back_final()
                    log(f"script: final edit scored worse, but the previous version fails now ({e2[0][:100]}); "
                        "kept the final version", story.name)
                else:
                    story.p("script.rejected.json").write_bytes(final or b"")
                    write_json(story.p("edit.rejected.json"), v)
                    warns, sc, dur, verdict, kept = w2, sc2, d2, prev["verdict"], "previous"
                    write_json(story.p("edit.json"), verdict)
            log(f"script: kept the {kept} version after the final editor review "
                f"({'ok' if verdict['ok'] else 'not ok'}, scores {verdict.get('scores')})", story.name)
    if errs:
        raise StageFailed("script not valid: " + "; ".join(errs[:4]))
    spoken = " ".join(g["text"] for g in sc["segments"])
    out = {"words": len(spoken.split()), "segments": len(sc["segments"]), "spoken_s": round(dur, 1),
           "fix_rounds": attempts - 1, "close": bf.get("close_type"), "warnings": warns}
    if verdict:
        out.update(editor_ok=verdict["ok"], editor_rounds=editor_rounds, editor_scores=verdict.get("scores"),
                   kept=kept)
    return out


def do_render(story: Story, log: Logger, engine: str | None = None) -> dict:
    return render.render(story, engine, log=lambda m: log(m, story.name))


def do_qc(story: Story, log: Logger, review: bool) -> dict:
    r = story.stage("render").get("result") or {}
    reel = story.p(r.get("file", "render/reel.mp4"))
    res = qc.run_qc(story, reel)
    if review and load_settings().get("render.review_agent", True):
        try:
            res["review"] = qc.review(story, reel)
        except Exception as e:  # noqa: BLE001
            res["review"] = {"ok": None, "issues": [f"review failed: {e}"]}
        write_json(story.p("render", f"{reel.stem}.qc.json"), res)
    return {"ok": res["ok"], "duration": res["duration"], "issues": res["issues"],
            "review_ok": (res.get("review") or {}).get("ok")}


def process_story(story: Story, log: Logger, sems: dict, start: str = "research", only: str | None = None,
                  force: bool = False, engine: str | None = None, review: bool = True) -> None:
    s = load_settings()
    remotion_src = ROOT / "remotion" / "src"
    plan = {
        "research": (lambda: do_research(story, log), [story.p("story.json")], [story.p("dossier.json")], ""),
        "media": (lambda: do_media(story, log), [story.p("dossier.json")], [story.p("media_index.json")], ""),
        "script": (lambda: do_script(story, log), [story.p("dossier.json"), story.p("media_index.json"),
                                                   story.p("render", "review_feedback.txt"),
                                                   ROOT / ".github" / "skills" / "reel-scriptwriter",
                                                   ROOT / ".github" / "skills" / "reel-editor"],
                   [story.p("script.json")], str(s.get("script"))),  # new writing rules mean a new script
        "voice": (lambda: voice.make_voice(story), [story.p("script.json")], [story.p("audio", "words.json")],
                  str(s.get("voice")) + story_theme(story.spec)),
        # the picture is planned after the voice: cuts land on spoken words; text cards only when opted in
        "video": (lambda: video.make_video(story, log),
                  [story.p("script.json"), story.p("audio", "words.json"), story.p("media_index.json"),
                   story.p("dossier.json"), ROOT / ".github" / "skills" / "reel-director"],
                  [], str(s.get("video")) + str(video.cards_enabled(story))),
        "timeline": (lambda: _timeline_summary(timeline.build_timeline(story)),
                     [story.p("script.json"), story.p("audio", "words.json"), story.p("media_index.json"),
                      story.p("video.json"), ROOT / "newsreels" / "timeline.py", ROOT / "newsreels" / "video.py"],
                     [story.p("timeline.json")],
                     str(s.get("brand")) + str(s.get("render")) + str(s.get("audio")) + story_theme(story.spec)
                     + str(video.cards_enabled(story))),
        "render": (lambda: do_render(story, log, engine), [story.p("timeline.json"), remotion_src,
                                                           ROOT / "newsreels" / "render.py"], [], str(engine)),
        "qc": (lambda: do_qc(story, log, review), [story.p("render")], [], str(review)),
    }
    stages = STORY_STAGES[STORY_STAGES.index(start):]
    if only:
        stages = [only]
    for name in stages:
        fn, inputs, outputs, extra = plan[name]
        sem = sems.get(name)
        if sem:
            with sem:
                run_stage(story, name, fn, inputs, outputs, log, force=force or bool(only), extra=extra)
        else:
            run_stage(story, name, fn, inputs, outputs, log, force=force or bool(only), extra=extra)
        if name in ("render",):
            story.set_stage("qc", status="pending")  # new render always needs a fresh check
    story.set_status("done")
    if "qc" in stages and not only:
        _maybe_revise(story, log, sems, engine, review)
    if "qc" in stages:
        dest = export_story(story)
        if dest:
            log(f"exported -> {dest}", story.name)


def viewer_caption(caption: str, hashtags: list[str]) -> str:
    """The post caption: the script's caption without any 'Sources:' part, then the hashtags."""
    import re as _re
    text = _re.sub(r"\s*\bsources?\s*:.*$", "", caption or "", flags=_re.I | _re.S)  # "Sources: ..." to the end
    return (text.strip() + "\n\n" + " ".join(hashtags or [])).strip()


def export_story(story: Story) -> Path | None:
    """Copy a finished reel to exports/<theme>/<date>_<story>/ (reel, cover, caption, credits, srt, qc)."""
    import shutil as _sh
    s = load_settings()
    reel = story.p("render", "reel.mp4")
    if not reel.exists():
        return None
    run = read_json(story.run_dir / "run.json", {}) or {}
    date = str(run.get("created", ""))[:10] or datetime.now().strftime("%Y-%m-%d")
    folder = f"{date}_{story.name.split('_', 1)[-1]}"
    # a reel voiced by the fallback engine (e.g. Sarvam out of credits) is not ready to post
    fallback = bool((read_json(story.p("audio", "words.json"), {}) or {}).get("fallback_from"))
    root = s.path("exports") / ("_needs_revoice" if fallback else "")
    dest = root / story_theme(story.spec) / folder
    for old in s.path("exports").glob(f"**/{folder}"):
        if old.resolve() != dest.resolve():  # one copy per story: drop copies under another theme or status
            _sh.rmtree(old, ignore_errors=True)
    dest.mkdir(parents=True, exist_ok=True)
    for src, name in ((reel, "reel.mp4"), (story.p("render", "cover.jpg"), "cover.jpg"),
                      (story.p("render", "credits.txt"), "credits.txt"), (story.p("render", "captions.srt"), "captions.srt"),
                      (story.p("render", "reel.qc.json"), "qc.json")):
        if src.exists():
            _sh.copy2(src, dest / name)
    sc = read_json(story.p("script.json"), {}) or {}
    (dest / "caption.txt").write_text(viewer_caption(sc.get("caption", ""), sc.get("hashtags", [])),
                                      encoding="utf-8")
    return dest


def _maybe_revise(story: Story, log: Logger, sems: dict, engine: str | None, review: bool) -> None:
    """When the reviewer agent fails the reel, send its issues back to the scriptwriter once."""
    s = load_settings()
    q = story.stage("qc").get("result") or {}
    st = story.state()
    rev = int(st.get("revisions", 0))
    if q.get("review_ok") is not False or rev >= int(s.get("render.max_revisions", 1)):
        return
    verdict = read_json(story.p("render", "review.json"), {}) or {}
    notes = [f"- {x}" for x in verdict.get("issues", [])] + [f"- suggestion: {x}" for x in verdict.get("suggestions", [])]
    story.p("render", "review_feedback.txt").write_text("\n".join(notes), encoding="utf-8")
    reel = story.p("render", "reel.mp4")
    if reel.exists():
        reel.replace(story.p("render", f"reel.rev{rev}.mp4"))
    st["revisions"] = rev + 1
    write_json(story.p("state.json"), st)
    log(f"review failed ({len(notes)} notes); revising script, voice and render once", story.name)
    process_story(story, log, sems, start="script", engine=engine, review=review)


def _timeline_summary(tl: dict) -> dict:
    lens = [sh["end"] - sh["start"] for sh in tl["shots"][:-1]] or [0]
    return {"segments": len(tl["segments"]), "shots": len(tl["shots"]), "longest_shot_s": round(max(lens), 2),
            "stats": sum(1 for g in tl["segments"] if g.get("stat")), "cards": len(tl.get("visuals") or []),
            "badge": tl.get("badge") or None,
            "music": (tl.get("music") or {}).get("label"), "warnings": tl.get("warnings") or []}


def make_sems() -> dict:
    s = load_settings()
    c = s.get("concurrency", {}) or {}
    return {k: threading.Semaphore(int(v)) for k, v in c.items()}


# ------------------------------------------------------------------ whole run
def run_area(run_dir: Path, log: Logger, engine: str | None = None, review: bool = True,
             force_scout: bool = False) -> list[Story]:
    stories = scout(run_dir, log, force=force_scout)
    need = int(read_json(run_dir / "run.json")["stories_wanted"])
    queue = deque(st for st in stories if st.status not in ("dropped", "failed"))
    done_already = [st for st in queue if st.status == "done"]
    for st in done_already:
        queue.remove(st)
    lock = threading.Lock()
    sems = make_sems()
    finished: list[Story] = list(done_already)

    def worker(slot: int):
        """Each worker delivers one reel: it takes the next story, and only on failure moves on to a reserve."""
        while True:
            with lock:
                if len(finished) >= need or not queue:
                    return
                st = queue.popleft()
            try:
                process_story(st, log, sems, engine=engine, review=review)
                with lock:
                    finished.append(st)
                return
            except Exception as e:  # noqa: BLE001
                st.set_status("dropped", f"{type(e).__name__}: {e}")
                log(f"dropped: {e}. Taking the next reserve story.", st.name)

    slots = max(0, need - len(finished))
    if slots:
        with ThreadPoolExecutor(max_workers=slots) as ex:
            list(ex.map(worker, range(slots)))
    write_report(run_dir)
    return finished


def write_report(run_dir: Path) -> Path:
    run = read_json(run_dir / "run.json", {})
    lines = [f"# News reels: {run.get('area')}", "", f"Run folder: `{run_dir}`", ""]
    for st in _story_dirs(run_dir):
        state = st.state()
        if state.get("status") == "reserve" and not state.get("stages"):
            continue
        sc = read_json(st.p("script.json"), {}) or {}
        stages = state.get("stages", {})
        rr = stages.get("render", {}).get("result") or {}
        q = stages.get("qc", {}).get("result") or {}
        lines += [f"## {st.spec.get('rank')}. {st.spec.get('title')}  —  {state.get('status')}",
                  f"- theme: {story_theme(st.spec)}; voice: {(stages.get('voice', {}).get('result') or {}).get('voice', '-')}",
                  "- stages: " + ", ".join(f"{k}={v.get('status')}" for k, v in stages.items())]
        if state.get("reason"):
            lines.append(f"- reason: {state['reason']}")
        if rr.get("file"):
            lines.append(f"- reel: `{st.p(rr['file'])}` ({rr.get('engine')})")
        if q:
            lines.append(f"- QC: ok={q.get('ok')} duration={q.get('duration')}s issues={q.get('issues')} "
                         f"review_ok={q.get('review_ok')}")
        r = stages.get("research", {}).get("result") or {}
        if r:
            lines.append(f"- sources: {r.get('sources')} from {', '.join(r.get('outlets', []))}; "
                         f"facts {r.get('facts')} ({r.get('confirmed')} confirmed)")
        if sc.get("segments"):
            lines.append("- script: " + " ".join(g["text"] for g in sc["segments"]))
        if sc.get("caption"):
            lines.append(f"- caption: {sc['caption']} {' '.join(sc.get('hashtags', []))}")
        lines.append("")
    p = run_dir / "report.md"
    p.write_text("\n".join(lines), encoding="utf-8")
    return p
