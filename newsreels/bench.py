"""Visual benchmark for reels: scores what a viewer sees (motion, variety, repeats, framing, sharpness) from
timeline.json + media_index.json. `--rebuild` rebuilds the media index and timeline with the current code in a
scratch copy of each story (media folders are linked, never copied or changed), so framing and editing changes
can be measured on past reels without re-rendering or touching the run."""
from __future__ import annotations

import json
import shutil
import subprocess
from collections import Counter
from pathlib import Path

from .state import Story
from .timeline import W, H, _crop
from .util import read_json, write_json

COPY = ("story.json", "dossier.json", "script.json", "video.json", "edit.json", "state.json")


def _upscale(m: dict) -> float:
    w, h = (m.get("px") or [m.get("width") or 0, m.get("height") or 0])[:2]
    if not (w and h):
        return 1.0
    b = m.get("box") or [0, 0, 1, 1]
    return max(W / (w * (b[2] - b[0])), H / (h * (b[3] - b[1])))


def _legacy_rect(m: dict, focus, z: float, pos=None, origin=None) -> list[float]:
    """Source rectangle [x0, y0, x1, y1] (fractions) of a Phase 0 cover crop: object-position + zoom about the
    origin."""
    crop = _crop({**m, "focus": focus})
    wi, hi = crop["scaled"]
    px, py = pos or crop["pos"]
    ox, oy = (wi - W) * px, (hi - H) * py
    cx, cy = (origin or crop["origin"])[0] * W, (origin or crop["origin"])[1] * H
    # output (u, v) shows source ((u - cx) / z + cx + ox) / wi
    return [((0 - cx) / z + cx + ox) / wi, ((0 - cy) / z + cy + oy) / hi,
            ((W - cx) / z + cx + ox) / wi, ((H - cy) / z + cy + oy) / hi]


def _sig(faces: list) -> list:
    """Faces that matter: at least 60% of the biggest face's height and not tiny."""
    big = max((f[3] for f in faces), default=0)
    return [f for f in faces if f[3] >= max(0.6 * big, 0.035)]


def _cut(rects: list[list[float]], faces: list) -> int:
    """Faces less than 90% inside every one of the rects (a face in either stack panel is not cut)."""
    from .reframe import inside
    n = 0
    for f in _sig(faces):
        b = [f[0], f[1], f[0] + f[2], f[1] + f[3]]
        if max((inside(r, b) for r in rects), default=0.0) < 0.9:
            n += 1
    return n


def _views(sh: dict, m: dict, t: float | None = None) -> list[list[list[float]]]:
    """The source rectangles a shot shows: one list per moment checked (start/end of a camera move, or a source
    time for clips), each holding one rect (two for stack). [] for contain/cards."""
    from .reframe import STACK_H, track_at, view_rect
    fit = sh.get("fit")
    if fit == "contain" or sh.get("kind") in ("card", "map"):
        return [[[0.0, 0.0, 1.0, 1.0]]]
    zs = sh.get("zoom") or [1.0, 1.0]
    if sh.get("px"):
        px, box = sh["px"], sh.get("box") or [0, 0, 1, 1]
        if fit == "stack":
            return [[view_rect(px, box, p["cam"], p["zoom"] * z, W, STACK_H) for p in sh["panels"]] for z in zs]
        if sh.get("track") and t is not None:
            return [[view_rect(px, box, track_at(sh["track"], t), z)] for z in zs]
        if sh.get("cam"):
            return [[view_rect(px, box, c, z)] for c, z in zip(sh["cam"], zs)]
    pos = sh.get("pos")
    return [[_legacy_rect(m, m.get("focus") or [0.5, 0.45], max(zs), pos, sh.get("origin"))]]


def _p0_views(sh: dict, m: dict) -> list[list[list[float]]]:
    """What Phase 0 framing showed for the same shot: a static crop on the old focus (area-weighted mean of
    Haar faces), contain only for graphics/tiny sources."""
    if sh.get("kind") == "card":
        return [[[0.0, 0.0, 1.0, 1.0]]]
    w, h = (m.get("px") or [0, 0])[:2]
    up = max(W / w, H / h) if w and h else 1.0
    if m.get("graphic") or up > 3.2 or (m["kind"] == "image" and (m.get("aspect") or 1) > 2.4):
        return [[[0.0, 0.0, 1.0, 1.0]]]
    z = max(sh.get("zoom") or [1.0])
    return [[_legacy_rect({k: v for k, v in m.items() if k != "box"}, m.get("focus0") or m.get("focus") or [0.5, 0.45],
                          z)]]


def _played(sh: dict, d: float) -> list[float]:
    """Source times a clip shot shows (trim .. trim + d, wrapping when it loops)."""
    t0, ln = float(sh.get("trim") or 0), float(sh.get("clipLen") or 0) or 1e9
    return [t0 + ((k * 0.5) % max(0.5, ln - t0)) for k in range(int(d / 0.5) + 1)]


def _shot_quality(sh: dict, m: dict, d: float) -> dict:
    """faces_cut / subject samples lost for one shot, with the new framing and with Phase 0's."""
    from .reframe import inside
    q = {"cut": 0, "cut_p0": 0, "lost": 0, "lost_p0": 0, "n": 0}
    if m.get("kind") == "image" or sh.get("kind") == "image":
        faces = m.get("faces") or []
        if faces:
            q["cut"] = max(_cut(r, faces) for r in _views(sh, m))
            q["cut_p0"] = max(_cut(r, faces) for r in _p0_views(sh, m))
        return q
    times = _played(sh, d)
    fs = {round(s[0], 2): s[1] for s in m.get("fs") or []}
    subj = m.get("subj") or []
    for t in times:
        near = min(fs, key=lambda x: abs(x - t), default=None)
        if near is not None and abs(near - t) <= 0.3:
            q["cut"] = max(q["cut"], max(_cut(r, fs[near]) for r in _views(sh, m, t)))
            q["cut_p0"] = max(q["cut_p0"], max(_cut(r, fs[near]) for r in _p0_views(sh, m)))
        s = min(subj, key=lambda x: abs(x[0] - t), default=None)
        if s is not None and abs(s[0] - t) <= 0.3:
            b = [s[1], s[2], s[1] + s[3], s[2] + s[4]]
            q["n"] += 1
            q["lost"] += int(min(max(inside(r, b) for r in rr) for rr in _views(sh, m, t)) < 0.5)
            q["lost_p0"] += int(min(max(inside(r, b) for r in rr) for rr in _p0_views(sh, m)) < 0.5)
    return q


def _repeats(shots: list[dict], idx: dict[str, dict], dur: float) -> dict:
    """Photos shown again later (after other shots), clip seconds that play more than once, and the media's
    shot units (photo = 1, clip = 1 per 3 s) for comparison with the number of shots."""
    seq, segs = [], {}
    for j, sh in enumerate(shots):
        mid = sh.get("media")
        if not mid or mid in ("card", "map") or sh.get("kind") in ("card", "map"):
            continue
        end = sh["end"] if j + 1 < len(shots) else dur
        if sh.get("kind") == "video":
            t0 = float(sh.get("trim") or 0)
            segs.setdefault(mid, []).append((t0, t0 + max(0.0, end - sh["start"])))
        seq.append(mid)
    runs = [m for k, m in enumerate(seq) if k == 0 or seq[k - 1] != m]
    photo = sum(n - 1 for m, n in Counter(runs).items() if (idx.get(m) or {}).get("kind") == "image")
    replay = 0.0
    for mid, iv in segs.items():
        clip_len = float((idx.get(mid) or {}).get("duration") or 0) or 1e9
        shown = sum(b - a for a, b in iv)  # what plays (a shot past the clip's end loops: that part repeats)
        iv = sorted((a, min(b, clip_len)) for a, b in iv)
        union, cur = 0.0, None
        for a, b in iv:
            if cur and a <= cur[1]:
                cur = (cur[0], max(cur[1], b))
            else:
                union += (cur[1] - cur[0]) if cur else 0.0
                cur = (a, b)
        union += (cur[1] - cur[0]) if cur else 0.0
        replay += max(0.0, shown - min(union, clip_len))
    from .media import shot_units
    usable = [m for m in idx.values() if not m.get("blocked") and not m.get("run_reuse")]
    return {"photo_repeats": photo, "replayed_s": round(replay, 1), "units": shot_units(usable)}


def score(timeline: dict, media: list[dict]) -> dict:
    from .media_quality import tier
    from .reframe import STACK_H, cover_scale
    idx = {m["id"]: m for m in media}
    shots = timeline.get("shots") or []
    dur = float(timeline.get("duration") or 0) or 1.0
    per: dict[str, float] = {}
    video = cards = contain = stack = low_s = 0.0
    upscale, repeats = 1.0, 0
    tot = {"cut": 0, "cut_p0": 0, "lost": 0, "lost_p0": 0, "n": 0}
    clip_cut = 0
    for j, sh in enumerate(shots):
        end = sh["end"] if j + 1 < len(shots) else timeline.get("duration", sh["end"])
        d = max(0.0, end - sh["start"])
        mid = sh.get("media") or "card"
        if sh.get("kind") == "map":
            continue
        if sh.get("kind") == "card" or mid == "card":
            cards += d
            continue
        per[mid] = per.get(mid, 0.0) + d
        m = idx.get(mid, {})
        video += d if sh.get("kind") == "video" else 0.0
        contain += d if sh.get("fit") == "contain" else 0.0
        stack += d if sh.get("fit") == "stack" else 0.0
        if m and sh.get("fit") in ("cover", "stack"):
            if sh.get("fit") == "stack" and sh.get("px"):
                s0 = cover_scale(sh["px"], sh.get("box") or [0, 0, 1, 1], W, STACK_H)
                upscale = max(upscale, s0 * max(p["zoom"] for p in sh["panels"]) * max(sh.get("zoom") or [1.0]))
            else:
                upscale = max(upscale, _upscale(m) * max(sh.get("zoom") or [1.0]))
        if m:
            q = _shot_quality(sh, m, d)
            for k in tot:
                tot[k] += q[k]
            if sh.get("kind") == "video":
                clip_cut += q["cut"]
            t = tier(m)
            if t == "poor" or (t == "low" and sh.get("fit") != "contain"):
                low_s += d
        if j and shots[j - 1].get("media") == mid and sh.get("kind") == "image":
            repeats += 1
    first = shots[0] if shots else {}
    rep = _repeats(shots, idx, dur)
    return {"shots": len(shots), "distinct": len(per), "video_share": round(video / dur, 3),
            "photo_repeats": rep["photo_repeats"], "replayed_s": rep["replayed_s"],
            "units": rep["units"],
            "top_share": round(max(per.values(), default=0.0) / dur, 3), "card_share": round(cards / dur, 3),
            "contain_share": round(contain / dur, 3), "stack_share": round(stack / dur, 3), "back_to_back": repeats,
            "faces_cut": tot["cut"], "faces_cut_p0": tot["cut_p0"], "clip_faces_cut": clip_cut,
            "subject_samples": tot["n"], "subject_lost": tot["lost"], "subject_lost_p0": tot["lost_p0"],
            "max_upscale": round(upscale, 2), "low_res_s": round(low_s, 1),
            "opening": "card" if first.get("kind") in (None, "card") else
                       ("graphic" if first.get("graphic") else first.get("kind"))}


def _junction(link: Path, target: Path) -> None:
    if link.exists():
        return
    subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)


def rebuild(story_dir: Path, work: Path) -> tuple[dict, list[dict]]:
    """Media index + timeline with the current code, in work/<story> (the run is left as it is)."""
    from .media import media_index
    from .timeline import build_timeline
    d = work / story_dir.parent.parent.name / story_dir.name
    d.mkdir(parents=True, exist_ok=True)
    for n in COPY:
        if (story_dir / n).exists():
            shutil.copy2(story_dir / n, d / n)
    (d / "audio").mkdir(exist_ok=True)
    shutil.copy2(story_dir / "audio" / "words.json", d / "audio" / "words.json")
    for n in ("run.json",):
        if (story_dir.parent.parent / n).exists():
            shutil.copy2(story_dir.parent.parent / n, d.parent / n)
    if (story_dir / "media").exists():
        md = d / "media"
        md.mkdir(exist_ok=True)
        for f in (story_dir / "media").iterdir():
            if f.is_dir():
                _junction(md / f.name, f)
        cur = story_dir / "media" / ".current"
        if cur.exists():  # point at the linked folder so paths stay relative to the scratch story
            (md / ".current").write_text(str(md / Path(cur.read_text(encoding="utf-8").strip()).name),
                                         encoding="utf-8")
        if (story_dir / "media" / "analysis.json").exists() and not (md / "analysis.json").exists():
            shutil.copy2(story_dir / "media" / "analysis.json", md / "analysis.json")
        for n in ("check.json", "hashes.json"):  # the checker's labels and duplicate hashes (Phase 2 stories)
            if (story_dir / "media" / n).exists():
                shutil.copy2(story_dir / "media" / n, md / n)
    st = Story(d)
    items = media_index(st)
    tl = build_timeline(st)
    return tl, items


def bench(paths: list[str], do_rebuild: bool = False, work: Path | None = None) -> dict[str, dict]:
    out = {}
    for p in paths:
        pp = Path(p)
        dirs = [pp] if (pp / "story.json").exists() else sorted(x for x in (pp / "stories").glob("*") if x.is_dir())
        for sd in dirs:
            key = f"{sd.parent.parent.name}/{sd.name}"
            if not (sd / "audio" / "words.json").exists() or not (sd / "timeline.json").exists():
                continue  # never voiced or rendered: nothing to score
            try:
                if do_rebuild:
                    tl, items = rebuild(sd, work or Path("runs") / "_bench" / "work")
                else:
                    tl = read_json(sd / "timeline.json", None)
                    items = read_json(sd / "media_index.json", []) or []
                if not tl:
                    continue
                out[key] = score(tl, items)
            except Exception as e:  # noqa: BLE001 - one broken story must not stop the benchmark
                out[key] = {"error": str(e)[:200]}
    return out


def summary(res: dict[str, dict]) -> dict:
    ok = [r for r in res.values() if "error" not in r]
    if not ok:
        return {}
    n = len(ok)
    avg = lambda k: round(sum(r.get(k, 0) for r in ok) / n, 3)  # noqa: E731
    tot = lambda k: sum(r.get(k, 0) for r in ok)  # noqa: E731
    out = {"stories": n, "video_share": avg("video_share"), "no_video": sum(r["video_share"] == 0 for r in ok),
           "distinct": avg("distinct"), "top_share": avg("top_share"), "card_share": avg("card_share"),
           "contain_share": avg("contain_share"), "stack_share": avg("stack_share"),
           "back_to_back": tot("back_to_back"), "faces_cut": tot("faces_cut"), "faces_cut_p0": tot("faces_cut_p0"),
           "photo_repeats": tot("photo_repeats"), "replayed_s": round(tot("replayed_s"), 1),
           "reels_with_repeats": sum(r.get("photo_repeats", 0) > 0 or r.get("replayed_s", 0) > 0.5 for r in ok),
           "units": avg("units"),
           "clip_faces_cut": tot("clip_faces_cut"), "over_2_5x": sum(r["max_upscale"] > 2.5 for r in ok),
           "low_res_s": avg("low_res_s"), "reels_with_low_res": sum(r.get("low_res_s", 0) > 0 for r in ok),
           "weak_opening": sum(r["opening"] in ("card", "graphic") for r in ok)}
    samples = tot("subject_samples")
    if samples:
        out.update({"subject_lost": round(tot("subject_lost") / samples, 3),
                    "subject_lost_p0": round(tot("subject_lost_p0") / samples, 3)})
    return out


def add_cli(sp) -> None:
    p = sp.add_parser("bench", help="score reels' visuals (motion, variety, repeats, framing, sharpness)")
    p.add_argument("paths", nargs="*", help="story folders or run folders")
    p.add_argument("--set", help="a file listing story folders, one per line (e.g. config/bench_stories.txt)")
    p.add_argument("--rebuild", action="store_true", help="rebuild media index + timeline with the current code")
    p.add_argument("--work", default="runs/_bench/work", help="scratch folder for --rebuild")
    p.add_argument("--save", help="write results to <bench-dir>/<name>.json")
    p.add_argument("--compare", help="a saved result name (in --bench-dir) to compare against")
    p.add_argument("--bench-dir", default="runs/_bench", help="where --save writes and --compare reads results")
    p.set_defaults(fn=_cmd)


def _cmd(a) -> None:
    paths = list(a.paths)
    if a.set:
        paths += [x.strip() for x in Path(a.set).read_text(encoding="utf-8").splitlines()
                  if x.strip() and not x.startswith("#") and Path(x.strip()).exists()]
    res = bench(paths, a.rebuild, Path(a.work).resolve())
    bdir = Path(a.bench_dir)
    base = read_json(bdir / f"{a.compare}.json", None) if a.compare else None
    for k, r in res.items():
        print(k, json.dumps(r))
    s = summary(res)
    print("SUMMARY", json.dumps(s))
    if base:
        print("BEFORE ", json.dumps(base.get("summary", {})))
    if a.save:
        write_json(bdir / f"{a.save}.json", {"results": res, "summary": s})
