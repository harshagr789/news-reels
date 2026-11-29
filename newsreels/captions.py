"""Clean subtitles for news reels (render.caption_style: clean): where each caption goes and whether it needs a
soft dark backing. Ported from clip-reels (clipreels/clips.py caption_tops / caption_backing), extended for what
a news reel has on screen besides the picture: the headline near the top, stat cards and visual panels.

Look (remotion/src/CleanCaption.tsx): Libre Franklin 700, 52 px, white with a 9 px dark outline and a soft
shadow, centred in 940 px, no box. Placement (px of the 1920 height):
- default: the block's bottom edge at CAPTION_BOTTOM (1540), above the platforms' post caption and buttons;
- whole-frame (letterboxed, "contain") shots: LETTERBOX_GAP (80) px under the picture, on the blurred fill;
- a face reaching that low: 40 px above the top of the face, if that stays below TAG_ZONE (330) and clear of the
  headline, a stat card and visual panels; else low anyway (a line over the chin beats one over the mouth).
Backing: measured on the source pixels behind each line as the reel shows them (crop, zoom, the Shade gradient);
dark (< 80/255) and cluttered (edge share >= 0.10) lines get it, decided per camera shot (>= half -> all)."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from .config import ROOT

W, H = 1080, 1920
FONT_PX = 52
LINE_H = FONT_PX * 1.42
BLOCK_PAD = 14
SIDE = 70
TEXT_W = W - 2 * SIDE           # 940
BACKING_PAD_X = 20               # the backing's side padding takes room on each line
CAPTION_BOTTOM = 1540            # lowest subtitle edge: Instagram/Facebook cover the bottom ~20%
TAG_ZONE = 330                   # the brand/channel tag sits above this
FACE_PAD = 24                    # a face's lowest point + this must stay above the subtitle
ABOVE_GAP = 40                   # subtitle bottom this far above the top of a face
LETTERBOX_GAP = 80               # subtitle top this far under a whole-frame picture
CLEAR = 16                       # gap to other text (headline, stat card, visual panel)
MIN_FACE_PX = 60                 # smaller faces (crowds, background) don't move the subtitle
BACKING_EDGES, BACKING_DARK = 0.10, 80
PLAIN_EDGES = BACKING_EDGES / 2  # below this the background is plain: never a backing
FONT_FILE = ROOT / "remotion" / "src" / "fonts" / "LibreFranklin-VariableFont_wght.ttf"

# Other text on screen (NewsReel.tsx / Plain.tsx), per render.style
HEADLINE = {"plain": {"top": 210, "width": 860, "size": (82, 72, 72), "lh": 1.14, "badge": 48, "factor": 1.08,
                      "word_extra": 0},
            "bold": {"top": 230, "width": 900, "size": (118, 100, 92), "lh": 1.12 * 1.0, "badge": 71,
                     "factor": 0.62, "word_extra": 22, "line_extra": 10}}
STAT_H = {"plain": 186, "bold": 262}   # stat card height (value, label, padding)
VISUAL_ZONE = (470, 1200)              # visual panels (Visuals.tsx PANEL_TOP and below)
LABEL_ZONE = (1190, 1335)              # lower-third labels (NewsReel.tsx LABEL_TOP, Name/Location Lower Third)
# Shade gradient over every shot (NewsReel.tsx): (position 0-1 of the height, black alpha)
SHADE = [(0.0, 0.72), (0.26, 0.25), (0.40, 0.0), (0.52, 0.05), (0.70, 0.6), (1.0, 0.82)]


def block_h(lines: int) -> float:
    return lines * LINE_H + BLOCK_PAD


def stat_low(style: str) -> int:
    """Stat card top when faces fill the middle of the frame: above a two-line subtitle at the bottom."""
    return int(CAPTION_BOTTOM - block_h(2) - CLEAR - STAT_H.get(style, STAT_H["plain"]))


def text_of(c: dict) -> str:
    return " ".join(w["text"] for w in c["words"])


@lru_cache(maxsize=4)
def _font(weight: int = 700, size: int = FONT_PX):
    """The font at 10x the size: Pillow's basic layout rounds each advance to whole pixels, which at 52 px
    over-measures a line by ~2% against the browser."""
    try:
        from PIL import ImageFont
        f = ImageFont.truetype(str(FONT_FILE), size * 10)
        try:
            f.set_variation_by_axes([weight])
        except Exception:  # noqa: BLE001 - a static font file
            pass
        return f
    except Exception:  # noqa: BLE001 - no Pillow / font: estimate from the character count
        return None


def text_width(text: str, weight: int = 700, size: int = FONT_PX) -> float:
    f = _font(weight, size)
    return float(f.getlength(text)) / 10 if f else len(text) * size * 0.55


def wrap(text: str, width: float = TEXT_W, weight: int = 700, size: int = FONT_PX, factor: float = 1.0,
         word_extra: float = 0.0) -> list[str]:
    """Greedy line breaks (as many lines as the browser makes; text-wrap: balance only evens them out)."""
    lines: list[str] = []
    for w in text.split():
        if lines:
            cand = lines[-1] + " " + w
            n = len(cand.split())
            if text_width(cand, weight, size) * factor + word_extra * n <= width:
                lines[-1] = cand
                continue
        lines.append(w)
    return lines or [""]


def caption_lines(text: str, backing: bool = False) -> list[str]:
    return wrap(text, TEXT_W - (2 * BACKING_PAD_X if backing else 0))


def split_long(captions: list[dict], max_lines: int = 2) -> list[dict]:
    """Chunks that would wrap to more than `max_lines` lines are split in two (by words), repeatedly."""
    out: list[dict] = []
    todo = list(captions)
    while todo:
        c = todo.pop(0)
        ws = c["words"]
        if len(ws) < 2 or len(caption_lines(text_of(c))) <= max_lines:
            out.append(c)
            continue
        total = sum(len(w["text"]) + 1 for w in ws)
        acc, k = 0, 1
        for i, w in enumerate(ws[:-1]):
            acc += len(w["text"]) + 1
            if acc >= total / 2:
                k = i + 1
                break
        a, b = ws[:k], ws[k:]
        todo[:0] = [{**c, "end": b[0]["start"], "words": a}, {**c, "start": b[0]["start"], "words": b}]
    return out


# ------------------------------------------------------------------ geometry (mirrors NewsReel.tsx)
def _clamp_axis(c: float, lo: float, hi: float, half: float) -> float:
    return (lo + hi) / 2 if hi - lo <= 2 * half else min(hi - half, max(lo + half, c))


def cover_place(px, box, v, cam, zoom: float) -> list[float]:
    """Where the whole source sits (left, top, width, height in output px) in a cover view v = [x, y, w, h]
    (coverPlace in NewsReel.tsx)."""
    w, h = px
    s = max(v[2] / max(1e-6, (box[2] - box[0]) * w), v[3] / max(1e-6, (box[3] - box[1]) * h)) * zoom
    hw, hh = v[2] / 2 / s / w, v[3] / 2 / s / h
    cx = _clamp_axis(cam[0], box[0], box[2], hw)
    cy = _clamp_axis(cam[1], box[1], box[3], hh)
    return [v[0] + v[2] / 2 - cx * w * s, v[1] + v[3] / 2 - cy * h * s, w * s, h * s]


def _seq_len(shots: list[dict], i: int, fps: float) -> float:
    """Seconds of the shot's Sequence (it overlaps the next shot by the cross-fade)."""
    nxt = shots[i + 1] if i + 1 < len(shots) else None
    return shots[i]["end"] - shots[i]["start"] + (6 / fps if nxt and nxt.get("transition") == "fade" else 0)


def _progress(shots: list[dict], i: int, t: float, fps: float) -> float:
    sh = shots[i]
    return min(1.0, max(0.0, (t - sh["start"]) / max(_seq_len(shots, i, fps), 20 / fps)))


def _zoom(sh: dict, p: float) -> float:
    z0, z1 = (sh.get("zoom") or [1.0, 1.08])[:2]
    return z0 + (z1 - z0) * p


def src_time(sh: dict, t: float, fps: float) -> float:
    """The clip's own time at reel time t (the track is keyed in source seconds)."""
    trim = float(sh.get("trim") or 0)
    el = max(0.0, t - sh["start"])
    if sh.get("loop"):
        n = max(15, round((float(sh.get("clipLen") or 10) - trim) * fps)) / fps
        el = el % n
    return trim + el


def _track_at(track, t: float) -> tuple[float, float]:
    from .reframe import track_at
    return track_at(track, t)


def views(sh: dict, m: dict | None, shots: list[dict], i: int, t: float, fps: float) -> list[dict]:
    """What the shot shows at reel time t: [{"clip": [x, y, w, h] visible area (px), "place": [left, top, w, h]
    of the whole source (px), "contain": bool}]. Empty for cards."""
    if sh.get("kind") == "card" or not sh.get("src"):
        return []
    p = _progress(shots, i, t, fps)
    z = _zoom(sh, p)
    video = sh.get("kind") == "video"
    px = sh.get("px")
    if px:
        box = sh.get("box") or [0, 0, 1, 1]
        if sh.get("fit") == "stack" and len(sh.get("panels") or []) >= 2:
            return [{"clip": [0, k * 960, W, 960], "contain": False,
                     "place": cover_place(px, box, [0, k * 960, W, 960], pn["cam"], pn["zoom"] * z)}
                    for k, pn in enumerate(sh["panels"][:2])]
        if sh.get("fit") == "contain":
            vx, vy, vw, vh = sh.get("view") or [0, 470, 1080, 640]
            bw, bh = (box[2] - box[0]) * px[0], (box[3] - box[1]) * px[1]
            s = min(vw / bw, vh / bh) * z
            pw, ph = bw * s, bh * s
            left, top = vx + (vw - pw) / 2, vy + (vh - ph) / 2
            return [{"clip": [left, top, pw, ph], "contain": True,
                     "place": [left - box[0] * px[0] * s, top - box[1] * px[1] * s, px[0] * s, px[1] * s]}]
        if video and sh.get("track"):
            cam = _track_at(sh["track"], src_time(sh, t, fps))
        elif sh.get("cam"):
            a, b = sh["cam"]
            cam = (a[0] + (b[0] - a[0]) * p, a[1] + (b[1] - a[1]) * p)
        else:
            cam = (0.5, 0.5)
        return [{"clip": [0, 0, W, H], "contain": False, "place": cover_place(px, box, [0, 0, W, H], cam, z)}]
    # older timelines: CSS object-fit with object-position and a scale transform
    a = float((m or {}).get("aspect") or 16 / 9)
    if sh.get("fit") == "contain":
        if video:
            pw, ph = W, W / a
            if ph > H:
                pw, ph = H * a, H
            pw, ph = pw * z, ph * z
            left, top = (W - pw) / 2, (H - ph) / 2
        else:
            bx, by, bw, bh = (90, 500, 900, 290) if sh.get("compact") else (40, 500, 1000, 600)
            nw, nh = (m or {}).get("width") or 0, (m or {}).get("height") or 0
            if nw and nh:  # an <Img> with max-width/max-height: shrunk to fit, never enlarged
                s = min(bw / nw, bh / nh, 1.0)
                pw, ph = nw * s * z, nh * s * z
            else:
                s = min(bw / a, bh)
                pw, ph = s * a * z, s * z
            left, top = bx + (bw - pw) / 2, by + (bh - ph) / 2
        return [{"clip": [left, top, pw, ph], "contain": True, "place": [left, top, pw, ph]}]
    wi, hi = (H * a, H) if a >= W / H else (W, W / a)
    posx, posy = sh.get("pos") or [0.5, 0.5]
    if sh.get("panX"):
        posx = sh["panX"][0] + (sh["panX"][1] - sh["panX"][0]) * p
    ox, oy = (wi - W) * posx, (hi - H) * posy
    ox0, oy0 = sh.get("origin") or [0.5, 0.5]
    cx, cy = ox0 * W, oy0 * H
    return [{"clip": [0, 0, W, H], "contain": False,
             "place": [(-ox - cx) * z + cx, (-oy - cy) * z + cy, wi * z, hi * z]}]


def _src_faces(sh: dict, m: dict | None, t: float, fps: float) -> list[list[float]]:
    """Faces [x, y, w, h] (source fractions) on screen at reel time t."""
    if not m:
        return []
    if sh.get("kind") == "video":
        st = src_time(sh, t, fps)
        cuts = [float(x) for x in m.get("cuts") or []]
        # the nearest face sample (every 0.5 s) on the same side of the source's own cuts
        near = sorted(((abs(float(ts) - st), f) for ts, f in (m.get("fs") or []) if abs(float(ts) - st) <= 0.3
                       and not any(min(st, float(ts)) < c <= max(st, float(ts)) for c in cuts)),
                      key=lambda x: x[0])
        return [list(f[:4]) for _, fs in near[:1] for f in fs]
    faces = [list(f[:4]) for f in m.get("faces") or []]
    keep = m.get("subject")
    if keep and sh.get("fit") == "cover" and sh.get("px"):
        faces = [f for f in faces if keep[0] - 1e-3 <= f[0] and f[0] + f[2] <= keep[2] + 1e-3]
    return faces


def faces_at(sh: dict, m: dict | None, shots: list[dict], i: int, t: float, fps: float) -> list[list[float]]:
    """Faces on screen at reel time t as output boxes [x0, y0, x1, y1] (px), clipped to what is visible."""
    out = []
    vs = views(sh, m, shots, i, t, fps)
    for f in _src_faces(sh, m, t, fps):
        for v in vs:
            l, tp, pw, ph = v["place"]
            cx, cy, cw, ch = v["clip"]
            x0, y0 = l + f[0] * pw, tp + f[1] * ph
            x1, y1 = x0 + f[2] * pw, y0 + f[3] * ph
            if y1 - y0 < MIN_FACE_PX:
                continue
            bx0, by0, bx1, by1 = max(x0, cx), max(y0, cy), min(x1, cx + cw), min(y1, cy + ch)
            if bx1 - bx0 > 0.3 * (x1 - x0) and by1 - by0 > 0.3 * (y1 - y0):
                out.append([bx0, by0, bx1, by1])
    return out


def shot_index(shots: list[dict], t: float) -> int:
    k = 0
    for i, sh in enumerate(shots):
        if sh["start"] <= t + 1e-6:
            k = i
    return k


def _samples(a: float, b: float, step: float = 0.2) -> list[float]:
    n = max(1, int((b - a) / step))
    return [a + (b - a) * j / n for j in range(n + 1)]


# ------------------------------------------------------------------ other text on screen
def headline_bottom(seg: dict, style: str, badge: str = "") -> float:
    """Where the segment's headline ends (px), estimated from its text (Inter / Anton, wrapped like the browser)."""
    st = HEADLINE["bold" if style == "bold" else "plain"]
    role = seg.get("role")
    size = st["size"][0 if role == "hook" else (2 if role == "outro" else 1)]
    text = seg.get("onscreen", "") if style == "bold" else (seg.get("onscreenPlain") or seg.get("onscreen", ""))
    if style == "bold":
        text = text.upper()
    lines = len(wrap(text, st["width"], 800, size, st["factor"], st["word_extra"])) if text.strip() else 0
    lh = size * st["lh"] + st.get("line_extra", 0)
    return st["top"] + (st["badge"] if role == "hook" and badge else 0) + lines * lh


def obstacles(c: dict, segments: list[dict], visuals: list[dict], style: str,
              badge: str, shots: list[dict] | None = None) -> list[tuple[float, float]]:
    """Vertical bands (px) other text covers while caption c is on screen."""
    out: list[tuple[float, float]] = [(0, TAG_ZONE)]
    for sh in shots or []:
        lb = sh.get("label")
        if lb and lb["at"] < c["end"] and c["start"] < lb["until"]:
            out.append(LABEL_ZONE)
    for i, g in enumerate(segments):
        if g["start"] < c["end"] and c["start"] < g["end"]:
            out.append((HEADLINE["bold" if style == "bold" else "plain"]["top"],
                        headline_bottom(g, style, badge if i == 0 else "")))
            st = g.get("stat")
            if st and st["at"] < c["end"] and c["start"] < g["end"]:
                top = st.get("top") or (800 if style == "bold" else 820)
                out.append((top, top + STAT_H.get(style, STAT_H["plain"])))
    for v in visuals or []:
        if v["start"] < c["end"] and c["start"] < v["end"]:
            out.append(VISUAL_ZONE)
    return out


def _clear(top: float, h: float, bands) -> bool:
    return all(top + h <= a - CLEAR or top >= b + CLEAR for a, b in bands)


# ------------------------------------------------------------------ placement
def place(captions: list[dict], shots: list[dict], media: dict, segments: list[dict], visuals: list[dict],
          fps: float, style: str = "plain", badge: str = "") -> list[str]:
    """Sets each caption's `top` (px) and `lines`; returns warnings for captions left over a face."""
    warnings = []
    for n, c in enumerate(captions):
        text = text_of(c)
        lines = caption_lines(text)
        h = block_h(len(lines))
        tw = max(text_width(x) for x in lines)
        x0, x1 = W / 2 - tw / 2, W / 2 + tw / 2
        low = CAPTION_BOTTOM - h
        bands = obstacles(c, segments, visuals, style, badge, shots)
        mid = (c["start"] + c["end"]) / 2
        si = shot_index(shots, mid)
        pref, anchor = low, "low"
        vs = views(shots[si], media.get(shots[si].get("media")), shots, si, mid, fps) if shots else []
        if vs and all(v["contain"] for v in vs):
            # the whole picture over a blurred copy: under the picture, at its largest (end of the zoom)
            bottom = max(v["clip"][1] + v["clip"][3] for t in (shots[si]["start"], shots[si]["end"])
                         for v in views(shots[si], media.get(shots[si].get("media")), shots, si, t, fps))
            under = bottom + LETTERBOX_GAP
            if under + h <= CAPTION_BOTTOM and _clear(under, h, bands):
                pref, anchor = under, "letterbox"
        faces = []
        # the moments the caption is on screen (not its first/last instant: that is the cut to the next line)
        a, b = c["start"], c["end"]
        if b - a > 0.3:
            a, b = a + 0.1, b - 0.1
        for t in _samples(a, b):
            j = shot_index(shots, t)
            if j < len(shots):
                faces += [f for f in faces_at(shots[j], media.get(shots[j].get("media")), shots, j, t, fps)
                          if min(f[2], x1) - max(f[0], x0) > 0.25 * (f[2] - f[0])]  # under the text, not beside
        hit = [f for f in faces if f[3] + FACE_PAD > pref and f[1] < pref + h]
        top = pref
        if hit:
            above = min(f[1] for f in hit) - ABOVE_GAP - h
            others = [f for f in faces if f not in hit]
            if above >= TAG_ZONE and _clear(above, h, bands) and \
                    all(above + h <= f[1] or above >= f[3] for f in others):
                top, anchor = above, "above"
            else:
                warnings.append(f"caption {n + 1} ({text[:40]!r}) sits over a face: no room above the head")
        c["top"] = int(round(top))
        c["lines"] = len(lines)
        c["anchor"] = anchor
    return warnings


# ------------------------------------------------------------------ backing
def _shade(y):
    import numpy as np
    return np.interp(np.asarray(y, dtype=float) / H, [p for p, _ in SHADE], [a for _, a in SHADE])


class _Frames:
    """Gray source frames, scaled to 640 px wide (as clip-reels measures), cached per path / time."""

    def __init__(self, root: Path):
        self.root = root
        self.cache: dict = {}
        self.caps: dict = {}

    def get(self, sh: dict, st: float):
        key = (sh["src"], round(st, 1) if sh.get("kind") == "video" else 0)
        if key in self.cache:
            return self.cache[key]
        img = None
        try:
            img = self._read(sh, st)
        except Exception:  # noqa: BLE001 - a missing or unreadable file: no measurement
            img = None
        self.cache[key] = img
        return img

    def _read(self, sh: dict, st: float):
        import cv2
        import numpy as np
        path = self.root / sh["src"]
        if not path.exists():
            return None
        if sh.get("kind") == "video":
            cap = self.caps.get(path)
            if cap is None:
                cap = self.caps[path] = cv2.VideoCapture(str(path))
            cap.set(cv2.CAP_PROP_POS_MSEC, st * 1000)
            ok, fr = cap.read()
            if not ok:
                return None
            g = cv2.cvtColor(fr, cv2.COLOR_BGR2GRAY)
        else:
            from PIL import Image
            with Image.open(path) as im:
                g = np.asarray(im.convert("L"))
        hh = max(2, int(round(640 * g.shape[0] / g.shape[1])))
        return cv2.resize(g, (640, hh), interpolation=cv2.INTER_AREA)

    def close(self):
        for cap in self.caps.values():
            cap.release()


def measure(gray, v: dict, x0: float, x1: float, y0: float, y1: float):
    """(edge share, mean brightness) of the picture behind output rect [x0, x1] x [y0, y1] as the reel shows it
    (view `v`, darkened by the Shade gradient); None when the rect shows none of the picture."""
    import numpy as np
    cx, cy, cw, ch = v["clip"]
    x0, x1 = max(x0, cx), min(x1, cx + cw)
    y0, y1 = max(y0, cy), min(y1, cy + ch)
    if x1 - x0 < 8 or y1 - y0 < 8:
        return None
    gh, gw = gray.shape
    l, t, pw, ph = v["place"]
    sx0, sx1 = int(max(0, (x0 - l) / pw * gw)), int(min(gw, (x1 - l) / pw * gw))
    sy0, sy1 = int(max(0, (y0 - t) / ph * gh)), int(min(gh, (y1 - t) / ph * gh))
    if sx1 - sx0 < 2 or sy1 - sy0 < 1:
        return None
    reg = gray[sy0:sy1, sx0:sx1].astype(np.float32)
    rows_y = t + (np.arange(sy0, sy1) + 0.5) / gh * ph
    reg = reg * (1 - _shade(rows_y))[:, None]
    return float((np.abs(np.diff(reg, axis=1)) > 25).mean()), float(reg.mean())


def _cut_part(m: dict | None, st: float) -> int:
    return sum(1 for c in (m or {}).get("cuts") or [] if float(c) <= st)


def backing(captions: list[dict], shots: list[dict], media: dict, fps: float, root: Path) -> list[bool]:
    """Which captions get the soft dark backing: the picture behind the line is dark (< BACKING_DARK) and
    cluttered (edge share >= BACKING_EDGES). Decided per camera shot (a timeline shot, split at the source's own
    cuts, see per_shot). Lines on cards or on the blurred fill of whole-frame shots never get it."""
    need = [False] * len(captions)
    never = [True] * len(captions)
    groups: dict[tuple, list[int]] = {}
    frames = _Frames(Path(root))
    try:
        for n, c in enumerate(captions):
            text = text_of(c)
            lines = caption_lines(text)
            top, h = float(c.get("top", CAPTION_BOTTOM - block_h(len(lines)))), block_h(len(lines))
            tw = max(text_width(x) for x in lines) + 2 * BACKING_PAD_X
            mid = (c["start"] + c["end"]) / 2
            si = shot_index(shots, mid)
            sh = shots[si] if shots else None
            if not sh or sh.get("kind") == "card" or not sh.get("src"):
                continue
            m = media.get(sh.get("media"))
            groups.setdefault((si, _cut_part(m, src_time(sh, mid, fps)) if sh.get("kind") == "video" else 0),
                              []).append(n)
            stats = []
            a, b = max(c["start"], sh["start"]), min(c["end"], sh["end"])
            for t in sorted({a + 0.05, (a + b) / 2, max(a + 0.05, b - 0.05)}):
                vs = [v for v in views(sh, m, shots, si, t, fps) if not v["contain"]]
                if not vs:
                    continue
                gray = frames.get(sh, src_time(sh, t, fps))
                if gray is None:
                    continue
                v = min(vs, key=lambda v: abs(v["clip"][1] + v["clip"][3] / 2 - (top + h / 2)))
                r = measure(gray, v, W / 2 - tw / 2, W / 2 + tw / 2, top, top + h)
                if r:
                    stats.append(r)
            if not stats:
                continue
            edges = sum(e for e, _ in stats) / len(stats)
            mean = sum(x for _, x in stats) / len(stats)
            c["bg"] = [round(edges, 3), round(mean, 1)]
            need[n] = edges >= BACKING_EDGES and mean < BACKING_DARK
            never[n] = mean >= BACKING_DARK or edges < PLAIN_EDGES
    finally:
        frames.close()
    return per_shot(need, never, list(groups.values()))


def per_shot(need: list[bool], never: list[bool], groups: list[list[int]]) -> list[bool]:
    """One decision per camera shot, so the look doesn't flicker: when at least half of its lines need the backing,
    its lines get it (except those over a bright or plain background); otherwise none do."""
    out = [False] * len(need)
    for members in groups:
        if members and sum(need[i] for i in members) * 2 >= len(members):
            for i in members:
                out[i] = not never[i]
    return out


def layout(captions: list[dict], shots: list[dict], media: dict, segments: list[dict], visuals: list[dict],
           fps: float, root: Path, style: str = "plain", badge: str = "") -> tuple[list[dict], list[str]]:
    """Clean captions: split chunks longer than two lines, place them, decide the backing. Returns the captions
    (with `top`, and `backing` where needed) and warnings."""
    caps = split_long([dict(c) for c in captions])
    warnings = place(caps, shots, media, segments, visuals, fps, style, badge)
    back = backing(caps, shots, media, fps, root)
    for c, b in zip(caps, back):
        if b:
            c["backing"] = True
            n = len(caption_lines(text_of(c), backing=True))
            if n != c["lines"] and c["anchor"] == "low":   # the padding wrapped a line: keep the bottom edge
                c["top"] = int(round(CAPTION_BOTTOM - block_h(n)))
                c["lines"] = n
        c.pop("anchor", None)
    return caps, warnings
