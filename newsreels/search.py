"""Finding articles: GDELT (thousands of outlets), the news-pipeline feeds, and optionally Bing News
through news-media-agent's browser tool. Every URL ever shown is logged so later checks can confirm
that agents only use links they actually found."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from contextlib import redirect_stdout
from pathlib import Path
from urllib.parse import quote

import requests

from .config import load_settings
from .util import domain, file_lock, read_json, write_json

GDELT = "https://api.gdeltproject.org/api/v2/doc/doc"
UA = "news-reels/0.1 (+research tool)"


# ------------------------------------------------------------------ news-pipeline as a library
def newspipe():
    """Import news-pipeline modules (added to sys.path from settings)."""
    root = str(load_settings().path("news_pipeline"))
    if root not in sys.path:
        sys.path.insert(0, root)
    import newspipe.config as cfg  # noqa: E402
    import newspipe.discover as disc  # noqa: E402
    import newspipe.fetch as fetch  # noqa: E402
    import newspipe.http as http  # noqa: E402
    return cfg, disc, fetch, http


def norm_url(url: str) -> str:
    _, disc, _, _ = newspipe()
    return disc.normalize_url(url)


def article_id(url: str) -> str:
    _, disc, _, _ = newspipe()
    return disc.article_id(url)


# ------------------------------------------------------------------ seen-URL log
def log_seen(run_dir: Path, rows: list[dict], via: str) -> None:
    p = run_dir / "_search" / "seen.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps({"url": r["url"], "title": r.get("title", ""), "via": via}, ensure_ascii=False) + "\n")


def seen_urls(run_dir: Path) -> set[str]:
    p = run_dir / "_search" / "seen.jsonl"
    if not p.exists():
        return set()
    out = set()
    for ln in p.read_text(encoding="utf-8").splitlines():
        if ln.strip():
            out.add(norm_url(json.loads(ln)["url"]))
    return out


# ------------------------------------------------------------------ GDELT
def gdelt_query(q: str) -> str:
    q = q.strip()
    if "sourcelang:" not in q:
        q += " sourcelang:english"
    return q


def gdelt_search(query: str, since: str = "2d", n: int = 25) -> list[dict]:
    """One polite GDELT request. GDELT often rate-limits shared IPs; then it cools down for a while so
    parallel agents don't all wait on it."""
    s = load_settings()
    gap = float(s.get("search.gdelt_min_interval_s", 5.5))
    locks = s.runs_dir / ".locks"
    stamp, cool = locks / "gdelt.last", locks / "gdelt.cooldown"
    if cool.exists() and float(cool.read_text() or 0) > time.time():
        raise RuntimeError("GDELT is rate-limiting this network; cooling down (other engines still work)")
    params = {"query": gdelt_query(query), "mode": "artlist", "format": "json", "maxrecords": str(min(n, 250)),
              "timespan": since, "sort": "hybridrel"}
    with file_lock(locks / "gdelt.lock", timeout=300):
        prev = float(stamp.read_text()) if stamp.exists() else 0.0
        wait = prev + gap - time.time()
        if wait > 0:
            time.sleep(wait)
        try:
            r = requests.get(GDELT, params=params, headers={"User-Agent": UA}, timeout=25)
        finally:
            stamp.parent.mkdir(parents=True, exist_ok=True)
            stamp.write_text(str(time.time()))
    body = r.text.strip()
    if r.status_code == 429 or body.startswith("Please limit"):
        cool.write_text(str(time.time() + float(s.get("search.gdelt_cooldown_s", 180))))
        raise RuntimeError("GDELT rate limited")
    if not body.startswith("{"):
        # GDELT explains bad queries in plain text (too short words, bad OR syntax...)
        raise ValueError(f"GDELT: {body[:200]}")
    data = json.loads(body) if body else {}
    out = []
    for a in data.get("articles", []):
        seen = a.get("seendate", "")
        when = f"{seen[0:4]}-{seen[4:6]}-{seen[6:8]} {seen[9:11]}:{seen[11:13]}" if len(seen) >= 13 else ""
        out.append({"title": a.get("title", "").strip(), "url": a.get("url", ""), "outlet": a.get("domain")
                    or domain(a.get("url", "")), "when": when, "country": a.get("sourcecountry", ""),
                    "language": a.get("language", ""), "via": "gdelt"})
    return out


# ------------------------------------------------------------------ feeds (news-pipeline)
def discover_feeds(out_dir: Path, since: str = "1d") -> list[dict]:
    cfg, disc, _, http = newspipe()
    settings = cfg.load_settings()
    fetcher = http.Fetcher(settings)
    out_dir.mkdir(parents=True, exist_ok=True)
    with redirect_stdout(sys.stderr):
        items = disc.discover(settings, fetcher, out_dir, None, None, since, None)
    return [{"title": i["title"], "url": i["url"], "outlet": i.get("source_name") or domain(i["url"]),
             "when": (i.get("published") or "")[:16].replace("T", " "), "summary": i.get("summary", "")[:200],
             "via": "feed"} for i in items]


def feed_matches(run_dir: Path, query: str, n: int = 15) -> list[dict]:
    rows = read_json(run_dir / "_scout" / "feeds.json", []) or []
    terms = [t for t in re.findall(r"\w+", query.lower()) if len(t) > 2 and t not in ("sourcelang", "english")]
    if not terms:
        return []
    scored = []
    for r in rows:
        text = f"{r['title']} {r.get('summary', '')}".lower()
        hits = sum(1 for t in terms if re.search(rf"\b{re.escape(t)}", text))
        if hits >= max(1, min(2, len(terms))):
            scored.append((hits, r))
    scored.sort(key=lambda x: -x[0])
    return [r for _, r in scored[:n]]


# ------------------------------------------------------------------ Bing News via news-media-agent
def bing_search(query: str, n: int, profile: Path) -> list[dict]:
    s = load_settings()
    tools = s.path("news_media_agent") / "tools.py"
    env = dict(os.environ, NEWSMEDIA_PROFILE=str(profile), PYTHONIOENCODING="utf-8")
    p = subprocess.run([s.get("paths.media_python", "python"), str(tools), "news", query, "--n", str(n)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=180)
    if p.returncode != 0:
        raise RuntimeError(f"bing search failed: {(p.stderr or p.stdout).strip()[-300:]}")
    rows = json.loads(p.stdout[p.stdout.index("["):])
    return [{"title": r["title"], "url": r["url"], "outlet": r.get("source") or domain(r["url"]), "when": "",
             "via": "bing"} for r in rows]


def search(run_dir: Path, query: str, since: str | None = None, n: int | None = None,
           engines: tuple[str, ...] | None = None, profile: Path | None = None) -> dict:
    s = load_settings()
    since = since or s.get("search.since", "2d")
    n = n or int(s.get("search.max_results", 25))
    engines = engines or tuple(s.get("search.engines", ["bing", "gdelt", "feeds"]))
    rows, errors = [], []
    for eng in engines:
        try:
            if eng == "gdelt":
                rows += gdelt_search(query, since, n)
            elif eng == "feeds":
                rows += feed_matches(run_dir, query, n)
            elif eng == "bing":
                rows += bing_search(query, min(n, 15), profile or run_dir / "_profiles" / "bing")
        except Exception as e:  # noqa: BLE001
            errors.append(f"{eng}: {e}")
    seen, out = set(), []
    for r in rows:
        if not r["url"]:
            continue
        key = norm_url(r["url"])
        tkey = re.sub(r"\W+", " ", r["title"].lower()).strip()
        if key in seen or (tkey and tkey in seen):
            continue
        seen.update({key, tkey})
        out.append(r)
    log_seen(run_dir, out, f"search:{query}")
    for i, r in enumerate(out, 1):
        r["n"] = i
    return {"query": query, "since": since, "results": out, "errors": errors}


def gdelt_url_for_humans(query: str, since: str) -> str:
    return f"{GDELT}?query={quote(gdelt_query(query))}&mode=artlist&timespan={since}"


def save_feeds(run_dir: Path, since: str) -> list[dict]:
    rows = discover_feeds(run_dir / "_scout" / "feeds", since)
    write_json(run_dir / "_scout" / "feeds.json", rows)
    log_seen(run_dir, rows, "feeds")
    return rows
