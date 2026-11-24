"""Run a GitHub Copilot CLI agent non-interactively, with only the tools its stage needs."""
from __future__ import annotations

import os
import shutil
import subprocess
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from .config import BIN, SKILLS, load_settings


@dataclass
class AgentResult:
    returncode: int
    timed_out: bool
    session_id: str
    log: Path
    seconds: float

    @property
    def ok(self) -> bool:
        return self.returncode == 0 and not self.timed_out


def skill_text(name: str) -> str:
    return (SKILLS / name / "SKILL.md").read_text(encoding="utf-8").split("---", 2)[-1].strip()


def agent_env(extra: dict | None = None) -> dict:
    env = dict(os.environ)
    env["PATH"] = str(BIN) + os.pathsep + env.get("PATH", "")
    env["PYTHONIOENCODING"] = "utf-8"
    for k, v in (extra or {}).items():
        env[k] = str(v)
    return env


def run_agent(prompt: str, *, cwd: Path, log: Path, allow: list[str], add_dirs: list[Path] = (),
              timeout_min: float = 20, env: dict | None = None, resume: str | None = None,
              name: str = "agent", model: str | None = None, effort: str | None = None) -> AgentResult:
    """Start `copilot -p` (or resume a session with a follow-up prompt) and stream its output to `log`.
    `model`/`effort` override agents.model for this call (e.g. the clip agents use a stronger model)."""
    s = load_settings()
    exe = shutil.which(s.get("agents.cli", "copilot"))
    if not exe:
        raise RuntimeError("Copilot CLI not found on PATH (install it and sign in: `copilot`).")
    session_id = resume or str(uuid.uuid4())
    cmd = [exe, "-p", prompt, "--no-ask-user", "--no-auto-update", "--no-color", "--no-custom-instructions"]
    cmd += ["--resume", session_id] if resume else ["--session-id", session_id]
    for rule in allow:
        cmd += ["--allow-tool", rule]
    for d in add_dirs:
        cmd += ["--add-dir", str(d)]
    if model or s.get("agents.model"):
        cmd += ["--model", model or s.get("agents.model")]
    if effort:
        cmd += ["--reasoning-effort", effort]

    log.parent.mkdir(parents=True, exist_ok=True)
    start = time.monotonic()
    timed_out = False
    with open(log, "a", encoding="utf-8") as fh:
        fh.write(f"\n===== {name} {'resume' if resume else 'start'} {time.strftime('%H:%M:%S')} "
                 f"session={session_id}\n----- prompt\n{prompt}\n----- output\n")
        fh.flush()
        p = subprocess.Popen(cmd, cwd=cwd, env=agent_env(env), stdin=subprocess.DEVNULL, stdout=fh,
                             stderr=subprocess.STDOUT)
        try:
            rc = p.wait(timeout=timeout_min * 60)
        except subprocess.TimeoutExpired:
            timed_out = True
            kill_tree(p)
            rc = p.wait()
        fh.write(f"\n===== {name} exit={rc} timed_out={timed_out} {time.monotonic() - start:.0f}s\n")
    return AgentResult(rc, timed_out, session_id, log, time.monotonic() - start)


def kill_tree(p: subprocess.Popen) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True)
    else:
        p.kill()
