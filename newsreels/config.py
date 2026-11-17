from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
SKILLS = ROOT / ".github" / "skills"
BIN = ROOT / "bin"


@dataclass
class Settings:
    raw: dict

    def __getitem__(self, key):
        return self.raw[key]

    def get(self, dotted: str, default=None):
        cur = self.raw
        for part in dotted.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return default
            cur = cur[part]
        return cur

    def path(self, key: str) -> Path:
        p = Path(os.path.expandvars(str(self.raw["paths"][key])))
        return p if p.is_absolute() else ROOT / p

    @property
    def runs_dir(self) -> Path:
        return self.path("runs")


_cache: Settings | None = None


def load_settings(path: Path | None = None) -> Settings:
    global _cache
    if path is None and _cache is not None:
        return _cache
    path = Path(path or os.environ.get("NEWSREELS_SETTINGS") or ROOT / "config" / "settings.yaml")
    s = Settings(yaml.safe_load(path.read_text(encoding="utf-8")) or {})
    if path == ROOT / "config" / "settings.yaml" or "NEWSREELS_SETTINGS" in os.environ:
        _cache = s
    return s
