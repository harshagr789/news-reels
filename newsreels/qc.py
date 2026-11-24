"""Step 4d: automatic checks on the finished reel, plus cover, contact sheet and SRT."""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

from .agent import run_agent, skill_text
from .config import load_settings
from .state import Story
from .util import read_json, write_json


def probe(path: Path) -> dict:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                          "format=duration:stream=codec_type,width,height,r_frame_rate", "-of", "json", str(path)],
                         capture_output=True, text=True, check=True).stdout
    return json.loads(out)


def black_seconds(path: Path) -> float:
    p = subprocess.run(["ffmpeg", "-v", "info", "-i", str(path), "-vf", "blackdetect=d=0.3:pix_th=0.08", "-an",
                        "-f", "null", "-"], capture_output=True, text=True)
    return round(sum(float(x) for x in re.findall(r"black_duration:([\d.]+)", p.stderr)), 2)


def loudness(path: Path) -> float | None:
    p = subprocess.run(["ffmpeg", "-v", "info", "-i", str(path), "-vn", "-af", "ebur128", "-f", "null", "-"],
                       capture_output=True, text=True)
    m = re.findall(r"I:\s+(-?[\d.]+) LUFS", p.stderr)
    return float(m[-1]) if m else None


def contact_sheet(path: Path, out: Path, duration: float, n: int = 8, cols: int = 4) -> Path:
    rate = n / max(duration, 1)
    rows = -(-n // cols)
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(path), "-vf",
                    f"fps={rate:.4f},scale=270:-1,tile={cols}x{rows}:padding=6:color=white", "-frames:v", "1",
                    str(out)], check=True, capture_output=True)
    return out


def cover(path: Path, out: Path, at: float = 1.0) -> Path:
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{at}", "-i", str(path), "-frames:v", "1", "-q:v", "2",
                    str(out)], check=True, capture_output=True)
    return out


def write_srt(tl: dict, out: Path) -> Path:
    def ts(t):
        ms = int(round(t * 1000))
        h, ms = divmod(ms, 3600000)
        m, ms = divmod(ms, 60000)
        s, ms = divmod(ms, 1000)
        return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"
    lines = []
    for i, c in enumerate(tl["captions"], 1):
        lines += [str(i), f"{ts(c['start'])} --> {ts(c['end'])}", " ".join(w["text"] for w in c["words"]), ""]
    out.write_text("\n".join(lines), encoding="utf-8")
    return out


def run_qc(story: Story, reel: Path) -> dict:
    s = load_settings()
    tl = read_json(story.p("timeline.json"))
    info = probe(reel)
    dur = float(info["format"]["duration"])
    v = next((x for x in info["streams"] if x["codec_type"] == "video"), {})
    has_audio = any(x["codec_type"] == "audio" for x in info["streams"])
    rd = reel.parent
    issues = []
    lo, hi = float(s.get("render.min_duration_s", 18)), float(s.get("render.max_duration_s", 32))
    if not lo <= dur <= hi:
        issues.append(f"duration {dur:.1f}s outside {lo:.0f}-{hi:.0f}s")
    if (v.get("width"), v.get("height")) != (tl["width"], tl["height"]):
        issues.append(f"resolution {v.get('width')}x{v.get('height')}")
    if not has_audio:
        issues.append("no audio stream")
    black = black_seconds(reel)
    if black > 0.5:
        issues.append(f"{black}s of black frames")
    lufs = loudness(reel)
    if lufs is not None and abs(lufs - float(s.get("voice.loudness_lufs", -14))) > 3:
        issues.append(f"loudness {lufs} LUFS")
    shots = tl.get("shots") or []
    tail = tl["duration"] - tl.get("narrationEnd", tl["duration"])
    lens = [round((sh["end"] - sh["start"]) - (tail if i == len(shots) - 1 else 0), 2) for i, sh in enumerate(shots)]
    max_shot = float(s.get("render.qc_max_shot_s", 4.0))
    if lens and max(lens) > max_shot:
        issues.append(f"a shot lasts {max(lens):.1f}s (limit {max_shot:.0f}s)")
    if shots and shots[0].get("graphic"):
        issues.append("the hook opens on a screenshot/chart")
    voice = read_json(story.p("audio", "words.json"), {}) or {}
    warnings = list(tl.get("warnings") or [])
    if voice.get("possibly_mispronounced"):
        warnings.append("possibly mispronounced (add to config/pronunciations.yaml): "
                        + ", ".join(dict.fromkeys(voice["possibly_mispronounced"])))
    contact_sheet(reel, rd / f"{reel.stem}.contact.jpg", dur)
    contact_sheet(reel, rd / f"{reel.stem}.1fps.jpg", dur, n=max(1, int(dur)), cols=8)
    media = read_json(story.p("media_index.json"), []) or []
    info = {m["id"]: m for m in media if m.get("id")}
    if not (rd / "cover.jpg").exists() or (rd / "cover.jpg").stat().st_mtime < reel.stat().st_mtime - 600:
        cp = tl.get("cover") or {}
        sh = shots[cp["shot"]] if isinstance(cp.get("shot"), int) and cp["shot"] < len(shots) else None
        cover(reel, rd / "cover.jpg", at=round(sh["start"] + max(0.3, cp.get("at", 0)), 2) if sh else 1.0)
    write_srt(tl, rd / "captions.srt")
    picture = picture_gates(story, tl, info)
    issues += picture["errors"]
    warnings += picture["warnings"]
    used = {sh.get("src") for sh in shots}
    credits = []
    for m in media:
        if m["path"] in used and m.get("credit") and m["credit"] not in credits:
            credits.append(m["credit"])
    (rd / "credits.txt").write_text("Images/video: " + ", ".join(credits) + "\n" if credits else "", encoding="utf-8")
    rights = rights_items(media, used)
    res = {"file": reel.name, "duration": round(dur, 2), "resolution": f"{v.get('width')}x{v.get('height')}",
           "black_s": black, "lufs": lufs, "shots": len(shots), "longest_shot_s": max(lens) if lens else None,
           "issues": issues, "ok": not issues, "warnings": warnings,
           "rights_to_review": [r["line"] for r in rights], "rights_items": rights, "picture": picture["metrics"],
           "music": (tl.get("music") or {}).get("label"), "voice": voice.get("voice"), "heard": voice.get("heard")}
    write_json(rd / f"{reel.stem}.qc.json", res)
    return res


def rights_items(media: list[dict], used: set) -> list[dict]:
    """Every item on screen that is not the subject's own material (origin != official, or rights other than
    official/cc), with what a human needs to clear it: credit, origin, the source link (timestamped for clips)."""
    out, seen = [], set()
    for m in media:
        if m.get("path") not in used:
            continue
        org = m.get("origin") or ("official" if m.get("rights") in ("official", "cc") else "web")
        if org == "official" and m.get("rights") in ("official", "cc", None):
            continue
        key = (m.get("credit"), m.get("source_url"))
        if key in seen:
            continue
        seen.add(key)
        url = m.get("source_url") or ""
        span = f" {m['start']:.0f}-{m['end']:.0f}s" if m.get("kind") == "clip" and m.get("start") is not None \
            and m.get("end") is not None else ""
        out.append({"id": m.get("id"), "credit": m.get("credit") or "?", "origin": org, "rights": m.get("rights"),
                    "kind": m.get("kind"), "source_url": url,
                    "line": f"{m.get('credit') or '?'} [{org}, {m.get('kind')}{span}] {url}".strip()})
    return out


def picture_gates(story: Story, tl: dict, info: dict[str, dict]) -> dict:
    """The reel's picture against the gates (newsreels.gates): clear defects fail QC, everything else is a
    warning - a finished reel is not thrown away for something nobody can fix now."""
    from . import gates
    from .video import plan_context
    sc = read_json(story.p("script.json"), {}) or {}
    facts = [g.get("facts") or [] for g in sc.get("segments") or []]
    segs = [{**g, "facts": facts[i] if i < len(facts) else []} for i, g in enumerate(tl.get("segments") or [])]
    plan = gates.plan_from_timeline(tl)
    dur = float(tl.get("narrationEnd") or tl.get("duration") or 0)
    found = gates.evaluate(plan, info, segs, read_json(story.p("dossier.json"), {}) or {}, **plan_context(story),
                           dur=dur or None)
    framed, metrics = gates.framing(tl, info)
    errs, warns = gates.split(found + framed, qc=True)
    metrics.update(gates.composition(plan, info, dur or 1.0))
    return {"errors": errs, "warnings": [f"picture: {w}" for w in warns], "metrics": metrics}


def review(story: Story, reel: Path) -> dict:
    """An agent looks at 1 frame per second + the cover + what the voice actually said (advisory)."""
    s = load_settings()
    out = story.p("render", "review.json")
    out.unlink(missing_ok=True)
    voice = read_json(story.p("audio", "words.json"), {}) or {}
    heard = " | ".join(voice.get("heard") or []) or "(not available)"
    ok = load_settings().get("voice.heard_ok") or {}
    ok_note = ("; ".join(f"{k} (recognised as {', '.join(v)})" for k, v in ok.items())
               or "none")
    lo, hi = float(s.get("render.min_duration_s", 18)), float(s.get("render.max_duration_s", 32))
    dur = (read_json(story.p("render", f"{reel.stem}.qc.json"), {}) or {}).get("duration")
    prompt = skill_text("reel-reviewer") + (
        f"\n\nFrames, one per second in order: render/{reel.stem}.1fps.jpg\nCover: render/cover.jpg\n"
        f"Script: script.json\nWhat the voice was heard saying, per segment (speech recognition): {heard}\n"
        f"Names that are pronounced correctly although recognition writes them differently: {ok_note}\n"
        f"Length: {dur or '?'} s; the allowed range is {lo:.0f}-{hi:.0f} s"
        + (" (in range: don't report the length)" if dur and lo <= float(dur) <= hi else "") + ".\n"
        "Write your verdict to render/review.json.")
    run_agent(prompt, cwd=story.dir, log=story.p("logs", "review.log"),
              allow=[f"write({out})"], timeout_min=float(s.get("agents.timeout_min.review", 6)), name="review")
    verdict = read_json(out, {"ok": None, "issues": ["reviewer wrote no verdict"]})
    in_range = bool(dur) and lo <= float(dur) <= hi
    screened = screen_review(verdict, in_range)
    if screened is not verdict:
        write_json(out, screened)
    return screened


STOCK = re.compile(r"\b(getty|shutterstock|alamy|istock|adobe ?stock|dreamstime|123rf|depositphotos|vecteezy|"
                   r"freepik|bigstock)\b", re.I)
LOGO = re.compile(r"\b(watermark\w*|channel bugs?|bug|broadcaster|corner logo|channel (?:mark|branding)|"
                  r"logo (?:at|in) the (?:upper |top |lower |bottom )?(?:right|left|corner)|"
                  r"(?:upper|top|lower|bottom)[- ](?:right|left) (?:logo|corner)|licen[cs]ed|"
                  r"clean(?:er)? (?:footage|version|feed)|without (?:a |the )?(?:logo|watermark))\b", re.I)
COLLIDES = re.compile(r"\b(behind (?:the|our) (?:headline|caption|text)|compet\w+ with|fight\w* (?:the|our)|"
                      r"clash\w*|collid\w*|overlap\w*|obscur\w+ (?:the|our) (?:headline|caption|text)|"
                      r"cover(?:s|ing)? (?:the|our) (?:headline|caption|text)|move (?:the|our) (?:headline|caption|text)|"
                      r"anchor|studio|full-screen)\b", re.I)
LENGTH_WHAT = re.compile(r"\b(reel|video|narration|end card|runtime|run time|total length|overall)\b", re.I)
LENGTH_HOW = re.compile(r"\b(exceed\w*|longer than|beyond|too long|requested|shorten\w*|trim\w*|\d+\s*-\s*\d+ ?"
                        r"seconds|within \d+)\b", re.I)


def screen_review(verdict: dict, length_ok: bool) -> dict:
    """Drop reviewer notes the user's rules make moot, so they never trigger a rewrite: other outlets' logos and
    channel bugs (allowed; only a collision with our text, another outlet's full-screen package or a stock
    watermark counts) and the reel's length when QC found it in range. A failed verdict with nothing left
    passes."""
    def moot(t: str) -> bool:
        t = str(t)
        if LOGO.search(t) and not STOCK.search(t) and not COLLIDES.search(t):
            return True
        return length_ok and bool(LENGTH_WHAT.search(t) and LENGTH_HOW.search(t)) and \
            not re.search(r"\b(shot|picture|frame|image|face|text|headline|caption)s?\b", t, re.I)
    issues = verdict.get("issues") or []
    keep = [x for x in issues if not moot(x)]
    sugg = [x for x in verdict.get("suggestions") or [] if not moot(x)]
    if len(keep) == len(issues) and len(sugg) == len(verdict.get("suggestions") or []):
        return verdict
    out = {**verdict, "issues": keep, "suggestions": sugg,
           "ignored": [x for x in issues if moot(x)] + [x for x in verdict.get("suggestions") or [] if moot(x)]}
    if verdict.get("ok") is False and not keep and not verdict.get("mispronounced"):
        out["ok"] = True
        out["note"] = "passed: the only issues were allowed outlet logos or the reel's (in-range) length"
    return out
