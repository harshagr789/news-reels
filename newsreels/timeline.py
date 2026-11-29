"""Build timeline.json: everything a renderer needs. Segments are split into short shots (cut at caption
boundaries), photos are cropped to fill 9:16 around faces/subjects, and the theme picks colours, music
and SFX. Renderers (Remotion, ffmpeg) only draw what is described here."""
from __future__ import annotations

import math
import re
from datetime import datetime, timezone

from . import articles
from . import captions as capfx
from .audio_assets import stage_audio
from .config import load_settings
from .state import Story
from .themes import story_theme
from .util import read_json, write_json
from .voice import caption_chunks

W, H = 1080, 1920
TEXT_ZONES = {"headline": (210, 480), "captions": (1120, 1280), "stat": (800, 1060)}


SMALL_WORDS = {"a", "an", "and", "as", "at", "by", "for", "in", "is", "it", "of", "on", "or", "the", "to", "up", "vs",
               "new", "now", "win", "big", "top", "how", "why", "not", "all", "out", "off", "per", "no", "yes", "may",
               "set", "hit", "cut", "bid", "row", "war", "law", "ban", "but", "can", "who", "his", "her", "you",
               "your", "our", "its", "over", "past", "next", "more", "less", "with", "from", "into", "than", "this"}


MONTHS = {"jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep", "sept", "oct", "nov", "dec", "january", "february",
          "march", "april", "june", "july", "august", "september", "october", "november", "december", "monday",
          "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"}


def plain_case(onscreen: str, narration: str) -> str:
    """Headline-style ALL CAPS text -> sentence case, keeping names and acronyms as the narration writes them."""
    if not onscreen or onscreen != onscreen.upper():
        return onscreen
    # how each word is written in the narration (ignoring capitals that only come from starting a sentence)
    forms: dict[str, set[str]] = {}
    for sent in re.split(r"(?<=[.!?])\s+", narration):
        for j, w in enumerate(re.findall(r"[\w'’.-]+", sent)):
            w = w.strip(".'’")
            if not w or (j == 0 and w[:1].isupper() and w[1:] == w[1:].lower()):
                continue
            forms.setdefault(w.lower(), set()).add(w)
    out = []
    for i, w in enumerate(onscreen.split()):
        core = re.sub(r"^[^\w]+|[^\w%]+$", "", w)
        lead, trail = w[:w.find(core)] if core else "", w[w.find(core) + len(core):] if core else ""
        key = core.lower()
        base = re.sub(r"['’]s$", "", key)
        seen = forms.get(key) or forms.get(base) or set()
        if not core or re.search(r"\d", core):
            rep = core
        elif seen and any(x == x.lower() for x in seen):
            rep = key                               # written in lowercase somewhere: an ordinary word
        elif seen:
            best = sorted(seen, key=lambda x: (x != x.upper(), x))[0]
            rep = best if forms.get(key) else best + core[len(base):].lower()  # ISRO, Kohli, Sehwag's
        elif key in MONTHS:
            rep = key.capitalize()                  # Feb, Sept ...
        elif len(core) <= 3 and core.isupper() and key not in SMALL_WORDS:
            rep = core                              # likely an acronym (ICC, ODI, IPO)
        else:
            rep = key
        out.append(lead + rep + trail)
    text = " ".join(out)
    return text[:1].upper() + text[1:]


def _cuts(start: float, end: float, k: int, candidates: list[float], min_len: float = 1.0,
          max_len: float = 99.0) -> list[float]:
    """k-1 cut times between start and end, snapped to caption-chunk starts when one is close and the
    snap keeps every shot within max_len."""
    cuts = []
    for j in range(1, k):
        ideal = start + (end - start) * j / k
        prev = cuts[-1] if cuts else start
        left = k - j  # shots still to place after this cut
        near = [c for c in candidates if min_len <= c - prev <= max_len and end - c >= min_len * left
                and (end - c) / left <= max_len and abs(c - ideal) < 0.8]
        cuts.append(min(near, key=lambda c: abs(c - ideal)) if near else ideal)
    return cuts


def _crop(m: dict) -> dict:
    """object-position (0-1) that centres the focus point in a 1080x1920 cover crop, and where the focus
    lands in the frame (transform origin for zooms)."""
    a = m.get("aspect") or 16 / 9
    fx, fy = (m.get("focus") or [0.5, 0.45])
    if a >= W / H:  # wider than 9:16: horizontal slack
        wi, hi = H * a, H
    else:
        wi, hi = W, W / a
    px = min(1, max(0, (fx * wi - W / 2) / (wi - W))) if wi > W + 1 else 0.5
    py = min(1, max(0, (fy * hi - H / 2) / (hi - H))) if hi > H + 1 else 0.5
    ox, oy = (wi - W) * px, (hi - H) * py
    return {"pos": [round(px, 3), round(py, 3)],
            "origin": [round(min(1, max(0, (fx * wi - ox) / W)), 3), round(min(1, max(0, (fy * hi - oy) / H)), 3)],
            "scaled": [wi, hi], "offset": [ox, oy]}


def _face_warnings(m: dict, crop: dict, scale: float) -> list[str]:
    out = []
    ox, oy = crop["offset"]
    wi, hi = crop["scaled"]
    cx, cy = crop["origin"][0] * W, crop["origin"][1] * H
    for (x, y, fw, fh) in m.get("faces") or []:
        top = (y * hi - oy - cy) * scale + cy
        bot = ((y + fh) * hi - oy - cy) * scale + cy
        left = (x * wi - ox - cx) * scale + cx
        right = ((x + fw) * wi - ox - cx) * scale + cx
        out += _zones(top, bot, left, right)
    return sorted(set(out))


def _zones(top: float, bot: float, left: float, right: float) -> list[str]:
    if right < 0 or left > W or bot < 0 or top > H:
        return []
    return [zone for zone, (z0, z1) in TEXT_ZONES.items()
            if zone != "stat" and max(0, min(bot, z1) - max(top, z0)) / max(1, bot - top) > 0.35]


def _framed_warnings(m: dict, shot: dict) -> list[str]:
    """Text zones (headline, captions) a chosen face sits under, for a cover shot with a camera (`cam`)."""
    from .reframe import view_rect
    out = []
    keep = m.get("subject")
    for z, cam in zip(shot["zoom"], shot["cam"]):
        r = view_rect(m["px"], shot["box"], cam, z)
        for (x, y, fw, fh) in m.get("faces") or []:
            if keep and not (keep[0] - 1e-3 <= x and x + fw <= keep[2] + 1e-3):
                continue  # background faces are not the subject
            sx, sy = W / (r[2] - r[0]), H / (r[3] - r[1])
            out += _zones((y - r[1]) * sy, (y + fh - r[1]) * sy, (x - r[0]) * sx, (x + fw - r[0]) * sx)
    return sorted(set(out))


def _box(m: dict) -> list[float]:
    b = m.get("box")
    return [float(v) for v in b] if b and len(b) == 4 and b[2] > b[0] and b[3] > b[1] else [0.0, 0.0, 1.0, 1.0]


def _upscale(m: dict) -> float:
    """How much a cover crop to 1080x1920 enlarges the source's usable picture (`box`; 1 = native pixels);
    1 when the size is unknown."""
    w, h = (m.get("px") or [m.get("width") or 0, m.get("height") or 0])[:2]
    if not (w and h):
        return 1.0
    b = _box(m)
    return max(W / (w * (b[2] - b[0])), H / (h * (b[3] - b[1])))


def _zoom_cap(zoom: list[float], m: dict, cap: float) -> list[float]:
    """Keep zoom from pushing a small source past `cap` times its native size (soft, blocky frames)."""
    zmax = max(1.0, math.floor(cap / _upscale(m) * 1000) / 1000)
    z0, z1 = (round(min(z, zmax), 3) for z in zoom)
    return [z0, z1]


CONTAIN_VIEW = [0, 470, 1080, 640]     # charts, screen recordings, small sources: full width, between the texts
COMPACT_VIEW = [0, 490, 1080, 300]     # ... above a stat card
PRODUCT_VIEW = [0, 400, 1080, 1100]    # a product on a flat background: big, the background fills the rest


def _contain(base: dict, m: dict, part: list | None = None) -> dict:
    """Whole picture (inside its box, or `part` of it) on a blurred copy, or on its flat background colour."""
    b = [float(v) for v in part] if part and len(part) == 4 else _box(m)
    px = m.get("px")
    shot = {**base, "fit": "contain", "zoom": [1.0, 1.03 if base.get("kind") == "video" else 1.05],
            "origin": [0.5, 0.42]}
    if not px:
        return shot
    shot.update({"px": list(px), "box": b})
    if m.get("bg") and m.get("product"):
        shot.update({"bg": m["bg"], "view": list(PRODUCT_VIEW)})
    else:
        a = px[0] * (b[2] - b[0]) / max(1e-6, px[1] * (b[3] - b[1]))
        hgt = int(min(1000, max(640, W / max(a, 1e-6))))
        shot["view"] = [0, 470, W, hgt] if hgt > 640 else list(CONTAIN_VIEW)
    return shot


def _stack(base: dict, m: dict, panels: list, cap: float) -> dict:
    from .reframe import stack_panels
    return {**base, "fit": "stack", "px": list(m["px"]), "box": _box(m), "zoom": [1.0, 1.04],
            "panels": stack_panels(m["px"], _box(m), panels, cap)}


def _photo_cover(base: dict, m: dict, style: str, cap: float) -> dict:
    """Cover shot of a photo with a camera move that keeps the subject (chosen faces / product) inside the frame
    from the first frame to the last."""
    from .reframe import FACE_Y, cam_for, fit_zoom, window
    px, box = m["px"], _box(m)
    subj = m.get("subject")
    zfit = fit_zoom(px, box, subj, margin=0.85)  # the subject's padding may shrink a little, the faces may not
    zoom = [round(min(z, zfit), 3) for z in
            _zoom_cap({"push": [1.03, 1.13], "punch": [1.28, 1.36], "pan": [1.08, 1.08]}[style], m, cap)]
    if style != "pan" and zoom[1] - zoom[0] < 0.03:
        style = "pan"  # no room to zoom in: move across instead
        zoom = [round(min(z, zfit), 3) for z in _zoom_cap([1.08, 1.08], m, cap)]
    fx, fy = m.get("focus") or [0.5, 0.45]
    shot = {**base, "fit": "cover", "px": list(px), "box": box, "zoom": zoom, "style": style}

    def cam(z):
        _, wh = window(px, box, z)
        pref = [fx, fy + (0.5 - FACE_Y) * wh] if m.get("faces") and subj else [fx, fy]
        return cam_for(px, box, subj, pref, z)
    # zooms hold the camera centre that keeps the subject inside at the tightest zoom: the view only grows
    # around it, so the subject stays inside through the whole move (the renderer keeps the view in the box)
    cams = [cam(max(zoom))] * 2
    if style == "pan":
        z = max(zoom)
        ww, _ = window(px, box, z)
        lo, hi = box[0] + ww / 2, box[2] - ww / 2
        if subj:
            lo, hi = max(lo, subj[2] - ww / 2), min(hi, subj[0] + ww / 2)
        if hi - lo > 0.02:
            d = min(0.36 * ww, hi - lo) / 2
            a = min(max(lo, cams[0][0] - d), hi - 2 * d)
            cams = [[round(a, 4), cams[0][1]], [round(a + 2 * d, 4), cams[1][1]]]
        else:  # no room to pan: a slow pull-out instead
            z0 = min(1.14, zfit, _zoom_cap([1.14, 1.14], m, cap)[0])
            shot["zoom"] = [round(z0, 3), round(min(1.04, z0), 3)]
            cams = [cam(z0)] * 2
    shot["cam"] = cams
    return shot


def _has_face(m: dict | None, sh: dict) -> bool:
    """Whether a shot shows a face where the stat card would sit (framed people are placed around 42% height)."""
    if not m or sh.get("kind") == "card" or sh.get("fit") == "contain":
        return False
    return bool(m.get("faces") or any(f for _, f in (m.get("fs") or [])))


STAT_LOW = 1330  # classic captions: stat card top when faces fill the middle, under the captions (clean: stat_low)


def caption_style(s) -> str:
    """render.caption_style: clean (default; newsreels/captions.py) or classic (each render.style's own captions:
    plain = a soft box at 1150, bold = word-by-word)."""
    return "classic" if str(s.get("render.caption_style", "clean")) == "classic" else "clean"


def _face_zoom(m: dict, t0: float, t1: float, target: float) -> float:
    """Zoom at which the clip's main face (median over [t0, t1]) is `target` of the frame height; 1 when the
    clip has no faces there or they are already that big."""
    from .reframe import window
    hs = sorted(max(f[3] for f in faces) for t, faces in (m.get("fs") or [])
                if faces and t0 - 1e-6 <= t <= t1 + 1e-6)
    if not hs or not m.get("px") or target <= 0:
        return 1.0
    _, wh = window(m["px"], _box(m))
    frac = hs[len(hs) // 2] / max(1e-6, wh)
    return max(1.0, target / max(1e-6, frac))


def _variant(m: dict | None, v: int, n: int, dur: float, block: int, cap: float = 2.5,
             contain_at: float = 3.2, stack_on: bool = True, face_target: float = 0.15,
             trim_at: float | None = None) -> dict:
    """Shot description for media `m`; v = which of `block` consecutive shots of the same item this is.
    `cap`: largest enlargement zooms may reach; `contain_at`: sources that would need more than this just to
    fill the frame are shown whole on a blurred backdrop instead; `stack_on`: allow split-screen two-shots
    (else they are shown whole). Items analysed by newsreels.reframe (`px`)
    get exact framing: a crop track for clips, a subject-safe camera move for photos, and per-shot layouts
    (cover / contain / stack)."""
    if not m:
        return {"kind": "card", "src": None, "credit": "", "zoom": [1.0, 1.06], "origin": [0.5, 0.5]}
    from .reframe import layout_for, track_slice, track_zoom
    base = {"src": m["path"], "credit": m.get("credit", ""), "rights": m.get("rights", ""),
            "graphic": bool(m.get("graphic"))}
    framed = bool(m.get("px"))
    if m["kind"] == "clip":
        clip_len = float(m.get("duration") or 8)
        trim = round(trim_at, 2) if trim_at is not None else \
            _clean_trim(m, clip_len, dur, min(max(0.0, clip_len - dur), clip_len * v / max(1, block)))
        loop = clip_len - trim < dur
        vid = {**base, "kind": "video", "trim": trim, "loop": loop, "clipLen": clip_len}
        end = clip_len if loop else trim + dur
        lay, panels = layout_for(m, trim, end) if framed else ("cover", None)
        if m.get("graphic") or _upscale(m) > contain_at or lay == "contain":
            # screen recordings, charts, groups and tiny sources: the whole frame, readable, over a blurred copy
            return _contain(vid, m, panels if lay == "contain" and not m.get("graphic") else None)
        if lay == "stack" and panels:
            if stack_on:
                return _stack(vid, m, panels, cap)
            return _contain(vid, m)
        crop = _crop(m)
        zoom = _zoom_cap([1.0, 1.06] if v % 2 == 0 else [1.32, 1.38], m, cap)
        shot = {**vid, "fit": "cover", "pos": crop["pos"], "origin": crop["origin"], "zoom": zoom}
        if framed and m.get("track"):
            zmax = track_zoom(m, m["track"], trim, end, _box(m))
            zf = _face_zoom(m, trim, end, face_target)
            if zf > zoom[0]:  # a small speaker (press conference wide shot): move in towards the face
                zoom = _zoom_cap([zf, zf * 1.04], m, cap)
            shot.update({"px": list(m["px"]), "box": _box(m), "track": track_slice(m["track"], trim, end),
                         "zoom": [round(max(1.0, min(z, zmax)), 3) for z in zoom]})
        return shot
    # (framed photos also get `pos`, object-position for the cover still, Cover.tsx)
    if m.get("graphic") or (m.get("aspect") or 1) > 2.4 or _upscale(m) > contain_at or \
            (framed and m.get("layout") == "contain"):
        # charts, screenshots, panoramas, small photos, group photos: all of it on a blurred backdrop
        return {**_contain({**base, "kind": "image"}, m), "pos": _crop(m)["pos"]}
    if framed and m.get("layout") == "stack" and m.get("panels") and stack_on:
        shot = _stack({**base, "kind": "image"}, m, m["panels"], cap)
        return {**shot, "pos": _crop({**m, "focus": shot["panels"][0]["cam"]})["pos"]}
    style = ["push", "punch", "pan"][v % 3] if block > 1 else ["push", "pan"][n % 2]
    if framed:
        if m.get("product") and m.get("subject") and _product_too_big(m):
            return {**_contain({**base, "kind": "image"}, m), "pos": _crop(m)["pos"]}
        shot = _photo_cover({**base, "kind": "image"}, m, style, cap)
        shot["faceWarnings"] = _framed_warnings(m, shot)
        shot["pos"] = _crop({**m, "focus": shot["cam"][0]})["pos"]
        return shot
    crop = _crop(m)
    zoom = _zoom_cap({"push": [1.03, 1.13], "punch": [1.28, 1.36], "pan": [1.08, 1.08]}[style], m, cap)
    shot = {**base, "kind": "image", "fit": "cover", "pos": crop["pos"], "origin": crop["origin"], "zoom": zoom,
            "style": style}
    if style == "pan":
        if crop["scaled"][0] > W + 1:
            p = crop["pos"][0]
            shot["panX"] = [round(max(0, p - 0.18), 3), round(min(1, p + 0.18), 3)]
        else:
            shot["zoom"] = _zoom_cap([1.14, 1.04], m, cap)
    shot["faceWarnings"] = _face_warnings(m, crop, max(shot["zoom"]))
    return shot


_TIME = r"(\d+(?::\d{1,2})?(?:\.\d+)?)"
_RANGE = re.compile(_TIME + r"\s*s?\s*(?:-|–|to)\s*" + _TIME + r"\s*(?:s\b|sec|seconds?)?", re.I)
_POINT = re.compile(r"(?:at|and|,)\s*" + _TIME + r"\s*(?:s\b|sec|seconds?)?", re.I)
_BAD = re.compile(r"\b(avoid|skip|interrupt\w*|cuts? (?:to|away)|split[- ]screen|presenter|studio|montage)\b", re.I)


def _secs(x: str) -> float:
    if ":" in x:
        a, b = x.split(":", 1)
        return int(a) * 60 + float(b)
    return float(x)


def avoid_ranges(m: dict) -> list[list[float]]:
    """Seconds of a clip not to show: `avoid` [[a, b], ...] when the media checker gives it, else the times its
    note names next to words like avoid / split-screen / presenter interrupts ("avoid ... at 6-7 seconds",
    "presenter at 0:00, 0:05-0:06 and 0:08")."""
    out = [[float(a), float(b)] for a, b in (m.get("avoid") or []) if float(b) > float(a)]
    note = str((m.get("check") or {}).get("note") or "")
    if not out and _BAD.search(note):
        text = note
        for a, b in [(r.group(1), r.group(2)) for r in _RANGE.finditer(note)]:
            out.append([_secs(a), _secs(b) + 0.5])
        text = _RANGE.sub(" ", text)
        for r in _POINT.finditer(text):
            t = _secs(r.group(1))
            out.append([max(0.0, t - 0.3), t + 1.0])
    dur = float(m.get("duration") or 0) or 1e9
    return [[round(a, 2), round(min(b, dur), 2)] for a, b in out if a < dur]


def _clean_trim(m: dict, clip_len: float, dur: float, want: float) -> float:
    """Where in the clip this shot starts: `want`, or the nearest start whose seconds avoid what the media checker
    flagged (a cut to a split screen, a studio presenter); the least flagged start when no start is clean."""
    bad = avoid_ranges(m)
    if not bad:
        return round(want, 2)
    hi = max(0.0, clip_len - dur)
    starts = sorted({round(min(hi, max(0.0, x)), 2) for x in [want, 0.0, hi] + [b for _, b in bad] +
                     [a - dur for a, _ in bad]} | {round(k * 0.25, 2) for k in range(int(hi / 0.25) + 1)})

    def overlap(t):
        return sum(max(0.0, min(t + dur, b) - max(t, a)) for a, b in bad)
    return min(starts, key=lambda t: (round(overlap(t), 2), abs(t - want)))


def _product_too_big(m: dict) -> bool:
    """A product (on a flat background) that a 9:16 cover crop would cut."""
    from .reframe import window
    ww, wh = window(m["px"], _box(m))
    s = m["subject"]
    return s[2] - s[0] > ww * 1.001 or s[3] - s[1] > wh * 1.001


def _words(t: str) -> set[str]:
    return {w.rstrip("s") for w in re.findall(r"[a-z0-9]+", str(t).lower()) if len(w) > 3}


def _scene_left(m: dict, need: float, used: list[tuple[float, float]]) -> float | None:
    """Start of a camera scene of clip `m` that is not on screen yet and is long enough for `need` seconds (or 1.5 s),
    or None. Other seconds of a scene already shown read as the same video coming back."""
    from .media import clip_scenes
    for a, b in clip_scenes(m):
        if b - a >= min(need, 1.5) and not any(x < b - 0.2 and a + 0.2 < y for x, y in used):
            return a
    return None


def _alternate(media: dict, text: str, avoid: set[str], uses: dict[str, int], max_uses: int = 1,
               cursor: dict[str, float] | None = None, need: float = 0.0, relevant_only: bool = True,
               shown: dict[str, list] | None = None) -> str | None:
    """A not-yet-shown usable item for this moment: the most relevant to what is being said (words shared with
    its description), sharper items before low-resolution ones, clips first, items another reel of the run already
    uses last. With `relevant_only` the item must share words with the line; otherwise any unused item of the story
    will do. A clip counts as unused until it is on screen; after that only while it has a camera scene not shown
    yet (`shown`: the seconds of each clip already on screen)."""
    from .media_quality import rank
    said = _words(text)
    cursor = cursor or {}
    shown = shown or {}
    best, key = None, None
    for mid, m in media.items():
        if mid in avoid or m.get("blocked") or m.get("kind") not in ("image", "clip"):
            continue
        if m["kind"] == "clip":
            if mid in shown:
                if _scene_left(m, need, shown[mid]) is None:
                    continue
            elif cursor.get(mid, 0.0) + need > float(m.get("duration") or 0) + 0.05:
                continue
        elif uses.get(mid, 0) >= max_uses:
            continue
        overlap = len(said & _words(f"{m.get('shot', '')} {m.get('why', '')}"))
        if relevant_only and not overlap:
            continue
        k = (not m.get("run_reuse"), overlap, rank(m), m["kind"] == "clip", -uses.get(mid, 0))
        if key is None or k > key:
            best, key = mid, k
    return best


def _vary(plan: list[tuple], media: dict, text: str, prev: list[str], uses: dict[str, int],
          max_uses: int = 1, max_still: float = 4.0, cursor: dict[str, float] | None = None,
          shown: dict[str, list] | None = None) -> list[tuple]:
    """Every shot shows something new when the story has it: a photo already on screen becomes an unused item; a
    clip runs on into seconds not yet shown while it stays on screen (`cursor`: where each clip stopped), but once
    other items came in between it may come back only with a camera scene not shown yet (`shown`: the seconds of
    each clip already on screen) - other seconds of the same scene read as the same video. Otherwise an unused item
    takes its place. Reuse stays allowed when nothing new is left (a repeated photo back to back merges into one
    longer, continuous move). Returns (media, start, end, variant, block, trim) with trim = where a clip starts.
    `prev` = media of the shots already placed."""
    cursor = {} if cursor is None else cursor
    shown = {} if shown is None else shown
    out: list[tuple] = []

    def place(mid, b0, b1, v, block):
        m = media.get(mid)
        trim = None
        last = out[-1][0] if out else (prev[-1] if prev else None)
        if m and m.get("kind") == "clip":
            clip_len = float(m.get("duration") or 8)
            jump = _scene_left(m, b1 - b0, shown[mid]) if mid in shown and mid != last else None
            pos = jump if jump is not None else cursor.get(mid, 0.0)
            if pos + (b1 - b0) > clip_len + 0.05:
                pos = 0.0  # the footage is used up and nothing new is left: start it again
            trim = _clean_trim(m, clip_len, b1 - b0, min(pos, max(0.0, clip_len - (b1 - b0))))
            cursor[mid] = round(trim + (b1 - b0), 3)
            shown.setdefault(mid, []).append((trim, trim + (b1 - b0)))
        if mid != last:
            uses[mid] = uses.get(mid, 0) + 1
        out.append((mid, b0, b1, v, block, trim))

    for mid, b0, b1, v, block in plan:
        m = media.get(mid)
        last = out[-1][0] if out else (prev[-1] if prev else None)
        need = b1 - b0
        if not m or m.get("kind") not in ("image", "clip"):
            out.append((mid, b0, b1, v, block, None))
            continue
        if m["kind"] == "clip":
            if mid in shown and mid != last:   # coming back after other items: only with a new camera scene
                fresh = _scene_left(m, need, shown[mid]) is not None
            else:
                fresh = cursor.get(mid, 0.0) + need <= float(m.get("duration") or 8) + 0.05
        else:
            fresh = uses.get(mid, 0) == 0
        if fresh:
            place(mid, b0, b1, v, block)
            continue
        recent = {x[0] for x in out[-2:]} | set(prev[-2:]) | {mid}
        # the first shot of a block is the planner's pick for these words: swap it only for a relevant item;
        # the extra shots a long stretch is split into may take any unused item of the story
        alt = _alternate(media, text, recent, uses, max_uses, cursor, need, relevant_only=v == 0, shown=shown) or \
            (_alternate(media, text, recent, uses, max_uses, cursor, need, relevant_only=False, shown=shown)
             if v else None)
        if alt:
            place(alt, b0, b1, 0, 1)
            continue
        if mid == last and m["kind"] == "image" and out and b1 - out[-1][1] <= max_still:
            p = out[-1]
            out[-1] = (p[0], p[1], b1, p[3], max(1, p[4] - 1), p[5])
            continue
        place(mid, b0, b1, v, block)
    return out


def _fresh(story: Story, hours: float) -> bool:
    d = read_json(story.p("dossier.json"), {}) or {}
    ids = {x["id"] for x in d.get("sources", [])}
    newest = None
    for src in articles.sources(story):
        if src["id"] not in ids or not src.get("published"):
            continue
        try:
            t = datetime.fromisoformat(str(src["published"]).replace("Z", "+00:00"))
        except ValueError:
            continue
        t = t if t.tzinfo else t.replace(tzinfo=timezone.utc)
        newest = t if newest is None or t > newest else newest
    run = read_json(story.run_dir / "run.json", {}) or {}
    try:
        ref = datetime.fromisoformat(str(run.get("created", "")).replace("Z", "+00:00"))
    except ValueError:
        ref = datetime.now(timezone.utc)
    return bool(newest and (ref - newest).total_seconds() <= hours * 3600)


def speech_spans(ws: list[dict], gap: float = 0.35) -> list[list[float]]:
    spans: list[list[float]] = []
    for w in ws:
        if spans and w["start"] - spans[-1][1] <= gap:
            spans[-1][1] = w["end"]
        else:
            spans.append([w["start"], w["end"]])
    return [[round(a, 3), round(b, 3)] for a, b in spans]


# ------------------------------------------------------------------ say/show: word-anchored visuals
def _tok(t: str) -> str:
    return re.sub(r"[^\w]+", "", str(t).lower())


def anchor_time(ws: list[dict], seg: int, anchor: str | None, default: float) -> float:
    """When the narration says `anchor` (a word or phrase), searching this segment first, then the whole
    script. Falls back to `default` when the phrase isn't spoken."""
    want = [_tok(x) for x in str(anchor or "").split() if _tok(x)]
    if not want:
        return default
    for pool in ([w for w in ws if w["seg"] == seg], ws):
        toks = [_tok(w["text"]) for w in pool]
        for i in range(len(pool) - len(want) + 1):
            if all(toks[i + j] == want[j] or toks[i + j].rstrip("s") == want[j].rstrip("s") for j in range(len(want))):
                return float(pool[i]["start"])
    return default


def resolve_visuals(script: dict, ws: list[dict], seg_bounds: list[tuple[float, float]], narration_end: float) -> list[dict]:
    """Script `visuals` (per segment) -> timed overlays. Each visual appears when its anchor is spoken and stays
    until the next visual starts (or its segment ends, at least 2 s); items inside it appear on their own anchors."""
    out = []
    for i, g in enumerate(script["segments"]):
        s0, s1 = seg_bounds[i]
        for v in g.get("visuals") or []:
            at = max(s0, anchor_time(ws, i, v.get("anchor"), s0) - 0.15)
            items = []
            for k, it in enumerate(v.get("items") or []):
                t = anchor_time(ws, i, it.get("anchor"), at + 0.35 * k) - 0.1
                items.append({**{x: y for x, y in it.items() if x != "anchor"}, "at": round(max(at, t), 3)})
            out.append({"type": v.get("type", "list"), "title": v.get("title", ""), "text": v.get("text", ""),
                        "items": items, "start": round(at, 3), "seg": i, "segEnd": round(s1, 3)})
    out.sort(key=lambda x: x["start"])
    for j, v in enumerate(out):
        nxt = out[j + 1]["start"] if j + 1 < len(out) else narration_end
        v["end"] = round(min(narration_end, max(min(nxt, max(v["segEnd"], v["start"] + 2.0)), v["start"] + 1.2)), 3)
        v.pop("segEnd")
    return out


def cue_bounds(g: dict, i: int, ws: list[dict], start: float, end: float) -> list[tuple[str, float, float]] | None:
    """`cues` [{"media": "m04", "anchor": "iPhone"}] -> (media, from, to): cut to each item when it is named."""
    cues = g.get("cues")
    if not cues:
        return None
    times = [(c["media"], start if j == 0 else min(end - 0.6, max(start + 0.6, anchor_time(ws, i, c.get("anchor"), start) - 0.1)))
             for j, c in enumerate(cues)]
    times.sort(key=lambda x: x[1])
    return [(m, t, times[j + 1][1] if j + 1 < len(times) else end) for j, (m, t) in enumerate(times) if
            (times[j + 1][1] if j + 1 < len(times) else end) - t > 0.3]


def _ensure_masks(story: Story, media: dict) -> None:
    """Burned-in text boxes for clips analysed before text masks existed (stories re-run from a later stage)."""
    if not load_settings().get("render.blur_source_text", True):
        return
    from .media_analysis import TEXT_MASKS_V, text_masks
    todo = [m for m in media.values() if m.get("kind") == "clip" and m.get("masks_v") != TEXT_MASKS_V
            and not m.get("blocked") and story.p(m["path"]).exists()]
    if not todo:
        return
    for m in todo:
        try:
            m["masks"] = text_masks(story.p(m["path"]))
        except Exception:  # noqa: BLE001 - an enhancement, never a blocker
            m["masks"] = []
        m["masks_v"] = TEXT_MASKS_V
    idx = read_json(story.p("media_index.json"), []) or []
    for row in idx:
        if row.get("id") in media and "masks" in media[row["id"]]:
            row["masks"] = media[row["id"]]["masks"]
            row["masks_v"] = media[row["id"]].get("masks_v")
    write_json(story.p("media_index.json"), idx)


def _picture_fx(sh: dict, m: dict | None, s) -> None:
    """Effects the template applies to the picture (@remotion/effects): the source's own burned-in text blurred
    (subtitles, graphics, name straps that would compete with ours) and a lift for dark items. Charts and
    screenshots keep their text: it is what they show."""
    if not m:
        return
    shows_text = m.get("graphic") or (m.get("check") or {}).get("category") in ("chart", "screenshot", "document")
    if sh.get("kind") == "video" and m.get("masks") and not shows_text and s.get("render.blur_source_text", True):
        t0 = float(sh.get("trim") or 0)
        t1 = t0 + float(sh["end"] - sh["start"]) + 0.5
        ms = [mk for mk in m["masks"] if sh.get("loop") or (mk["from"] < t1 and t0 < mk["to"])]
        if ms:
            sh["masks"] = ms
    lu = m.get("luma")
    below = float(s.get("render.lift_below", 90))
    if lu is not None and float(lu) < below and not shows_text:
        # p90 brightness under `below`: brighten towards ~150 by at most 1.5 stops, and open the shadows
        sh["grade"] = {"exposure": round(min(1.5, max(0.2, math.log2(150 / max(20.0, float(lu))))), 2),
                       "shadows": 0.3}


def _labels(g: dict, i: int, blocks: list[tuple], shots: list[dict], media: dict, event) -> list[str]:
    """Lower thirds the director asked for (video.json shot "label"): shown while that item is on screen (the
    timeline may have swapped part of the block for another item: the label stops where its item does). Old
    footage gets "File"."""
    from .gates import is_stale
    from .video import LABEL_MIN_S
    warns = []
    cues = g.get("cues") or []
    for k, cue in enumerate(cues):
        lb = cue.get("label")
        if not lb:
            continue
        nth = sum(1 for c in cues[:k] if c["media"] == cue["media"])
        same = [b for b in blocks if b[0] == cue["media"]]
        if nth >= len(same):
            continue
        mid, b0, b1 = same[nth]
        run = [sh for sh in shots if sh["seg"] == i and b0 - 0.01 <= sh["start"] < b1 - 0.01]
        keep = []
        for sh in run:
            if sh.get("media") != mid:
                break
            keep.append(sh)
        if not keep:
            continue
        at, until = keep[0]["start"] + 0.15, keep[-1]["end"] - 0.1
        if until - at < LABEL_MIN_S - 0.25:
            warns.append(f"segment {i + 1}: label for {mid} dropped: the item is on screen under {LABEL_MIN_S:.1f} s")
            continue
        m = media.get(mid) or {}
        stale = is_stale(m, event)
        kind = "image" if m.get("kind") == "image" else "video"
        if lb.get("name"):
            sub = str(lb.get("role") or "").strip()
            if stale:
                sub = f"{sub} · File" if sub else "File"
            label = {"kind": "person", "title": str(lb["name"]).strip(), "sub": sub}
        else:
            sub = str(lb.get("detail") or "").strip()
            if stale:
                sub = f"{sub} · File" if sub else ("File photo" if kind == "image" else "File footage")
            label = {"kind": "place", "title": str(lb["place"]).strip(), "sub": sub}
        keep[0]["label"] = {**label, "at": round(at, 3), "until": round(until, 3)}
    return warns


def _file_tags(shots: list[dict], script: dict, media: dict, event) -> None:
    """Archive footage (uploaded before the event, or called stale/FILE by the checker) under a line that describes
    the event gets a small "File footage" / "File photo" lower third the first time it is shown, unless the
    director labelled it (a person/place label then says "File" itself). News channels do the same: the picture
    is honest about not being the event."""
    from .gates import is_stale
    from .video import LABEL_MIN_S
    segs = script.get("segments") or []
    roles = [g.get("role") for g in segs]
    hook_i = roles.index("hook") if "hook" in roles else 0
    hook_facts = set((segs[hook_i].get("facts") or []) if segs else [])
    event_segs = {hook_i} | {i for i, g in enumerate(segs) if hook_facts & set(g.get("facts") or [])}
    tagged: set[str] = set()
    k = 0
    while k < len(shots):
        run = [shots[k]]
        while k + len(run) < len(shots) and shots[k + len(run)].get("media") == run[0].get("media"):
            run.append(shots[k + len(run)])
        k += len(run)
        sh, mid = run[0], run[0].get("media")
        m = media.get(mid)
        if not m or sh.get("kind") not in ("image", "video") or mid in tagged or sh["seg"] not in event_segs:
            continue
        if not (m.get("file_only") or is_stale(m, event)) or any(x.get("label") for x in run):
            continue
        at, until = run[0]["start"] + 0.15, run[-1]["end"] - 0.1
        if until - at < LABEL_MIN_S - 0.25:
            continue
        sh["label"] = {"kind": "tag", "title": "File photo" if m.get("kind") == "image" else "File footage",
                       "sub": "", "at": round(at, 3), "until": round(until, 3)}
        tagged.add(mid)


def _merge_maps(shots: list[dict], script: dict, ws: list[dict], story: Story, warnings: list[str]) -> list[dict]:
    """Back-to-back map shots (one per segment) become one map shot whose camera moves between the segments'
    places; the places pop in when they are spoken."""
    from . import maps
    out: list[dict] = []
    k = 0
    while k < len(shots):
        if shots[k].get("kind") != "map":
            out.append(shots[k])
            k += 1
            continue
        group = [shots[k]]
        while k + len(group) < len(shots) and shots[k + len(group)].get("kind") == "map":
            group.append(shots[k + len(group)])
        k += len(group)
        parts = []
        for sh in group:
            g = script["segments"][sh["seg"]]
            mp = g.get("map") or {}
            times = {}
            for j, p in enumerate(mp.get("places") or []):
                t = anchor_time(ws, sh["seg"], p.get("anchor") or p.get("name"), sh["start"] + 0.3)
                times[j] = min(sh["end"] - 0.3, max(sh["start"] + 0.1, t))
            parts.append({"start": sh["start"], "end": sh["end"], "map": mp, "times": times})
        try:
            spec = maps.build(parts, story.dir)
        except Exception as e:  # noqa: BLE001 - no network and nothing cached: a plain card instead
            spec = {"cams": []}
            warnings.append(f"map could not be built ({str(e)[:80]})")
        first = group[0]
        merged = {**first, "end": group[-1]["end"], "map": spec}
        if not spec.get("cams"):
            warnings.append("map: none of its places could be found; showing a plain card")
            merged.update(kind="card", media="card", map=None)
        out.append(merged)
    return out


def build_timeline(story: Story) -> dict:
    s = load_settings()
    fps = int(s.get("render.fps", 30))
    from .video import apply_video, cards_enabled, labels_enabled, plan_context
    script = apply_video(read_json(story.p("script.json")), read_json(story.p("video.json"), None),
                         cards_enabled(story))
    voice = read_json(story.p("audio", "words.json"))
    dossier = read_json(story.p("dossier.json"), {}) or {}
    media = {m["id"]: m for m in read_json(story.p("media_index.json"), []) or []}
    _ensure_masks(story, media)
    run = read_json(story.run_dir / "run.json", {}) or {}
    theme = story_theme(story.spec)
    ws = voice["words"]
    narration_end = voice["duration"]
    total = narration_end + float(s.get("render.tail_s", 1.6))
    max_shot = float(s.get("render.max_shot_s", 3.2))
    captions = caption_chunks(ws)
    style = str(s.get("render.style", "plain"))
    clean = caption_style(s) == "clean"
    stat_lo = capfx.stat_low(style) if clean else STAT_LOW

    seg_starts = []
    for i, _ in enumerate(script["segments"]):
        first = next((w["start"] for w in ws if w["seg"] == i), None)
        seg_starts.append(0.0 if i == 0 else (max(seg_starts[-1], first - 0.05) if first is not None
                                              else seg_starts[-1]))
    segments, shots, warnings = [], [], []
    uses: dict[str, int] = {}
    clip_pos: dict[str, float] = {}  # seconds of each clip already on screen: later shots continue from there
    clip_shown: dict[str, list] = {}  # (from, to) seconds of each clip on screen: a clip returns only with a new scene
    for i, g in enumerate(script["segments"]):
        start = seg_starts[i]
        end = seg_starts[i + 1] if i + 1 < len(seg_starts) else narration_end + 0.2
        ids = g.get("media") if isinstance(g.get("media"), list) else [g.get("media")]
        ids = [x for x in ids if x] or ["card"]
        cue_blocks = cue_bounds(g, i, ws, start, end)
        if cue_blocks:  # say/show scripts: cut to each item when the narration names it
            plan = []
            for mid, b0, b1 in cue_blocks:
                # a map is one continuous shot (its camera moves and places pop in), never split
                n = 1 if mid == "map" else max(1, math.ceil((b1 - b0) / max_shot))
                plan += [(mid, b0 + (b1 - b0) * j / n, b0 + (b1 - b0) * (j + 1) / n, j, n) for j in range(n)]
        else:
            k = max(len(ids), math.ceil(max(end - start, 0.1) / max_shot))
            cands = [c["start"] for c in captions if start + 0.5 < c["start"] < end - 0.5]
            bounds = [start] + _cuts(start, end, k, cands, max_len=max_shot) + [end]
            owner = [ids[min(len(ids) - 1, j * len(ids) // k)] for j in range(k)]  # contiguous blocks per id
            plan = [(owner[j], bounds[j], bounds[j + 1], owner[:j].count(owner[j]), owner.count(owner[j]))
                    for j in range(k)]
        plan = _vary(plan, media, f"{g.get('onscreen', '')} {g['text']}", [sh["media"] for sh in shots], uses,
                     max_uses=int(s.get("render.max_photo_uses", 1)),
                     max_still=min(float(s.get("render.max_still_s", 4.0)), float(s.get("render.qc_max_shot_s", 4.0))),
                     cursor=clip_pos, shown=clip_shown)
        for j, (mid, b0, b1, v, block, trim) in enumerate(plan):
            into = (g.get("transition") or "fade") if j == 0 and i > 0 else ("cut" if j else "none")
            if mid == "map":
                shots.append({"kind": "map", "src": None, "credit": "", "media": "map", "map": None,
                              "start": round(b0, 3), "end": round(b1, 3), "seg": i, "transition": into})
                continue
            sh = _variant(media.get(mid) if mid != "card" else None, v, len(shots), b1 - b0, block,
                          cap=float(s.get("render.max_upscale", 2.5)),
                          contain_at=float(s.get("render.contain_upscale", 3.2)),
                          stack_on=bool(s.get("render.stack", True)),
                          face_target=float(s.get("render.clip_face_height", 0.15)), trim_at=trim)
            if sh.get("fit") == "contain" and isinstance(g.get("stat"), dict):
                sh["compact"] = True  # keep the whole chart above the stat card
                if sh.get("view"):
                    sh["view"] = list(COMPACT_VIEW)
            sh.update({"start": round(b0, 3), "end": round(b1, 3), "seg": i, "media": mid, "transition": into})
            _picture_fx(sh, media.get(mid), s)
            for z in sh.pop("faceWarnings", []):
                warnings.append(f"segment {i + 1} shot {j + 1} ({mid}): a face may sit under the {z}")
            shots.append(sh)
        if labels_enabled():
            warnings += _labels(g, i, cue_blocks or [], shots, media, plan_context(story)["event"])
        seg = {"role": g["role"], "start": round(start, 3), "end": round(end, 3),
               "onscreen": g.get("onscreen", "").replace('"', "").replace("\u201c", "").replace("\u201d", ""),
               "text": g["text"]}
        seg["onscreenPlain"] = g.get("onscreen_plain") or plain_case(seg["onscreen"], " ".join(x["text"] for x in script["segments"]))
        if g.get("highlight"):
            seg["highlight"] = str(g["highlight"])
        if isinstance(g.get("stat"), dict):
            seg["stat"] = {"value": str(g["stat"].get("value", "")), "label": str(g["stat"].get("label", "")),
                           "direction": g["stat"].get("direction", "none"),
                           "at": round(min(end - 0.8, start + 0.35), 3)}
            under = [sh for sh in shots if sh["seg"] == i and sh["end"] > seg["stat"]["at"]]
            if any(_has_face(media.get(sh["media"]), sh) for sh in under):
                seg["stat"]["top"] = stat_lo  # faces sit where the stat card goes: put it lower
        segments.append(seg)
    shots[-1]["end"] = round(total, 3)  # the last shot runs on under the closing card
    shots = _merge_maps(shots, script, ws, story, warnings)
    if labels_enabled() and s.get("video.file_tags", True):
        _file_tags(shots, script, media, plan_context(story)["event"])
    seg_bounds = [(sg["start"], sg["end"]) for sg in segments]
    visuals = resolve_visuals(script, ws, seg_bounds, narration_end)

    themes = s.get("brand.themes", {}) or {}
    th = themes.get(theme) if isinstance(themes.get(theme), dict) else {}
    brand = {k: v for k, v in (s.get("brand", {}) or {}).items() if k != "themes"}
    brand.update({k: v for k, v in th.items() if k in ("accent", "accent_text")})
    outlets = []
    for x in dossier.get("sources", []):
        o = x.get("outlet") or x.get("outlet_key")
        if o and o not in outlets:
            outlets.append(o)
    audio = stage_audio(story.dir, theme)
    sfx_scale = float(s.get("audio.sfx_volume", 0.25)) / 0.35
    sfx = []
    if audio.get("sfx"):
        if s.get("audio.sfx_on_cuts", False):
            sfx += [{"at": sh["start"] - 0.12, "src": audio["sfx"]["whoosh"],
                     "volume": 0.55 if sh["transition"] == "fade" else 0.3} for sh in shots[1:]]
        sfx += [{"at": seg["stat"]["at"], "src": audio["sfx"]["pop"], "volume": 0.6}
                for seg in segments if seg.get("stat")]
        if s.get("audio.sfx_on_end", False):
            sfx.append({"at": narration_end + 0.05, "src": audio["sfx"]["whoosh"], "volume": 0.5})
    if style == "plain":  # calmer phrase captions: up to ~6 words / 34 characters per line
        captions = caption_chunks(ws, max_words=6, max_chars=34)
    badge = "JUST IN" if _fresh(story, float(s.get("render.fresh_hours", 6))) else ""
    if clean:  # placed per line: under the chin, above the head, or under a letterboxed picture
        captions, cap_warn = capfx.layout(captions, shots, media, segments, visuals, fps, story.dir, style, badge)
        warnings = [w for w in warnings if not w.endswith("under the captions")] + cap_warn
    tl = {
        "version": 2, "fps": fps, "width": W, "height": H, "style": style,
        "captionStyle": "clean" if clean else "classic",
        "showCredits": bool(s.get("render.credits", False)), "punch": float(s.get("render.cut_punch", 1.015)),
        "durationInFrames": int(math.ceil(total * fps)), "duration": round(total, 3),
        "narrationEnd": round(narration_end, 3), "theme": theme, "brand": brand,
        "kicker": th.get("label") or str(run.get("area", "")).upper()[:24],
        "kickerLabel": (lambda k: k if len(k) <= 3 else k.capitalize())(
            th.get("label") or str(run.get("area", "")))[:24],
        "badge": badge,
        "title": script.get("title") or dossier.get("headline", ""),
        "audio": voice["audio"], "segments": segments, "shots": shots, "captions": captions, "visuals": visuals,
        "speech": speech_spans(ws),
        "music": ({"src": audio["music"]["src"], "label": audio["music"]["label"],
                   "volume": float(s.get("audio.music_volume", 0.30)), "duck": float(s.get("audio.music_duck", 0.12)),
                   "ramp": float(s.get("audio.music_ramp_s", 0.25)), "tail": float(s.get("audio.music_tail", 1.4))}
                  if audio.get("music") else None),
        "sfx": [{**x, "at": round(x["at"], 3), "volume": round(x["volume"] * sfx_scale, 3)} for x in sfx if x["at"] >= 0],
        "sourcesLine": ("Sources: " + ", ".join(outlets[:3]) if outlets and s.get("render.sources_on_screen", False)
                        else ""),
        "warnings": warnings,
    }
    from .gates import cover_pick
    from .video import plan_context
    tl["cover"] = cover_pick(tl, media, plan_context(story)["markets"])
    write_json(story.p("timeline.json"), tl)
    return tl
