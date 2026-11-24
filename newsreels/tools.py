"""`nr` - the tools research/script agents may run. Every command prints JSON.

  nr search "<query>" [--since 2d] [--n 25] [--engine gdelt,feeds,bing]
  nr fetch <url> [<url> ...]          download full articles into this story
  nr sources                           fetched articles: id, status, outlet, words
  nr read <id> [--from 0] [--chars 12000]
  nr check-stories                     (scout) validate _scout/stories.json
  nr check-dossier                     (researcher) validate dossier.json
  nr dossier                           (scriptwriter) facts and sources to write from
  nr media                             (scriptwriter) photos and clips available, with ids
  nr check-script                      (scriptwriter) validate script.json
  nr narration                         (director) the voiced script with word timings
  nr check-video                       (director) validate video.json
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from . import articles, search
from .config import load_settings
from .media import media_index
from .state import Story, run_from_env_or_cwd, story_from_env_or_cwd
from .util import emit, read_json, utf8_console, write_json
from .validate import check_dossier, check_script, check_stories


def _run_dir() -> Path:
    if os.environ.get("NEWSREELS_STORY"):
        return Story(Path(os.environ["NEWSREELS_STORY"])).run_dir
    return run_from_env_or_cwd()


def cmd_search(a):
    engines = tuple(x.strip() for x in a.engine.split(",") if x.strip()) if a.engine else None
    profile = None
    if os.environ.get("NEWSREELS_STORY"):
        profile = Path(os.environ["NEWSREELS_STORY"]) / "_chrome_profile_search"
    res = search.search(_run_dir(), a.query, a.since, a.n, engines, profile)
    emit(res)


def cmd_fetch(a):
    st = story_from_env_or_cwd()
    rows = articles.fetch(st, a.urls, browser=not a.no_browser)
    ok = sum(r["status"] == "ok" for r in rows)
    emit({"fetched": rows, "ok": ok, "hint": "read ok articles with `nr read <id>`; replace failed/thin ones "
          "with another outlet's article on the same story"})


def cmd_sources(a):
    emit(articles.sources(story_from_env_or_cwd()))


def cmd_read(a):
    emit(articles.read(story_from_env_or_cwd(), a.id, a.start, a.chars))


def cmd_check_stories(a):
    s = load_settings()
    need = int(os.environ.get("NEWSREELS_NEED", s.get("stories", 3)))
    errs, warns, _ = check_stories(_run_dir(), need)
    emit({"ok": not errs, "errors": errs, "warnings": warns})
    sys.exit(0 if not errs else 1)


def cmd_check_dossier(a):
    st = story_from_env_or_cwd()
    errs, warns, d = check_dossier(st)
    if not errs and d is not None:
        write_json(st.p("dossier.json"), d)
    emit({"ok": not errs, "errors": errs, "warnings": warns,
          "facts": {k: sum(f.get("status") == k for f in (d or {}).get("facts", []))
                    for k in ("confirmed", "single", "disputed")}})
    sys.exit(0 if not errs else 1)


def cmd_dossier(a):
    from .brief import brief
    st = story_from_env_or_cwd()
    d = read_json(st.p("dossier.json"), {}) or {}
    out = {k: d.get(k) for k in ("headline", "summary", "what_happened", "why_it_matters", "whats_next", "facts",
                                 "quotes", "timeline", "sources", "notes", "event_date", "india_angle", "best_detail",
                                 "balance_fact", "explainers", "sensitivity") if d.get(k)}
    out["brief"] = brief(st)
    emit(out)


def cmd_media(a):
    items = media_index(story_from_env_or_cwd())
    out = []
    for m in items:
        if m.get("blocked"):
            continue  # watermarked stock previews are never offered
        row = {k: m.get(k) for k in ("id", "kind", "shot", "why", "credit", "rights", "duration") if m.get(k) is not None}
        row["faces"] = len(m.get("faces") or [])
        if m.get("graphic"):
            row["graphic"] = True  # screenshot / chart / web page: never the hook's first shot
        out.append(row)
    emit({"media": out,
          "note": "use these ids in script.json 'media' (a list of 1-3 per segment, in order); 'card' = text "
                  "card. Items with graphic=true are screenshots/charts: not for the hook."})


def cmd_check_script(a):
    st = story_from_env_or_cwd()
    items = read_json(st.p("media_index.json"), None) or media_index(st)
    errs, warns, _ = check_script(st, {m["id"]: m for m in items})
    emit({"ok": not errs, "errors": errs, "warnings": warns})
    sys.exit(0 if not errs else 1)


def cmd_narration(a):
    from .video import narration
    emit(narration(story_from_env_or_cwd()))


def cmd_check_video(a):
    from .video import check_video
    st = story_from_env_or_cwd()
    items = read_json(st.p("media_index.json"), None) or media_index(st)
    errs, warns, _ = check_video(st, {m["id"]: m for m in items})
    emit({"ok": not errs, "errors": errs, "warnings": warns})
    sys.exit(0 if not errs else 1)


def main(argv=None):
    utf8_console()
    ap = argparse.ArgumentParser(prog="nr", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("search")
    p.add_argument("query")
    p.add_argument("--since")
    p.add_argument("--n", type=int)
    p.add_argument("--engine", help="comma list of bing,gdelt,feeds (default: settings search.engines)")
    p.set_defaults(fn=cmd_search)
    p = sp.add_parser("fetch")
    p.add_argument("urls", nargs="+")
    p.add_argument("--no-browser", action="store_true")
    p.set_defaults(fn=cmd_fetch)
    sp.add_parser("sources").set_defaults(fn=cmd_sources)
    p = sp.add_parser("read")
    p.add_argument("id")
    p.add_argument("--from", dest="start", type=int, default=0)
    p.add_argument("--chars", type=int, default=12000)
    p.set_defaults(fn=cmd_read)
    sp.add_parser("check-stories").set_defaults(fn=cmd_check_stories)
    sp.add_parser("check-dossier").set_defaults(fn=cmd_check_dossier)
    sp.add_parser("dossier").set_defaults(fn=cmd_dossier)
    sp.add_parser("media").set_defaults(fn=cmd_media)
    sp.add_parser("check-script").set_defaults(fn=cmd_check_script)
    sp.add_parser("narration").set_defaults(fn=cmd_narration)
    sp.add_parser("check-video").set_defaults(fn=cmd_check_video)
    a = ap.parse_args(argv)
    try:
        a.fn(a)
    except SystemExit:
        raise
    except Exception as e:  # noqa: BLE001
        emit({"error": f"{type(e).__name__}: {e}"})
        sys.exit(1)


if __name__ == "__main__":
    main()
