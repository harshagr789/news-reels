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
