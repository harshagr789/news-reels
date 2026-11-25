"""python -m newsreels <command>

  run "<area>" [--stories 3] [--since 2d] [--engine remotion|ffmpeg] [--no-review]
  resume <run folder>                  continue an unfinished run (finished stages are skipped)
  scout "<area>" [--since 2d]          only pick stories (writes a run folder)
  story <story folder> [--from STAGE | --only STAGE] [--force] [--engine ...]
  cards <story folder> [--off]         add (or remove) animated text cards on this reel and re-render it
  render <story folder> --engine both  render with Remotion AND ffmpeg to compare
  status [<run folder>]
  doctor                               check the tools this pipeline needs
  voices [--speakers a,b] [--text ...] render Sarvam voice samples to pick a speaker
  clip make <url|file> | redo | scan | auto   clip reels: a real video moment + headline + subtitles (newsreels/clips.py)
Stages: research, media, script, voice, video, timeline, render, qc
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
        return (d if d.is_absolute() or d.exists() else s.runs_dir / p).resolve()  # stories need absolute paths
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


def cmd_cards(a):
    """Text cards are opt-in per story: switch them on/off, then re-plan the picture and re-render."""
    from .video import set_cards
    st = Story(Path(a.story).resolve())
    set_cards(st, not a.off)
    log = Logger(st.run_dir)
    log(f"text cards {'off' if a.off else 'on'}", st.name)
    process_story(st, log, make_sems(), start="video", engine=a.engine, review=not a.no_review)
    write_report(st.run_dir)


def cmd_render(a):
    st = Story(Path(a.story).resolve())
    log = Logger(st.run_dir)
    from . import qc, render
    engines = ["remotion", "ffmpeg"] if a.engine == "both" else [a.engine]
    for eng in engines:
        out = render.render_remotion(st) if eng == "remotion" else render.render_ffmpeg(st)
        render.master_audio(out, log=lambda m: log(m, st.name))
        res = qc.run_qc(st, out)
        log(f"{eng}: {out} ok={res['ok']} issues={res['issues']}", st.name)


def cmd_status(a):
    run_dir = _run_dir(a.run)
    write_report(run_dir)
    print((run_dir / "report.md").read_text(encoding="utf-8"))


def cmd_export(a):
    from .pipeline import export_story
    from .state import Story as _S
    for r in a.runs:
        run_dir = _run_dir(r)
        for d in sorted((run_dir / "stories").iterdir()):
            st = _S(d)
            if st.status == "done":
                print(export_story(st))


def cmd_voices(a):
    """Render a short sample per Sarvam speaker so you can pick one by ear."""
    from . import voice
    out = Path(a.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    cfg = voice.sarvam_config()
    key = voice._sarvam_key()
    if not key:
        raise SystemExit("SARVAM_API_KEY is not set: setx SARVAM_API_KEY \"<key>\"")
    for sp in [x.strip() for x in a.speakers.split(",") if x.strip()]:
        try:
            wav = voice._sarvam_request(a.text, {**cfg, "speaker": sp, **({"model": a.model} if a.model else {})}, key)
            p = out / f"{sp}.wav"
            p.write_bytes(wav)
            print(f"OK  {sp:<28} {voice.ffprobe_duration(p):5.1f}s  {p}")
        except Exception as e:  # noqa: BLE001
            print(f"ERR {sp:<28} {e}")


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
    if s.get("voice.provider") == "sarvam":
        from . import voice
        line("SARVAM_API_KEY", bool(voice._sarvam_key()), "setx SARVAM_API_KEY \"<key>\" (value not shown)")
        try:
            import vosk  # noqa: F401
            line("vosk (word timing)", voice.vosk_model_path() is not None, "pip install vosk")
        except ImportError:
            line("vosk (word timing)", False, "pip install vosk")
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
    p = sp.add_parser("cards", help="add animated text cards (lists, timelines, prices) to one story's reel")
    p.add_argument("story")
    p.add_argument("--off", action="store_true", help="remove them again")
    p.add_argument("--engine", choices=["remotion", "ffmpeg"])
    p.add_argument("--no-review", action="store_true")
    p.set_defaults(fn=cmd_cards)
    p = sp.add_parser("render")
    p.add_argument("story")
    p.add_argument("--engine", choices=["remotion", "ffmpeg", "both"], default="both")
    p.set_defaults(fn=cmd_render)
    p = sp.add_parser("status")
    p.add_argument("run", nargs="?")
    p.set_defaults(fn=cmd_status)
    sp.add_parser("doctor").set_defaults(fn=cmd_doctor)
    p = sp.add_parser("export", help="copy finished reels to exports/<theme>/<date>_<story>/")
    p.add_argument("runs", nargs="+")
    p.set_defaults(fn=cmd_export)
    p = sp.add_parser("voices", help="render Sarvam voice samples to compare speakers")
    p.add_argument("--speakers", default="shubh_en_narration,simran_en_narration,ritu_en_reels,sarang_en_narration,"
                                         "girish_en_documentary,varun_en_ads")
    p.add_argument("--model")
    p.add_argument("--text", default="India's retail inflation just crossed six percent. Here's what that means "
                                     "for your home loan, and what the RBI could do next.")
    p.add_argument("--out", default="runs/_voices")
    p.set_defaults(fn=cmd_voices)
    from .clips import add_cli as add_clip_cli
    add_clip_cli(sp)
    from .bench import add_cli as add_bench_cli
    add_bench_cli(sp)
    a = ap.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    main()
