"""Clip reels: what the 9:16 picture shows and how it is cut from the source (used by clips.stage_frame).

  analyse()        one pass over public/clip.mp4: faces (mouth motion, eye contrast, sharpness), camera cuts on their
                   exact frame, text-like lines per sample
  speaker_turns()  in a two-shot, who is framed per speaking turn (transcript turn marks, else mouth motion), held
                   at least 1.5 s
  plan_picture()   per camera shot: crop (follow the speaker), stack (two people, top and bottom), slide (the slide or
                   screen on top, the speaker below), broll (faceless footage: its most salient part) or contain
                   (graphics and text: the whole frame over a blurred copy)
  overlays         burned-in captions and pop-up banners the picture would cut are covered with a blur; lower thirds
                   that fit are kept whole by moving the crop; logos and bugs are never covered
  best_cover()     the cover frame from the whole clip (big, sharp, eyes open, talking, no text on it)
  compose()        public/picture.mp4: the 1080x1920 picture cut from the source at its own resolution (Lanczos), so
                   Remotion only adds the headline and subtitles
"""
from __future__ import annotations

import math
import subprocess
from pathlib import Path

from . import clips

OUT_W, OUT_H = 1080, 1920
SEAM = 6                    # dark line between the two panels of a stack / slide layout
STACK_H = (OUT_H - SEAM) // 2
SLIDE_TOP = 150             # the slide sits below Instagram's top bar
SLIDE_MAX_H = 760
SPECIAL_MIN_S = 2.5         # stack/slide only for camera shots at least this long
MAX_UPSCALE = 2.6           # a panel is never cut from fewer source pixels than its size / this


# ------------------------------------------------------------------ analysis
def _even(x: float) -> int:
    return max(2, int(round(x / 2)) * 2)


def analyse(video: Path, fps: float = 5.0, width: int = 960, gray_width: int = 640) -> dict:
    """Faces per sample ([x, y, w, h, mouth, eyes, sharp] normalised; [x, y, w, h] with the Haar fallback), tiny
    faces (too small to frame, but they show people are there), camera cuts (sample indices) and their exact
    times, text-like lines per sample and small gray frames for the layout decisions."""
    import cv2
    import numpy as np

    info = clips.ffprobe(video)
    W, H = int(info["width"]), int(info["height"])
    width = min(width, W) if W >= 320 else W
    hh = _even(width * H / W)
    gh = _even(gray_width * H / W)
    det = clips._yunet(width, 1)
    fmt = "bgr24" if det else "gray"
    proc = subprocess.Popen(["ffmpeg", "-v", "error", "-i", str(video), "-vf", f"fps={fps},scale={width}:{hh}",
                             "-f", "rawvideo", "-pix_fmt", fmt, "-"], stdout=subprocess.PIPE)
    size = width * hh * (3 if det else 1)
    if det:
        det.setInputSize((width, hh))
    samples, tiny, cuts, grays, texts = [], [], set(), [], []
    prev = prevh = prevg = prevz = None
    i = -1
    while True:
        buf = proc.stdout.read(size)
        if len(buf) < size:
            break
        i += 1
        fr = np.frombuffer(buf, np.uint8).reshape(hh, width, *([3] if det else []))
        g = cv2.cvtColor(fr, cv2.COLOR_BGR2GRAY) if det else fr
        small = cv2.resize(g, (32, 18), interpolation=cv2.INTER_AREA).astype(np.int16)
        hist = cv2.calcHist([g], [0], None, [32], [0, 256])
        hist = hist / max(1.0, float(hist.sum()))
        z = (small - small.mean()) / (small.std() + 4.0)
        step = float(np.abs(small - prev).mean()) if prev is not None else 0.0
        # a cut changes the picture (dark shots: its pattern) or its brightness mix (charts, slides) at once
        cut = prev is not None and (step > 15 or float(np.abs(hist - prevh).sum()) > 0.3
                                    or (float(np.abs(z - prevz).mean()) > 0.8 and step > 4))
        if cut:
            cuts.add(i)
        small_faces: list = []
        if det:
            samples.append(clips._dnn_faces(det, fr, g, None if cut else prevg, extra=True, tiny=small_faces))
        else:
            from .media_analysis import _faces
            samples.append([list(f) for f in _faces(cv2.equalizeHist(g))])
        tiny.append(small_faces)
        gs = cv2.resize(g, (gray_width, gh), interpolation=cv2.INTER_AREA)
        grays.append(gs)
        texts.append(text_lines(gs))
        prev, prevh, prevg, prevz = small, hist, g, z
    proc.stdout.close()
    if proc.wait() != 0:
        raise RuntimeError(f"ffmpeg could not read {video}")
    return {"fps": fps, "width": W, "height": H, "samples": samples, "tiny": tiny, "cuts": cuts,
            "cut_times": exact_cut_times(video, cuts, fps), "texts": texts,
            "gray": np.stack(grays) if grays else np.zeros((0, gh, gray_width), np.uint8)}


def exact_cut_times(video: Path, cuts: set[int], fps: float, rate: int = 30) -> dict[int, float]:
    """The second each sampled cut really happens: the frame (at `rate` fps) with the biggest change between
    the two samples around it, so the crop jumps on the cut frame instead of up to 1/fps s late."""
    import numpy as np
    if not cuts:
        return {}
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(video), "-vf", f"fps={rate},scale=48:28,format=gray",
                          "-f", "rawvideo", "-"], capture_output=True).stdout
    n = len(raw) // (48 * 28)
    if n < 2:
        return {}
    fr = np.frombuffer(raw[:n * 48 * 28], np.uint8).reshape(n, 28, 48).astype(np.int16)
    return cut_frames(np.abs(fr[1:] - fr[:-1]).mean(axis=(1, 2)), cuts, fps, rate)


def _last_frame(i: int, fps: float, rate: int) -> int:
    """The `rate`-fps frame that ffmpeg's fps=`fps` filter keeps as sample i: the last input frame of the slot
    centred on i/fps (at 5 from 30 fps: frame 6i + 2)."""
    return int(math.ceil((i + 0.5) * rate / fps - 1e-9)) - 1


def cut_frames(diff, cuts, fps: float, rate: int = 30) -> dict[int, float]:
    """{sample: second of the cut}: the frame with the biggest change (diff[k - 1] = change into frame k) after
    the frame shown as sample i - 1 and up to the frame shown as sample i."""
    import numpy as np
    n = len(diff) + 1
    out = {}
    for i in sorted(cuts):
        lo = max(1, _last_frame(i - 1, fps, rate) + 1)
        hi = min(n - 1, _last_frame(i, fps, rate))
        if hi < lo:
            continue
        k = lo + int(np.argmax(diff[lo - 1:hi]))
        out[i] = round(k / rate, 3)
    return out


def text_lines(gray, max_h: float = 0.075) -> list[tuple[float, float, float, float]]:
    """Text-like lines in a small gray frame: [x, y, w, h] normalised. Letters are small blobs, brighter or darker
    than what is around them (top-hat / black-hat), of similar height; four or more of them side by side make a
    line. (Ribbons and panel borders are not letter-shaped; the callers also require a line to sit still.)
    `max_h`: tallest letter as a share of the frame height (raise it to find big graphic type)."""
    import cv2
    import numpy as np
    h, w = gray.shape
    k = cv2.getStructuringElement(cv2.MORPH_RECT, (max(9, int(h * max_h * 0.6)), max(9, int(h * max_h * 0.6))))
    out = []
    for img in (cv2.morphologyEx(gray, cv2.MORPH_TOPHAT, k), cv2.morphologyEx(gray, cv2.MORPH_BLACKHAT, k)):
        bw = (img >= 55).astype(np.uint8)
        n, lab, st, cen = cv2.connectedComponentsWithStats(bw, connectivity=8)
        if n < 5:
            continue
        hs, ws, area = st[:, 3], st[:, 2], st[:, 4]
        ok = (hs >= max(3, 0.011 * h)) & (hs <= max_h * h) & (ws <= 3.2 * hs + 2) & (area >= 5)
        ok[0] = False
        ids = np.nonzero(ok)[0]
        if len(ids) < 4:
            continue
        chars = np.isin(lab, ids).astype(np.uint8)
        gap = max(3, int(round(0.014 * w)))
        lines = cv2.morphologyEx(chars, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (gap, 1)))
        m, llab, lst, _ = cv2.connectedComponentsWithStats(lines, connectivity=8)
        cx, cy = cen[ids, 0].astype(int).clip(0, w - 1), cen[ids, 1].astype(int).clip(0, h - 1)
        owner = llab[cy, cx]
        counts = np.bincount(owner, minlength=m)
        for j in range(1, m):
            x, y, bw_, bh = (int(v) for v in lst[j][:4])
            mine = ids[owner == j]
            if counts[j] < 4 or bw_ < 0.04 * w or bw_ < 2.5 * bh or bh > max(0.1, 1.35 * max_h) * h:
                continue
            hh = hs[mine]
            if float(hh.std()) > 0.45 * float(hh.mean()):
                continue
            out.append((round(x / w, 4), round(y / h, 4), round(bw_ / w, 4), round(bh / h, 4)))
    return out


def shots(n: int, cuts) -> list[tuple[int, int]]:
    bounds = [0] + sorted(c for c in cuts if 0 < c < n) + [n]
    return [(a, b) for a, b in zip(bounds, bounds[1:]) if b > a]


# ------------------------------------------------------------------ who is framed: per speaking turn
def _rivals(samples: list[list], a: int, b: int, share: float = 0.35, seen: float = 0.3) -> list[dict]:
    """Face groups of comparable size seen in a good part of shot [a, b), biggest first."""
    groups = clips._face_groups([f for j in range(a, b) for f in samples[j]])
    if not groups:
        return []
    top = max(g["score"] for g in groups)
    return sorted((g for g in groups if g["score"] >= share * top and len(g["xs"]) >= seen * (b - a)),
                  key=lambda g: -g["score"])


def _group_of(f: list, groups: list[dict]) -> int | None:
    cx = f[0] + f[2] / 2
    for k, g in enumerate(groups):
        if g["lo"] - 0.03 <= cx <= g["hi"] + 0.03:
            return k
    return None


def _talker(block, ratio: float, floor: float = 3.0) -> int | None:
    """The rival whose mouth clearly moves most in `block` (samples x rivals of mouth motion, nan = not seen)."""
    import warnings
    import numpy as np
    with warnings.catch_warnings():   # a rival not seen in the window: all-NaN column
        warnings.simplefilter("ignore", RuntimeWarning)
        med = np.nanmedian(block, axis=0) if block.size else np.array([])
    med = np.where(np.isnan(med), -1.0, med)
    if med.size < 2:
        return None
    order = np.argsort(-med)
    top, second = float(med[order[0]]), float(med[order[1]])
    return int(order[0]) if top >= floor and top >= ratio * max(second, 0.5) else None


def speaker_turns(samples: list[list], cuts: set[int], fps: float, turns=(), min_hold: float = 1.5
                  ) -> tuple[list[float | None], dict[int, float]]:
    """Who the crop holds in shots with two or more faces of comparable size, per speaking TURN rather than per
    shot. The shot is split at the transcript's speaker-change marks (`turns`, reel seconds) when there are any,
    else where the mouth that moves most changes; each window frames the face whose mouth clearly moves most in it
    (an unclear window keeps the previous speaker). Windows shorter than `min_hold` s join a neighbour.
    Returns (speaker centre x per sample or None = decide per shot, {sample: exact second} where the framed
    person changes inside a shot - the crop cuts there like on a camera cut)."""
    import numpy as np
    n = len(samples)
    sx: list[float | None] = [None] * n
    switches: dict[int, float] = {}
    hold = max(1, int(round(min_hold * fps)))
    for a, b in shots(n, cuts):
        if b - a < 2 * hold:
            continue
        rivals = _rivals(samples, a, b)
        if len(rivals) < 2:
            continue
        rivals = rivals[:4]
        m = np.full((b - a, len(rivals)), np.nan)
        for j in range(a, b):
            for f in samples[j]:
                k = _group_of(f, rivals)
                if k is not None and len(f) > 4 and f[4] is not None:
                    m[j - a, k] = f[4] if np.isnan(m[j - a, k]) else max(m[j - a, k], f[4])
        marks = sorted({int(math.ceil(t * fps - 1e-6)) for t in turns if a + hold <= t * fps <= b - hold})
        edges, exact = [a], {}
        for k in marks:
            if k - edges[-1] >= hold:
                edges.append(k)
                exact[k] = min((t for t in turns if int(math.ceil(t * fps - 1e-6)) == k), default=k / fps)
        if len(edges) > 1:   # turn marks: one window per turn
            edges.append(b)
            labels = [_talker(m[x - a:y - a], 1.3) for x, y in zip(edges, edges[1:])]
            wins = list(zip(edges, edges[1:], labels))
        else:                # no marks: follow whose mouth moves most, smoothed over ~1.2 s
            w = max(3, int(round(1.2 * fps)) | 1)
            lab = []
            for j in range(b - a):
                lab.append(_talker(m[max(0, j - w // 2):j + w // 2 + 1], 1.5))
            wins = []
            for j, lb in enumerate(lab):
                if wins and (lb is None or lb == wins[-1][2]):
                    wins[-1][1] = a + j + 1
                elif wins and wins[-1][2] is None:
                    wins[-1][1], wins[-1][2] = a + j + 1, lb
                else:
                    wins.append([a + j, a + j + 1, lb])
            changed = True
            while changed and len(wins) > 1:
                changed = False
                for k, (x, y, _) in enumerate(wins):
                    if y - x < hold:
                        nb = k - 1 if k > 0 else k + 1
                        wins[nb][0], wins[nb][1] = min(wins[nb][0], x), max(wins[nb][1], y)
                        del wins[k]
                        merged = []
                        for wv in wins:
                            if merged and merged[-1][2] == wv[2]:
                                merged[-1][1] = wv[1]
                            else:
                                merged.append(wv)
                        wins, changed = merged, True
                        break
            wins = [tuple(wv) for wv in wins]
        if all(lb is None for _, _, lb in wins):
            continue
        first = next(lb for _, _, lb in wins if lb is not None)
        cur, last = first, None
        for x, y, lb in wins:
            cur = lb if lb is not None else cur
            xs = sorted(rivals[cur]["xs"])
            cx = xs[len(xs) // 2]
            for j in range(x, y):
                sx[j] = cx
            if last is not None and cur != last:
                switches[x] = round(float(exact.get(x, x / fps)), 3)
            last = cur
    return sx, switches


# ------------------------------------------------------------------ geometry helpers
def panel_box(face: list, out_w: int, out_h: int, W: int, H: int, *, face_mult: float = 3.6, face_at: float = 0.4,
              max_w: float | None = None, keep_out: list | None = None) -> list[float]:
    """Source box [x, y, w, h] (normalised) for a panel of out_w x out_h around `face`: about `face_mult` face
    heights tall, never cut from fewer pixels than the panel / MAX_UPSCALE (when the source allows), no wider than
    `max_w` (normalised: keeps the other person out), the face `face_at` from the top. `keep_out`: a box (the
    slide) the panel should not overlap sideways when there is room."""
    aspect = out_w / out_h
    fx, fy, fw, fh = face[:4]
    ph = max(fh * H * face_mult, out_h / MAX_UPSCALE)
    ph = min(ph, H, W / aspect)
    pw = ph * aspect
    if max_w is not None and pw > max_w * W:
        pw = max(max_w * W, fw * W * 1.6)
        ph = min(H, pw / aspect)
        pw = ph * aspect
    cx, cy = (fx + fw / 2) * W, (fy + fh / 2) * H
    x0 = min(max(0.0, cx - pw / 2), W - pw)
    if keep_out is not None:
        kx0, kx1 = keep_out[0] * W, (keep_out[0] + keep_out[2]) * W
        if kx1 <= cx and x0 < kx1 <= W - pw and kx1 <= fx * W:
            x0 = kx1
        elif kx0 >= cx and x0 + pw > kx0 and kx0 - pw >= 0 and kx0 >= (fx + fw) * W:
            x0 = kx0 - pw
    y0 = min(max(0.0, cy - face_at * ph), H - ph)
    return [round(x0 / W, 4), round(y0 / H, 4), round(pw / W, 4), round(ph / H, 4)]


def slide_rects(slide: list, W: int, H: int) -> tuple[tuple[int, int, int, int], tuple[int, int, int, int]]:
    """Where a slide layout puts the slide and the speaker in the reel: (x, y, w, h) each."""
    bw, bh = slide[2] * W, slide[3] * H
    sh = min(SLIDE_MAX_H, int(round(OUT_W * bh / bw)))
    sw = min(OUT_W, int(round(sh * bw / bh)))
    y = SLIDE_TOP + sh + SEAM
    return ((OUT_W - sw) // 2, SLIDE_TOP, sw, sh), (0, y, OUT_W, OUT_H - y)


def _median_box(faces: list[list]) -> list[float]:
    import numpy as np
    return [float(v) for v in np.median(np.array([f[:4] for f in faces]), axis=0)]


def _text_heavy(texts: list[list], a: int, b: int) -> bool:
    """Charts, slides, title cards: several text lines in most samples of [a, b)."""
    counts = sorted(len(texts[j]) for j in range(a, b))
    area = sorted(sum(t[2] * t[3] for t in texts[j]) for j in range(a, b))
    return bool(counts) and (counts[len(counts) // 2] >= 3 or area[len(area) // 2] >= 0.02)


def _text_wider_than(texts: list[list], a: int, b: int, width: float, share: float = 0.3) -> bool:
    """Text on screen in at least `share` of [a, b) spreads wider than `width` (a crop would cut it)."""
    import numpy as np
    with_text = [texts[j] for j in range(a, b) if texts[j]]
    if len(with_text) < share * (b - a):
        return False
    lefts = [t[0] for lines in with_text for t in lines]
    rights = [t[0] + t[2] for lines in with_text for t in lines]
    return float(np.percentile(rights, 90) - np.percentile(lefts, 10)) > width


def saliency_x(gray, crop_w: float) -> float:
    """Centre x of the crop window holding most of a faceless shot's salient detail (spectral residual saliency
    plus motion, with a mild pull to the middle)."""
    import cv2
    import numpy as np
    if len(gray) == 0 or crop_w >= 1:
        return 0.5
    step = max(1, len(gray) // 12)
    acc = np.zeros(96, np.float64)
    prev = None
    for g in gray[::step]:
        s = cv2.resize(g, (96, 54), interpolation=cv2.INTER_AREA).astype(np.float32)
        f = np.fft.fft2(s)
        amp = np.log(np.abs(f) + 1e-6)
        sal = np.abs(np.fft.ifft2(np.exp(amp - cv2.blur(amp, (3, 3)) + 1j * np.angle(f)))) ** 2
        sal = cv2.GaussianBlur(sal.astype(np.float32), (0, 0), 3)
        col = sal.sum(axis=0) / max(1e-6, float(sal.sum()))
        if prev is not None:
            mot = np.abs(s - prev).sum(axis=0)
            col = col + 0.5 * mot / max(1e-6, float(mot.sum()))
        acc += col
        prev = s
    xs = (np.arange(96) + 0.5) / 96
    acc *= 1.0 - 0.35 * np.abs(xs - 0.5) * 2
    win = max(1, int(round(crop_w * 96)))
    sums = np.convolve(acc, np.ones(win), mode="valid")
    k = int(np.argmax(sums))
    return round(min(1 - crop_w / 2, max(crop_w / 2, (k + win / 2) / 96)), 4)


def split_line(gray, lo: float, hi: float) -> bool:
    """A remote split screen: a straight vertical seam between x=lo and x=hi (normalised) through most rows."""
    import numpy as np
    if len(gray) == 0:
        return False
    g = gray[:: max(1, len(gray) // 10)].astype(np.int16)
    _, h, w = g.shape
    a, b = max(3, int(lo * w)), min(w - 3, int(hi * w))
    if b <= a:
        return False
    e = (np.abs(g[:, int(0.1 * h):int(0.9 * h), a + 2:b + 2] - g[:, int(0.1 * h):int(0.9 * h), a - 2:b - 2]) > 18)
    return bool((e.mean(axis=1) >= 0.75).mean(axis=0).max() >= 0.6)


def _still_area(gray, box: list, thresh: float = 2.0) -> bool:
    """Nothing moves in `box` over the shot (a photo or graphic): the mean temporal std stays under `thresh`."""
    import numpy as np
    if len(gray) < 3:
        return True
    _, h, w = gray.shape
    xa, ya = max(0, int(box[0] * w)), max(0, int(box[1] * h))
    xb, yb = min(w, max(xa + 2, int((box[0] + box[2]) * w))), min(h, max(ya + 2, int((box[1] + box[3]) * h)))
    return float(gray[:, ya:yb, xa:xb].astype(np.float32).std(axis=0).mean()) < thresh


def _seam(img, people: list[list], lo: float = 0.2) -> float | None:
    """x (normalised) of a composite's seam between the slide and the camera picture: the straight vertical edge,
    on the far side of the speaker, that runs through the most rows of the shot's mean image."""
    import numpy as np
    h, w = img.shape
    if not people:
        return None
    xs = sorted(f[0] + f[2] / 2 for f in people)
    ws = sorted(f[2] for f in people)
    fx, fw = xs[len(xs) // 2], ws[len(ws) // 2]
    if fx >= 0.5:
        cols = range(max(3, int(lo * w)), max(4, int((fx - 2.5 * fw) * w)))
    else:
        cols = range(int((fx + 2.5 * fw) * w), min(w - 3, int((1 - lo) * w)))
    m = img.astype(np.float32)
    best, at = 0.0, None
    for c in cols:
        e = float((np.abs(m[:, c + 2] - m[:, c - 2]) > 8).mean())
        if e > best:
            best, at = e, c
    return round(at / w, 4) if at is not None and best >= 0.35 else None


def find_slide(gray, texts: list[list], people: list[list]) -> tuple[list[float], float | None] | None:
    """The slide or screen in a slide+speaker composite (or a stage shot with a big screen): still, detailed
    cells (still in most 2-second windows: a slide may change now and then) with a flat background (slides are
    flat; shelves, rugs and crowds are textured), on the far side of the composite's seam from the speaker when
    there is a seam, else the largest such region away from people. It must hold text lines, or sit beside a
    seam. `people`: face boxes seen in the shot (their bodies are excluded). Returns ([x, y, w, h], seam x or
    None), or None."""
    import cv2
    import numpy as np
    if len(gray) < 3 or not people:
        return None
    win = 10
    stills = [gray[i:i + win].astype(np.float32).std(axis=0) < 8 for i in range(0, max(1, len(gray) - win // 2), win)
              if len(gray[i:i + win]) >= 3]
    if not stills:
        return None
    still = np.mean(stills, axis=0)
    g = gray[:: max(1, len(gray) // 16)]
    k, h, w = g.shape
    edges = np.mean([cv2.Canny(x, 50, 150) > 0 for x in g], axis=0)
    flat = np.mean([cv2.morphologyEx(x, cv2.MORPH_GRADIENT, np.ones((3, 3), np.uint8)) < 10 for x in g], axis=0)
    cs = max(8, w // 40)
    gh, gw = h // cs, w // cs
    if gh < 4 or gw < 4:
        return None

    def cellmean(a):
        return a[:gh * cs, :gw * cs].reshape(gh, cs, gw, cs).mean(axis=(1, 3))
    e, st = cellmean(edges), cellmean(still)
    cells = ((e >= 0.03) & (st >= 0.6)).astype(np.uint8)
    blocked = np.zeros_like(cells)
    for fx, fy, fw, fh in (f[:4] for f in people):
        x0, x1 = int((fx - 1.6 * fw) * gw), int(math.ceil((fx + fw + 1.6 * fw) * gw))
        blocked[max(0, int((fy - 0.6 * fh) * gh)):, max(0, x0):min(gw, x1)] = 1
    seam = _seam(g.mean(axis=0), people)
    if seam is not None:
        xs = sorted(f[0] + f[2] / 2 for f in people)
        right = xs[len(xs) // 2] >= seam
        c = int(round(seam * gw))
        blocked[:, c:] = 1 if right else blocked[:, c:]
        blocked[:, :c] = blocked[:, :c] if right else 1
    cells[blocked > 0] = 0
    cells = cv2.dilate(cells, np.ones((3, 3), np.uint8))
    cells[blocked > 0] = 0
    n, lab, stats, _ = cv2.connectedComponentsWithStats(cells, connectivity=4)
    if n < 2:
        return None
    if seam is not None:   # everything on the slide's side (a slide is often several separate blocks)
        keep = [j for j in range(1, n) if stats[j][cv2.CC_STAT_AREA] >= 4]
        if not keep:
            return None
        x0 = min(stats[j][0] for j in keep)
        y0 = min(stats[j][1] for j in keep)
        x1 = max(stats[j][0] + stats[j][2] for j in keep)
        y1 = max(stats[j][1] + stats[j][3] for j in keep)
        bx, by, bw, bh = x0, y0, x1 - x0, y1 - y0
    else:
        best = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
        bx, by, bw, bh = (int(v) for v in stats[best][:4])
    box = [bx / gw, by / gh, bw / gw, bh / gh]
    if box[2] * box[3] < 0.08 or box[2] < 0.22 or box[3] < 0.18 or box[2] / max(box[3], 1e-6) > 3.2:
        return None
    ya, yb, xa, xb = int(box[1] * h), int((box[1] + box[3]) * h), int(box[0] * w), int((box[0] + box[2]) * w)
    flatness = float(flat[ya:yb, xa:xb].mean())
    if flatness < 0.55:
        return None
    inside = sorted(sum(1 for t in texts[j] if box[0] <= t[0] + t[2] / 2 <= box[0] + box[2]
                        and box[1] <= t[1] + t[3] / 2 <= box[1] + box[3]) for j in range(len(texts)))
    worded = bool(inside) and inside[len(inside) // 2] >= 2
    if not worded and not (flatness >= 0.7 and seam is not None):
        return None
    pad = 0.012
    x, y = max(0.0, box[0] - pad), max(0.0, box[1] - pad)
    if seam is not None:   # never across the seam
        x1 = min(box[0] + box[2] + pad, seam) if box[0] < seam else box[0] + box[2] + pad
        x = max(x, seam) if box[0] >= seam else x
        bw_ = x1 - x
    else:
        bw_ = box[2] + 2 * pad
    return ([round(x, 4), round(y, 4), round(min(1 - x, bw_), 4), round(min(1 - y, box[3] + 2 * pad), 4)], seam)


# ------------------------------------------------------------------ burned-in text and pop-ups
def text_tracks(texts: list[list], fps: float) -> list[dict]:
    """Text lines linked over time (same rows, overlapping columns, at most 0.4 s apart): {"box" (union), "first",
    "last" (sample indices), "n" (samples seen), "ys" (centre y per sighting), "ws" (widths), "xs" (centre x)}."""
    tracks: list[dict] = []
    gap = max(1, int(round(0.4 * fps)))
    for i, lines in enumerate(texts):
        for t in lines:
            cy = t[1] + t[3] / 2
            best = None
            for tr in tracks:
                if i - tr["last"] > gap:
                    continue
                bx = tr["box"]
                if abs(cy - tr["ys"][-1]) <= max(0.012, 0.6 * t[3]) and t[0] < bx[0] + bx[2] and bx[0] < t[0] + t[2]:
                    best = tr
                    break
            if best is None:
                best = {"box": list(t), "first": i, "last": i, "n": 0, "ys": [], "ws": [], "xs": [], "seen": set()}
                tracks.append(best)
            b = best["box"]
            x0, y0 = min(b[0], t[0]), min(b[1], t[1])
            best["box"] = [x0, y0, max(b[0] + b[2], t[0] + t[2]) - x0, max(b[1] + b[3], t[1] + t[3]) - y0]
            best["last"] = i
            if i not in best["seen"]:
                best["seen"].add(i)
                best["n"] += 1
            best["ys"].append(cy)
            best["ws"].append(t[2])
            best["xs"].append(t[0] + t[2] / 2)
    return tracks


def burned_captions(texts: list[list], fps: float, faces: list[list | None] | None = None) -> dict | None:
    """The source's own subtitles: centred lines low in the frame, at a steady height, in at least 30% of the clip,
    whose width keeps changing (the words change). {"box": [x, y, w, h], "spans": [[t0, t1], ...]} or None."""
    import numpy as np
    n = len(texts)
    rows = []
    for i, lines in enumerate(texts):
        merged: list[list[float]] = []   # words of one line can come apart: join boxes on the same row
        for t in sorted((t for t in lines if t[1] + t[3] / 2 >= 0.6), key=lambda t: t[0]):
            cy = t[1] + t[3] / 2
            m = next((m for m in merged if abs((m[1] + m[3]) / 2 - cy) <= 0.6 * t[3]), None)
            if m is None:
                merged.append([t[0], t[1], t[0] + t[2], t[1] + t[3]])
            else:
                m[:] = [min(m[0], t[0]), min(m[1], t[1]), max(m[2], t[0] + t[2]), max(m[3], t[1] + t[3])]
        cands = [m for m in merged if abs((m[0] + m[2]) / 2 - 0.5) <= 0.15 and m[2] - m[0] >= 0.08]
        if cands:
            x0, y0, x1, y1 = max(cands, key=lambda m: m[3])   # subtitles are the lowest centred line
            rows.append((i, x0, y0, x1, y1))
    if n == 0 or len(rows) < 0.3 * n:
        return None
    ymed = float(np.median([(r[2] + r[4]) / 2 for r in rows]))
    rows = [r for r in rows if abs((r[2] + r[4]) / 2 - ymed) <= 0.03]
    if len(rows) < 0.3 * n:
        return None
    ys = np.array([(r[2] + r[4]) / 2 for r in rows])
    ws = np.array([r[3] - r[1] for r in rows])
    if float(ys.std()) > 0.03 or float(ws.std()) < 0.02:
        return None
    y0 = float(np.percentile([r[2] for r in rows], 3)) - 0.015
    y1 = float(np.percentile([r[4] for r in rows], 97)) + 0.015
    x0, x1 = float(np.percentile([r[1] for r in rows], 3)) - 0.03, float(np.percentile([r[3] for r in rows], 97)) + 0.03
    box = [max(0.0, x0), max(0.0, y0), min(1.0, x1) - max(0.0, x0), min(1.0, y1) - max(0.0, y0)]
    if faces:   # a face inside the band: not captions (or captions we cannot cover)
        hit = sum(1 for f in faces if f and f[1] + f[3] > box[1] + 0.02 and f[1] < box[1] + box[3]
                  and f[0] < box[0] + box[2] and box[0] < f[0] + f[2])
        if hit > 0.1 * n:
            return None
    return {"box": [round(v, 4) for v in box], "spans": _spans([r[0] for r in rows], fps, n)}


def _spans(idx: list[int], fps: float, n: int, pad: float = 0.3, join: float = 1.0) -> list[list[float]]:
    out: list[list[float]] = []
    for i in sorted(idx):
        a, b = max(0.0, i / fps - pad), min(n / fps, (i + 1) / fps + pad)
        if out and a - out[-1][1] <= join:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return [[round(a, 2), round(b, 2)] for a, b in out]


def popups(texts: list[list], fps: float, captions: dict | None = None, gray=None, cuts=()) -> list[dict]:
    """Graphics with text that pop up at the top or bottom of the frame while the shot goes on: lower thirds,
    question banners, subscribe / sponsor pop-ups. A pop-up appears or disappears inside a camera shot (scene text
    such as a laptop logo lasts the whole shot), sits perfectly still (text on a moving person's clothes does not)
    and is not on screen most of the clip (corner logos and bugs are never listed). {"box", "from", "to"}."""
    import numpy as np
    n = len(texts)
    edges = sorted({0, n, *(c for c in cuts if 0 < c < n)})
    out = []
    for tr in text_tracks(texts, fps):
        b = tr["box"]
        cy = b[1] + b[3] / 2
        span = tr["last"] - tr["first"] + 1
        if not (cy >= 0.6 or cy <= 0.22) or span / fps < 1.0 or tr["n"] < 0.6 * span or b[2] < 0.07:
            continue
        if tr["n"] > 0.7 * n:            # on screen nearly all the time: a logo, bug or still banner
            continue
        if max(tr["ys"]) - min(tr["ys"]) > 0.012 or max(tr["xs"]) - min(tr["xs"]) > 0.03:
            continue
        if captions:
            c = captions["box"]
            if c[1] - 0.01 <= cy <= c[1] + c[3] + 0.01 and abs(b[0] + b[2] / 2 - 0.5) <= 0.15:
                continue
        s0 = max(e for e in edges if e <= tr["first"])
        s1 = min(e for e in edges if e > tr["last"]) if any(e > tr["last"] for e in edges) else n
        if tr["first"] - s0 < 2 and s1 - tr["last"] - 1 < 2:
            continue                     # there for the whole shot: part of the scene
        if gray is not None and len(gray) >= n:
            g = gray[tr["first"]:tr["last"] + 1]
            hh, ww = g.shape[1:]
            ya, yb = int(b[1] * hh), max(int(b[1] * hh) + 1, int((b[1] + b[3]) * hh))
            xa, xb = int(b[0] * ww), max(int(b[0] * ww) + 1, int((b[0] + b[2]) * ww))
            if len(g) > 1 and float(g[:, ya:yb, xa:xb].astype(np.float32).std(axis=0).mean()) > 6:
                continue
        out.append({"box": [round(float(v), 4) for v in b], "from": round(tr["first"] / fps, 2),
                    "to": round((tr["last"] + 1) / fps, 2)})
    return _merge_popups(out)


def _merge_popups(pops: list[dict]) -> list[dict]:
    """Lines of one graphic (a two-line banner, a name and a title) shown together become one pop-up."""
    out: list[dict] = []
    for p in sorted(pops, key=lambda p: (p["from"], p["box"][1])):
        for q in out:
            overlap = min(p["to"], q["to"]) - max(p["from"], q["from"])
            pb, qb = p["box"], q["box"]
            near = pb[1] <= qb[1] + qb[3] + 0.08 and qb[1] <= pb[1] + pb[3] + 0.08
            if near and overlap >= 0.5 * min(p["to"] - p["from"], q["to"] - q["from"]):
                x0, y0 = min(pb[0], qb[0]), min(pb[1], qb[1])
                x1, y1 = max(pb[0] + pb[2], qb[0] + qb[2]), max(pb[1] + pb[3], qb[1] + qb[3])
                q["box"] = [round(x0, 4), round(y0, 4), round(x1 - x0, 4), round(y1 - y0, 4)]
                q["from"], q["to"] = min(p["from"], q["from"]), max(p["to"], q["to"])
                q["line_h"] = min(q.get("line_h", qb[3]), pb[3])
                break
        else:
            out.append({**p, "line_h": p["box"][3]})
    return out


def _grow(box: list, dx: float, dy: float) -> list[float]:
    x0, y0 = max(0.0, box[0] - dx), max(0.0, box[1] - dy)
    x1, y1 = min(1.0, box[0] + box[2] + dx), min(1.0, box[1] + box[3] + dy)
    return [round(x0, 4), round(y0, 4), round(x1 - x0, 4), round(y1 - y0, 4)]


def _cuts_box(view: list, box: list) -> bool:
    """`view` (the part of the source on screen) shows only part of `box`."""
    ix = max(0.0, min(view[0] + view[2], box[0] + box[2]) - max(view[0], box[0]))
    iy = max(0.0, min(view[1] + view[3], box[1] + box[3]) - max(view[1], box[1]))
    inter = ix * iy
    return 0.02 * box[2] * box[3] < inter < 0.92 * box[2] * box[3]


# ------------------------------------------------------------------ the plan
def _labels(scenes: list[list], n: int, fps: float) -> list[str]:
    out = []
    for i in range(n):
        t = i / fps + 1e-6
        out.append(next((m for a, b, m in scenes if a <= t < b), scenes[-1][2] if scenes else "crop"))
    return out


def plan_picture(an: dict, duration: float, layout: str = "auto", turns=(), headline_s: float = 3.4,
                 masks: list[dict] | None = None) -> dict:
    """The whole picture plan: {"layout" (the main one), "scenes" [[t0, t1, mode]], "track" [[t, cx]] (crop centre
    for crop/broll scenes), "panels" [{"from", "to", "mode", boxes}], "masks" [{"from", "to", "box"}], "captions"
    (burned-in subtitles found, or None), "popups", "speaker_x", "switches", "cut_times", "main" (speaker face per
    sample)}. `layout`: auto, or crop / contain for the whole clip; `masks`: extra ones (the visual check's)."""
    fps, samples, cuts = an["fps"], an["samples"], set(an["cuts"])
    W, H = an["width"], an["height"]
    n = len(samples)
    aspect = W / H
    crop_w = min(1.0, (9 / 16) / aspect)
    texts, gray, tiny = an["texts"], an["gray"], an.get("tiny") or [[] for _ in range(n)]
    sx, switches = speaker_turns(samples, cuts, fps, turns)
    main = clips.main_faces(samples, cuts, speaker_x=sx)
    single = [[f] if f else [] for f in main]
    cut_times = {int(k): float(v) for k, v in (an.get("cut_times") or {}).items()}
    exact = {**cut_times, **switches}
    plan = {"crop_w": round(crop_w, 4), "source": {"width": W, "height": H}, "speaker_x": sx,
            "switches": switches, "cut_times": cut_times, "main": main, "panels": [], "popups": []}
    captions = burned_captions(texts, fps, main)
    plan["captions"] = captions
    all_masks = [dict(m) for m in masks or []]
    if captions:
        all_masks += [{"from": a, "to": b, "box": captions["box"], "why": "burned-in captions"}
                      for a, b in captions["spans"]]

    def at(i: int) -> float:
        return round(exact.get(i, i / fps), 3)
    if aspect <= 9 / 16 + 0.02:
        layout = "fill"
    if layout in ("fill", "contain") or n == 0:
        plan.update(layout=layout, scenes=[[0.0, round(duration, 3), layout]], track=[[0, 0.5]], masks=all_masks)
        return plan

    # faceless shots: graphics and text stay whole (contain); other footage is cropped to its salient part, or to
    # the people in it when they are too small to frame by their faces (a wide stage shot)
    fill_x: list[float | None] = [None] * n
    graphic = [False] * n
    shot_of = [0] * n
    shot_list = shots(n, cuts)
    for k, (a, b) in enumerate(shot_list):
        for j in range(a, b):
            shot_of[j] = k
        if _text_heavy(texts, a, b) or _text_wider_than(texts, a, b, 0.9 * crop_w):
            graphic[a:b] = [True] * (b - a)
        if sum(1 for j in range(a, b) if samples[j]) < 0.35 * (b - a):
            seen = sum(1 for j in range(a, b) if tiny[j])
            small = [f for j in range(a, b) for f in tiny[j]]
            if seen >= 0.5 * (b - a):        # people too small to frame by face: follow them
                xs = sorted(f[0] + f[2] / 2 for f in small)
                fill_x[a:b] = [xs[len(xs) // 2]] * (b - a)
            elif seen >= 0.1 * (b - a):      # people seen now and then: a crop could lose them, show it whole
                graphic[a:b] = [True] * (b - a)
            else:
                fill_x[a:b] = [saliency_x(gray[a:b], crop_w)] * (b - a)
    track = clips.track_from_samples(single, cuts | set(switches), fps, crop_w, cut_times=exact, fill_x=fill_x)
    if layout == "crop":
        plan.update(layout="crop", scenes=[[0.0, round(duration, 3), "crop"]], track=track, masks=all_masks)
        _popup_masks(plan, an, all_masks)
        return plan

    base = clips.scene_layouts(single, cuts, fps, duration)
    lab = _labels(base, n, fps)
    lab = ["broll" if m == "contain" and not graphic[i] else m for i, m in enumerate(lab)]
    # two people / slide + speaker, per long enough camera shot (never under the headline: the cover and the
    # headline want one face)
    geo: dict[int, dict] = {}
    for k, (a, b) in enumerate(shot_list):
        if (b - a) / fps < SPECIAL_MIN_S:
            continue
        g = _special(samples, main, a, b, fps, crop_w, W, H, gray, texts, sx, turns, tiny)
        if g:
            geo[k] = g
    hs_i = int(math.ceil(headline_s * fps))
    for j in range(n):
        k = shot_of[j]
        if k not in geo:
            continue
        if geo[k]["mode"] == "slide" or (lab[j] == "crop" and j >= hs_i):   # a slide shot keeps its layout
            lab[j] = geo[k]["mode"]                                         # under the headline (headline on top)
    # a special layout left with a sliver after the headline falls back to the crop
    for k, (a, b) in enumerate(shot_list):
        if k in geo:
            js = [j for j in range(a, b) if lab[j] == geo[k]["mode"]]
            if js and len(js) / fps < 2.0:
                for j in js:
                    lab[j] = "crop"
    scenes: list[list] = []
    for i, m in enumerate(lab):
        new_shot = i > 0 and shot_of[i] != shot_of[i - 1]
        if scenes and scenes[-1][2] == m and not (new_shot and m in ("stack", "slide")):
            continue
        t = at(i) if i in exact else round(i / fps, 3)
        if scenes:
            scenes[-1][1] = t
        scenes.append([t, round(duration, 3), m])
        if m in ("stack", "slide"):
            plan["panels"].append({"from": t, "to": None, "mode": m, **{x: y for x, y in geo[shot_of[i]].items()
                                                                       if x != "mode"}})
    for p in plan["panels"]:
        p["to"] = next(s[1] for s in scenes if s[0] == p["from"] and s[2] == p["mode"])
    if len(scenes) - 1 > max(3.0, duration / 4):   # too jumpy: no special layouts
        plan["panels"] = []
        scenes = [[a, b, "crop" if m in ("stack", "slide") else m] for a, b, m in scenes]
        merged: list[list] = []
        for s in scenes:
            if merged and merged[-1][2] == s[2]:
                merged[-1][1] = s[1]
            else:
                merged.append(s)
        scenes = merged
    modes = {m for _, _, m in scenes}
    plan.update(layout="contain" if modes == {"contain"} else "crop", scenes=scenes, track=track, masks=all_masks)
    _popup_masks(plan, an, all_masks)
    return plan


def _special(samples, main, a, b, fps, crop_w, W, H, gray, texts, sx, turns, tiny=None) -> dict | None:
    """Stack (two people) or slide (slide + small speaker) geometry for camera shot [a, b), or None."""
    rivals = _rivals(samples, a, b, share=0.4, seen=0.5)
    if len(rivals) == 2:
        left, right = sorted(rivals, key=lambda g: sorted(g["xs"])[len(g["xs"]) // 2])
        lx, rx = (sorted(g["xs"])[len(g["xs"]) // 2] for g in (left, right))
        if rx - lx >= 0.75 * crop_w:
            talkers = {sx[j] for j in range(a, b) if sx[j] is not None}
            marks = [t for t in turns if a / fps + 0.5 <= t <= b / fps - 0.5]
            both = len(talkers) >= 2 or bool(marks)
            split = split_line(gray[a:b], lx + 0.1 * (rx - lx), rx - 0.1 * (rx - lx))
            if both or split:
                faces = [[f for j in range(a, b) for f in samples[j] if _group_of(f, [g]) == 0] for g in (left, right)]
                if all(faces):
                    sep = rx - lx
                    boxes = [panel_box(_median_box(fs), OUT_W, STACK_H, W, H, max_w=sep) for fs in faces]
                    return {"mode": "stack", "boxes": boxes, "why": "split screen" if split else "two people talk"}
    spk = [f for f in main[a:b] if f]
    if len(spk) < 0.5 * (b - a):   # too small to be framed by its face: a speaker on a stage, beside a slide
        spk = [f for j in range(a, b) for f in (tiny[j] if tiny else [])]
        if len(spk) < 0.5 * (b - a):
            return None
    face = _median_box(spk)
    if face[3] > 0.2:
        return None
    people = [f for j in range(a, b) for f in samples[j]] + [f for j in range(a, b) for f in (tiny[j] if tiny else [])]
    if _still_area(gray[a:b], [face[0] - face[2], face[1], 3 * face[2], min(1 - face[1], 4 * face[3])]):
        return None   # the "speaker" does not move: a photo or a graphic, not a live camera beside a slide
    found = find_slide(gray[a:b], texts[a:b], people or [face])
    if not found:
        return None
    slide, seam = found
    if (slide[0] < face[0] + face[2] and face[0] < slide[0] + slide[2]
            and slide[1] < face[1] + face[3] and face[1] < slide[1] + slide[3]):
        return None
    _, (_, _, pw, ph) = slide_rects(slide, W, H)
    side = slide if seam is None else ([0.0, 0.0, seam, 1.0] if slide[0] < seam else [seam, 0.0, 1 - seam, 1.0])
    spk_box = panel_box(face, pw, ph, W, H, face_mult=5.0, face_at=0.33, keep_out=side)
    cam = [0.0, 1.0] if seam is None else ([seam, 1.0] if slide[0] < seam else [0.0, seam])
    return {"mode": "slide", "slide": slide, "speaker": spk_box, "seam": seam, "camera": cam}


def _popup_masks(plan: dict, an: dict, masks: list[dict]) -> None:
    """Pop-ups and lower thirds the picture would cut in half: a lower third that fits next to the speaker
    moves the crop to keep it whole; anything still cut is covered with a blur while it is on screen."""
    fps = an["fps"]
    pops = popups(an["texts"], fps, plan.get("captions"), an.get("gray"), an.get("cuts") or ())
    plan["popups"] = pops
    crop_w = plan["crop_w"]
    track = plan["track"]
    for p in pops:
        lh = p.get("line_h", p["box"][3])
        box = _grow(p["box"], 0.02, 1.2 * lh)   # the graphic around the text (ribbon, box, icons)
        t0, t1 = p["from"], p["to"]
        mode = _mode_at(plan["scenes"], (t0 + t1) / 2)
        cut = False
        if mode in ("crop", "broll"):
            if box[2] <= 0.95 * crop_w:
                track[:] = _keep_box_inside(track, box, t0, t1, crop_w, plan["main"], fps)
            for t in _frange(t0, t1, 0.2):
                cx = cx_at(track, t)
                if _cuts_box([cx - crop_w / 2, 0, crop_w, 1], box):
                    cut = True
                    break
        elif mode == "stack":
            pan = _panel_at(plan, (t0 + t1) / 2)
            cut = bool(pan) and any(_cuts_box(v, box) for v in pan["boxes"])
        elif mode == "slide":
            pan = _panel_at(plan, (t0 + t1) / 2)
            cut = bool(pan) and any(_cuts_box(v, box) for v in (pan["slide"], pan["speaker"]))
        if cut:
            edge = 1.0 - (p["box"][1] + p["box"][3]) < 0.15 or p["box"][1] < 0.15
            mb = _grow(p["box"], 0.06, 1.2 * lh)
            if edge:  # a banner at the frame's edge: cover the whole strip (its ribbon and icons too)
                top = round(max(0.0, p["box"][1] - 3.5 * lh), 4)
                bottom = round(min(1.0, p["box"][1] + p["box"][3] + 2.5 * lh), 4)
                mb = [0.0, top, 1.0, round(1.0 - top, 4)] if p["box"][1] > 0.5 else [0.0, 0.0, 1.0, bottom]
            masks.append({"from": round(max(0.0, t0 - 0.2), 2), "to": round(t1 + 0.2, 2), "box": mb,
                          "why": "pop-up cut by the picture"})


def _keep_box_inside(track, box, t0, t1, crop_w, main, fps) -> list[list[float]]:
    out = []
    for t, cx in track:
        if t0 - 0.3 <= t <= t1 + 0.3:
            lo, hi = box[0] + box[2] - crop_w / 2, box[0] + crop_w / 2   # crop centre range that holds the box
            i = min(len(main) - 1, max(0, int(t * fps)))
            f = main[i] if main else None
            if f:   # ...and the face
                lo, hi = max(lo, f[0] + f[2] - crop_w / 2 + 0.01), min(hi, f[0] + crop_w / 2 - 0.01)
            if lo <= hi:
                cx = min(max(cx, lo), hi)
        out.append([t, round(min(1 - crop_w / 2, max(crop_w / 2, cx)), 4)])
    return out


def _frange(a: float, b: float, step: float):
    t = a
    while t < b:
        yield t
        t += step


def cx_at(track: list[list[float]], t: float) -> float:
    """Crop centre at second t (linear between keyframes), as ClipReel.tsx's cxAt."""
    if not track:
        return 0.5
    if t <= track[0][0]:
        return track[0][1]
    for i in range(1, len(track)):
        if track[i][0] >= t:
            t0, x0 = track[i - 1]
            t1, x1 = track[i]
            return x0 + (x1 - x0) * (t - t0) / (t1 - t0) if t1 > t0 else x1
    return track[-1][1]


def _mode_at(scenes: list[list], t: float) -> str:
    return next((m for a, b, m in scenes if a <= t < b), scenes[-1][2] if scenes else "crop")


def _panel_at(plan: dict, t: float) -> dict | None:
    return next((p for p in plan.get("panels") or [] if p["from"] <= t < p["to"]), None)


# ------------------------------------------------------------------ metrics
def picture_stats(plan: dict, duration: float) -> dict:
    """How the reel uses the source: time share per layout, how much the picture is enlarged (output pixels per
    source pixel; > 1 is upscaling) and the share of time the speaker's face is small on screen."""
    W, H = plan["source"]["width"], plan["source"]["height"]
    share: dict[str, float] = {}
    for a, b, m in plan["scenes"]:
        share[m] = share.get(m, 0.0) + (b - a)
    up = 0.0
    for a, b, m in plan["scenes"]:
        if m in ("crop", "broll"):
            f = OUT_H / H
        elif m == "contain":
            f = OUT_W / W
        elif m == "fill":
            f = max(OUT_W / W, OUT_H / H)
        else:
            p = _panel_at(plan, (a + b) / 2)
            boxes = p["boxes"] if p and m == "stack" else ([p["speaker"]] if p else [])
            f = max((STACK_H if m == "stack" else slide_rects(p["slide"], W, H)[1][3]) / (bx[3] * H)
                    for bx in boxes) if boxes else OUT_H / H
        up += f * (b - a)
    small = 0
    main = plan.get("main") or []
    fps = len(main) / duration if duration else 5
    for i, f in enumerate(main):
        t = i / fps
        m = _mode_at(plan["scenes"], t)
        if m == "contain" or not f:
            small += 1 if m == "contain" else 0
            continue
        h_out = f[3] * OUT_H if m in ("crop", "broll", "fill") else 0
        if m in ("stack", "slide"):
            p = _panel_at(plan, t)
            bx = (p["boxes"][0] if m == "stack" else p["speaker"]) if p else None
            h_out = f[3] / bx[3] * (STACK_H if m == "stack" else 1100) if bx else 0
        small += h_out < 0.09 * OUT_H
    return {"share": {k: round(v / max(duration, 1e-6), 3) for k, v in share.items()},
            "upscale": round(up / max(duration, 1e-6), 2), "small_face_share": round(small / max(1, len(main)), 3)}


# ------------------------------------------------------------------ cover
def best_cover(plan: dict, an: dict, duration: float, out_fps: int, headline_s: float = 3.4) -> tuple[int, dict]:
    """The cover frame from the whole clip: the speaker's face big in a cropped scene, sharp, eyes open, talking
    in that shot (the actual speaker, not a listener), away from cuts and without text on screen. Returns
    (frame, the winning sample's scores); falls back to clips.cover_frame when no face qualifies."""
    fps = an["fps"]
    main, texts = plan["main"], an["texts"]
    n = len(main)
    cuts = set(an["cuts"]) | set(plan.get("switches") or {})
    crop_w = plan["crop_w"]
    W, H = plan["source"]["width"], plan["source"]["height"]
    edges = sorted({0, n, *cuts})
    shot_of, bounds = [0] * n, []
    for k, (a, b) in enumerate(zip(edges, edges[1:])):
        bounds.append((a, b))
        for j in range(a, b):
            shot_of[j] = k
    talk, eyes_med = {}, {}
    for k, (a, b) in enumerate(bounds):
        ms = sorted(f[4] for f in main[a:b] if f and len(f) > 4 and f[4] is not None)
        talk[k] = ms[len(ms) // 2] if ms else 0.0
        es = sorted(f[5] for f in main[a:b] if f and len(f) > 6 and f[5] is not None)
        eyes_med[k] = es[len(es) // 2] if es else None
    sharp_all = sorted(f[6] for f in main if f and len(f) > 6 and f[6] is not None)
    sharp_med = sharp_all[len(sharp_all) // 2] if sharp_all else None
    top_talk = max(talk.values() or [0.0])
    best = None
    for i, f in enumerate(main):
        t = i / fps
        if not f or t > duration - 0.5:
            continue
        mode = _mode_at(plan["scenes"], t + 1e-6)
        if mode not in ("crop", "fill", "slide"):
            continue
        a, b = bounds[shot_of[i]]
        if (i - a) / fps < 0.4 or (b - i) / fps < 0.3:
            continue
        if mode == "slide":
            pan = _panel_at(plan, t + 1e-6)
            if not pan:
                continue
            view = _follow(pan, cx_at(plan["track"], t))
            on_screen = f[3] / view[3] * slide_rects(pan["slide"], W, H)[1][3] / OUT_H
        else:
            cx = cx_at(plan["track"], t)
            view = [cx - crop_w / 2, 0, crop_w, 1]
            on_screen = f[3]
        if not _inside([f[0] + 0.15 * f[2], f[1], 0.7 * f[2], f[3]], [view[0] - 0.005, view[1] - 0.005,
                                                                     view[2] + 0.01, view[3] + 0.01]):
            continue   # the face is cut by the crop here
        size = min(on_screen, 0.42) / 0.42 - max(0.0, on_screen - 0.6) - (0.1 if mode == "slide" else 0.0)
        em = eyes_med[shot_of[i]]
        eyes = 0.6 if len(f) < 7 or f[5] is None or not em else min(1.0, f[5] / (0.9 * em))
        sharp = 0.6 if len(f) < 7 or f[6] is None or not sharp_med else min(1.0, f[6] / (1.2 * sharp_med))
        talking = 1.0 if talk[shot_of[i]] >= max(2.5, 0.5 * top_talk) else 0.0
        masked = [m["box"] for m in plan.get("masks") or [] if m["from"] <= t <= m["to"]]
        words = sum(1 for x in texts[i] if _cuts_box(view, list(x)) or _inside(x, view)
                    if not any(_inside(x, mb) for mb in masked))
        score = (0.35 * size + 0.2 * eyes + 0.2 * sharp + 0.25 * talking - min(0.4, 0.12 * words)
                 + (0.06 if t <= headline_s + 2 else 0.0))
        if best is None or score > best[0] + 1e-9:
            best = (score, i, {"t": round(t, 2), "size": round(size, 2), "eyes": round(eyes, 2),
                               "sharp": round(sharp, 2), "talking": talking, "text_lines": words,
                               "score": round(score, 3)})
    if best is None:
        single = [[f] if f else [] for f in main]
        fr = clips.cover_frame(single, [[a, b, "crop" if m in ("crop", "broll", "fill") else "contain"]
                                        for a, b, m in plan["scenes"]], fps, headline_s, out_fps, set(an["cuts"]))
        return fr, {"fallback": True}
    return int(round(best[1] / fps * out_fps)), best[2]


def _inside(box, view) -> bool:
    return (view[0] <= box[0] and box[0] + box[2] <= view[0] + view[2] and view[1] <= box[1]
            and box[1] + box[3] <= view[1] + view[3])


# ------------------------------------------------------------------ compose
def _resize(img, w: int, h: int):
    import cv2
    ih, iw = img.shape[:2]
    interp = cv2.INTER_AREA if iw >= w and ih >= h else cv2.INTER_LANCZOS4
    return cv2.resize(img, (w, h), interpolation=interp)


def _blurred(img, w: int, h: int, dark: float = 0.42, zoom: float = 1.12):
    """A blurred, darkened copy filling w x h (the background behind a whole frame or a slide)."""
    import cv2
    import numpy as np
    ih, iw = img.shape[:2]
    s = max(w / iw, h / ih) * zoom
    small = cv2.resize(img, (max(2, iw // 12), max(2, ih // 12)), interpolation=cv2.INTER_AREA)
    small = cv2.GaussianBlur(small, (0, 0), 3)
    big = cv2.resize(small, (int(iw * s) + 2, int(ih * s) + 2), interpolation=cv2.INTER_LINEAR)
    y0, x0 = (big.shape[0] - h) // 2, (big.shape[1] - w) // 2
    return (big[y0:y0 + h, x0:x0 + w].astype(np.float32) * dark).astype(np.uint8)


def _crop(frame, box: list):
    H, W = frame.shape[:2]
    x0, y0 = int(round(box[0] * W)), int(round(box[1] * H))
    x1, y1 = min(W, int(round((box[0] + box[2]) * W))), min(H, int(round((box[1] + box[3]) * H)))
    return frame[max(0, y0):max(y0 + 2, y1), max(0, x0):max(x0 + 2, x1)]


def apply_mask(frame, box: list) -> None:
    """Cover a source pop-up: a heavy blur, darkened, with soft edges (in place)."""
    import cv2
    import numpy as np
    H, W = frame.shape[:2]
    x0, y0 = max(0, int(box[0] * W)), max(0, int(box[1] * H))
    x1, y1 = min(W, int((box[0] + box[2]) * W)), min(H, int((box[1] + box[3]) * H))
    if x1 - x0 < 4 or y1 - y0 < 4:
        return
    reg = frame[y0:y1, x0:x1]
    small = cv2.resize(reg, (max(2, (x1 - x0) // 24), max(2, (y1 - y0) // 24)), interpolation=cv2.INTER_AREA)
    blur = cv2.resize(cv2.GaussianBlur(small, (0, 0), 2), (x1 - x0, y1 - y0), interpolation=cv2.INTER_LINEAR)
    blur = (blur.astype(np.float32) * 0.55)
    feather = max(2, int(0.12 * min(x1 - x0, y1 - y0)))
    ay = np.minimum(1.0, np.minimum(np.arange(y1 - y0), np.arange(y1 - y0)[::-1]) / feather)
    ax = np.minimum(1.0, np.minimum(np.arange(x1 - x0), np.arange(x1 - x0)[::-1]) / feather)
    if y1 >= H:
        ay = np.minimum(1.0, np.arange(y1 - y0) / feather)
    if y0 <= 0:
        ay = np.minimum(1.0, np.arange(y1 - y0)[::-1] / feather)
    if x0 <= 0 and x1 >= W:
        ax = np.ones(x1 - x0)
    alpha = (ay[:, None] * ax[None, :])[..., None]
    frame[y0:y1, x0:x1] = (reg.astype(np.float32) * (1 - alpha) + blur * alpha).astype(np.uint8)


def render_frame(frame, plan: dict, t: float):
    """One 1080x1920 reel frame (BGR) from one source frame at second t."""
    import numpy as np
    H, W = frame.shape[:2]
    for m in plan.get("masks") or []:
        if m["from"] <= t < m["to"]:
            apply_mask(frame, m["box"])
    mode = _mode_at(plan["scenes"], t)
    out = np.zeros((OUT_H, OUT_W, 3), np.uint8)
    if mode == "fill":
        s = max(OUT_W / W, OUT_H / H)
        cw, ch = OUT_W / s / W, OUT_H / s / H
        return _resize(_crop(frame, [(1 - cw) / 2, (1 - ch) / 2, cw, ch]), OUT_W, OUT_H)
    if mode == "contain":
        h = int(round(H * OUT_W / W))
        top = int(round((OUT_H - h) / 2))
        out[:] = _blurred(frame, OUT_W, OUT_H)
        out[max(0, top):top + h] = _resize(frame, OUT_W, h)[max(0, -top):max(0, -top) + min(h, OUT_H)]
        return out
    pan = _panel_at(plan, t) if mode in ("stack", "slide") else None
    if mode == "stack" and pan:
        out[:STACK_H] = _resize(_crop(frame, pan["boxes"][0]), OUT_W, STACK_H)
        out[STACK_H + SEAM:] = _resize(_crop(frame, pan["boxes"][1]), OUT_W, OUT_H - STACK_H - SEAM)
        return out
    if mode == "slide" and pan:
        (sx, sy, sw, sh), (px, py, pw, ph) = slide_rects(pan["slide"], W, H)
        slide = _crop(frame, pan["slide"])
        out[:py] = _blurred(slide, OUT_W, py, dark=0.35)
        out[sy:sy + sh, sx:sx + sw] = _resize(slide, sw, sh)
        out[py:] = _resize(_crop(frame, _follow(pan, cx_at(plan["track"], t))), pw, ph)
        return out
    crop_w = plan["crop_w"]
    cx = cx_at(plan["track"], t)
    return _resize(_crop(frame, [min(1 - crop_w, max(0.0, cx - crop_w / 2)), 0.0, crop_w, 1.0]), OUT_W, OUT_H)


def _follow(pan: dict, cx: float) -> list[float]:
    """The slide layout's speaker box moved sideways to the crop track (a speaker walking across the stage),
    kept on the camera's side of the composite."""
    box = list(pan["speaker"])
    lo, hi = pan.get("camera") or [0.0, 1.0]
    if hi - lo >= box[2]:
        box[0] = round(min(max(cx - box[2] / 2, lo), hi - box[2]), 4)
    return box


def compose(video: Path, plan: dict, out: Path, fps: int = 30, crf: int = 17) -> Path:
    """public/picture.mp4: every frame of `video` laid out by `plan` at 1080x1920 (crops and panels cut from the
    source's own pixels: Lanczos when enlarging, area averaging when shrinking), with the source's sound."""
    import numpy as np
    info = clips.ffprobe(video)
    W, H = int(info["width"]), int(info["height"])
    dec = subprocess.Popen(["ffmpeg", "-v", "error", "-i", str(video), "-vf", f"fps={fps}", "-f", "rawvideo",
                            "-pix_fmt", "bgr24", "-"], stdout=subprocess.PIPE)
    tmp = out.with_name(out.stem + ".part.mp4")
    enc = subprocess.Popen(["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s",
                            f"{OUT_W}x{OUT_H}", "-r", str(fps), "-i", "-", "-i", str(video), "-map", "0:v:0",
                            "-map", "1:a:0?", "-c:v", "libx264", "-preset", "medium", "-crf", str(crf),
                            "-pix_fmt", "yuv420p", "-c:a", "copy", "-shortest", "-movflags", "+faststart", str(tmp)],
                           stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    size = W * H * 3
    k = 0
    try:
        while True:
            buf = dec.stdout.read(size)
            if len(buf) < size:
                break
            frame = np.frombuffer(buf, np.uint8).reshape(H, W, 3).copy()
            enc.stdin.write(np.ascontiguousarray(render_frame(frame, plan, k / fps)).tobytes())
            k += 1
    finally:
        dec.stdout.close()
        dec.wait()
        enc.stdin.close()
        err = enc.stderr.read().decode("utf-8", "replace")
        enc.wait()
    if enc.returncode != 0 or k == 0:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"compose failed after {k} frames: {err.strip()[-300:]}")
    tmp.replace(out)
    return out


def legacy_scenes(scenes: list[list]) -> list[list]:
    """The scenes for Remotion's own crop/contain renderer (when the picture is not composed in Python)."""
    out: list[list] = []
    for a, b, m in scenes:
        m = "contain" if m == "contain" else "crop"
        if out and out[-1][2] == m:
            out[-1][1] = b
        else:
            out.append([a, b, m])
    return out


# ------------------------------------------------------------------ what a candidate video looks like (picker)
def storyboard_frames(sb: dict, timeout: float = 15.0) -> list:
    """The small preview frames (BGR) of a few YouTube storyboard sheets (ytdl_helper.storyboard)."""
    import urllib.request
    import cv2
    import numpy as np
    out = []
    rows, cols = int(sb.get("rows") or 1), int(sb.get("columns") or 1)
    for url in sb.get("urls") or []:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            data = urllib.request.urlopen(req, timeout=timeout).read()
        except Exception:  # noqa: BLE001 - a missing sheet just means fewer frames
            continue
        img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            continue
        th, tw = img.shape[0] // rows, img.shape[1] // cols
        for r in range(rows):
            for c in range(cols):
                t = img[r * th:(r + 1) * th, c * tw:(c + 1) * tw]
                if t.size and float(t.mean()) > 12:   # past the end of the video the sheet is black
                    out.append(t)
    return out


def thumb_kind(faces: list[list], lines: list) -> tuple[str, bool]:
    """(kind, burned-in caption seen) for one preview frame from its faces ([x, y, w, h]) and text lines."""
    big = [f for f in faces if f[3] >= 0.22]
    mid = [f for f in faces if f[3] >= 0.1]
    caption = any(t[1] >= 0.72 and abs(t[0] + t[2] / 2 - 0.5) <= 0.15 and t[2] >= 0.15 for t in lines)
    if len(mid) >= 2:
        kind = "two-shot"
    elif big:
        kind = "talking head"
    elif faces and len(lines) >= 3:
        kind = "composite/slides"
    elif faces:
        kind = "wide shot"
    elif len(lines) >= 3:
        kind = "slides/graphics"
    else:
        kind = "B-roll"
    return kind, caption


def format_tags(thumbs: list) -> dict:
    """{"tags": kinds seen in at least 20% of the frames, most common first (+ "burned-in captions"),
    "shares": {kind: share}}."""
    import cv2
    if not thumbs:
        return {"tags": [], "shares": {}}
    det = clips._yunet(320, 180)
    counts: dict[str, int] = {}
    caps = 0
    for t in thumbs:
        h, w = t.shape[:2]
        big = cv2.resize(t, (320, max(2, int(round(320 * h / w)))), interpolation=cv2.INTER_CUBIC)
        faces = []
        if det is not None:
            det.setInputSize((big.shape[1], big.shape[0]))
            _, found = det.detect(big)
            faces = [[float(r[0]) / big.shape[1], float(r[1]) / big.shape[0], float(r[2]) / big.shape[1],
                      float(r[3]) / big.shape[0]] for r in (found if found is not None else []) if r[3] >= 10]
        g = cv2.cvtColor(cv2.resize(t, (640, max(2, int(round(640 * h / w)))), interpolation=cv2.INTER_CUBIC),
                         cv2.COLOR_BGR2GRAY)
        kind, cap = thumb_kind(faces, text_lines(g))
        counts[kind] = counts.get(kind, 0) + 1
        caps += cap
    n = len(thumbs)
    shares = {k: round(v / n, 2) for k, v in sorted(counts.items(), key=lambda x: -x[1])}
    tags = [k for k, v in shares.items() if v >= 0.2]
    if caps >= 0.4 * n:
        tags.append("burned-in captions")
    return {"tags": tags, "shares": shares}
