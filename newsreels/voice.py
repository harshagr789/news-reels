"""Step 4a/4b: narration with word timings. Caption text is always the script's own words; the TTS
engine only supplies timing.

Providers: `elevenlabs` (ElevenLabs API, one take; word timing from Whisper; a ready-made take can be dropped in as\naudio/voice_external.*), `kokoro` (open-source Kokoro model run locally; whole script in one take, word timing from
Whisper), `sarvam` (Bulbul via api.sarvam.ai; one request per script segment, word timing from an
offline alignment), `edge` (Edge neural voices with engine word boundaries), `sapi` (offline)."""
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


def spoken_text(script: dict) -> str:
    return tts_text(" ".join(g["text"].strip() for g in script["segments"]))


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
ELEVENLABS_URL = "https://api.elevenlabs.io/v1/text-to-speech/{voice}"


def elevenlabs_config() -> dict:
    cfg = {"voice_id": "eUKPwd15VeaPJ9bDZ6iM", "voice_name": "Adarsh - Calm, Captivating and Versatile",
           "model": "eleven_multilingual_v2", "stability": 0.5, "similarity_boost": 0.75, "style": 0.0, "speed": 1.0}
    cfg.update(load_settings().get("voice.elevenlabs", {}) or {})
    return cfg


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


def elevenlabs_audio(text: str, cache_dir: Path) -> Path:
    """The whole narration in one take with the configured ElevenLabs voice. Cached by (settings, text), so the
    script's length check and the voice stage pay once."""
    cfg = elevenlabs_config()
    ident = json.dumps([cfg["voice_id"], cfg["model"], cfg["stability"], cfg["similarity_boost"], cfg["style"],
                        cfg["speed"], text], ensure_ascii=False)
    p = cache_dir / f"elevenlabs_{hashlib.sha1(ident.encode()).hexdigest()[:16]}.mp3"
    if p.exists():
        return p
    key = _elevenlabs_key()
    if not key:
        raise TTSError("ELEVENLABS_API_KEY is not set (run: setx ELEVENLABS_API_KEY \"<key>\")")
    body = {"text": text, "model_id": cfg["model"],
            "voice_settings": {"stability": cfg["stability"], "similarity_boost": cfg["similarity_boost"],
                               "style": cfg["style"], "speed": cfg["speed"]}}
    for attempt in range(3):
        try:
            r = requests.post(ELEVENLABS_URL.format(voice=cfg["voice_id"]), json=body, timeout=120,
                              params={"output_format": "mp3_44100_128"},
                              headers={"xi-api-key": key, "Content-Type": "application/json"})
        except requests.RequestException as e:
            if attempt == 2:
                raise TTSError(f"ElevenLabs unreachable: {e}") from e
            time.sleep(2 * (attempt + 1))
            continue
        if r.status_code == 200:
            cache_dir.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(".part")
            tmp.write_bytes(r.content)
            os.replace(tmp, p)
            return p
        if r.status_code in (429, 500, 502, 503) and attempt < 2:
            time.sleep(5 * (attempt + 1))
            continue
        raise TTSError(f"ElevenLabs HTTP {r.status_code}: {r.text[:200]}")
    raise TTSError("ElevenLabs failed after retries")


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
        text = tts_text(g["text"].strip())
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


def whisper_words(audio: Path) -> list[dict]:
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
                                            beam_size=1, condition_on_previous_text=False)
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


def _num_words(n: int) -> str:
    if n < 20:
        return _SMALL[n]
    if n < 100:
        return _TENS_W[n // 10] + ("" if n % 10 == 0 else "-" + _SMALL[n % 10])
    return str(n)


def speakable(text: str) -> str:
    """Rewrite things voices read awkwardly into how a newsreader says them (TTS input only)."""
    def code(m):  # GPT-5.5 -> GPT five point five; GPT-4 -> GPT four
        whole, frac = int(m.group(2)), m.group(3)
        spoken = _num_words(whole) + (" point " + " ".join(_SMALL[int(c)] for c in frac) if frac else "")
        return f"{m.group(1)} {spoken}"
    text = re.sub(r"\b([A-Za-z]{2,})-(\d{1,2})(?:\.(\d{1,2}))?\b(?!\s*%)", code, text)
    text = re.sub(r"\bU-?(1[0-9]|2[0-3])s?\b", r"Under-\1", text)                    # U19 -> Under-19
    text = re.sub(r"\b((?:19|20)\d{2})\s*[-\u2013]\s*((?:19|20)?\d{2})\b", r"\1 to \2", text)  # 2029-31
    text = re.sub(r"(?<![\d.,])\b(\d{1,2})[-\u2013](\d{1,2})\b(?![\d,%]|\.\d)",          # 3-1 -> three-one
                  lambda m: f"{_num_words(int(m.group(1)))}-{_num_words(int(m.group(2)))}", text)
    text = re.sub(r"\bvs\.?(?=\s)", "versus", text, flags=re.I)
    text = text.replace(" & ", " and ")
    text = re.sub(r"\s*[\u2014\u2013]\s*", ", ", text)
    return text


def tts_text(text: str) -> str:
    """Text actually sent to the voice engine: speakable forms and respellings (captions keep the script)."""
    text = speakable(text)
    for rx, rep in _respellings():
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


def measure(script: dict, cache_dir: Path | None = None, theme: str | None = None) -> float:
    """Spoken length of the narration in seconds, with the configured provider (for the script loop).
    Sarvam segments are cached in `cache_dir`, so the voice stage reuses them instead of paying again."""
    import tempfile
    s = load_settings()
    errors = []
    with tempfile.TemporaryDirectory() as td:
        for p in provider_order():
            try:
                if p == "sarvam":
                    parts = sarvam_segments(script, cache_dir or Path(td), theme)
                    gap = float(sarvam_config(theme)["gap_s"])
                    return sum(ffprobe_duration(x) for x in parts) + gap * (len(parts) - 1)
                if p == "kokoro":
                    return ffprobe_duration(kokoro_wav(spoken_text(script), cache_dir or Path(td)))
                if p == "elevenlabs":
                    return ffprobe_duration(elevenlabs_audio(spoken_text(script), cache_dir or Path(td)))
                if p == "edge":
                    out = Path(td) / "probe.mp3"
                    asyncio.run(_edge(spoken_text(script), *_edge_cfg(), out))
                    return ffprobe_duration(out)
                out = Path(td) / "probe.wav"
                _sapi(spoken_text(script), out)
                return ffprobe_duration(out)
            except Exception as e:  # noqa: BLE001
                errors.append(f"{p}: {e}")
    raise TTSError("; ".join(errors) or f"no voice provider ({s.get('voice.provider')})")


# ------------------------------------------------------------------ stage
def make_voice(story: Story) -> dict:
    from .themes import story_theme
    s = load_settings()
    script = read_json(story.p("script.json"))
    text = spoken_text(script)
    ad = story.p("audio")
    ad.mkdir(parents=True, exist_ok=True)
    tokens = script_tokens(script)
    theme = story_theme(story.spec)
    used, voice_id, errors = None, "", []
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
                raw = elevenlabs_audio(text, ad / "cache")
                timing = ("engine", whisper_words(raw))
                voice_id = f"elevenlabs / {ec['voice_name']} / {ec['model']}"
            elif p == "sarvam":
                cfg = sarvam_config(theme)
                parts = sarvam_segments(script, ad / "cache", theme)
                raw = ad / "voice_raw.wav"
                windows = join_segments(parts, float(cfg["gap_s"]), raw)
                timing = ("sarvam", parts, windows)
                voice_id = f"{cfg['model']} / {cfg['speaker']} @ pace {cfg['pace']}"
            elif p == "kokoro":
                kc = kokoro_config()
                raw = kokoro_wav(text, ad / "cache")
                try:  # Kokoro gives no word timings; a recogniser times the script's words in the recording
                    timing = ("engine", whisper_words(raw))
                except Exception:  # noqa: BLE001
                    timing = ("estimated",)
                voice_id = f"kokoro / {kc['voice']} @ speed {kc['speed']}"
            elif p == "edge":
                raw = ad / "voice_raw.mp3"
                bounds = asyncio.run(_edge(text, *_edge_cfg(), raw))
                if not bounds:
                    raise TTSError("edge returned no word timings")
                timing = ("engine", bounds)
                voice_id = _edge_cfg()[0]
            else:
                raw = ad / "voice_raw.wav"
                _sapi(text, raw)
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
            "possibly_mispronounced": flags, "learned_respellings": learned, "words": ws}
    write_json(ad / "words.json", data)
    res = {"duration": round(dur, 2), "words": len(ws), "provider": used, "theme": theme, "voice": voice_id,
           "timing": method}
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
