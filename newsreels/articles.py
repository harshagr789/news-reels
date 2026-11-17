"""Fetching and reading full articles for one story, using news-pipeline's extractor."""
from __future__ import annotations

import json
import sys
from contextlib import redirect_stdout
from pathlib import Path

from .search import log_seen, newspipe
from .state import Story
from .util import domain, outlet_key, read_json


def research_dir(story: Story) -> Path:
    d = story.p("research")
    d.mkdir(parents=True, exist_ok=True)
    return d


def fetch(story: Story, urls: list[str], browser: bool = True) -> list[dict]:
    cfg, _, fetch_mod, http = newspipe()
    settings = cfg.load_settings()
    fetcher = http.Fetcher(settings)
    rd = research_dir(story)
    batch = len(list(rd.glob("links_*.txt"))) + 1
    links = rd / f"links_{batch:02d}.txt"
    links.write_text("\n".join(urls) + "\n", encoding="utf-8")
    log_seen(story.run_dir, [{"url": u} for u in urls], f"fetch:{story.name}")
    with redirect_stdout(sys.stderr):
        rows = fetch_mod.fetch_links(settings, fetcher, rd, links, use_browser=None if browser else False)
    out = []
    for r in rows:
        art = load_article(story, r["id"]) if r["status"] in ("ok", "thin", "pdf", "skipped") else None
        out.append({
            "id": r["id"], "url": r["url"], "status": r["status"].split(" ")[0] if not art else art_status(art),
            "outlet": art_outlet(art) if art else domain(r["url"]), "title": (art or {}).get("title", r["title"]),
            "words": (art or {}).get("word_count", r["words"]), "published": (art or {}).get("published_at"),
            "error": r["error"],
        })
    return out


def art_status(a: dict) -> str:
    if a.get("content_type") == "pdf":
        return "ok" if a.get("word_count", 0) >= 80 else "thin"
    return a.get("quality", "ok")


def art_outlet(a: dict) -> str:
    return a.get("source_name") or domain(a.get("final_url") or a.get("url", ""))


def article_files(story: Story) -> dict[str, Path]:
    d = story.p("research", "articles")
    return {p.stem.rsplit("__", 1)[-1]: p for p in sorted(d.glob("*__*.json"))} if d.exists() else {}


def load_article(story: Story, aid: str) -> dict | None:
    p = article_files(story).get(aid)
    return json.loads(p.read_text(encoding="utf-8")) if p else None


def sources(story: Story) -> list[dict]:
    out = []
    for aid, p in article_files(story).items():
        a = json.loads(p.read_text(encoding="utf-8"))
        url = a.get("final_url") or a.get("url", "")
        out.append({"id": aid, "status": art_status(a), "outlet": art_outlet(a), "outlet_key": outlet_key(url),
                    "title": a.get("title", ""), "words": a.get("word_count", 0),
                    "published": a.get("published_at"), "url": url})
    return out


def read(story: Story, aid: str, start: int = 0, chars: int = 12000) -> dict:
    a = load_article(story, aid)
    if not a:
        raise SystemExit(f"no fetched article with id {aid}; run `nr sources` to list ids")
    text = a.get("text", "")
    return {"id": aid, "outlet": art_outlet(a), "title": a.get("title", ""), "url": a.get("final_url") or a["url"],
            "published": a.get("published_at"), "authors": a.get("authors", []),
            "description": a.get("description", ""), "chars_total": len(text), "from": start,
            "text": text[start:start + chars],
            "more": start + chars < len(text)}


def story_texts(story: Story, ids: list[str]) -> dict[str, str]:
    out = {}
    for aid in ids:
        a = load_article(story, aid)
        if a:
            out[aid] = f"{a.get('title', '')}\n{a.get('description', '')}\n{a.get('text', '')}"
    return out


def write_sources_md(story: Story) -> Path:
    """A readable digest of every good source, for the scriptwriter and for humans."""
    d = read_json(story.p("dossier.json"), {}) or {}
    ids = [s["id"] for s in d.get("sources", [])] or [s["id"] for s in sources(story) if s["status"] == "ok"]
    lines = []
    for aid in ids:
        a = load_article(story, aid)
        if a:
            lines += [f"# [{aid}] {a.get('title', '')}", f"{art_outlet(a)} | {a.get('published_at') or ''} | "
                      f"{a.get('final_url') or a['url']}", "", a.get("text", ""), "", "---", ""]
    p = story.p("research", "sources.md")
    p.write_text("\n".join(lines), encoding="utf-8")
    return p
