"""yt-dlp jobs for clip reels, run with news-media-agent's interpreter (paths.media_python) so its yt-dlp
setup (JavaScript runtime, solver, cookie retry) is reused. Prints one JSON object on stdout.

  python ytdl_helper.py <news-media-agent dir> info <url>
  python ytdl_helper.py <dir> subs <url> <out.json3> [<lang>]   captions in the spoken language (default en)
  python ytdl_helper.py <dir> cut <url> <start> <end> <dest dir> <stem> [<max height>]   (default 2160)
  python ytdl_helper.py <dir> audio <url> <dest stem>
  python ytdl_helper.py <dir> video <url> <dest stem> [<max height>]   whole video (fallback when a range cut fails)
  python ytdl_helper.py <dir> latest <channel url> <n> [videos|shorts]
  python ytdl_helper.py <dir> cookies <out.txt> <profile dir>   YouTube visitor cookies from headless Edge

When the NEWSREELS_YT_COOKIES file exists, every job sends those cookies (YouTube's "confirm you're not a bot"
check blocks cookie-less requests from a flagged IP).
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path


def _cookies(out, profile):
    """Open a YouTube page in headless Edge (own profile, not signed in) and save its cookies for yt-dlp."""
    from playwright.sync_api import sync_playwright
    Path(profile).mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(str(profile), channel="msedge", headless=True,
                                                   args=["--disable-blink-features=AutomationControlled"])
        try:
            page = ctx.new_page()
            page.goto("https://www.youtube.com/", wait_until="domcontentloaded", timeout=60000)
            time.sleep(5)
            lines = ["# Netscape HTTP Cookie File"]
            for c in ctx.cookies():
                dom = c.get("domain", "")
                if dom.endswith("youtube.com") or dom.endswith("google.com"):
                    lines.append("\t".join([dom, "TRUE" if dom.startswith(".") else "FALSE", c.get("path", "/"),
                                            "TRUE" if c.get("secure") else "FALSE",
                                            str(max(int(c.get("expires") or 0), 0)), c["name"], c["value"]]))
        finally:
            ctx.close()
    Path(out).write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {"cookies": str(out), "count": len(lines) - 1}


def _use_cookies(sources, path):
    """Send the cookie file with every request, including the cookie-less first tries in news-media-agent."""
    sources.COOKIEFILE = path
    plain = sources._ydl
    sources._ydl = lambda opts, cookies=True: plain(opts, cookies=True)


def spoken_lang(i: dict) -> str | None:
    """The language spoken in the video: the audio track YouTube marks as the original (videos with auto-dubbed
    tracks report a dub's language in `language`, e.g. "ar" for an English interview), else YouTube's own
    `language` field, else the language of its original automatic-caption track ("hi-orig")."""
    orig_audio = [f for f in i.get("formats") or [] if f.get("language") and f.get("acodec") not in (None, "none")
                  and ((f.get("language_preference") or -1) >= 10 or "original" in str(f.get("format_note") or ""))]
    lang = (orig_audio[0]["language"] if orig_audio else i.get("language") or "").split("-")[0].lower()
    if not lang:
        orig = [k[:-5] for k in (i.get("automatic_captions") or {}) if k.endswith("-orig")]
        lang = orig[0].split("-")[0].lower() if len(orig) == 1 else ""
    return lang or None


def available_height(formats: list[dict], cap: int = 2160) -> int | None:
    """The tallest real video track (not a storyboard) up to `cap` - what a download at that cap gets. For a
    vertical video the short side counts (a 1080x1920 Short is "1080p")."""
    best = None
    for f in formats or []:
        if f.get("vcodec") in (None, "none") or str(f.get("format_id", "")).startswith("sb") or f.get("ext") == "mhtml":
            continue
        w, h = f.get("width") or 0, f.get("height") or 0
        side = min(w, h) if w and h else h
        if side and side <= cap and (best is None or side > best):
            best = side
    return best


def video_format(max_height: int = 2160) -> str:
    """yt-dlp format: the best video up to `max_height` (2160p when the source has it, whatever the codec - VP9 and
    AV1 are re-encoded later anyway) with the best audio."""
    h = int(max_height)
    return f"bv*[height<={h}]+ba/b[height<={h}]/bv*+ba/b"


# ffmpeg output options for section downloads: yt-dlp re-encodes the cut (force_keyframes_at_cuts) with ffmpeg's
# defaults (libx264 CRF 23, or 10-bit when the source is) unless told otherwise
CUT_ENCODE = ["-c:v", "libx264", "-preset", "medium", "-crf", "17", "-pix_fmt", "yuv420p",
              "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart"]


def storyboard(formats: list[dict], sheets: int = 3) -> dict | None:
    """YouTube's storyboard (grids of small preview frames over the whole video): up to `sheets` evenly spread sheet
    URLs of the largest storyboard, for a cheap look at the video's format before choosing it."""
    sbs = [f for f in formats or [] if str(f.get("format_id", "")).startswith("sb") and f.get("fragments")]
    if not sbs:
        return None
    sb = max(sbs, key=lambda f: (f.get("width") or 0) * (f.get("height") or 0))
    frags = [x.get("url") for x in sb["fragments"] if x.get("url")]
    if not frags:
        return None
    pick = sorted({min(len(frags) - 1, int(len(frags) * (k + 0.5) / sheets)) for k in range(sheets)})
    return {"urls": [frags[k] for k in pick], "rows": sb.get("rows"), "columns": sb.get("columns"),
            "width": sb.get("width"), "height": sb.get("height")}


def _info(sources, footage, url):
    i = footage.video_info(url)
    return {"id": i.get("id"), "url": i.get("webpage_url") or url, "title": i.get("title"),
            "channel": i.get("channel") or i.get("uploader"), "channel_url": i.get("channel_url"),
            "handle": i.get("uploader_id") if str(i.get("uploader_id") or "").startswith("@") else None,
            "upload_date": sources._date(i.get("upload_date")), "duration": i.get("duration"),
            "width": i.get("width"), "height": i.get("height"), "view_count": i.get("view_count"),
            "max_height": available_height(i.get("formats") or [], 4320), "fps": i.get("fps"),
            "storyboard": storyboard(i.get("formats") or []),
            "license": i.get("license"), "description": (i.get("description") or "")[:2000],
            "chapters": [[c.get("start_time"), c.get("title")] for c in i.get("chapters") or []],
            "language": spoken_lang(i),
            "has_en_subs": any(k.startswith("en") for k in (i.get("subtitles") or {})),
            "has_en_auto": any(k.startswith("en") for k in (i.get("automatic_captions") or {})),
            "sub_langs": sorted({k.split("-")[0] for k in (i.get("subtitles") or {})}),
            "auto_orig": sorted(k[:-5] for k in (i.get("automatic_captions") or {}) if k.endswith("-orig"))}


def sub_lang(subs: dict, auto: dict, lang: str = "en") -> str | None:
    """The one track to download in the spoken language: the uploader's own (en, en-US, en-GB ...) before
    YouTube's automatic captions; never translated tracks (en-ar ...). Fetching several tracks is what triggers
    HTTP 429."""
    import re
    for pool in (subs or {}, auto or {}):
        keys = [k for k in pool if re.fullmatch(rf"{re.escape(lang)}(-[A-Z]{{2}}|-orig)?", k)]
        if keys:
            return sorted(keys, key=lambda k: ("orig" in k, len(k), k))[0]
    return None


def _subs(sources, url, out, lang="en"):
    out = Path(out)
    stem = out.with_suffix("")
    opts = {"skip_download": True, "writesubtitles": True, "writeautomaticsub": True, "subtitlesformat": "json3",
            "socket_timeout": 60,  # the caption file often takes longer than the default 20 s to start
            "outtmpl": str(stem) + ".%(ext)s"}
    with sources._ydl(opts, cookies=False) as ydl:
        info = ydl.extract_info(url, download=False, process=False)
        lang = sub_lang(info.get("subtitles"), info.get("automatic_captions"), lang)
        if not lang:
            return {"subs": None}
        ydl.params["subtitleslangs"] = [lang]
        ydl.process_ie_result(info, download=True)
    hits = sorted(stem.parent.glob(stem.name + ".*.json3"), key=lambda p: ("orig" in p.name, len(p.name)))
    if not hits:
        return {"subs": None}
    hits[0].replace(out)
    for h in hits[1:]:
        h.unlink(missing_ok=True)
    return {"subs": str(out)}


def _audio(sources, url, stem):
    """Audio for transcription. YouTube sometimes refuses audio-only formats (HTTP 403), so fall back to a
    small video file with sound, then to a merged download."""
    last = None
    for fmt in ("bestaudio[ext=m4a]/bestaudio", "18/b[height<=360]/b", sources._format(True, 360)):
        opts = {"format": fmt, "outtmpl": str(stem) + ".%(ext)s", "merge_output_format": "mp4"}
        try:
            with sources._ydl(opts, cookies=False) as ydl:
                ydl.extract_info(url, download=True)
        except Exception as e:  # noqa: BLE001
            last = e
            continue
        hits = [h for h in Path(stem).parent.glob(Path(stem).name + ".*") if h.suffix not in (".part", ".ytdl")]
        if hits:
            return {"audio": str(hits[0])}
    raise RuntimeError(f"no downloadable audio: {str(last).splitlines()[0][:200] if last else 'no file'}")


def _video(sources, url, stem, max_height=2160):
    opts = {"format": video_format(max_height), "outtmpl": str(stem) + ".%(ext)s", "merge_output_format": "mp4"}
    with sources._ydl(opts, cookies=False) as ydl:
        ydl.extract_info(url, download=True)
    hits = [h for h in Path(stem).parent.glob(Path(stem).name + ".*") if h.suffix not in (".part", ".ytdl")]
    return {"file": str(hits[0]) if hits else None}


def _cut(sources, url, start, end, dest, stem, max_height=2160):
    """Only the seconds between start and end, at up to `max_height` (news-media-agent's cut_clips stops at 1080p,
    which made 4K interviews soft once cropped to 9:16). Tries without, then with, the cookie file."""
    from yt_dlp.utils import download_range_func
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    target = dest / f"{stem}_{int(start):05d}s"
    opts = {"format": video_format(max_height), "outtmpl": str(target) + ".%(ext)s",
            "download_ranges": download_range_func(None, [(start, end)]), "force_keyframes_at_cuts": True,
            "external_downloader_args": {"ffmpeg_o": CUT_ENCODE},
            "merge_output_format": "mp4"}
    last = None
    for cookies in ([False, True] if getattr(sources, "COOKIEFILE", None) else [False]):
        try:
            with sources._ydl(opts, cookies=cookies) as ydl:
                ydl.extract_info(url, download=True)
            last = None
            break
        except Exception as ex:  # noqa: BLE001
            last = ex
    if last:
        raise RuntimeError(str(last).splitlines()[0][:160])
    hits = [h for h in dest.glob(target.name + ".*") if h.suffix not in (".part", ".ytdl")]
    return {"file": str(hits[0]) if hits else None}


def _latest(sources, channel, n, tab="videos"):
    url = re.sub(r"/(videos|shorts|streams|featured)/?$", "", channel.rstrip("/")) + "/" + tab
    with sources._ydl({"extract_flat": True, "skip_download": True, "playlistend": n}, cookies=False) as ydl:
        info = ydl.extract_info(url, download=False)
    rows = []
    for e in (info.get("entries") or [])[:n]:
        if e and e.get("id"):
            rows.append({"id": e["id"], "url": f"https://www.youtube.com/watch?v={e['id']}",
                         "title": e.get("title"), "duration": e.get("duration"), "view_count": e.get("view_count"),
                         "channel": info.get("channel") or info.get("uploader"), "short": tab == "shorts"})
    return {"videos": rows}


def main(argv):
    agent_dir, job, *rest = argv
    if job == "cookies":
        print(json.dumps(_cookies(rest[0], rest[1])))
        return
    sys.path.insert(0, agent_dir)
    from newsmedia import footage, sources
    jar = os.environ.get("NEWSREELS_YT_COOKIES")
    if jar and Path(jar).exists():
        _use_cookies(sources, jar)
    if job == "info":
        res = _info(sources, footage, rest[0])
    elif job == "subs":
        res = _subs(sources, rest[0], rest[1], rest[2] if len(rest) > 2 else "en")
    elif job == "cut":
        url, s, e, dest, stem = rest[:5]
        res = _cut(sources, url, float(s), float(e), dest, stem, int(rest[5]) if len(rest) > 5 else 2160)
    elif job == "audio":
        res = _audio(sources, rest[0], rest[1])
    elif job == "video":
        res = _video(sources, rest[0], rest[1], int(rest[2]) if len(rest) > 2 else 2160)
    elif job == "latest":
        res = _latest(sources, rest[0], int(rest[1]), rest[2] if len(rest) > 2 else "videos")
    else:
        raise SystemExit(f"unknown job {job}")
    print(json.dumps(res))  # ASCII-escaped: safe on any Windows console code page


if __name__ == "__main__":
    main(sys.argv[1:])
