"""Accuracy and relevance gate for collected media, before the script is written.

- `sheets`: one contact sheet per kept item (a photo, or frames of a clip) for the checker to LOOK at.
- labels (media/check.json, keyed by file path so ids can be re-numbered): relevance, category, problems and
  whether on-screen text (scorebug, caption, ticker) matches the event. Items judged wrong are blocked.
- `dedupe`: the same pool feed or photo collected from several channels counts once (perceptual hash of
  frames); the original/most official copy is kept.
"""
from __future__ import annotations

import re
from pathlib import Path

from .agent import run_agent, skill_text
from .config import load_settings
from .state import Story
from .util import now_iso, read_json, write_json

RELEVANCE = ("exact", "related", "generic", "wrong")
CATEGORY = ("person", "action", "crowd", "place", "building", "logo", "product", "screen", "chart", "document",
            "other")
PROBLEMS = {  # problem -> blocks the item?
    "studio": True,            # anchor/studio/talking-head package instead of the event
    "other_event": True,       # shows a different match/meeting/launch than the story's
    "stale": True,             # file/archive footage presented as the event (media.stale_blocks: false
                               # keeps it as file footage: context only, tagged "File" under the event lines)
    "wrong_person": True,
    "wrong_product": True,
    "ai_made": True,           # AI-generated, concept or "leaked" renders
    "private_person": True,    # an identifiable private bystander is the subject of the shot
    "unrelated_ticker": False,  # a ticker/strap with other news is visible (crop or avoid)
    "heavy_overlay": False,     # big captions/graphics over the picture
    "low_quality": False,
    "tiny_subject": False,      # wide shot: the subject is small and is lost in a 9:16 crop
    "file_label": False,        # labelled FILE/REPRESENTATIVE: usable only as context, never as the event
}
TEXT = ("yes", "no", "none")
ORIGIN_RANK = {"official": 0, "wire": 1, "news": 2, "commons": 3, "creator": 3, "social": 4, "fan": 5, "web": 6}


def check_path(story: Story) -> Path:
    return story.p("media", "check.json")


def load_checks(story: Story) -> dict:
    return read_json(check_path(story), {}) or {}


def set_label(story: Story, item: dict, relevance: str, category: str, problems: list[str], text: str = "none",
              note: str = "") -> dict:
    if relevance not in RELEVANCE:
        raise SystemExit(f"--relevance must be one of {', '.join(RELEVANCE)}")
    if category not in CATEGORY:
        raise SystemExit(f"--category must be one of {', '.join(CATEGORY)}")
    bad = [p for p in problems if p not in PROBLEMS]
    if bad:
        raise SystemExit(f"unknown problem(s) {bad}; use: {', '.join(PROBLEMS)}")
    if text not in TEXT:
        raise SystemExit(f"--text must be one of {', '.join(TEXT)}")
    checks = load_checks(story)
    lab = {"relevance": relevance, "category": category, "problems": problems, "text_matches": text,
           "note": note[:300], "at": now_iso()}
    checks[item["path"]] = lab
    write_json(check_path(story), checks)
    return lab


def verdict(lab: dict | None) -> str | None:
    """Why a label blocks its item, or None."""
    if not lab:
        return None
    if lab.get("relevance") == "wrong":
        return "judged wrong for this story"
    stale_blocks = bool(load_settings().get("media.stale_blocks", False))
    hard = [p for p in lab.get("problems") or [] if PROBLEMS.get(p) and (p != "stale" or stale_blocks)]
    if hard:
        return "check: " + ", ".join(hard)
    if lab.get("text_matches") == "no":
        return "on-screen text (scorebug/caption) does not match the event"
    return None


def apply_checks(story: Story, items: list[dict]) -> None:
    checks = load_checks(story)
    for it in items:
        lab = checks.get(it["path"])
        it["check"] = lab
        if lab and {"stale", "file_label"} & set(lab.get("problems") or []):
            it["file_only"] = True   # archive / FILE footage: context only, never the event itself
        why = verdict(lab)
        if why:
            it["blocked"] = True
            it["blocked_why"] = why


# ------------------------------------------------------------------ duplicates
def _dhash(img) -> int | None:
    """64-bit difference hash of the centre of a frame (corner logos, tickers and straps differ between
    channels carrying the same feed, so only the middle 60% x 70% is compared). Flat frames return None."""
    import cv2
    import numpy as np
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
    h, w = g.shape[:2]
    c = g[int(h * 0.15):int(h * 0.85), int(w * 0.2):int(w * 0.8)]
    if c.size == 0 or float(np.std(c)) < 12:
        return None
    s = cv2.resize(c, (9, 8), interpolation=cv2.INTER_AREA).astype(int)
    bits = (s[:, 1:] > s[:, :-1]).flatten()
    return int("".join("1" if b else "0" for b in bits), 2)


def _hashes(path: Path, kind: str) -> list[int]:
    import cv2
    if kind == "image":
        img = cv2.imread(str(path))
        hv = _dhash(img) if img is not None else None
        return [hv] if hv is not None else []
    cap = cv2.VideoCapture(str(path))
    out = []
    try:
        fps = cap.get(cv2.CAP_PROP_FPS) or 25
        n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        dur = n / fps if n else 0
        t = 0.5
        while t < max(dur, 0.6) and len(out) < 40:
            cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000)
            ok, fr = cap.read()
            if not ok:
                break
            hv = _dhash(fr)
            if hv is not None:
                out.append(hv)
            t += 1.0
    finally:
        cap.release()
    return out


def _ham(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


def same_footage(a: list[int], b: list[int], kind: str) -> bool:
    if not a or not b:
        return False
    if kind == "image":
        return _ham(a[0], b[0]) <= 6
    hits = sum(any(_ham(x, y) <= 10 for y in b) for x in a)
    return hits >= max(2, round(min(len(a), len(b)) * 0.6))


def _span(it: dict):
    """(video, start, end) of a clip cut from a known source video, else None."""
    from .footage import canonical
    u = it.get("source_url") or ""
    m = re.search(r"[?&]t=(\d+)", u)
    start = it.get("start", float(m.group(1)) if m else None)
    if not u or start is None:
        return None
    return canonical(re.sub(r"[?&]t=\d+s?", "", u)), float(start), float(start) + float(it.get("duration") or 0)


def different_moments(a: dict, b: dict) -> bool:
    """Two cuts of the same video that don't overlap are different moments, however alike the set looks
    (a creator's product video, a studio backdrop)."""
    sa, sb = _span(a), _span(b)
    return bool(sa and sb and sa[0] == sb[0] and (sa[2] <= sb[1] or sb[2] <= sa[1]))


def dedupe(story: Story, items: list[dict]) -> None:
    """Mark later copies of the same picture `duplicate_of` the best copy and block them (ids stay)."""
    cache_p = story.p("media", "hashes.json")
    cache = read_json(cache_p, {}) or {}
    hs = {}
    for it in items:
        p = story.p(it["path"])
        try:
            key = f"{it['path']}|{p.stat().st_size}|{int(p.stat().st_mtime)}"
        except OSError:
            continue
        if key not in cache:
            try:
                cache[key] = _hashes(p, it["kind"])
            except Exception:  # noqa: BLE001 - unreadable file: no hash, never a duplicate
                cache[key] = []
        hs[it["id"]] = cache[key]
    write_json(cache_p, cache)

    def rank(it):
        px = (it.get("width") or 0) * (it.get("height") or 0)
        return (bool(it.get("blocked")), ORIGIN_RANK.get(it.get("origin") or "web", 6), -px, items.index(it))

    for kind in ("image", "clip"):
        pool = sorted([x for x in items if x["kind"] == kind and hs.get(x["id"]) and not x.get("duplicate_of")],
                      key=rank)
        for i, best in enumerate(pool):
            if best.get("duplicate_of"):
                continue
            for other in pool[i + 1:]:
                if (not other.get("duplicate_of") and not different_moments(best, other)
                        and same_footage(hs[best["id"]], hs[other["id"]], kind)):
                    other["duplicate_of"] = best["id"]
                    other["blocked"] = True
                    other["blocked_why"] = f"same picture as {best['id']} ({best.get('credit', '')})"


# ------------------------------------------------------------------ contact sheets
def sheet_for(story: Story, it: dict) -> Path:
    from PIL import Image

    from .footage import make_sheet, probe, video_frames
    out = story.p("media", "check", f"{it['id']}.jpg")
    src = story.p(it["path"])
    if out.exists() and out.stat().st_mtime >= src.stat().st_mtime:
        return out
    title = f"{it['id']} {it['kind']} | {it.get('credit', '')} | shot: {it.get('shot', '')}"
    if it["kind"] == "image":
        im = Image.open(src)
        im.thumbnail((960, 960))
        make_sheet([(0, im)], out, title, cols=1, tile_w=im.width)
    else:
        dur = probe(src)["duration"] or float(it.get("duration") or 8)
        n = 8 if dur > 6 else 4
        make_sheet(video_frames(src, [dur * (i + 0.5) / n for i in range(n)]), out, title, cols=4, tile_w=360)
    return out


def sheets(story: Story, only_unchecked: bool = False) -> dict:
    from .media import media_index
    d = read_json(story.p("dossier.json"), {}) or {}
    ent = d.get("entities") or {}
    checks = load_checks(story)
    rows = []
    for it in media_index(story):
        if it.get("duplicate_of") or (only_unchecked and checks.get(it["path"])):
            continue
        try:
            sheet = str(sheet_for(story, it))
        except Exception as e:  # noqa: BLE001
            sheet = f"(no sheet: {str(e)[:100]})"
        rows.append({"id": it["id"], "kind": it["kind"], "shot": it.get("shot"), "why": it.get("why"),
                     "credit": it.get("credit"), "origin": it.get("origin"), "title": it.get("title"),
                     "published": it.get("published"), "days_after_event": it.get("days_after_event"),
                     "generic": it.get("generic"), "file_or_representative": it.get("file_or_representative"),
                     "size": (it.get("quality") or {}).get("size"),
                     "sheet_to_look_at": sheet, "label": checks.get(it["path"])})
    return {"story": {"headline": d.get("headline"), "event_date": d.get("event_date"), "summary": d.get("summary"),
                      "people": ent.get("people", []), "organisations": ent.get("organisations", []),
                      "products": ent.get("products", []), "places": ent.get("places", [])},
            "items": rows,
            "label_with": "nr media-label <id> --relevance exact|related|generic|wrong --category <one> "
                          "[--problems a,b] [--text yes|no|none] --note \"what you see\"",
            "categories": list(CATEGORY), "problems": list(PROBLEMS)}


def unchecked(story: Story) -> list[dict]:
    from .media import media_index
    checks = load_checks(story)
    return [it for it in media_index(story) if not it.get("duplicate_of") and it["path"] not in checks]


def run_check(story: Story, log) -> dict:
    """The media-checker agent labels every unchecked item; returns counts."""
    s = load_settings()
    todo = unchecked(story)
    if todo:
        prompt = (skill_text("media-checker") + "\n\n---\nYour working folder is this story's folder. Start with "
                  "`nr media-sheets --unchecked` and label every item it lists.")
        run_agent(prompt, cwd=story.dir, log=story.p("logs", "media_check.log"), allow=["shell(nr:*)"],
                  timeout_min=float(s.get("agents.timeout_min.media_check", 10)),
                  env={"NEWSREELS_STORY": story.dir}, name="media-check")
    from .media import media_index
    items = media_index(story)
    left = [it["id"] for it in items if not it.get("duplicate_of") and not it.get("check")]
    if left:
        log(f"media check: {len(left)} item(s) left unlabelled: {', '.join(left)}")
    return {"labelled": sum(bool(it.get("check")) for it in items), "unlabelled": len(left),
            "blocked_by_check": sum(bool(verdict(it.get("check"))) for it in items),
            "duplicates": sum(bool(it.get("duplicate_of")) for it in items)}
