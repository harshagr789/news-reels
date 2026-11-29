"""`nr` - the tools research/script agents may run. Every command prints JSON.

  nr search "<query>" [--since 2d] [--n 25] [--engine gdelt,feeds,bing]
  nr fetch <url> [<url> ...]          download full articles into this story
  nr sources                           fetched articles: id, status, outlet, words
  nr read <id> [--from 0] [--chars 12000]
  nr check-stories                     (scout) validate _scout/stories.json
  nr check-dossier                     (researcher) validate dossier.json
  nr dossier                           (scriptwriter) facts and sources to write from
  nr media                             (scriptwriter) photos and clips available, with ids
  nr check-script                      (scriptwriter) validate script.json
  nr narration                         (director) the voiced script with word timings
  nr check-video                       (director) validate video.json
  nr geocode "<place, region, country>"  (director) where a map place query lands (OpenStreetMap)
  nr check-delivery                    (voice director) validate audio/delivery.draft.json

Media agent (footage beyond the subject's own channel; files go to media/extra/, ids x01 ...):
  nr yt-search "<query>" [--channel @handle] [--sort date|relevance] [--n 12] [--details 3]
  nr yt-channels "<name>"              every channel with that name (organiser, league, country brand)
  nr video-info <url>                  upload time, length, resolution, vertical?, chapters (YouTube, X, sites)
  nr storyboard <url> [--from 0] [--to 240] [--n 20] [--exact]   contact sheet without downloading the video
  nr clip <url> --start 95 --len 10 --shot "..." --why "..." [--origin ...] [--official] [--generic] [--credit ...]
  nr page-media <url>                  videos (YouTube, X, mp4) and photos with credits on a page
  nr add-photo <image url> --page <url> --shot "..." --why "..." [--credit PTI] [--origin ...] [--generic]
  nr commons "<person, place or thing>" [--n 12]   free-licence full-size photos on Wikimedia Commons + a sheet
  nr extra | nr extra-drop <id> --why "..."
  nr upgrade-photos                    swap small photos for verified bigger renditions (same picture)
Media checker:
  nr media-sheets [--unchecked]        one contact sheet per item + the story's essentials
  nr media-label <id> --relevance exact|related|generic|wrong --category <c> [--problems a,b] [--text yes|no|none]
                 --note "..."
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

from . import articles, search
from .config import load_settings
from .media import media_index
from .state import Story, run_from_env_or_cwd, story_from_env_or_cwd
from .util import emit, read_json, utf8_console, write_json
from .validate import check_dossier, check_script, check_stories


def _run_dir() -> Path:
    if os.environ.get("NEWSREELS_STORY"):
        return Story(Path(os.environ["NEWSREELS_STORY"])).run_dir
    return run_from_env_or_cwd()


def cmd_search(a):
    engines = tuple(x.strip() for x in a.engine.split(",") if x.strip()) if a.engine else None
    profile = None
    if os.environ.get("NEWSREELS_STORY"):
        profile = Path(os.environ["NEWSREELS_STORY"]) / "_chrome_profile_search"
    res = search.search(_run_dir(), a.query, a.since, a.n, engines, profile)
    emit(res)


def cmd_fetch(a):
    st = story_from_env_or_cwd()
    rows = articles.fetch(st, a.urls, browser=not a.no_browser)
    ok = sum(r["status"] == "ok" for r in rows)
    emit({"fetched": rows, "ok": ok, "hint": "read ok articles with `nr read <id>`; replace failed/thin ones "
          "with another outlet's article on the same story"})


def cmd_sources(a):
    emit(articles.sources(story_from_env_or_cwd()))


def cmd_read(a):
    emit(articles.read(story_from_env_or_cwd(), a.id, a.start, a.chars))


def cmd_check_stories(a):
    s = load_settings()
    need = int(os.environ.get("NEWSREELS_NEED", s.get("stories", 3)))
    errs, warns, _ = check_stories(_run_dir(), need)
    emit({"ok": not errs, "errors": errs, "warnings": warns})
    sys.exit(0 if not errs else 1)


def cmd_check_dossier(a):
    st = story_from_env_or_cwd()
    errs, warns, d = check_dossier(st)
    if not errs and d is not None:
        write_json(st.p("dossier.json"), d)
    emit({"ok": not errs, "errors": errs, "warnings": warns,
          "facts": {k: sum(f.get("status") == k for f in (d or {}).get("facts", []))
                    for k in ("confirmed", "single", "disputed")}})
    sys.exit(0 if not errs else 1)


def cmd_dossier(a):
    from .brief import brief
    st = story_from_env_or_cwd()
    d = read_json(st.p("dossier.json"), {}) or {}
    out = {k: d.get(k) for k in ("headline", "summary", "what_happened", "why_it_matters", "whats_next", "facts",
                                 "quotes", "timeline", "sources", "notes", "event_date", "india_angle", "best_detail",
                                 "balance_fact", "explainers", "sensitivity") if d.get(k)}
    out["brief"] = brief(st)
    emit(out)


def cmd_media(a):
    from . import gates
    from .footage import event_date
    st = story_from_env_or_cwd()
    items = media_index(st)
    ev = event_date(st)
    out = []
    for m in items:
        if m.get("blocked"):
            continue  # watermarked stock, wrong/stale footage and duplicates are never offered
        row = {k: m.get(k) for k in ("id", "kind", "shot", "why", "credit", "rights", "duration") if m.get(k) is not None}
        row["faces"] = len(m.get("faces") or [])
        if m.get("graphic"):
            row["graphic"] = True  # screenshot / chart / web page: never the hook's first shot
        chk = m.get("check") or {}
        if chk:
            row["shows"] = f"{chk.get('relevance')} {chk.get('category')}"  # e.g. "exact action", "generic place"
        if m.get("generic") or chk.get("relevance") == "generic":
            row["generic"] = True  # on-topic b-roll, not the event: never say or imply it shows the event
        if gates.is_stale(m, ev):
            row["before_event"] = True  # uploaded before the event: file footage, never the event itself
        if gates.is_dark(m):
            row["dark"] = True  # nothing in the frame is lit: never the opening shot
        if m.get("run_reuse"):
            row["in_other_reel"] = m["run_reuse"]  # another reel of this run shows it: use only if nothing else fits
        q = m.get("quality") or {}
        if q.get("tier") in ("low", "poor"):
            row["low_res"] = q.get("why") or q.get("size")  # soft full-screen: not for the hook if sharper fits
        if m.get("kind") == "clip":
            from .media import clip_scenes
            row["scenes"] = [[a, b] for a, b in clip_scenes(m)]  # camera scenes (seconds); one shot each
        if m.get("masks"):
            row["text_blurred"] = True  # the source's own subtitles/graphics are blurred in the reel automatically
        if m.get("file_only"):
            row["file_footage"] = True  # archive footage: context lines, never the hook (tagged "File" on screen)
        out.append(row)
    from .media import shot_units
    fresh = [m for m in items if not m.get("blocked") and not m.get("run_reuse")]
    emit({"media": out, "shot_units": shot_units(fresh),
          "note": "use these ids in script.json 'media' (a list of 1-3 per segment, in order); 'card' = text "
                  "card. Every photo should appear in ONE segment only; a clip may come back in another segment "
                  "only for a camera scene not shown yet (`scenes`: one shot each; more seconds of the same scene "
                  "read as the same video), so the reel never shows the same picture twice; `shot_units` = how "
                  "many different shots this media can fill - when it is fewer than the reel's ~12 shots, cover "
                  "a stretch with a map, a stat or a text card instead of repeating an item. "
                  "text_blurred = the item's burned-in subtitles/graphics are blurred automatically (usable). "
                  "file_footage = archive footage: context lines only, never the hook. "
                  "Reuse an item only when nothing unused fits. Items with graphic=true are screenshots/charts: "
                  "not for the hook. `shows` = how well it "
                  "matches the story (exact = the event itself) and what it is; prefer exact items for the hook "
                  "and generic=true items only as background for context lines. before_event / dark items never "
                  "open the reel. low_res items look soft full-screen: prefer sharper items for the hook and for "
                  "long moments, and use them only where nothing sharper fits."})


# ------------------------------------------------------------------ media agent: footage tools
def _story():
    return story_from_env_or_cwd()


def cmd_yt_search(a):
    from . import footage
    emit(footage.youtube_search(_story(), a.query, a.channel, a.sort, a.n, a.details))


def cmd_yt_channels(a):
    from . import footage
    emit({"channels": footage.find_channels(a.name),
          "note": "use a channel with `nr yt-search \"<query>\" --channel <handle>`; 'unlisted' channels only when "
                  "they are the organiser/brand/person's own"})


def cmd_video_info(a):
    from . import footage
    st = _story()
    emit(footage.with_event_age(st, footage.video_info(st, a.url)))


def cmd_storyboard(a):
    from . import footage
    res = footage.storyboard(_story(), a.url, a.start, a.end, a.n, exact=a.exact)
    res["next"] = ("Look at the sheet. Check the scorebug/captions/names match THIS event, then `nr clip <url> "
                   "--start <s> --len 6-12` on the seconds that show the subject (or skip the video).")
    emit(res)


def cmd_clip(a):
    from . import footage
    it = footage.cut_clip(_story(), a.url, a.start, a.len, a.shot, a.why, origin=a.origin, official=a.official,
                          credit=a.credit, generic=a.generic)
    emit({"added": it["id"], "path": it["path"], "duration": it["duration"],
          "size": f"{it['width']}x{it['height']}", "credit": it["credit"], "origin": it["origin"],
          "days_after_event": it.get("days_after_event"),
          **({"low_res": it["low_res"] + ". It counts as half a shot: look for a sharper source of this moment"}
             if it.get("low_res") else {})})


def cmd_page_media(a):
    from . import footage
    res = footage.page_media(_story(), a.url)
    res["next"] = ("videos: `nr video-info`/`nr storyboard` then `nr clip`; photos: `nr add-photo <url> --page "
                   f"{a.url} --shot ... --why ...` (never a photo whose caption says FILE/REPRESENTATIVE for the event)")
    emit(res)


def cmd_add_photo(a):
    from . import footage
    from .media_quality import item_quality
    st = _story()
    it = footage.add_photo(st, a.url, a.shot, a.why, page=a.page or "", credit=a.credit, origin=a.origin,
                           official=a.official, generic=a.generic)
    q = item_quality(it)
    emit({"added": it["id"], "file_to_look_at": str(st.p(it["path"])), "size": f"{it['width']}x{it['height']}",
          "credit": it["credit"], "origin": it["origin"],
          **({"upgraded_from": it["upgraded_from"]} if it.get("upgraded_from") else {}),
          **({"low_res": q["why"] + ". It counts as half a shot: look for a bigger copy (the original, another "
                                    "outlet's page)"} if q.get("tier") in ("low", "poor") else {}),
          "note": "look at it; if it is wrong, watermarked or a collage: `nr extra-drop <id> --why ...`"})


def cmd_commons(a):
    from . import footage
    try:
        st = _story()
    except (Exception, SystemExit):  # noqa: BLE001 - also usable outside a story (no contact sheet then)
        st = None
    emit(footage.commons_search(st, a.query, n=a.n))


def cmd_upgrade_photos(a):
    from .media_quality import upgrade_story_photos
    emit(upgrade_story_photos(_story(), log=lambda m: print(m, file=sys.stderr)))


def cmd_extra(a):
    from . import footage
    emit({"extra": [{k: x.get(k) for k in ("id", "kind", "shot", "credit", "origin", "duration", "published",
                                           "days_after_event", "removed")}
                    for x in footage.load_extra(_story()).get("items", [])]})


def cmd_extra_drop(a):
    from . import footage
    emit(footage.drop_extra(_story(), a.id, a.why))


# ------------------------------------------------------------------ media checker
def cmd_media_sheets(a):
    from . import media_check
    emit(media_check.sheets(_story(), only_unchecked=a.unchecked))


def cmd_media_label(a):
    from . import media_check
    st = _story()
    it = next((m for m in media_index(st) if m["id"] == a.id), None)
    if not it:
        raise SystemExit(f"unknown media id {a.id}")
    probs = [p.strip() for p in (a.problems or "").split(",") if p.strip()]
    lab = media_check.set_label(st, it, a.relevance, a.category, probs, a.text, a.note or "")
    emit({"id": a.id, "label": lab, "blocked": bool(media_check.verdict(lab)), "why": media_check.verdict(lab)})


def cmd_check_script(a):
    st = story_from_env_or_cwd()
    items = read_json(st.p("media_index.json"), None) or media_index(st)
    errs, warns, _ = check_script(st, {m["id"]: m for m in items})
    emit({"ok": not errs, "errors": errs, "warnings": warns})
    sys.exit(0 if not errs else 1)


def cmd_narration(a):
    from .video import narration
    emit(narration(story_from_env_or_cwd()))


def cmd_check_video(a):
    from .video import check_video
    st = story_from_env_or_cwd()
    items = read_json(st.p("media_index.json"), None) or media_index(st)
    errs, warns, _ = check_video(st, {m["id"]: m for m in items})
    emit({"ok": not errs, "errors": errs, "warnings": warns})
    sys.exit(0 if not errs else 1)


def cmd_geocode(a):
    from .maps import geocode
    try:
        st = story_from_env_or_cwd()
        where = st.dir
    except (Exception, SystemExit):  # noqa: BLE001 - also usable outside a story
        where = None
    hit = geocode(a.query, where)
    emit({"query": a.query, "found": bool(hit), **({"lng": hit["lnglat"][0], "lat": hit["lnglat"][1],
                                                     "name": hit["name"]} if hit else {})})
    sys.exit(0 if hit else 1)


def cmd_check_delivery(a):
    from .delivery import DRAFT, read_draft
    st = story_from_env_or_cwd()
    _, errs = read_draft(st)
    emit({"ok": not errs, "file": DRAFT, "errors": errs})
    sys.exit(0 if not errs else 1)


def _clean_arg(a: str) -> str:
    """Drop terminal hyperlink (OSC 8) remnants that an agent may copy along with a URL:
    `8;id=md-x;https://...` or ESC]8;;...ESC\\ -> the plain text."""
    a = re.sub(r"\x1b\]8;[^;]*;[^\x1b\x07]*(?:\x1b\\|\x07)", "", a)
    return re.sub(r"^8;(?:id=[^;]*)?;(?=https?://)", "", a)


def main(argv=None):
    utf8_console()
    argv = [_clean_arg(a) for a in (sys.argv[1:] if argv is None else argv)]
    ap = argparse.ArgumentParser(prog="nr", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("search")
    p.add_argument("query")
    p.add_argument("--since")
    p.add_argument("--n", type=int)
    p.add_argument("--engine", help="comma list of bing,gdelt,feeds (default: settings search.engines)")
    p.set_defaults(fn=cmd_search)
    p = sp.add_parser("fetch")
    p.add_argument("urls", nargs="+")
    p.add_argument("--no-browser", action="store_true")
    p.set_defaults(fn=cmd_fetch)
    sp.add_parser("sources").set_defaults(fn=cmd_sources)
    p = sp.add_parser("read")
    p.add_argument("id")
    p.add_argument("--from", dest="start", type=int, default=0)
    p.add_argument("--chars", type=int, default=12000)
    p.set_defaults(fn=cmd_read)
    sp.add_parser("check-stories").set_defaults(fn=cmd_check_stories)
    sp.add_parser("check-dossier").set_defaults(fn=cmd_check_dossier)
    sp.add_parser("dossier").set_defaults(fn=cmd_dossier)
    sp.add_parser("media").set_defaults(fn=cmd_media)
    sp.add_parser("check-script").set_defaults(fn=cmd_check_script)
    sp.add_parser("narration").set_defaults(fn=cmd_narration)
    sp.add_parser("check-video").set_defaults(fn=cmd_check_video)
    p = sp.add_parser("geocode")
    p.add_argument("query")
    p.set_defaults(fn=cmd_geocode)
    sp.add_parser("check-delivery").set_defaults(fn=cmd_check_delivery)
    p = sp.add_parser("yt-search")
    p.add_argument("query")
    p.add_argument("--channel")
    p.add_argument("--sort", choices=["date", "relevance"], default="date")
    p.add_argument("--n", type=int, default=12)
    p.add_argument("--details", type=int, default=3, help="look up resolution/exact upload time of the top N")
    p.set_defaults(fn=cmd_yt_search)
    p = sp.add_parser("yt-channels")
    p.add_argument("name")
    p.set_defaults(fn=cmd_yt_channels)
    p = sp.add_parser("video-info")
    p.add_argument("url")
    p.set_defaults(fn=cmd_video_info)
    p = sp.add_parser("storyboard")
    p.add_argument("url")
    p.add_argument("--from", dest="start", type=float, default=0)
    p.add_argument("--to", dest="end", type=float)
    p.add_argument("--n", type=int, default=20)
    p.add_argument("--exact", action="store_true", help="real frames of a short window (downloads it at 360p)")
    p.set_defaults(fn=cmd_storyboard)
    p = sp.add_parser("clip")
    p.add_argument("url")
    p.add_argument("--start", type=float, required=True)
    p.add_argument("--len", type=float, default=10)
    p.add_argument("--shot", required=True)
    p.add_argument("--why", required=True)
    p.add_argument("--origin", choices=["official", "wire", "news", "social", "creator", "fan", "web", "commons"])
    p.add_argument("--official", action="store_true", help="the subject's or organiser's own channel/page")
    p.add_argument("--generic", action="store_true", help="on-topic b-roll, not the event itself")
    p.add_argument("--credit")
    p.set_defaults(fn=cmd_clip)
    p = sp.add_parser("page-media")
    p.add_argument("url")
    p.set_defaults(fn=cmd_page_media)
    p = sp.add_parser("add-photo")
    p.add_argument("url")
    p.add_argument("--page")
    p.add_argument("--shot", required=True)
    p.add_argument("--why", required=True)
    p.add_argument("--credit")
    p.add_argument("--origin", choices=["official", "wire", "news", "social", "creator", "fan", "web", "commons"])
    p.add_argument("--official", action="store_true")
    p.add_argument("--generic", action="store_true")
    p.set_defaults(fn=cmd_add_photo)
    sp.add_parser("extra").set_defaults(fn=cmd_extra)
    sp.add_parser("upgrade-photos").set_defaults(fn=cmd_upgrade_photos)
    p = sp.add_parser("commons")
    p.add_argument("query")
    p.add_argument("--n", type=int, default=12)
    p.set_defaults(fn=cmd_commons)
    p = sp.add_parser("extra-drop")
    p.add_argument("id")
    p.add_argument("--why", required=True)
    p.set_defaults(fn=cmd_extra_drop)
    p = sp.add_parser("media-sheets")
    p.add_argument("--unchecked", action="store_true")
    p.set_defaults(fn=cmd_media_sheets)
    p = sp.add_parser("media-label")
    p.add_argument("id")
    p.add_argument("--relevance", required=True)
    p.add_argument("--category", required=True)
    p.add_argument("--problems", default="")
    p.add_argument("--text", default="none")
    p.add_argument("--note", default="")
    p.set_defaults(fn=cmd_media_label)
    a = ap.parse_args(argv)
    try:
        a.fn(a)
    except SystemExit:
        raise
    except Exception as e:  # noqa: BLE001
        emit({"error": f"{type(e).__name__}: {e}"})
        sys.exit(1)


if __name__ == "__main__":
    main()
