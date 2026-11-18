"""yt-dlp jobs for clip reels, run with news-media-agent's interpreter (paths.media_python) so its yt-dlp
setup (JavaScript runtime, solver, cookie retry) is reused. Prints one JSON object on stdout.

  python ytdl_helper.py <news-media-agent dir> info <url>
  python ytdl_helper.py <dir> subs <url> <out.json3>
  python ytdl_helper.py <dir> cut <url> <start> <end> <dest dir> <stem>
  python ytdl_helper.py <dir> audio <url> <dest stem>
  python ytdl_helper.py <dir> video <url> <dest stem>      whole video (fallback when a range cut fails)
  python ytdl_helper.py <dir> latest <channel url> <n>
"""
from __future__ import annotations

import json
import sys
from pathlib import Path


def _info(sources, footage, url):
    i = footage.video_info(url)
    return {"id": i.get("id"), "url": i.get("webpage_url") or url, "title": i.get("title"),
            "channel": i.get("channel") or i.get("uploader"), "channel_url": i.get("channel_url"),
            "upload_date": sources._date(i.get("upload_date")), "duration": i.get("duration"),
            "width": i.get("width"), "height": i.get("height"), "view_count": i.get("view_count"),
            "license": i.get("license"), "description": (i.get("description") or "")[:2000],
            "chapters": [[c.get("start_time"), c.get("title")] for c in i.get("chapters") or []],
            "has_en_subs": any(k.startswith("en") for k in (i.get("subtitles") or {})),
            "has_en_auto": any(k.startswith("en") for k in (i.get("automatic_captions") or {}))}


def _subs(sources, url, out):
    out = Path(out)
    stem = out.with_suffix("")
    opts = {"skip_download": True, "writesubtitles": True, "writeautomaticsub": True,
            "subtitleslangs": ["en", "en-US", "en-GB", "en-orig", "en.*"], "subtitlesformat": "json3",
            "outtmpl": str(stem) + ".%(ext)s"}
    with sources._ydl(opts, cookies=False) as ydl:
        ydl.extract_info(url, download=True)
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


def _video(sources, url, stem):
    opts = {"format": sources._format(True, 1080), "outtmpl": str(stem) + ".%(ext)s", "merge_output_format": "mp4"}
    with sources._ydl(opts, cookies=False) as ydl:
        ydl.extract_info(url, download=True)
    hits = [h for h in Path(stem).parent.glob(Path(stem).name + ".*") if h.suffix not in (".part", ".ytdl")]
    return {"file": str(hits[0]) if hits else None}


def _latest(sources, channel, n):
    url = channel.rstrip("/")
    if not url.endswith("/videos"):
        url += "/videos"
    with sources._ydl({"extract_flat": True, "skip_download": True, "playlistend": n}, cookies=False) as ydl:
        info = ydl.extract_info(url, download=False)
    rows = []
    for e in (info.get("entries") or [])[:n]:
        if e and e.get("id"):
            rows.append({"id": e["id"], "url": f"https://www.youtube.com/watch?v={e['id']}",
                         "title": e.get("title"), "duration": e.get("duration"), "view_count": e.get("view_count"),
                         "channel": info.get("channel") or info.get("uploader")})
    return {"videos": rows}


def main(argv):
    agent_dir, job, *rest = argv
    sys.path.insert(0, agent_dir)
    from newsmedia import footage, sources
    if job == "info":
        res = _info(sources, footage, rest[0])
    elif job == "subs":
        res = _subs(sources, rest[0], rest[1])
    elif job == "cut":
        url, s, e, dest, stem = rest
        Path(dest).mkdir(parents=True, exist_ok=True)
        cut = footage.cut_clips(url, [(float(s), float(e), "clip")], Path(dest), stem)
        res = {"file": str(cut[0][0]) if cut else None}
    elif job == "audio":
        res = _audio(sources, rest[0], rest[1])
    elif job == "video":
        res = _video(sources, rest[0], rest[1])
    elif job == "latest":
        res = _latest(sources, rest[0], int(rest[1]))
    else:
        raise SystemExit(f"unknown job {job}")
    print(json.dumps(res))  # ASCII-escaped: safe on any Windows console code page


if __name__ == "__main__":
    main(sys.argv[1:])
