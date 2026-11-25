"""The writer's brief for one story: theme, the scout's angle, freshness, sensitivity, the ending type to use,
and what our page said recently (so reels don't all start and end the same way)."""
from __future__ import annotations

import re
import time

from .config import load_settings
from .state import Story
from .themes import story_theme
from .util import read_json

SENSITIVE = re.compile(r"\b(rape[ds]?|gang-?rape|sexual (?:assault|abuse|violence)|molest\w*|murder\w*|killed|"
                       r"deaths?|dead|lynch\w*|riots?|communal|suicide|massacre|terror\w*|stampede|child abuse)\b", re.I)
CLOSES = {  # suggested endings (the writer may pick another that fits better); questions only now and then
    "sports": ["next", "takeaway", "question", "next", "takeaway"],
    "politics": ["next", "next", "takeaway", "next", "takeaway"],
    "other": ["takeaway", "next", "takeaway", "question", "next"],
}
CLOSES.update({k: ["takeaway", "next", "takeaway", "question", "next"] for k in ("ai", "tech", "finance")})


def is_sensitive(story: Story) -> bool:
    d = read_json(story.p("dossier.json"), {}) or {}
    spec = story.spec
    text = " ".join([spec.get("title", ""), spec.get("angle", ""), d.get("headline", ""), d.get("summary", "")])
    return bool(SENSITIVE.search(text))


def close_type(story: Story) -> str:
    if is_sensitive(story):
        return "next"
    m = re.match(r"(\d+)", story.name)
    idx = int(m.group(1)) - 1 if m else 0
    seq = CLOSES.get(story_theme(story.spec), CLOSES["other"])
    return seq[idx % len(seq)]


def recent_lines(story: Story, days: float = 7, n: int = 12) -> tuple[list[str], list[str]]:
    """Hooks and outros of other recent reels (newest first)."""
    s = load_settings()
    cutoff = time.time() - days * 86400
    found = []
    for p in s.runs_dir.glob("*/stories/*/script.json"):
        if p.parent.resolve() == story.dir.resolve():
            continue
        try:
            if p.stat().st_mtime < cutoff:
                continue
        except OSError:
            continue
        found.append((p.stat().st_mtime, p))
    hooks, outros = [], []
    for _, p in sorted(found, reverse=True)[:n]:
        segs = (read_json(p, {}) or {}).get("segments") or []
        if segs:
            hooks.append(str(segs[0].get("text", "")))
            outros.append(str(segs[-1].get("text", "")))
    return hooks, outros


def publish_at(story: Story) -> str:
    """When the reel is expected to post, as an ISO timestamp in IST (+05:30): the run's start time, else now.
    Endings compare their 'next' date with it."""
    from datetime import datetime, timedelta, timezone
    ist = timezone(timedelta(hours=5, minutes=30))
    created = str((read_json(story.run_dir / "run.json", {}) or {}).get("created") or "")
    try:
        t = datetime.fromisoformat(created.replace("Z", "+00:00"))
        t = t if t.tzinfo else t.replace(tzinfo=timezone.utc)
    except ValueError:
        t = datetime.now(timezone.utc)
    return t.astimezone(ist).isoformat(timespec="seconds")


def brief(story: Story) -> dict:
    from .timeline import _fresh
    spec = story.spec
    hooks, outros = recent_lines(story)
    return {"theme": story_theme(spec), "scout_angle": spec.get("angle", ""), "why_picked": spec.get("why_picked", ""),
            "fresh": _fresh(story, 48), "sensitive": is_sensitive(story), "close_type": close_type(story),
            "publish_at": publish_at(story), "recent_hooks": hooks, "recent_outros": outros}
