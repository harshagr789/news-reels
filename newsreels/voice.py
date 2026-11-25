"""Step 4a/4b: narration with word timings. Caption text is always the script's own words; the TTS
engine only supplies timing.

Providers: `elevenlabs` (ElevenLabs API, one take via /with-timestamps; word timing from the engine's character
alignment, Whisper only checks what is heard; one retry with another seed when the listening check finds a
serious problem; a ready-made take can be dropped in as audio/voice_external.*), `kokoro` (open-source Kokoro
model run locally; whole script in one take, word timing from Whisper), `sarvam` (Bulbul via api.sarvam.ai; one
request per script segment, word timing from an offline alignment), `edge` (Edge neural voices with engine word
boundaries), `sapi` (offline)."""
from __future__ import annotations

import asyncio
import base64
import difflib
import hashlib
import json
import os
import re
import subprocess
import threading
import time
import zipfile
from pathlib import Path

import requests

from .config import load_settings
from .state import Story
from .util import read_json, words, write_json

SARVAM_URL = "https://api.sarvam.ai/text-to-speech"
VOSK_MODEL = "vosk-model-small-en-us-0.15"
VOSK_URL = f"https://alphacephei.com/vosk/models/{VOSK_MODEL}.zip"
NUMBER_WORDS = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
                "sixteen seventeen eighteen nineteen twenty thirty forty fifty sixty seventy eighty ninety hundred "
                "thousand million billion lakh crore point percent per cent and dollars rupees").split()


class TTSError(RuntimeError):
    pass


def norm(t: str) -> str:
    return re.sub(r"[^\w]+", "", t.lower())


def script_tokens(script: dict) -> list[dict]:
    out = []
    for i, g in enumerate(script["segments"]):
        for w in words(g["text"]):
            out.append({"text": w, "seg": i})
    return out


def spoken_text(script: dict, provider: str | None = None) -> str:
    return tts_text(" ".join(g["text"].strip() for g in script["segments"]), provider)


def script_hash(script: dict) -> str:
    """Identifies a script version (delivery.json and cached takes refer to it)."""
    texts = [g["text"] for g in script["segments"]]
    return hashlib.sha1(json.dumps(texts, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]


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


# ------------------------------------------------------------------ ElevenLabs
ELEVENLABS_URL = "https://api.elevenlabs.io/v1/text-to-speech/{voice}/with-timestamps"
SEED_MAX = 4294967295
TONES = ("serious", "upbeat", "urgent", "warm", "neutral")


def elevenlabs_config() -> dict:
    cfg = {"voice_id": "eUKPwd15VeaPJ9bDZ6iM", "voice_name": "Adarsh - Calm, Captivating and Versatile",
           "model": "eleven_v4", "stability": 0.45, "similarity_boost": 0.75, "style": 0.0, "speed": 1.0,
           "output_format": "mp3_44100_128", "pronunciations": "config/pronunciations.elevenlabs.yaml",
           "tone_tags": {"serious": "[serious]", "upbeat": "[upbeat]", "urgent": "[urgent]", "warm": "[warm]",
                         "neutral": ""},
           "estimate": {"eleven_v4": {"wps": 2.9, "sentence_pause_s": 0.45, "comma_pause_s": 0.12},
                        "eleven_multilingual_v2": {"wps": 2.43, "sentence_pause_s": 0.95, "comma_pause_s": 0.45}}}
    cfg.update(load_settings().get("voice.elevenlabs", {}) or {})
    return cfg


def expressive_model(model: str) -> bool:
    """Eleven v3/v4: audio tags like [serious] are performed (not read), no style/speed settings."""
    return str(model).startswith(("eleven_v3", "eleven_v4"))


def inline_ipa_model(model: str) -> bool:
    """Eleven v4 reads IPA written between slashes (/rəˈheːdʒɑː/); older models would spell it out."""
    return str(model).startswith("eleven_v4")


def voice_settings(cfg: dict) -> dict:
    vs = {"stability": float(cfg["stability"]), "similarity_boost": float(cfg["similarity_boost"])}
    if not expressive_model(cfg["model"]):
        vs.update(style=float(cfg.get("style", 0.0)), speed=float(cfg.get("speed", 1.0)))
    return vs


def take_seed(text: str, take: int = 0) -> int:
    """Deterministic seed per narration text; another take (retry) gets another seed."""
    base = int(hashlib.sha1(text.encode("utf-8")).hexdigest()[:8], 16)
    return (base + take * 7919) % SEED_MAX


def _elevenlabs_key() -> str:
    key = os.environ.get("ELEVENLABS_API_KEY", "").strip()
    if not key and os.name == "nt":  # set with `setx` after this terminal started
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
                key = str(winreg.QueryValueEx(k, "ELEVENLABS_API_KEY")[0]).strip()
        except OSError:
            key = ""
    return key


def elevenlabs_take(text: str, cache_dir: Path, seed: int | None = None, script_id: str = "",
                    cfg: dict | None = None) -> dict:
    """One take of `text` (the exact TTS input incl. tone tag/IPA) with its character alignment. Cached by
    (voice, model, settings, seed, text, pronunciation table), so repeating a stage never pays twice.
    Returns {"audio": mp3 path, "meta": json path, "alignment", "duration", "seed", "cached"}."""
    cfg = cfg or elevenlabs_config()
    seed = take_seed(text) if seed is None else int(seed)
    vs = voice_settings(cfg)
    ident = json.dumps([cfg["voice_id"], cfg["model"], vs, seed, text, pronunciation_version("elevenlabs"),
                        cfg.get("output_format", "mp3_44100_128")], ensure_ascii=False)
    h = hashlib.sha1(ident.encode("utf-8")).hexdigest()[:16]
    p, mp = cache_dir / f"elevenlabs_{h}.mp3", cache_dir / f"elevenlabs_{h}.json"
    if p.exists() and mp.exists():
        meta = read_json(mp, {}) or {}
        if meta.get("alignment"):
            return {"audio": p, "meta": mp, "alignment": meta["alignment"], "duration": meta.get("duration"),
                    "seed": seed, "cached": True}
    key = _elevenlabs_key()
    if not key:
        raise TTSError("ELEVENLABS_API_KEY is not set (run: setx ELEVENLABS_API_KEY \"<key>\")")
    body = {"text": text, "model_id": cfg["model"], "voice_settings": vs, "seed": seed}
    for attempt in range(3):
        try:
            r = requests.post(ELEVENLABS_URL.format(voice=cfg["voice_id"]), json=body, timeout=180,
                              params={"output_format": cfg.get("output_format", "mp3_44100_128")},
                              headers={"xi-api-key": key, "Content-Type": "application/json"})
        except requests.RequestException as e:
            if attempt == 2:
                raise TTSError(f"ElevenLabs unreachable: {e}") from e
            time.sleep(2 * (attempt + 1))
            continue
        if r.status_code == 200:
            try:
                d = r.json()
                audio = base64.b64decode(d["audio_base64"])
            except (ValueError, KeyError, TypeError) as e:
                raise TTSError(f"ElevenLabs returned no audio: {str(e)[:100]}") from e
            al = d.get("alignment") or d.get("normalized_alignment") or {}
            cache_dir.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(".part")
            tmp.write_bytes(audio)
            os.replace(tmp, p)
            try:
                dur = ffprobe_duration(p)
            except Exception:  # noqa: BLE001
                ends = al.get("character_end_times_seconds") or [0.0]
                dur = float(ends[-1])
            hdr = getattr(r, "headers", {}) or {}
            write_json(mp, {"text": text, "model": cfg["model"], "voice_id": cfg["voice_id"], "voice_settings": vs,
                            "seed": seed, "pronunciations": pronunciation_version("elevenlabs"),
                            "script_hash": script_id, "duration": round(dur, 3),
                            "request_id": hdr.get("request-id"), "character_cost": hdr.get("character-cost"),
                            "alignment": al})
            return {"audio": p, "meta": mp, "alignment": al, "duration": round(dur, 3), "seed": seed,
                    "cached": False}
        if r.status_code in (429, 500, 502, 503) and attempt < 2:
            time.sleep(5 * (attempt + 1))
            continue
        raise TTSError(f"ElevenLabs HTTP {r.status_code}: {r.text[:200]}")
    raise TTSError("ElevenLabs failed after retries")


def elevenlabs_audio(text: str, cache_dir: Path) -> Path:
    """The whole narration in one take with the configured ElevenLabs voice (default seed)."""
    return elevenlabs_take(text, cache_dir)["audio"]


def cached_take_duration(script: dict, cache_dir: Path | None, cfg: dict | None = None) -> float | None:
    """Real length of an ElevenLabs take already paid for this script version (same voice and model)."""
    if not cache_dir or not cache_dir.exists():
        return None
    cfg = cfg or elevenlabs_config()
    sid = script_hash(script)
    for mp in sorted(cache_dir.glob("elevenlabs_*.json"), key=lambda x: -x.stat().st_mtime):
        meta = read_json(mp, {}) or {}
        if meta.get("script_hash") == sid and meta.get("model") == cfg["model"] \
                and meta.get("voice_id") == cfg["voice_id"] and meta.get("duration"):
            return float(meta["duration"])
    return None


def estimate_seconds(script: dict, cfg: dict | None = None) -> float:
    """Spoken length estimated from the text (no take is paid for): spoken words / words-per-second plus pauses
    at full stops and commas, calibrated per model in voice.elevenlabs.estimate."""
    cfg = cfg or elevenlabs_config()
    est = cfg.get("estimate") or {}
    c = est.get(cfg["model"]) or est.get("default") or {"wps": 2.6, "sentence_pause_s": 0.6, "comma_pause_s": 0.2}
    text = speakable(" ".join(g["text"].strip() for g in script["segments"]),
                     keep_dash=expressive_model(cfg["model"]))
    toks = text.split()
    n = sum(_spoken_word_count(t) for t in toks)
    stops = sum(1 for t in toks[:-1] if re.search(r"[.!?]['\"\u2019\u201d)]*$", t))
    commas = sum(1 for t in toks[:-1] if re.search(r"[,;:]['\"\u2019\u201d)]*$", t)) + text.count("\u2014")
    return round(n / float(c["wps"]) + stops * float(c["sentence_pause_s"])
                 + commas * float(c["comma_pause_s"]) + 0.25, 2)


def _spoken_word_count(tok: str) -> int:
    if not re.search(r"\w", tok):
        return 0
    nums = re.findall(r"\d+", tok)
    if not nums:
        return 1
    n = 0
    for d in nums:
        v = int(d)
        if len(d) == 4 and 1900 <= v <= 2099:
            n += 2  # "twenty twenty-six"
        else:
            n += len(_int_words(v).split())
    return n + (1 if re.search(r"[A-Za-z]", tok) else 0)


# ------------------------------------------------------------------ delivery (performance text from the director)
def _delivery_problems(script: dict, delivery: dict) -> list[str]:
    """Local copy of the delivery.json rules (validate.delivery_problems is the gate; this keeps the voice stage
    safe on its own): same words in the same order, at most one CAPS word per segment and 3 per reel, no tags,
    one '...' per reel, '?' only where the script asks."""
    out = []
    segs, dsegs = script.get("segments") or [], delivery.get("segments")
    if not isinstance(dsegs, list) or len(dsegs) != len(segs):
        return [f"delivery has {len(dsegs) if isinstance(dsegs, list) else 0} segments, the script {len(segs)}"]
    if delivery.get("tone", "neutral") not in TONES:
        out.append(f"unknown tone {delivery.get('tone')!r}")
    caps_total, ellipses = 0, 0
    for i, (g, d) in enumerate(zip(segs, dsegs)):
        t = str((d or {}).get("text") or "") if isinstance(d, dict) else ""
        if isinstance(d, dict) and d.get("seg", i) != i:
            out.append(f"segment {i}: out of order")
        a = [norm(w) for w in words(g["text"]) if norm(w)]
        b = [norm(w) for w in words(t) if norm(w)]
        if a != b:
            out.append(f"segment {i}: words differ from the script")
        if re.search(r"[\[\]<>]", t):
            out.append(f"segment {i}: tags are not allowed in the text")
        src_caps = {w.strip(".,!?;:'\"\u2019\u201c\u201d\u2014") for w in words(g["text"])}
        caps = [w for w in (x.strip(".,!?;:'\"\u2019\u201c\u201d\u2014") for x in words(t))
                if len(re.sub(r"[^A-Za-z]", "", w)) >= 2 and w.isupper() and w not in src_caps]
        if len(caps) > 1:
            out.append(f"segment {i}: more than one CAPS word ({', '.join(caps)})")
        caps_total += len(caps)
        ellipses += t.count("...") + t.count("\u2026")
        if "?" in t and "?" not in g["text"]:
            out.append(f"segment {i}: '?' added")
    if caps_total > 3:
        out.append(f"{caps_total} CAPS words (max 3 per reel)")
    if ellipses > 1:
        out.append(f"{ellipses} ellipses (max 1 per reel)")
    names = delivery.get("names", {})
    if names is not None and not (isinstance(names, dict) and all(isinstance(v, str) for v in names.values())):
        out.append("names must map a name to an IPA string")
    return out


def load_delivery(ad: Path, script: dict) -> tuple[dict | None, str]:
    """audio/delivery.json when it belongs to this script version and keeps its words; else (None, why)."""
    p = ad / "delivery.json"
    if not p.exists():
        return None, ""
    d = read_json(p, None)
    if not isinstance(d, dict):
        return None, "delivery.json unreadable; used the script's text"
    if d.get("script_hash") != script_hash(script):
        return None, "delivery.json belongs to another script version; used the script's text"
    try:
        from .validate import delivery_problems
    except ImportError:
        delivery_problems = _delivery_problems
    try:
        probs = list(delivery_problems(script, d) or [])
    except Exception as e:  # noqa: BLE001
        probs = [f"check failed: {str(e)[:80]}"]
    if probs:
        return None, "delivery.json rejected (" + "; ".join(probs[:3]) + "); used the script's text"
    return d, ""


def elevenlabs_tts_text(seg_texts: list[str], cfg: dict | None = None, tone: str | None = None,
                        names: dict | None = None) -> str:
    """The exact text sent to ElevenLabs: speakable forms, the ElevenLabs pronunciation table (IPA only on v4),
    and one tone tag at the start on models that perform tags."""
    cfg = cfg or elevenlabs_config()
    body = " ".join(x for x in (tts_text(t.strip(), "elevenlabs", cfg["model"], names) for t in seg_texts) if x)
    tag = str((cfg.get("tone_tags") or {}).get(tone or "neutral") or "") if expressive_model(cfg["model"]) else ""
    return f"{tag} {body}" if tag else body


# ------------------------------------------------------------------ engine timing + listening check
def engine_words(alignment: dict) -> list[dict]:
    """Words of the TTS text with times from ElevenLabs' character alignment. Audio tags ([serious]) are
    skipped; punctuation-only tokens ("—") ride on the previous word."""
    chars = alignment.get("characters") or []
    st = alignment.get("character_start_times_seconds") or []
    en = alignment.get("character_end_times_seconds") or []
    out: list[dict] = []
    cur: dict | None = None
    depth = 0

    def flush():
        nonlocal cur
        if cur is not None:
            if cur["start"] is not None:
                out.append({"text": cur["text"], "start": round(cur["start"], 3), "end": round(cur["end"], 3)})
            elif out:
                out[-1]["text"] += cur["text"]
        cur = None

    for c, s, e in zip(chars, st, en):
        if c == "[":
            flush()
            depth += 1
            continue
        if depth:
            depth -= (c == "]")
            continue
        if c.isspace():
            flush()
            continue
        if cur is None:
            cur = {"text": "", "start": None, "end": None}
        cur["text"] += c
        if c.isalnum():
            if cur["start"] is None:
                cur["start"] = float(s)
            cur["end"] = float(e)
    flush()
    return out


def map_tokens(tokens: list[dict], tts_words: list[dict], duration: float) -> list[dict]:
    """Script tokens timed from the engine's words although the TTS text differs (numbers spoken out,
    respellings, IPA, CAPS, tags, punctuation). Equal words (after normalising) are anchors; a run of script
    tokens without an equal partner takes the time of the TTS words in its place, split by length; tokens with
    no TTS counterpart sit between their neighbours."""
    a = [norm(t["text"]) for t in tokens]
    b = [norm(w["text"]) for w in tts_words]
    times: list[tuple[float, float] | None] = [None] * len(tokens)
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "equal":
            for k in range(i2 - i1):
                w = tts_words[j1 + k]
                times[i1 + k] = (w["start"], w["end"])
        elif op == "replace":
            s0, e0 = tts_words[j1]["start"], tts_words[j2 - 1]["end"]
            weights = [len(a[i]) + 1 for i in range(i1, i2)]
            tot, t = sum(weights), s0
            for i, wgt in zip(range(i1, i2), weights):
                d = (e0 - s0) * wgt / tot
                times[i] = (t, t + d)
                t += d
    timed = [dict(t, start=None if x is None else x[0], end=None if x is None else x[1]) for t, x in zip(tokens, times)]
    n, i = len(timed), 0
    while i < n:
        if timed[i]["start"] is not None:
            i += 1
            continue
        j = i
        while j < n and timed[j]["start"] is None:
            j += 1
        left = timed[i - 1]["end"] if i > 0 else 0.0
        right = timed[j]["start"] if j < n else max(duration, left)
        step = max(right - left, 0.0) / (j - i)
        for m in range(i, j):
            timed[m]["start"], timed[m]["end"] = left + step * (m - i), left + step * (m - i + 1)
        i = j
    for prev, nxt in zip(timed, timed[1:]):
        if nxt["start"] < prev["start"]:
            nxt["start"] = prev["start"]
    return [{"text": t["text"], "seg": t["seg"], "start": round(t["start"], 3),
             "end": round(min(max(t["end"], t["start"] + 0.05), max(duration, t["start"] + 0.05)), 3)} for t in timed]


_NAME_STOP = set("""the a an and but so now it its this that these those there here then when what why how who
where which while with without after before during since until into onto over under about above below for from
of on in at by to as if or nor yet also still just even only next last first today tomorrow yesterday tonight
he she they we you i his her their our your my him them us me one two three four five six seven eight nine ten
monday tuesday wednesday thursday friday saturday sunday january february march april may june july august
september october november december mr mrs ms dr sir shri""".split())


def name_tokens(script: dict) -> list[str]:
    """Proper nouns of the script (capitalised words, not initialisms or common sentence starters)."""
    out = []
    for g in script["segments"]:
        for w in words(g["text"]):
            core = re.sub(r"['\u2019]s$", "", w.strip(".,!?;:\"'\u2019\u2018\u201c\u201d()\u2014-"))
            for part in core.split("-"):
                if len(part) >= 3 and part[:1].isupper() and part.isalpha() and not part.isupper() \
                        and part.lower() not in _NAME_STOP and part not in out:
                    out.append(part)
    return out


def misheard_names(names: list[str], heard: str, threshold: float = 0.8) -> list[str]:
    """Names whose closest heard word (or two/three heard words joined) is not close enough."""
    hw = [norm(w) for w in heard.split() if norm(w)]
    cands = set(hw) | {x + y for x, y in zip(hw, hw[1:])} | {x + y + z for x, y, z in zip(hw, hw[1:], hw[2:])}
    heard_ok = {norm(k): [norm(x) for x in (v or [])] for k, v in (load_settings().get("voice.heard_ok") or {}).items()}
    bad = []
    for name in names:
        n = norm(name)
        if not n or not hw:
            continue
        if any(alt and alt in c for alt in heard_ok.get(n, []) for c in cands):
            continue
        best = max((difflib.SequenceMatcher(None, n, c).ratio() for c in cands), default=0.0)
        if best < threshold and not any(c.startswith(n) and len(c) <= len(n) + 2 for c in cands):
            bad.append(name)
    return bad


def qa_config() -> dict:
    cfg = {"retry": True, "min_wpm": 135, "max_mid_pause_s": 0.6, "mid_pause_s": 0.35, "name_match": 0.8,
           "refine_timing": True, "refine_window_s": 0.7}
    cfg.update(load_settings().get("voice.qa", {}) or {})
    return cfg


def detect_silences(audio: Path, noise_db: float = -40, min_s: float = 0.15) -> list[tuple[float, float]]:
    r = subprocess.run(["ffmpeg", "-v", "info", "-nostats", "-i", str(audio), "-af",
                        f"silencedetect=n={noise_db}dB:d={min_s}", "-f", "null", "-"], capture_output=True, text=True)
    out, start = [], None
    for line in r.stderr.splitlines():
        m = re.search(r"silence_start: (-?[\d.]+)", line)
        if m:
            start = max(0.0, float(m.group(1)))
        m = re.search(r"silence_end: ([\d.]+)", line)
        if m and start is not None:
            out.append((round(start, 3), round(float(m.group(1)), 3)))
            start = None
    return out


def timing_qa(tts_words: list[dict], n_words: int, qc: dict | None = None,
              silences: list[tuple[float, float]] | None = None) -> dict:
    """Pace from the word timing; pauses from the real silences in the audio (each attributed to the word before
    it), or from the gaps between words when the audio was not analysed."""
    qc = qc or qa_config()
    if not tts_words:
        return {"wpm": 0.0, "silence_ratio": 0.0, "mid_pauses": [], "longest_mid_pause_s": 0.0,
                "sentence_pause_median_s": 0.0}
    t0, t1 = tts_words[0]["start"], tts_words[-1]["end"]
    span = max(t1 - t0, 0.01)
    if silences is None:
        pauses = [(w, nx, round(nx["start"] - w["end"], 3)) for w, nx in zip(tts_words, tts_words[1:])]
    else:
        pauses = []
        for s0, s1 in silences:
            if s1 <= t0 + 0.05 or s0 >= t1 - 0.05:
                continue  # lead-in / tail
            k = max((i for i, w in enumerate(tts_words) if w["start"] <= s0 + 0.05), default=None)
            if k is None or k + 1 >= len(tts_words):
                continue
            pauses.append((tts_words[k], tts_words[k + 1], round(s1 - s0, 3)))
    mids, ends = [], []
    for w, nx, g in pauses:
        tail = w["text"].rstrip("\"'\u2019\u201d)")
        if re.search(r"[.?!]$", tail):
            ends.append(g)
        elif not re.search(r"[,:;\u2014\u2013\u2026-]$", tail) and g > float(qc["mid_pause_s"]):
            mids.append({"after": w["text"], "before": nx["text"], "at": w["end"], "gap_s": g})
    ends.sort()
    med = ends[len(ends) // 2] if len(ends) % 2 else (sum(ends[len(ends) // 2 - 1:len(ends) // 2 + 1]) / 2 if ends else 0.0)
    return {"wpm": round(n_words / span * 60, 1),
            "silence_ratio": round(sum(g for _, _, g in pauses if g >= 0.15) / span, 3),
            "mid_pauses": mids, "longest_mid_pause_s": max((m["gap_s"] for m in mids), default=0.0),
            "sentence_pause_median_s": round(med, 3)}


def qa_issues(qa: dict, qc: dict | None = None) -> list[str]:
    qc = qc or qa_config()
    out = []
    if qa.get("misheard"):
        out.append("names not heard as written: " + ", ".join(qa["misheard"]))
    long = [m for m in qa.get("mid_pauses", []) if m["gap_s"] > float(qc["max_mid_pause_s"])]
    if long:
        out.append("pause inside a sentence: " + ", ".join(f"{m['gap_s']:.2f}s after '{m['after']}'" for m in long[:3]))
    if qa.get("wpm") and qa["wpm"] < float(qc["min_wpm"]):
        out.append(f"slow read: {qa['wpm']:.0f} words per minute (want {float(qc['min_wpm']):.0f}+)")
    return out


def qa_score(qa: dict, qc: dict | None = None) -> float:
    """Lower is better: misheard names x3 + long mid-sentence pauses + 1 per 10 wpm under the minimum."""
    qc = qc or qa_config()
    long = sum(1 for m in qa.get("mid_pauses", []) if m["gap_s"] > float(qc["max_mid_pause_s"]))
    short = max(0.0, float(qc["min_wpm"]) - float(qa.get("wpm") or 0)) / 10
    return round(3 * len(qa.get("misheard", [])) + long + short, 2)


def refine_with_asr(tts_words: list[dict], asr_words: list[dict], window: float = 0.7) -> tuple[list[dict], int]:
    """Eleven v4's character alignment runs up to ~0.6 s late in places (time is parked on spaces). Words the
    recogniser hears identically within `window` seconds become anchors and move to the heard start; the other
    words shift by the shift interpolated between their anchors. The engine keeps the backbone, so a sentence
    the recogniser skipped keeps engine timing."""
    a = [norm(w["text"]) for w in tts_words]
    b = [norm(w["text"]) for w in asr_words]
    shift: list[float | None] = [None] * len(tts_words)
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op == "equal":
            for k in range(i2 - i1):
                d = float(asr_words[j1 + k]["start"]) - tts_words[i1 + k]["start"]
                if abs(d) <= window:
                    shift[i1 + k] = d
    idx = [i for i, x in enumerate(shift) if x is not None]
    if not idx:
        return [dict(w) for w in tts_words], 0
    out = []
    for i, w in enumerate(tts_words):
        d = shift[i]
        if d is None:
            lo = max((k for k in idx if k < i), default=None)
            hi = min((k for k in idx if k > i), default=None)
            if lo is None or hi is None:
                d = shift[hi if lo is None else lo]
            else:
                d = shift[lo] + (shift[hi] - shift[lo]) * (i - lo) / (hi - lo)
        out.append({"text": w["text"], "start": max(0.0, w["start"] + d), "end": max(0.0, w["end"] + d)})
    for k, w in enumerate(out):
        if k and w["start"] < out[k - 1]["start"]:
            w["start"] = out[k - 1]["start"]
        if k + 1 < len(out):
            w["end"] = min(w["end"], max(out[k + 1]["start"], w["start"]))
        w["end"] = max(w["end"], w["start"] + 0.05)
        w["start"], w["end"] = round(w["start"], 3), round(w["end"], 3)
    return out, len(idx)


def close_gaps(tts_words: list[dict], silences: list[tuple[float, float]]) -> list[dict]:
    """A word lasts until the next one starts unless the audio is silent in between (then until the silence)."""
    out = [dict(w) for w in tts_words]
    for w, nx in zip(out, out[1:]):
        if nx["start"] <= w["end"]:
            continue
        quiet = [s0 for s0, s1 in silences if s1 > w["end"] and s0 < nx["start"]]
        w["end"] = round(max(w["end"], min(quiet)) if quiet else nx["start"], 3)
    return out


def listen_check(take: dict, tokens: list[dict], names: list[str], qc: dict | None = None) -> dict:
    """QA of one take: what Whisper hears (prompted with the script's names) and pace/pauses from the engine
    timing refined by the heard words. Sets take["words"] (timed TTS words). Never raises: without a recogniser
    the timing stays the engine's and the names check is skipped."""
    qc = qc or qa_config()
    tw = engine_words(take["alignment"])
    asr: list[dict] = []
    try:
        prompt = ("Names: " + ", ".join(names) + ".") if names else None
        asr = whisper_words(take["audio"], prompt=prompt)
    except Exception:  # noqa: BLE001
        asr = []
    anchors = 0
    if asr and qc.get("refine_timing", True):
        tw, anchors = refine_with_asr(tw, asr, float(qc.get("refine_window_s", 0.7)))
    try:
        silences = detect_silences(take["audio"])
    except Exception:  # noqa: BLE001
        silences = None
    if silences is not None:
        tw = close_gaps(tw, silences)
    take["words"] = tw
    qa = timing_qa(tw, sum(1 for t in tokens if norm(t["text"])), qc, silences)
    qa["pauses_from"] = "audio" if silences is not None else "timing"
    heard = " ".join(b["text"] for b in asr)
    qa["names_checked"] = bool(asr)
    qa["timing_anchors"] = anchors
    qa["heard"] = heard
    qa["misheard"] = misheard_names(names, heard, float(qc["name_match"])) if heard else []
    qa["issues"] = qa_issues(qa, qc)
    qa["score"] = qa_score(qa, qc)
    return qa


def serious(qa: dict, qc: dict | None = None) -> bool:
    qc = qc or qa_config()
    return bool(qa.get("misheard")) or float(qa.get("longest_mid_pause_s") or 0) > float(qc["max_mid_pause_s"]) \
        or (bool(qa.get("wpm")) and float(qa["wpm"]) < float(qc["min_wpm"]))


def elevenlabs_narration(script: dict, text: str, cache_dir: Path, cfg: dict | None = None) -> dict:
    """Take 1; when the listening check finds a serious problem, one more take with another seed (same text),
    keeping the better one. Returns the chosen take with its mapped word timings, QA and both takes."""
    cfg = cfg or elevenlabs_config()
    qc = qa_config()
    tokens = script_tokens(script)
    names = name_tokens(script)
    sid = script_hash(script)
    take = elevenlabs_take(text, cache_dir, take_seed(text, 0), sid, cfg)
    take["qa"] = listen_check(take, tokens, names, qc)
    takes = [take]
    if qc.get("retry", True) and serious(take["qa"], qc):
        try:
            t2 = elevenlabs_take(text, cache_dir, take_seed(text, 1), sid, cfg)
            t2["qa"] = listen_check(t2, tokens, names, qc)
            takes.append(t2)
        except Exception as e:  # noqa: BLE001 - a failed retry keeps take 1
            takes.append({"seed": take_seed(text, 1), "error": str(e)[:200]})
    ok = [t for t in takes if "qa" in t]
    best = min(ok, key=lambda t: t["qa"]["score"])  # ties keep the first take
    dur = float(best.get("duration") or 0) or ffprobe_duration(best["audio"])
    ws = map_tokens(tokens, best["words"], dur)
    summary = [{"seed": t["seed"], "file": t["audio"].name if "audio" in t else None,
                "duration": t.get("duration"), "cached": t.get("cached"), "chosen": t is best,
                **({"score": t["qa"]["score"], "wpm": t["qa"]["wpm"], "issues": t["qa"]["issues"]} if "qa" in t
                   else {"error": t.get("error")})} for t in takes]
    return {"audio": best["audio"], "words": ws, "qa": best["qa"], "takes": summary, "seed": best["seed"]}


def external_voice(ad: Path) -> Path | None:
    """A narration recorded elsewhere for this exact script (e.g. made in ElevenLabs' app): audio/voice_external.*
    with an audio extension. audio/voice_external.json may name the voice."""
    found = sorted(p for p in ad.glob("voice_external.*") if p.suffix.lower() in (".mp3", ".wav", ".m4a", ".flac", ".ogg"))
    return found[0] if found else None


# ------------------------------------------------------------------ Kokoro (local, open-source)
_kokoro_lock = threading.Lock()
_kokoro_model = None


def kokoro_config() -> dict:
    cfg = {"model": "assets/tts/kokoro/kokoro-v1.0.onnx", "voices": "assets/tts/kokoro/voices-v1.0.bin",
           "voice": "af_heart", "speed": 0.92, "lang": "en-us"}
    cfg.update(load_settings().get("voice.kokoro", {}) or {})
    return cfg


def kokoro_wav(text: str, cache_dir: Path) -> Path:
    """The whole narration in one take with Kokoro (runs locally, free). Cached by (settings, text), so the
    script's length check and the voice stage synthesise it once."""
    global _kokoro_model
    from .config import ROOT
    cfg = kokoro_config()
    ident = json.dumps([cfg["model"], cfg["voice"], cfg["speed"], cfg["lang"], text], ensure_ascii=False)
    p = cache_dir / f"kokoro_{hashlib.sha1(ident.encode()).hexdigest()[:16]}.wav"
    if p.exists():
        return p
    try:
        import soundfile as sf
        from kokoro_onnx import Kokoro
    except ImportError as e:
        raise TTSError("Kokoro is not installed (pip install kokoro-onnx soundfile)") from e
    model, voices = (Path(x) if Path(x).is_absolute() else ROOT / x for x in (cfg["model"], cfg["voices"]))
    if not model.exists() or not voices.exists():
        raise TTSError(f"Kokoro model files missing: {model} / {voices} (see assets/tts/kokoro/README.md)")
    cache_dir.mkdir(parents=True, exist_ok=True)
    with _kokoro_lock:  # one model instance shared by the voice workers
        if _kokoro_model is None:
            _kokoro_model = Kokoro(str(model), str(voices))
        samples, sr = _kokoro_model.create(text, voice=cfg["voice"], speed=float(cfg["speed"]), lang=cfg["lang"])
    tmp = p.with_suffix(".part.wav")
    sf.write(tmp, samples, sr)
    os.replace(tmp, p)
    return p


# ------------------------------------------------------------------ Sarvam (Bulbul)
def sarvam_config(theme: str | None = None) -> dict:
    """Base voice settings, overridden by voice.sarvam.themes[<theme>] (speaker, pace, temperature...)."""
    cfg = {"model": "bulbul:v4-flash", "speaker": "shubh_en_narration", "language": "en-IN", "pace": 1.0,
           "sample_rate": 24000, "temperature": 0.6, "gap_s": 0.15}
    raw = dict(load_settings().get("voice.sarvam", {}) or {})
    themes = raw.pop("themes", {}) or {}
    cfg.update(raw)
    if theme and isinstance(themes.get(theme), dict):
        cfg.update(themes[theme])
    return cfg


def _sarvam_request(text: str, cfg: dict, key: str) -> bytes:
    payload = {"text": text, "language_code": cfg["language"], "speaker": cfg["speaker"], "model": cfg["model"],
               "pace": cfg["pace"], "speech_sample_rate": int(cfg["sample_rate"]),
               "temperature": cfg["temperature"], "output_audio_codec": "wav"}
    for attempt in range(4):
        try:
            r = requests.post(SARVAM_URL, json=payload, timeout=90,
                              headers={"api-subscription-key": key, "Content-Type": "application/json"})
        except requests.RequestException as e:
            if attempt == 3:
                raise TTSError(f"Sarvam unreachable: {e}") from e
            time.sleep(2 * (attempt + 1))
            continue
        if r.status_code == 200:
            audios = r.json().get("audios") or []
            if not audios:
                raise TTSError("Sarvam returned no audio")
            return base64.b64decode(audios[0])
        try:
            msg = r.json().get("error", {}).get("message", r.text[:200])
        except ValueError:
            msg = r.text[:200]
        if r.status_code in (429, 500, 502, 503, 504) and attempt < 3:
            time.sleep((6 if r.status_code == 429 else 2) * (attempt + 1))
            continue
        if r.status_code in (401, 403):
            raise TTSError(f"Sarvam rejected the API key: {msg}. Check SARVAM_API_KEY.")
        if r.status_code == 402:
            raise TTSError(f"Sarvam credits exhausted: {msg}. Top up at https://indus.sarvam.ai/billing")
        raise TTSError(f"Sarvam HTTP {r.status_code}: {msg}")
    raise TTSError("Sarvam failed after retries")


def _sarvam_key() -> str:
    key = os.environ.get("SARVAM_API_KEY", "").strip()
    if not key and os.name == "nt":  # set with `setx` after this terminal started
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
                key = str(winreg.QueryValueEx(k, "SARVAM_API_KEY")[0]).strip()
        except OSError:
            key = ""
    return key


def sarvam_segments(script: dict, cache_dir: Path, theme: str | None = None) -> list[Path]:
    """One WAV per script segment. Cached by (voice settings, text), so the script's length check and the
    voice stage pay for each segment once."""
    key = _sarvam_key()
    if not key:
        raise TTSError("SARVAM_API_KEY is not set (run: setx SARVAM_API_KEY \"<key>\")")
    cfg = sarvam_config(theme)
    cache_dir.mkdir(parents=True, exist_ok=True)
    out = []
    for g in script["segments"]:
        text = tts_text(g["text"].strip(), "sarvam")
        ident = json.dumps([cfg["model"], cfg["speaker"], cfg["language"], cfg["pace"], cfg["sample_rate"],
                            cfg["temperature"], text], ensure_ascii=False)
        p = cache_dir / f"sarvam_{hashlib.sha1(ident.encode()).hexdigest()[:16]}.wav"
        if not p.exists():
            tmp = p.with_suffix(".part")
            tmp.write_bytes(_sarvam_request(text, cfg, key))
            os.replace(tmp, p)
        out.append(p)
    return out


def join_segments(parts: list[Path], gap: float, out: Path) -> list[tuple[float, float]]:
    """Concatenate segment WAVs with a short pause; returns each segment's (start, end) in the result."""
    durs = [ffprobe_duration(p) for p in parts]
    inputs, chains = [], []
    for i, p in enumerate(parts):
        inputs += ["-i", str(p)]
        pad = f",apad=pad_dur={gap}" if i < len(parts) - 1 else ""
        chains.append(f"[{i}:a]aresample=48000,aformat=sample_fmts=s16:channel_layouts=mono{pad}[a{i}]")
    graph = ";".join(chains) + ";" + "".join(f"[a{i}]" for i in range(len(parts))) + \
        f"concat=n={len(parts)}:v=0:a=1[out]"
    subprocess.run(["ffmpeg", "-y", "-v", "error", *inputs, "-filter_complex", graph, "-map", "[out]", str(out)],
                   check=True, capture_output=True)
    windows, t = [], 0.0
    for d in durs:
        windows.append((round(t, 3), round(t + d, 3)))
        t += d + gap
    return windows


# ------------------------------------------------------------------ Vosk word timing (offline)
_vosk_lock = threading.Lock()
_vosk_model = None


def vosk_model_path() -> Path | None:
    s = load_settings()
    base = Path(os.environ.get("LOCALAPPDATA", Path.home()))
    cands = [Path(s.get("voice.vosk_model"))] if s.get("voice.vosk_model") else []
    cands += [base / "news-reels" / "models" / VOSK_MODEL, base / "whiteboard-video-pipeline" / "models" / VOSK_MODEL]
    for c in cands:
        if (c / "am").exists() or (c / "conf").exists():
            return c
    target = base / "news-reels" / "models" / VOSK_MODEL
    try:  # about 40 MB, once
        target.parent.mkdir(parents=True, exist_ok=True)
        z = target.parent / f"{VOSK_MODEL}.zip.partial"
        with requests.get(VOSK_URL, stream=True, timeout=120) as r:
            r.raise_for_status()
            with open(z, "wb") as f:
                for chunk in r.iter_content(1 << 20):
                    f.write(chunk)
        with zipfile.ZipFile(z) as zf:
            zf.extractall(target.parent)
        z.unlink(missing_ok=True)
        return target if target.exists() else None
    except Exception:  # noqa: BLE001
        return None


def vosk_words(audio: Path, vocab: list[str], model_dir: Path) -> list[dict]:
    import vosk
    global _vosk_model
    with _vosk_lock:
        if _vosk_model is None:
            vosk.SetLogLevel(-1)
            _vosk_model = vosk.Model(str(model_dir))
    pcm = subprocess.run(["ffmpeg", "-v", "error", "-i", str(audio), "-ar", "16000", "-ac", "1", "-f", "s16le", "-"],
                         capture_output=True, check=True).stdout
    known = [w for w in sorted(set(vocab)) if _vosk_model.vosk_model_find_word(w) >= 0]  # unknown words add log noise
    rec = vosk.KaldiRecognizer(_vosk_model, 16000, json.dumps(known + ["[unk]"]))
    rec.SetWords(True)
    found = []
    for i in range(0, len(pcm), 8000):
        if rec.AcceptWaveform(pcm[i:i + 8000]):
            found += json.loads(rec.Result()).get("result", [])
    found += json.loads(rec.FinalResult()).get("result", [])
    return [{"text": w["word"], "start": float(w["start"]), "end": float(w["end"])} for w in found
            if w.get("word") and w["word"] != "[unk]"]


def segment_word_times(script: dict, parts: list[Path], windows: list[tuple[float, float]]) -> tuple[list, str, list, list]:
    """Word timings inside each segment from an ASR alignment against the script (Whisper, else Vosk, else
    spread by length). Also returns what the ASR heard per segment and script words it did not hear
    (possible mispronunciations)."""
    tokens = script_tokens(script)
    vocab = [w for t in tokens for w in re.findall(r"[a-z']+", t["text"].lower())] + NUMBER_WORDS
    engine = load_settings().get("voice.timing", "whisper")
    model = None if engine == "whisper" else vosk_model_path()
    method = engine if engine == "whisper" else ("vosk" if model else "estimated")
    out, heard_all, flags = [], [], []
    for i, (p, (st, en)) in enumerate(zip(parts, windows)):
        seg = [t for t in tokens if t["seg"] == i]
        bounds = []
        try:
            if method == "whisper":
                bounds = whisper_words(p)
            elif model:
                bounds = vosk_words(p, vocab, model)
        except Exception:  # noqa: BLE001
            if method == "whisper":  # e.g. model not downloadable: fall back to Vosk from here on
                model = vosk_model_path()
                method = "vosk" if model else "estimated"
                try:
                    bounds = vosk_words(p, vocab, model) if model else []
                except Exception:  # noqa: BLE001
                    bounds = []
        heard = " ".join(b["text"] for b in bounds)
        stt = sarvam_heard(p) if load_settings().get("voice.check_stt", "sarvam") == "sarvam" else None
        if stt is not None:
            heard = stt  # Sarvam's Indian-English recogniser judges pronunciation; Whisper only times words
        heard_all.append(heard)
        heard_words = [norm(w) for w in heard.split()] if stt is not None else [norm(b["text"]) for b in bounds]
        heard_words += [a + b for a, b in zip(heard_words, heard_words[1:])]  # "Chat GPT" == "ChatGPT"
        heard_ok = {norm(k): [norm(x) for x in (v or [])] for k, v in (load_settings().get("voice.heard_ok") or {}).items()}
        for t in seg:
            nt = norm(t["text"])
            base = re.sub(r"s$", "", nt) if nt not in heard_ok else nt
            if any(alt and alt in hw for alt in heard_ok.get(nt, heard_ok.get(base, [])) for hw in heard_words):
                continue  # a name the recogniser writes differently although it is said right
            if heard_words and len(nt) >= 3 and nt.isalpha() and nt not in NUMBER_WORDS:
                best = max((difflib.SequenceMatcher(None, nt, hw).ratio() for hw in heard_words if hw), default=0)
                if best < 0.6:  # near-misses ("Skyroot" ~ "Skyroad") are recognition noise, not the voice
                    flags.append(t["text"].strip(".,!?;:"))
        ws = align(seg, bounds, en - st) if bounds else _even(seg, en - st, lead=0.05)
        for w in ws:
            w["start"], w["end"] = round(w["start"] + st, 3), round(w["end"] + st, 3)
        out += ws
    return out, method, heard_all, flags


def sarvam_heard(audio: Path) -> str | None:
    """Transcript from Sarvam's speech-to-text (saarika, trained on Indian English), cached next to the audio.
    Used to judge pronunciation: Whisper small.en mishears Indian names that the voice said correctly."""
    cache = audio.with_suffix(".stt.txt")
    if cache.exists() and cache.stat().st_mtime >= audio.stat().st_mtime:
        return cache.read_text(encoding="utf-8")
    key = _sarvam_key()
    if not key:
        return None
    import requests
    s = load_settings()
    try:
        r = requests.post("https://api.sarvam.ai/speech-to-text", headers={"api-subscription-key": key},
                          files={"file": (audio.name, audio.read_bytes(), "audio/wav")},
                          data={"model": s.get("voice.stt_model", "saarika:v2.5"), "language_code": "en-IN"},
                          timeout=60)
        r.raise_for_status()
        text = str(r.json().get("transcript", ""))
    except Exception:  # noqa: BLE001
        return None
    cache.write_text(text, encoding="utf-8")
    return text


_whisper_lock = threading.Lock()
_whisper_model = None


def whisper_words(audio: Path, prompt: str | None = None) -> list[dict]:
    import numpy as np
    from faster_whisper import WhisperModel
    global _whisper_model
    with _whisper_lock:
        if _whisper_model is None:
            name = load_settings().get("voice.whisper_model", "small.en")
            _whisper_model = WhisperModel(name, device="cpu", compute_type="int8")
        pcm = subprocess.run(["ffmpeg", "-v", "error", "-i", str(audio), "-ar", "16000", "-ac", "1", "-f", "f32le", "-"],
                             capture_output=True, check=True).stdout
        segs, _ = _whisper_model.transcribe(np.frombuffer(pcm, np.float32), word_timestamps=True, language="en",
                                            beam_size=1, condition_on_previous_text=False, initial_prompt=prompt)
        return [{"text": w.word.strip(), "start": float(w.start), "end": float(w.end)}
                for s in segs for w in (s.words or []) if w.word.strip()]


# ------------------------------------------------------------------ pronunciation respellings
_pron_cache: tuple[str, list] | None = None


def _respellings() -> list[tuple[re.Pattern, str]]:
    """Respellings from config/pronunciations.yaml plus automatically learned ones (manual entries win)."""
    global _pron_cache
    import yaml

    from .config import ROOT
    p = load_settings().get("voice.pronunciations")
    if not p:
        return []
    path = Path(p) if Path(p).is_absolute() else ROOT / p
    learned = path.with_name(path.stem + ".learned.yaml")
    key = "|".join(f"{x}:{x.stat().st_mtime if x.exists() else 0}" for x in (path, learned))
    if _pron_cache and _pron_cache[0] == key:
        return _pron_cache[1]
    table = {}
    for f in (learned, path):
        if f.exists():
            table.update(yaml.safe_load(f.read_text(encoding="utf-8")) or {})
    rules = [(re.compile(rf"(?<![\w-]){re.escape(str(k))}(?=(?:['\u2019]s)?\b)"), str(v))
             for k, v in sorted(table.items(), key=lambda kv: -len(str(kv[0])))]
    _pron_cache = (key, rules)
    return rules


def _el_table_path() -> Path | None:
    from .config import ROOT
    p = elevenlabs_config().get("pronunciations")
    if not p:
        return None
    path = Path(p) if Path(p).is_absolute() else ROOT / p
    return path if path.exists() else None


def _el_table() -> dict:
    """config/pronunciations.elevenlabs.yaml: {aliases: {word: respelling}, ipa: {name: IPA without slashes}}."""
    import yaml
    path = _el_table_path()
    if not path:
        return {"aliases": {}, "ipa": {}}
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return {"aliases": dict(raw.get("aliases") or {}), "ipa": dict(raw.get("ipa") or {})}


def pronunciation_version(provider: str | None = None) -> str:
    """Short hash of the pronunciation table a provider uses (part of the take cache key)."""
    if provider == "elevenlabs":
        path = _el_table_path()
        return hashlib.sha1(path.read_bytes()).hexdigest()[:8] if path else "none"
    return "default"


def _word_rx(key: str) -> re.Pattern:
    return re.compile(rf"(?<![\w-]){re.escape(str(key))}(?=(?:['\u2019]s)?\b)")


def _ipa(ipa: str) -> str:
    return str(ipa).strip().strip("/[]").strip()


def _elevenlabs_rules(model: str, names: dict | None = None) -> list[tuple[re.Pattern, object]]:
    """Aliases for every ElevenLabs model; IPA (/.../ inline, verified on eleven_v4) only where the model reads
    it - the director's per-story names win over the table."""
    t = _el_table()
    table: dict[str, object] = {str(k): str(v) for k, v in t["aliases"].items()}
    if inline_ipa_model(model):
        ipa = {str(k): _ipa(v) for k, v in t["ipa"].items() if v}
        ipa.update({str(k): _ipa(v) for k, v in (names or {}).items() if v and _ipa(v)})
        for k, v in ipa.items():
            table[k] = ("ipa", v)
    rules = []
    for k, v in sorted(table.items(), key=lambda kv: -len(kv[0])):
        if isinstance(v, tuple):  # possessive "Raheja's" -> /rəˈheːdʒɑːz/
            rx = re.compile(rf"(?<![\w/-]){re.escape(k)}(['\u2019]s)?\b")
            rules.append((rx, lambda m, ipa=v[1]: f"/{ipa}{'z' if m.group(1) else ''}/"))
        else:
            rules.append((_word_rx(k), v))
    return rules


_DIGRAPHS = ("sh", "ch", "th", "ph", "kh", "gh", "bh", "dh")


def _hyphenate(word: str) -> str:
    """Split before a consonant that starts a new syllable: Arshdeep -> Arsh-deep, Kishan -> Ki-shan."""
    low, out, i = word.lower(), [], 0
    while i < len(word):
        two = low[i:i + 2]
        unit = word[i:i + 2] if two in _DIGRAPHS else word[i]
        nxt = low[i + len(unit):i + len(unit) + 1]
        if out and unit[0].lower() not in "aeiouy" and nxt and nxt in "aeiouy" and len("".join(out)) > 1:
            out.append("-")
        out.append(unit)
        i += len(unit)
    return "".join(out)


def name_variants(word: str) -> list[str]:
    v = [word, _hyphenate(word)]
    low = word.lower()
    if "x" in low:  # Indian names: Axar = Akshar
        v += [re.sub("x", "ksh", word, flags=re.I), _hyphenate(re.sub("x", "ksh", word, flags=re.I))]
    if re.search(r"[aeiou]{2}", low) is None and len(word) > 4:
        v.append(re.sub(r"([aeiou])", r"\1\1", word, count=1, flags=re.I))  # stretch the first vowel
    seen, out = set(), []
    for x in v:
        if x.lower() not in seen:
            seen.add(x.lower())
            out.append(x)
    return out


def fix_names(names: list[str], theme: str | None) -> dict[str, str]:
    """Try respellings for names the recogniser misheard; keep the one heard closest to the real name and save
    it to pronunciations.learned.yaml (so every later reel says it right)."""
    import yaml

    from .config import ROOT
    key = _sarvam_key()
    if not key or not names:
        return {}
    cfg = sarvam_config(theme)
    learned_p = ROOT / "config" / "pronunciations.learned.yaml"
    learned = (yaml.safe_load(learned_p.read_text(encoding="utf-8")) or {}) if learned_p.exists() else {}
    found = {}
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        for name in dict.fromkeys(names):
            if name in learned:
                continue
            scored = []
            for cand in name_variants(name):
                p = Path(td) / f"{abs(hash(cand))}.wav"
                try:
                    p.write_bytes(_sarvam_request(f"Next, {cand} spoke today.", cfg, key))
                    stt = sarvam_heard(p)
                    heard = [norm(w) for w in stt.split()] if stt is not None else \
                        [norm(w["text"]) for w in whisper_words(p)]
                except Exception:  # noqa: BLE001
                    continue
                mid = "".join(heard[1:-2]) if len(heard) > 3 else "".join(heard)
                scored.append((difflib.SequenceMatcher(None, norm(name), mid).ratio(), cand))
            if not scored:
                continue
            base = next((s for s, c in scored if c == name), 0)
            best_s, best = max(scored)
            # only respell names the voice gets wrong on their own (common words like "Sports" stay untouched)
            if best != name and base < 0.7 and best_s >= base + 0.15 and best_s >= 0.6:
                found[name] = best
    if found:
        learned.update(found)
        learned_p.write_text("# learned automatically by the voice stage (name -> respelling for the voice engine)\n"
                             + yaml.safe_dump(learned, allow_unicode=True, sort_keys=True), encoding="utf-8")
    return found


_SMALL = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
          "seventeen eighteen nineteen").split()
_TENS_W = "_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()
_ORD_SMALL = ("zeroth first second third fourth fifth sixth seventh eighth ninth tenth eleventh twelfth thirteenth "
              "fourteenth fifteenth sixteenth seventeenth eighteenth nineteenth").split()
_ORD_TENS = "_ _ twentieth thirtieth fortieth fiftieth sixtieth seventieth eightieth ninetieth".split()
_MONTHS = ("January February March April May June July August September October November December").split()
_MON_FULL = {m: m for m in _MONTHS} | {m[:3]: m for m in _MONTHS} | {"Sept": "September"}
_MON_RX = "(" + "|".join(sorted(_MON_FULL, key=len, reverse=True)) + ")"
_UNITS = {"lakh crore": "lakh crore", "lakh": "lakh", "lakhs": "lakh", "crore": "crore", "crores": "crore",
          "cr": "crore", "billion": "billion", "bn": "billion", "million": "million", "mn": "million",
          "trillion": "trillion", "tn": "trillion", "thousand": "thousand", "k": "thousand"}
_MONEY = r"(\d[\d,]*(?:\.\d+)?)(?:\s?(lakh crore|lakhs?|crores?|cr|billion|bn|million|mn|trillion|tn|thousand|k)\b)?"


def _num_words(n: int) -> str:
    if n < 20:
        return _SMALL[n]
    if n < 100:
        return _TENS_W[n // 10] + ("" if n % 10 == 0 else "-" + _SMALL[n % 10])
    return str(n)


def _int_words(n: int) -> str:
    if n < 100:
        return _num_words(n)
    for div, name in ((10 ** 9, "billion"), (10 ** 6, "million"), (1000, "thousand"), (100, "hundred")):
        if n >= div:
            hi, lo = divmod(n, div)
            return f"{_int_words(hi)} {name}" + (f" {_int_words(lo)}" if lo else "")
    return str(n)


def _ordinal_words(n: int) -> str:
    if n < 20:
        return _ORD_SMALL[n]
    if n < 100:
        return _ORD_TENS[n // 10] if n % 10 == 0 else f"{_TENS_W[n // 10]}-{_ORD_SMALL[n % 10]}"
    return f"{n}th"


def _indian_number(m: re.Match) -> str:
    """1,20,000 -> 1 lakh 20 thousand (Indian digit grouping)."""
    n = int(m.group(0).replace(",", ""))
    cr, rest = divmod(n, 10 ** 7)
    lk, rest = divmod(rest, 10 ** 5)
    th, rest = divmod(rest, 1000)
    parts = [f"{cr} crore" if cr else "", f"{lk} lakh" if lk else "", f"{th} thousand" if th else "",
             str(rest) if rest else ""]
    return " ".join(p for p in parts if p) or "0"


def _money(currency: str, singular: str):
    def rep(m: re.Match) -> str:
        num, unit = m.group(1), m.group(2)
        unit = _UNITS.get(unit.lower(), unit) if unit else ""
        name = singular if num == "1" and not unit else currency
        return " ".join(x for x in (num, unit, name) if x)
    return rep


def speakable(text: str, keep_dash: bool = False) -> str:
    """Rewrite things voices read awkwardly into how a newsreader says them (TTS input only). `keep_dash` keeps
    a spaced em dash (Eleven v3/v4 make it a beat before the payoff); other engines get a comma."""
    def code(m):  # GPT-5.5 -> GPT five point five; GPT-4 -> GPT four
        whole, frac = int(m.group(2)), m.group(3)
        spoken = _num_words(whole) + (" point " + " ".join(_SMALL[int(c)] for c in frac) if frac else "")
        return f"{m.group(1)} {spoken}"

    def dmy(m):  # 12-10-2026 -> twelfth October 2026 (day first, as written in India)
        d, mo, y = int(m.group(1)), int(m.group(2)), m.group(3)
        if mo > 12 >= d:
            d, mo = mo, d
        if not (1 <= mo <= 12 and 1 <= d <= 31):
            return m.group(0)
        return f"{_ordinal_words(d)} {_MONTHS[mo - 1]} {y}"

    def fy(m):  # FY26 -> F Y twenty-six; FY2025-26 -> F Y twenty-five twenty-six
        out = "F Y " + _num_words(int(m.group(1)))
        return out + (" " + _num_words(int(m.group(2))) if m.group(2) else "")

    def overs(m):
        whole, balls = m.group(1), m.group(2)
        return f"{whole} point {_SMALL[int(balls)]} overs" if balls else f"{whole} overs"

    def score(m):  # 287/6 -> 287 for 6 (runs for wickets)
        return f"{m.group(1)} for {m.group(2)}" if int(m.group(2)) <= 10 else m.group(0)

    text = re.sub(r"\b24\s?/\s?7\b", "twenty-four seven", text)
    text = re.sub(r"\b(\d{1,2})[-/.](\d{1,2})[-/.]((?:19|20)\d{2})\b", dmy, text)
    text = re.sub(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+{_MON_RX}(?:\.(?=\s*\d))?\b",
                  lambda m: f"{_ordinal_words(int(m.group(1)))} {_MON_FULL[m.group(2)]}"
                  if 1 <= int(m.group(1)) <= 31 else m.group(0), text)
    text = re.sub(rf"\b{_MON_RX}(?:\.(?=\s*\d))?\s+(\d{{1,2}})(?:st|nd|rd|th)?\b(?![\d:.,]\d)",
                  lambda m: f"{_MON_FULL[m.group(1)]} {_ordinal_words(int(m.group(2)))}"
                  if 1 <= int(m.group(2)) <= 31 else m.group(0), text)
    text = re.sub(r"\b(\d{1,2})[.:](\d{2})\s?(am|pm|a\.m\.|p\.m\.)(?![\w])",
                  lambda m: f"{int(m.group(1))}:{m.group(2)} {m.group(3)[0].lower()}.m.", text, flags=re.I)
    text = re.sub(r"\bIST\b", "Indian Standard Time", text)
    text = re.sub(r"\bQ([1-4])(?=FY)", r"Q\1 ", text)
    text = re.sub(r"\bQ([1-4])\b", lambda m: f"Q {_SMALL[int(m.group(1))]}", text)
    text = re.sub(r"\bFY\s?'?(?:20)?(\d{2})(?:\s?[-\u2013/]\s?(?:20)?(\d{2}))?\b", fy, text)
    text = re.sub(r"\b([A-Za-z]{2,})-(\d{1,2})(?:\.(\d{1,2}))?\b(?!\s*%)", code, text)
    text = re.sub(r"\bU-?(1[0-9]|2[0-3])s?\b", r"Under-\1", text)                    # U19 -> Under-19
    text = re.sub(r"\b((?:19|20)\d{2})\s*[-\u2013]\s*((?:19|20)?\d{2})\b", r"\1 to \2", text)  # 2029-31
    text = re.sub(r"\(\s*(\d{1,2})(?:\.([0-5]))?\s*(?:ov|ovs|overs)\.?\s*\)", lambda m: "in " + overs(m), text)
    text = re.sub(r"\b(\d{1,2})(?:\.([0-5]))?\s*(?:ovs?|overs)\b", overs, text)
    text = re.sub(r"(?<![\d/.,])\b(\d{2,3})/(\d{1,2})\b(?![/\d])", score, text)
    text = re.sub(r"(?<![\d.,])\b(\d{1,2})[-\u2013](\d{1,2})\b(?![\d,%]|\.\d)",          # 3-1 -> three-one
                  lambda m: f"{_num_words(int(m.group(1)))}-{_num_words(int(m.group(2)))}", text)
    text = re.sub(r"(?:\u20b9\s?|\bRs\.?\s?|\bINR\s?)" + _MONEY, _money("rupees", "rupee"), text)
    text = re.sub(r"(?:\bUS\$|\$)\s?" + _MONEY, _money("dollars", "dollar"), text)
    text = re.sub(r"\u20ac\s?" + _MONEY, _money("euros", "euro"), text)
    text = re.sub(r"\u00a3\s?" + _MONEY, _money("pounds", "pound"), text)
    text = re.sub(r"\b\d{1,2}(?:,\d{2})+,\d{3}\b", _indian_number, text)
    text = re.sub(r"(\d)\s?%", r"\1 percent", text)
    text = re.sub(r"(?<![\d.,])(\d+)\.(\d+)(?![\d]|\.\d)",
                  lambda m: f"{m.group(1)} point {' '.join(_SMALL[int(c)] for c in m.group(2))}", text)
    text = re.sub(r"\b(\d{1,2})(?:st|nd|rd|th)\b", lambda m: _ordinal_words(int(m.group(1))), text)
    text = re.sub(r"\b([A-Z][a-z]{2,})\s+A(?=[\s.,;:!?'\u2019]|$)",                  # India A -> India-A
                  lambda m: m.group(0) if m.group(1).lower() in _NAME_STOP else f"{m.group(1)}-A", text)
    text = re.sub(r"\bvs\.?(?=\s)", "versus", text, flags=re.I)
    text = text.replace(" & ", " and ")
    if keep_dash:
        text = re.sub(r"\s+[\u2014\u2013]\s+|\s*\u2014\s*", " \u2014 ", text)
    else:
        text = re.sub(r"\s*[\u2014\u2013]\s*", ", ", text)
    return text


def tts_text(text: str, provider: str | None = None, model: str | None = None, names: dict | None = None) -> str:
    """Text actually sent to the voice engine: speakable forms and the provider's pronunciation table (captions
    keep the script). ElevenLabs has its own table (aliases + IPA for v4); other engines use respellings."""
    provider = provider or load_settings().get("voice.provider", "edge")
    if provider == "elevenlabs":
        model = model or elevenlabs_config()["model"]
        text = speakable(text, keep_dash=expressive_model(model))
        rules = _elevenlabs_rules(model, names)
    else:
        text = speakable(text)
        rules = _respellings()
    for rx, rep in rules:
        text = rx.sub(rep, text)
    return text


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
    merged: list[dict] = []
    for w in ws:  # punctuation-only tokens ("—", "-") ride on the previous word instead of showing alone
        if merged and not re.search(r"\w", w["text"]):
            merged[-1] = {**merged[-1], "text": merged[-1]["text"] + ("," if w["text"] in ("—", "–", "-") else w["text"]),
                          "end": max(merged[-1]["end"], w["end"])}
        else:
            merged.append(w)
    ws = merged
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


def provider_order() -> list[str]:
    s = load_settings()
    order = [s.get("voice.provider", "edge")]
    fb = s.get("voice.fallback", "edge")
    if fb and fb not in order:
        order.append(fb)
    if "sapi" not in order:
        order.append("sapi")
    return order


def _edge_cfg() -> tuple[str, str]:
    s = load_settings()
    return (s.get("voice.edge.voice") or "en-US-AndrewMultilingualNeural", s.get("voice.edge.rate") or "+0%")


def measure_ex(script: dict, cache_dir: Path | None = None, theme: str | None = None) -> tuple[float, str]:
    """Spoken length of the narration in seconds for the script loop, and how it was found: "take" (a real
    ElevenLabs take of this script is cached), "estimate" (ElevenLabs: from the text, no take is paid for) or
    "measured" (local or cheap engines synthesise it). Sarvam/Kokoro audio is cached in `cache_dir`, so the voice
    stage reuses it."""
    import tempfile
    s = load_settings()
    errors = []
    with tempfile.TemporaryDirectory() as td:
        for p in provider_order():
            try:
                if p == "elevenlabs":
                    if not _elevenlabs_key():
                        raise TTSError("ELEVENLABS_API_KEY is not set")
                    real = cached_take_duration(script, cache_dir)
                    return (real, "take") if real else (estimate_seconds(script), "estimate")
                if p == "sarvam":
                    parts = sarvam_segments(script, cache_dir or Path(td), theme)
                    gap = float(sarvam_config(theme)["gap_s"])
                    return sum(ffprobe_duration(x) for x in parts) + gap * (len(parts) - 1), "measured"
                text = spoken_text(script, p)
                if p == "kokoro":
                    return ffprobe_duration(kokoro_wav(text, cache_dir or Path(td))), "measured"
                if p == "edge":
                    out = Path(td) / "probe.mp3"
                    asyncio.run(_edge(text, *_edge_cfg(), out))
                    return ffprobe_duration(out), "measured"
                out = Path(td) / "probe.wav"
                _sapi(text, out)
                return ffprobe_duration(out), "measured"
            except Exception as e:  # noqa: BLE001
                errors.append(f"{p}: {e}")
    raise TTSError("; ".join(errors) or f"no voice provider ({s.get('voice.provider')})")


def measure(script: dict, cache_dir: Path | None = None, theme: str | None = None) -> float:
    return measure_ex(script, cache_dir, theme)[0]


# ------------------------------------------------------------------ stage
def make_voice(story: Story) -> dict:
    from .themes import story_theme
    s = load_settings()
    script = read_json(story.p("script.json"))
    ad = story.p("audio")
    ad.mkdir(parents=True, exist_ok=True)
    tokens = script_tokens(script)
    theme = story_theme(story.spec)
    used, voice_id, errors, extra = None, "", [], {}
    ext = external_voice(ad)
    order = ["external"] + provider_order() if ext else provider_order()
    for p in order:
        try:
            if p == "external":
                raw = ext
                timing = ("engine", whisper_words(raw))  # a recogniser times the script's words in it
                voice_id = str(read_json(ad / "voice_external.json", {}).get("voice") or f"external / {ext.name}")
            elif p == "elevenlabs":
                ec = elevenlabs_config()
                dl, note = load_delivery(ad, script)
                segs = [str(x["text"]) for x in dl["segments"]] if dl else [g["text"] for g in script["segments"]]
                text = elevenlabs_tts_text(segs, ec, (dl or {}).get("tone"), (dl or {}).get("names"))
                el = elevenlabs_narration(script, text, ad / "cache", ec)
                raw = el["audio"]
                timing = ("elevenlabs", el)
                voice_id = f"elevenlabs / {ec['voice_name']} / {ec['model']}"
                extra = {"tts_text": text, "delivery": bool(dl), "seed": el["seed"], "qa": el["qa"],
                         "takes": el["takes"]}
                if note:
                    extra["delivery_note"] = note
            elif p == "sarvam":
                cfg = sarvam_config(theme)
                parts = sarvam_segments(script, ad / "cache", theme)
                raw = ad / "voice_raw.wav"
                windows = join_segments(parts, float(cfg["gap_s"]), raw)
                timing = ("sarvam", parts, windows)
                voice_id = f"{cfg['model']} / {cfg['speaker']} @ pace {cfg['pace']}"
            elif p == "kokoro":
                kc = kokoro_config()
                raw = kokoro_wav(spoken_text(script, p), ad / "cache")
                try:  # Kokoro gives no word timings; a recogniser times the script's words in the recording
                    timing = ("engine", whisper_words(raw))
                except Exception:  # noqa: BLE001
                    timing = ("estimated",)
                voice_id = f"kokoro / {kc['voice']} @ speed {kc['speed']}"
            elif p == "edge":
                raw = ad / "voice_raw.mp3"
                bounds = asyncio.run(_edge(spoken_text(script, p), *_edge_cfg(), raw))
                if not bounds:
                    raise TTSError("edge returned no word timings")
                timing = ("engine", bounds)
                voice_id = _edge_cfg()[0]
            else:
                raw = ad / "voice_raw.wav"
                _sapi(spoken_text(script, p), raw)
                timing = ("estimated",)
                voice_id = "windows-sapi"
            used = p
            break
        except Exception as e:  # noqa: BLE001
            errors.append(f"{p}: {str(e)[:200]}")
    if not used:
        raise TTSError("; ".join(errors))
    final = ad / "voiceover.wav"
    loudnorm(raw, final, float(s.get("voice.loudness_lufs", -14)))
    dur = ffprobe_duration(final)
    heard, flags, learned = [], [], {}
    if timing[0] == "sarvam":
        ws, method, heard, flags = segment_word_times(script, timing[1], timing[2])
        names = [f for f in flags if f[:1].isupper() and len(f) >= 3 and f.isalpha()]
        if names and s.get("voice.auto_fix_names", True):
            learned = fix_names(names, theme)
            if learned:  # re-voice with the learned respellings (only changed segments cost credits)
                parts = sarvam_segments(script, ad / "cache", theme)
                windows = join_segments(parts, float(sarvam_config(theme)["gap_s"]), raw)
                loudnorm(raw, final, float(s.get("voice.loudness_lufs", -14)))
                dur = ffprobe_duration(final)
                ws, method, heard, flags = segment_word_times(script, parts, windows)
    elif timing[0] == "elevenlabs":
        el = timing[1]
        ws, method = [dict(w, end=min(w["end"], round(dur, 3))) for w in el["words"]], "engine"
        heard = [el["qa"]["heard"]] if el["qa"].get("heard") else []
        flags = list(el["qa"].get("misheard") or [])
    elif timing[0] == "engine":
        ws, method = align(tokens, timing[1], dur), "engine"
        try:  # what a recogniser hears, so QC and the reviewer can spot mispronounced names
            heard = [" ".join(b["text"] for b in whisper_words(final))]
        except Exception:  # noqa: BLE001 - timing still comes from the engine
            heard = []
    else:
        ws, method = _even(tokens, dur), "estimated"
    data = {"audio": "audio/voiceover.wav", "duration": round(dur, 3), "provider": used, "voice": voice_id,
            "theme": theme, "timing": method, "fallback_from": errors, "heard": heard,
            "possibly_mispronounced": flags, "learned_respellings": learned, "words": ws, **extra}
    write_json(ad / "words.json", data)
    res = {"duration": round(dur, 2), "words": len(ws), "provider": used, "theme": theme, "voice": voice_id,
           "timing": method}
    if extra.get("qa"):
        res["wpm"] = extra["qa"].get("wpm")
        if extra["qa"].get("issues"):
            res["voice_issues"] = extra["qa"]["issues"]
        if len(extra.get("takes") or []) > 1:
            res["takes"] = len(extra["takes"])
    if extra.get("delivery_note"):
        res["delivery_note"] = extra["delivery_note"]
    if flags:
        res["possibly_mispronounced"] = flags
    if learned:
        res["learned_respellings"] = learned
    if errors:
        res["fallback_from"] = errors
    return res


def _even(tokens: list[dict], duration: float, lead: float = 0.15) -> list[dict]:
    """No engine timings: spread words by character length."""
    total = sum(len(t["text"]) + 1 for t in tokens) or 1
    t0, out = lead, []
    span = max(duration - 2 * lead, 0.5)
    for t in tokens:
        d = span * (len(t["text"]) + 1) / total
        out.append({"text": t["text"], "seg": t["seg"], "start": round(t0, 3), "end": round(t0 + d, 3)})
        t0 += d
    return out
