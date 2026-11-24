"""Subject-aware 9:16 framing for news reels (photos and landscape clips).

Every photo and clip is analysed once (cached in media/analysis.json by media._annotate); the timeline turns the
analysis into per-shot framing that the renderers draw (remotion/src/NewsReel.tsx exactly, render.py roughly).

Analysis fields added to a media item (coordinates are fractions of the source frame, 0-1; times are seconds
of the clip file):
  box      [x0, y0, x1, y1]  the usable picture. Letterbox bars, burned-in tickers/caption bars (when cropping
                             them keeps the picture sharp enough) and flat borders around a product shot lie
                             outside it; renderers never show what is outside the box.
  bg       "#rrggbb"         flat background of a product / cut-out shot (contain pads with it, not a blur)
  subject  [x0, y0, x1, y1]  photos: what must stay in frame (the chosen faces, padded, or the product)
  layout   "cover" | "contain" | "stack"   photos: preferred layout
  panels   [[x, y, h], [x, y, h]]  "stack": centre and height of the face shown in the top / bottom panel
  track    [[t, x, y], ...]  clips: centre of the 9:16 window at zoom 1, piecewise linear in source time
                             (two keys 1 ms apart make a jump at a camera cut)
  layouts  [[t0, t1, layout, extra?], ...]  clips: layout per time range (each at least ~2 s); extra = the
                             stack panels, or for "contain" of a group the box to show instead of the whole box
  subj     [[t, x, y, w, h], ...]  clips, ~2 per second: the main subject (a face, or the thing that moves)
  fs       [[t, [[x, y, w, h], ...]], ...]  clips, ~2 per second: the significant faces
The geometry (cover scale, camera clamping) is shared with NewsReel.tsx `place()`: keep them in step."""
from __future__ import annotations

import math
import subprocess
from pathlib import Path

import numpy as np

OUT_W, OUT_H = 1080, 1920
STACK_H = OUT_H / 2                       # each stack panel is 1080 x 960
FACE_Y = 0.42                             # where a face's centre sits in the frame when there is vertical room
STACK_FACE_Y = (0.62, 0.46)               # ... in the top / bottom stack panel (clear of headline and captions)
VERSION = 9                               # bump to re-analyse cached media


# ------------------------------------------------------------------ geometry (mirrors NewsReel.tsx)
def _clamp_axis(c: float, lo: float, hi: float, half: float) -> float:
    return (lo + hi) / 2 if hi - lo <= 2 * half else min(hi - half, max(lo + half, c))


def cover_scale(px, box, vw: float = OUT_W, vh: float = OUT_H) -> float:
    """Output pixels per source pixel when the box fills a vw x vh view."""
    w, h = px
    return max(vw / max(1e-6, (box[2] - box[0]) * w), vh / max(1e-6, (box[3] - box[1]) * h))


def view_rect(px, box, cam, zoom: float = 1.0, vw: float = OUT_W, vh: float = OUT_H) -> list[float]:
    """The part of the source a cover view shows: [x0, y0, x1, y1] (fractions), camera clamped into the box."""
    w, h = px
    s = cover_scale(px, box, vw, vh) * zoom
    hw, hh = vw / 2 / s / w, vh / 2 / s / h
    cx = _clamp_axis(cam[0], box[0], box[2], hw)
    cy = _clamp_axis(cam[1], box[1], box[3], hh)
    return [cx - hw, cy - hh, cx + hw, cy + hh]


def window(px, box, zoom: float = 1.0, vw: float = OUT_W, vh: float = OUT_H) -> tuple[float, float]:
    """(width, height) of the visible part of the source at `zoom`, as fractions of the source."""
    s = cover_scale(px, box, vw, vh) * zoom
    return vw / s / px[0], vh / s / px[1]


def fit_zoom(px, box, subj, vw: float = OUT_W, vh: float = OUT_H, margin: float = 1.0) -> float:
    """Largest zoom at which the subject box still fits in the view."""
    if not subj:
        return 99.0
    ww, wh = window(px, box, 1.0, vw, vh)
    sw, sh = max(1e-6, subj[2] - subj[0]) * margin, max(1e-6, subj[3] - subj[1]) * margin
    return max(1.0, min(ww / sw, wh / sh))


def cam_for(px, box, subj, pref, zoom: float = 1.0, vw: float = OUT_W, vh: float = OUT_H) -> list[float]:
    """Camera centre nearest `pref` that keeps the subject inside the view (when it fits)."""
    ww, wh = window(px, box, zoom, vw, vh)
    x, y = pref
    if subj:
        lo, hi = subj[2] - ww / 2, subj[0] + ww / 2
        x = min(hi, max(lo, x)) if lo <= hi else (subj[0] + subj[2]) / 2
        lo, hi = subj[3] - wh / 2, subj[1] + wh / 2
        y = min(hi, max(lo, y)) if lo <= hi else (subj[1] + subj[3]) / 2
    return [round(_clamp_axis(x, box[0], box[2], ww / 2), 4), round(_clamp_axis(y, box[1], box[3], wh / 2), 4)]


def inside(rect, b) -> float:
    """Share of box b ([x0, y0, x1, y1]) that lies inside rect."""
    iw = max(0.0, min(rect[2], b[2]) - max(rect[0], b[0]))
    ih = max(0.0, min(rect[3], b[3]) - max(rect[1], b[1]))
    return iw * ih / max(1e-9, (b[2] - b[0]) * (b[3] - b[1]))


def pad_face(f, side: float = 0.2, top: float = 0.35, bottom: float = 0.45) -> list[float]:
    x, y, w, h = f[:4]
    return [max(0.0, x - side * w), max(0.0, y - top * h), min(1.0, x + w + side * w), min(1.0, y + h + bottom * h)]


def union(boxes) -> list[float] | None:
    boxes = [b for b in boxes if b]
    if not boxes:
        return None
    return [min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)]


def track_at(track, t: float) -> tuple[float, float]:
    """Window centre at source time t (piecewise linear between keys)."""
    if not track:
        return 0.5, 0.5
    if t <= track[0][0]:
        return track[0][1], track[0][2]
    for a, b in zip(track, track[1:]):
        if a[0] <= t <= b[0]:
            k = (t - a[0]) / max(1e-6, b[0] - a[0])
            return a[1] + (b[1] - a[1]) * k, a[2] + (b[2] - a[2]) * k
    return track[-1][1], track[-1][2]


# ------------------------------------------------------------------ faces
def face_detector(w: int, h: int):
    """YuNet (clips.py downloads it to models/ once); None -> Haar cascade fallback."""
    try:
        from .clips import _yunet
        return _yunet(max(1, w), max(1, h))
    except Exception:  # noqa: BLE001
        return None


def detect_faces(bgr, det=None, min_side: float = 0.03, min_score: float = 0.75) -> list[list[float]]:
    """Faces [x, y, w, h, score] as fractions of the image. YuNet finds profile, turned and helmeted faces the
    Haar cascade misses and rarely fires on stumps, legs or corners."""
    import cv2
    h, w = bgr.shape[:2]
    det = det if det is not None else face_detector(w, h)
    side = max(14, int(min_side * min(h, w)))
    out = []
    if det is not None:
        det.setInputSize((w, h))
        _, found = det.detect(bgr)
        for r in found if found is not None else []:
            x, y, fw, fh, score = float(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[14])
            if score < min_score or fw < side or fh < side:
                continue
            x0, y0 = max(0.0, x), max(0.0, y)
            out.append([x0 / w, y0 / h, min(fw, w - x0) / w, min(fh, h - y0) / h, round(score, 3)])
        return out
    from .media_analysis import _faces
    gray = cv2.equalizeHist(cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY))
    return [[*f, 0.5] for f in _faces(gray)]


def choose_faces(faces, win_w: float, win_h: float = 1.0) -> dict:
    """Which faces a photo (or a camera shot) is about, and how to frame them:
    cover   the main face, or every face of similar size when they fit in the 9:16 window together;
    stack   two big faces too far apart for one window: one panel each;
    contain three or more similar faces spread wider than the window (a group photo): the whole picture.
    Faces much smaller than the biggest are background people and are ignored. Never an average of faces."""
    fs = sorted((f for f in faces or [] if f[2] > 0 and f[3] > 0), key=lambda f: -f[2] * f[3])
    if not fs:
        return {"layout": "cover", "faces": [], "subject": None}
    main = fs[0]
    peers = [f for f in fs if f[3] >= 0.6 * main[3]]
    if main[3] < 0.035:  # only tiny faces (a crowd far away): no face subject
        return {"layout": "cover", "faces": [], "subject": None}
    group = union(pad_face(f) for f in peers)
    if group[2] - group[0] <= win_w * 0.98 and group[3] - group[1] <= win_h:
        return {"layout": "cover", "faces": peers, "subject": group}
    tight = union(pad_face(f, 0.05, 0.1, 0.1) for f in peers)
    if tight[2] - tight[0] <= win_w * 0.98 and tight[3] - tight[1] <= win_h:
        return {"layout": "cover", "faces": peers, "subject": tight}   # side by side: both faces, a little tight
    if len(peers) == 2 and min(f[3] for f in peers) >= 0.12:
        a, b = sorted(peers, key=lambda f: f[0])
        return {"layout": "stack", "faces": peers, "subject": group,
                "panels": [[round(f[0] + f[2] / 2, 4), round(f[1] + f[3] / 2, 4), round(f[3], 4)] for f in (a, b)]}
    return {"layout": "contain", "faces": peers, "subject": group}


# ------------------------------------------------------------------ flat backgrounds (product shots, borders)
def flat_background(img) -> dict | None:
    """A uniform border (white studio background, a coloured card, black bars): {"box", "bg", "product"}.
    product = one compact object (or a few big ones) on that background, not text/lines (charts, pages)."""
    import cv2
    h, w = img.shape[:2]
    k = 320 / max(h, w)
    small = cv2.resize(img, (max(8, int(w * k)), max(8, int(h * k))), interpolation=cv2.INTER_AREA) if k < 1 else img
    sh, sw = small.shape[:2]
    b = max(2, int(0.015 * min(sh, sw)))
    border = np.concatenate([small[:b].reshape(-1, 3), small[-b:].reshape(-1, 3), small[:, :b].reshape(-1, 3),
                             small[:, -b:].reshape(-1, 3)]).astype(np.int16)
    bg = np.median(border, axis=0)
    if float((np.abs(border - bg).max(axis=1) <= 18).mean()) < 0.9:
        return None
    diff = np.abs(small.astype(np.int16) - bg).max(axis=2)
    fg = (diff > 24).astype(np.uint8)
    fg = cv2.morphologyEx(fg, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
    share = float(fg.mean())
    if share < 0.01:
        return None
    ys, xs = np.nonzero(fg)
    x0, x1, y0, y1 = xs.min() / sw, (xs.max() + 1) / sw, ys.min() / sh, (ys.max() + 1) / sh
    closed = cv2.morphologyEx(fg, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))
    n, _, stats, _ = cv2.connectedComponentsWithStats(closed, 8)
    areas = sorted((int(stats[i, cv2.CC_STAT_AREA]) for i in range(1, n)), reverse=True)
    big = [a for a in areas if a >= 0.01 * sh * sw]
    tiny = sum(1 for a in areas if a < 0.002 * sh * sw)
    bbox_area = max(1.0, (x1 - x0) * (y1 - y0) * sh * sw)
    fill = float(closed.sum()) / bbox_area
    # flat colours inside the object(s) mean an illustration, map or chart; a photographed or rendered product
    # has shading and reflections
    fgpx = small[fg > 0]
    q = (fgpx >> 4).astype(np.int32)
    counts = np.bincount(q[:, 0] * 256 + q[:, 1] * 16 + q[:, 2], minlength=4096)
    flat_fg = float(np.sort(counts)[-8:].sum() / max(1, len(q)))
    product = bool(big and len(big) <= 6 and sum(big) >= 0.85 * sum(areas) and tiny <= 12 and fill >= 0.3
                   and flat_fg < 0.65 and (x1 - x0) * (y1 - y0) < 0.85)
    pad = 0.04
    box = [max(0.0, x0 - pad), max(0.0, y0 - pad), min(1.0, x1 + pad), min(1.0, y1 + pad)]
    bgr = [int(v) for v in bg]
    return {"box": [round(float(v), 4) for v in box], "bg": "#%02x%02x%02x" % (bgr[2], bgr[1], bgr[0]),
            "product": product, "share": round(share, 3)}


# ------------------------------------------------------------------ photos
def analyze_photo(img, px) -> dict:
    """Framing for one photo: box/bg (flat borders), subject, layout, panels, faces, focus, product."""
    import cv2
    h, w = img.shape[:2]
    k = min(1.0, 1280 / max(h, w))
    small = cv2.resize(img, (int(w * k), int(h * k)), interpolation=cv2.INTER_AREA) if k < 1 else img
    out: dict = {"box": [0.0, 0.0, 1.0, 1.0]}
    flat = flat_background(img)
    if flat and (flat["box"][2] - flat["box"][0]) * (flat["box"][3] - flat["box"][1]) < 0.92:
        out["box"] = flat["box"]
        out["bg"] = flat["bg"]
    out["product"] = bool(flat and flat["product"])
    faces = detect_faces(small)
    box = out["box"]
    ww, wh = window(px, box)
    pick = choose_faces(faces, ww, wh)
    out.update({"faces": [[round(float(v), 4) for v in f[:4]] for f in faces], "layout": pick["layout"]})
    if pick["subject"]:
        out["subject"] = [round(v, 4) for v in pick["subject"]]
        main = max(pick["faces"], key=lambda f: f[2] * f[3])
        out["focus"] = [round(main[0] + main[2] / 2, 3), round(main[1] + main[3] / 2, 3)]
        if pick["layout"] == "cover":
            g = pick["subject"]
            out["focus"] = [round((g[0] + g[2]) / 2, 3), round(min(main[1] + main[3] / 2, (g[1] + g[3]) / 2), 3)]
    elif out["product"]:
        out["subject"] = [round(v, 4) for v in box]
        out["focus"] = [round((box[0] + box[2]) / 2, 3), round((box[1] + box[3]) / 2, 3)]
    if pick.get("panels"):
        out["panels"] = pick["panels"]
    if pick["layout"] == "contain" and pick["faces"]:
        # a group shown whole: only the people (heads to waist) and a little room, so faces come out bigger
        g = union(pad_face(f, 1.5, 1.2, 4.0) for f in pick["faces"])
        g = [max(box[0], g[0]), max(box[1], g[1]), min(box[2], g[2]), min(box[3], g[3])]
        if (g[2] - g[0]) * (g[3] - g[1]) < 0.8 * (box[2] - box[0]) * (box[3] - box[1]):
            out["box"] = [round(v, 4) for v in g]
    return out


# ------------------------------------------------------------------ clips
def probe(path: Path) -> tuple[int, int, float]:
    """(width, height, duration) as the picture is shown: phone clips stored landscape with a 90/270 degree
    rotation (display matrix or rotate tag) are portrait, as ffmpeg decodes them (it applies the rotation)."""
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "stream=width,height:stream_tags=rotate:stream_side_data=rotation:format=duration",
                          "-of", "json", str(path)], capture_output=True, text=True, check=True).stdout
    import json
    d = json.loads(out)
    st = (d.get("streams") or [{}])[0]
    w, h = int(st["width"]), int(st["height"])
    if rotation(st) % 180 == 90:
        w, h = h, w
    return w, h, float((d.get("format") or {}).get("duration") or 0)


def rotation(stream: dict) -> int:
    """Display rotation of an ffprobe stream entry in degrees (0, 90, 180, 270)."""
    rot = (stream.get("tags") or {}).get("rotate")
    for sd in stream.get("side_data_list") or []:
        if sd.get("rotation") is not None:
            rot = sd["rotation"]
    try:
        return int(round(float(rot or 0))) % 360
    except (TypeError, ValueError):
        return 0


def read_frames(path: Path, fps: float, width: int):
    w, h, dur = probe(path)
    width = min(width, w - w % 2)
    hh = max(2, int(round(width * h / w / 2)) * 2)
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-vf", f"fps={fps},scale={width}:{hh}",
                          "-f", "rawvideo", "-pix_fmt", "bgr24", "-"], capture_output=True, check=True).stdout
    n = len(raw) // (width * hh * 3)
    return np.frombuffer(raw[:n * width * hh * 3], np.uint8).reshape(n, hh, width, 3), (w, h), dur


def letterbox(grays, dark: float = 24.0) -> list[float]:
    """Black bars (letterbox / pillarbox) as the picture's box [x0, y0, x1, y1]."""
    g = grays.astype(np.float32)
    t, h, w = g.shape
    row_max = g.mean(axis=2).max(axis=0)          # brightest the row ever gets
    row_std = g.std(axis=2).max(axis=0)
    col_max = g.mean(axis=1).max(axis=0)
    col_std = g.std(axis=1).max(axis=0)

    def run(vals, stds, n):
        a = 0
        while a < n * 0.3 and vals[a] < dark and stds[a] < 10:
            a += 1
        b = n
        while b > n * 0.7 and vals[b - 1] < dark and stds[b - 1] < 10:
            b -= 1
        return (a if a >= 0.02 * n else 0), (b if b <= 0.98 * n else n)
    y0, y1 = run(row_max, row_std, h)
    x0, x1 = run(col_max, col_std, w)
    return [round(x0 / w, 4), round(y0 / h, 4), round(x1 / w, 4), round(y1 / h, 4)]


def text_bands(grays, box, faces=None, persist: float = 0.7) -> tuple[float, float]:
    """Burned-in bars at the bottom (tickers, caption straps, scorebugs) or top: a straight horizontal edge across
    most of the width that stays in place through the clip while the picture changes. Returns the picture's
    (top, bottom) inside the box; a band with a face in it is not a bar."""
    f = grays.astype(np.int16)
    t, h, w = f.shape
    top, bottom = box[1], box[3]
    if t < 4:
        return top, bottom
    xa, xb = int(box[0] * w), int(box[2] * w)
    edge = (np.abs(f[:, 3:, xa:xb] - f[:, :-3, xa:xb]) > 28).mean(axis=2) >= 0.6   # (t, h-3)
    pers = edge.mean(axis=0)
    moving = float(np.abs(np.diff(f[:, int(h * 0.3):int(h * 0.6)], axis=0)).mean()) > 2.0
    if not moving:  # a still picture (slide, chart): its own lines are not bars
        return top, bottom
    fy = [b[1] + b[3] for fr in faces or [] for b in fr]
    fy0 = [b[1] for fr in faces or [] for b in fr]
    lo = [y for y in range(int(max(0.6, bottom - 0.4) * h), int((bottom - 0.03) * h)) if pers[y] >= persist]
    if lo:
        y = min(lo) + 1.5
        cut = y / h
        if not any(v > cut + 0.01 for v in fy):
            bottom = round(cut - 0.005, 4)
    hi = [y for y in range(int((top + 0.03) * h), int(min(0.3, top + 0.3) * h)) if pers[y] >= persist]
    if hi:
        y = max(hi) + 1.5
        cut = y / h
        if not any(v < cut - 0.01 for v in fy0):
            top = round(cut + 0.005, 4)
    return top, bottom


def scene_cuts(grays, fps: float = 4.0) -> set[int]:
    """Camera cuts. A burst of 'cuts' (a wipe, a flash, an animated transition) keeps only its first and last."""
    import cv2
    cuts, prev, prevh = set(), None, None
    for i, g in enumerate(grays):
        small = cv2.resize(g, (32, 18), interpolation=cv2.INTER_AREA).astype(np.int16)
        hist = cv2.calcHist([g], [0], None, [32], [0, 256])
        hist = hist / max(1.0, float(hist.sum()))
        if prev is not None and (float(np.abs(small - prev).mean()) > 15 or float(np.abs(hist - prevh).sum()) > 0.3):
            cuts.add(i)
        prev, prevh = small, hist
    out, run = set(), []
    for c in sorted(cuts) + [10 ** 9]:
        if run and c - run[-1] > max(1, round(0.6 * fps)):
            out |= {run[0], run[-1]}
            run = []
        run.append(c)
    return out


def _shift(a, b) -> tuple[float, float]:
    """Dominant shift between two frames (the camera's pan), via phase correlation."""
    import cv2
    try:
        (dx, dy), resp = cv2.phaseCorrelate(a.astype(np.float32), b.astype(np.float32))
        return (dx, dy) if resp > 0.05 else (0.0, 0.0)
    except Exception:  # noqa: BLE001
        return 0.0, 0.0


def saliency(grays, cuts: set[int], box, frames=None) -> tuple[list, list]:
    """Per frame: column weights of 'what to look at' (detail + motion against the camera's own movement +
    colours that stand out from the dominant one, like players on a pitch) and the residual motion map's column
    profile (None when nothing moves on its own). The top of the frame (ad boards, sky, stands) counts less."""
    import cv2
    t = len(grays)
    sw = 160
    sh = max(2, int(round(sw * grays.shape[1] / grays.shape[2])))
    ys_ = (np.arange(sh) + 0.5) / sh
    rows = np.clip(0.35 + (ys_ - 0.2) / 0.2 * 0.65, 0.35, 1.0).astype(np.float32)[:, None]
    sm = [cv2.resize(g, (sw, sh), interpolation=cv2.INTER_AREA).astype(np.float32) for g in grays]
    xa, xb = int(box[0] * sw), max(int(box[0] * sw) + 1, int(round(box[2] * sw)))
    ya, yb = int(box[1] * sh), max(int(box[1] * sh) + 1, int(round(box[3] * sh)))
    # burned-in graphics (timing towers, scorebugs, logos) stand still while the picture moves: no weight
    def still_mask(stack):
        st = np.stack(stack).std(axis=0)
        busy = float(np.percentile(st, 80))   # (an even pitch or sky barely changes even when the camera pans)
        if busy <= 6:
            return None
        return cv2.dilate((st < max(2.0, 0.25 * busy)).astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
    overlay = still_mask(sm) if t >= 3 else None       # unchanged across camera cuts: an overlay
    still = [overlay] * t
    for a, b in _bounds(t, cuts):
        if b - a >= 3:
            mask = still_mask(sm[a:b])
            if mask is not None:
                still[a:b] = [mask | overlay if overlay is not None else mask] * (b - a)
    cols, motion = [], []
    for i in range(t):
        g = sm[i]
        gx = cv2.Sobel(g, cv2.CV_32F, 1, 0, ksize=3)
        gy = cv2.Sobel(g, cv2.CV_32F, 0, 1, ksize=3)
        mag = cv2.magnitude(gx, gy)
        if still[i] is not None:
            mag[still[i]] = 0
        ed = cv2.GaussianBlur(mag, (0, 0), 3)[ya:yb, xa:xb]   # only the picture inside the box counts
        ed = np.maximum(0, ed - np.percentile(ed, 60))
        j = i - 1 if i > 0 and i not in cuts else (i + 1 if i + 1 < t and (i + 1) not in cuts else None)
        mot = None
        if j is not None:
            dx, dy = _shift(sm[j], g)
            m = np.float32([[1, 0, dx], [0, 1, dy]])
            warped = cv2.warpAffine(sm[j], m, (sw, sh), borderMode=cv2.BORDER_REPLICATE)
            d = cv2.GaussianBlur(np.abs(g - warped), (0, 0), 2)[ya:yb, xa:xb]
            edge_px = int(math.ceil(abs(dx))) + 2
            d[:, :edge_px] = 0
            d[:, -edge_px:] = 0
            d = np.maximum(0, d - max(4.0, float(np.percentile(d, 75))))
            if float(d.mean()) > 0.05:
                mot = d.sum(axis=0)
        r = rows[ya:yb]
        if mot is not None:
            mot = (d * r).sum(axis=0)
        c = (ed * r).sum(axis=0)
        c = c / max(1e-6, float(c.sum()))
        if frames is not None:
            lab = cv2.cvtColor(cv2.resize(frames[i], (sw, sh), interpolation=cv2.INTER_AREA),
                               cv2.COLOR_BGR2LAB)[ya:yb, xa:xb].astype(np.float32)
            ab = lab[..., 1:]
            dist = np.sqrt(((ab - np.median(ab.reshape(-1, 2), axis=0)) ** 2).sum(axis=2))
            if still[i] is not None:
                dist[still[i][ya:yb, xa:xb]] = 0
            pop = np.maximum(0, dist - max(12.0, float(np.percentile(dist, 95)))) * r
            if float(pop.sum()) > 0:
                c = c + 0.5 * pop.sum(axis=0) / float(pop.sum())
        if mot is not None:
            c = 0.35 * c + mot / max(1e-6, float(mot.sum()))
        full = np.zeros(sw, np.float32)
        full[xa:xb] = c
        cols.append(full)
        if mot is not None:
            mfull = np.zeros(sw, np.float32)
            mfull[xa:xb] = mot
            motion.append(mfull)
        else:
            motion.append(None)
    return cols, motion


def window_scores(col, win: float, prior: float = 0.05, cut: float = 0.6):
    """For every position of a window of relative width `win`: (centres, score, share of the weight inside).
    Windows whose edges slice through detail lose (`cut`), so between two cars a window takes one whole car
    rather than two halves; a mild pull to the middle keeps even scenes centred."""
    n = len(col)
    k = max(1, min(n, int(round(win * n))))
    col = np.asarray(col, np.float64)
    cs = np.concatenate([[0.0], np.cumsum(col)])
    sums = cs[k:] - cs[:-k]
    total = max(1e-9, float(cs[-1]))
    centres = (np.arange(len(sums)) + k / 2) / n
    sm = np.convolve(col, np.ones(3) / 3, mode="same")
    edges = sm[np.arange(len(sums))] + sm[np.minimum(n - 1, np.arange(len(sums)) + k - 1)]
    score = (sums - cut * edges * k / 4) / total + prior * (1 - np.abs(centres - 0.5) * 2)
    return centres, score, sums / total


def best_window(col, win: float, prior: float = 0.05, cut: float = 0.6) -> tuple[float, float]:
    """(centre, share of the weight inside) of the best window for one frame."""
    centres, score, share = window_scores(col, win, prior, cut)
    i = int(np.argmax(score))
    return float(centres[i]), float(share[i])


def steady_path(cols, win: float, fps: float, move_cost: float = 1.2) -> list[float]:
    """Window centres for consecutive frames of one camera shot: the best windows overall, paying `move_cost` per
    frame-width moved per second, so the camera commits to one subject instead of hopping between two."""
    if not cols:
        return []
    rows = [window_scores(c, win) for c in cols]
    centres = rows[0][0]
    m = len(centres)
    lam = move_cost * 4.0 / max(1.0, fps)
    dist = np.abs(centres[:, None] - centres[None, :]) * lam
    acc = rows[0][1].copy()
    back = []
    for r in rows[1:]:
        tot = acc[:, None] - dist                 # from p (rows) to q (columns)
        arg = np.argmax(tot, axis=0)
        acc = tot[arg, np.arange(m)] + r[1]
        back.append(arg)
    p = int(np.argmax(acc))
    path = [p]
    for arg in reversed(back):
        p = int(arg[p])
        path.append(p)
    return [float(centres[q]) for q in reversed(path)]


def _median(xs, k):
    h = k // 2
    return [sorted(xs[max(0, i - h):i + h + 1])[len(xs[max(0, i - h):i + h + 1]) // 2] for i in range(len(xs))]


def _mean(xs, k):
    h = k // 2
    return [sum(xs[max(0, i - h):i + h + 1]) / len(xs[max(0, i - h):i + h + 1]) for i in range(len(xs))]


def smooth(xs: list[float], fps: float, deadzone: float = 0.03, hold_s: float = 0.0) -> list[float]:
    """A steady camera path: median against jitter, moving average, then a dead zone (the camera only moves when
    the target leaves it)."""
    if not xs:
        return []
    sm = _mean(_median(xs, 5), max(3, int(fps * 1.4) | 1))
    cam = sm[0]
    out = []
    for v in sm:
        if abs(v - cam) > deadzone:
            cam += (v - cam) - math.copysign(deadzone, v - cam)
        out.append(cam)
    return out


def simplify(keys: list[list[float]], tol: float = 0.004) -> list[list[float]]:
    """Drop keyframes that linear interpolation reproduces within `tol` (Ramer-Douglas-Peucker: every dropped
    key is checked against the segment that finally replaces it). Jump pairs (keys < 10 ms apart) are kept."""
    n = len(keys)
    if n <= 2:
        return keys
    fixed = {0, n - 1}
    for i in range(n - 1):
        if keys[i + 1][0] - keys[i][0] < 0.01:
            fixed |= {i, i + 1}
    keep = set(fixed)

    def err(a, b, i):
        k = (keys[i][0] - keys[a][0]) / max(1e-6, keys[b][0] - keys[a][0])
        return max(abs(keys[a][j] + (keys[b][j] - keys[a][j]) * k - keys[i][j]) for j in (1, 2))

    stack = []
    marks = sorted(fixed)
    stack += [(a, b) for a, b in zip(marks, marks[1:]) if b - a > 1]
    while stack:
        a, b = stack.pop()
        worst, at = max((err(a, b, i), i) for i in range(a + 1, b))
        if worst > tol:
            keep.add(at)
            stack += [(a, at), (at, b)] if at - a > 1 and b - at > 1 else \
                [(a, at)] if at - a > 1 else [(at, b)] if b - at > 1 else []
    return [keys[i] for i in sorted(keep)]


def _bounds(n: int, cuts: set[int]) -> list[tuple[int, int]]:
    b = [0] + sorted(c for c in cuts if 0 < c < n) + [n]
    return [(x, y) for x, y in zip(b, b[1:]) if y > x]


def _speaker_clear(dets) -> bool:
    """Two-shot where one face's mouth moves clearly more than the other's (they are the speaker)."""
    from .clips import _face_groups
    groups = _face_groups(dets)
    if len(groups) < 2:
        return False
    top = max(g["score"] for g in groups)

    def med(g):
        return sorted(g["mouth"])[len(g["mouth"]) // 2]
    rivals = sorted((g for g in groups if g["score"] >= 0.4 * top and len(g["mouth"]) >= 5), key=med)
    return len(rivals) >= 2 and med(rivals[-1]) >= 4.0 and med(rivals[-1]) >= 1.5 * med(rivals[-2])


def _face_patch(gray, f, k: int = 12):
    import cv2
    h, w = gray.shape[:2]
    x0, y0 = int(max(0, f[0]) * w), int(max(0, f[1]) * h)
    x1, y1 = int(min(1, f[0] + f[2]) * w), int(min(1, f[1] + f[3]) * h)
    if x1 - x0 < 6 or y1 - y0 < 6:
        return None, 0.0
    p = gray[y0:y1, x0:x1]
    sharp = float(cv2.Laplacian(p, cv2.CV_32F).var())
    p = cv2.resize(p, (k, k), interpolation=cv2.INTER_AREA).astype(np.float32)
    return (p - p.mean()) / (p.std() + 1e-6), sharp


def drop_reflections(grays, samples: list[list], cuts: set[int]) -> list[list]:
    """A face and its reflection (glass, a mirror) are one person, not a two-shot: when, through a camera shot,
    the two biggest faces are the same size and look the same or mirrored (different people rarely match this
    well), the blurrier one is dropped."""
    out = [list(x) for x in samples]
    for a, b in _bounds(len(samples), cuts):
        corr, sharp = [], [[], []]
        for i in range(a, b):
            fs = sorted(samples[i], key=lambda f: -f[2] * f[3])[:2]
            if len(fs) < 2 or min(fs[0][3], fs[1][3]) < 0.8 * max(fs[0][3], fs[1][3]):
                continue
            fs.sort(key=lambda f: f[0])
            (pa, sa), (pb, sb) = _face_patch(grays[i], fs[0]), _face_patch(grays[i], fs[1])
            if pa is None or pb is None:
                continue
            corr.append(max(float((pa * pb).mean()), float((pa * pb[:, ::-1]).mean())))
            sharp[0].append(sa)
            sharp[1].append(sb)
        if len(corr) < 2 or float(np.median(corr)) < 0.8:
            continue
        side = 0 if np.median(sharp[0]) < np.median(sharp[1]) else 1   # the blurrier side goes
        for i in range(a, b):
            fs = sorted(samples[i], key=lambda f: -f[2] * f[3])[:2]
            if len(fs) == 2:
                gone = sorted(fs, key=lambda f: f[0])[side]
                out[i] = [f for f in samples[i] if f is not gone]
    return out


def shot_faces(samples: list[list], a: int, b: int) -> list[list[float]]:
    """The significant faces of one camera shot, one median box per person (grouped by position)."""
    from .clips import _face_groups
    dets = [f for i in range(a, b) for f in samples[i]]
    if not dets:
        return []
    groups = _face_groups(dets)
    top = max(g["score"] for g in groups)
    out = []
    for g in groups:
        if g["score"] < 0.4 * top:
            continue
        mine = [f for f in dets if g["lo"] - 1e-6 <= f[0] + f[2] / 2 <= g["hi"] + 1e-6]
        if len(mine) < max(2, 0.25 * (b - a)):
            continue  # a face seen in a few frames only (a false hit, a passer-by)
        med = [float(np.median([f[k] for f in mine])) for k in range(4)]
        out.append(med)
    return out


def plan_clip(samples: list[list], cuts: set[int], fps: float, duration: float, px, box,
              cols=None, motion=None, graphic: list[bool] | None = None) -> dict:
    """Crop track, layouts and metric samples for a clip from per-frame faces (+ saliency columns)."""
    from .clips import main_faces
    n = len(samples)
    ww, wh = window(px, box)
    main = main_faces(samples, cuts) if n else []
    xs: list[float] = [0.5] * n
    ys: list[float] = [(box[1] + box[3]) / 2] * n
    labels: list[tuple] = [("cover",)] * n
    subj: list = [None] * n
    for a, b in _bounds(n, cuts):
        present = sum(1 for i in range(a, b) if samples[i]) / (b - a)
        peers = shot_faces(samples, a, b) if present >= 0.35 else []
        pick = choose_faces(peers, ww, wh) if peers else {"layout": "cover", "faces": [], "subject": None}
        faces_on = bool(pick["faces"])
        lay = pick["layout"] if faces_on else "cover"
        if graphic and any(graphic[a:b]) and not faces_on:
            lay = "contain"         # slides, charts, screen recordings: a 9:16 slice would cut the text
        elif lay != "cover" and _speaker_clear([f for i in range(a, b) for f in samples[i]]):
            lay = "cover"           # a two-shot with a clear speaker: follow them
            pick = {**pick, "faces": []}
        if lay == "stack":
            labels[a:b] = [("stack", tuple(tuple(p) for p in pick["panels"]))] * (b - a)
        elif lay == "contain" and pick["faces"]:
            # a group shown whole: only the people (heads to waist), so their faces come out bigger
            g = union(pad_face(f, 1.5, 1.2, 4.0) for f in pick["faces"])
            g = [max(box[0], g[0]), max(box[1], g[1]), min(box[2], g[2]), min(box[3], g[3])]
            big = (g[2] - g[0]) * (g[3] - g[1]) >= 0.8 * (box[2] - box[0]) * (box[3] - box[1])
            labels[a:b] = [("contain",) if big else ("contain", tuple(round(v, 4) for v in g))] * (b - a)
        elif lay == "contain":
            labels[a:b] = [("contain",)] * (b - a)
        together = union(pad_face(p) for p in pick["faces"]) if lay == "cover" and len(pick["faces"]) > 1 else None
        free = []
        if cols is not None and not faces_on:
            # people too small to frame on still say where the action is: weigh their columns in
            shot_cols = []
            for i in range(a, b):
                c = np.array(cols[i], np.float64)
                xs_ = np.arange(len(c)) / len(c)
                for f in samples[i]:
                    sd = max(f[2], 0.02)
                    c += 1.0 * np.exp(-0.5 * ((xs_ - f[0] - f[2] / 2) / sd) ** 2) / (sd * len(c) * 2.5066)
                shot_cols.append(c)
            free = steady_path(shot_cols, ww, fps)
        raw: list[float | None] = []
        for i in range(a, b):
            f = main[i] if i < len(main) and faces_on else None
            if together:
                raw.append((together[0] + together[2]) / 2)
            elif f:
                raw.append(f[0] + f[2] / 2)
            elif cols is not None and not faces_on:
                raw.append(free[i - a])
            else:
                raw.append(None)
            if f:
                subj[i] = [f[0], f[1], f[2], f[3]]
            elif motion is not None and motion[i] is not None and not faces_on:
                c, share = best_window(motion[i], 0.12, prior=0.0)
                if share >= 0.35:
                    subj[i] = [c - 0.06, box[1], 0.12, box[3] - box[1]]
        known = [x for x in raw if x is not None]
        fill = known[0] if known else (box[0] + box[2]) / 2
        filled = []
        for x in raw:
            fill = x if x is not None else fill
            filled.append(fill)
        path = smooth(filled, fps, deadzone=0.03 if faces_on else 0.05)
        fy = [m[1] + m[3] / 2 for m in main[a:b] if m] if faces_on else []
        y = float(np.median(fy)) + (0.5 - FACE_Y) * wh if fy else (box[1] + box[3]) / 2
        for k, i in enumerate(range(a, b)):
            xs[i] = path[k]
            ys[i] = y
            # the subject's face must not be cut by the window edge (smoothing lags behind fast moves)
            f = main[i] if i < len(main) and faces_on and not together else None
            if f and f[2] < ww * 0.9:
                pad = 0.15 * f[2]
                left, right = xs[i] - ww / 2, xs[i] + ww / 2
                if f[0] - pad < left:
                    xs[i] -= left - (f[0] - pad)
                elif f[0] + f[2] + pad > right:
                    xs[i] += (f[0] + f[2] + pad) - right
    keys: list[list[float]] = []
    for a, b in _bounds(n, cuts):
        for i in range(a, b):
            t = round(i / fps, 3)
            x = round(_clamp_axis(xs[i], box[0], box[2], ww / 2), 4)
            y = round(_clamp_axis(ys[i], box[1], box[3], wh / 2), 4)
            if i == a and keys:
                keys.append([round(t - 0.001, 3), keys[-1][1], keys[-1][2]])
            keys.append([t, x, y])
    if keys:
        keys.append([round(duration, 3), keys[-1][1], keys[-1][2]])
    layouts = steady(labels, fps, duration)
    step = max(1, int(round(fps / 2)))
    sig = []
    for i in range(0, n, step):
        fr = samples[i]
        big = max((f[3] for f in fr), default=0)
        sig.append([round(i / fps, 2), [[round(float(v), 4) for v in f[:4]] for f in fr if f[3] >= 0.6 * big]])
    return {"track": simplify(keys) if keys else [[0.0, 0.5, 0.5]], "layouts": layouts,
            "subj": [[round(i / fps, 2), *[round(float(v), 4) for v in subj[i]]] for i in range(0, n, step) if subj[i]],
            "fs": [s for s in sig if s[1]]}


def steady(labels: list[tuple], fps: float, duration: float, min_s: float = 2.0) -> list[list]:
    """Per-frame layout labels -> [[t0, t1, layout, panels?]] with no run shorter than `min_s` (it joins the
    neighbour), so the picture doesn't jump between layouts."""
    runs: list[list] = []
    for i, lab in enumerate(labels):
        if runs and runs[-1][2] == lab:
            runs[-1][1] = i + 1
        else:
            runs.append([i, i + 1, lab])
    k = max(1, int(round(min_s * fps)))
    changed = True
    while changed and len(runs) > 1:
        changed = False
        for i, r in enumerate(runs):
            if r[1] - r[0] < k:
                j = i - 1 if i > 0 and (i + 1 >= len(runs) or runs[i - 1][1] - runs[i - 1][0] >=
                                         runs[i + 1][1] - runs[i + 1][0]) else i + 1
                runs[j][0], runs[j][1] = min(runs[j][0], r[0]), max(runs[j][1], r[1])
                del runs[i]
                merged: list[list] = []
                for x in runs:
                    if merged and merged[-1][2] == x[2]:
                        merged[-1][1] = x[1]
                    else:
                        merged.append(x)
                runs, changed = merged, True
                break
    out = []
    for j, (a, b, lab) in enumerate(runs):
        t0 = 0.0 if j == 0 else round(a / fps, 3)
        t1 = round(duration, 3) if j == len(runs) - 1 else round(b / fps, 3)
        e = [t0, t1, lab[0]]
        if lab[0] == "stack":
            e.append([list(p) for p in lab[1]])
        elif len(lab) > 1:
            e.append(list(lab[1]))      # contain: the part of the frame to show (a group)
        out.append(e)
    return out or [[0.0, round(duration, 3), "cover"]]


def analyze_video(path: Path, fps: float = 4.0, width: int = 640) -> dict:
    """Track + layouts for a landscape (or any) clip; see the module docstring."""
    import cv2

    from .media_analysis import graphic_score
    w, h, dur = probe(path)
    if dur > 30:
        fps = max(1.0, 120 / dur)
    frames, px, dur2 = read_frames(path, fps, width)
    dur = dur or dur2 or len(frames) / fps
    if len(frames) == 0:
        raise RuntimeError("no frames")
    grays = np.stack([cv2.cvtColor(f, cv2.COLOR_BGR2GRAY) for f in frames])
    box = letterbox(grays)
    cuts = scene_cuts(grays, fps)
    det = face_detector(frames.shape[2], frames.shape[1])
    samples, prevg = [], None
    for i, (fr, g) in enumerate(zip(frames, grays)):
        if det is not None:
            from .clips import _dnn_faces
            det.setInputSize((fr.shape[1], fr.shape[0]))
            fs = _dnn_faces(det, fr, g, None if i in cuts else prevg)
        else:
            fs = [[*f[:4], None] for f in detect_faces(fr, det=None)]
        # faces in the letterbox (or tiny ones) are not subjects
        samples.append([f for f in fs if box[0] <= f[0] + f[2] / 2 <= box[2] and box[1] <= f[1] + f[3] / 2 <= box[3]])
        prevg = g
    samples = drop_reflections(grays, samples, cuts)
    top, bottom = text_bands(grays, box, samples)
    pic = [box[0], top, box[2], bottom]
    from .config import load_settings
    cap = float(load_settings().get("render.max_upscale", 2.5))
    if cover_scale(px, pic) <= cap * 1.001 or cover_scale(px, pic) <= cover_scale(px, box) * 1.001:
        box = pic
    graphic, whole, products = [], [], []
    for a, b in _bounds(len(frames), cuts):
        fr = frames[(a + b) // 2]
        sc, white = graphic_score(fr)
        fb = flat_background(fr)
        prod = bool(fb and fb["product"])     # product footage on a studio background: whole, on that colour
        if prod:
            products.append((b - a, fb))
        graphic += [bool(sc > 0.5 and white > 0.4) and not prod] * (b - a)
        whole += [bool(sc > 0.5 and white > 0.4) or prod] * (b - a)
    out: dict = {}
    if sum(n for n, _ in products) >= 0.8 * len(frames):
        pb = union(fb["box"] for _, fb in products)
        box = [max(box[0], pb[0]), max(box[1], pb[1]), min(box[2], pb[2]), min(box[3], pb[3])]
        out = {"product": True, "bg": max(products, key=lambda x: x[0])[1]["bg"]}
    cols, motion = saliency(grays, cuts, box, frames)
    plan = plan_clip(samples, cuts, fps, dur, px, box, cols, motion, whole)
    mid = len(frames) // 2
    return {"box": [round(v, 4) for v in box], **plan, **out, "px": [int(px[0]), int(px[1])],
            "cuts": [round(c / fps, 2) for c in sorted(cuts)], "mid_faces": samples[mid] if samples else [],
            "graphic_share": round(sum(graphic) / max(1, len(graphic)), 3)}


# ------------------------------------------------------------------ per-shot helpers for the timeline
def layout_for(m: dict, t0: float, t1: float) -> tuple[str, list | None]:
    """The layout covering most of the source range [t0, t1] of a clip (and its stack panels / contain box)."""
    best, key = ("cover", None), -1.0
    for e in m.get("layouts") or []:
        ov = min(t1, e[1]) - max(t0, e[0])
        if ov > key:
            best, key = (e[2], e[3] if len(e) > 3 else None), ov
    return best


def track_slice(track, t0: float, t1: float) -> list[list[float]]:
    """Keys of the track between t0 and t1 (with interpolated ends), in source time."""
    if not track:
        return []
    out = [[round(t0, 3), *[round(v, 4) for v in track_at(track, t0)]]]
    out += [k for k in track if t0 < k[0] < t1]
    out.append([round(t1, 3), *[round(v, 4) for v in track_at(track, t1)]])
    return out


def subjects_between(m: dict, t0: float, t1: float) -> list[tuple[float, list[float]]]:
    """(t, padded subject box) samples of a clip between t0 and t1."""
    out = []
    for s in m.get("subj") or []:
        if t0 - 1e-6 <= s[0] <= t1 + 1e-6:
            x, y, w, h = s[1:5]
            out.append((s[0], pad_face([x, y, w, h], 0.12, 0.2, 0.25) if h < 0.9 else [x, y, x + w, y + h]))
    return out


def track_zoom(m: dict, track, t0: float, t1: float, box) -> float:
    """Largest zoom at which every sampled subject between t0 and t1 stays inside the window that follows the
    track (the window shrinks around its centre as the zoom grows)."""
    px = m.get("px")
    if not px:
        return 1.0
    ww, wh = window(px, box)
    z = 99.0
    for t, b in subjects_between(m, t0, t1):
        cx, cy = track_at(track, t)
        dx = max(cx - b[0], b[2] - cx)
        dy = max(cy - b[1], b[3] - cy)
        if dx > 0:
            z = min(z, ww / 2 / dx)
        if dy > 0:
            z = min(z, wh / 2 / dy)
    return max(1.0, z)


def stack_panels(px, box, panels, cap: float) -> list[dict]:
    """Camera and zoom of the two stack panels: each face fairly big (about a quarter of the panel's height),
    never enlarged past `cap`, placed clear of the headline (top) and captions (bottom)."""
    out = []
    s0 = cover_scale(px, box, OUT_W, STACK_H)
    for k, (x, y, fh) in enumerate(panels[:2]):
        want = 0.3 * STACK_H / max(1e-6, fh * px[1] * s0)
        z = max(1.0, min(want, cap / s0))
        ww, wh = window(px, box, z, OUT_W, STACK_H)
        cam = [x, y + (0.5 - STACK_FACE_Y[k]) * wh]
        out.append({"cam": cam_for(px, box, pad_face([x - fh * 0.4, y - fh / 2, fh * 0.8, fh]), cam, z, OUT_W, STACK_H),
                    "zoom": round(z, 3)})
    return out
