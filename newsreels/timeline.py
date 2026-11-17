"""Build timeline.json: everything a renderer needs (segments with media, onscreen text, captions)."""
from __future__ import annotations

import math

from .config import load_settings
from .state import Story
from .util import read_json, write_json
from .voice import caption_chunks

MOTIONS = ["zoom-in", "pan-left", "zoom-out", "pan-right"]


def build_timeline(story: Story) -> dict:
    s = load_settings()
    fps = int(s.get("render.fps", 30))
    script = read_json(story.p("script.json"))
    voice = read_json(story.p("audio", "words.json"))
    dossier = read_json(story.p("dossier.json"), {}) or {}
    media = {m["id"]: m for m in read_json(story.p("media_index.json"), []) or []}
    run = read_json(story.run_dir / "run.json", {}) or {}
    ws = voice["words"]
    total = voice["duration"] + float(s.get("render.tail_s", 0.8))

    seg_starts = []
    for i, _ in enumerate(script["segments"]):
        first = next((w["start"] for w in ws if w["seg"] == i), None)
        seg_starts.append(0.0 if i == 0 else (first if first is not None else seg_starts[-1]))
    segments = []
    for i, g in enumerate(script["segments"]):
        start = seg_starts[i]
        end = seg_starts[i + 1] if i + 1 < len(seg_starts) else total
        m = media.get(g.get("media"))
        if m:
            med = {"kind": "video" if m["kind"] == "clip" else "image", "src": m["path"], "credit": m.get("credit", ""),
                   "rights": m.get("rights", ""), "duration": m.get("duration"), "motion": MOTIONS[i % len(MOTIONS)],
                   "loop": m["kind"] == "clip" and (m.get("duration") or 0) < (end - start),
                   "fit": "cover" if m["kind"] == "clip" or _portraitish(m) else "blur-fill"}
        else:
            med = {"kind": "card", "src": None, "credit": "", "motion": MOTIONS[i % len(MOTIONS)]}
        segments.append({"role": g["role"], "start": round(start, 3), "end": round(end, 3),
                         "onscreen": g.get("onscreen", ""), "text": g["text"], "media": med})

    outlets = []
    for x in dossier.get("sources", []):
        o = x.get("outlet") or x.get("outlet_key")
        if o and o not in outlets:
            outlets.append(o)
    tl = {
        "fps": fps, "width": int(s.get("render.width", 1080)), "height": int(s.get("render.height", 1920)),
        "durationInFrames": int(math.ceil(total * fps)), "duration": round(total, 3),
        "brand": s.get("brand", {}), "kicker": str(run.get("area", "")).upper()[:24],
        "title": script.get("title") or dossier.get("headline", ""),
        "audio": voice["audio"], "segments": segments, "captions": caption_chunks(ws),
        "sourcesLine": "Sources: " + ", ".join(outlets[:3]) if outlets else "",
    }
    write_json(story.p("timeline.json"), tl)
    return tl


def _portraitish(m: dict) -> bool:
    w, h = m.get("width") or 0, m.get("height") or 0
    return bool(w and h and h / w >= 1.2)
