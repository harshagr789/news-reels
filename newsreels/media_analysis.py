"""Image analysis for framing and quality: faces, a focus point for 9:16 crops, and a 'graphic' flag for
screenshots, charts and other flat graphics (which should not open a reel)."""
from __future__ import annotations

import re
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


def analyze_image(path: Path, text_hint: str = "", img=None) -> dict:
    import cv2
    img = _load(path) if img is None else img
    if img is None:
        return {"faces": [], "focus": [0.5, 0.4], "graphic": bool(GRAPHIC_WORDS.search(text_hint)), "score": None}
    h, w = img.shape[:2]
    scale = 900 / max(h, w) if max(h, w) > 900 else 1.0
    small = cv2.resize(img, (int(w * scale), int(h * scale))) if scale < 1 else img
    gray = cv2.equalizeHist(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY))
    faces = _faces(gray)
    if faces:
        areas = [fw * fh for (_, _, fw, fh) in faces]
        fx = sum((x + fw / 2) * a for (x, _, fw, _), a in zip(faces, areas)) / sum(areas)
        fy = sum((y + fh / 2) * a for (_, y, _, fh), a in zip(faces, areas)) / sum(areas)
    else:
        fx, fy = _salient_center(gray)
    score, white = graphic_score(small)
    return {"faces": [[round(float(v), 4) for v in f] for f in faces], "focus": [round(float(fx), 3), round(float(fy), 3)],
            "graphic": is_graphic(score, white, text_hint), "score": round(score, 3), "white": round(white, 3),
            "aspect": round(w / h, 3)}


def analyze_clip(path: Path, text_hint: str = "") -> dict:
    """Analyse the middle frame of a clip (screen recordings of web pages count as graphics)."""
    import subprocess

    import cv2
    try:
        dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                                    str(path)], capture_output=True, text=True, check=True).stdout.strip())
        png = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{dur / 2:.2f}", "-i", str(path), "-frames:v", "1",
                              "-f", "image2pipe", "-vcodec", "png", "-"], capture_output=True, check=True).stdout
        img = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_COLOR)
    except Exception:  # noqa: BLE001
        img = None
    a = analyze_image(path, text_hint, img=img) if img is not None else \
        {"faces": [], "focus": [0.5, 0.5], "graphic": bool(GRAPHIC_WORDS.search(text_hint)), "score": None}
    a["focus"] = [0.5, 0.5]  # clips are already cut to 9:16 by the media agent
    return a
