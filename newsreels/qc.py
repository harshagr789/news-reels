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
    if not (rd / "cover.jpg").exists() or (rd / "cover.jpg").stat().st_mtime < reel.stat().st_mtime - 600:
        cover(reel, rd / "cover.jpg")
    write_srt(tl, rd / "captions.srt")
    media = read_json(story.p("media_index.json"), []) or []
    used = {sh.get("src") for sh in shots}
    credits = []
    for m in media:
        if m["path"] in used and m.get("credit") and m["credit"] not in credits:
            credits.append(m["credit"])
    (rd / "credits.txt").write_text("Images/video: " + ", ".join(credits) + "\n" if credits else "", encoding="utf-8")
    review_rights = sorted({m["credit"] for m in media if m["rights"] not in ("official", "cc") and m["path"] in used})
    res = {"file": reel.name, "duration": round(dur, 2), "resolution": f"{v.get('width')}x{v.get('height')}",
           "black_s": black, "lufs": lufs, "shots": len(shots), "longest_shot_s": max(lens) if lens else None,
           "issues": issues, "ok": not issues, "warnings": warnings, "rights_to_review": review_rights,
           "music": (tl.get("music") or {}).get("label"), "voice": voice.get("voice"), "heard": voice.get("heard")}
    write_json(rd / f"{reel.stem}.qc.json", res)
    return res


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
    prompt = skill_text("reel-reviewer") + (
        f"\n\nFrames, one per second in order: render/{reel.stem}.1fps.jpg\nCover: render/cover.jpg\n"
        f"Script: script.json\nWhat the voice was heard saying, per segment (speech recognition): {heard}\n"
        f"Names that are pronounced correctly although recognition writes them differently: {ok_note}\n"
        "Write your verdict to render/review.json.")
    run_agent(prompt, cwd=story.dir, log=story.p("logs", "review.log"),
              allow=[f"write({out})"], timeout_min=float(s.get("agents.timeout_min.review", 6)), name="review")
    return read_json(out, {"ok": None, "issues": ["reviewer wrote no verdict"]})
