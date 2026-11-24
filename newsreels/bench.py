"""Visual benchmark for reels: scores what a viewer sees (motion, variety, repeats, framing, sharpness) from
timeline.json + media_index.json. `--rebuild` rebuilds the media index and timeline with the current code in a
scratch copy of each story (media folders are linked, never copied or changed), so framing and editing changes
can be measured on past reels without re-rendering or touching the run."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

from .state import Story
from .timeline import W, H, _crop
from .util import read_json, write_json

COPY = ("story.json", "dossier.json", "script.json", "video.json", "edit.json", "state.json")


def _upscale(m: dict) -> float:
    w, h = (m.get("px") or [m.get("width") or 0, m.get("height") or 0])[:2]
    return max(W / w, H / h) if w and h else 1.0


def _faces_cut(sh: dict, m: dict) -> int:
    """Faces that the shot's crop (at its tightest zoom) cuts through or leaves out, while part stays visible
    or the face was the subject."""
    if sh.get("fit") != "cover" or not m.get("faces"):
        return 0
    crop = _crop(m)
    wi, hi = crop["scaled"]
    px, py = sh.get("pos") or crop["pos"]
    ox, oy = (wi - W) * px, (hi - H) * py
    z = max(sh.get("zoom") or [1.0])
    cx, cy = (sh.get("origin") or [0.5, 0.5])[0] * W, (sh.get("origin") or [0.5, 0.5])[1] * H
    cut = 0
    for (x, y, fw, fh) in m["faces"]:
        l, r = ((x * wi - ox) - cx) * z + cx, (((x + fw) * wi - ox) - cx) * z + cx
        t, b = ((y * hi - oy) - cy) * z + cy, (((y + fh) * hi - oy) - cy) * z + cy
        inside = max(0.0, min(r, W) - max(l, 0)) * max(0.0, min(b, H) - max(t, 0)) / max(1e-6, (r - l) * (b - t))
        if inside < 0.9:
            cut += 1
    return cut


def score(timeline: dict, media: list[dict]) -> dict:
    idx = {m["id"]: m for m in media}
    shots = timeline.get("shots") or []
    dur = float(timeline.get("duration") or 0) or 1.0
    per: dict[str, float] = {}
    video = cards = contain = 0.0
    upscale, faces_cut, repeats = 1.0, 0, 0
    for j, sh in enumerate(shots):
        end = sh["end"] if j + 1 < len(shots) else timeline.get("duration", sh["end"])
        d = max(0.0, end - sh["start"])
        mid = sh.get("media") or "card"
        if sh.get("kind") == "card" or mid == "card":
            cards += d
            continue
        per[mid] = per.get(mid, 0.0) + d
        m = idx.get(mid, {})
        video += d if sh.get("kind") == "video" else 0.0
        contain += d if sh.get("fit") == "contain" else 0.0
        if sh.get("fit") == "cover" and m:
            upscale = max(upscale, _upscale(m) * max(sh.get("zoom") or [1.0]))
            faces_cut += _faces_cut(sh, m)
        if j and shots[j - 1].get("media") == mid and sh.get("kind") == "image":
            repeats += 1
    first = shots[0] if shots else {}
    return {"shots": len(shots), "distinct": len(per), "video_share": round(video / dur, 3),
            "top_share": round(max(per.values(), default=0.0) / dur, 3), "card_share": round(cards / dur, 3),
            "contain_share": round(contain / dur, 3), "back_to_back": repeats, "faces_cut": faces_cut,
            "max_upscale": round(upscale, 2),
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
    avg = lambda k: round(sum(r[k] for r in ok) / n, 3)  # noqa: E731
    return {"stories": n, "video_share": avg("video_share"), "no_video": sum(r["video_share"] == 0 for r in ok),
            "distinct": avg("distinct"), "top_share": avg("top_share"), "card_share": avg("card_share"),
            "contain_share": avg("contain_share"), "back_to_back": sum(r["back_to_back"] for r in ok),
            "faces_cut": sum(r["faces_cut"] for r in ok), "over_2_5x": sum(r["max_upscale"] > 2.5 for r in ok),
            "weak_opening": sum(r["opening"] in ("card", "graphic") for r in ok)}


def add_cli(sp) -> None:
    p = sp.add_parser("bench", help="score reels' visuals (motion, variety, repeats, framing, sharpness)")
    p.add_argument("paths", nargs="*", help="story folders or run folders")
    p.add_argument("--set", help="a file listing story folders, one per line (e.g. config/bench_stories.txt)")
    p.add_argument("--rebuild", action="store_true", help="rebuild media index + timeline with the current code")
    p.add_argument("--work", default="runs/_bench/work", help="scratch folder for --rebuild")
    p.add_argument("--save", help="write results to runs/_bench/<name>.json")
    p.add_argument("--compare", help="a saved result name to compare against")
    p.set_defaults(fn=_cmd)


def _cmd(a) -> None:
    paths = list(a.paths)
    if a.set:
        paths += [x.strip() for x in Path(a.set).read_text(encoding="utf-8").splitlines()
                  if x.strip() and not x.startswith("#") and Path(x.strip()).exists()]
    res = bench(paths, a.rebuild, Path(a.work).resolve())
    base = read_json(Path("runs") / "_bench" / f"{a.compare}.json", None) if a.compare else None
    for k, r in res.items():
        print(k, json.dumps(r))
    s = summary(res)
    print("SUMMARY", json.dumps(s))
    if base:
        print("BEFORE ", json.dumps(base.get("summary", {})))
    if a.save:
        write_json(Path("runs") / "_bench" / f"{a.save}.json", {"results": res, "summary": s})
