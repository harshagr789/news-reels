"""Locator maps for news reels: the director names places in video.json ("map" on a segment), this module finds
them (OpenStreetMap Nominatim, cached), checks the plan and turns it into the map shot the template draws
(remotion/src/MapShot.tsx). The camera, markers, routes and tags are computed here with the same Web-Mercator
framing the template uses, so labels can be placed clear of each other.

video.json segment:
  "map": {"places": [{"name": "Surat", "query": "Surat, Gujarat, India", "anchor": "Surat"}, ...],
          "route": "line" | "arc" | "none", "tag": "Test section · 50 km", "facts": ["F2"]}
plus a shot {"media": "map", "anchor": "..."} saying when the map comes on.
"""
from __future__ import annotations

import json
import math
import re
import time
import urllib.parse
import urllib.request
from pathlib import Path

from .config import load_settings
from .util import read_json, write_json

W, H = 1080, 1920
RECT = (90, 470, 990, 1080)          # where framed places go: between the headline and the subtitles (MapShot.tsx)
ROUTES = ("line", "arc", "none")
NOMINATIM = "https://nominatim.openstreetmap.org/search"
USER_AGENT = "newsreels/1.0 (news reel locator maps; github.com/harshagr789/news-reels)"
# areas whose borders are disputed: state borders are hidden when a frame reaches them (country borders never show)
SENSITIVE = [(72.5, 32.0, 80.5, 37.5),   # Jammu & Kashmir, Ladakh
             (77.5, 34.0, 80.8, 36.5),   # Aksai Chin
             (91.5, 26.5, 97.5, 29.6)]   # Arunachal Pradesh
_last_request = 0.0


def cfg(key: str, default=None):
    return load_settings().get(f"video.map.{key}", default)


def enabled() -> bool:
    return bool(load_settings().get("video.maps", True))


# ------------------------------------------------------------------ geocoding
def _cache_files(story_dir: Path | None) -> list[Path]:
    s = load_settings()
    files = [s.runs_dir / "_cache" / "geocode.json"]
    if story_dir is not None:
        files.insert(0, Path(story_dir) / "media" / "maps" / "geocode.json")
    return files


def geocode(query: str, story_dir: Path | None = None, fetch=None) -> dict | None:
    """{"lnglat": [lng, lat], "name": display name, "bbox": [w, s, e, n]} for a place query, or None when
    OpenStreetMap does not know it. Cached per story and for all runs; at most one request per second
    (Nominatim's usage policy)."""
    global _last_request
    q = re.sub(r"\s+", " ", str(query or "")).strip()
    if not q:
        return None
    key = q.lower()
    files = _cache_files(story_dir)
    for f in files:
        hit = (read_json(f, {}) or {}).get(key)
        if hit is not None:
            for g in files:   # copy a run-wide hit into the story (the story then renders offline)
                c = read_json(g, {}) or {}
                if key not in c:
                    c[key] = hit
                    write_json(g, c)
            return hit or None
    if fetch is None:
        def fetch(url: str) -> list:
            global _last_request
            wait = 1.1 - (time.time() - _last_request)
            if wait > 0:
                time.sleep(wait)
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept-Language": "en"})
            try:
                with urllib.request.urlopen(req, timeout=20) as r:
                    return json.loads(r.read().decode("utf-8"))
            finally:
                _last_request = time.time()
    rows = fetch(f"{NOMINATIM}?{urllib.parse.urlencode({'q': q, 'format': 'jsonv2', 'limit': 1})}") or []
    hit = {}
    if rows:
        r = rows[0]
        bb = [float(x) for x in r.get("boundingbox") or []]
        hit = {"lnglat": [round(float(r["lon"]), 5), round(float(r["lat"]), 5)], "name": r.get("display_name", ""),
               "bbox": [bb[2], bb[0], bb[3], bb[1]] if len(bb) == 4 else None}
    for f in files:
        c = read_json(f, {}) or {}
        c[key] = hit
        write_json(f, c)
    return hit or None


# ------------------------------------------------------------------ Web Mercator (mirrors MapShot.tsx)
def to_merc(ll) -> tuple[float, float]:
    lng, lat = ll
    lat = max(-85.0, min(85.0, lat))
    phi = math.radians(lat)
    return (lng + 180) / 360, (1 - math.log(math.tan(math.pi / 4 + phi / 2)) / math.pi) / 2


def fit(bounds) -> dict:
    """The camera (centre in Mercator units, zoom) that frames [w, s, e, n] inside RECT."""
    w, s, e, n = bounds
    x0, y1 = to_merc((w, n))
    x1, y0 = to_merc((e, s))
    bw, bh = max(1e-9, x1 - x0), max(1e-9, y0 - y1)
    world = min((RECT[2] - RECT[0]) / bw, (RECT[3] - RECT[1]) / bh)
    cx = (x0 + x1) / 2 + (W / 2 - (RECT[0] + RECT[2]) / 2) / world
    cy = (y1 + y0) / 2 + (H / 2 - (RECT[1] + RECT[3]) / 2) / world
    return {"c": (cx, cy), "z": math.log2(world / 512)}


def project(cam: dict, ll) -> tuple[float, float]:
    world = 512 * 2 ** cam["z"]
    x, y = to_merc(ll)
    return W / 2 + (x - cam["c"][0]) * world, H / 2 + (y - cam["c"][1]) * world


def visible(cam: dict) -> list[float]:
    """[w, s, e, n] of the whole 1080x1920 frame for a camera."""
    world = 512 * 2 ** cam["z"]

    def ll(px, py):
        x = cam["c"][0] + (px - W / 2) / world
        y = cam["c"][1] + (py - H / 2) / world
        lat = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y))))
        return x * 360 - 180, lat
    (w, n), (e, s) = ll(0, 0), ll(W, H)
    return [w, s, e, n]


def _bounds(points: list, pad: float = 0.25, min_span: float = 0.35) -> list[float]:
    lngs, lats = [p[0] for p in points], [p[1] for p in points]
    w, e, s, n = min(lngs), max(lngs), min(lats), max(lats)
    dx, dy = max(e - w, min_span), max(n - s, min_span)
    cx, cy = (w + e) / 2, (s + n) / 2
    return [cx - dx / 2 * (1 + 2 * pad), cy - dy / 2 * (1 + 2 * pad), cx + dx / 2 * (1 + 2 * pad),
            cy + dy / 2 * (1 + 2 * pad)]


def _wider(b: list[float], k: float) -> list[float]:
    cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
    return [cx - (cx - b[0]) * k, cy - (cy - b[1]) * k, cx + (b[2] - cx) * k, cy + (b[3] - cy) * k]


def _touches(b: list[float], box) -> bool:
    return b[0] < box[2] and box[0] < b[2] and b[1] < box[3] and box[1] < b[3]


def km(a, b) -> float:
    la1, la2 = math.radians(a[1]), math.radians(b[1])
    d = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin(math.radians(b[0] - a[0]) / 2) ** 2
    return 6371.0 * 2 * math.asin(math.sqrt(min(1.0, d)))


def great_circle(a, b, n: int = 64) -> list[list[float]]:
    """Points along the shortest path on the globe (long routes curve on a flat map)."""
    def vec(ll):
        lo, la = math.radians(ll[0]), math.radians(ll[1])
        return (math.cos(la) * math.cos(lo), math.cos(la) * math.sin(lo), math.sin(la))
    p, q = vec(a), vec(b)
    om = math.acos(max(-1.0, min(1.0, sum(x * y for x, y in zip(p, q)))))
    if om < 1e-6:
        return [list(a), list(b)]
    out = []
    for k in range(n + 1):
        t = k / n
        s1, s2 = math.sin((1 - t) * om) / math.sin(om), math.sin(t * om) / math.sin(om)
        x, y, z = (s1 * u + s2 * v for u, v in zip(p, q))
        out.append([round(math.degrees(math.atan2(y, x)), 5), round(math.degrees(math.atan2(z, math.hypot(x, y))), 5)])
    return out


# ------------------------------------------------------------------ checks (nr check-video)
def check_segment(tag: str, mp, words_i: list[dict], spoken_in, story_dir: Path | None, fetch=None) -> tuple[list[str], list[str], list[str]]:
    """(errors, warnings, numbers shown) for one segment's "map"."""
    errs, warns = [], []
    if not isinstance(mp, dict):
        return [f"{tag}: 'map' must be an object with 'places'"], [], []
    places = mp.get("places")
    if not isinstance(places, list) or not 1 <= len(places) <= int(cfg("max_places", 5)):
        return [f"{tag}: a map needs 1-{int(cfg('max_places', 5))} places"], [], []
    route = mp.get("route", "line" if len(places) > 1 else "none")
    if route not in ROUTES:
        errs.append(f"{tag}: map route must be one of {', '.join(ROUTES)}")
    if route != "none" and len(places) < 2:
        errs.append(f"{tag}: a route needs at least 2 places")
    spoken_any = False
    found = []
    for k, p in enumerate(places):
        pt = f"{tag} map place {k + 1}"
        if not isinstance(p, dict) or not str(p.get("name", "")).strip():
            errs.append(f"{pt}: give a 'name' (the label shown) and a 'query' (how to find it)")
            continue
        name = str(p["name"]).strip()
        if len(name.split()) > 3 or len(name) > 22:
            errs.append(f"{pt}: name '{name}' is too long for a map label (1-3 words)")
        anchor = p.get("anchor")
        if anchor:
            if spoken_in(words_i, anchor) is None:
                errs.append(f"{pt}: anchor {anchor!r} is not spoken in this segment")
            else:
                spoken_any = True
        elif spoken_in(words_i, name) is not None:
            spoken_any = True
        q = str(p.get("query") or name)
        try:
            hit = geocode(q, story_dir, fetch)
        except Exception as e:  # noqa: BLE001 - no network: the render cannot place it either
            errs.append(f"{pt}: could not look up {q!r} ({str(e)[:80]}); try again")
            continue
        if not hit:
            errs.append(f"{pt}: OpenStreetMap does not know {q!r}; give a fuller query like 'Surat, Gujarat, India'")
            continue
        found.append(hit["lnglat"])
        warns.append(f"{pt}: {name} -> {hit['lnglat'][1]:.3f}N {hit['lnglat'][0]:.3f}E ({hit['name'][:70]})")
    if places and not spoken_any:
        errs.append(f"{tag}: none of the map's places is spoken in this segment; map the places the voice names")
    if len(found) >= 2:
        far = max(km(a, b) for a in found for b in found)
        if far > 2500 and route == "line":
            warns.append(f"{tag}: places are {far:.0f} km apart; use route 'arc' for long distances")
    tg = str(mp.get("tag") or "")
    if tg and (len(tg.split()) > 6 or len(tg) > 34):
        errs.append(f"{tag}: map tag '{tg}' is over 6 words / 34 characters")
    return errs, warns, [tg] if tg else []


# ------------------------------------------------------------------ the map shot
def build(parts: list[dict], story_dir: Path | None) -> dict:
    """The MapSpec for one map shot. `parts`: one per segment it covers, in order:
    {"start": s, "end": s, "map": video.json map, "times": {place index: reel second it pops in}}."""
    places, lines, tags, cams = [], [], [], []
    seen: dict[str, dict] = {}
    for k, part in enumerate(parts):
        mp = part["map"]
        pts = []
        for j, p in enumerate(mp.get("places") or []):
            hit = geocode(str(p.get("query") or p.get("name")), story_dir)
            if not hit:
                continue
            ll = hit["lnglat"]
            pts.append((ll, part["times"].get(j, part["start"] + 0.3)))
            name = str(p.get("name")).strip()
            if name.lower() not in seen:
                seen[name.lower()] = {"name": name, "lnglat": ll, "at": round(part["times"].get(j, part["start"] + 0.3), 3),
                                      "accent": k == 0}
                places.append(seen[name.lower()])
        if not pts:
            continue
        b = _bounds([ll for ll, _ in pts], min_span=float(cfg("min_span_deg", 1.2)))
        if k == 0:  # open a little wider, then push in on the places
            cams.append({"at": round(part["start"], 3), "bounds": [round(v, 4) for v in _wider(b, 2.2)], "drift": 0.0})
            cams.append({"at": round(part["start"] + 0.15, 3), "dur": 1.3, "bounds": [round(v, 4) for v in b],
                         "drift": 0.025})
        else:
            union = _bounds([pl["lnglat"] for pl in places], min_span=float(cfg("min_span_deg", 1.2)))
            last_pop = max((pl["at"] for pl in places if pl["at"] < part["start"]), default=part["start"] - 1)
            cams.append({"at": round(max(last_pop + 0.5, part["start"] - 0.6), 3), "dur": 0.85,
                         "bounds": [round(v, 4) for v in union], "drift": 0.02})
        route = mp.get("route", "line" if len(pts) > 1 else "none")
        if route != "none" and len(pts) >= 2:
            coords: list = []
            for (a, _), (c, _) in zip(pts, pts[1:]):
                seg = great_circle(a, c) if route == "arc" else [list(a), list(c)]
                coords += seg if not coords else seg[1:]
            t0 = pts[0][1] + 0.1
            t1 = max(t0 + 0.8, pts[-1][1] + 0.4)
            lines.append({"coords": coords, "from": round(t0, 3), "to": round(t1, 3),
                          "color": "accent" if k == 0 else "white", "width": 12 if k == 0 else 8})
        if mp.get("tag"):
            if len(pts) >= 2:
                mid = [(pts[0][0][0] + pts[-1][0][0]) / 2, (pts[0][0][1] + pts[-1][0][1]) / 2]
            else:
                mid = pts[0][0]
            cam = fit(cams[-1]["bounds"])
            x, _ = project(cam, mid)
            tags.append({"text": str(mp["tag"]), "lnglat": [round(mid[0], 5), round(mid[1], 5)],
                         "at": round(max(t for _, t in pts) + 0.9, 3), "accent": k == 0,
                         "dx": -230 if x > W / 2 else 230, "dy": 0})
    # when the camera pulls back, labels that would now sit on top of each other: the later of two close places
    # (or the earlier one, if the other pops in after the pull-back) fades out
    for c in cams[2:]:
        cam = fit(c["bounds"])
        pos = {id(pl): project(cam, pl["lnglat"]) for pl in places}
        for a in places:
            for b in places:
                if a is b or a.get("until") or b.get("until") or a["at"] > b["at"]:
                    continue
                if math.hypot(pos[id(a)][0] - pos[id(b)][0], pos[id(a)][1] - pos[id(b)][1]) >= 70:
                    continue
                fade = a if b["at"] >= c["at"] else b
                if fade["at"] < c["at"]:
                    fade["until"] = round(c["at"] + 0.1, 3)
    hide = any(_touches(visible(fit(c["bounds"])), box) for c in cams for box in SENSITIVE) or \
        any(_touches(_bounds([pl["lnglat"]], 0, 0.01), box) for pl in places for box in SENSITIVE)
    lines.sort(key=lambda ln: ln["color"] == "accent")   # the accent route on top
    return {"cams": cams, "places": places, "lines": lines, "tags": tags,
            "note": "Route approximate" if lines else "", "hideStates": hide}
