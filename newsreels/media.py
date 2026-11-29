"""Step 2: photos and video, by driving news-media-agent with a Copilot CLI agent (plus this repo's `nr`
footage tools for organiser/brand channels, news agencies, X posts and article/blog embeds), a supervisor that
checks the result and sends follow-ups for missing shots, and a checker agent that labels every item."""
from __future__ import annotations

import re
import shutil
from pathlib import Path

from .agent import run_agent
from .config import load_settings
from .state import Story
from .util import read_json, write_json

MEDIA_PROMPT = """You are the photo and video editor for a news reel. Collect media for ONE story by
following the news-media skill in .claude/skills/news-media/SKILL.md (read it first, then follow it), with the
changes below.

Differences from the skill text, because you run inside an automated pipeline:
- Run the tools as `nm <command> ...` instead of `python tools.py <command> ...` (same arguments).
  Write channel handles as `@name` (never `/@name`, which is read as a file path and refused).
- You may also run this pipeline's footage tools, `nr <command> ...` (listed below). Only `nm` and `nr`
  commands are allowed.
- "Read the grid image" means: open the `grid_to_look_at` / `sheet_to_look_at` file with your file viewing
  tool and look at it.
- Do not ask questions; nobody is watching. Decide, and note doubts in the finish summary.
- The story has already been researched from several sources (below). Do NOT run `nm news`.
  Read 2-3 of the article URLs below (in the order given). If a read fails or is thin, go to the next URL.
- Register every official site below with `nm official-site <domain>` BEFORE reading its pages.

SOURCES - this replaces the skill's section 4 rule "official footage only":
- Official first: the subject's own pages and verified channel (`nm` tools), AND its organiser/league side
  channels (Hockey India League, Tennis TV, FORMULA 1, Black Sticks ...), country brand channels ("Motorola
  India"), videos embedded in official blog/newsroom pages (blog.google, about.fb.com mp4s) and official Shorts.
  `nm channels` only finds the verified main channel: find the others with `nr yt-channels "<name>"`, and run
  `nr page-media <official page>` to list videos embedded in blog/newsroom pages.
- News sources are allowed too: news agencies and channels, rights-holder sports highlights, exec/employee/
  journalist X posts, creators who filmed the product, photos from news-site and wire pages (ANI, PTI, IANS,
  Reuters, AP). Allow-listed channels for this story's beat ({beat}):
{channels}
  Unlisted channels are allowed only when they are the original source (the organiser, the brand, the person,
  the creator who filmed it) - never re-uploads.
- Never: {blocked}.
- Credits never go on the picture: the tools record each item's credit (channel/outlet) for the credits file.
  Other outlets' logos visible in footage are acceptable - never blur, crop out on purpose or edit them away;
  prefer moments where they are small.

`nr` FOOTAGE TOOLS (use them for every video that is not the subject's own channel/page, and for wire/news
photos; for the subject's own YouTube videos prefer `nr clip --official` too: it downloads up to 4K with a
high-quality encode, while `nm clip` stops at 1080p - keep `nm clip` for official-page videos `nr clip` cannot
fetch):
  nr yt-search "<query>" [--channel @handle] [--sort date|relevance]
        YouTube by upload date (default) or inside one channel; each result has `days_after_event` and flags
        (STALE, Short, unlisted, ...). Blocked channels are removed.
  nr yt-channels "<name>"          every channel with that name (organiser, league, country brand)
  nr video-info <url>              upload time, length, resolution, vertical?, chapters, most replayed
  nr storyboard <url> [--from 60 --to 240] [--exact]
        contact sheet of a video WITHOUT downloading it (works for YouTube; X/news sites get a small preview)
  nr clip <url> --start 95 --len 10 --shot "..." --why "..." [--origin wire|news|creator|social|fan]
          [--official] [--generic]      downloads only those seconds (YouTube, X posts, news-site players, mp4)
  nr page-media <article or blog url>   YouTube/X/mp4 videos and photos (with captions and credits) on a page
  nr add-photo <image url> --page <page url> --shot "..." --why "..." [--credit "PTI"]
  nr extra                          what you added (ids x01 ...);  nr extra-drop <id> --why "..." to undo

VIDEO RULES:
1. Exact event and date. The footage must show THIS event: check `days_after_event` (a STALE upload is never
   the event) and, in the storyboard, scorebugs, captions and lower-thirds (right teams, score, names, place).
   For a person, a clip from another recent appearance is fine only if --why says what and when it is.
2. Storyboard before download: run `nr storyboard` and look at it; pick seconds that show the subject.
   Skip studio/anchor shots, reporters' pieces to camera, slideshows of photos, AI-made or "LEAKED" renders,
   re-uploads, sponsor/ad banners (news uploads often splice an ad card in), and frames whose ticker carries
   other news.
3. Prefer horizontal originals over templated news Shorts, and the original X post over a channel re-upload.
   Find X posts through `nr page-media` on the articles (embedded posts), then `nr video-info`/`nr clip`.
4. Sports: short key moments tied to the story (the goal, the wicket, the celebration, the trophy), 6-12 s
   each - never a highlight montage. Rights-holder and organiser highlights are allowed. The reel is vertical
   (9:16): prefer close-ups, replays and celebrations over wide broadcast shots where players are tiny.
   Creator/product videos cut to the presenter every few seconds: pick 3-6 s product-only windows, checked
   with `nr storyboard <url> --from a --to b --exact` (real frames of that window, not storyboard tiles).
   Clips that cut to a presenter, a studio or a split screen are rejected by the checker.
5. Download only what you need: 6-15 s per clip, as many clips as the story needs (often 4-8; a long video may
   give 2-4 separate moments - each `nr clip` call is its own item). YouTube blocks bursts, so
   work one request at a time; if a tool reports a bot check after its retries, move on to other sources.
6. --why says what is visible and when it was filmed ("ANI: Modi and Shah flag off the train by video link,
   23 Nov"). Generic b-roll (markets, prices, buildings): pass --generic and start --why with "GENERIC:".
{beat_note}
PICTURE QUALITY - the reel is 1080x1920 and is watched full-screen on phones: small or blurry sources look soft.
- Photos: prefer at least 1080 px on the short side (720 px is the floor for a full-screen shot). Article lead
  images and social cards are often 1200x675 renditions: look for the original (wire/official galleries, the
  organiser's or ministry's photo page, Wikimedia's full-size file, the same photo on another outlet's page).
  `nr add-photo` already fetches the biggest verified rendition of the URL you give it; the size it reports is
  what the reel gets. Never keep thumbnails, screenshots of photos or upscaled/blurry copies.
- Video: prefer 1080p or higher (`nr video-info` / `nr yt-search` flag LOW-RES sources); a 360p/480p upload is a
  last resort when no sharper copy of that moment exists - say so in --why.
- Low-resolution items count as less than one shot unit towards the target below, so collect sharper ones.
TARGET - enough DIFFERENT pictures that no photo or clip has to be shown twice. A reel is 12-14 shots of about
3 s. Count shot units: every photo is 1; every clip is 1 per CAMERA SCENE it contains (a single continuous 8 s
shot is 1, however long; a clip with three camera cuts is 3; a long pan or drone scene of 10 s+ counts 2) - showing
the same scene again later reads as the same video. So prefer several short clips of DIFFERENT scenes (another
angle, another moment, the crowd, the place, the people) over one long clip, and cut each `nr clip` to one scene.
Low-resolution items count half, thumbnails a quarter.
Collect at least {target_units} units: the event moment itself, a shot of each central person, at least {min_clips} video
clips when footage of the event exists, and the places/products involved. Time is not a constraint: keep going
until the target is met; stop only when the sources are genuinely exhausted (say so in the finish summary).
BUDGET: ignore the skill's "Budget and limits" numbers (about 12 image searches and 8 video commands, 6-10 photos,
2-3 clips per video, at most 9 clips): they are for a hand-made post. Here the target above decides when you stop;
a long official video (press conference, keynote, explainer) may give 4-6 clips of different scenes.
Photos of people and places: also search Wikimedia Commons with `nr commons "<person or place>"` (free licences,
full-size files): add the one you pick with `nr add-photo <url> --page <file page> --credit "<credit it gives>"`.
{run_used}

STORY: {headline}
SUMMARY: {summary}
EVENT DATE: {event_date}
CENTRAL PEOPLE: {people}
CENTRAL ORGANISATIONS / PRODUCTS / PLACES: {orgs}
OFFICIAL SITES: {official_sites}
OFFICIAL PAGES ABOUT THIS STORY: {official_urls}
ARTICLE URLS (best first): 
{urls}
SUGGESTED SHOTS (adapt them): 
{shots}

Start with: nm start "{title}"
Finish with: nm finish --summary "..."  (always call finish, even if some shots are missing)."""

MARKETS_NOTE = """
MARKETS/ECONOMY STORY: there is no footage of the "event" (an index move, a price, a rate). Get clearly generic
but on-topic b-roll from wire/news channels or photos (dealing room, ticker boards, the exchange building,
jewellery shop, fuel pump, the central bank) and label it --generic; never present it as the day's event."""

FOLLOWUP_PROMPT = """The pipeline supervisor checked your media folder:
{problems}

Keep working in the same story folder (do NOT run `nm start` again). {asks}
Remember: real photos only, no watermarks; video from the subject's official pages/channels (`nm`) or from
allow-listed news/organiser/creator sources with the `nr` footage tools (storyboard before download, the exact
event and date for footage presented as the event, no other-event video, no studio/anchor shots). Older uploads
are fine as file footage or generic b-roll (say so in --why, pass --generic for b-roll): don't drop items you
already kept unless the checker blocked them - this round is about ADDING different material.
When done, run `nm finish --summary "..."` again."""

def media_root(story: Story) -> Path:
    return story.p("media")


def media_folder(story: Story) -> Path | None:
    cur = media_root(story) / ".current"
    if cur.exists():
        p = Path(cur.read_text(encoding="utf-8").strip())
        return p if p.exists() else None
    found = sorted(media_root(story).glob("*/_work/state.json"))
    return found[-1].parent.parent if found else None


def media_index(story: Story) -> list[dict]:
    """Every kept photo and clip: news-media-agent's as m01, m02 ..., then the `nr` footage tools' extras with
    their own stable ids x01, x02 ... (paths relative to the story folder). Each item carries its source class
    (`origin`, `rights`, `credit`), the checker's labels (`check`) and `blocked`/`duplicate_of` flags."""
    from . import footage, media_check
    f = media_folder(story)
    items = []
    if f:
        st = read_json(f / "_work" / "state.json", {}) or {}
        rel = f.relative_to(story.dir).as_posix()
        for k in st.get("kept", []):
            c = st.get("cands", {}).get(k["id"], {})
            if not (f / k["path"]).exists():
                continue
            rights = c.get("rights", "third_party")
            items.append({"kind": "image", "path": f"{rel}/{k['path']}", "shot": k["shot"], "why": k.get("why", ""),
                          "credit": c.get("credit", ""), "rights": rights,
                          "width": c.get("w", 0), "height": c.get("h", 0), "source_url": c.get("url", ""),
                          "origin": _image_origin(rights, c.get("source", "")), "title": c.get("title", "")})
        videos = st.get("videos", {}) or {}
        for c in st.get("clips", []):
            it = _clip_item(f, rel, c, c.get("shot", ""), c.get("channel", ""), c.get("rights", "official"))
            if it:
                v = videos.get(c.get("video"), {}) or {}
                it.update(published=v.get("published"), title=c.get("title") or v.get("title", ""))
                items.append(it)
        if not items:
            items = _manifest_items(f, rel)
        for i, it in enumerate(items, 1):
            it["id"] = f"m{i:02d}"
        for it in items:
            if it["kind"] == "clip":
                _reclassify_clip(it)
            it.setdefault("origin", "official" if it.get("rights") == "official" else "web")
    items += footage.extra_items(story)
    if not items:
        return []
    from .media_quality import apply_upgrades, item_quality
    apply_upgrades(story, items)
    _annotate(story, items)
    for it in items:
        it["quality"] = item_quality(it)
        if not it["quality"]:
            it.pop("quality")
    _block_sources(items)
    media_check.apply_checks(story, items)
    media_check.dedupe(story, items)
    _flag_run_reuse(story, items)
    write_json(story.p("media_index.json"), items)
    return items


def clip_scenes(m: dict) -> list[tuple[float, float]]:
    """A clip's camera scenes [(start, end) s] from the cuts its analysis found (reframe.scene_cuts). Pieces shorter
    than `media.scene_min_s` (a flash, a wipe, a cut burst) join the scene before them. Without cut data the clip
    is taken as one scene: what a viewer sees as "the same video" when it comes back."""
    dur = float(m.get("duration") or 0)
    if dur <= 0:
        return []
    min_s = float(load_settings().get("media.scene_min_s", 1.5) or 1.5)
    marks = sorted({round(float(c), 2) for c in m.get("cuts") or [] if 0 < float(c) < dur})
    out: list[list[float]] = []
    for a, b in zip([0.0] + marks, marks + [dur]):
        if out and (b - a < min_s or out[-1][1] - out[-1][0] < min_s):
            out[-1][1] = b
        else:
            out.append([a, b])
    if len(out) > 1 and out[-1][1] - out[-1][0] < min_s:
        out[-2][1] = out.pop()[1]
    return [(round(a, 2), round(b, 2)) for a, b in out]


def clip_units(m: dict) -> int:
    """Different shots a clip can give: one per camera scene, two for a scene long enough to move far (a pan or a
    drone shot of `media.long_scene_s`+). A single 8 s scene is ONE shot: showing it again later, even other
    seconds of it, reads as the same video."""
    long_s = float(load_settings().get("media.long_scene_s", 10) or 10)
    return max(1, sum(1 + int((b - a) >= long_s) for a, b in clip_scenes(m)))


def shot_units(items: list[dict]) -> int:
    """How many different shots the items can fill: a photo is one, a clip one per camera scene (clip_units);
    low-resolution items count less (media_quality.weight: half, a thumbnail a quarter), so the media agent keeps
    looking for sharper material."""
    from .media_quality import weight
    return int(sum((1 if x.get("kind") != "clip" else clip_units(x)) * weight(x) for x in items) + 1e-9)


def _file_key(p: Path) -> str | None:
    """Content key of a media file (size + hash of its first MB): the same photo/clip saved by two stories."""
    import hashlib
    try:
        with open(p, "rb") as fh:
            return f"{p.stat().st_size}:{hashlib.md5(fh.read(1 << 20)).hexdigest()}"
    except OSError:
        return None


def _run_used(story: Story) -> dict[str, str]:
    """Content keys -> story folder of the media other reels of this run already put on screen (or kept)."""
    used: dict[str, str] = {}
    for d in sorted(story.run_dir.glob("stories/*")):
        if d == story.dir or not d.is_dir():
            continue
        tl = read_json(d / "timeline.json", None)
        shown = {sh.get("media") for sh in (tl or {}).get("shots", [])} if tl else None
        for m in read_json(d / "media_index.json", []) or []:
            if m.get("blocked") or (shown is not None and m.get("id") not in shown):
                continue
            k = _file_key(d / m["path"])
            if k:
                used.setdefault(k, d.name[3:43])
    return used


def _flag_run_reuse(story: Story, items: list[dict]) -> None:
    """Items another reel of this run already uses are marked `run_reuse` (not blocked: they don't count towards
    the media target, the planners prefer other material, and QC notes it)."""
    used = _run_used(story)
    for it in items:
        it.pop("run_reuse", None)
        k = _file_key(story.p(it["path"])) if used else None
        if k and k in used:
            it["run_reuse"] = used[k]


def _image_origin(rights: str, source: str) -> str:
    if rights == "official":
        return "official"
    return "news" if rights == "publisher" or source == "article" else "web"


def _reclassify_clip(it: dict) -> None:
    """`nm clip` records every clip as official; a clip from a known news/creator channel is not."""
    from .footage import classify
    c = classify(it.get("credit", ""), it.get("credit", ""), it.get("source_url", ""))
    if c.get("listed") and c["origin"] != "official":
        it.update(origin=c["origin"], rights=c["rights"])
    else:
        it["origin"] = "official" if it.get("rights") == "official" else "news"


def _block_sources(items: list[dict]) -> None:
    """Block-listed channels (Prasar Bharati, re-uploaders, AI-avatar channels ...) are never used."""
    from .footage import classify
    for it in items:
        if it.get("blocked"):
            continue
        c = classify(it.get("channel") or it.get("credit", ""), it.get("credit", ""), it.get("source_url", ""))
        if c.get("blocked"):
            it["blocked"], it["blocked_why"] = True, c["blocked"]


def _clip_item(f: Path, rel: str, c: dict, shot: str, credit: str, rights: str) -> dict | None:
    """A kept clip. The original (landscape) cut is preferred: the reel reframes it around its subject, which
    beats the media agent's fixed centre crop; the 9:16 copy is the fallback."""
    p = next((x for x in (c.get("path"), c.get("vertical")) if x and (f / x).exists()), None)
    if not p:
        return None
    return {"kind": "clip", "path": f"{rel}/{p}", "shot": shot or c.get("why", "").split(":")[0],
            "why": c.get("why", ""), "credit": credit, "rights": rights,
            "duration": round(float(c["end"]) - float(c["start"]), 2), "vertical": p == c.get("vertical"),
            "source_url": c.get("source_url", "")}


def _manifest_items(f: Path, rel: str) -> list[dict]:
    """Fallback when the agent's work state lost its kept list (seen when a follow-up restarted the
    workspace): `nm finish` already wrote every saved photo and clip to manifest.json."""
    out = []
    for a in (read_json(f / "manifest.json", {}) or {}).get("assets", []):
        if a.get("status") != "saved":
            continue
        reason = str(a.get("reason", ""))
        shot = (a.get("scores") or {}).get("shot") or reason.split(":")[0] or a.get("title", "")
        why = reason.split(":", 1)[1].strip() if ":" in reason else reason
        if a.get("kind") == "image":
            if a.get("path") and (f / a["path"]).exists():
                out.append({"kind": "image", "path": f"{rel}/{a['path']}", "shot": shot, "why": why,
                            "credit": a.get("credit", ""), "rights": a.get("rights", "third_party"),
                            "width": a.get("width", 0), "height": a.get("height", 0),
                            "source_url": a.get("url", "")})
            continue
        for c in a.get("clips") or []:
            it = _clip_item(f, rel, c, "", a.get("credit", ""), a.get("rights", "official"))
            if it:
                out.append(it)
    return out


def _annotate(story: Story, items: list[dict]) -> None:
    """Faces, subject, crop track/layouts and the screenshot/chart flag for each item (newsreels.reframe; cached
    by file size + mtime + analysis version)."""
    from .media_analysis import TEXT_MASKS_V, analyze_clip, analyze_image, measure_luma, text_masks
    from .reframe import VERSION
    keys = ("faces", "focus", "graphic", "aspect", "px", "box", "bg", "subject", "layout", "panels", "product",
            "track", "layouts", "subj", "fs", "focus0", "luma", "kbps", "fps", "masks", "masks_v", "cuts")
    cache_p = story.p("media", "analysis.json")
    cache = read_json(cache_p, {}) or {}
    for it in items:
        p = story.p(it["path"])
        key = f"{it['path']}|{p.stat().st_size}|{int(p.stat().st_mtime)}"
        if (cache.get(key) or {}).get("v") != VERSION:
            hint = f"{it.get('shot', '')} {it.get('why', '')}"
            try:
                cache[key] = (analyze_image if it["kind"] == "image" else analyze_clip)(p, hint)
            except Exception as e:  # noqa: BLE001 - analysis is an enhancement, never a blocker
                cache[key] = {"faces": [], "focus": [0.5, 0.45], "graphic": False, "error": str(e)[:120],
                              "v": VERSION}
        if cache[key].get("luma_v") != 2:  # brightness (gates: dark openings); cheap, added without a re-analysis
            try:
                cache[key]["luma"] = measure_luma(p, it["kind"])
            except Exception:  # noqa: BLE001
                cache[key]["luma"] = None
            cache[key]["luma_v"] = 2
        if it["kind"] == "clip" and cache[key].get("probe_v") != 1:  # bitrate / frame rate (quality tiers)
            from .footage import probe
            try:
                pr = probe(p)
                cache[key].update(kbps=pr.get("kbps"), fps=pr.get("fps"))
            except Exception:  # noqa: BLE001
                pass
            cache[key]["probe_v"] = 1
        if it["kind"] == "clip" and cache[key].get("text_v") != TEXT_MASKS_V:  # burned-in text the reel blurs
            try:
                cache[key]["masks"] = text_masks(p)
            except Exception:  # noqa: BLE001 - an enhancement, never a blocker
                cache[key]["masks"] = []
            cache[key]["text_v"] = cache[key]["masks_v"] = TEXT_MASKS_V
        it.update({k: cache[key][k] for k in keys if cache[key].get(k) is not None})
        it["blocked"] = _blocked(it)
    write_json(cache_p, cache)


def _blocked(it: dict) -> bool:
    """Stock-site previews are watermarked by design; such items stay in the index (ids are stable) but may
    not be used."""
    from .util import domain
    s = load_settings()
    doms = [d.lower() for d in s.get("media.blocked_domains", []) or []]
    hay = f"{it.get('credit', '')} {domain(it.get('source_url', ''))}".lower()
    return any(d in hay or d.split(".")[0] in hay.split() for d in doms)


def assess(story: Story) -> tuple[list[str], list[str]]:
    """(problems, asks) for the supervisor; empty problems = good enough. Asks for what is missing: enough
    distinct usable items, a video clip, a shot of each central person and (once the checker has labelled the
    items) something that shows the event itself."""
    from .footage import beat_of
    s = load_settings()
    items = media_index(story)
    d = read_json(story.p("dossier.json"), {}) or {}
    problems, asks = [], []
    f = media_folder(story)
    if not f:
        return ["No media folder exists: `nm start` was never run."], ["Start the story and collect media."]
    # every kept item counts (non-official rights are flagged at QC), except blocked ones, duplicates and items
    # another reel of this run already shows
    usable = [x for x in items if not x.get("blocked")]
    fresh = [x for x in usable if not x.get("run_reuse")]
    markets = beat_of(story) in (s.get("media.generic_beats") or ["markets"])
    target = int(s.get("media.target_units", 15))
    # generic b-roll / illustrative stock is the easiest to find; it may fill only part of the target, so the
    # reel still gets material of the story itself (people, places, the event, video)
    generic = [x for x in fresh if x.get("generic") or (x.get("check") or {}).get("relevance") == "generic"]
    cap = int(target * float(s.get("media.max_generic_share_markets" if markets else "media.max_generic_share",
                                    0.67 if markets else 0.5)))
    g_units = shot_units(generic)
    units = shot_units([x for x in fresh if x not in generic]) + min(g_units, cap)
    short = units < target
    if short:
        problems.append(f"The kept media gives {units} different shots (each photo 1, each clip 1 per camera "
                        f"scene{f'; generic b-roll counts at most {cap}' if g_units > cap else ''}); the reel needs "
                        f"about {target} so that no picture is shown twice.")
        if g_units > cap:
            asks.append("Enough generic/illustrative b-roll already: add material of THIS story - its people, "
                        "places, documents, the event and video of it - rather than more stock pictures.")
        asks.append("Add more DIFFERENT material: other scenes of your best videos (`nr clip` cuts of different "
                    "camera shots - check `nr storyboard`), other videos of the event, photos of each person and "
                    "place involved (`nr commons` for portraits and places), and the before/after or reaction. "
                    "Another stretch of the same continuous shot does not count. Time is not a constraint.")
    rejected = [f"{x['id']} ({x['blocked_why']}{': ' + x['check']['note'] if (x.get('check') or {}).get('note') else ''})"
                for x in items if x.get("blocked_why")]
    if rejected and short:
        asks.append("Not usable: " + "; ".join(rejected[:6]) + ". Replace them with different material, or re-clip "
                    "only the clean seconds the notes point to (`nr storyboard <url> --from a --to b --exact`).")
    reused = [f"{x['id']} (in {x['run_reuse']})" for x in usable if x.get("run_reuse")]
    if reused and short:
        asks.append("Already shown by another reel of this run, so they don't count: " + "; ".join(reused[:6]) + ".")
    from .media_quality import tier
    soft = [x for x in fresh if tier(x) in ("low", "poor")]
    if soft and (short or len(soft) / len(fresh) > float(s.get("media.quality.max_low_share", 0.5))):
        if not short:
            problems.append(f"{len(soft)} of {len(fresh)} usable items are low resolution (soft once enlarged to "
                            "the 9:16 frame).")
        asks.append("Low-resolution items count less (half a shot; a thumbnail a quarter): " + "; ".join(
            f"{x['id']} {(x.get('quality') or {}).get('why') or 'blurry (checker)'}" for x in soft[:6]) +
            ". Find sharper versions or other material: "
            "the wire/official original (the organiser's or ministry's gallery, Reuters/AP/PTI pages), the same photo "
            "on another outlet's page, Wikimedia's full-size file; photos at least 1080 px on the short side; video "
            "at 1080p or more (`nr video-info` shows the resolution) cut with `nr clip`.")
    need_clips = int(s.get("media.min_clips_generic", 1) if markets else s.get("media.min_clips", 3))
    n_clips = sum(x["kind"] == "clip" for x in fresh)
    if n_clips < need_clips:
        problems.append(f"{n_clips} usable video clip(s); the reel needs at least {need_clips}.")
        if markets:
            asks.append("This is a markets/economy story: find generic but on-topic b-roll video (dealing room, "
                        "ticker board, exchange building, jewellery shop, fuel pump) on wire/news channels with "
                        "`nr yt-search`, preview it with `nr storyboard`, and `nr clip` 6-10 s with --generic.")
        else:
            asks.append("Find footage of the event: the organisations' official pages and side channels "
                        "(`nr yt-channels`), videos embedded in the articles (`nr page-media <url>`: X posts, "
                        "YouTube), and allow-listed news/organiser channels (`nr yt-search \"<event>\"`, also "
                        "with --channel). Check `days_after_event`, look at `nr storyboard`, then `nr clip` 6-12 s "
                        "of the key moments. If no footage of this event exists, say so in the finish summary.")
    hay = " ".join(f"{x.get('shot', '')} {x.get('why', '')} {x.get('title', '')}" for x in usable).lower()
    for p in ((d.get("entities") or {}).get("people") or [])[:2]:
        last = p.split()[-1].lower()
        if len(last) > 2 and not re.search(rf"\b{re.escape(last)}\b", hay):
            problems.append(f"Nothing shows {p}.")
            asks.append(f"Add a photo or clip of {p} (at this event if possible, else a recent portrait), "
                        "identified by its caption or page, and name them in --shot.")
    labelled = [x for x in usable if x.get("check")]
    static = [x for x in labelled if (x["check"] or {}).get("category") in ("building", "logo")]
    if len(labelled) >= 4 and len(static) / len(labelled) > float(s.get("media.max_static_share", 0.5)):
        problems.append(f"{len(static)} of {len(labelled)} usable items are buildings or logos.")
        asks.append("Replace some buildings/logos with people and activity: " + (
            "traders at screens, a dealing room, ticker boards, shoppers, a fuel pump, the product in hand"
            if markets else "the people involved, the event itself, the product or place in use") + ".")
    if not markets and labelled and not any((x["check"] or {}).get("relevance") == "exact" for x in labelled):
        problems.append("Nothing shows the event itself (the checker rated no item an exact match).")
        asks.append("Find the moment itself: " + (d.get("what_happened") or d.get("headline") or "")[:220])
    from . import gates
    from .footage import event_date
    if len(labelled) >= 3 and not any(gates.hook_fit(x, event_date(story), markets) for x in usable):
        problems.append("No item can open the reel: every usable one is a logo, building, chart/screen, dark frame, "
                        "generic b-roll or footage uploaded before the event.")
        asks.append("Add one strong opening picture: " + (
            "people in the market (traders at screens, shoppers, a busy jewellery counter)" if markets else
            "the main person or the moment itself, a clip if possible") + ".")
    covered = " ".join(x["shot"].lower() for x in usable)
    missing = [sh for sh in d.get("shot_ideas", []) if not _overlap(sh, covered)]
    if missing and short:
        asks.append("Shots still uncovered: " + "; ".join(missing[:4]) + ". Try different, more visual queries.")
    if not (f / "manifest.json").exists():
        problems.append("`nm finish` was not called (run it with a summary).")
    return problems, asks


def _overlap(shot: str, covered: str) -> bool:
    terms = [t for t in re.findall(r"[a-z0-9]+", shot.lower()) if len(t) > 3]
    return bool(terms) and sum(t in covered for t in terms) >= max(1, len(terms) // 2)


def _channels_text(beat: str) -> str:
    from .footage import beat_channels
    rows = []
    for c in beat_channels(beat):
        h = f" ({c['handle']})" if c.get("handle") else ""
        note = f" - {c['note']}" if c.get("note") else ""
        rows.append(f"  - {c['name']}{h}: {c.get('origin', 'news')}{note}")
    return "\n".join(rows) or "  (none listed)"


def _blocked_text() -> str:
    s = load_settings()
    return str(s.get("sources.blocked_summary") or "re-uploads, AI-avatar channels, studio packages")


def _run_used_text(story: Story) -> str:
    """What other reels of this run already show, so the agent looks for different material."""
    rows = []
    for d in sorted(story.run_dir.glob("stories/*")):
        if d == story.dir or not d.is_dir():
            continue
        for m in read_json(d / "media_index.json", []) or []:
            if not m.get("blocked"):
                rows.append(f"  - {m.get('shot', '')[:60]} ({m.get('credit', '')}) {m.get('source_url', '')[:90]}")
    if not rows:
        return ""
    return ("OTHER REELS IN THIS RUN ALREADY SHOW these (do not use the same photos or clip seconds again; other "
            "moments of the same video are fine):\n" + "\n".join(rows[:30]))


def brief(story: Story) -> str:
    from .footage import beat_of, event_date
    s = load_settings()
    d = read_json(story.p("dossier.json"), {}) or {}
    from .articles import sources as list_sources
    good = {x["id"]: x for x in list_sources(story) if x["status"] == "ok"}
    order = {"official": 0, "primary": 0, "wire": 1, "outlet": 2}
    ranked = sorted(d.get("sources", []), key=lambda x: order.get(x.get("role"), 3))
    urls = [good[x["id"]]["url"] for x in ranked if x["id"] in good][:6]
    ent = d.get("entities", {}) or {}
    beat = beat_of(story)
    ev = event_date(story)
    return MEDIA_PROMPT.format(
        beat=beat, channels=_channels_text(beat), blocked=_blocked_text(),
        beat_note=MARKETS_NOTE if beat in (s.get("media.generic_beats") or ["markets"]) else "",
        target_units=int(s.get("media.target_units", 15)),
        min_clips=int(s.get("media.min_clips_generic", 1) if beat in (s.get("media.generic_beats") or ["markets"])
                      else s.get("media.min_clips", 3)),
        run_used=_run_used_text(story), event_date=ev.isoformat() if ev else "unknown",
        headline=d.get("headline", story.spec.get("title", "")), summary=d.get("summary", ""),
        people=", ".join(ent.get("people", [])[:3]) or "-",
        orgs=", ".join((ent.get("organisations", []) + ent.get("products", []) + ent.get("places", []))[:6]) or "-",
        official_sites=", ".join(d.get("official_sites", [])) or "(none found)",
        official_urls="\n".join(d.get("official_urls", [])) or "(none found)",
        urls="\n".join(f"- {u}" for u in urls), shots="\n".join(f"- {x}" for x in d.get("shot_ideas", [])) or "-",
        title=d.get("headline", story.spec.get("title", ""))[:70].replace('"', "'"))


def run_media(story: Story, log) -> dict:
    """The media stage, holding one of the machine-wide media places (`concurrency.media_machine`) so parallel
    runs don't starve each other's agents into their time limits."""
    from .footage import state_dir
    from .util import slot_lock
    n = int(load_settings().get("concurrency.media_machine", 4) or 4)
    with slot_lock(state_dir(), "media", n, log=log):
        return _run_media(story, log)


def _run_media(story: Story, log) -> dict:
    """Run the media agent, supervise it (follow-ups for missing material), then let the checker agent label
    every item (wrong/stale/other-event items are blocked) and send one more follow-up if that left gaps."""
    from . import media_check
    s = load_settings()
    nma = s.path("news_media_agent")
    root = media_root(story)
    root.mkdir(parents=True, exist_ok=True)
    profile = story.p("_chrome_profile")
    env = {"NEWSMEDIA_OUT": root, "NEWSMEDIA_PROFILE": profile, "NEWS_MEDIA_AGENT": nma,
           "NEWSMEDIA_PYTHON": s.get("paths.media_python", "python"), "NEWSREELS_STORY": story.dir}
    allow = ["shell(nm:*)", "shell(nr:*)"]
    timeout = float(s.get("agents.timeout_min.media", 45))
    logf = story.p("logs", "media.log")
    session = story.stage("media").get("session")
    if session and media_folder(story):
        res = run_agent(FOLLOWUP_PROMPT.format(problems="The previous run was interrupted.",
                                               asks="Continue where you stopped."),
                        cwd=nma, log=logf, allow=allow, add_dirs=[root], timeout_min=timeout, env=env,
                        resume=session, name="media")
    else:
        res = run_agent(brief(story), cwd=nma, log=logf, allow=allow, add_dirs=[root], timeout_min=timeout,
                        env=env, name="media")
    story.set_stage("media", session=res.session_id)

    def follow_up(problems, asks, n):
        log(f"media supervisor round {n}: {' '.join(problems)}")
        return run_agent(FOLLOWUP_PROMPT.format(problems="\n".join(f"- {p}" for p in problems),
                                                asks=" ".join(asks) or "Fill the gaps you can."),
                         cwd=nma, log=logf, allow=allow, add_dirs=[root], timeout_min=timeout / 2, env=env,
                         resume=res.session_id, name=f"media-followup-{n}")

    def upgrade_and_assess():
        """Bigger renditions of small photos first (news-media-agent keeps page-sized copies), then the supervisor's
        assessment."""
        from .media_quality import upgrade_story_photos
        try:
            upgrade_story_photos(story, log)
        except Exception as e:  # noqa: BLE001 - an enhancement; the media stays as collected
            log(f"photo upgrade failed: {type(e).__name__}: {e}")
        return assess(story)

    rounds, max_rounds = 0, int(s.get("media.max_followups", 2))
    problems, asks = upgrade_and_assess()
    while problems and rounds < max_rounds:
        rounds += 1
        res = follow_up(problems, asks, rounds)
        new, asks = upgrade_and_assess()
        stuck, problems = new == problems, new
        if stuck:  # the agent could not fix these; asking again wastes a round
            break
    check = {}
    if s.get("media.check", True) and media_folder(story):
        try:
            check = media_check.run_check(story, log)
            problems, asks = assess(story)
            if problems and check.get("blocked_by_check") and rounds <= max_rounds:
                rounds += 1
                res = follow_up(problems, asks, rounds)
                upgrade_and_assess()
                check = media_check.run_check(story, log)
                problems, asks = assess(story)
        except Exception as e:  # noqa: BLE001 - labels are an enhancement; the reel can still be made
            log(f"media check failed: {type(e).__name__}: {e}")
    shutil.rmtree(profile, ignore_errors=True)
    items = media_index(story)
    usable = [x for x in items if not x.get("blocked")]
    return {"items": len(items), "usable": len(usable), "units": shot_units([x for x in usable if not x.get("run_reuse")]),
            "clips": sum(x["kind"] == "clip" for x in items),
            "usable_clips": sum(x["kind"] == "clip" for x in usable),
            "extra": sum(x["id"].startswith("x") for x in items), "followups": rounds, "check": check,
            "open_problems": problems}