"""Step 4a/4b: narration with word timings. Caption text is always the script's own words; the TTS
engine only supplies timing."""
from __future__ import annotations

import asyncio
import re
import subprocess
from pathlib import Path

from .config import load_settings
from .state import Story
from .util import read_json, words, write_json


def norm(t: str) -> str:
    return re.sub(r"[^\w]+", "", t.lower())


def script_tokens(script: dict) -> list[dict]:
    out = []
    for i, g in enumerate(script["segments"]):
        for w in words(g["text"]):
            out.append({"text": w, "seg": i})
    return out


def spoken_text(script: dict) -> str:
    return " ".join(g["text"].strip() for g in script["segments"])


# ------------------------------------------------------------------ engines
async def _edge(text: str, voice: str, rate: str, out: Path) -> list[dict]:
    import edge_tts
    com = edge_tts.Communicate(text, voice, rate=rate, boundary="WordBoundary")
    bounds = []
    with open(out, "wb") as f:
        async for ch in com.stream():
            if ch["type"] == "audio":
                f.write(ch["data"])
            elif ch["type"] == "WordBoundary":
                st = ch["offset"] / 1e7
                bounds.append({"text": ch["text"], "start": st, "end": st + ch["duration"] / 1e7})
    return bounds


def _sapi(text: str, out_wav: Path) -> None:
    ps = ("Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
          f"$s.SetOutputToWaveFile('{out_wav}'); $s.Speak([Console]::In.ReadToEnd()); $s.Dispose()")
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], input=text, text=True, check=True,
                   capture_output=True)


# ------------------------------------------------------------------ alignment
def align(tokens: list[dict], bounds: list[dict], duration: float) -> list[dict]:
    """Give every script token a start/end from the engine's word boundaries.

    All boundary words are joined into one normalised character stream; each script token is found in
    order, starting at the current position or at the start of an upcoming engine word. That handles
    words the engine split ("high-speed" -> "high" "speed"), merged, or skipped. Tokens that are not
    found are interpolated between their neighbours."""
    stream, owner, starts = [], [], set()
    for k, b in enumerate(bounds):
        nb = norm(b["text"])
        starts.add(len(stream))
        stream.extend(nb)
        owner.extend([k] * len(nb))
    S = "".join(stream)
    p = 0
    timed = [dict(t, start=None, end=None) for t in tokens]
    for t in timed:
        nt = norm(t["text"])
        if not nt:
            continue
        cands = [p] + sorted(q for q in starts if p < q <= p + 40)
        for q in cands:
            if S.startswith(nt, q):
                t["start"] = bounds[owner[q]]["start"]
                t["end"] = bounds[owner[q + len(nt) - 1]]["end"]
                p = q + len(nt)
                break
    # interpolate gaps
    n = len(timed)
    i = 0
    while i < n:
        if timed[i]["start"] is not None:
            i += 1
            continue
        a = i
        while i < n and timed[i]["start"] is None:
            i += 1
        left = timed[a - 1]["end"] if a > 0 else 0.0
        right = timed[i]["start"] if i < n else duration
        step = max(right - left, 0.01) / (i - a)
        for m in range(a, i):
            timed[m]["start"] = left + step * (m - a)
            timed[m]["end"] = left + step * (m - a + 1)
    for prev, nxt in zip(timed, timed[1:]):  # keep order; words that share one engine word split its time
        if nxt["start"] < prev["start"]:
            nxt["start"] = prev["start"]
        if nxt["start"] == prev["start"]:
            mid = (prev["start"] + prev["end"]) / 2
            prev["end"], nxt["start"] = mid, mid
    return [{"text": t["text"], "seg": t["seg"], "start": round(t["start"], 3), "end": round(max(t["end"],
             t["start"] + 0.05), 3)} for t in timed]


def caption_chunks(ws: list[dict], max_words: int = 3, max_chars: int = 20, gap_hold: float = 0.6) -> list[dict]:
    chunks, cur = [], []
    for w in ws:
        if cur and (len(cur) >= max_words or w["seg"] != cur[-1]["seg"]
                    or len(" ".join(x["text"] for x in cur + [w])) > max_chars):
            chunks.append(cur)
            cur = []
        cur.append(w)
        if re.search(r"[.,!?;:]$", w["text"]):
            chunks.append(cur)
            cur = []
    if cur:
        chunks.append(cur)
    out = []
    for i, c in enumerate(chunks):
        end = c[-1]["end"]
        nxt = chunks[i + 1][0]["start"] if i + 1 < len(chunks) else None
        end = nxt if nxt is not None and nxt - end < gap_hold else end + 0.25
        out.append({"start": c[0]["start"], "end": round(end, 3), "seg": c[0]["seg"],
                    "words": [{"text": w["text"], "start": w["start"], "end": w["end"]} for w in c]})
    return out


# ------------------------------------------------------------------ media helpers
def ffprobe_duration(path: Path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                          str(path)], capture_output=True, text=True, check=True).stdout.strip()
    return float(out)


def loudnorm(src: Path, dst: Path, lufs: float) -> None:
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(src), "-af",
                    f"loudnorm=I={lufs}:TP=-1.5:LRA=11", "-ar", "48000", "-ac", "2", str(dst)], check=True)


def measure(script: dict) -> float:
    """Synthesize the narration to a temp file and return its length in seconds (for the script loop)."""
    import tempfile
    s = load_settings()
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "probe.mp3"
        if s.get("voice.provider", "edge") == "edge":
            asyncio.run(_edge(spoken_text(script), s.get("voice.voice"), s.get("voice.rate", "+0%"), out))
        else:
            out = Path(td) / "probe.wav"
            _sapi(spoken_text(script), out)
        return ffprobe_duration(out)


# ------------------------------------------------------------------ stage
def make_voice(story: Story) -> dict:
    s = load_settings()
    script = read_json(story.p("script.json"))
    text = spoken_text(script)
    ad = story.p("audio")
    ad.mkdir(parents=True, exist_ok=True)
    provider = s.get("voice.provider", "edge")
    raw = ad / ("voice_raw.mp3" if provider == "edge" else "voice_raw.wav")
    bounds = []
    if provider == "edge":
        try:
            bounds = asyncio.run(_edge(text, s.get("voice.voice"), s.get("voice.rate", "+0%"), raw))
        except Exception as e:  # noqa: BLE001
            provider, raw = f"sapi (edge failed: {str(e)[:120]})", ad / "voice_raw.wav"
    if not bounds:
        _sapi(text, raw)
    final = ad / "voiceover.wav"
    loudnorm(raw, final, float(s.get("voice.loudness_lufs", -14)))
    dur = ffprobe_duration(final)
    ws = align(script_tokens(script), bounds, dur) if bounds else _even(script_tokens(script), dur)
    data = {"audio": "audio/voiceover.wav", "duration": round(dur, 3), "provider": provider,
            "voice": s.get("voice.voice") if provider == "edge" else "sapi", "words": ws,
            "matched_words": sum(1 for _ in bounds)}
    write_json(ad / "words.json", data)
    return {"duration": round(dur, 2), "words": len(ws), "provider": provider}


def _even(tokens: list[dict], duration: float) -> list[dict]:
    """No engine timings (offline voice): spread words by character length."""
    total = sum(len(t["text"]) + 1 for t in tokens) or 1
    t0, out = 0.15, []
    span = max(duration - 0.3, 1)
    for t in tokens:
        d = span * (len(t["text"]) + 1) / total
        out.append({"text": t["text"], "seg": t["seg"], "start": round(t0, 3), "end": round(t0 + d, 3)})
        t0 += d
    return out
