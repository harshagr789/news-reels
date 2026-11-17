"""Step 4c: render timeline.json into a 1080x1920 reel. Remotion is the main engine; a pure-ffmpeg
renderer (same timeline, simpler look) is the fallback and the comparison baseline."""
from __future__ import annotations

import subprocess
from pathlib import Path

from .config import ROOT, load_settings
from .state import Story
from .util import read_json

REMOTION = ROOT / "remotion"


def render(story: Story, engine: str | None = None, log=print) -> dict:
    s = load_settings()
    engine = engine or s.get("render.engine", "remotion")
    order = [engine] + ([s.get("render.fallback")] if s.get("render.fallback") and s.get("render.fallback") != engine
                        else [])
    errors = []
    for eng in order:
        try:
            out = render_remotion(story) if eng == "remotion" else render_ffmpeg(story)
            return {"engine": eng, "file": str(out.relative_to(story.dir)), "errors": errors}
        except Exception as e:  # noqa: BLE001
            msg = str(e).strip().splitlines()[-1][:300] if str(e).strip() else repr(e)
            errors.append(f"{eng}: {msg}")
            log(f"render with {eng} failed: {msg}")
    raise RuntimeError("; ".join(errors))


# ------------------------------------------------------------------ Remotion
def render_remotion(story: Story) -> Path:
    s = load_settings()
    cli = REMOTION / "node_modules" / "@remotion" / "cli" / "remotion-cli.js"
    if not cli.exists():
        raise RuntimeError("Remotion is not installed: run `npm install` in remotion/")
    out = story.p("render", "reel.mp4")
    out.parent.mkdir(parents=True, exist_ok=True)
    log = story.p("logs", "render-remotion.log")
    log.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["node", str(cli), "render", "src/index.ts", "NewsReel", str(out),
           f"--props={story.p('timeline.json')}", f"--public-dir={story.dir}",
           f"--concurrency={int(s.get('render.concurrency', 4))}", "--codec=h264", "--crf=18",
           "--audio-codec=aac", "--audio-bitrate=192k", "--log=warn", "--overwrite"]
    with open(log, "w", encoding="utf-8") as fh:
        p = subprocess.run(cmd, cwd=REMOTION, stdout=fh, stderr=subprocess.STDOUT, timeout=1800)
    if p.returncode != 0 or not out.exists():
        tail = log.read_text(encoding="utf-8", errors="replace").strip().splitlines()[-5:]
        raise RuntimeError("remotion render failed: " + " | ".join(tail))
    return out


# ------------------------------------------------------------------ ffmpeg
def _ass_color(hex_rgb: str) -> str:
    h = hex_rgb.lstrip("#")
    return f"&H00{h[4:6]}{h[2:4]}{h[0:2]}&".upper()


def _ass_time(t: float) -> str:
    t = max(t, 0)
    h, r = divmod(t, 3600)
    m, s = divmod(r, 60)
    return f"{int(h)}:{int(m):02d}:{s:05.2f}"


def _esc(t: str) -> str:
    return t.replace("\\", "\\\\").replace("{", "(").replace("}", ")").replace("\n", " ")


def write_ass(tl: dict, path: Path) -> Path:
    b = tl["brand"]
    acc, acc_txt = _ass_color(b.get("accent", "#FFD400")), _ass_color(b.get("accent_text", "#111111"))
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {tl['width']}
PlayResY: {tl['height']}
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Head,Impact,104,&H00FFFFFF,&H00FFFFFF,&H00000000,&H96000000,0,0,0,0,100,100,1,0,1,4,3,7,70,110,240,1
Style: Cap,Arial Black,72,&H00FFFFFF,&H00FFFFFF,&H00000000,&H96000000,1,0,0,0,100,100,0,0,1,6,3,8,90,130,1150,1
Style: Brand,Impact,46,{acc_txt},{acc_txt},{acc},{acc},0,0,0,0,100,100,1,0,3,10,0,7,70,70,105,1
Style: Kick,Arial Black,32,&H00FFFFFF,&H00FFFFFF,&H00000000,&H96000000,1,0,0,0,100,100,3,0,1,2,2,7,330,70,115,1
Style: Small,Arial,26,&H00E6E6E6,&H00E6E6E6,&H00000000,&H96000000,1,0,0,0,100,100,0,0,1,2,1,7,72,70,190,1
Style: Src,Arial,28,&H00E6E6E6,&H00E6E6E6,&H00000000,&H96000000,1,0,0,0,100,100,0,0,1,2,1,8,90,130,1330,1
Style: End,Impact,60,{acc_txt},{acc_txt},{acc},{acc},0,0,0,0,100,100,1,0,3,16,0,5,60,60,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    ev = []
    total = tl["duration"]
    ev.append(f"Dialogue: 5,{_ass_time(0)},{_ass_time(total)},Brand,,0,0,0,,{_esc(b.get('name', '').upper())}")
    if tl.get("kicker"):
        ev.append(f"Dialogue: 5,{_ass_time(0)},{_ass_time(total)},Kick,,0,0,0,,{_esc(tl['kicker'])}")
    for g in tl["segments"]:
        words = [_esc(w) for w in g["onscreen"].upper().split()]
        if words:
            words[-1] = "{\\c" + acc + "}" + words[-1] + "{\\c&H00FFFFFF&}"
        top = 300 if g["role"] == "hook" else 240
        txt = ("{\\fad(150,0)\\fs118}" if g["role"] == "hook" else "{\\fad(150,0)}") + " ".join(words)
        ev.append(f"Dialogue: 4,{_ass_time(g['start'])},{_ass_time(g['end'])},Head,,0,0,{top},,{txt}")
        if g["media"].get("credit"):
            ev.append(f"Dialogue: 4,{_ass_time(g['start'])},{_ass_time(g['end'])},Small,,0,0,0,,"
                      f"Credit: {_esc(g['media']['credit'])}")
        if g["role"] == "outro" and tl.get("sourcesLine"):
            ev.append(f"Dialogue: 4,{_ass_time(g['start'])},{_ass_time(g['end'])},Src,,0,0,0,,{_esc(tl['sourcesLine'])}")
    for c in tl["captions"]:
        ws = c["words"]
        for i, w in enumerate(ws):
            st = c["start"] if i == 0 else w["start"]
            en = ws[i + 1]["start"] if i + 1 < len(ws) else c["end"]
            if en <= st:
                continue
            parts = [("{\\c" + acc + "}" + _esc(x["text"]) + "{\\c&H00FFFFFF&}") if j == i else _esc(x["text"])
                     for j, x in enumerate(ws)]
            ev.append(f"Dialogue: 3,{_ass_time(st)},{_ass_time(en)},Cap,,0,0,0,,{' '.join(parts)}")
    ev.append(f"Dialogue: 6,{_ass_time(max(0, total - 1.6))},{_ass_time(total)},End,,0,0,0,,"
              f"FOLLOW {_esc(b.get('handle', '').upper())} FOR DAILY NEWS")
    path.write_text(head + "\n".join(ev) + "\n", encoding="utf-8")
    return path


def _seg_video(story: Story, g: dict, dur: float, out: Path, fps: int, W: int, H: int) -> None:
    n = max(1, round(dur * fps))
    m = g["media"]
    enc = ["-c:v", "libx264", "-crf", "18", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-r", str(fps), "-an"]
    zoom = {"zoom-in": f"1+0.12*on/{n}", "zoom-out": f"1.14-0.12*on/{n}"}.get(m.get("motion"), "1.12")
    xexpr = {"pan-left": f"(iw-iw/zoom)*(1-on/{n})", "pan-right": f"(iw-iw/zoom)*on/{n}"}.get(
        m.get("motion"), "iw/2-(iw/zoom/2)")
    zp = f"zoompan=z='{zoom}':x='{xexpr}':y='ih/2-(ih/zoom/2)':d={n}:s={W}x{H}:fps={fps}"
    if m["kind"] == "card" or not m.get("src"):
        cmd = ["-f", "lavfi", "-i", f"color=c=0x141a2e:s={W}x{H}:d={dur:.3f}:r={fps}"]
        vf = "vignette=PI/4"
    elif m["kind"] == "video":
        cmd = ["-stream_loop", "-1", "-i", str(story.p(m["src"]))]
        vf = f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},fps={fps}"
    elif m.get("fit") == "blur-fill":
        cmd = ["-i", str(story.p(m["src"]))]
        vf = (f"split[a][b];[a]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},boxblur=30:5,"
              f"eq=brightness=-0.25[bg];[b]scale={W}:-2[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2-60,"
              f"scale={W * 2}:{H * 2},{zp}")
    else:
        cmd = ["-i", str(story.p(m["src"]))]
        vf = f"scale={W * 2}:{H * 2}:force_original_aspect_ratio=increase,crop={W * 2}:{H * 2},{zp}"
    full = ["ffmpeg", "-y", "-v", "error", *cmd, "-filter_complex" if ";" in vf else "-vf", vf,
            "-frames:v", str(n), *enc, str(out)]
    subprocess.run(full, check=True, capture_output=True, text=True)


def render_ffmpeg(story: Story) -> Path:
    tl = read_json(story.p("timeline.json"))
    fps, W, H = tl["fps"], tl["width"], tl["height"]
    work = story.p("render", "_ffmpeg")
    work.mkdir(parents=True, exist_ok=True)
    parts = []
    for i, g in enumerate(tl["segments"]):
        end = g["end"] if i + 1 < len(tl["segments"]) else tl["duration"]
        part = work / f"seg_{i:02d}.mp4"
        try:
            _seg_video(story, g, end - g["start"], part, fps, W, H)
        except subprocess.CalledProcessError as e:
            raise RuntimeError(f"segment {i}: {(e.stderr or '').strip()[-300:]}") from e
        parts.append(part)
    lst = work / "concat.txt"
    lst.write_text("".join(f"file '{p.name}'\n" for p in parts), encoding="utf-8")
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", "concat.txt", "-c", "copy",
                    "visual.mp4"], cwd=work, check=True, capture_output=True)
    write_ass(tl, work / "reel.ass")
    acc = tl["brand"].get("accent", "#FFD400").lstrip("#")
    out = story.p("render", "reel.ffmpeg.mp4")
    vf = (f"drawbox=x=0:y=0:w='iw*t/{tl['duration']:.3f}':h=10:color=0x{acc}@1:t=fill,"
          "ass=reel.ass")
    p = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", "visual.mp4", "-i", str(story.p(tl["audio"])),
                        "-vf", vf, "-af", "apad", "-t", f"{tl['duration']:.3f}", "-c:v", "libx264", "-crf", "18",
                        "-preset", "medium", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
                        "-movflags", "+faststart", str(out)], cwd=work, capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError(f"ffmpeg final pass failed: {p.stderr.strip()[-300:]}")
    return out
