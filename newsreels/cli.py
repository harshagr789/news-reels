"""python -m newsreels <command>

  run "<area>" [--stories 3] [--since 2d] [--engine remotion|ffmpeg] [--no-review]
  resume <run folder>                  continue an unfinished run (finished stages are skipped)
  scout "<area>" [--since 2d]          only pick stories (writes a run folder)
  story <story folder> [--from STAGE | --only STAGE] [--force] [--engine ...]
  render <story folder> --engine both  render with Remotion AND ffmpeg to compare
  status [<run folder>]
  doctor                               check the tools this pipeline needs
Stages: research, media, script, voice, timeline, render, qc
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

from .config import ROOT, load_settings
from .pipeline import (STORY_STAGES, Logger, make_sems, new_run, process_story, run_area, scout, write_report)
from .state import Story
from .util import utf8_console


def _run_dir(p: str | None) -> Path:
    s = load_settings()
    if p:
        d = Path(p)
        return d if d.is_absolute() or d.exists() else s.runs_dir / p
    runs = sorted(x for x in s.runs_dir.iterdir() if (x / "run.json").exists())
    if not runs:
        raise SystemExit("no runs yet")
    return runs[-1]


def cmd_run(a):
    s = load_settings()
    run_dir = new_run(a.area, a.since or s.get("search.since", "2d"), a.stories or int(s.get("stories", 3)), a.name)
    log = Logger(run_dir)
    log(f"run folder: {run_dir}")
    done = run_area(run_dir, log, engine=a.engine, review=not a.no_review)
    print(f"\n{len(done)} reel(s) ready. Report: {run_dir / 'report.md'}")


def cmd_resume(a):
    run_dir = _run_dir(a.run)
    log = Logger(run_dir)
    done = run_area(run_dir, log, engine=a.engine, review=not a.no_review)
    print(f"\n{len(done)} reel(s) ready. Report: {run_dir / 'report.md'}")


def cmd_scout(a):
    s = load_settings()
    run_dir = new_run(a.area, a.since or s.get("search.since", "2d"), a.stories or int(s.get("stories", 3)), a.name)
    stories = scout(run_dir, Logger(run_dir), force=True)
    for st in stories:
        print(f"{st.spec['rank']:>2}. [{st.status}] {st.spec['title']}  ->  {st.dir}")


def cmd_story(a):
    st = Story(Path(a.story).resolve())
    log = Logger(st.run_dir)
    process_story(st, log, make_sems(), start=a.start or "research", only=a.only, force=a.force, engine=a.engine,
                  review=not a.no_review)
    write_report(st.run_dir)


def cmd_render(a):
    st = Story(Path(a.story).resolve())
    log = Logger(st.run_dir)
    from . import qc, render
    engines = ["remotion", "ffmpeg"] if a.engine == "both" else [a.engine]
    for eng in engines:
        out = render.render_remotion(st) if eng == "remotion" else render.render_ffmpeg(st)
        res = qc.run_qc(st, out)
        log(f"{eng}: {out} ok={res['ok']} issues={res['issues']}", st.name)


def cmd_status(a):
    run_dir = _run_dir(a.run)
    write_report(run_dir)
    print((run_dir / "report.md").read_text(encoding="utf-8"))


def cmd_doctor(a):
    s = load_settings()
    ok = True

    def line(name, good, detail=""):
        nonlocal ok
        ok &= bool(good)
        print(f"{'OK ' if good else 'MISSING'} {name:<22} {detail}")
    line("copilot CLI", shutil.which(s.get("agents.cli", "copilot")), shutil.which("copilot") or "")
    line("node", shutil.which("node"))
    line("ffmpeg/ffprobe", shutil.which("ffmpeg") and shutil.which("ffprobe"))
    line("remotion installed", (ROOT / "remotion" / "node_modules" / "@remotion" / "cli").exists(),
         "cd remotion; npm install")
    line("news-pipeline", (s.path("news_pipeline") / "newspipe").exists(), str(s.path("news_pipeline")))
    line("news-media-agent", (s.path("news_media_agent") / "tools.py").exists(), str(s.path("news_media_agent")))
    p = subprocess.run([s.get("paths.media_python", "python"), "-c", "import yt_dlp, playwright, PIL"],
                       capture_output=True)
    line("media agent python", p.returncode == 0, "pip install -r news-media-agent/requirements.txt")
    try:
        import curl_cffi  # noqa: F401
        import edge_tts  # noqa: F401
        import trafilatura  # noqa: F401
        line("python deps", True)
    except ImportError as e:
        line("python deps", False, str(e))
    sys.exit(0 if ok else 1)


def main(argv=None):
    utf8_console()
    ap = argparse.ArgumentParser(prog="newsreels", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("run")
    p.add_argument("area")
    p.add_argument("--stories", type=int)
    p.add_argument("--since")
    p.add_argument("--name", help="run folder name")
    p.add_argument("--engine", choices=["remotion", "ffmpeg"])
    p.add_argument("--no-review", action="store_true")
    p.set_defaults(fn=cmd_run)
    p = sp.add_parser("resume")
    p.add_argument("run", nargs="?")
    p.add_argument("--engine", choices=["remotion", "ffmpeg"])
    p.add_argument("--no-review", action="store_true")
    p.set_defaults(fn=cmd_resume)
    p = sp.add_parser("scout")
    p.add_argument("area")
    p.add_argument("--stories", type=int)
    p.add_argument("--since")
    p.add_argument("--name")
    p.set_defaults(fn=cmd_scout)
    p = sp.add_parser("story")
    p.add_argument("story")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--from", dest="start", choices=STORY_STAGES)
    g.add_argument("--only", choices=STORY_STAGES)
    p.add_argument("--force", action="store_true")
    p.add_argument("--engine", choices=["remotion", "ffmpeg"])
    p.add_argument("--no-review", action="store_true")
    p.set_defaults(fn=cmd_story)
    p = sp.add_parser("render")
    p.add_argument("story")
    p.add_argument("--engine", choices=["remotion", "ffmpeg", "both"], default="both")
    p.set_defaults(fn=cmd_render)
    p = sp.add_parser("status")
    p.add_argument("run", nargs="?")
    p.set_defaults(fn=cmd_status)
    sp.add_parser("doctor").set_defaults(fn=cmd_doctor)
    a = ap.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    main()
