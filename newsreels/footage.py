"""Extra photos and video for a news reel, beyond what news-media-agent finds on the subject's own pages and
verified channel: organiser/league and country-brand channels, news agencies and channels (ANI, PTI, Reuters,
rights holders), exec/journalist X posts, creators, and videos/photos embedded in article and blog pages.

Everything lands in <story>/media/extra/ with one record per item in extra.json (ids x01, x02 ... never
reused); media.media_index merges them after news-media-agent's items. YouTube is used gently: one player
request at a time from this machine (a lock in ~/.newsreels), a pause between requests, and a fallback
ladder (Deno JS runtime, tv_embedded client, Edge visitor cookies) when YouTube answers with its bot check.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import time
import uuid
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qsl, quote_plus, urlencode, urljoin, urlsplit, urlunsplit

from .config import ROOT, load_settings
from .state import Story
from .util import domain, file_lock, now_iso, read_json, slug, write_json

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 "
      "Safari/537.36 Edg/131.0.0.0")
# Wikimedia asks scripts to say who they are (https://meta.wikimedia.org/wiki/User-Agent_policy); a browser UA from a
# script gets HTTP 429 "Too many requests"
WIKI_UA = "newsreels/1.0 (news reel media; https://github.com/harshagr789/news-reels) python-requests"
COMMONS_API = "https://commons.wikimedia.org/w/api.php"
_wiki_last = 0.0
YT = "https://www.youtube.com"
SORT_BY_DATE = "CAI%253D"
CHANNELS_ONLY = "EgIQAg%253D%253D"
ORIGINS = ("official", "wire", "news", "social", "creator", "fan", "web", "commons")
RIGHTS = {"official": "official", "wire": "publisher", "news": "publisher", "social": "third_party",
          "creator": "third_party", "fan": "third_party", "web": "third_party",
          "commons": "cc"}   # Wikimedia Commons: free licences, credited with author and licence
BOT_CHECK = re.compile(r"confirm you.{0,3}re not a bot|Sign in to confirm|HTTP Error 429|Too Many Requests", re.I)
FORMAT_ERR = re.compile(r"Requested format is not available|No video formats found|Only images are available", re.I)


def cfg(key: str, default=None):
    return load_settings().get(f"footage.{key}", default)


def state_dir() -> Path:
    """Shared by every worktree and run on this machine: YouTube limits the machine, not the run."""
    d = Path(os.environ.get("NEWSREELS_NET_STATE") or Path.home() / ".newsreels")
    d.mkdir(parents=True, exist_ok=True)
    return d


# ------------------------------------------------------------------ story context
def extra_dir(story: Story) -> Path:
    return story.p("media", "extra")


def event_date(story: Story) -> date | None:
    """The dossier's event date, else the day the run was created."""
    d = read_json(story.p("dossier.json"), {}) or {}
    for v in (d.get("event_date"), (read_json(story.run_dir / "run.json", {}) or {}).get("created")):
        try:
            return date.fromisoformat(str(v)[:10])
        except (TypeError, ValueError):
            continue
    return None


def beat_of(story: Story) -> str:
    theme = (story.spec.get("theme") or "").lower()
    return (load_settings().get("sources.beats") or {}).get(theme, "world")


# ------------------------------------------------------------------ allow-list / block-list
def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def blocked_domain(url: str) -> str | None:
    """The `sources.blocked_domains` entry the URL's host belongs to (host or a subdomain of it)."""
    host = domain(url)
    if not host:
        return None
    for d in load_settings().get("sources.blocked_domains") or []:
        d = str(d).lower().removeprefix("www.")
        if host == d or host.endswith("." + d):
            return d
    return None


def classify(channel: str = "", handle: str = "", url: str = "") -> dict:
    """{'blocked': reason} | {'listed': True, 'origin', 'rights', 'name', 'beats'} | {'listed': False}"""
    s = load_settings()
    bd = blocked_domain(url)
    if bd:
        why = (s.get("sources.blocked_domain_why") or {}).get(bd)
        return {"blocked": why or f"{bd} is on the block-list"}
    names = {_norm(channel), _norm(handle.lstrip("@")), _norm(domain(url))} - {""}
    hay = f"{channel} {handle}".lower()
    for b in s.get("sources.blocked_channels") or []:
        keys = {_norm(b.get("name", "")), _norm(str(b.get("handle", "")).lstrip("@"))} - {""}
        if names & keys:
            return {"blocked": b.get("why", "blocked source")}
    for pat in s.get("sources.blocked_patterns") or []:
        if re.search(pat, hay, re.I):
            return {"blocked": f"channel name matches the block-list pattern '{pat}'"}
    for beat, rows in (s.get("sources.channels") or {}).items():
        for r in rows or []:
            keys = {_norm(r.get("name", "")), _norm(str(r.get("handle", "")).lstrip("@"))} - {""}
            keys |= {_norm(x) for x in r.get("aka", [])}
            if names & keys:
                origin = r.get("origin", "news")
                return {"listed": True, "origin": origin, "rights": r.get("rights") or RIGHTS.get(origin, "third_party"),
                        "name": r.get("name"), "beat": beat, "note": r.get("note", "")}
    return {"listed": False}


def beat_channels(beat: str) -> list[dict]:
    s = load_settings()
    ch = s.get("sources.channels") or {}
    return list(ch.get(beat) or []) + ([] if beat == "world" else list(ch.get("world") or []))


# ------------------------------------------------------------------ throttling
class _Slot:
    """One request at a time per kind (machine-wide lock) and at least `interval` seconds between them."""

    def __init__(self, kind: str, interval: float):
        self.kind, self.interval = kind, interval

    def __enter__(self):
        d = state_dir()
        self._lock = file_lock(d / f"{self.kind}.lock", timeout=1800)
        self._lock.__enter__()
        last = d / f"{self.kind}.last"
        try:
            wait = self.interval - (time.time() - float(last.read_text()))
        except (OSError, ValueError):
            wait = 0
        if wait > 0:
            time.sleep(wait)
        return self

    def __exit__(self, *exc):
        try:
            (state_dir() / f"{self.kind}.last").write_text(str(time.time()))
        finally:
            self._lock.__exit__(*exc)


def is_youtube(url: str) -> bool:
    return domain(url).endswith(("youtube.com", "youtu.be"))


def is_x(url: str) -> bool:
    return domain(url) in ("x.com", "twitter.com", "mobile.twitter.com")


def youtube_id(url: str) -> str | None:
    m = re.search(r"(?:v=|youtu\.be/|shorts/|live/|embed/)([\w-]{11})", url or "")
    return m.group(1) if m else None


def canonical(url: str) -> str:
    vid = youtube_id(url) if is_youtube(url) else None
    if vid:
        return f"https://www.youtube.com/watch?v={vid}"
    m = re.search(r"(?:twitter|x)\.com/(?:[A-Za-z0-9_]+|i(?:/web)?)/status(?:es)?/(\d+)", url or "")
    return f"https://x.com/i/status/{m.group(1)}" if m else url


def media_key(url: str) -> str:
    """A file-name-safe key for a video URL: the YouTube id, the X post id, else a short hash of the URL
    (never yt-dlp's own id, which for generic pages is decoded from the URL and may contain '../' or ':')."""
    vid = youtube_id(url) if is_youtube(url) else None
    if vid and re.fullmatch(r"[\w-]{11}", vid):
        return vid
    m = re.search(r"x\.com/i/status/(\d+)$", canonical(url))
    if m:
        return "x" + m.group(1)
    return "u" + hashlib.sha1(canonical(url).encode("utf-8")).hexdigest()[:12]


# ------------------------------------------------------------------ YouTube search (web page, no player calls)
def is_wikimedia(url: str) -> bool:
    host = urlsplit(url).netloc.lower()
    return host.endswith("wikimedia.org") or host.endswith("wikipedia.org")


def _get(url: str, *, referer: str = "", timeout: float = 30, raw: bool = False):
    """GET a page or file. Wikimedia gets our named User-Agent, at most one request per
    `footage.wikimedia_interval_s` and up to three polite retries after HTTP 429."""
    import requests
    global _wiki_last
    wiki = is_wikimedia(url)
    headers = {"User-Agent": WIKI_UA if wiki else UA, "Accept-Language": "en-US,en;q=0.9",
               **({"Referer": referer} if referer and not wiki else {})}
    waits = [float(x) for x in cfg("wikimedia_backoff_s", [5, 15, 40])] if wiki else []
    for attempt in range(len(waits) + 1):
        if wiki:
            gap = float(cfg("wikimedia_interval_s", 1.0)) - (time.time() - _wiki_last)
            if gap > 0:
                time.sleep(gap)
        r = requests.get(url, headers=headers, cookies={"CONSENT": "YES+1", "SOCS": "CAI"} if is_youtube(url) else None,
                         timeout=timeout)
        if wiki:
            _wiki_last = time.time()
        if r.status_code == 429 and attempt < len(waits):
            after = r.headers.get("Retry-After", "")
            time.sleep(float(after) if after.isdigit() else waits[attempt])
            continue
        r.raise_for_status()
        return r if raw else r.text


def _initial_data(html: str) -> dict:
    m = re.search(r"(?:var ytInitialData|window\[\"ytInitialData\"\])\s*=\s*(\{.*?\});\s*</script>", html, re.S)
    if not m:
        raise RuntimeError("YouTube page without results data (consent page or layout change)")
    return json.loads(m.group(1))


def _find(o, key: str, out: list) -> list:
    if isinstance(o, dict):
        for k, v in o.items():
            if k == key:
                out.append(v)
            else:
                _find(v, key, out)
    elif isinstance(o, list):
        for v in o:
            _find(v, key, out)
    return out


def _text(o) -> str:
    if not isinstance(o, dict):
        return str(o or "")
    if "simpleText" in o:
        return o["simpleText"]
    if "content" in o:
        return o["content"]
    return "".join(r.get("text", "") for r in o.get("runs", []))


AGO = re.compile(r"(\d+)\s*(seconds?|secs?|minutes?|mins?|hours?|hrs?|days?|weeks?|wks?|months?|mo|years?|yrs?|"
                 r"[smhdwy])\b\.?\s*ago", re.I)
_UNIT = {"s": 1 / 86400, "m": 1 / 1440, "h": 1 / 24, "d": 1, "w": 7, "mo": 30, "y": 365}


def parse_age(text: str) -> float | None:
    """'3 hours ago', '1d ago', 'Streamed 10h ago', '2 weeks ago', '1mo ago' -> days (float)."""
    m = AGO.search(text or "")
    if not m:
        return None
    u = m.group(2).lower()
    key = "mo" if u.startswith("mo") and u != "m" and not u.startswith("min") else u[0]
    return int(m.group(1)) * _UNIT[key]


def _dur(text: str) -> int | None:
    m = re.search(r"(?<![\d:])(?:(\d{1,2}):)?(\d{1,2}):(\d{2})(?![\d:])", text or "")
    if not m:
        return None
    h, mi, s = int(m.group(1) or 0), int(m.group(2)), int(m.group(3))
    return h * 3600 + mi * 60 + s


def _views(text: str) -> int | None:
    m = re.search(r"([\d.,]+)\s*([KMB]?)\s*views?", text or "", re.I)
    if not m:
        return None
    n = float(m.group(1).replace(",", ""))
    return int(n * {"": 1, "K": 1e3, "M": 1e6, "B": 1e9}[m.group(2).upper()])


def parse_results(data: dict) -> list[dict]:
    """Videos and Shorts from a search or channel-search page (both of YouTube's current layouts)."""
    rows, seen = [], set()
    page_channel = _text(((data.get("metadata") or {}).get("channelMetadataRenderer") or {}).get("title", ""))
    for v in _find(data, "videoRenderer", []):
        vid = v.get("videoId")
        if not vid or vid in seen:
            continue
        seen.add(vid)
        owner = (v.get("ownerText") or v.get("longBylineText") or {}).get("runs") or [{}]
        handle = ((owner[0].get("navigationEndpoint") or {}).get("browseEndpoint") or {}).get("canonicalBaseUrl", "")
        badges = json.dumps(v.get("ownerBadges") or [])
        pub = _text(v.get("publishedTimeText"))
        rows.append({"id": vid, "title": _text(v.get("title")), "channel": owner[0].get("text") or page_channel,
                     "handle": handle.lstrip("/"), "verified": "VERIFIED" in badges or "CHECK_CIRCLE" in badges,
                     "duration_s": _dur(_text(v.get("lengthText"))), "views": _views(_text(v.get("viewCountText"))),
                     "uploaded_text": pub, "age_days": parse_age(pub), "short": False,
                     "live": "LIVE" in json.dumps(v.get("badges") or []) or pub.lower().startswith("streamed")})
    for v in _find(data, "lockupViewModel", []):
        vid = v.get("contentId")
        if not vid or vid in seen or "VIDEO" not in str(v.get("contentType", "LOCKUP_CONTENT_TYPE_VIDEO")):
            continue
        seen.add(vid)
        meta = (v.get("metadata") or {}).get("lockupMetadataViewModel") or {}
        parts = [p for p in _find(meta.get("metadata") or {}, "content", []) if isinstance(p, str)]
        badge = " ".join(x for x in _find(v.get("contentImage") or {}, "text", []) if isinstance(x, str))
        pub = next((p for p in parts if AGO.search(p)), "")
        handle = next(iter(_find(meta, "canonicalBaseUrl", [])), "")
        rows.append({"id": vid, "title": _text(meta.get("title")),
                     "channel": next((p for p in parts if p and not AGO.search(p) and not _views(p)), page_channel),
                     "handle": handle.lstrip("/"), "verified": "CHECK_CIRCLE" in json.dumps(meta),
                     "duration_s": _dur(badge), "views": next((_views(p) for p in parts if _views(p)), None),
                     "uploaded_text": pub, "age_days": parse_age(pub), "short": False,
                     "live": "LIVE" in badge.upper() or pub.lower().startswith("streamed")})
    for v in _find(data, "shortsLockupViewModel", []):
        vid = next(iter(_find(v, "videoId", [])), None)
        if not vid or vid in seen:
            continue
        seen.add(vid)
        ov = v.get("overlayMetadata") or {}
        title = _text(ov.get("primaryText")) or str(v.get("accessibilityText", "")).rsplit(",", 1)[0]
        rows.append({"id": vid, "title": title, "channel": page_channel, "handle": "", "verified": False,
                     "duration_s": None, "views": _views(_text(ov.get("secondaryText"))), "uploaded_text": "",
                     "age_days": None, "short": True, "live": False})
    for r in rows:
        r["url"] = f"{YT}/shorts/{r['id']}" if r["short"] else f"{YT}/watch?v={r['id']}"
    return rows


def parse_channels(data: dict) -> list[dict]:
    out = []
    for c in _find(data, "channelRenderer", []):
        handle = ((c.get("navigationEndpoint") or {}).get("browseEndpoint") or {}).get("canonicalBaseUrl", "")
        texts = [_text(c.get("subscriberCountText")), _text(c.get("videoCountText"))]
        out.append({"name": _text(c.get("title")), "handle": handle.lstrip("/"),
                    "verified": "VERIFIED" in json.dumps(c.get("ownerBadges") or []),
                    "subscribers": next((t for t in texts if "subscriber" in t.lower()), ""),
                    "url": f"{YT}{handle}" if handle else f"{YT}/channel/{c.get('channelId')}"})
    return out


def _search_page(url: str) -> dict:
    with _Slot("youtube_search", float(cfg("search_interval_s", 3))):
        return _initial_data(_get(url))


def search_url(query: str, channel: str | None = None, sort: str = "date") -> str:
    if channel:
        h = channel.strip().lstrip("/")
        h = h if h.startswith(("@", "channel/", "c/", "user/")) else "@" + h
        return f"{YT}/{h}/search?query={quote_plus(query)}&hl=en"
    sp = f"&sp={SORT_BY_DATE}" if sort == "date" else ""
    return f"{YT}/results?search_query={quote_plus(query)}{sp}&hl=en"


def youtube_search(story: Story | None, query: str, channel: str | None = None, sort: str = "date", n: int = 12,
                   details: int = 0, fetch=None, now: datetime | None = None) -> dict:
    """Search YouTube (by upload date, or inside one channel) and annotate every result with its source class,
    its age against the story's event date and warning flags. Block-listed channels are dropped."""
    data = (fetch or _search_page)(search_url(query, channel, sort))
    rows = parse_results(data)
    ev = event_date(story) if story else None
    now = now or datetime.now(timezone.utc)
    stale_before = float(cfg("stale_days_before", 1))
    out, dropped = [], []
    for r in rows:
        if channel and not r["channel"]:
            r["channel"] = channel.lstrip("@")
        c = classify(r["channel"], r["handle"])
        if c.get("blocked"):
            dropped.append({"channel": r["channel"], "title": r["title"][:80], "why": c["blocked"]})
            continue
        flags = []
        if r["age_days"] is not None:
            up = now - timedelta(days=r["age_days"])
            r["uploaded"] = up.date().isoformat()
            if ev:
                r["days_after_event"] = round((up.date() - ev).days + 0.0, 1)
                if r["days_after_event"] < -stale_before:
                    flags.append(f"STALE: uploaded {-r['days_after_event']:.0f} days before the event - file footage "
                                 "or another event")
                elif r["days_after_event"] > 10:
                    flags.append("uploaded long after the event: check it is not a recap of something else")
        r["source"] = c.get("origin") if c.get("listed") else "unlisted"
        if not c.get("listed"):
            flags.append("unlisted channel: use it only if it is the original source (organiser, brand, creator "
                         "who filmed it), never a re-upload")
        if r["short"]:
            flags.append("Short: prefer the horizontal original; templated news Shorts carry big captions")
        if r["live"] or (r["duration_s"] or 0) > 3600:
            flags.append("long stream: preview with `nr storyboard --from/--to` before choosing seconds")
        if re.search(r"[\u0900-\u097F]{3}", r["title"]) and not c.get("listed"):
            flags.append("Hindi-language package: usually heavy tickers and straps")
        if (r["views"] or 0) < 100 and not r["verified"] and not c.get("listed"):
            flags.append("very few views: may be an AI-made or re-upload channel")
        r["flags"] = flags
        out.append(r)
    out.sort(key=lambda r: (any(f.startswith("STALE") for f in r["flags"]), r["short"]))
    out = out[:n]
    for r in [x for x in out if not x["short"]][:details]:
        try:
            info = video_info(story, r["url"])
            r.update({k: info.get(k) for k in ("published", "width", "height", "vertical", "max_height")})
            lr = low_res_flag(info.get("max_height"))
            if lr:
                r["flags"].append(lr)
        except Exception as e:  # noqa: BLE001
            r["details_error"] = str(e)[:160]
            break  # YouTube is pushing back: stop asking
    return {"query": query, "channel": channel, "event_date": ev.isoformat() if ev else None, "results": out,
            "blocked_dropped": dropped}


def find_channels(query: str, fetch=None) -> list[dict]:
    """Every channel YouTube lists for a name (verified or not): organiser side channels, country brand
    channels ('Motorola India'), league channels; each with its allow/block-list class."""
    rows = parse_channels((fetch or _search_page)(f"{YT}/results?search_query={quote_plus(query)}&sp={CHANNELS_ONLY}"
                                                  f"&hl=en"))
    for r in rows:
        c = classify(r["name"], r["handle"])
        r["source"] = "BLOCKED: " + c["blocked"] if c.get("blocked") else c.get("origin") if c.get("listed") else \
            "unlisted"
    return rows


# ------------------------------------------------------------------ yt-dlp
def deno() -> str | None:
    for p in (cfg("deno"), shutil.which("deno"), Path.home() / ".deno" / "bin" / "deno.exe",
              Path.home() / ".deno" / "bin" / "deno"):
        if p and Path(p).exists():
            return str(p)
    return None


def yt_cookies() -> Path | None:
    """A Netscape cookie file for YouTube: `footage.cookies` (a path) or, when set to `edge`, visitor cookies
    from a dedicated headless Edge profile (never the user's browser), refreshed at most once an hour."""
    c = cfg("cookies")
    if not c:
        return None
    if str(c).lower() != "edge":
        return Path(c) if Path(c).exists() else None
    out = state_dir() / "yt_cookies.txt"
    if out.exists() and time.time() - out.stat().st_mtime < 3600:
        return out
    s = load_settings()
    helper = ROOT / "newsreels" / "ytdl_helper.py"
    try:
        subprocess.run([s.get("paths.media_python", "python"), str(helper), str(s.path("news_media_agent")), "cookies",
                        str(out), str(state_dir() / "edge-yt-profile")], capture_output=True, timeout=180)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out if out.exists() else None


def ytdlp(args: list[str], url: str, timeout: float = 900) -> subprocess.CompletedProcess:
    """Run the yt-dlp CLI on one URL. YouTube: one request at a time, a pause between requests, and on its
    bot check / HTTP 429 a back-off and retry with the tv_embedded client, then with Edge visitor cookies."""
    exe = shutil.which("yt-dlp")
    if not exe:
        raise RuntimeError("yt-dlp is not on PATH (winget install yt-dlp.yt-dlp)")
    base = [exe, "--no-warnings", "--no-playlist", "--socket-timeout", "30", "--retries", "3"]
    js = deno()
    if js:
        base += ["--js-runtimes", f"deno:{js}"]
    yt = is_youtube(url)
    ladder = [[]]
    if yt:
        ladder += [["--extractor-args", "youtube:player_client=tv_embedded"], ["cookies"]]
    backoff = list(cfg("backoff_s", [30, 90]))
    last = ""
    for step, extra in enumerate(ladder):
        if extra == ["cookies"]:
            jar = yt_cookies()
            if not jar:
                break
            extra = ["--cookies", str(jar)]
        cmd = base + extra + args + [url]
        if yt:
            with _Slot("youtube", float(cfg("min_interval_s", 8))):
                p = _run(cmd, timeout)
        else:
            p = _run(cmd, timeout)
        if p.returncode == 0:
            return p
        last = (p.stderr or p.stdout or "").strip()
        bot, fmt = BOT_CHECK.search(last), FORMAT_ERR.search(last)
        if not (bot or fmt) or step == len(ladder) - 1:
            break
        if bot:
            time.sleep(backoff[min(step, len(backoff) - 1)])
    lines = [x for x in last.splitlines() if "ERROR" in x] or last.splitlines()[-1:] or ["no output"]
    raise RuntimeError(lines[-1][:300])


def _run(cmd, timeout):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(cmd, 1, "", "ERROR: timed out")


def _upload_iso(info: dict) -> str | None:
    ts = info.get("timestamp") or info.get("release_timestamp")
    if ts:
        return datetime.fromtimestamp(int(ts), timezone.utc).isoformat(timespec="minutes")
    d = info.get("upload_date")
    return f"{d[:4]}-{d[4:6]}-{d[6:]}" if d and len(d) == 8 else None


def summarize_info(info: dict, url: str) -> dict:
    fmts = info.get("formats") or []
    vids = [f for f in fmts if f.get("vcodec") not in (None, "none") and f.get("height")]
    w, h = info.get("width"), info.get("height")
    if vids:
        best = max(vids, key=lambda f: (f.get("height") or 0) * (f.get("width") or 0))
        w, h = best.get("width") or w, best.get("height") or h
    sb = sorted([f for f in fmts if str(f.get("format_id", "")).startswith("sb") and f.get("fragments")],
                key=lambda f: -(f.get("width") or 0))
    handle = info.get("uploader_id") if str(info.get("uploader_id") or "").startswith("@") else None
    if not handle and is_x(info.get("webpage_url") or url) and info.get("uploader_id"):
        handle = "@" + str(info["uploader_id"]).lstrip("@")
    out = {"url": info.get("webpage_url") or url, "id": info.get("id"), "title": (info.get("title") or "")[:200],
           "channel": info.get("channel") or info.get("uploader") or "", "handle": handle,
           "verified": info.get("channel_is_verified"), "published": _upload_iso(info),
           "duration_s": info.get("duration"), "width": w, "height": h,
           "vertical": bool(w and h and h > w), "max_height": min(w, h) if w and h else None,
           "live_status": info.get("live_status"), "view_count": info.get("view_count"),
           "description": (info.get("description") or "")[:700],
           "chapters": [[int(c.get("start_time") or 0), c.get("title")] for c in info.get("chapters") or []][:30],
           "most_replayed": [int(x.get("start_time") or 0) for x in sorted(info.get("heatmap") or [],
                                                                         key=lambda x: -(x.get("value") or 0))[:6]],
           "license": info.get("license")}
    if sb:
        f = sb[0]
        out["storyboard"] = {"rows": f.get("rows"), "columns": f.get("columns"), "width": f.get("width"),
                             "height": f.get("height"),
                             "fragments": [{"url": x.get("url"), "duration": x.get("duration")}
                                           for x in f["fragments"]]}
    return out


def video_info(story: Story | None, url: str, refresh: bool = False) -> dict:
    url = canonical(url)
    key = media_key(url)
    cache = extra_dir(story) / "_info" / f"{key}.json" if story else None
    if cache and cache.exists() and not refresh:
        return read_json(cache)
    p = ytdlp(["-J", "--skip-download"], url, timeout=180)
    info = summarize_info(json.loads(p.stdout), url)
    if cache:
        write_json(cache, info)
    return info


def with_event_age(story: Story | None, info: dict) -> dict:
    ev = event_date(story) if story else None
    out = {k: v for k, v in info.items() if k != "storyboard"}
    if ev and info.get("published"):
        days = (date.fromisoformat(info["published"][:10]) - ev).days
        out["days_after_event"] = days
        if days < -float(cfg("stale_days_before", 1)):
            out["warning"] = (f"STALE: published {-days} days before the event ({ev}); this cannot be footage of it "
                              "(only usable as clearly-labelled file footage of a person or place)")
    c = classify(info.get("channel", ""), info.get("handle") or "", info.get("url", ""))
    out["source"] = "BLOCKED: " + c["blocked"] if c.get("blocked") else c.get("origin") if c.get("listed") else \
        "unlisted"
    out["storyboard_available"] = bool(info.get("storyboard"))
    lr = low_res_flag(info.get("max_height"))
    if lr:
        out["quality_warning"] = lr
    return out


def low_res_flag(best: int | None) -> str | None:
    """A warning for a video whose best format is below media.quality.min_short_px (short side)."""
    from .media_quality import qcfg
    if best and int(best) < int(qcfg("min_short_px", 720)):
        return (f"LOW-RES: the best version of this video is {int(best)}p; it looks soft full-screen. Prefer a "
                "1080p+ source of the same moment (the original upload, the organiser's channel)")
    return None


# ------------------------------------------------------------------ previews (storyboard / frame sheet)
def _font(size: int):
    from PIL import ImageFont
    for name in ("arialbd.ttf", "arial.ttf", "DejaVuSans-Bold.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def make_sheet(tiles: list[tuple[float, object]], path: Path, title: str = "", cols: int = 5,
               tile_w: int = 320, labels: list[str] | None = None) -> Path:
    """[(seconds, PIL image)] -> one numbered contact sheet the agent can look at (`labels`: tile names instead of
    times)."""
    from PIL import Image, ImageDraw
    if not tiles:
        raise RuntimeError("no frames to show")
    ims = []
    for t, im in tiles:
        im = im.convert("RGB")
        ims.append((t, im.resize((tile_w, max(1, round(im.height * tile_w / im.width))))))
    th = max(im.height for _, im in ims)
    rows = (len(ims) + cols - 1) // cols
    head = 34 if title else 0
    sheet = Image.new("RGB", (cols * tile_w, head + rows * (th + 24)), (20, 20, 20))
    d = ImageDraw.Draw(sheet)
    if title:
        d.text((8, 7), title[:150], fill=(255, 255, 255), font=_font(18))
    f = _font(16)
    for i, (t, im) in enumerate(ims):
        x, y = (i % cols) * tile_w, head + (i // cols) * (th + 24)
        sheet.paste(im, (x, y + 24 + (th - im.height) // 2))
        m, s = divmod(int(t), 60)
        d.rectangle([x + 2, y + 2, x + 70, y + 22], fill=(255, 210, 0))
        d.text((x + 6, y + 3), labels[i] if labels else f"{m}:{s:02d}", fill=(0, 0, 0), font=f)
    path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(path, "JPEG", quality=85)
    return path


def storyboard_tiles(sb: dict, start: float, end: float, n: int, get=None) -> list[tuple[float, object]]:
    """Cut YouTube's storyboard mosaics (sb0) into timed tiles between start and end, n evenly spaced."""
    from PIL import Image
    get = get or (lambda u: _get(u, raw=True).content)
    R, C, W, H = int(sb["rows"]), int(sb["columns"]), int(sb["width"]), int(sb["height"])
    slots, t = [], 0.0
    for fr in sb["fragments"]:
        per = float(fr.get("duration") or 0) / (R * C) if fr.get("duration") else 0
        for k in range(R * C):
            slots.append((t, fr["url"], k))
            t += per
    slots = [x for x in slots if start <= x[0] <= end] or slots[:1]
    step = max(1, len(slots) // max(1, n))
    picked, cache, out = slots[::step][:n], {}, []
    for tt, u, k in picked:
        if u not in cache:
            try:
                cache[u] = Image.open(io.BytesIO(get(u))).convert("RGB")
            except Exception:  # noqa: BLE001
                cache[u] = None
        im = cache[u]
        if im is None:
            continue
        r, c = divmod(k, C)
        tile = im.crop((c * W, r * H, (c + 1) * W, (r + 1) * H))
        if tile.getbbox() is None:  # unused (black) slots at the end of the last mosaic
            continue
        out.append((tt, tile))
    return out


def video_frames(path: Path, times: list[float]) -> list[tuple[float, object]]:
    import cv2
    from PIL import Image
    cap = cv2.VideoCapture(str(path))
    out = []
    try:
        for t in times:
            cap.set(cv2.CAP_PROP_POS_MSEC, max(0.0, t) * 1000)
            ok, fr = cap.read()
            if ok:
                out.append((t, Image.fromarray(cv2.cvtColor(fr, cv2.COLOR_BGR2RGB))))
    finally:
        cap.release()
    return out


def probe(path: Path) -> dict:
    p = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                        "stream=width,height,bit_rate,avg_frame_rate:format=duration,bit_rate", "-of", "json",
                        str(path)], capture_output=True, text=True, encoding="utf-8", errors="replace")
    j = json.loads(p.stdout or "{}")
    st = (j.get("streams") or [{}])[0]
    fmt = j.get("format") or {}
    try:
        a, b = (float(x) for x in str(st.get("avg_frame_rate") or "0/1").split("/"))
        fps = round(a / b, 2) if b else None
    except ValueError:
        fps = None
    br = st.get("bit_rate") or fmt.get("bit_rate")
    return {"width": st.get("width") or 0, "height": st.get("height") or 0,
            "duration": float(fmt.get("duration") or 0), "kbps": int(br) // 1000 if str(br or "").isdigit() else None,
            "fps": fps or None}


def storyboard(story: Story, url: str, start: float = 0, end: float | None = None, n: int = 20,
               exact: bool = False) -> dict:
    """A contact sheet of the video between start and end WITHOUT downloading it (YouTube storyboards); for
    X posts, news-site players and direct files - or with exact=True, to see real frames of a short window -
    a small low-resolution section is fetched instead."""
    info = video_info(story, url)
    dur = float(info.get("duration_s") or 0)
    end = min(end if end is not None else dur or start + 180, dur or 1e9)
    work = extra_dir(story) / "_work"
    key = media_key(url)
    out = work / f"sb_{key}_{int(start)}-{int(end)}{'_exact' if exact else ''}.jpg"
    if work.resolve() not in out.resolve().parents:
        raise RuntimeError("refusing a preview path outside the story's media folder")
    title = f"{info.get('channel', '')} | {info.get('title', '')[:90]} | {info.get('published') or '?'}"
    tiles = []
    if info.get("storyboard") and not exact:
        tiles = storyboard_tiles(info["storyboard"], start, end, n)
    how = "storyboard"
    if not tiles:
        how = "low-res section"
        span_end = min(end, start + float(cfg("preview_max_s", 180)))
        tmp = work / f"prev_{key}_{int(start)}"
        for old in work.glob(tmp.name + ".*"):
            old.unlink(missing_ok=True)
        ytdlp(["-f", "b[height<=360]/bv*[height<=360]/wv*/w", "-S", "res:360", "--download-sections",
               f"*{start}-{span_end}", "--force-keyframes-at-cuts", "-o", str(tmp) + ".%(ext)s"],
              canonical(url), timeout=600)
        got = [p for p in work.glob(tmp.name + ".*") if p.suffix not in (".part", ".ytdl")]
        if not got:
            raise RuntimeError("no preview could be downloaded")
        length = probe(got[0])["duration"] or (span_end - start)
        tiles = [(start + t, im) for t, im in video_frames(got[0], [length * (i + 0.5) / n for i in range(n)])]
        for g in got:
            g.unlink(missing_ok=True)
        end = span_end
    make_sheet(tiles, out, title)
    return {"sheet_to_look_at": str(out), "how": how, "from": start, "to": end, "tiles": len(tiles),
            "times": [int(t) for t, _ in tiles], **with_event_age(story, info)}


# ------------------------------------------------------------------ extra.json
def load_extra(story: Story) -> dict:
    return read_json(extra_dir(story) / "extra.json", None) or {"items": [], "pages": {}}


def save_extra(story: Story, data: dict) -> None:
    write_json(extra_dir(story) / "extra.json", data)


@contextmanager
def extra_txn(story: Story):
    """Read-modify-write of extra.json under a lock, so parallel `nr` calls never lose or reuse entries.
    Hold it only for the bookkeeping, never during a download. Nothing is saved if the block raises."""
    d = extra_dir(story)
    d.mkdir(parents=True, exist_ok=True)
    with file_lock(d / "extra.json.lock", timeout=120):
        data = load_extra(story)
        data.setdefault("items", [])
        data.setdefault("pages", {})
        yield data
        save_extra(story, data)


def _next_id(data: dict) -> str:
    nums = [int(m.group(1)) for x in data.get("items", []) if (m := re.fullmatch(r"x(\d+)", str(x.get("id", ""))))]
    return f"x{max(nums, default=0) + 1:02d}"


def _tmp_stem(d: Path) -> Path:
    return d / f"_tmp_{os.getpid()}_{uuid.uuid4().hex[:10]}"


def _origin(origin: str | None, official: bool, cls: dict, fallback: str) -> str:
    if official:
        return "official"
    if origin:
        if origin not in ORIGINS:
            raise SystemExit(f"--origin must be one of {', '.join(ORIGINS)}")
        return origin
    return cls.get("origin") if cls.get("listed") else fallback


def cut_clip(story: Story, url: str, start: float, length: float, shot: str, why: str, *, origin: str | None = None,
             official: bool = False, credit: str | None = None, generic: bool = False, download=None) -> dict:
    """Download only [start, start+length] at the best resolution up to footage.max_height into media/extra/clips
    and record it. Formats below media.quality.min_short_px (or below the best the video has) are refused at first,
    so a client that only offers a low-resolution fallback makes yt-dlp try the next one; a low-resolution copy is
    kept only when nothing sharper downloads, and is marked `low_res`. The download goes to a temporary name; the
    id is assigned and the file renamed under the extra.json lock afterwards."""
    from . import media_quality
    info = video_info(story, url)
    cls = classify(info.get("channel", ""), info.get("handle") or "", info.get("url", url))
    if not cls.get("blocked") and blocked_domain(url):
        cls = classify(url=url)
    if cls.get("blocked"):
        raise RuntimeError(f"blocked source ({info.get('channel') or domain(url)}): {cls['blocked']}")
    max_len = float(cfg("max_clip_s", 15))
    length = max(2.0, min(float(length), max_len))
    dur = float(info.get("duration_s") or 0)
    if dur and start >= dur:
        raise RuntimeError(f"start {start}s is past the end of the video ({dur:.0f}s)")
    end = min(start + length, dur) if dur else start + length
    d = extra_dir(story) / "clips"
    d.mkdir(parents=True, exist_ok=True)
    tmp = _tmp_stem(d)
    h = int(cfg("max_height", 2160))
    best = int(info.get("max_height") or 0)
    floor = min(int(media_quality.qcfg("min_short_px", 720)), best or 10 ** 6, h)
    fallback = False
    try:
        if download:
            download(tmp, start, end)
        else:
            def fetch(fmt: str):
                ytdlp(["-f", fmt, "-S", media_quality.video_sort(h), "--download-sections", f"*{start}-{end}",
                       "--force-keyframes-at-cuts", "--downloader-args", "ffmpeg_o:" + " ".join(
                           media_quality.cut_encode()), "--merge-output-format", "mp4",
                       "-o", str(tmp) + ".%(ext)s"], canonical(url), timeout=1800)
            try:
                fetch(media_quality.video_format(floor))
            except RuntimeError as e:
                if not FORMAT_ERR.search(str(e)):
                    raise
                fallback = True  # last resort: whatever resolution the source gives
                for p in d.glob(tmp.name + "*"):
                    p.unlink(missing_ok=True)
                fetch(media_quality.video_format())
        got = [p for p in d.glob(tmp.name + ".*") if p.suffix not in (".part", ".ytdl")]
        if not got:
            raise RuntimeError("the download produced no file")
        meta = probe(got[0])
        if meta["duration"] < 1:
            raise RuntimeError("the downloaded section is empty")
        org = _origin(origin, official, cls, "social" if is_x(url) else "creator")
        default_credit = (f"{info.get('handle')} on X" if is_x(url) and info.get("handle") else
                          info.get("channel") or info.get("handle") or domain(url))
        age = with_event_age(story, info)
        with extra_txn(story) as data:
            xid = _next_id(data)
            final = d / f"{xid}_{slug(shot, 24)}{got[0].suffix}"
            os.replace(got[0], final)
            item = {"id": xid, "kind": "clip", "path": final.relative_to(story.dir).as_posix(), "shot": shot,
                    "why": why, "credit": credit or default_credit,
                    "rights": RIGHTS[org], "origin": org, "channel": info.get("channel") or "",
                    "handle": info.get("handle"), "title": info.get("title", ""),
                    "source_url": _timestamped(info.get("url") or url, start), "published": info.get("published"),
                    "start": start, "end": round(start + meta["duration"], 2), "duration": round(meta["duration"], 2),
                    "width": meta["width"], "height": meta["height"], "vertical": meta["height"] > meta["width"],
                    "generic": generic, "added": now_iso()}
            for k in ("kbps", "fps"):
                if meta.get(k):
                    item[k] = meta[k]
            q = media_quality.item_quality({**item, "kind": "clip"})
            if q.get("tier") in ("low", "poor"):
                item["low_res"] = q["why"] + (" (the sharpest format that downloaded)" if fallback else "")
            if "days_after_event" in age:
                item["days_after_event"] = age["days_after_event"]
            data["items"].append(item)
        return item
    finally:
        for p in d.glob(tmp.name + "*"):
            p.unlink(missing_ok=True)


def _timestamped(url: str, start: float) -> str:
    if not is_youtube(url):
        return url
    u = urlsplit(url)
    q = [(k, v) for k, v in parse_qsl(u.query) if k != "t"] + [("t", f"{int(start)}s")]
    return urlunsplit(u._replace(query=urlencode(q)))


def drop_extra(story: Story, xid: str, why: str) -> dict:
    with extra_txn(story) as data:
        it = next((x for x in data["items"] if x["id"] == xid), None)
        if not it:
            raise SystemExit(f"unknown extra id {xid}")
        it["removed"], it["removed_why"] = True, why
    return {"removed": xid}


# ------------------------------------------------------------------ pages: embedded video, photos and credits
YT_EMBED = re.compile(r"(?:youtube(?:-nocookie)?\.com/(?:embed/|watch\?v=|shorts/|live/)|youtu\.be/)([\w-]{11})")
X_POST = re.compile(r"(?:twitter|x)\.com/([A-Za-z0-9_]{1,15})/status(?:es)?/(\d{8,20})")
MEDIA_FILE = re.compile(r"(?:https?:)?//[^\s\"'<>()]+?\.(?:mp4|m3u8|webm|mov)(?:\?[^\s\"'<>()]*)?", re.I)
CREDIT = re.compile(r"(?:\b(?:photo|image|picture|pic|video|credit|courtesy|source)s?(?:\s+credit)?\s*(?:by)?\s*"
                    r"[:|/\-\u2013\u2014]\s*|\(\s*)((?:[A-Z@][\w.&'@/-]*\s?){1,4})(?:\s*photo)?\s*\)?", re.I)
WIRE_TAG = re.compile(r"\b(PTI|ANI|IANS|Reuters|REUTERS|AP|AFP|Getty Images|Bloomberg|UNI|EPA|Xinhua)\b"
                      r"(?:\s*Photo)?(?:\s*/\s*[A-Z][\w .'-]{2,30})?")
FILE_TAG = re.compile(r"\b(file\s*(?:photo|image|pic)?|representative(?:\s*image)?|for representation|archive|"
                      r"illustration|AI[- ]generated|concept render|leaked render)\b", re.I)


def credit_from(text: str) -> str:
    """'Image: Reuters', '(PTI Photo)', 'AP Photo/Rafiq Maqbool', 'Image source: Motorola.in' -> credit."""
    t = re.sub(r"\s+", " ", text or "").strip()
    m = WIRE_TAG.search(t)
    if m:
        return m.group(0).strip()
    m = CREDIT.search(t)
    if m:
        c = m.group(1).strip(" .,;:)")
        if c and c.lower() not in ("the", "a", "an", "this", "file"):
            return c
    return ""


def strip_overlay_params(url: str) -> str:
    """Remove CDN parameters that burn a credit/label into the image (91mobiles' ImageKit `tr=`)."""
    u = urlsplit(url)
    host = domain(url)
    rules = cfg("strip_image_params", {}) or {}
    drop = set()
    for dom, params in rules.items():
        if host == dom or host.endswith("." + dom) or dom in url:
            drop |= set(params)
    q = [(k, v) for k, v in parse_qsl(u.query, keep_blank_values=True)
         if k not in drop and not (k == "tr" and re.search(r"(^|,)l-(text|image)", v))]
    path = re.sub(r"/tr:[^/]*l-(?:text|image)[^/]*/", "/", u.path)
    return urlunsplit(u._replace(query=urlencode(q), path=path))


def parse_page(html: str, url: str) -> dict:
    """Videos (YouTube, X posts, direct files) and photos (with captions and credits) on a page."""
    from lxml import html as lh
    doc = lh.fromstring(html or "<html></html>")
    blob = html or ""
    yts = list(dict.fromkeys(YT_EMBED.findall(blob)))
    xs = list(dict.fromkeys(f"https://x.com/{u}/status/{i}" for u, i in X_POST.findall(blob)
                            if u.lower() not in ("i", "share", "intent", "home")))
    files = []
    for m in MEDIA_FILE.findall(blob.replace("\\/", "/")):
        full = urljoin(url, m if not m.startswith("//") else "https:" + m)
        if full not in files and not re.search(r"(?:ad|ads|doubleclick|preroll|sprite)\b", full, re.I):
            files.append(full)
    for el in doc.xpath("//video[@src]|//video/source[@src]|//meta[@property='og:video' or "
                        "@property='og:video:url' or @property='og:video:secure_url']"):
        v = urljoin(url, el.get("src") or el.get("content") or "")
        if v.startswith("http") and v not in files and not YT_EMBED.search(v):
            files.append(v)
    photos, seen = [], set()

    def add(src, caption="", alt="", where=""):
        if not src or src.startswith("data:"):
            return
        full = urljoin(url, src.split(" ")[0])
        key = urlsplit(full).path
        if key in seen or re.search(r"\.(svg|gif)(\?|$)|logo|icon|avatar|sprite|placeholder|1x1|/authors?/", full, re.I):
            return
        small = re.search(r"[?&](?:w|width|resize)=(\d+)", full)
        if small and int(small.group(1)) < 400:  # author/thumbnail crops
            return
        seen.add(key)
        text = f"{caption} {alt}".strip()
        photos.append({"url": strip_overlay_params(full), "caption": re.sub(r"\s+", " ", caption).strip()[:240],
                       "alt": alt[:160], "credit": credit_from(caption) or credit_from(alt),
                       "file_or_representative": bool(FILE_TAG.search(text)), "where": where})

    for m in doc.xpath("//meta[@property='og:image' or @name='twitter:image' or @property='og:image:url']"):
        add(m.get("content"), where="og:image")
    for fig in doc.xpath("//figure"):
        img = next(iter(fig.xpath(".//img")), None)
        if img is None:
            continue
        src = _best_src(img)
        cap = " ".join(c.text_content() for c in fig.xpath(".//figcaption"))
        add(src, cap, img.get("alt") or "", "figure")
    for img in doc.xpath("//article//img|//main//img"):
        w = int(re.sub(r"\D", "", img.get("width") or "0") or 0)
        if w and w < 500:
            continue
        add(_best_src(img), "", img.get("alt") or "", "article")
    return {"youtube": [f"{YT}/watch?v={i}" for i in yts][:15], "x_posts": xs[:15], "video_files": files[:15],
            "photos": photos[:20]}


def _best_src(img) -> str:
    for attr in ("srcset", "data-srcset"):
        ss = img.get(attr)
        if ss:
            cands = []
            for part in ss.split(","):
                bits = part.strip().split()
                if bits:
                    wv = int(re.sub(r"\D", "", bits[1]) or 0) if len(bits) > 1 else 0
                    cands.append((wv, bits[0]))
            if cands:
                return max(cands)[1]
    for attr in ("data-src", "data-original", "data-lazy-src", "src"):
        if img.get(attr):
            return img.get(attr)
    return ""


def _browser_html(url: str) -> str:
    """Some news sites refuse plain requests (403): read the page in headless Edge instead."""
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        b = p.chromium.launch(channel="msedge", headless=True)
        try:
            pg = b.new_page(user_agent=UA)
            pg.goto(url, wait_until="domcontentloaded", timeout=45000)
            pg.wait_for_timeout(2500)
            return pg.content()
        finally:
            b.close()


def page_media(story: Story, url: str, fetch=None) -> dict:
    try:
        html = (fetch or _get)(url)
    except Exception as e:  # noqa: BLE001
        if fetch or not re.search(r"\b(401|403|429)\b", str(e)):
            raise
        html = _browser_html(url)
    res = parse_page(html, url)
    off = [d.lower() for d in (read_json(story.p("dossier.json"), {}) or {}).get("official_sites", [])]
    host = domain(url)
    res["official_page"] = any(host == d or host.endswith("." + d) for d in off)
    blocked = blocked_domain(url)
    if blocked:
        res["blocked"] = f"{blocked} is on the block-list: use nothing from this page"
        res["photos"], res["youtube"], res["x_posts"], res["video_files"] = [], [], [], []
    with extra_txn(story) as data:
        data["pages"][url] = {"photos": res["photos"], "official": res["official_page"]}
    res["page"] = url
    return res


def add_photo(story: Story, image_url: str, shot: str, why: str, *, page: str = "", credit: str | None = None,
              origin: str | None = None, official: bool = False, generic: bool = False, get=None) -> dict:
    """Download a photo (credit kept, overlay parameters stripped) into media/extra/images and record it. When the
    URL is a small rendition (CDN size parameters, a thumbnail path), the biggest verified rendition of the same
    picture is saved instead (media_quality.upgrade_image)."""
    from . import media_quality
    clean = strip_overlay_params(image_url)
    cls = classify(credit or "", "", page or image_url)
    if not cls.get("blocked") and blocked_domain(clean):
        cls = classify(url=clean)
    if cls.get("blocked"):
        raise RuntimeError(f"blocked source ({credit or domain(page or clean)}): {cls['blocked']}")
    fetch = get or (lambda u: _get(u, referer=page, raw=True).content)
    if origin is None and (is_wikimedia(clean) or is_wikimedia(page)):
        origin = "commons"   # free licence; the credit names the author and the licence (nr commons gives it)
    content = fetch(clean)
    im = media_quality._open(content)
    small = list(im.size)
    up = media_quality.upgrade_image(clean, content, fetch)
    hq = None
    if up:
        hq, content, im = strip_overlay_params(up["url"]), up["data"], up["image"]
    w, h = im.size
    if min(w, h) < int(cfg("min_photo_px", 600)):
        raise RuntimeError(f"too small ({w}x{h}); the short side must be at least {cfg('min_photo_px', 600)} px")
    d = extra_dir(story) / "images"
    d.mkdir(parents=True, exist_ok=True)
    tmp = _tmp_stem(d).with_suffix(".jpg")
    try:
        w, h = media_quality.save_image(im, content, tmp)
        with extra_txn(story) as data:
            known = next((p for pg in data["pages"].values() for p in pg.get("photos", []) if p["url"] == clean), {})
            pg = data["pages"].get(page, {})
            org = _origin(origin, official or bool(pg.get("official")), cls, "news")
            xid = _next_id(data)
            path = d / f"{xid}_{slug(shot, 24)}.jpg"
            os.replace(tmp, path)
            item = {"id": xid, "kind": "image", "path": path.relative_to(story.dir).as_posix(), "shot": shot,
                    "why": why, "credit": credit or known.get("credit") or domain(page or image_url),
                    "rights": RIGHTS[org], "origin": org, "channel": domain(page or image_url),
                    "source_url": page or clean, "image_url": clean, "caption": known.get("caption", ""),
                    "width": w, "height": h, "generic": generic, "added": now_iso()}
            if known.get("file_or_representative"):
                item["file_or_representative"] = True
            if hq:
                item.update(image_url_hq=hq, upgraded_from=f"{small[0]}x{small[1]}")
            data["items"].append(item)
        return item
    finally:
        tmp.unlink(missing_ok=True)


# ------------------------------------------------------------------ Wikimedia Commons
def _plain(text: str) -> str:
    import html
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", str(text or "")))).strip()


def commons_search(story: Story | None, query: str, n: int = 12, min_px: int | None = None, get=None) -> dict:
    """Free-licence photos on Wikimedia Commons for a person, place or thing, full size, with the author and
    licence to credit, plus one contact sheet to look at. Small files and non-photos (SVG, PDF) are left out."""
    min_px = int(min_px or cfg("commons_min_px", 1000))
    params = {"action": "query", "format": "json", "generator": "search", "gsrnamespace": 6,
              "gsrsearch": f"{query} filetype:bitmap", "gsrlimit": max(n * 2, 20), "prop": "imageinfo",
              "iiprop": "url|size|mime|extmetadata", "iiurlwidth": 480}
    fetch = get or (lambda u: _get(u, raw=True).json())
    data = fetch(f"{COMMONS_API}?{urlencode(params)}") or {}
    pages = sorted((data.get("query") or {}).get("pages", {}).values(), key=lambda p: p.get("index", 0))
    out = []
    for p in pages:
        ii = (p.get("imageinfo") or [{}])[0]
        if ii.get("mime") not in ("image/jpeg", "image/png", "image/webp"):
            continue
        w, h = int(ii.get("width") or 0), int(ii.get("height") or 0)
        if min(w, h) < min_px:
            continue
        meta = ii.get("extmetadata") or {}
        lic = _plain((meta.get("LicenseShortName") or {}).get("value")) or "see file page"
        if re.search(r"\b(NC|ND|non-?commercial|fair use)\b", lic, re.I):
            continue
        author = _plain((meta.get("Artist") or {}).get("value"))[:80] or "unknown author"
        out.append({"n": len(out) + 1, "title": p.get("title", "").removeprefix("File:"),
                    "url": str(ii.get("url") or "").split("?")[0],
                    "page": ii.get("descriptionurl"), "width": w, "height": h, "license": lic,
                    "credit": f"{author} / Wikimedia Commons ({lic})",
                    "date": _plain((meta.get("DateTimeOriginal") or {}).get("value"))[:20],
                    "description": _plain((meta.get("ImageDescription") or {}).get("value"))[:200],
                    "thumb": str(ii.get("thumburl") or "").split("?")[0]})
        if len(out) >= n:
            break
    res = {"query": query, "results": out,
           "next": "look at the sheet, then: nr add-photo <url> --page <page> --credit \"<credit>\" --shot \"...\" "
                   "--why \"...\" (people: only a photo that is clearly that person; check the date)"}
    if story is not None and out:
        from PIL import Image
        tiles, names = [], []
        for r in out:
            try:
                tiles.append((0.0, Image.open(io.BytesIO(_get(r["thumb"], raw=True).content))))
                names.append(f"#{r['n']}")
            except Exception:  # noqa: BLE001 - a missing thumbnail only leaves a gap on the sheet
                continue
        if tiles:
            sheet = extra_dir(story) / "_sheets" / f"commons_{slug(query, 30)}.jpg"
            res["sheet_to_look_at"] = str(make_sheet(tiles, sheet, title=f"Wikimedia Commons: {query}", cols=4,
                                                     tile_w=300, labels=names))
    return res


# ------------------------------------------------------------------ for media_index
def extra_items(story: Story) -> list[dict]:
    """Kept extra items (not removed, file present), ids as recorded."""
    out = []
    for x in load_extra(story).get("items", []):
        if x.get("removed") or not story.p(x["path"]).exists():
            continue
        it = {k: x.get(k) for k in ("id", "kind", "path", "shot", "why", "credit", "rights", "origin", "channel",
                                    "source_url", "published", "title", "generic", "days_after_event", "start", "end",
                                    "file_or_representative")
              if x.get(k) is not None}
        if x["kind"] == "clip":
            it.update(duration=x.get("duration"), vertical=bool(x.get("vertical")), width=x.get("width", 0),
                      height=x.get("height", 0))
            it.update({k: x[k] for k in ("kbps", "fps") if x.get(k)})
        else:
            it.update(width=x.get("width", 0), height=x.get("height", 0))
        if x.get("upgraded_from"):
            it["upgraded_from"] = x["upgraded_from"]
        out.append(it)
    return out
