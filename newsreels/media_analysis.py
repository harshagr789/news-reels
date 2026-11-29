"""Image analysis for framing and quality: faces, a focus point for 9:16 crops, and a 'graphic' flag for
screenshots, charts and other flat graphics (which should not open a reel)."""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

import numpy as np

GRAPHIC_WORDS = re.compile(r"\b(screenshot|screen grab|screen recording|chart|graph|table|website|web page|"
                           r"webpage|infographic|market watch|quote section|ticker page|data table)\b", re.I)
_cascade = None


def _load(path: Path):
    import cv2
    data = np.fromfile(str(path), dtype=np.uint8)  # works with non-ASCII Windows paths
    return cv2.imdecode(data, cv2.IMREAD_COLOR)


def _faces(gray) -> list[tuple[float, float, float, float]]:
    import cv2
    global _cascade
    if _cascade is None:
        _cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    h, w = gray.shape
    side = max(24, int(0.045 * min(h, w)))
    found = _cascade.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=7, minSize=(side, side))
    return [(x / w, y / h, fw / w, fh / h) for (x, y, fw, fh) in (found if len(found) else [])]


def _salient_center(gray) -> tuple[float, float]:
    """Centre of the strongest detail (edges), a cheap stand-in for saliency."""
    import cv2
    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
    mag = cv2.GaussianBlur(cv2.magnitude(gx, gy), (0, 0), 15)
    thr = np.percentile(mag, 90)
    ys, xs = np.nonzero(mag >= thr)
    if len(xs) == 0:
        return 0.5, 0.5
    wts = mag[ys, xs]
    h, w = gray.shape
    return float(np.average(xs, weights=wts) / w), float(np.average(ys, weights=wts) / h)


def graphic_score(img) -> tuple[float, float]:
    """(share of pixels in the 8 most common coarse colours, share of near-white pixels). Photos spread
    their colours; screenshots, charts and slides are dominated by a few flat ones, usually on white."""
    small = img[:: max(1, img.shape[0] // 200), :: max(1, img.shape[1] // 200)]
    q = (small >> 4).reshape(-1, 3).astype(np.int32)
    keys = q[:, 0] * 256 + q[:, 1] * 16 + q[:, 2]
    counts = np.bincount(keys, minlength=4096)
    white = float((small.reshape(-1, 3).min(axis=1) > 225).mean())
    return float(np.sort(counts)[-8:].sum() / max(1, len(keys))), white


def is_graphic(score: float, white: float, text_hint: str = "") -> bool:
    # web pages, charts and slides: few flat colours on a mostly white canvas (dark skies are not graphics)
    return (score > 0.5 and white > 0.5) or bool(GRAPHIC_WORDS.search(text_hint))


def _legacy_focus(gray) -> list[float]:
    """Phase 0 framing (area-weighted mean of Haar faces, else the salient centre); kept only as the benchmark's
    baseline."""
    faces = _faces(gray)
    if faces:
        areas = [fw * fh for (_, _, fw, fh) in faces]
        fx = sum((x + fw / 2) * a for (x, _, fw, _), a in zip(faces, areas)) / sum(areas)
        fy = sum((y + fh / 2) * a for (_, y, _, fh), a in zip(faces, areas)) / sum(areas)
    else:
        fx, fy = _salient_center(gray)
    return [round(float(fx), 3), round(float(fy), 3)]


def analyze_image(path: Path, text_hint: str = "", img=None) -> dict:
    """Faces (YuNet), the subject to keep in frame and a layout (newsreels.reframe), flat borders, and the
    graphic flag - measured on the content inside flat borders, so a product on a white background is a photo,
    not a chart."""
    import cv2

    from .reframe import VERSION, analyze_photo
    img = _load(path) if img is None else img
    if img is None:
        return {"faces": [], "focus": [0.5, 0.4], "graphic": bool(GRAPHIC_WORDS.search(text_hint)), "score": None,
                "v": VERSION}
    h, w = img.shape[:2]
    scale = 900 / max(h, w) if max(h, w) > 900 else 1.0
    small = cv2.resize(img, (int(w * scale), int(h * scale))) if scale < 1 else img
    gray = cv2.equalizeHist(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY))
    fr = analyze_photo(img, (w, h))
    sh, sw = small.shape[:2]
    b = fr["box"]
    content = small[int(b[1] * sh):max(int(b[1] * sh) + 2, int(b[3] * sh)),
                    int(b[0] * sw):max(int(b[0] * sw) + 2, int(b[2] * sw))]
    score, white = graphic_score(content)
    graphic = is_graphic(score, white, text_hint) and not (fr.get("product") and not GRAPHIC_WORDS.search(text_hint))
    if fr.get("focus"):
        focus = fr["focus"]
    else:
        cx, cy = _salient_center(cv2.cvtColor(content, cv2.COLOR_BGR2GRAY))
        focus = [round(b[0] + cx * (b[2] - b[0]), 3), round(b[1] + cy * (b[3] - b[1]), 3)]
    return {**fr, "focus": focus, "graphic": graphic, "score": round(score, 3), "white": round(white, 3),
            "aspect": round(w / h, 3), "px": [int(w), int(h)], "focus0": _legacy_focus(gray), "v": VERSION}


def measure_luma(path: Path, kind: str) -> float | None:
    """Mean brightness (0-255) of a photo, or the median over 5 frames of a clip: below ~50 a shot reads as a
    dark screen on a phone (gates.dark_luma)."""
    import cv2
    if kind == "image":
        img = _load(path)
        if img is None:
            return None
        small = img[:: max(1, img.shape[0] // 240), :: max(1, img.shape[1] // 240)]
        return round(float(np.percentile(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY), 90)), 1)
    cap = cv2.VideoCapture(str(path))
    try:
        n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        vals = []
        for k in range(5):
            if n > 0:
                cap.set(cv2.CAP_PROP_POS_FRAMES, int(n * (k + 0.5) / 5))
            ok, fr = cap.read()
            if ok and fr is not None:
                small = fr[:: max(1, fr.shape[0] // 240), :: max(1, fr.shape[1] // 240)]
                vals.append(float(np.percentile(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY), 90)))
        return round(float(np.median(vals)), 1) if vals else None
    finally:
        cap.release()


TEXT_MASKS_V = 2


def text_masks(path: Path, fps: float = 5.0, width: int = 640) -> list[dict]:
    """Text burned into a news clip that would compete with the reel's own headline and subtitles: the source's
    subtitles, and graphics laid over the picture (a "1,125 TRACK KM" card, a name strap, a banner). A graphic is
    text that sits perfectly still while the picture behind it moves, or that pops in or out within one camera
    shot. Scene text (signs, lettering on a train) moves with the camera or stays for the whole shot over a still
    picture; small corner tags and logos that stay all clip long are left alone. [{"from", "to" (clip seconds),
    "box": [x0, y0, x1, y1] (frame fractions)}] for the renderer to blur."""
    from .clip_layout import burned_captions, text_lines, text_tracks
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-vf", f"fps={fps},scale={width}:-2,format=gray",
                          "-f", "rawvideo", "-"], capture_output=True).stdout
    probe = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
                            "-of", "csv=p=0", str(path)], capture_output=True, text=True).stdout.strip().split(",")
    if len(probe) < 2 or not raw:
        return []
    h = max(2, int(round(width * int(probe[1]) / int(probe[0]) / 2)) * 2)
    n = len(raw) // (width * h)
    if n < 3:
        return []
    g = np.frombuffer(raw[:n * width * h], np.uint8).reshape(n, h, width)
    texts = [text_lines(fr, max_h=0.16) for fr in g]
    step = [0.0] + [float(np.abs(g[i].astype(np.int16) - g[i - 1]).mean()) for i in range(1, n)]
    cuts = {i for i, d in enumerate(step) if d > 25}
    edges = sorted({0, n, *cuts})
    out: list[dict] = []

    def add(a: float, b: float, box: list[float], pad: float = 0.02) -> None:
        x0, y0, x1, y1 = box[0] - pad, box[1] - pad, box[0] + box[2] + pad, box[1] + box[3] + pad
        out.append({"from": round(max(0.0, a - 0.5), 2), "to": round(min(n / fps, b + 0.5), 2),
                    "box": [round(max(0.0, x0), 4), round(max(0.0, y0), 4), round(min(1.0, x1), 4),
                            round(min(1.0, y1), 4)]})

    cap = burned_captions([[t for t in ln if t[3] <= 0.09] for ln in texts], fps)
    if cap:
        for a, b in cap["spans"]:
            add(a, b, cap["box"], pad=0.01)
    for a, b, box in _still_overlays(g, fps):
        add(a, b, box, pad=0.035)
    for tr in text_tracks(texts, fps):
        b = tr["box"]
        span = tr["last"] - tr["first"] + 1
        if span / fps < 0.8 or tr["n"] < max(3, 0.6 * span) or b[2] < 0.06:
            continue
        if max(tr["ys"]) - min(tr["ys"]) > 0.025 or max(tr["xs"]) - min(tr["xs"]) > 0.03:
            continue                     # moves with the picture: scene text
        if cap and abs((b[1] + b[3] / 2) - (cap["box"][1] + cap["box"][3] / 2)) < 0.04:
            continue
        whole_clip = tr["n"] > 0.7 * n
        if whole_clip and b[2] * b[3] < 0.02:
            continue                     # a corner tag or logo bug: part of the source's branding, left as it is
        cy = b[1] + b[3] / 2
        if whole_clip and b[2] >= 0.25 and (cy >= 0.7 or cy <= 0.15):
            add(tr["first"] / fps, (tr["last"] + 1) / fps, b)   # a name strap / label kept all clip long
    return _merge_masks(out)


def _merge_masks(masks: list[dict]) -> list[dict]:
    """Overlapping boxes shown at overlapping times (the lines of one graphic) become one box."""
    out: list[dict] = []
    for m in sorted(masks, key=lambda m: (m["from"], m["box"][1])):
        for q in out:
            a, b = m["box"], q["box"]
            near = a[0] <= b[2] + 0.03 and b[0] <= a[2] + 0.03 and a[1] <= b[3] + 0.04 and b[1] <= a[3] + 0.04
            if near and m["from"] <= q["to"] and q["from"] <= m["to"]:
                q["box"] = [min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])]
                q["from"], q["to"] = min(m["from"], q["from"]), max(m["to"], q["to"])
                break
        else:
            out.append(dict(m))
    return out


def _still_overlays(g, fps: float, min_area: float = 0.01, max_area: float = 0.3) -> list[tuple[float, float, list[float]]]:
    """Graphics laid over a moving picture: detailed (edgy) pixels that stay put (0.2 s apart, twice) while the frame around
    them clearly moves. Sky and flat walls also stay put but have no detail. (start s, end s, [x, y, w, h]) per
    graphic, the median box of its sightings."""
    import cv2
    n, h, w = g.shape
    k = max(1, int(round(0.2 * fps)))
    sightings: list[tuple[int, list[float]]] = []
    for i in range(k, n - k):
        a, b, c = (g[j].astype(np.int16) for j in (i - k, i, i + k))
        d1, d2 = np.abs(b - a), np.abs(c - b)
        if min(float(d1.mean()), float(d2.mean())) < 10.0:
            continue                     # the picture is (almost) still: nothing to tell overlays apart by
        edges = cv2.magnitude(cv2.Sobel(g[i], cv2.CV_32F, 1, 0), cv2.Sobel(g[i], cv2.CV_32F, 0, 1)) > 150
        still = ((d1 < 6) & (d2 < 6) & edges).astype(np.uint8)
        still = cv2.morphologyEx(still, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (11, 7)))
        m, _, st, _ = cv2.connectedComponentsWithStats(still, connectivity=8)
        for j in range(1, m):
            x, y, bw, bh, area = (int(v) for v in st[j])
            if not min_area * w * h <= bw * bh <= max_area * w * h or area < 0.3 * bw * bh or bw < 0.08 * w:
                continue
            # the picture right around it must move (a graphic over moving footage); a still wall in a still
            # shot where only people move is scene, not overlay
            px_, py_ = max(4, bw // 3), max(4, bh // 2)
            x0, y0, x1, y1 = max(0, x - px_), max(0, y - py_), min(w, x + bw + px_), min(h, y + bh + py_)
            ring = np.ones((y1 - y0, x1 - x0), bool)
            ring[y - y0:y - y0 + bh, x - x0:x - x0 + bw] = False
            around = float(d1[y0:y1, x0:x1][ring].mean()) if ring.any() else 0.0
            inside = float(d1[y:y + bh, x:x + bw].mean())
            if around < 10.0 or inside > 0.45 * around:
                continue
            sightings.append((i, [x / w, y / h, bw / w, bh / h]))
    groups: list[dict] = []
    for i, bx in sightings:
        for gr in groups:
            ob = gr["boxes"][0]
            ix = max(0.0, min(ob[0] + ob[2], bx[0] + bx[2]) - max(ob[0], bx[0]))
            iy = max(0.0, min(ob[1] + ob[3], bx[1] + bx[3]) - max(ob[1], bx[1]))
            inter = ix * iy
            if inter > 0.5 * (ob[2] * ob[3] + bx[2] * bx[3] - inter) and i - gr["last"] <= 2 * k:
                gr["boxes"].append(bx)
                gr["last"] = i
                break
        else:
            groups.append({"boxes": [bx], "first": i, "last": i})
    out = []
    for gr in groups:
        if len(gr["boxes"]) < 3:
            continue
        med = [float(np.median([b[q] for b in gr["boxes"]])) for q in range(4)]
        out.append((max(0, gr["first"] - k) / fps, (gr["last"] + k + 1) / fps, med))
    return out


def analyze_clip(path: Path, text_hint: str = "") -> dict:
    """A moving, subject-aware crop track, letterbox/ticker box and per-shot layouts (newsreels.reframe) plus
    the middle frame's faces and the graphic flag (screen recordings of web pages count as graphics)."""
    import cv2

    from .reframe import VERSION, analyze_video, track_at
    a = analyze_video(path)
    w, h = a["px"]
    dur = a["track"][-1][0] if a.get("track") else 0
    focus0 = [0.5, 0.5]
    try:
        png = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{dur / 2:.2f}", "-i", str(path), "-frames:v", "1",
                              "-f", "image2pipe", "-vcodec", "png", "-"], capture_output=True, check=True).stdout
        img = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_COLOR)
        if img is not None:
            k = min(1.0, 900 / max(img.shape[:2]))
            small = cv2.resize(img, (int(img.shape[1] * k), int(img.shape[0] * k))) if k < 1 else img
            focus0 = _legacy_focus(cv2.equalizeHist(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)))
    except Exception:  # noqa: BLE001
        pass
    fx, fy = track_at(a["track"], dur / 2)
    graphic = a.get("graphic_share", 0) >= 0.5 or bool(GRAPHIC_WORDS.search(text_hint))
    return {**{k: v for k, v in a.items() if k not in ("mid_faces", "graphic_share")},
            "faces": [[round(float(v), 4) for v in f[:4]] for f in a.get("mid_faces") or []],
            "focus": [round(fx, 3), round(fy, 3)], "graphic": graphic, "aspect": round(w / h, 3),
            "focus0": focus0, "v": VERSION}
