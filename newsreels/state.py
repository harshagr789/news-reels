"""Run and story folders, and per-story stage state (state.json)."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from .util import now_iso, read_json, write_json


@dataclass
class Story:
    dir: Path

    @property
    def run_dir(self) -> Path:
        return self.dir.parent.parent

    @property
    def name(self) -> str:
        return self.dir.name

    def p(self, *parts: str) -> Path:
        return self.dir.joinpath(*parts)

    @property
    def spec(self) -> dict:
        return read_json(self.p("story.json"), {}) or {}

    # --- state
    def state(self) -> dict:
        return read_json(self.p("state.json"), {"stages": {}}) or {"stages": {}}

    def stage(self, name: str) -> dict:
        return self.state()["stages"].get(name, {})

    def set_stage(self, name: str, **kw) -> dict:
        st = self.state()
        cur = st["stages"].setdefault(name, {})
        cur.update(kw)
        cur["updated"] = now_iso()
        st["status"] = kw.get("story_status", st.get("status", "active"))
        write_json(self.p("state.json"), st)
        return cur

    def set_status(self, status: str, reason: str = "") -> None:
        st = self.state()
        st["status"] = status
        if reason:
            st["reason"] = reason
        write_json(self.p("state.json"), st)

    @property
    def status(self) -> str:
        return self.state().get("status", "active")


def story_from_env_or_cwd() -> Story:
    env = os.environ.get("NEWSREELS_STORY")
    d = Path(env) if env else Path.cwd()
    while d != d.parent:
        if (d / "story.json").exists():
            return Story(d)
        d = d.parent
    raise SystemExit("Not inside a story folder (set NEWSREELS_STORY or cd into runs/<run>/stories/<story>).")


def run_from_env_or_cwd() -> Path:
    env = os.environ.get("NEWSREELS_RUN")
    if env:
        return Path(env)
    d = Path.cwd()
    while d != d.parent:
        if (d / "run.json").exists():
            return d
        d = d.parent
    raise SystemExit("Not inside a run folder (set NEWSREELS_RUN).")
