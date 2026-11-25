from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
import unicodedata
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit


def utf8_console() -> None:
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            pass


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def slug(text: str, max_len: int = 48) -> str:
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
    text = re.sub(r"[^\w\s-]", " ", text)
    text = re.sub(r"[\s_-]+", "-", text).strip("-").lower()
    return text[:max_len].rstrip("-") or "story"


def read_json(path: Path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def write_json(path: Path, data) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)
    return path


def emit(data) -> None:
    """Print a tool result as JSON (what agents read)."""
    print(json.dumps(data, indent=1, ensure_ascii=False))


def domain(url: str) -> str:
    host = urlsplit(url or "").netloc.lower()
    return host[4:] if host.startswith("www.") else host


def outlet_key(url: str) -> str:
    """Publisher key used to count distinct outlets (bbc.co.uk and bbc.com count once)."""
    parts = domain(url).split(".")
    if len(parts) >= 3 and parts[-2] in ("co", "com", "org", "gov", "ac", "net", "nic") and len(parts[-1]) == 2:
        return parts[-3]
    return parts[-2] if len(parts) >= 2 else domain(url)


def fingerprint(*paths: Path, extra: str = "") -> str:
    h = hashlib.sha256(extra.encode())
    for p in paths:
        p = Path(p)
        if p.is_file():
            h.update(p.name.encode())
            h.update(p.read_bytes())
        elif p.is_dir():
            for f in sorted(x for x in p.rglob("*") if x.is_file()):
                h.update(str(f.relative_to(p)).encode())
                h.update(str(f.stat().st_size).encode())
    return h.hexdigest()[:16]


NUM_RE = re.compile(r"\d[\d,]*(?:\.\d+)?")
_UNITS = {w: i for i, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve thirteen "
                                     "fourteen fifteen sixteen seventeen eighteen nineteen".split())}
_TENS = {w: 10 * i for i, w in enumerate("_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()) if i > 1}
_SCALES = {"thousand": 10**3, "lakh": 10**5, "lakhs": 10**5, "million": 10**6, "crore": 10**7, "crores": 10**7,
           "billion": 10**9, "trillion": 10**12}


def _norm_num(n: str) -> str:
    n = n.replace(",", "").rstrip(".")
    if "." in n:
        n = n.rstrip("0").rstrip(".")
    return n


def numbers_in(text: str) -> set[str]:
    """Digits mentioned in text, normalised (1,200 -> 1200; 4.0 -> 4)."""
    return {_norm_num(m) for m in NUM_RE.findall(text or "")}


def spelled_numbers(text: str, minimum: int = 11) -> set[str]:
    """Numbers written in words ("twenty-one", "one hundred and five"). Values below `minimum` are ignored:
    small words like "two" or "one" are usually generic, not claims."""
    out, total, cur, active = set(), 0, 0, False

    def flush():
        nonlocal total, cur, active
        if active and total + cur >= minimum:
            out.add(str(total + cur))
        total, cur, active = 0, 0, False

    toks = re.findall(r"[a-z]+", (text or "").lower())
    for i, w in enumerate(toks):
        nxt = toks[i + 1] if i + 1 < len(toks) else ""
        if w in ("a", "an") and not active and (nxt == "hundred" or nxt in _SCALES):
            cur, active = 1, True  # "a hundred and eighty one" is 181, not 81
        elif w in _UNITS or w in _TENS:
            v = _UNITS.get(w, _TENS.get(w))
            extends = active and (cur % 100 == 0 or (w in _UNITS and v < 10 and cur % 10 == 0
                                                     and cur % 100 >= 20))
            if active and not extends:
                flush()
            cur, active = cur + v, True
        elif w == "hundred" and active:
            cur = max(cur, 1) * 100
        elif w == "thousand" and active:
            total += max(cur, 1) * 1000
            cur = 0
        elif w in _SCALES and active:
            # facts write "Rs 15,000 crore" / "$4.5 billion": keep the coefficient, as numbers_in() does for digits
            cur = total + cur
            total = 0
            flush()
        elif w == "and" and active:
            continue
        else:
            flush()
    flush()
    return out


def all_numbers(text: str) -> set[str]:
    return numbers_in(text) | spelled_numbers(text)


def words(text: str) -> list[str]:
    return [w for w in re.split(r"\s+", (text or "").strip()) if w]


def pid_alive(pid: int) -> bool:
    """True when a process with this id is running (on Windows via OpenProcess/GetExitCodeProcess)."""
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = ctypes.c_void_p
        k32.OpenProcess.argtypes = (ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong)
        k32.GetExitCodeProcess.argtypes = (ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong))
        k32.CloseHandle.argtypes = (ctypes.c_void_p,)
        h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return ctypes.get_last_error() == 5  # access denied: the process exists
        try:
            code = ctypes.c_ulong()
            return bool(k32.GetExitCodeProcess(h, ctypes.byref(code))) and code.value == 259  # STILL_ACTIVE
        finally:
            k32.CloseHandle(h)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _lock_owner_gone(path: Path) -> bool:
    """The lock file names a process that no longer runs (killed with taskkill /F, crashed)."""
    try:
        txt = path.read_text().strip()
        age = time.time() - path.stat().st_mtime
    except OSError:
        return False
    if not txt.isdigit():
        return age > 10  # the owner died between creating the file and writing its pid
    return not pid_alive(int(txt))


@contextmanager
def file_lock(path: Path, timeout: float = 600):
    """Cross-process lock using an exclusive lock file holding the owner's pid. A lock left behind by a
    process that is gone is broken at once; any other lock counts as stale after `timeout` seconds."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    start = time.monotonic()
    while True:
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, str(os.getpid()).encode())
            os.close(fd)
            break
        except FileExistsError:
            try:  # stale lock from a crashed process
                if time.time() - path.stat().st_mtime > timeout or _lock_owner_gone(path):
                    path.unlink(missing_ok=True)
                    continue
            except FileNotFoundError:
                continue
            except PermissionError:  # another process is replacing it right now
                pass
            if time.monotonic() - start > timeout:
                raise TimeoutError(f"lock busy: {path}")
            time.sleep(0.2)
    try:
        yield
    finally:
        path.unlink(missing_ok=True)


@contextmanager
def slot_lock(folder: Path, name: str, slots: int, wait_s: float = 3 * 3600, log=None):
    """One of `slots` machine-wide places (lock files folder/name.N.lock holding the owner's pid), so parallel
    runs share heavy stages instead of all starving each other. A place whose owner is gone is taken over at
    once. After `wait_s` without a free place the caller goes ahead anyway (never stuck)."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    start, mine, told = time.monotonic(), None, False
    while mine is None:
        for i in range(max(1, slots)):
            p = folder / f"{name}.{i}.lock"
            try:
                fd = os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(fd, str(os.getpid()).encode())
                os.close(fd)
                mine = p
                break
            except FileExistsError:
                try:
                    if _lock_owner_gone(p):
                        p.unlink(missing_ok=True)
                except (FileNotFoundError, PermissionError):
                    pass
        if mine is None:
            if time.monotonic() - start > wait_s:
                break
            if log and not told:
                log(f"waiting for a free {name} slot ({slots} at a time on this machine)")
                told = True
            time.sleep(5)
    try:
        yield
    finally:
        if mine is not None:
            mine.unlink(missing_ok=True)
