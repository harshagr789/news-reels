"""Step 4c: render timeline.json into a 1080x1920 reel (+ cover). Remotion is the main engine; a pure-ffmpeg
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
            res = {"engine": eng, "file": str(out.relative_to(story.dir)), "errors": errors}
            if eng == "remotion":
                try:
                    res["cover"] = str(render_cover(story).relative_to(story.dir))
                except Exception as e:  # noqa: BLE001 - QC falls back to a frame grab
                    res["cover_error"] = str(e)[-200:]
            return res
        except Exception as e:  # noqa: BLE001
            msg = str(e).strip().splitlines()[-1][:300] if str(e).strip() else repr(e)
            errors.append(f"{eng}: {msg}")
            log(f"render with {eng} failed: {msg}")
    raise RuntimeError("; ".join(errors))


# ------------------------------------------------------------------ Remotion
def _remotion(story: Story, args: list[str], log_name: str, out: Path) -> Path:
    cli = REMOTION / "node_modules" / "@remotion" / "cli" / "remotion-cli.js"
    if not cli.exists():
        raise RuntimeError("Remotion is not installed: run `npm install` in remotion/")
    out.parent.mkdir(parents=True, exist_ok=True)
    log = story.p("logs", log_name)
    log.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["node", str(cli), *args, f"--props={story.p('timeline.json')}", f"--public-dir={story.dir}",
           "--log=warn", "--overwrite"]
    with open(log, "w", encoding="utf-8") as fh:
        p = subprocess.run(cmd, cwd=REMOTION, stdout=fh, stderr=subprocess.STDOUT, timeout=1800)
    if p.returncode != 0 or not out.exists():
        tail = log.read_text(encoding="utf-8", errors="replace").strip().splitlines()[-5:]
        raise RuntimeError("remotion failed: " + " | ".join(tail))
    return out


def render_remotion(story: Story) -> Path:
    s = load_settings()
    out = story.p("render", "reel.mp4")
    return _remotion(story, ["render", "src/index.ts", "NewsReel", str(out),
                             f"--concurrency={int(s.get('render.concurrency', 4))}", "--codec=h264", "--crf=18",
                             "--audio-codec=aac", "--audio-bitrate=192k"], "render-remotion.log", out)


def render_cover(story: Story) -> Path:
    out = story.p("render", "cover.jpg")
    return _remotion(story, ["still", "src/index.ts", "Cover", str(out), "--frame=0", "--image-format=jpeg",
                             "--jpeg-quality=92"], "render-cover.log", out)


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
Style: Cap,Arial Black,72,&H00FFFFFF,&H00FFFFFF,&H00000000,&H96000000,1,0,0,0,100,100,0,0,1,6,3,8,90,130,1140,1
Style: Brand,Impact,46,{acc_txt},{acc_txt},{acc},{acc},0,0,0,0,100,100,1,0,3,10,0,7,70,70,105,1
Style: Kick,Arial Black,32,&H00FFFFFF,&H00FFFFFF,&H00000000,&H96000000,1,0,0,0,100,100,3,0,1,2,2,7,330,70,115,1
Style: Small,Arial,30,&H00E6E6E6,&H00E6E6E6,&H00000000,&H96000000,1,0,0,0,100,100,0,0,1,2,1,7,72,70,186,1
Style: Src,Arial,30,&H00E6E6E6,&H00E6E6E6,&H00000000,&H96000000,1,0,0,0,100,100,0,0,1,2,1,8,90,130,1070,1
Style: Stat,Impact,150,&H00FFFFFF,&H00FFFFFF,{acc},&HC0000000,0,0,0,0,100,100,1,0,3,18,0,8,60,60,820,1
Style: StatL,Arial Black,38,{acc},{acc},&H00000000,&H96000000,1,0,0,0,100,100,2,0,1,3,2,8,60,60,1010,1
Style: End,Impact,96,{acc_txt},{acc_txt},{acc},{acc},0,0,0,0,100,100,1,0,3,16,0,5,60,60,0,1
Style: End2,Impact,72,&H00FFFFFF,&H00FFFFFF,&H00000000,&H96000000,0,0,0,0,100,100,1,0,1,4,2,8,60,60,1010,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    ev = []
    total, nar = tl["duration"], tl.get("narrationEnd", tl["duration"])
    plain = tl.get("style", "plain") != "bold"
    if plain:  # calm sentence-case text: Segoe UI, no per-word colour, phrase captions in a soft box
        head = head.replace("Style: Head,Impact,104", "Style: Head,Segoe UI Black,74").replace(
            "Style: Cap,Arial Black,72,&H00FFFFFF,&H00FFFFFF,&H00000000,&H96000000,1,0,0,0,100,100,0,0,1,6,3",
            "Style: Cap,Segoe UI Semibold,54,&H00FFFFFF,&H00FFFFFF,&H80000000,&H80000000,1,0,0,0,100,100,0,0,3,10,0")
    ev.append(f"Dialogue: 5,{_ass_time(0)},{_ass_time(nar)},Brand,,0,0,0,,{_esc(b.get('name', '') if plain else b.get('name', '').upper())}")
    if tl.get("kicker"):
        ev.append(f"Dialogue: 5,{_ass_time(0)},{_ass_time(nar)},Kick,,0,0,0,,{_esc(tl.get('kickerLabel') if plain else tl['kicker'])}")
    for g in tl["segments"]:
        if plain:
            words = [_esc(w) for w in (g.get("onscreenPlain") or g["onscreen"]).split()]
        else:
            words = [_esc(w) for w in g["onscreen"].upper().split()]
            if words:
                words[-1] = "{\\c" + acc + "}" + words[-1] + "{\\c&H00FFFFFF&}"
        top = 300 if g["role"] == "hook" else 240
        txt = ("{\\fs118}" if g["role"] == "hook" else "{\\fad(150,0)}") + " ".join(words)
        end = min(g["end"], nar)
        ev.append(f"Dialogue: 4,{_ass_time(g['start'])},{_ass_time(end)},Head,,0,0,{top},,{txt}")
        if g.get("stat"):
            st = g["stat"]
            arrow = {"up": "\u25b2 ", "down": "\u25bc "}.get(st.get("direction"), "")
            ev.append(f"Dialogue: 6,{_ass_time(st['at'])},{_ass_time(end)},Stat,,0,0,0,,{{\\fad(120,0)}}"
                      f"{_esc(arrow + st['value'])}")
            if st.get("label"):
                ev.append(f"Dialogue: 6,{_ass_time(st['at'])},{_ass_time(end)},StatL,,0,0,0,,{_esc(st['label'].upper())}")
        if g["role"] == "outro" and tl.get("sourcesLine"):
            ev.append(f"Dialogue: 4,{_ass_time(g['start'])},{_ass_time(end)},Src,,0,0,0,,{_esc(tl['sourcesLine'])}")
    for sh in tl.get("shots", []):
        if sh.get("credit") and tl.get("showCredits", False):
            ev.append(f"Dialogue: 4,{_ass_time(sh['start'])},{_ass_time(min(sh['end'], nar))},Small,,0,0,0,,"
                      f"Credit: {_esc(sh['credit'])}")
    for c in tl["captions"]:
        ws = c["words"]
        if plain:
            ev.append(f"Dialogue: 3,{_ass_time(c['start'])},{_ass_time(c['end'])},Cap,,0,0,0,,"
                      f"{_esc(' '.join(w['text'] for w in ws))}")
            continue
        for i, w in enumerate(ws):
            st = c["start"] if i == 0 else w["start"]
            en = ws[i + 1]["start"] if i + 1 < len(ws) else c["end"]
            if en <= st:
                continue
            parts = [("{\\c" + acc + "}" + _esc(x["text"]) + "{\\c&H00FFFFFF&}") if j == i else _esc(x["text"])
                     for j, x in enumerate(ws)]
            ev.append(f"Dialogue: 3,{_ass_time(st)},{_ass_time(en)},Cap,,0,0,0,,{' '.join(parts)}")
    ev.append(f"Dialogue: 7,{_ass_time(nar)},{_ass_time(total)},End,,0,0,0,,{{\\fad(150,0)}}{_esc(b.get('name', '').upper())}")
    ev.append(f"Dialogue: 7,{_ass_time(nar)},{_ass_time(total)},End2,,0,0,0,,{{\\fad(150,0)}}"
              f"FOLLOW {_esc(b.get('handle', '').upper())}")
    path.write_text(head + "\n".join(ev) + "\n", encoding="utf-8")
    return path


def _crop_expr(r: list[float]) -> str:
    """ffmpeg crop of a source rectangle given as fractions [x0, y0, x1, y1]."""
    x0, y0 = max(0.0, r[0]), max(0.0, r[1])
    w, h = min(1.0, r[2]) - x0, min(1.0, r[3]) - y0
    return f"crop=trunc(iw*{w:.5f}/2)*2:trunc(ih*{h:.5f}/2)*2:iw*{x0:.5f}:ih*{y0:.5f}"


def _framed_vf(sh: dict, dur: float, n: int, fps: int, W: int, H: int) -> str:
    """Filter for a shot with exact framing (px/box, see newsreels/reframe.py). An approximation of the Remotion
    picture: clips hold the average position of their track, photos keep their camera's start and zoom in."""
    from .reframe import track_at, view_rect
    px, box = sh["px"], sh.get("box") or [0, 0, 1, 1]
    z0, z1 = (sh.get("zoom") or [1.0, 1.0])[:2]
    video = sh["kind"] == "video"
    tail = f"fps={fps}" if video else f"zoompan=z='1+({z1 / z0:.4f}-1)*on/{n}':x='iw/2-iw/zoom/2':y='ih/2-ih/zoom/2':d={n}:s={W}x{H}:fps={fps}"
    if sh.get("fit") == "stack":
        a, b = sh["panels"][:2]
        ra = view_rect(px, box, a["cam"], a["zoom"], W, H // 2)
        rb = view_rect(px, box, b["cam"], b["zoom"], W, H // 2)
        return (f"split[a][b];[a]{_crop_expr(ra)},scale={W}:{H // 2},setsar=1[t];[b]{_crop_expr(rb)},scale={W}:{H // 2},"
                f"setsar=1[u];[t][u]vstack,fps={fps}")
    if sh.get("fit") == "contain":
        vx, vy, vw, vh = sh.get("view") or [0, 470, W, 640]
        bg = (f"[a]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},drawbox=x=0:y=0:w=iw:h=ih:"
              f"color=0x{sh['bg'].lstrip('#')}:t=fill[bg]" if sh.get("bg") else
              f"[a]{_crop_expr(box)},scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},boxblur=30:5,"
              f"eq=brightness=-0.25[bg]")
        return (f"split[a][b];{bg};[b]{_crop_expr(box)},scale={vw}:{vh}:force_original_aspect_ratio=decrease[fg];"
                f"[bg][fg]overlay={vx}+({vw}-w)/2:{vy}+({vh}-h)/2,setsar=1,"
                + (f"fps={fps}" if video else f"scale={W}:{H},{tail}"))
    if video and sh.get("track"):
        t0, t1 = sh["track"][0][0], sh["track"][-1][0]
        pts = [track_at(sh["track"], t0 + (t1 - t0) * k / 10) for k in range(11)]
        cam = [sum(x for x, _ in pts) / 11, sum(y for _, y in pts) / 11]
    else:
        cam = (sh.get("cam") or [[0.5, 0.5]])[0]
    r = view_rect(px, box, cam, z0)
    return f"{_crop_expr(r)},scale={W}:{H},setsar=1," + tail


def _shot_video(story: Story, sh: dict, dur: float, out: Path, fps: int, W: int, H: int) -> None:
    n = max(1, round(dur * fps))
    enc = ["-c:v", "libx264", "-crf", "18", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-r", str(fps), "-an"]
    z0, z1 = (sh.get("zoom") or [1.0, 1.08])
    ox, oy = (sh.get("origin") or [0.5, 0.5])
    zoom = f"{z0}+({z1}-{z0})*on/{n}"
    zp = (f"zoompan=z='{zoom}':x='iw*{ox}-iw/zoom*{ox}':y='ih*{oy}-ih/zoom*{oy}':d={n}:s={W}x{H}:fps={fps}")
    if sh["kind"] == "card" or not sh.get("src"):
        cmd = ["-f", "lavfi", "-i", f"color=c=0x141a2e:s={W}x{H}:d={dur:.3f}:r={fps}"]
        vf = "vignette=PI/4"
    elif sh.get("px"):
        # a photo is looped into a stream (-frames:v sets the length): a single input frame through
        # vstack/overlay would make a one-frame shot and desync every later shot of the concat
        cmd = (["-stream_loop", "-1", "-ss", f"{sh.get('trim', 0):.2f}"] if sh["kind"] == "video" else
               ["-loop", "1", "-framerate", str(fps)]) + ["-i", str(story.p(sh["src"]))]
        vf = _framed_vf(sh, dur, n, fps, W, H)
    elif sh["kind"] == "video":
        cmd = ["-stream_loop", "-1", "-ss", f"{sh.get('trim', 0):.2f}", "-i", str(story.p(sh["src"]))]
        if sh.get("fit") == "contain":
            vf = (f"split[a][b];[a]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},boxblur=30:5,"
                  f"eq=brightness=-0.25[bg];[b]scale={W}:{H}:force_original_aspect_ratio=decrease[fg];"
                  f"[bg][fg]overlay=(W-w)/2:(H-h)/2,fps={fps}")
        else:
            px, py = sh.get("pos") or [0.5, 0.5]
            vf = (f"scale={W}:{H}:force_original_aspect_ratio=increase,"
                  f"crop={W}:{H}:(iw-{W})*{px}:(ih-{H})*{py},fps={fps}")
    elif sh.get("fit") == "contain":
        cmd = ["-i", str(story.p(sh["src"]))]
        vf = (f"split[a][b];[a]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},boxblur=30:5,"
              f"eq=brightness=-0.25[bg];[b]scale=1000:-2,scale='min(1000,iw)':'min(980,ih)':"
              f"force_original_aspect_ratio=decrease[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2-90,"
              f"scale={W * 2}:{H * 2},{zp}")
    else:
        px, py = sh.get("pos") or [0.5, 0.5]
        cmd = ["-i", str(story.p(sh["src"]))]
        vf = (f"scale={W * 2}:{H * 2}:force_original_aspect_ratio=increase,"
              f"crop={W * 2}:{H * 2}:(iw-{W * 2})*{px}:(ih-{H * 2})*{py},{zp}")
    full = ["ffmpeg", "-y", "-v", "error", *cmd, "-filter_complex" if ";" in vf else "-vf", vf,
            "-frames:v", str(n), *enc, str(out)]
    subprocess.run(full, check=True, capture_output=True, text=True)


def render_ffmpeg(story: Story) -> Path:
    tl = read_json(story.p("timeline.json"))
    fps, W, H = tl["fps"], tl["width"], tl["height"]
    work = story.p("render", "_ffmpeg")
    work.mkdir(parents=True, exist_ok=True)
    parts = []
    for i, sh in enumerate(tl["shots"]):
        end = sh["end"] if i + 1 < len(tl["shots"]) else tl["duration"]
        part = work / f"shot_{i:02d}.mp4"
        try:
            _shot_video(story, sh, end - sh["start"], part, fps, W, H)
        except subprocess.CalledProcessError as e:
            raise RuntimeError(f"shot {i}: {(e.stderr or '').strip()[-300:]}") from e
        parts.append(part)
    (work / "concat.txt").write_text("".join(f"file '{p.name}'\n" for p in parts), encoding="utf-8")
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", "concat.txt", "-c", "copy",
                    "visual.mp4"], cwd=work, check=True, capture_output=True)
    write_ass(tl, work / "reel.ass")
    acc = tl["brand"].get("accent", "#FFD400").lstrip("#")
    nar = tl.get("narrationEnd", tl["duration"])
    # progress bar: a strip of the accent colour sliding in (drawbox can't use the time: its `t` is thickness)
    vchain = (f"color=c=0x{acc}:s={W}x10:r={fps}[bar];"
              f"[0:v][bar]overlay=x='-w+w*t/{tl['duration']:.3f}':y=0:shortest=1:eval=frame,"
              f"drawbox=x=0:y=0:w=iw:h=ih:color=black@0.75:t=fill:enable='gte(t,{nar:.2f})',ass=reel.ass[vout]")
    inputs = ["-i", "visual.mp4", "-i", str(story.p(tl["audio"]))]
    filt = vchain + ";[1:a]apad,aformat=channel_layouts=stereo,asplit=2[voice][key]"
    mix = ["[voice]"]
    k = 2
    if tl.get("music"):
        inputs += ["-stream_loop", "-1", "-i", str(story.p(tl["music"]["src"]))]
        filt += (f";[{k}:a]aformat=channel_layouts=stereo,volume={tl['music']['volume'] * 1.6:.3f}[mus];"
                 "[mus][key]sidechaincompress=threshold=0.03:ratio=8:attack=20:release=300[bed]")
        mix.append("[bed]")
        k += 1
    else:
        filt += ";[key]anullsink"
    for x in tl.get("sfx", []):
        inputs += ["-i", str(story.p(x["src"]))]
        ms = int(x["at"] * 1000)
        filt += f";[{k}:a]aformat=channel_layouts=stereo,adelay={ms}|{ms},volume={x['volume']:.3f}[fx{k}]"
        mix.append(f"[fx{k}]")
        k += 1
    filt += f";{''.join(mix)}amix=inputs={len(mix)}:normalize=0:duration=first[aout]"
    out = story.p("render", "reel.ffmpeg.mp4")
    p = subprocess.run(["ffmpeg", "-y", "-v", "error", *inputs, "-filter_complex", filt, "-map", "[vout]", "-map",
                        "[aout]", "-t", f"{tl['duration']:.3f}", "-c:v", "libx264", "-crf", "18",
                        "-preset", "medium", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
                        "-movflags", "+faststart", str(out)], cwd=work, capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError(f"ffmpeg final pass failed: {p.stderr.strip()[-300:]}")
    return out
