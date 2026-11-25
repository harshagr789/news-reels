"""Music beds and sound effects. Licensed tracks placed in assets/music/<theme>/ (or assets/music/default/)
are used first; otherwise a simple bed is synthesised (no licensing questions). SFX are synthesised."""
from __future__ import annotations

import hashlib
import shutil
import wave
from pathlib import Path

import numpy as np

from .config import ROOT, load_settings

SR = 48000
GEN = ROOT / "assets" / "generated"
MOODS = {"finance": "pulse", "tech": "pulse", "ai": "pulse", "sports": "drive", "politics": "serious", "other": "pulse"}
# (bpm, chord progression as MIDI notes, bars per chord, drums)
MOOD_SPEC = {
    "pulse": (100, [[57, 60, 64, 67], [53, 57, 60, 64], [48, 55, 60, 64], [55, 59, 62, 67]], 2, "light"),
    "drive": (124, [[52, 59, 64, 67], [48, 55, 60, 64], [55, 59, 62, 67], [50, 57, 62, 66]], 2, "full"),
    "serious": (78, [[50, 57, 62, 65], [46, 53, 58, 62], [41, 48, 53, 57], [48, 55, 60, 64]], 2, "none"),
}


def _hz(m: float) -> float:
    return 440.0 * 2 ** ((m - 69) / 12)


def _lowpass(x: np.ndarray, cutoff: float) -> np.ndarray:
    f = np.fft.rfft(x)
    freqs = np.fft.rfftfreq(len(x), 1 / SR)
    f *= 1 / np.sqrt(1 + (freqs / cutoff) ** 4)
    return np.fft.irfft(f, len(x))


def _band(x: np.ndarray, lo: float, hi: float) -> np.ndarray:
    f = np.fft.rfft(x)
    freqs = np.fft.rfftfreq(len(x), 1 / SR)
    f *= (1 / np.sqrt(1 + (lo / np.maximum(freqs, 1)) ** 4)) * (1 / np.sqrt(1 + (freqs / hi) ** 4))
    return np.fft.irfft(f, len(x))


def _reverb(x: np.ndarray, seconds: float = 1.2, mix: float = 0.25, seed: int = 7) -> np.ndarray:
    rng = np.random.default_rng(seed)
    n = int(seconds * SR)
    ir = rng.standard_normal(n) * np.exp(-np.linspace(0, 7, n))
    ir = _lowpass(ir, 5000)
    ir /= np.sqrt((ir ** 2).sum())
    wet = np.fft.irfft(np.fft.rfft(x, len(x) + n) * np.fft.rfft(ir, len(x) + n), len(x) + n)[: len(x)]
    return (1 - mix) * x + mix * wet


def _write(path: Path, left: np.ndarray, right: np.ndarray | None = None) -> Path:
    right = left if right is None else right
    stereo = np.stack([left, right], axis=1)
    peak = np.abs(stereo).max() or 1
    data = (stereo / peak * 0.89 * 32767).astype(np.int16)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(data.tobytes())
    return path


def synth_bed(mood: str, seconds: float = 48.0) -> np.ndarray:
    bpm, chords, bars, drums = MOOD_SPEC[mood]
    beat = 60 / bpm
    n = int(seconds * SR)
    t = np.arange(n) / SR
    out = np.zeros(n)
    chord_len = bars * 4 * beat
    rng = np.random.default_rng(11)
    # pad: detuned saw-ish voices per chord, soft attack and release, crossfaded
    k = 0
    while k * chord_len < seconds:
        notes = chords[k % len(chords)]
        a, b = int(k * chord_len * SR), min(n, int(((k + 1) * chord_len + 0.8) * SR))
        tt = t[a:b] - t[a]
        env = np.minimum(1, tt / 0.6) * np.minimum(1, np.maximum(0, (chord_len + 0.8 - tt) / 0.8))
        seg = np.zeros(b - a)
        for m in notes:
            for det in (-0.08, 0.08):
                f0 = _hz(m + det)
                for h in range(1, 6):
                    seg += np.sin(2 * np.pi * f0 * h * tt + rng.uniform(0, 6.28)) / (h * 1.6)
        out[a:b] += seg * env * 0.05
        # bass on the root, pulsing on beats
        root = _hz(notes[0] - 12)
        pulse = np.exp(-((tt % beat) / (beat * 0.6)) * 3)
        out[a:b] += np.sin(2 * np.pi * root * tt) * pulse * env * (0.18 if mood != "serious" else 0.12)
        k += 1
    out = _lowpass(out, {"pulse": 2200, "drive": 3200, "serious": 1400}[mood])
    # drums
    kick_len = int(0.28 * SR)
    kt = np.arange(kick_len) / SR
    kick = np.sin(2 * np.pi * (45 * kt + (120 - 45) * 0.04 * (1 - np.exp(-kt / 0.04)))) * np.exp(-kt / 0.09)
    hat = _band(rng.standard_normal(int(0.05 * SR)), 6000, 12000) * np.exp(-np.arange(int(0.05 * SR)) / (0.012 * SR))
    hat /= np.abs(hat).max()
    nbeats = int(seconds / beat)
    for i in range(nbeats):
        pos = int(i * beat * SR)
        if drums == "full" or (drums == "light" and i % 2 == 0) or (drums == "none" and i % 4 == 0):
            e = min(n, pos + kick_len)
            out[pos:e] += kick[: e - pos] * (0.5 if drums != "none" else 0.25)
        if drums in ("full", "light"):
            for off in ((0.5,) if drums == "light" else (0.5, 0.0)):
                hp = int((i + off) * beat * SR)
                e = min(n, hp + len(hat))
                if hp < n:
                    out[hp:e] += hat[: e - hp] * (0.06 if drums == "light" else 0.09)
    out = _reverb(out, 1.4, 0.3)
    fade = int(0.05 * SR)
    out[:fade] *= np.linspace(0, 1, fade)
    out[-fade:] *= np.linspace(1, 0, fade)
    return out


def synth_whoosh() -> tuple[np.ndarray, np.ndarray]:
    rng = np.random.default_rng(3)
    n = int(0.5 * SR)
    x = _band(rng.standard_normal(n), 400, 7000)
    env = np.sin(np.linspace(0, np.pi, n)) ** 2 * np.linspace(0.6, 1, n)
    x = x / np.abs(x).max() * env
    pan = np.linspace(0, 1, n)
    return x * (1 - 0.6 * pan), x * (0.4 + 0.6 * pan)


def synth_pop() -> np.ndarray:
    n = int(0.16 * SR)
    t = np.arange(n) / SR
    f = 700 + 900 * (1 - np.exp(-t / 0.02))
    x = np.sin(2 * np.pi * np.cumsum(f) / SR) * np.exp(-t / 0.035)
    return _reverb(x, 0.3, 0.2)


def ensure_generated() -> dict:
    files = {"pulse": GEN / "music_pulse.wav", "drive": GEN / "music_drive.wav", "serious": GEN / "music_serious.wav",
             "whoosh": GEN / "sfx_whoosh.wav", "pop": GEN / "sfx_pop.wav"}
    for mood in MOOD_SPEC:
        if not files[mood].exists():
            _write(files[mood], synth_bed(mood))
    if not files["whoosh"].exists():
        _write(files["whoosh"], *synth_whoosh())
    if not files["pop"].exists():
        _write(files["pop"], synth_pop())
    return files


def pick_music(theme: str, seed: str) -> tuple[Path, str]:
    """A licensed track for the theme if any exist, else the generated bed for the theme's mood."""
    s = load_settings()
    base = Path(s.get("audio.music_dir", "assets/music"))
    base = base if base.is_absolute() else ROOT / base
    for folder in (base / theme, base / "default"):
        tracks = sorted(p for p in folder.glob("*") if p.suffix.lower() in (".mp3", ".wav", ".m4a", ".ogg")) \
            if folder.exists() else []
        if tracks:
            i = int(hashlib.sha1(seed.encode()).hexdigest(), 16) % len(tracks)
            return tracks[i], f"track:{tracks[i].name}"
    files = ensure_generated()
    mood = MOODS.get(theme, "pulse")
    return files[mood], f"generated:{mood}"


def _ebur(path: Path) -> tuple[float | None, float | None]:
    """Integrated loudness (LUFS) and true peak (dBTP) of an audio file, from ffmpeg's ebur128 summary."""
    import re
    import subprocess
    p = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-vn", "-af", "ebur128=peak=true",
                        "-f", "null", "-"], capture_output=True, text=True, errors="replace", timeout=300)
    tail = p.stderr[p.stderr.rfind("Summary:"):] if "Summary:" in p.stderr else ""
    i = re.search(r"I:\s+(-?[\d.]+) LUFS", tail)
    tp = re.search(r"Peak:\s+(-?[\d.]+) dBFS", tail)
    return (float(i.group(1)) if i else None), (float(tp.group(1)) if tp else None)


def music_gain_db(lufs: float | None, peak: float | None, target: float, ceiling: float = -1.0) -> float:
    """Gain that brings a track to the reference loudness without pushing its true peak over `ceiling`."""
    if lufs is None or lufs < -60:
        return 0.0
    g = target - lufs
    if peak is not None:
        g = min(g, ceiling - peak)
    return round(g, 2)


def _stage_music(src: Path, dst: Path, target: float | None) -> float:
    """Copy the music into the story as a 48 kHz WAV at the reference loudness (audio.music_lufs), so
    music_volume/music_duck mean the same for every track and mood."""
    import subprocess
    if target is None:
        shutil.copy2(src, dst)
        return 0.0
    g = music_gain_db(*_ebur(src), float(target))
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(src), "-vn", "-af", f"volume={g}dB", "-ar", str(SR),
                    "-ac", "2", "-c:a", "pcm_s16le", str(dst)], check=True, capture_output=True, timeout=300)
    return g


def stage_audio(story_dir: Path, theme: str) -> dict:
    """Copy music and SFX into the story folder (Remotion serves files from there)."""
    s = load_settings()
    ad = story_dir / "audio"
    ad.mkdir(parents=True, exist_ok=True)
    out = {}
    if s.get("audio.music", True):
        src, label = pick_music(theme, story_dir.name)
        dst = ad / "music.wav"
        target = s.get("audio.music_lufs", -16)
        try:
            gain = _stage_music(src, dst, target)
        except Exception:  # noqa: BLE001 - an unmeasured bed is still a bed
            dst = ad / f"music{src.suffix.lower()}"
            shutil.copy2(src, dst)
            gain = 0.0
        out["music"] = {"src": f"audio/{dst.name}", "label": label, "gain_db": gain}
    if s.get("audio.sfx", True):
        files = ensure_generated()
        for k in ("whoosh", "pop"):
            shutil.copy2(files[k], ad / f"sfx_{k}.wav")
        out["sfx"] = {"whoosh": "audio/sfx_whoosh.wav", "pop": "audio/sfx_pop.wav"}
    return out
