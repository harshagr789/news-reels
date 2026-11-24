"""Clip reels: one real moment from a video of a famous person or company, with its ORIGINAL sound. A large serif
headline sits on the footage for the first seconds, then only sentence subtitles remain (the news-outlet look,
e.g. The Washington Post's Instagram reels).

  python -m newsreels clip make <youtube url | video file> [--target "Jensen Huang"] [--start S --end E] ...
  python -m newsreels clip redo <clip folder> [--from moment|cut|frame|render|qc|export]
  python -m newsreels clip scan [--days 3]       newest videos on the target channels (config/clip_targets.yaml)
  python -m newsreels clip auto [--n 2]          make reels from the best new videos found by scan

Each clip lives in runs/clips/<date>_<slug>/:
  source.json      video metadata            transcript.json/.txt   words with source times
  moment.json      chosen passage + words    public/clip.mp4        the exact passage, loudness-normalised
  captions.json    subtitle chunks           track.json             9:16 crop path that follows the speaker
  timeline.json    Remotion props            render/reel.mp4 + cover.jpg + sheet.jpg, qc.json
"""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import yaml

from .config import ROOT, load_settings
from .util import now_iso, read_json, slug, write_json

STAGES = ["source", "transcript", "moment", "cut", "frame", "render", "qc", "export"]
HELPER = Path(__file__).with_name("ytdl_helper.py")
REMOTION = ROOT / "remotion"
DEFAULTS = {
    "min_s": 20, "max_s": 85,            # clip length the editor may pick (sentence edges can add a few seconds)
    "post_max_s": 90,                    # longest reel we make: Facebook Reels' limit (Meta's Reels API: 15 min)
    "instagram_max_s": 40,               # longer reels get an Instagram-only cut at the editor's ig_end (post.yaml
                                         # trim_to); null once a long Instagram post has gone through
    "agent_model": "claude-opus-5.5",    # model for the clip picker, editor and judge (null = agents.model)
    "agent_effort": "high",              # reasoning effort for those agents
    "judge_min_score": 7,                # the story judge's score (1-10) a moment needs
    "judge_rounds": 2,                   # times the editor may try again after the judge turns a moment down
    "visual_check": True,                # an agent looks at the rendered reel (cover, overlays, subtitles)
    "pick_pool": 45,                     # most candidate videos shown to the picker agent
    "headline_s": 3.4,                   # headline on screen (longer headlines get up to +1.2 s)
    "lead_s": 0.12, "tail_s": 0.45,      # air before the first and after the last word
    "margin_s": 6.0,                     # extra seconds downloaded on each side (alignment + sentence edges)
    "layout": "auto",                    # auto | crop (follow the speaker's face) | contain (whole frame, blurred fill)
    "captions_during_headline": True,    # True/False, or "translated" (only when the subtitles are a translation):
                                         # the opening line often is the hook; the outlets hide them
    "credit_after_headline": True,       # small "Video: <channel>" tag after the headline goes away
    "whisper_model": None,               # null = voice.whisper_model
    "whisper_model_multi": "small",      # whisper for videos not in English (Hindi, Hinglish ...)
    "max_source_min": 120,               # longest source video transcribed with whisper (no captions)
    "agent_timeout_min": 12,
    "fix_rounds": 3,
    "caption_max_chars": 62,
    "loudness_lufs": -14,
    "targets": "config/clip_targets.yaml",
    "max_height": 2160,                  # tallest source downloaded (4K crops stay sharp at 1080x1920)
    "compose": True,                     # cut the 9:16 picture from the source in Python (Lanczos, stack/slide
                                         # layouts, pop-up masks); False: Remotion crops the source (crop/contain)
    "analysis_width": 960,               # frame width for face/text analysis (small faces in wide shots)
    "turn_hold_s": 1.5,                  # shortest time the crop stays on one person in a two-shot
    "scan_shorts": False,                # also list each target's newest Shorts (native vertical originals)
    "scan_format_tags": True,            # look at each candidate's storyboard (talking head, two-shot, slides...)
    "scan_days": 3, "scan_per_channel": 10, "scan_min_source_s": 240, "scan_max_source_s": 10800,
}
NOISE = re.compile(r"^\[.*\]$|^\(.*\)$")
IG_MAX_S = 40.0  # Instagram cut (social-autopost saw longer reels rejected); clips.instagram_max_s trims to it
FILLER = re.compile(r"^(m+-?hm+|mm+-?hmm+|uh+-?huh|um+|uh+|hmm+|mhm)[.,!?]*$", re.I)  # backchannels whisper skips
SENT_END = re.compile(r"[.?!।॥][\"'”’)\]]*$")
EMOJI = re.compile("[\U0001F300-\U0001FAFF\u2600-\u27BF]")


def cfg(key: str):
    return load_settings().get(f"clips.{key}", DEFAULTS[key])


def log(msg: str, d: Path | None = None) -> None:
    line = f"[{datetime.now():%H:%M:%S}] {msg}"
    print(line, flush=True)
    if d is not None:
        with open(d / "log.txt", "a", encoding="utf-8") as fh:
            fh.write(line + "\n")


class SkipVideo(RuntimeError):
    """The video has no moment worth a reel (the story judge turned every try down)."""


def clip_agent(prompt: str, *, cwd: Path, log_file: Path, writes: list[Path], name: str,
               timeout_min: float | None = None, resume: str | None = None):
    """The picker, editor and judge agents: clips.agent_model at clips.agent_effort, allowed to write only
    `writes`."""
    from .agent import run_agent
    return run_agent(prompt, cwd=cwd, log=log_file, allow=[f"write({w})" for w in writes],
                     timeout_min=float(timeout_min or cfg("agent_timeout_min")), resume=resume, name=name,
                     model=cfg("agent_model"), effort=cfg("agent_effort"))


# ------------------------------------------------------------------ yt-dlp (news-media-agent's interpreter)
TRANSIENT = re.compile(r"HTTP Error (403|429|5\d\d)|timed out|Connection reset|Remote end closed|IncompleteRead|"
                       r"ffmpeg exited with code", re.I)
BOT_CHECK = re.compile(r"confirm you.{0,3}re not a bot|Sign in to confirm", re.I)
_COOKIES = {"refreshed": False}


def yt_cookies() -> Path:
    return load_settings().runs_dir / "yt_cookies.txt"


def refresh_yt_cookies() -> bool:
    """New YouTube visitor cookies from headless Edge (once per run). False when Edge could not get any."""
    if _COOKIES["refreshed"]:
        return False
    _COOKIES["refreshed"] = True
    s = load_settings()
    cmd = [s.get("paths.media_python", "python"), str(HELPER), str(s.path("news_media_agent")), "cookies",
           str(yt_cookies()), str(s.runs_dir / ".edge-yt-profile")]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
    except subprocess.TimeoutExpired:
        return False
    ok = p.returncode == 0 and yt_cookies().exists()
    print(f"  YouTube bot check: {'refreshed cookies from Edge' if ok else 'could not refresh cookies'}",
          file=sys.stderr)
    return ok


def ytdl(job: str, *args, timeout: int = 1200, retries: int = 1) -> dict:
    """Run one yt-dlp job with news-media-agent's interpreter. YouTube's throttling errors are usually
    temporary, so those are retried after a pause; its bot check is answered with fresh Edge cookies."""
    s = load_settings()
    cmd = [s.get("paths.media_python", "python"), str(HELPER), str(s.path("news_media_agent")), job, *map(str, args)]
    env = {**os.environ, "NEWSREELS_YT_COOKIES": str(yt_cookies())}
    attempt = 0
    while True:
        p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
                           env=env)
        lines = [x for x in (p.stdout or "").strip().splitlines() if x.startswith("{")]
        if p.returncode == 0 and lines:
            return json.loads(lines[-1])
        tail = (p.stderr or p.stdout or "").strip().splitlines()[-1:] or ["no output"]
        if BOT_CHECK.search(p.stderr or "") and refresh_yt_cookies():
            continue
        if attempt < retries and TRANSIENT.search(p.stderr or ""):
            attempt += 1
            time.sleep(20 * attempt)
            continue
        raise RuntimeError(f"yt-dlp {job} failed: {tail[0][:300]}")


def is_url(x: str) -> bool:
    return bool(re.match(r"https?://", x or ""))


def youtube_id(url: str) -> str | None:
    m = re.search(r"(?:v=|youtu\.be/|shorts/|live/)([\w-]{11})", url or "")
    return m.group(1) if m else None


def ffprobe(path: Path) -> dict:
    p = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                        "format=duration:stream=codec_type,width,height", "-of", "json", str(path)],
                       capture_output=True, text=True, check=True)
    d = json.loads(p.stdout)
    v = next((x for x in d.get("streams", []) if x.get("codec_type") == "video"), {})
    return {"duration": float(d.get("format", {}).get("duration") or 0), "width": v.get("width"),
            "height": v.get("height"), "audio": any(x.get("codec_type") == "audio" for x in d.get("streams", []))}


# ------------------------------------------------------------------ transcripts
def json3_words(data: dict) -> list[dict]:
    """Words with times from YouTube's json3 captions. `>>` (speaker change) marks the next word as a turn."""
    raw = []
    for ev in data.get("events") or []:
        segs = ev.get("segs") or []
        t0 = (ev.get("tStartMs") or 0) / 1000
        dur = (ev.get("dDurationMs") or 0) / 1000
        items = [(t0 + (sg.get("tOffsetMs") or 0) / 1000, sg.get("utf8") or "") for sg in segs]
        for i, (st, txt) in enumerate(items):
            turn_here = txt.lstrip().startswith(">>")
            toks = txt.replace(">>", " ").split()
            if not toks:
                continue
            en = items[i + 1][0] if i + 1 < len(items) else (t0 + dur if dur else st + 0.4 * len(toks))
            step = max(en - st, 0.05 * len(toks)) / len(toks)
            for k, tok in enumerate(toks):
                w = {"text": tok, "start": st + k * step, "end": st + (k + 1) * step}
                if turn_here and k == 0:
                    w["turn"] = True
                raw.append(w)
    raw.sort(key=lambda w: w["start"])
    out = raw
    for a, b in zip(out, out[1:]):
        if b["start"] > a["start"]:
            a["end"] = min(a["end"], b["start"])
    return [{**w, "start": round(w["start"], 3), "end": round(max(w["end"], w["start"] + 0.05), 3)} for w in out]


def transcript_lines(words: list[dict], max_words: int = 40, max_s: float = 16.0) -> list[dict]:
    """Sentence-sized lines. A line that had to be broken mid-sentence is marked `cont` (shown with "…")."""
    lines, cur = [], []

    def flush():
        if cur:
            prev = lines[-1] if lines else None
            cont = bool(prev) and not cur[0].get("turn") and not SENT_END.search(prev["text"]) \
                and cur[0]["start"] - prev["end"] <= 0.7
            lines.append({"start": cur[0]["start"], "end": cur[-1]["end"], "turn": bool(cur[0].get("turn")),
                          "cont": cont, "text": " ".join(w["text"] for w in cur)})
            cur.clear()
    for w in words:
        if cur and (w.get("turn") or len(cur) >= max_words or w["start"] - cur[0]["start"] > max_s
                    or w["start"] - cur[-1]["end"] > 1.5):
            flush()
        cur.append(w)
        if SENT_END.search(w["text"]) and len(cur) >= 4:
            flush()
    flush()
    return lines


def transcript_text(lines: list[dict]) -> str:
    return "\n".join(f"[{x['start']:.1f}-{x['end']:.1f}] {'>> ' if x['turn'] else ''}{'… ' if x.get('cont') else ''}"
                     f"{x['text']}" for x in lines) + "\n"


_wmodel = {}


def whisper_words(media: Path, prompt: str = "", start: float = 0.0, dur: float | None = None,
                  fast: bool = False, lang: str = "en") -> list[dict]:
    """Word times from faster-whisper (times relative to `start`). `fast` (greedy decoding, skips silence) is for
    whole-video transcripts used only to choose the moment; the cut clip is transcribed again carefully.
    English uses voice.whisper_model; other languages a multilingual model (clips.whisper_model_multi)."""
    import numpy as np
    from faster_whisper import WhisperModel
    name = (cfg("whisper_model") or load_settings().get("voice.whisper_model", "small.en")) if lang == "en" \
        else cfg("whisper_model_multi")
    if name not in _wmodel:
        _wmodel[name] = WhisperModel(name, device="cpu", compute_type="int8")
    cmd = ["ffmpeg", "-v", "error"] + (["-ss", f"{start:.3f}"] if start else []) + ["-i", str(media)]
    cmd += (["-t", f"{dur:.3f}"] if dur else []) + ["-vn", "-ar", "16000", "-ac", "1", "-f", "f32le", "-"]
    pcm = subprocess.run(cmd, capture_output=True, check=True).stdout
    segs, _ = _wmodel[name].transcribe(np.frombuffer(pcm, np.float32), word_timestamps=True, language=lang,
                                       beam_size=1 if fast else 5, vad_filter=fast,
                                       condition_on_previous_text=False, initial_prompt=prompt or None)
    return [{"text": w.word.strip(), "start": round(float(w.start), 3), "end": round(float(w.end), 3)}
            for s in segs for w in (s.words or []) if w.word.strip()]


def clip_lang(c: dict, info: dict) -> str:
    """The language spoken in the clip's video (--lang override, else YouTube's), "en" when unknown."""
    return ((c.get("overrides") or {}).get("lang") or info.get("language") or "en").split("-")[0].lower()


LANG_NAMES = {"hi": "Hindi", "ur": "Urdu", "bn": "Bengali", "ta": "Tamil", "te": "Telugu", "mr": "Marathi",
              "gu": "Gujarati", "kn": "Kannada", "ml": "Malayalam", "pa": "Punjabi", "or": "Odia", "as": "Assamese"}


def lang_name(lang: str) -> str:
    return LANG_NAMES.get(lang, lang)


def translate_chunks(d: Path, chunks: list[dict], m: dict, lang: str) -> list[str]:
    """English subtitle lines for subtitle chunks in another language (the clip-translator agent; one line per
    chunk, "" = merge into the neighbour). Cached in translation.json while the source lines stay the same."""
    from .agent import skill_text
    src = [x["text"] for x in chunks]
    cache = read_json(d / "translation.json", {}) or {}
    if cache.get("src") == src and len(cache.get("en") or []) == len(src):
        return cache["en"]
    out = d / "translation_out.json"
    names = [t for t in (m.get("glossary") or []) + list(m.get("verify") or []) if isinstance(t, str)][:30]
    lines = "\n".join(json.dumps({"i": i, "start": x["start"], "end": x["end"], "text": x["text"]}, ensure_ascii=False)
                      for i, x in enumerate(chunks))
    prompt = (skill_text("clip-translator") + "\n\n---\n"
              f"Language: {lang_name(lang)}. Speaker: {m.get('speaker')}. Headline: {m.get('headline')}\n"
              f"Caption (for context): {m.get('caption')}\nNames: {', '.join(names) or 'none'}\n"
              f"{len(chunks)} subtitle lines (seconds in the reel):\n{lines}\n\nWrite {out} (working folder {d}).")
    for attempt in range(2):
        out.unlink(missing_ok=True)
        clip_agent(prompt, cwd=d, log_file=d / "logs" / "clip-translator.log", writes=[out],
                   name=f"clip-translator {attempt + 1}", timeout_min=8)
        en = (read_json(out, {}) or {}).get("lines")
        if isinstance(en, list) and len(en) == len(src) and all(isinstance(x, str) for x in en):
            write_json(d / "translation.json", {"lang": lang, "src": src, "en": en})
            return en
        log(f"translator returned {len(en) if isinstance(en, list) else 'no'} lines for {len(src)}; "
            f"{'retrying' if attempt == 0 else 'keeping the original language'}", d)
    raise RuntimeError(f"could not translate the subtitles from {lang_name(lang)}")


def apply_translation(chunks: list[dict], en: list[str]) -> list[dict]:
    """Put the English lines on the chunks; an empty line merges its time into the previous chunk."""
    out: list[dict] = []
    for x, t in zip(chunks, en):
        t = re.sub(r"\s+", " ", t).strip()
        if not t:
            if out:
                out[-1]["end"] = x["end"]
            continue
        out.append({**x, "text": t})
    return out


# ------------------------------------------------------------------ moment checks
def norm_text(t: str) -> str:
    t = (t or "").lower().replace("’", "'").replace("‘", "'")
    t = re.sub(r"[^a-z0-9\u0900-\u0963\u0966-\u097f' ]+", " ", t).replace("'", "")  # keeps Devanagari (Hindi)
    return re.sub(r"\s+", " ", t).strip()


QUOTED = re.compile(r"(?:^|(?<=\s))[‘“\"']([^\n]+?)[’”\"'](?=[\s:,.!?;—-]|$)")


def headline_quotes(headline: str) -> list[str]:
    return [q for q in QUOTED.findall(headline or "") if len(q.split()) >= 2]


def words_between(words: list[dict], start: float, end: float, pad: float = 0.0) -> list[dict]:
    return [w for w in words if w["end"] > start - pad and w["start"] < end + pad and not NOISE.match(w["text"])]


def _within(w: dict, start: float, end: float) -> bool:
    """A word belongs to [start, end) when its middle does (very short words at an edge are not lost)."""
    return start - 0.01 <= (w["start"] + w["end"]) / 2 < end + 0.01


def _starts_sentence(ws: list[dict], k: int) -> bool:
    return k == 0 or bool(SENT_END.search(ws[k - 1]["text"])) or bool(ws[k].get("turn")) \
        or ws[k]["start"] - ws[k - 1]["end"] > 0.7


def _ends_sentence(ws: list[dict], k: int) -> bool:
    return k == len(ws) - 1 or bool(SENT_END.search(ws[k]["text"])) or bool(ws[k + 1].get("turn")) \
        or ws[k + 1]["start"] - ws[k]["end"] > 0.7


def sentence_snap(words: list[dict], st: float, en: float, lo: float, hi: float,
                  reach: float = 10.0) -> tuple[float, float] | None:
    """Move start back (or forward) to a sentence start and end forward (or back) to a sentence end, keeping the
    length within lo..hi. None when that is not possible."""
    ws = [w for w in words if not NOISE.match(w["text"])]
    inside = [i for i, w in enumerate(ws) if _within(w, st, en)]
    if not inside:
        return None
    i, j = inside[0], inside[-1]
    back = next((k for k in range(i, -1, -1) if _starts_sentence(ws, k)), None)
    fwd = next((k for k in range(i, j + 1) if _starts_sentence(ws, k)), None)
    for ni in [k for k in (back, fwd) if k is not None and abs(ws[i]["start"] - ws[k]["start"]) <= reach]:
        later = next((k for k in range(j, len(ws)) if _ends_sentence(ws, k)), None)
        earlier = next((k for k in range(j, ni - 1, -1) if _ends_sentence(ws, k)), None)
        for nj in [k for k in (later, earlier) if k is not None and abs(ws[k]["end"] - ws[j]["end"]) <= reach]:
            if nj >= ni and lo <= ws[nj]["end"] - ws[ni]["start"] <= hi:
                return ws[ni]["start"], ws[nj]["end"]
    return None


def boundary_problems(words: list[dict], st: float, en: float) -> list[str]:
    """The passage must start at a sentence start and end at a sentence end (or a clear pause / speaker change).
    Skipped for transcripts without punctuation (older automatic captions)."""
    ws = [w for w in words if not NOISE.match(w["text"])]
    if sum(1 for w in ws if SENT_END.search(w["text"])) < len(ws) / 60:
        return []
    inside = [i for i, w in enumerate(ws) if _within(w, st, en)]
    if not inside:
        return []
    errs = []
    i, j = inside[0], inside[-1]
    if not _starts_sentence(ws, i):
        before = " ".join(w["text"] for w in ws[max(0, i - 8):i])
        errs.append(f"start is mid-sentence (just before it: \"…{before}\"); start at the beginning of a sentence")
    if not _ends_sentence(ws, j):
        after = " ".join(w["text"] for w in ws[j + 1:j + 9])
        errs.append(f"end is mid-sentence (it continues: \"{after}…\"); end at the end of a sentence")
    return errs


COLD_OPEN = re.compile(r"^(because|whereas|which|plus|yeah|yes|right|exactly|uh|um|mm hmm|mhm|"
                       r"thats why|that is why)\b")  # matched against norm_text(); "and"/"but" openers are the judge's call


def check_moment(m: dict, words: list[dict], duration: float, fixed: tuple | None = None,
                 lang: str = "en") -> list[str]:
    errs = []
    try:
        st, en = float(m.get("start")), float(m.get("end"))
    except (TypeError, ValueError):
        return ["start and end must be numbers (seconds of the source video)"]
    lo, hi = float(cfg("min_s")), float(cfg("max_s"))
    if fixed:
        if abs(st - fixed[0]) > 1.0 or abs(en - fixed[1]) > 1.0:
            errs.append(f"keep the given range start={fixed[0]} end={fixed[1]}")
    else:
        if not lo <= en - st <= hi:
            errs.append(f"clip is {en - st:.1f} s; it must be {lo:.0f}-{hi:.0f} s")
        errs += boundary_problems(words, st, en)
        first = " ".join(w["text"] for w in words_between(words, st, en)[:3] if not NOISE.match(w["text"]))
        if COLD_OPEN.match(norm_text(first) or ""):
            errs.append(f"the clip opens on \"{first}…\", which leans on what came before; start where the thought "
                        "starts (include the host's question if needed) or pick another passage")
        beats = m.get("beats")
        if not isinstance(beats, dict) or not all(_num(beats.get(k)) for k in ("setup", "claim", "payoff")):
            errs.append("`beats` must give the setup, claim and payoff times: {\"setup\": s, \"claim\": s, "
                        "\"payoff\": s}")
        else:
            out = [k for k in ("setup", "claim", "payoff") if not st - 1.0 <= float(beats[k]) <= en + 1.0]
            if out:
                errs.append(f"the {', '.join(out)} ({', '.join(str(beats[k]) for k in out)}) must be inside the clip "
                            f"({st}-{en}); extend the clip or pick a passage that holds the whole story")
        # `ig_end` (the Instagram cut) is snapped to a sentence end or pause in _snap_moment; without one the
        # reel goes to Facebook only, so a missing or unusable ig_end never blocks the clip.
    if st < 0 or (duration and en > duration + 0.5):
        errs.append(f"start/end must be inside the video (0-{duration:.0f} s)")
    passage = norm_text(" ".join(w["text"] for w in words_between(words, st, en, pad=1.0)))
    if not passage:
        errs.append("no speech between start and end")
    h = (m.get("headline") or "").strip()
    n = len(h.split())
    if not 5 <= n <= 14 or len(h) > 95:
        errs.append(f"headline has {n} words / {len(h)} characters; use 8-13 words, at most 90 characters")
    if EMOJI.search(h):
        errs.append("no emojis in the headline")
    banned = [b for b in load_settings().get("script.banned_words", []) or [] if re.search(rf"\b{b}\b", h, re.I)]
    if banned:
        errs.append(f"avoid hype words in the headline: {', '.join(banned)}")
    for q in headline_quotes(h) if lang == "en" else []:  # a quote from a Hindi passage is a translation
        parts = [norm_text(x) for x in re.split(r"\.\.\.|…", q) if norm_text(x)]
        if passage and not all(p in passage for p in parts):
            errs.append(f"the quote ‘{q}’ is not word for word in the chosen passage")
    q = norm_text(m.get("quote") or "")
    if q and passage and q not in passage:
        errs.append("`quote` must be copied exactly from the chosen passage"
                    + (f" (in {lang_name(lang)}, as in the transcript)" if lang != "en" else ""))
    if len((m.get("caption") or "").strip()) < 40:
        errs.append("write a 2-3 paragraph `caption`")
    if lang != "en" and "translat" not in (m.get("caption") or "").lower():
        errs.append(f"say in the caption that the speaker spoke {lang_name(lang)} and the quotes/subtitles are "
                    "translated (e.g. 'Translated from Hindi.')")
    if not isinstance(m.get("hashtags"), list):
        errs.append("`hashtags` must be a list")
    return errs


def snap(words: list[dict], start: float, end: float) -> tuple[float, float]:
    """Move start/end onto word edges so no word is cut, with a little air - but never into the neighbouring
    words (captions in other languages put words back to back). A stray sentence fragment at either edge
    (under 3 s) is dropped."""
    ws = [w for w in words if not NOISE.match(w["text"])]
    inside = [i for i, w in enumerate(ws) if _within(w, start, end)]
    lead, tail = float(cfg("lead_s")), float(cfg("tail_s"))
    if not inside:
        return max(0.0, start - lead), end + tail
    i, j = inside[0], inside[-1]
    if not _starts_sentence(ws, i):
        k = next((k for k in range(i + 1, j + 1) if _starts_sentence(ws, k)), None)
        if k is not None and ws[k]["start"] - ws[i]["start"] < 3:
            i = k
    if not _ends_sentence(ws, j):
        k = next((k for k in range(j - 1, i - 1, -1) if _ends_sentence(ws, k)), None)
        if k is not None and ws[j]["end"] - ws[k]["end"] < 3:
            j = k
    start, end = ws[i]["start"], max(ws[j]["end"], ws[i]["start"] + 1)
    s, e = start - lead, end + tail
    if i > 0:  # words back to back (caption timings): no air at all rather than a sliver of the neighbour
        s = max(s, min(start, ws[i - 1]["end"] + 0.02))
    if j + 1 < len(ws):
        e = min(e, max(end - 0.02, ws[j + 1]["start"] - 0.02))
    return max(0.0, s), e


def align_delta(ref: list[dict], raw: list[dict], expected: float, max_off: float = 12.0) -> float | None:
    """Offset (raw time - source time) that lines the passage's first words up with the downloaded cut's words.
    Fillers ("Mm-hmm." from the other speaker) are left out: whisper rarely writes them. A match further than
    `max_off` s from where the download should have put it is a different sentence, not the passage. When the
    first words are not heard (garbled, cut by a keyframe), later 5-word runs of the passage are tried."""
    ref = [w for w in ref if not NOISE.match(w["text"]) and not FILLER.match(w["text"])]
    raw = [w for w in raw if not NOISE.match(w["text"]) and not FILLER.match(w["text"])]
    for k in (0, 6, 12, 18):
        run = ref[k:k + 5]
        if len(run) < 3:
            break
        i = match_index(run, raw, run[0]["start"] + expected, max_off=max_off)
        if i is not None:
            return raw[i]["start"] - run[0]["start"]
    return None


def audio_delta(raw: Path, words: list[dict], a: float, max_off: float = 12.0, step: float = 0.1) -> float | None:
    """Offset (raw time - source time) from the rhythm of speech: the downloaded audio's loudness over time
    against when the transcript's words are spoken, for shifts up to `max_off` s around `a` (where the download
    should start). Works in any language (whisper's Hindi text is too rough to match words). None when no
    shift clearly wins."""
    import numpy as np
    pcm = subprocess.run(["ffmpeg", "-v", "error", "-i", str(raw), "-vn", "-ar", "8000", "-ac", "1", "-f", "f32le",
                          "-"], capture_output=True, check=True).stdout
    x = np.frombuffer(pcm, np.float32)
    hop = int(8000 * step)
    n = len(x) // hop
    if n < 50:
        return None
    rms = np.sqrt((x[:n * hop].reshape(n, hop) ** 2).mean(axis=1) + 1e-12)
    kern = np.ones(3) / 3  # ~0.3 s smoothing: caption word times in other languages are coarse
    env = np.convolve(np.log(rms), kern, mode="same")
    env = (env - env.mean()) / (env.std() + 1e-9)
    span_s = n * step
    best = []
    for k in range(int(-max_off / step), int(max_off / step) + 1):
        s = k * step
        occ = np.zeros(n)
        for w in words:
            lo, hi = (w["start"] - a - s) / step, (w["end"] - a - s) / step
            if hi < 0 or lo > n:
                continue
            occ[max(0, int(lo)):min(n, int(hi) + 1)] = 1.0
        occ = np.convolve(occ, kern, mode="same")
        if occ.std() < 1e-6:
            continue
        occ = (occ - occ.mean()) / occ.std()
        best.append((float((env * occ).mean()), s))
    if not best or span_s < 10:
        return None
    best.sort(reverse=True)
    top, s_top = best[0]
    rival = max((r for r, s in best if abs(s - s_top) > 1.0), default=-1.0)
    if top < 0.12 or top - rival < 0.02 or abs(s_top) >= max_off - 0.5:  # a peak at the edge is no peak
        return None
    return -(a + s_top)


def heard_sentence_edges(heard: list[dict], s0: float, e0: float, lead: float, tail: float,
                         reach: float = 5.0) -> tuple[float, float]:
    """Final check with the careful transcription of the cut: if the clip starts or ends inside a sentence,
    widen it to the sentence edge when that is near (`reach` s), else drop a short trailing fragment."""
    ws = heard
    inside = [i for i, w in enumerate(ws) if _within(w, s0, e0)]
    if not inside:
        return s0, e0

    def starts(k):
        return (k == 0 and ws[0]["start"] > 0.7) or (k > 0 and (bool(SENT_END.search(ws[k - 1]["text"]))
                                                                or ws[k]["start"] - ws[k - 1]["end"] > 0.7))

    def ends(k):
        return bool(SENT_END.search(ws[k]["text"])) or (k + 1 < len(ws) and ws[k + 1]["start"] - ws[k]["end"] > 0.7)
    i, j = inside[0], inside[-1]
    if not starts(i):
        k = next((k for k in range(i - 1, -1, -1) if starts(k)), None)
        if k is not None and ws[i]["start"] - ws[k]["start"] <= reach:
            s0 = ws[k]["start"] - lead
    if not ends(j):
        k = next((k for k in range(j + 1, len(ws)) if ends(k)), None)
        if k is not None and ws[k]["end"] - ws[j]["end"] <= reach:
            e0 = ws[k]["end"] + tail
            if k + 1 < len(ws):
                e0 = min(e0, max(ws[k]["end"] + 0.08, ws[k + 1]["start"] - 0.05))
        else:
            e0 = trim_trailing_fragment(heard, s0, e0, tail)
    return s0, e0


def trim_trailing_fragment(heard: list[dict], s0: float, e0: float, tail: float, max_s: float = 2.5,
                           max_words: int = 6) -> float:
    """If the clip ends a few words into a new sentence ("…all using AI. Like,"), end it after the last full
    sentence instead. Uses whisper's punctuation, which marks sentence ends the source captions may lack."""
    inside = [w for w in heard if _within(w, s0, e0)]
    if len(inside) < 3 or SENT_END.search(inside[-1]["text"]):
        return e0
    for k in range(len(inside) - 2, max(-1, len(inside) - 2 - max_words), -1):
        if SENT_END.search(inside[k]["text"]):
            if inside[-1]["end"] - inside[k]["end"] <= max_s:
                return min(inside[k]["end"] + tail, max(inside[k]["end"] + 0.08, inside[k + 1]["start"] - 0.05))
            break
    return e0


def _tok_eq(a: str, b: str) -> bool:
    """Same word, or nearly (3+ letters, 80% alike): whisper and captions spell Hindi words, names and numbers
    differently ("ज़रूरी"/"जरूरी")."""
    if a == b:
        return True
    if len(a) < 3 or len(b) < 3 or a[0] != b[0]:
        return False
    import difflib
    return difflib.SequenceMatcher(None, a, b).ratio() >= 0.8


def _run_match(rt: list[str], raw: list[dict], i: int) -> tuple[int, int]:
    """How many of the reference tokens `rt` are heard from raw[i] on, allowing one word to be heard as two
    ("goalpost" ~ "goal" "post") or two as one; returns (hits, index of the last raw word used)."""
    j, k, hits = i, 0, 0
    while k < len(rt) and j < len(raw):
        a = norm_text(raw[j]["text"]).replace(" ", "")
        if _tok_eq(a, rt[k]):
            hits, j, k = hits + 1, j + 1, k + 1
        elif j + 1 < len(raw) and a + norm_text(raw[j + 1]["text"]).replace(" ", "") == rt[k]:
            hits, j, k = hits + 1, j + 2, k + 1
        elif k + 1 < len(rt) and rt[k] + rt[k + 1] == a:
            hits, j, k = hits + 2, j + 1, k + 2
        else:
            j, k = j + 1, k + 1
    return hits, j - 1


def match_span(ref: list[dict], raw: list[dict], expected: float,
               max_off: float | None = None) -> tuple[int, int] | None:
    """(first, last) indices in `raw` where the word run `ref` (3-5 words) is heard, nearest the expected time
    (and no further from it than `max_off` s)."""
    if len(ref) < 3:
        return None
    rt = [norm_text(w["text"]).replace(" ", "") for w in ref]
    best = None
    for i in range(len(raw)):
        if max_off is not None and abs(raw[i]["start"] - expected) > max_off:
            continue
        hits, last = _run_match(rt, raw, i)
        if hits >= min(3, len(rt)) and (best is None or abs(raw[i]["start"] - expected)
                                         < abs(raw[best[0]]["start"] - expected)):
            best = (i, last)
    return best


def match_index(ref: list[dict], raw: list[dict], expected: float, max_off: float | None = None) -> int | None:
    """Index in `raw` where the word run `ref` (3-5 words) is heard, nearest to the expected raw time."""
    span = match_span(ref, raw, expected, max_off)
    return span[0] if span else None


# ------------------------------------------------------------------ names and terms
_COMMON = set("""a an and are as at but by for from he her his how i if in is it its me my no not of on or our she so
that the their them then there these they this those to us was we what when where which who why will with you your
yes okay ok well now just like also because right really oh um uh""".split())


def glossary(*texts: str, names: tuple = (), limit: int = 16) -> list[str]:
    """Names and product terms (inner capitals, acronyms, letters+digits) to help whisper spell them. Kept short:
    a long prompt makes whisper skip speech."""
    out: list[str] = [n for n in names if n]
    for t in texts:
        for w in re.findall(r"[A-Za-z0-9][\w’'&.-]*[A-Za-z0-9]", t or ""):
            w = w.strip(".")
            special = any(c.isupper() for c in w[1:]) or (any(c.isdigit() for c in w) and any(c.isalpha() for c in w))
            if special and w.lower() not in _COMMON and w not in out:
                out.append(w)
    return out[:limit]


def proper_nouns(*texts: str) -> list[str]:
    """Names the editor wrote (headline, post caption): "Anthropic", "OpenAI", "Cowen". Skipped: words that only
    start a sentence, words the editor also wrote in lower case ("a bot" vs "Grok Bot"), and plain title-case
    words seen only inside a longer name ("Google Ads", "Crick Institute")."""
    lower_words = {w for t in texts for w in re.findall(r"\b[a-z][\w’'-]*", t or "")}
    seen: dict[str, bool] = {}
    runs: list[str] = []
    for t in texts:
        for sent in re.split(r"(?<=[.!?:])\s+|\n+", t or ""):
            toks = [re.sub(r"(’s|'s)$", "", w.strip(".-")) for w in re.findall(r"[\w’'&.-]+", sent)]
            run: list[str] = []
            for w in toks + [""]:  # multi-word names: "Google Ads", "Children's Cancer Institute"
                if w[:1].isupper() and w.lower() not in _COMMON:
                    run.append(w)
                    continue
                if len(run) >= 2 and " ".join(run) not in runs:
                    runs.append(" ".join(run))
                run = []
    for t in texts:
        for sent in re.split(r"(?<=[.!?:])\s+|\n+", t or ""):
            toks = [re.sub(r"(’s|'s)$", "", w.strip(".-")) for w in re.findall(r"[\w’'&.-]+", sent)]
            for k, w in enumerate(toks):
                if k == 0 or len(w) < 3 or not w[:1].isupper() or w.lower() in _COMMON or w.lower() in lower_words:
                    continue
                prev_cap = toks[k - 1][:1].isupper() and k - 1 > 0
                nxt_cap = k + 1 < len(toks) and toks[k + 1][:1].isupper()
                seen[w] = seen.get(w, False) or not (prev_cap or nxt_cap)
    special = lambda w: any(c.isupper() for c in w[1:]) or any(c.isdigit() for c in w)  # noqa: E731
    return runs + [w for w, alone in seen.items() if alone or special(w)]


def fix_terms(text: str, terms: list[str]) -> str:
    """Respell split or lower-cased names whisper wrote differently ("alpha genome" -> "AlphaGenome",
    "anthropic" -> "Anthropic", "open AI" -> "OpenAI", "roman ugarte" -> "Roman Ugarte")."""
    for term in terms:
        if len(term) < 3:
            continue
        if " " in term:
            text = re.sub(r"\b" + r"\s+".join(map(re.escape, term.split())) + r"\b", term, text, flags=re.I)
            continue
        parts = re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+", term)
        if len(parts) > 1 or term != term.lower():
            pat = r"\b" + r"[\s-]?".join(map(re.escape, parts or [term])) + r"\b"
            text = re.sub(pat, term, text, flags=re.I)
    return text


def near_term(word: str, terms: list[str], min_ratio: float = 0.8) -> str | None:
    """The editor's name for a capitalized word whisper spelled slightly differently ("Ruben" -> "Rubin",
    "RubenHPC" -> "Rubin HPC"): same first letter, nearly the same letters, not a common word."""
    import difflib
    core = re.sub(r"^[^\w]+|[^\w]+$", "", word)
    if len(core) < 4 or not core[:1].isupper() or core.lower() in _COMMON:
        return None
    best, score = None, min_ratio
    for t in terms:
        key = t.replace(" ", "")
        if len(key) < 4 or key.lower() == core.lower() or key[:1].lower() != core[:1].lower() \
                or abs(len(key) - len(core)) > 2:
            continue
        r = difflib.SequenceMatcher(None, core.lower(), key.lower()).ratio()
        if r >= score:
            best, score = t, r
    return best


def apply_subtitle_fixes(text: str, fixes, unmatched: list | None = None) -> str:
    """The editor's/visual check's corrections for words speech recognition got wrong ({"heard": "CRADM",
    "write": "kratom"}). Matched loosely - ignoring case and punctuation, and allowing a near spelling of the
    heard words ("two worked" also finds "two word") - since the fixer may not see the exact subtitle text.
    Fixes that match nothing are added to `unmatched`."""
    import difflib
    for f in fixes if isinstance(fixes, list) else []:
        if not isinstance(f, dict):
            continue
        heard, write = str(f.get("heard") or "").strip(), str(f.get("write") or "").strip()
        if not heard or not write:
            continue
        pat = r"(?<!\w)" + r"[\W_]*".join(map(re.escape, heard.split())) + r"(?!\w)"
        new = re.sub(pat, write, text, flags=re.I)
        if new == text:
            toks, n, key = text.split(" "), len(heard.split()), norm_text(heard)
            for i in range(len(toks) - n + 1):
                win = " ".join(toks[i:i + n])
                if norm_text(win) and difflib.SequenceMatcher(None, norm_text(win), key).ratio() >= 0.85 \
                        and norm_text(win) != norm_text(write):
                    trail = re.search(r"[^\w]*$", win).group(0)
                    new = " ".join(toks[:i] + [write + trail] + toks[i + n:])
                    break
        if new == text and unmatched is not None and norm_text(write) not in norm_text(text):
            unmatched.append(heard)
        text = new
    return text


def apply_cue_fixes(chunks: list[dict], fixes) -> list[str]:
    """Whole-subtitle rewrites from the visual check ({"at": <reel s inside the cue>, "heard": "<the cue's
    text>", "write": "<corrected cue>"}), for lines too garbled to fix word by word (and for translated
    subtitles). Matched by time, then checked against the text, so a re-cut that moved the cues doesn't rewrite
    the wrong one. A "|" in `write` splits the cue where the speaker changes, its time shared by length.
    Returns the fixes that matched no cue."""
    import difflib
    missed = []
    for f in fixes if isinstance(fixes, list) else []:
        if not (isinstance(f, dict) and _num(f.get("at")) and str(f.get("write") or "").strip()):
            continue
        at, key = float(f["at"]), norm_text(str(f.get("heard") or ""))
        write = str(f["write"]).strip()
        x = next((x for x in chunks if x["start"] - 0.05 <= at < x["end"] + 0.05), None)
        if x and (not key or difflib.SequenceMatcher(None, norm_text(x["text"]), key).ratio() >= 0.6):
            parts = [p.strip() for p in write.split("|") if p.strip()]
            x["text"] = parts[0]
            if len(parts) > 1:
                k, total = chunks.index(x), sum(len(p) for p in parts)
                a, span, new = x["start"], x["end"] - x["start"], []
                for p in parts:
                    d = max(min(0.8, span / len(parts)), span * len(p) / total)
                    new.append({**x, "start": round(a, 3), "end": round(min(x["end"], a + d), 3), "text": p})
                    a += d
                new[-1]["end"] = x["end"]
                chunks[k:k + 1] = new
        elif not (x and norm_text(x["text"]) == norm_text(write.replace("|", " "))):
            missed.append(str(f.get("heard") or write))
    return missed


def fix_word_terms(words: list[dict], terms: list[str]) -> list[dict]:
    """fix_terms on a word list: "alpha" + "genome" become one word "AlphaGenome" (keeping punctuation), and
    near-misses of the editor's names take the editor's spelling (near_term)."""
    keys = {norm_text(t).replace(" ", ""): t for t in terms if " " not in t and len(t) >= 3}
    out: list[dict] = []
    i = 0
    while i < len(words):
        for n in (3, 2):
            run = words[i:i + n]
            if len(run) == n and norm_text("".join(w["text"] for w in run)).replace(" ", "") in keys:
                term = keys[norm_text("".join(w["text"] for w in run)).replace(" ", "")]
                trail = re.search(r"[^\w]*$", run[-1]["text"]).group(0)
                out.append({**run[0], "text": term + trail, "end": run[-1]["end"]})
                i += n
                break
        else:
            text = fix_terms(words[i]["text"], terms)
            m = re.match(r"^([^\w]*)(.*?)((?:['’]s)?[^\w]*)$", text)
            near = near_term(m.group(2), terms) if m and text == words[i]["text"] else None
            out.append({**words[i], "text": m.group(1) + near + m.group(3) if near else text})
            i += 1
    return out


def _punct_share(ws: list[dict]) -> float:
    return sum(bool(re.search(r"[.,?!;:]$", w["text"])) for w in ws) / max(1, len(ws))


def prefer_captions(heard: list[dict], ref: list[dict]) -> bool:
    """Whisper sometimes returns a cut as one unpunctuated run with missing words (subtitles like "the you know
    uploads of the videos" and gaps); the uploader's own captions are then the better subtitles. Automatic
    captions have no punctuation, so they never win this way."""
    return len(ref) >= 8 and _punct_share(heard) < 0.04 and _punct_share(ref) >= 0.08


def consensus_fix(heard: list[dict], ref: list[dict], min_ratio: float = 0.6) -> list[dict]:
    """Where whisper and the video's own captions disagree on a single similar-sounding word between agreeing
    neighbours ("base hairs" vs "base pairs"), take the captions' word (keeping whisper's timing/punctuation)."""
    import difflib
    a = [norm_text(w["text"]) for w in heard]
    b = [norm_text(w["text"]) for w in ref]
    out = [dict(w) for w in heard]
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op != "replace" or i2 - i1 != j2 - j1 or i2 - i1 > 2:
            continue
        for i, j in zip(range(i1, i2), range(j1, j2)):
            if a[i] and b[j] and difflib.SequenceMatcher(None, a[i], b[j]).ratio() >= min_ratio:
                core = re.sub(r"^[^\w]+|[^\w]+$", "", ref[j]["text"])
                lead = re.match(r"^[^\w]*", out[i]["text"]).group(0)
                trail = re.search(r"[^\w]*$", out[i]["text"]).group(0)
                if out[i]["text"][len(lead):][:1].isupper():
                    core = core[:1].upper() + core[1:]
                out[i]["text"] = lead + core + trail
    return out


# ------------------------------------------------------------------ subtitles
def _merge_fragments(words: list[dict]) -> list[dict]:
    """Whisper sometimes splits a word ("AI" + "-native", "it" + "'s"): glue such pieces to the word before."""
    out: list[dict] = []
    for w in words:
        if out and re.match(r"^(-\w|'\w|’\w|[.,!?;:%])", w["text"]) and w["start"] - out[-1]["end"] < 0.3:
            out[-1] = {**out[-1], "text": out[-1]["text"] + w["text"], "end": w["end"]}
        else:
            out.append(dict(w))
    return out


def caption_chunks(words: list[dict], max_chars: int = 62, max_s: float = 4.2, gap: float = 0.8) -> list[dict]:
    """Sentence-level subtitle chunks (one or two lines), the way news outlets caption clips."""
    chunks, cur = [], []

    def text(ws):
        return " ".join(w["text"] for w in ws)

    def flush():
        if cur:
            chunks.append({"start": cur[0]["start"], "end": cur[-1]["end"], "text": text(cur)})
            cur.clear()
    ws = _merge_fragments(words)
    ws = [w for w in ws if not NOISE.match(w["text"])]

    def tail_of_sentence(k: int) -> list[dict]:
        out = []
        for w in ws[k:k + 3]:
            out.append(w)
            if SENT_END.search(w["text"]):
                return out
        return []
    for k, w in enumerate(ws):
        if cur and (w.get("turn") or w["start"] - cur[-1]["end"] > gap or w["end"] - cur[0]["start"] > max_s + 1.2):
            flush()
        elif cur and (len(text(cur + [w])) > max_chars or w["end"] - cur[0]["start"] > max_s):
            rest = tail_of_sentence(k)  # keep a sentence's last one or two words with it
            if 0 < len(rest) <= 2 and len(text(cur + rest)) <= max_chars + 16:
                pass
            elif 0 < len(rest) <= 3 and len(cur) >= 4:
                # too long to keep together: split into two balanced halves (prefer after a comma) instead
                # of leaving a lonely "the semiconductor." on screen
                target = len(text(cur + rest)) / 2
                cut = min(range(2, len(cur)), key=lambda s: abs(len(text(cur[:s])) - target)
                          - (8 if cur[s - 1]["text"].endswith(",") else 0))
                carry = cur[cut:]
                del cur[cut:]
                flush()
                cur.extend(carry)
            else:
                flush()
        cur.append(w)
        if SENT_END.search(w["text"]) and len(text(cur)) >= 18:
            flush()
        elif w["text"].endswith((",", ";", ":")) and len(text(cur)) >= 40:
            flush()
    flush()
    chunks = merge_orphans(chunks, max_chars + 16)
    for a, b in zip(chunks, chunks[1:]):
        a["end"] = min(a["end"] + 0.35, b["start"]) if b["start"] - a["end"] < 0.6 else a["end"] + 0.35
    if chunks:
        chunks[-1]["end"] += 0.35
    for c in chunks:
        c["text"] = re.sub(r"\s+", " ", c["text"]).strip()
        c["start"], c["end"] = round(c["start"], 3), round(max(c["end"], c["start"] + 0.6), 3)
    return chunks


def merge_orphans(chunks: list[dict], max_chars: int) -> list[dict]:
    """A one- or two-word subtitle on its own ("2010.", left over after a pause) joins the previous chunk
    when that one does not end a sentence, else the next chunk, if the result still fits."""
    out = [dict(c) for c in chunks]
    i = 0
    while i < len(out):
        c = out[i]
        if len(c["text"].split()) <= 2:
            prev = out[i - 1] if i > 0 else None
            nxt = out[i + 1] if i + 1 < len(out) else None
            if prev and not SENT_END.search(prev["text"]) and len(prev["text"]) + 1 + len(c["text"]) <= max_chars:
                prev["text"], prev["end"] = prev["text"] + " " + c["text"], c["end"]
                del out[i]
                continue
            if nxt and not SENT_END.search(c["text"]) and len(c["text"]) + 1 + len(nxt["text"]) <= max_chars:
                nxt["text"], nxt["start"] = c["text"] + " " + nxt["text"], c["start"]
                del out[i]
                continue
        i += 1
    return out


def after_headline(chunks: list[dict], hs: float) -> list[dict]:
    """Subtitles start when the headline goes; a chunk mostly spoken under the headline is dropped. When the
    first subtitle continues a sentence begun under the headline it starts with "…", so it doesn't read as
    a complete thought."""
    out, prev = [], None
    for x in chunks:
        if x["end"] - hs >= max(0.6, 0.5 * (x["end"] - x["start"])):
            text = x["text"]
            if not out and prev and not SENT_END.search(prev["text"]) and not text.startswith("…"):
                text = "…" + text
            out.append({**x, "start": max(x["start"], hs), "text": text})
        prev = x
    return out


def smart_quotes(t: str) -> str:
    t = re.sub(r"(^|[\s(\[—-])'", r"\1‘", t)
    t = re.sub(r"(^|[\s(\[—-])\"", r"\1“", t)
    t = t.replace("'", "’").replace('"', "”")
    return re.sub(r"^([^\w]*)(\w)", lambda m: m.group(1) + m.group(2).upper(), t)  # ‘far more…’ -> ‘Far more…’


def srt(chunks: list[dict]) -> str:
    def ts(t):
        ms = int(round(t * 1000))
        h, ms = divmod(ms, 3600000)
        m, ms = divmod(ms, 60000)
        s, ms = divmod(ms, 1000)
        return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"
    return "".join(f"{i}\n{ts(c['start'])} --> {ts(c['end'])}\n{c['text']}\n\n" for i, c in enumerate(chunks, 1))


# ------------------------------------------------------------------ framing (9:16 crop that follows the speaker)
def _median(xs: list[float], k: int) -> list[float]:
    h = k // 2
    return [sorted(xs[max(0, i - h):i + h + 1])[len(xs[max(0, i - h):i + h + 1]) // 2] for i in range(len(xs))]


def _mean(xs: list[float], k: int) -> list[float]:
    h = k // 2
    return [sum(xs[max(0, i - h):i + h + 1]) / len(xs[max(0, i - h):i + h + 1]) for i in range(len(xs))]


def main_faces(samples: list[list], cuts: set[int], window: int = 7,
               speaker_x: list[float | None] | None = None) -> list[list | None]:
    """The speaker's face per sample. Around each sample (±`window` samples, same camera shot) detections are
    grouped by position and the group with the most face area wins, so a short or static false detection
    (a hand, a plant, a poster) or a small face in the background loses, and a moving handheld camera is
    followed. Detections low in the frame count less. In a two-shot (another face of comparable size), the face
    whose mouth moves clearly more is the speaker (the listener's face can be the bigger one). `speaker_x[i]`
    (optional, from speaker_turns) names the speaker per sample - per speaking turn rather than per shot."""
    n = len(samples)
    bounds = [0] + sorted(c for c in cuts if 0 < c < n) + [n]
    shot = [0] * n
    for k, (a, b) in enumerate(zip(bounds, bounds[1:])):
        for i in range(a, b):
            shot[i] = k
    speaker = {k: _shot_speaker([f for j in range(a, b) for f in samples[j]])
               for k, (a, b) in enumerate(zip(bounds, bounds[1:]))}
    out: list[list | None] = [None] * n
    for i in range(n):
        if not samples[i]:
            continue
        lo_i, hi_i = max(0, i - window), min(n, i + window + 1)
        dets = [f for j in range(lo_i, hi_i) if shot[j] == shot[i] for f in samples[j]]
        groups = _face_groups(dets)
        best = max(groups, key=lambda g: g["score"])
        sp = speaker_x[i] if speaker_x and i < len(speaker_x) and speaker_x[i] is not None else speaker[shot[i]]
        if sp:  # the shot's speaker, when they are in this window
            near = [g for g in groups if g["lo"] - 0.03 <= sp <= g["hi"] + 0.03]
            best = max(near, key=lambda g: g["score"]) if near else best
        mine = [f for f in samples[i] if best["lo"] - 0.02 <= f[0] + f[2] / 2 <= best["hi"] + 0.02]
        if mine:
            out[i] = max(mine, key=lambda f: f[2] * f[3])
    return out


def _face_groups(dets: list[list]) -> list[dict]:
    """Detections grouped by horizontal position: {"lo", "hi" (centre x range), "score" (face area, less for
    faces low in the frame), "mouth" (mouth-motion values)}."""
    groups: list[dict] = []
    for f in sorted(dets, key=lambda d: d[0] + d[2] / 2):
        cx = f[0] + f[2] / 2
        weight = f[2] * f[3] * (0.4 if f[1] + f[3] / 2 > 0.65 else 1.0)
        g = groups[-1] if groups and cx - groups[-1]["hi"] <= 0.06 else None
        if g is None:
            g = {"lo": cx, "hi": cx, "score": 0.0, "mouth": [], "xs": []}
            groups.append(g)
        g["hi"] = cx
        g["score"] += weight
        g["xs"].append(cx)
        if len(f) > 4 and f[4] is not None:
            g["mouth"].append(f[4])
    return groups


def _shot_speaker(dets: list[list]) -> float | None:
    """In a camera shot with two or more faces of comparable size (a two-shot), the centre x of the face whose
    mouth moves clearly more over the whole shot - the speaker; a listener can have the bigger face. Else the
    biggest face. Decided per shot, so the crop doesn't jump between them with every nod. None for one face."""
    groups = _face_groups(dets)
    if len(groups) < 2:
        return None
    top = max(g["score"] for g in groups)

    def med(g):
        return sorted(g["mouth"])[len(g["mouth"]) // 2]
    rivals = sorted((g for g in groups if g["score"] >= 0.4 * top and len(g["mouth"]) >= 5), key=med)
    if len(rivals) >= 2 and med(rivals[-1]) >= 4.0 and med(rivals[-1]) >= 1.5 * med(rivals[-2]):
        xs = sorted(rivals[-1]["xs"])
        return xs[len(xs) // 2]
    xs = sorted(max(groups, key=lambda g: g["score"])["xs"])  # unclear: the biggest face, for the whole shot
    return xs[len(xs) // 2]


def keep_faces_inside(keys: list[list[float]], main: list[list | None], fps: float, crop_w: float,
                      index: list[int] | None = None) -> list[list[float]]:
    """Shift the crop where the speaker's face would be cut by its edge (smoothing lags behind fast moves).
    `index[k]` (optional) is the sample keys[k] belongs to (else taken from its time)."""
    lo, hi = crop_w / 2, 1 - crop_w / 2
    out = []
    for k, (t, cx) in enumerate(keys):
        i = index[k] if index is not None else int(t * fps + 1e-6)
        f = main[i] if 0 <= i < len(main) else None
        if f and f[2] < crop_w * 0.9:
            left, right = cx - crop_w / 2, cx + crop_w / 2
            pad = 0.15 * f[2]
            if f[0] - pad < left:
                cx -= left - (f[0] - pad)
            elif f[0] + f[2] + pad > right:
                cx += (f[0] + f[2] + pad) - right
        out.append([t, round(min(hi, max(lo, cx)), 4)])
    return out


def track_from_samples(samples: list[list], cuts: set[int], fps: float, crop_w: float,
                       deadzone: float = 0.03, cut_times: dict[int, float] | None = None,
                       fill_x: list[float | None] | None = None) -> list[list[float]]:
    """samples[i] = faces [(x, y, w, h) normalised] at time i/fps. Returns keyframes [[t, cx]]: the crop centre
    follows the speaker's face (main_faces), steady (median + mean + dead zone) and jumps only on scene cuts.
    Optional: `cut_times[i]` = the exact second of the cut before sample i (the jump lands on the cut frame, not
    up to one sample later); `fill_x[i]` = where to look in a shot without any face (B-roll: its most salient
    part) instead of the centre."""
    n = len(samples)
    lo, hi = crop_w / 2, 1 - crop_w / 2
    bounds = [0] + sorted(c for c in cuts if 0 < c < n) + [n]
    main = main_faces(samples, cuts)
    keys: list[list[float]] = []
    index: list[int] = []
    for a, b in zip(bounds, bounds[1:]):
        if b <= a:
            continue
        xs: list[float | None] = [f[0] + f[2] / 2 if f else None for f in main[a:b]]
        known = [x for x in xs if x is not None]
        if not known:
            fx = [v for v in (fill_x or [])[a:b] if v is not None]
            filled = [sorted(fx)[len(fx) // 2] if fx else 0.5] * len(xs)
        else:
            filled, last = [], None
            first = known[0]
            for x in xs:
                last = x if x is not None else last
                filled.append(last if last is not None else first)
        sm = _mean(_median(filled, 5), max(3, int(fps * 1.4) | 1))
        cam = sm[0]
        for i, v in enumerate(sm):
            if abs(v - cam) > deadzone:
                cam += (v - cam) - math.copysign(deadzone, v - cam)
            t = (a + i) / fps
            if i == 0 and cut_times and a in cut_times:
                t = float(cut_times[a])
            c = round(min(hi, max(lo, cam)), 4)
            if i == 0 and keys:
                keys.append([round(max(keys[-1][0], t - 0.001), 3), keys[-1][1]])
                index.append(index[-1])
            keys.append([round(t, 3), c])
            index.append(a + i)
    return keep_faces_inside(keys, main, fps, crop_w, index)


def scene_layouts(samples: list[list], cuts: set[int], fps: float, duration: float,
                  min_face_share: float = 0.35, min_gap_s: float = 2.0) -> list[list]:
    """[[start, end, 'crop'|'contain']] per camera shot: shots where a face is seen follow the speaker; charts,
    slides and wide shots without a usable face (a whole shot, or 2 s and more of one) show the whole frame,
    because a crop would cut the graphic."""
    n = len(samples)
    bounds = [0] + sorted(c for c in cuts if 0 < c < n) + [n]
    labels = ["crop"] * n
    for a, b in zip(bounds, bounds[1:]):
        if b <= a:
            continue
        if sum(1 for x in samples[a:b] if x) / (b - a) < min_face_share:
            labels[a:b] = ["contain"] * (b - a)
            continue
        i = a
        while i < b:
            if samples[i]:
                i += 1
                continue
            j = i
            while j < b and not samples[j]:
                j += 1
            if (j - i) / fps >= min_gap_s:
                labels[i:j] = ["contain"] * (j - i)
            i = j
    out: list[list] = []
    for i, mode in enumerate(labels):
        t = round(i / fps, 3)
        if out and out[-1][2] == mode:
            continue
        if out:
            out[-1][1] = t
        out.append([t, round(duration, 3), mode])
    return steady_layouts(out, duration) or [[0.0, round(duration, 3), "crop"]]


def steady_layouts(segs: list[list], duration: float, min_s: float = 2.0, max_rate: float = 1 / 6) -> list[list]:
    """Avoid a jumpy picture: segments shorter than `min_s` join a neighbour, and when the layout would still
    switch more than once every 6 s (fast-cut films), the whole clip uses the layout that covers most time."""
    segs = [list(s) for s in segs]
    changed = True
    while changed and len(segs) > 1:
        changed = False
        for i, (a, b, _) in enumerate(segs):
            if b - a < min_s - 1e-6:
                j = i - 1 if i > 0 else i + 1
                segs[j][0], segs[j][1] = min(segs[j][0], a), max(segs[j][1], b)
                del segs[i]
                merged = []
                for s in segs:
                    if merged and merged[-1][2] == s[2]:
                        merged[-1][1] = s[1]
                    else:
                        merged.append(s)
                segs, changed = merged, True
                break
    if len(segs) - 1 > max(2.0, duration * max_rate):
        total: dict[str, float] = {}
        for a, b, mode in segs:
            total[mode] = total.get(mode, 0.0) + b - a
        return [[0.0, round(duration, 3), max(total, key=total.get)]]
    return segs


def headline_position(samples: list[list], fps: float, until: float, layout: str) -> str:
    if layout == "contain":
        return "top"
    ys = [f[1] + f[3] / 2 for faces in samples[:max(1, int(until * fps))] for f in faces]
    return "top" if ys and sum(ys) / len(ys) > 0.58 else "bottom"


def gray_frames(video: Path, fps: float, width: int = 640):
    import numpy as np
    info = ffprobe(video)
    hh = int(round(width * info["height"] / info["width"] / 2)) * 2
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(video), "-vf",
                          f"fps={fps},scale={width}:{hh},format=gray", "-f", "rawvideo", "-"],
                         capture_output=True, check=True).stdout
    n = len(raw) // (width * hh)
    return np.frombuffer(raw[:n * width * hh], np.uint8).reshape(n, hh, width)


def banner_bands(frames, faces: list[list] | None = None, share: float = 0.6) -> tuple[float, float] | None:
    """Sponsor/branding bars burned into the source ("Presented by …" on top, a logo strip below): a band at
    the top or bottom that stays still while a full-width straight edge separates it from the picture in most
    frames. Returns the picture's (top, bottom) as fractions of the height, or None. A band with the speaker's
    face in it while the bar is shown (a shelf line above a head) is not a banner. `faces[i]` belongs to
    frames[i]."""
    import numpy as np
    t, h, _ = frames.shape
    if t < 3:
        return None
    f = frames.astype(np.int16)
    edge = (np.abs(f[:, 4:, :] - f[:, :-4, :]) > 30).mean(axis=2) >= 0.9   # (t, h-4): edge centred at row y+2

    def band(rows: range, top: bool) -> int | None:
        ys = [y for y in rows if edge[:, y - 2].mean() >= share]
        for y in (sorted(ys, reverse=top)):
            on = edge[:, y - 2]
            part = frames[on][:, :y] if top else frames[on][:, y:]
            if part.size and float(part.std(axis=0).mean()) < 6:
                return y
        return None
    y0 = band(range(max(3, int(0.04 * h)), int(0.35 * h)), True)
    y1 = band(range(int(0.65 * h), min(h - 3, int(0.96 * h))), False)
    # letterbox/brand strips with little contrast to the picture: rows at the edge that never move, ending
    # where the moving picture starts (a slide that is still everywhere has no such end and is kept)
    ts = frames.std(axis=0).mean(axis=1)
    still = False
    k = 0
    while k < 0.25 * h and ts[k] < 1.0:
        k += 1
    if 0.02 * h <= k < 0.25 * h and float(ts[k:k + 3].mean()) > 4:
        y0, still = max(y0 or 0, k), True
    k = h
    while k > 0.75 * h and ts[k - 1] < 1.0:
        k -= 1
    if 0.75 * h < k <= 0.98 * h and float(ts[max(0, k - 3):k].mean()) > 4:
        y1, still = min(y1 or h, k), True
    if y0 is None and y1 is None:
        return None
    top = (y0 / h + 0.01) if y0 is not None else 0.0
    bottom = (y1 / h - 0.01) if y1 is not None else 1.0
    if bottom - top < 0.5:
        return None
    shown = np.full(t, still)
    for y in (y0, y1):
        if y is not None:
            shown |= edge[:, y - 2]
    for i, fr in enumerate(faces or []):
        if i < t and shown[i] and any(f[1] < top - 0.01 or f[1] + f[3] > bottom + 0.01 for f in fr):
            return None
    return round(top, 4), round(bottom, 4)


def sample_faces(video: Path, fps: float = 5.0, width: int = 640) -> tuple[list[list], set[int]]:
    """Faces per sample ([x, y, w, h] normalised, plus the mouth's motion since the previous sample when the
    DNN detector is available - main_faces uses it to tell the speaker from a listener in a two-shot) and the
    camera cuts."""
    import cv2
    import numpy as np

    det = _yunet(width, 1)
    info = ffprobe(video)
    hh = int(round(width * info["height"] / info["width"] / 2)) * 2
    fmt = "bgr24" if det else "gray"
    proc = subprocess.Popen(["ffmpeg", "-v", "error", "-i", str(video), "-vf", f"fps={fps},scale={width}:{hh}",
                             "-f", "rawvideo", "-pix_fmt", fmt, "-"], stdout=subprocess.PIPE)
    size = width * hh * (3 if det else 1)
    if det:
        det.setInputSize((width, hh))
    samples, cuts, prev, prevh, prevg = [], set(), None, None, None
    i = -1
    while True:
        buf = proc.stdout.read(size)
        if len(buf) < size:
            break
        i += 1
        fr = np.frombuffer(buf, np.uint8).reshape(hh, width, *([3] if det else []))
        g = cv2.cvtColor(fr, cv2.COLOR_BGR2GRAY) if det else fr
        small = cv2.resize(g, (32, 18), interpolation=cv2.INTER_AREA).astype(np.int16)
        hist = cv2.calcHist([g], [0], None, [32], [0, 256])
        hist = hist / max(1.0, float(hist.sum()))
        # a camera cut changes the picture (dark shots) or its brightness mix (charts, slides) at once
        cut = prev is not None and (float(np.abs(small - prev).mean()) > 15 or float(np.abs(hist - prevh).sum()) > 0.3)
        if cut:
            cuts.add(i)
        if det:
            samples.append(_dnn_faces(det, fr, g, None if cut else prevg))
        else:
            from .media_analysis import _faces
            samples.append([list(f) for f in _faces(cv2.equalizeHist(g))])
        prev, prevh, prevg = small, hist, g
    proc.stdout.close()
    if proc.wait() != 0:
        raise RuntimeError(f"ffmpeg could not read {video}")
    return samples, cuts


YUNET_URL = ("https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/"
             "face_detection_yunet_2023mar.onnx")
YUNET_SHA256 = "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"
_YUNET_OK: bool | None = None


def _yunet(w: int, h: int):
    """OpenCV's YuNet face detector (finds turned and three-quarter faces the Haar cascade misses, with mouth
    landmarks), downloaded once to models/; None (use the Haar cascade) when it can't be had."""
    global _YUNET_OK
    import cv2
    path = ROOT / "models" / "face_detection_yunet_2023mar.onnx"
    if _YUNET_OK is False or not hasattr(cv2, "FaceDetectorYN"):
        return None
    try:
        if not path.exists():
            import hashlib
            import urllib.request
            path.parent.mkdir(parents=True, exist_ok=True)
            data = urllib.request.urlopen(YUNET_URL, timeout=60).read()
            if hashlib.sha256(data).hexdigest() != YUNET_SHA256:
                raise RuntimeError("YuNet model checksum mismatch")
            path.write_bytes(data)
        det = cv2.FaceDetectorYN.create(str(path), "", (w, h), 0.7, 0.3, 50)
        _YUNET_OK = True
        return det
    except Exception as e:  # noqa: BLE001 - framing falls back to the Haar cascade
        log(f"YuNet face detector unavailable ({e}); using the Haar cascade")
        _YUNET_OK = False
        return None


def _dnn_faces(det, bgr, gray, prev_gray, extra: bool = False, tiny: list | None = None) -> list[list]:
    """[x, y, w, h, mouth] per face: mouth = mean change of the mouth area since the previous sample (None after
    a cut). A speaker's mouth moves; a listener's mostly doesn't. With `extra`, also [eyes, sharp]: the eye areas'
    contrast (drops when the eyes close) and the face's sharpness (variance of the Laplacian), for picking a cover.
    `tiny` (optional list) collects [x, y, w, h] of faces too small to frame (people in a wide shot)."""
    import numpy as np
    hh, ww = gray.shape
    _, found = det.detect(bgr)
    side = max(24, int(0.045 * min(hh, ww)))
    out = []
    for r in found if found is not None else []:
        x, y, w, h = (float(v) for v in r[:4])
        if w < side or h < side:
            if tiny is not None and min(w, h) >= 8 and float(r[14]) >= 0.8:
                tiny.append([x / ww, y / hh, w / ww, h / hh])
            continue
        mouth = None
        if prev_gray is not None:
            (x1, y1), (x2, y2) = (r[10], r[11]), (r[12], r[13])
            mw = max(6.0, abs(x2 - x1))
            ya, yb = int(max(0, min(y1, y2) - 0.35 * mw)), int(min(hh, max(y1, y2) + 0.45 * mw))
            xa, xb = int(max(0, min(x1, x2) - 0.1 * mw)), int(min(ww, max(x1, x2) + 0.1 * mw))
            if yb > ya and xb > xa:
                a = gray[ya:yb, xa:xb].astype(np.int16)
                mouth = round(float(np.abs(a - prev_gray[ya:yb, xa:xb].astype(np.int16)).mean()), 2)
        face = [x / ww, y / hh, w / ww, h / hh, mouth]
        if extra:
            face += _face_quality(gray, r)
        out.append(face)
    return out


def _face_quality(gray, r) -> list[float | None]:
    """[eyes, sharp] for one YuNet detection `r` (box + 5 landmarks: eyes, nose, mouth corners)."""
    import cv2
    import numpy as np
    hh, ww = gray.shape
    x, y, w, h = (float(v) for v in r[:4])
    rad = max(3, int(0.12 * w))
    eyes = []
    for ex, ey in ((r[4], r[5]), (r[6], r[7])):
        xa, xb, ya, yb = int(ex - rad), int(ex + rad), int(ey - rad * 0.7), int(ey + rad * 0.7)
        if xa >= 0 and ya >= 0 and xb <= ww and yb <= hh and xb > xa and yb > ya:
            p = gray[ya:yb, xa:xb].astype(np.float32)
            eyes.append(float(np.abs(np.diff(p, axis=0)).mean()) / (float(p.mean()) + 20.0) * 100)
    xa, ya, xb, yb = int(max(0, x)), int(max(0, y)), int(min(ww, x + w)), int(min(hh, y + h))
    sharp = None
    if xb - xa >= 8 and yb - ya >= 8:
        face = cv2.resize(gray[ya:yb, xa:xb], (64, 64), interpolation=cv2.INTER_AREA)
        sharp = round(float(cv2.Laplacian(face, cv2.CV_32F).var()), 1)
    return [round(sum(eyes) / len(eyes), 2) if eyes else None, sharp]


# ------------------------------------------------------------------ folders
def clips_dir() -> Path:
    d = load_settings().runs_dir / "clips"
    d.mkdir(parents=True, exist_ok=True)
    return d


def seen_ids() -> dict[str, str]:
    out = {}
    for f in clips_dir().glob("*/clip.json"):
        c = read_json(f, {}) or {}
        if c.get("video_id"):
            out[c["video_id"]] = f.parent.name
    return out


def new_clip(inp: str, target: str | None, overrides: dict, name: str | None = None,
             brief: dict | None = None) -> Path:
    if is_url(inp):
        info = ytdl("info", inp)
        title = info.get("title") or inp
        vid = info.get("id") or youtube_id(inp)
    else:
        p = Path(inp).resolve()
        if not p.exists():
            raise SystemExit(f"no such file: {p}")
        pr = ffprobe(p)
        info = {"title": p.stem, "channel": overrides.get("channel") or "", "duration": pr["duration"],
                "width": pr["width"], "height": pr["height"], "file": str(p), "upload_date": None,
                "description": ""}
        title, vid = p.stem, None
    d = clips_dir() / (name or f"{date.today():%Y-%m-%d}_{slug(title, 40)}")
    d.mkdir(parents=True, exist_ok=True)
    info["rights"] = rights_check(info, target)
    write_json(d / "source.json", info)
    write_json(d / "clip.json", {"input": inp, "kind": "url" if is_url(inp) else "file", "video_id": vid,
                                 "target": target, "overrides": {k: v for k, v in overrides.items() if v is not None},
                                 "brief": brief or {}, "created": now_iso(), "status": "new"})
    check_rights(d)
    return d


def check_rights(d: Path) -> dict:
    """The clip's rights verdict (source.json, worked out again when missing). Raises RightsBlocked when the
    policy blocks the footage (a re-upload) unless a person passed --rights-ok."""
    info, c = read_json(d / "source.json", {}) or {}, read_json(d / "clip.json", {}) or {}
    r = info.get("rights") or rights_check(info, c.get("target"))
    if r.get("action") == "block" and not (c.get("overrides") or {}).get("rights_ok"):
        c["status"] = f"blocked: {r['why']}"[:300]
        write_json(d / "clip.json", c)
        log(f"not making a reel: {r['why']} (--rights-ok if you have the rights)", d)
        raise RightsBlocked(r["why"])
    return r


# ------------------------------------------------------------------ stages
def stage_transcript(d: Path) -> None:
    c, info = read_json(d / "clip.json"), read_json(d / "source.json")
    lang = clip_lang(c, info)
    words, how = None, None
    has_subs = (info.get("has_en_subs") or info.get("has_en_auto")) if lang == "en" else \
        (lang in (info.get("sub_langs") or []) or lang in (info.get("auto_orig") or []))
    if c["kind"] == "url" and has_subs:
        for attempt in range(2):
            try:
                r = ytdl("subs", c["input"], d / "source" / "subs.json3", lang)
                if r.get("subs"):
                    words = json3_words(json.loads(Path(r["subs"]).read_text(encoding="utf-8")))
                    how = "youtube captions"
                break
            except Exception as e:  # noqa: BLE001
                if attempt == 0 and "429" in str(e):  # YouTube rate limit (often right after a scan): wait once
                    log("captions rate-limited; retrying in 30 s", d)
                    time.sleep(30)
                    continue
                log(f"captions download failed ({e}); using whisper", d)
    if not words:
        if c["kind"] == "url":
            media = Path(ytdl("audio", c["input"], d / "source" / "audio")["audio"])
        else:
            media = Path(info["file"])
        limit = float(cfg("max_source_min")) * 60
        log(f"transcribing {min(info.get('duration') or limit, limit) / 60:.0f} min with whisper ({lang}) ...", d)
        words = whisper_words(media, dur=limit if (info.get("duration") or 0) > limit else None, fast=True, lang=lang)
        how = "whisper"
    if not words:
        raise RuntimeError("no speech found in the video")
    lines = transcript_lines(words)
    write_json(d / "transcript.json", {"source": how, "words": words, "lang": lang})
    (d / "transcript.txt").write_text(transcript_text(lines), encoding="utf-8")
    log(f"transcript: {len(words)} words from {how} ({lang})", d)


def _fmt_len(s: float) -> str:
    m, s = divmod(int(s or 0), 60)
    return f"{m}:{s:02d}"


def _num(x) -> bool:
    try:
        float(x)
        return True
    except (TypeError, ValueError):
        return False


def _brief_text(c: dict) -> str:
    b = c.get("brief") or {}
    if not b:
        return ""
    keys = [("speaker", "Speaker"), ("credential", "Who they are, for people who don't know them"),
            ("story", "The story the picker saw in this video"), ("look_for", "Where to look"),
            ("audience", "Why a general audience would care"), ("sensitivity", "Sensitivity"),
            ("verify", "Spell these from the description or on-screen text, not from speech")]
    return "Brief from the video picker (a guide, not a fact source; check it against the transcript):\n" + \
        "".join(f"- {label}: {', '.join(b[k]) if isinstance(b[k], list) else b[k]}\n" for k, label in keys
                if b.get(k))


def _lang_note(c: dict, info: dict, who: str) -> str:
    lang = clip_lang(c, info)
    if lang == "en":
        return ""
    name = lang_name(lang)
    if who == "editor":
        return (f"LANGUAGE: the video is in {name} (or {name}-English mix); transcript.txt is in {name}. Viewers get "
                f"English subtitles translated from the passage. Write headline, kicker, caption and hashtags in "
                f"English; a quote in the headline is your faithful English translation of words in the passage; "
                f"`quote` is copied from the transcript as written; the caption must say \"Translated from "
                f"{name}.\" The cold-open, jargon and story rules apply to the meaning.\n")
    return (f"LANGUAGE: the speaker speaks {name}; the lines below are the {name} transcript and viewers read English "
            f"subtitles translated from it. Judge the headline and caption against what is actually said (a quote "
            f"must be a faithful translation, not a paraphrase that changes the meaning).\n")


def _editor_prompt(d: Path, c: dict, info: dict, dur: float, ask: str) -> str:
    from .agent import skill_text
    chapters = "; ".join(f"{_fmt_len(t)} {x}" for t, x in (info.get("chapters") or [])[:40] if t is not None)
    return (skill_text("clip-editor") + "\n\n---\n"
            f"Featured: {c.get('target') or 'the main speaker'}\n"
            f"Video: \"{info.get('title')}\" by {info.get('channel') or 'unknown'}, uploaded "
            f"{info.get('upload_date') or 'unknown'}, {_fmt_len(dur)} long. {info.get('url') or ''}\n"
            f"Description: {(info.get('description') or '').strip()[:1500]}\n"
            + (f"Chapters: {chapters}\n" if chapters else "") + _brief_text(c) + _lang_note(c, info, "editor") +
            f"Allowed clip length: {cfg('min_s')}-{cfg('max_s')} seconds. Use the length the story needs.\n"
            f"Your working folder: {d}. Read transcript.txt there. {ask}")


def _snap_moment(d: Path, m: dict, words: list[dict]) -> None:
    """Move a moment's edges to sentence boundaries when the editor's times fall inside sentences."""
    if _num(m.get("start")) and _num(m.get("end")) and boundary_problems(words, float(m["start"]), float(m["end"])):
        sn = sentence_snap(words, float(m["start"]), float(m["end"]), float(cfg("min_s")), float(cfg("max_s")))
        if sn:
            log(f"moved {m['start']}-{m['end']} to sentence edges {sn[0]:.1f}-{sn[1]:.1f}", d)
            m["start"], m["end"] = sn
    if _num(m.get("ig_end")) and _num(m.get("start")):
        ig = snap_ig_end(words, float(m["start"]), float(m["ig_end"]))
        if ig is None:
            m.pop("ig_end", None)  # no clean Instagram cut: the reel goes to Facebook only (instagram_post_yaml)
        elif abs(ig - float(m["ig_end"])) > 0.05:
            m["ig_end"] = ig


def snap_ig_end(words: list[dict], st: float, ig: float, reach: float = 4.0) -> float | None:
    """The Instagram cut point nearest the editor's `ig_end` (within `reach` s, at most IG_MAX_S after start) that
    ends a sentence or a pause - captions without punctuation (Hindi auto captions) only have pauses."""
    ws = [w for w in words if not NOISE.match(w["text"])]
    ends = [w["end"] for k, w in enumerate(ws) if st + 5 <= w["end"] <= st + IG_MAX_S + 0.3
            and abs(w["end"] - ig) <= reach and _ends_sentence(ws, k)]
    return min(ends, key=lambda e: abs(e - ig)) if ends else None


def _with_cut(m: dict, words: list[dict], dur: float) -> dict:
    st, en = snap(words, float(m["start"]), float(m["end"]))
    if _num(m.get("cut_start")):  # exact edges set by a person (source s), e.g. to end before applause
        st = float(m["cut_start"])
    if _num(m.get("cut_end")):
        en = float(m["cut_end"])
    return {**m, "cut": {"start": round(st, 3), "end": round(min(en, dur), 3)}}


def check_moments(ms, words: list[dict], dur: float, n: int, lang: str = "en") -> tuple[list[str], list[dict]]:
    """Problems with a moments.json list, and the moments that are fine on their own (no overlap with an
    earlier good one)."""
    if not isinstance(ms, list) or not ms:
        return ["moments.json must be a JSON list of moment objects"], []
    errs, good = [], []
    for i, m in enumerate(ms, 1):
        if not isinstance(m, dict):
            errs.append(f"moment {i}: not an object")
            continue
        e = check_moment(m, words, dur, lang=lang)
        clash = next((k for k, g in enumerate(good, 1) if min(float(m["end"]), float(g["end"]))
                      - max(float(m["start"]), float(g["start"])) > 0), None) if not e else None
        if clash:
            e = [f"overlaps another moment ({_fmt_len(float(m['start']))}); pick a different passage"]
        errs += [f"moment {i}: {x}" for x in e]
        if not e:
            good.append(m)
    if len(ms) < n:
        errs.append(f"write {n} moments (got {len(ms)})")
    return errs, good


def stage_moments(d: Path, n: int) -> list[dict]:
    """One editor pass that picks `n` different, non-overlapping moments from the same video."""
    c, info = read_json(d / "clip.json"), read_json(d / "source.json")
    words = read_json(d / "transcript.json")["words"]
    dur = float(info.get("duration") or words[-1]["end"])
    out = d / "moments.json"
    out.unlink(missing_ok=True)
    logf = d / "logs" / "clip-editor.log"
    prompt = _editor_prompt(d, c, info, dur, f"Pick {n} moments and write moments.json (a list of {n} moment "
                                             "objects, best first; see 'Several reels from one video').")
    res = clip_agent(prompt, cwd=d, log_file=logf, writes=[out], timeout_min=float(cfg("agent_timeout_min")) * 2,
                     name="clip-editor")
    good: list[dict] = []
    for rnd in range(int(cfg("fix_rounds")) + 1):
        ms = read_json(out, None)
        for m in ms if isinstance(ms, list) else []:
            if isinstance(m, dict):
                _snap_moment(d, m, words)
        errs, good = check_moments(ms, words, dur, n, (read_json(d / "transcript.json") or {}).get("lang") or "en")
        if not errs:
            break
        log("editor: " + "; ".join(errs), d)
        if rnd == int(cfg("fix_rounds")):
            break
        if isinstance(ms, list):
            write_json(out, ms)  # keep the edge fixes for the next round
        res = clip_agent("Fix these problems in moments.json, then write it again:\n- " + "\n- ".join(errs),
                         cwd=d, log_file=logf, writes=[out], resume=res.session_id, name="clip-editor fix")
    if not good:
        raise RuntimeError("clip editor could not produce valid moments")
    good = [_with_cut(m, words, dur) for m in good[:n]]
    write_json(out, good)
    for i, m in enumerate(good, 1):
        log(f"moment {i}: {_fmt_len(m['cut']['start'])}-{_fmt_len(m['cut']['end'])} "
            f"({m['cut']['end'] - m['cut']['start']:.1f} s): {m['headline']}", d)
    return good


def make_parts(d: Path, moments: list[dict]) -> list[Path]:
    """One clip folder per moment (<folder>_1, _2, ...) sharing the source and transcript."""
    parts = []
    for i, m in enumerate(moments, 1):
        p = d.parent / f"{d.name}_{i}"
        p.mkdir(parents=True, exist_ok=True)
        for f in ("source.json", "transcript.json", "transcript.txt"):
            shutil.copy2(d / f, p / f)
        c = read_json(d / "clip.json")
        c.update({"part": i, "of": len(moments), "status": "new"})
        write_json(p / "clip.json", c)
        write_json(p / "moment.json", m)
        parts.append(p)
    return parts


def _editor_until_valid(d: Path, res, out: Path, words: list[dict], dur: float, fixed: tuple | None,
                        logf: Path):
    """Check moment.json, send problems back to the editor (clips.fix_rounds times); returns (moment, session)."""
    for rnd in range(int(cfg("fix_rounds")) + 1):
        m = read_json(out, None)
        if isinstance(m, dict) and not fixed:
            before = (m.get("start"), m.get("end"))
            _snap_moment(d, m, words)
            if (m.get("start"), m.get("end")) != before:
                write_json(out, m)
        errs = ["moment.json is missing or not valid JSON"] if not isinstance(m, dict) else \
            check_moment(m, words, dur, fixed, (read_json(d / "transcript.json") or {}).get("lang") or "en")
        if not errs:
            return m, res
        log("editor: " + "; ".join(errs), d)
        if rnd == int(cfg("fix_rounds")):
            raise RuntimeError("clip editor could not produce a valid moment: " + "; ".join(errs))
        res = clip_agent("Fix these problems in moment.json, then write it again:\n- " + "\n- ".join(errs),
                         cwd=d, log_file=logf, writes=[out], resume=res.session_id, name="clip-editor fix")
    raise RuntimeError("clip editor could not produce a valid moment")


def passage_lines(words: list[dict], st: float, en: float) -> str:
    """Transcript lines ([start-end] text, `>>` = new speaker) for the words between st and en."""
    ws = [w for w in words if _within(w, st, en)]
    return transcript_text(transcript_lines(ws)) if ws else "(nothing)"


def judge_passes(v: dict) -> bool:
    """The judge's pass, held to its own rule: score >= clips.judge_min_score, accuracy 5, standalone 4+."""
    score, sc = v.get("score"), v.get("scores") or {}
    num = lambda x: isinstance(x, (int, float))  # noqa: E731
    return (v.get("verdict") == "pass" and num(score) and score >= float(cfg("judge_min_score"))
            and (not num(sc.get("accuracy")) or sc["accuracy"] >= 5)
            and (not num(sc.get("standalone")) or sc["standalone"] >= 4))


def judge_moment(d: Path, m: dict, c: dict, info: dict, words: list[dict], rnd: int,
                 history: list[dict] | None = None) -> dict:
    """An independent agent (the story judge) reads the reel as a stranger would: what is heard, the headline
    and caption, plus what comes before and after in the video. Returns its verdict (judge.json)."""
    from .agent import skill_text
    out = d / "judge.json"
    out.unlink(missing_ok=True)
    st, en = float(m["start"]), float(m["end"])
    extra = {k: m[k] for k in ("ig_end", "subtitle_fixes", "verify", "type", "beats") if m.get(k)}
    earlier = [{k: h.get(k) for k in ("start", "end", "headline", "score", "scores", "verdict", "problems")}
               for h in history or []]
    prompt = (skill_text("clip-judge") + "\n\n---\n"
              f"Video: \"{info.get('title')}\" by {info.get('channel') or 'unknown'}, uploaded "
              f"{info.get('upload_date') or 'unknown'}.\nDescription: {(info.get('description') or '').strip()[:1200]}\n"
              + _brief_text(c) + _lang_note(c, info, "judge") +
              f"Allowed clip length: {cfg('min_s')}-{cfg('max_s')} s (Instagram may take only the first 40 s).\n"
              f"\nTHE REEL ({en - st:.0f} s, source {st}-{en})\nKicker: {m.get('kicker') or ''}\nHeadline (on screen "
              f"for the first ~3.5 s, without subtitles): {m.get('headline')}\nSpeaker: {m.get('speaker')}\n"
              f"Post caption:\n{m.get('caption')}\n"
              + (f"Editor's notes: {json.dumps(extra, ensure_ascii=False)}\n" if extra else "")
              + ("(The reel's subtitles apply the editor's subtitle_fixes: those words appear corrected on screen "
                 "even though the transcript lines below show what speech recognition heard.)\n"
                 if m.get("subtitle_fixes") else "") +
              f"\nWHAT VIEWERS HEAR, start to end:\n{passage_lines(words, st, en)}\n\n"
              f"NOT IN THE REEL - the 90 s before it in the video:\n{passage_lines(words, max(0, st - 90), st)}\n\n"
              f"NOT IN THE REEL - the 30 s after it:\n{passage_lines(words, en, en + 30)}\n\n"
              + (f"The editor's shortlist: {json.dumps(m.get('candidates'), ensure_ascii=False)[:2500]}\n"
                 if m.get("candidates") else "")
              + (f"Your verdicts in earlier rounds: {json.dumps(earlier, ensure_ascii=False)[:3000]}\n"
                 if earlier else "") +
              f"Write your verdict to {out} (working folder {d}).")
    clip_agent(prompt, cwd=d, log_file=d / "logs" / "clip-judge.log", writes=[out], name=f"clip-judge {rnd}")
    v = read_json(out, None)
    if not isinstance(v, dict):
        log("story judge wrote no verdict; keeping the editor's pick", d)
        return {"verdict": "pass", "score": None, "unjudged": True}
    return v


def stage_moment(d: Path) -> None:
    c, info = read_json(d / "clip.json"), read_json(d / "source.json")
    words = read_json(d / "transcript.json")["words"]
    ov = c.get("overrides") or {}
    fixed = (float(ov["start"]), float(ov["end"])) if ov.get("start") is not None and ov.get("end") is not None \
        else None
    out = d / "moment.json"
    dur = float(info.get("duration") or words[-1]["end"])
    if fixed and ov.get("headline"):
        m = {"start": fixed[0], "end": fixed[1], "headline": ov["headline"], "kicker": ov.get("kicker") or "",
             "speaker": c.get("target") or info.get("channel") or "", "place": ov.get("place") or "",
             "quote": "", "caption": ov.get("caption") or ov["headline"], "hashtags": [], "why": "given"}
        write_json(out, m)
    else:
        out.unlink(missing_ok=True)
        rng = (f"Use exactly this passage: start={fixed[0]} end={fixed[1]} (write the words for it). " if fixed
               else "")
        prompt = _editor_prompt(d, c, info, dur, rng + "Write moment.json.")
        logf = d / "logs" / "clip-editor.log"
        res = clip_agent(prompt, cwd=d, log_file=logf, writes=[out], name="clip-editor",
                         timeout_min=float(cfg("agent_timeout_min")) * 1.5)
        m, res = _editor_until_valid(d, res, out, words, dur, fixed, logf)
        history = []
        for jr in range(int(cfg("judge_rounds")) + 1 if not fixed and not c.get("no_judge") else 0):
            v = judge_moment(d, m, c, info, words, jr + 1, history)
            history.append({"start": m["start"], "end": m["end"], "headline": m.get("headline"), **v})
            write_json(d / "judge_history.json", history)
            if judge_passes(v) or v.get("unjudged"):
                log(f"story judge: {v.get('score')}/10 pass", d)
                m["judge"] = {k: v.get(k) for k in ("score", "scores", "stranger_takeaway") if k in v}
                write_json(out, m)
                break
            why = "; ".join(v.get("problems") or []) or v.get("advice") or "no reason given"
            log(f"story judge: {v.get('score')}/10 {v.get('verdict')}: {why[:300]}", d)
            if v.get("verdict") == "skip_video" or jr == int(cfg("judge_rounds")):
                raise SkipVideo(f"story judge: {v.get('verdict')} ({v.get('score')}/10): {why[:300]}")
            res = clip_agent(
                "An independent senior editor (the story judge) read your pick as a stranger would and turned it "
                "down. Their verdict:\n" + json.dumps(v, ensure_ascii=False, indent=1) +
                "\n\nTake it seriously: re-read the transcript and pick the moment that best fixes these problems "
                "(a different passage, a longer one that includes the setup or the question, or better framing in "
                "the headline/kicker/caption). Then write moment.json again.",
                cwd=d, log_file=logf, writes=[out], resume=res.session_id, name=f"clip-editor retry {jr + 1}",
                timeout_min=float(cfg("agent_timeout_min")) * 1.5)
            m, res = _editor_until_valid(d, res, out, words, dur, fixed, logf)
            if any(abs(float(m["start"]) - float(h["start"])) < 1 and abs(float(m["end"]) - float(h["end"])) < 1
                   for h in history) and (v.get("scores") or {}).get("standalone", 5) < 4:
                log("editor kept the same passage although the judge faulted what is heard; asking for another", d)
                res = clip_agent(
                    "You kept the same start and end, but the judge's problems are in what viewers hear, which only "
                    "a different passage (or a different start/end) can fix. Pick another passage - another part of "
                    "the video if needed - and write moment.json again.", cwd=d, log_file=logf, writes=[out],
                    resume=res.session_id, name=f"clip-editor retry {jr + 1}b",
                    timeout_min=float(cfg("agent_timeout_min")) * 1.5)
                m, res = _editor_until_valid(d, res, out, words, dur, fixed, logf)
        m = read_json(out)
    st, en = snap(words, float(m["start"]), float(m["end"]))
    m["cut"] = {"start": round(st, 3), "end": round(min(en, dur), 3)}
    write_json(out, m)
    log(f"moment {_fmt_len(st)}-{_fmt_len(en)} ({en - st:.1f} s): {m['headline']}", d)


def download_range(d: Path, url: str, a: float, b: float, work: Path) -> Path:
    """Only the needed seconds; on failure (YouTube throttling, ffmpeg hiccups) retry once, then download the
    whole video and cut it locally."""
    top = int(cfg("max_height"))
    for attempt in range(2):
        try:
            f = ytdl("cut", url, f"{a:.3f}", f"{b:.3f}", work, "raw", top)["file"]
            if f:
                return Path(f)
        except Exception as e:  # noqa: BLE001
            log(f"range download failed ({str(e)[:160]}){'; retrying in 15 s' if attempt == 0 else ''}", d)
            if attempt == 0:
                time.sleep(15)
    long = float((read_json(d / "source.json", {}) or {}).get("duration") or 0) > 1800
    log(f"downloading the whole video and cutting locally (up to {min(top, 1080) if long else top}p)", d)
    full = ytdl("video", url, work / "full", min(top, 1080) if long else top, timeout=3600)["file"]
    if not full:
        raise RuntimeError("could not download the video")
    raw = work / "raw_local.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{a:.3f}", "-i", full, "-t", f"{b - a:.3f}", "-c:v",
                    "libx264", "-crf", "14", "-preset", "fast", "-c:a", "aac", "-b:a", "256k", str(raw)],
                   check=True, capture_output=True)
    Path(full).unlink(missing_ok=True)
    return raw


def _heard_edges(rw: list[dict], passage: list[dict], s0: float, e0: float, delta: float, lead: float, tail: float,
                 margin: float, st: float, en: float, d: Path) -> tuple[float, float]:
    """Refine the cut edges with whisper's careful transcription of the cut (English): never clip a word,
    end right after the passage's last word, widen to sentence edges heard nearby, drop a trailing fragment."""
    inside = [w for w in rw if w["end"] > s0 + 0.1 and w["start"] < e0 - 0.1]
    if inside:  # never clip a word: widen to the words actually heard at the start
        s0 = min(s0, inside[0]["start"] - lead)
    last_ref = [w for w in passage if not FILLER.match(w["text"])][-4:]
    span = match_span(last_ref, rw, last_ref[0]["start"] + delta, max_off=6.0) if len(last_ref) >= 3 else None
    if span is not None:  # end right after the passage's last word is heard
        last = rw[span[1]]
        e0 = last["end"] + tail
        if span[1] + 1 < len(rw):
            e0 = min(e0, max(last["end"] + 0.08, rw[span[1] + 1]["start"] - 0.05))
    elif inside:
        e0 = max(e0, inside[-1]["end"] + tail)
    before = (s0, e0)
    s0, e0 = heard_sentence_edges(rw, s0, e0, lead, tail, reach=max(1.0, margin - 0.5))
    if e0 - s0 > float(cfg("post_max_s")):  # widening would make it too long to post: drop the fragment instead
        s0, e0 = before[0], trim_trailing_fragment(rw, before[0], before[1], tail)
    if e0 - s0 < 0.6 * (en - st):  # the edges were matched to the wrong words: keep the editor's passage
        log(f"cut came out {e0 - s0:.1f} s for a {en - st:.1f} s passage; using the requested times", d)
        s0, e0 = st + delta, en + delta
    return s0, e0


def stage_cut(d: Path) -> None:
    c, info, m = read_json(d / "clip.json"), read_json(d / "source.json"), read_json(d / "moment.json")
    words = read_json(d / "transcript.json")["words"]
    if _num(m.get("start")) and _num(m.get("end")):  # re-snap so a redo from cut picks up snap() changes
        m["cut"] = {**m.get("cut", {}), **_with_cut(m, words, float(info.get("duration") or 1e9))["cut"]}
    st, en = m["cut"]["start"], m["cut"]["end"]
    margin = float(cfg("margin_s"))
    a = max(0.0, st - margin)
    b = min(float(info.get("duration") or en + margin), en + margin)
    work = d / "source"
    work.mkdir(parents=True, exist_ok=True)
    for old in work.glob("raw_*"):
        old.unlink()
    if c["kind"] == "url":
        raw = download_range(d, c["input"], a, b, work)
    else:
        raw = work / "raw_local.mp4"
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{a:.3f}", "-i", info["file"], "-t", f"{b - a:.3f}",
                        "-c:v", "libx264", "-crf", "14", "-preset", "fast", "-c:a", "aac", "-b:a", "256k", str(raw)],
                       check=True, capture_output=True)
    passage = [w for w in words if not NOISE.match(w["text"]) and w["start"] >= st + float(cfg("lead_s")) - 0.01
               and w["end"] <= en - float(cfg("tail_s")) + 0.01] or words_between(words, st, en)
    terms = glossary(info.get("title") or "", " ".join(w["text"] for w in passage),
                     names=tuple(x for x in [m.get("speaker"), (c.get("target") or ""), info.get("channel")] if x))
    terms += [t for t in proper_nouns(m.get("headline") or "", m.get("caption") or "") if t not in terms]
    for t in list(m.get("verify") or []) + list((c.get("brief") or {}).get("verify") or []):
        if isinstance(t, str) and t.strip() and t.strip() not in terms:
            terms.append(t.strip())
    m["glossary"] = terms
    # No initial prompt: with small models a prompt can make whisper skip whole sentences. Names and product
    # terms are respelled afterwards from the glossary (fix_terms).
    lang = clip_lang(c, info)
    rw = [w for w in whisper_words(raw, lang=lang) if not NOISE.match(w["text"])]
    lead, tail = float(cfg("lead_s")), float(cfg("tail_s"))
    delta = align_delta(passage, rw, expected=-a)
    if delta is None:
        delta = audio_delta(raw, words, a)
        if delta is not None:
            log(f"lined the cut up by the rhythm of speech (download offset {-(delta + a):+.1f} s)", d)
    if delta is None:
        log("could not match the cut to the transcript; using the requested times", d)
        delta = -a
    s0, e0 = st + delta, en + delta
    if lang == "en":  # whisper's text in other languages is too rough to move the edges by: keep the
        s0, e0 = _heard_edges(rw, passage, s0, e0, delta, lead, tail, margin, st, en, d)  # transcript's edges
    rawdur = ffprobe(raw)["duration"]
    s0, e0 = max(0.0, s0), min(rawdur, e0)
    dur = e0 - s0
    pub = d / "public"
    pub.mkdir(exist_ok=True)
    (d / "source" / "clip_full.mp4").unlink(missing_ok=True)
    out = pub / "clip.mp4"
    lufs = float(cfg("loudness_lufs"))
    af = (f"loudnorm=I={lufs}:TP=-1.5:LRA=11,afade=t=in:d=0.06,afade=t=out:st={max(0.0, dur - 0.25):.3f}:d=0.25,"
          "aresample=48000")
    src = ffprobe(raw)
    top = int(cfg("max_height"))
    big = min(src["width"] or 0, src["height"] or 0) > 1080
    scale = f"scale=-2:{top}:flags=lanczos," if (src["height"] or 0) > top and (src["height"] or 0) <= (
        src["width"] or 0) else ""
    p = subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{s0:.3f}", "-i", str(raw), "-t", f"{dur:.3f}",
                        "-vf", f"{scale}fps=30,format=yuv420p", "-c:v", "libx264", "-crf", "17" if big else "16",
                        "-preset", "medium", "-af", af, "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart",
                        str(out)], capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError("trim failed: " + p.stderr.strip()[-300:])
    cw = [{**w, "start": round(max(0.0, w["start"] - s0), 3), "end": round(w["end"] - s0, 3)} for w in rw
          if _within(w, s0, e0)]
    if (read_json(d / "transcript.json") or {}).get("source") == "youtube captions":
        cw = consensus_fix(cw, passage)
        ref = [{**w, "start": round(max(0.0, w["start"] + delta - s0), 3), "end": round(w["end"] + delta - s0, 3)}
               for w in words if not NOISE.match(w["text"]) and _within(w, s0 - delta, e0 - delta)]
        if lang != "en" or prefer_captions(cw, ref):
            log("subtitles use the video's own captions" + ("" if lang != "en" else
                                                             " (whisper's text for the cut has no punctuation)"), d)
            cw = ref
    write_json(d / "captions_words.json", cw)
    m["cut"].update({"raw_start": round(s0, 3), "duration": round(dur, 3), "source_start": round(s0 - delta, 3),
                     "source_end": round(e0 - delta, 3)})
    write_json(d / "moment.json", m)
    log(f"cut {dur:.1f} s at {src['width']}x{src['height']} -> {out.relative_to(d)}", d)


def reel_masks(m: dict, dur: float) -> list[dict]:
    """The moment's masks (source pop-ups or banners at the frame's edge, in source seconds) in reel seconds."""
    ss = float((m.get("cut") or {}).get("source_start") or 0)
    out = []
    for k in m.get("masks") or []:
        a, b = max(0.0, float(k["src_from"]) - ss), min(dur, float(k["src_to"]) - ss)
        if b - a > 0.1:
            out.append({"from": round(a, 2), "to": round(b, 2), "edge": k["edge"], "share": float(k["share"])})
    return out


def _headline_s(h: str) -> float:
    return round(min(float(cfg("headline_s")) + 1.2, max(float(cfg("headline_s")), len(h.split()) / 3.6)), 2)


def event_date(m: dict, c: dict) -> str | None:
    """The day the person actually spoke (--date, else the editor's `date` from the title/description), as
    YYYY-MM-DD; None when unknown, so the credit falls back to the upload date (a re-upload is often a day later)."""
    for v in ((c.get("overrides") or {}).get("date"), (m or {}).get("date")):
        if v and re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(v).strip()):
            return str(v).strip()
    return None


def _nice_date(iso: str | None) -> str:
    if not iso:
        return ""
    dt = datetime.strptime(iso, "%Y-%m-%d")
    mon = dt.strftime("%b") + ("." if dt.month not in (5, 6, 7) else "")
    if dt.month == 9:
        mon = "Sept."
    return f"{mon} {dt.day}, {dt.year}"


def cover_frame(samples: list[list], scenes: list[list], fps: float, until: float, out_fps: int,
                cuts: set[int] | None = None) -> int:
    """Frame for the cover image: a moment under the headline where the speaker's face is on screen in a
    cropped scene (a title card or a chart is a poor cover), from the longest such shot (a short shot before
    the cut to the speaker is usually the host). Else a face in a whole-frame scene, else the middle of the
    longest shot under the headline (not a split-second graphic at the very start)."""
    edges = sorted({0, len(samples), *(cuts or set())})
    n = min(len(samples), int((until - 0.5) * fps) + 1)

    def shot(i):
        return max(e for e in edges if e <= i), min(e for e in edges if e > i)
    for want_crop in (True, False):
        best = None
        for i in range(n):
            mode = next((m for a, b, m in scenes if a <= i / fps < b), "crop")
            if samples[i] and (mode == "crop" or not want_crop) and (i + 1 >= len(samples) or samples[i + 1]):
                lo, hi = shot(i)
                if best is None or hi - lo > best[1]:
                    best = (i, hi - lo)
        if best:
            return int(round(best[0] / fps * out_fps))
    if n:
        lo, hi = max((shot(i) for i in range(n)), key=lambda s: min(s[1], n) - s[0])
        return int(round((lo + min(hi, n)) / 2 / fps * out_fps)) if lo > 0 or hi < len(samples) else 0
    return 0


def drop_banners(d: Path, video: Path) -> str:
    """Cut burned-in sponsor/branding bars off public/clip.mp4 (the uncut file is kept as clip_full.mp4, so a
    redo starts from it again). Returns a note for the log, or ""."""
    full = d / "source" / "clip_full.mp4"
    src = full if full.exists() else video
    samples, cuts = sample_faces(src, 5.0)
    band = banner_bands(gray_frames(src, 5.0), [[f] if f else [] for f in main_faces(samples, cuts)])
    if not band:
        if full.exists():
            shutil.copyfile(full, video)
        return ""
    if not full.exists():
        full.parent.mkdir(exist_ok=True)
        video.replace(full)
    pr = ffprobe(full)
    y0 = int(pr["height"] * band[0] / 2) * 2
    hh = int(pr["height"] * (band[1] - band[0]) / 2) * 2
    p = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(full), "-vf", f"crop=iw:{hh}:0:{y0}",
                        "-c:v", "libx264", "-crf", "16", "-preset", "medium", "-c:a", "copy",
                        "-movflags", "+faststart", str(video)], capture_output=True, text=True)
    if p.returncode != 0:
        shutil.copyfile(full, video)
        return "banner crop failed: " + p.stderr.strip()[-200:]
    return f"banners cut off: picture rows {band[0]:.0%}-{band[1]:.0%}"


def turn_times(d: Path, m: dict) -> list[float]:
    """Speaker changes (`>>` in YouTube's captions) inside the cut, in reel seconds."""
    cut = m.get("cut") or {}
    s0, s1 = cut.get("source_start"), cut.get("source_end")
    if not (_num(s0) and _num(s1)):
        return []
    words = (read_json(d / "transcript.json", {}) or {}).get("words") or []
    return [round(w["start"] - float(s0), 3) for w in words if w.get("turn") and float(s0) < w["start"] < float(s1)]


def source_masks(m: dict, dur: float) -> list[dict]:
    """The moment's masks (the visual check's, at the top or bottom edge) as boxes on the source frame."""
    out = []
    for k in reel_masks(m, dur):
        sh = min(0.4, max(0.02, float(k["share"])))
        box = [0.0, 0.0, 1.0, sh] if k["edge"] == "top" else [0.0, round(1 - sh, 4), 1.0, sh]
        out.append({"from": k["from"], "to": k["to"], "box": box, "why": "visual check"})
    return out


def stage_frame(d: Path) -> None:
    from . import clip_layout as cl
    c, info, m = read_json(d / "clip.json"), read_json(d / "source.json"), read_json(d / "moment.json")
    video = d / "public" / "clip.mp4"
    note = drop_banners(d, video)
    if note:
        log(note, d)
    pr = ffprobe(video)
    fps = 5.0
    layout = (c.get("overrides") or {}).get("layout") or cfg("layout")
    dur = float(m["cut"]["duration"])
    hs = _headline_s(m["headline"])
    an = cl.analyse(video, fps, width=int(cfg("analysis_width")))
    turns = turn_times(d, m)
    plan = cl.plan_picture(an, dur, layout=layout, turns=turns, headline_s=hs, masks=source_masks(m, dur))
    stats = cl.picture_stats(plan, dur)
    samples = [[f] if f else [] for f in plan["main"]]  # only the speaker's face counts
    with_face = sum(1 for x in samples if x) / max(1, len(samples))
    composed = None
    if cfg("compose"):
        try:
            composed = cl.compose(video, plan, d / "public" / "picture.mp4")
        except Exception as e:  # noqa: BLE001 - Remotion can still crop the source itself
            log(f"composing the picture failed ({str(e)[:200]}); Remotion crops the source instead", d)
    else:
        (d / "public" / "picture.mp4").unlink(missing_ok=True)
    layout, scenes = plan["layout"], plan["scenes"]
    if not composed:
        scenes = cl.legacy_scenes(scenes) if layout not in ("fill", "contain") else scenes
    cover_info: dict = {}
    s = load_settings()
    fpsr = int(s.get("render.fps", 30))
    if _num((c.get("overrides") or {}).get("cover_s")):
        cover = int(round(float(c["overrides"]["cover_s"]) * fpsr))
    else:
        cover, cover_info = cl.best_cover(plan, an, dur, fpsr, hs)
    write_json(d / "track.json", {"layout": layout, "scenes": plan["scenes"], "faces_share": round(with_face, 3),
                                  "cuts": sorted(an["cuts"]), "cut_times": plan["cut_times"],
                                  "switches": plan["switches"], "turns": turns, "track": plan["track"],
                                  "panels": plan["panels"], "masks": plan["masks"], "captions": plan["captions"],
                                  "popups": plan["popups"], "stats": stats, "cover": cover_info,
                                  "source": plan["source"], "composed": bool(composed)})
    words = read_json(d / "captions_words.json")
    terms = m.get("glossary") or []
    lang = clip_lang(c, info)
    chunks = caption_chunks(fix_word_terms(words, terms), int(cfg("caption_max_chars")))
    fixes = [f for f in m.get("subtitle_fixes") or [] if isinstance(f, dict)]
    word_fixes = [f for f in fixes if not _num(f.get("at"))]
    if lang != "en" and chunks:
        for x in chunks:  # the editor's fixes may be in the source language (a misheard Hindi word)
            x["text"] = apply_subtitle_fixes(x["text"], word_fixes)
        chunks = apply_translation(chunks, translate_chunks(d, chunks, m, lang))
    for x in chunks:
        x["text"] = apply_subtitle_fixes(fix_terms(x["text"], terms), word_fixes)
    missed = apply_cue_fixes(chunks, fixes)
    full = norm_text(" ".join(x["text"] for x in chunks))
    missed += [f.get("heard") for f in word_fixes if f.get("write") and norm_text(f["write"]) not in full]
    if missed:
        log(f"subtitle fixes that matched no subtitle: {missed}", d)
    during = cfg("captions_during_headline")
    if not (during is True or (during == "translated" and lang != "en")):
        chunks = after_headline(chunks, hs)
    chunks = [{**x, "end": round(min(x["end"], dur), 3)} for x in chunks if x["start"] < dur - 0.3]
    write_json(d / "captions.json", chunks)
    (d / "captions.srt").write_text(srt(chunks), encoding="utf-8")
    place = (m.get("place") or "").strip()
    when = _nice_date(event_date(m, c) or info.get("upload_date"))
    channel = info.get("channel") or (c.get("overrides") or {}).get("channel") or ""
    tl = {
        "fps": fpsr, "width": int(s.get("render.width", 1080)), "height": int(s.get("render.height", 1920)),
        "duration": dur, "durationInFrames": max(1, int(round(dur * fpsr))),
        "coverFrame": cover,
        "video": ({"src": "picture.mp4", "width": cl.OUT_W, "height": cl.OUT_H} if composed else
                  {"src": "clip.mp4", "width": pr["width"], "height": pr["height"]}),
        "source": {"width": pr["width"], "height": pr["height"]}, "picture": bool(composed),
        "layout": layout, "scenes": scenes, "track": plan["track"],
        "headline": {"text": smart_quotes(m["headline"].strip()), "kicker": (m.get("kicker") or "").strip(), "end": hs,
                     "position": "top" if scenes and scenes[0][2] == "slide" else
                     headline_position(samples, fps, hs, scenes[0][2] if scenes else layout)},
        "tag": [x for x in [f"{channel} via YouTube" if c["kind"] == "url" and channel else channel,
                            " | ".join(x for x in [place, when] if x)] if x],
        "credit": f"Video: {channel}" if channel and cfg("credit_after_headline") else "",
        "captions": chunks,
        "masks": [] if composed else reel_masks(m, dur),
    }
    write_json(d / "timeline.json", tl)
    modes = ", ".join(f"{k} {v:.0%}" for k, v in sorted(stats["share"].items(), key=lambda x: -x[1]))
    log(f"frame: {pr['width']}x{pr['height']} {modes}; scenes={len(plan['scenes'])} faces={with_face:.0%} "
        f"cuts={len(an['cuts'])} turns={len(plan['switches'])} enlarge={stats['upscale']}x small-face="
        f"{stats['small_face_share']:.0%} masks={len(plan['masks'])} cover={cover / fpsr:.1f}s "
        f"headline={tl['headline']['position']} captions={len(chunks)}"
        f"{'' if composed else ' (Remotion crops)'}", d)


def _remotion(d: Path, args: list[str], out: Path, log_name: str, timeout_s: float = 900, attempts: int = 2,
              props: Path | None = None) -> Path:
    """Run the Remotion CLI. A render can hang when headless Chrome loses its page (e.g. after the PC slept):
    it gets a time limit, the whole process tree is killed, and it is tried once more."""
    from .agent import kill_tree
    cli = REMOTION / "node_modules" / "@remotion" / "cli" / "remotion-cli.js"
    if not cli.exists():
        raise RuntimeError("Remotion is not installed: run `npm install` in remotion/")
    out.parent.mkdir(parents=True, exist_ok=True)
    lg = d / "logs" / log_name
    lg.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["node", str(cli), *args, f"--props={props or d / 'timeline.json'}", f"--public-dir={d / 'public'}",
           "--log=warn", "--overwrite"]
    tail = ["no output"]
    for attempt in range(attempts):
        with open(lg, "w", encoding="utf-8") as fh:
            p = subprocess.Popen(cmd, cwd=REMOTION, stdout=fh, stderr=subprocess.STDOUT)
            try:
                rc = p.wait(timeout=timeout_s)
            except subprocess.TimeoutExpired:
                kill_tree(p)
                p.wait()
                rc = None
        if rc == 0 and out.exists():
            return out
        tail = lg.read_text(encoding="utf-8", errors="replace").strip().splitlines()[-5:] or tail
        if rc is None:
            tail = [f"timed out after {timeout_s:.0f} s"] + tail[-2:]
        log(f"remotion {'timed out' if rc is None else 'failed'} ({' | '.join(tail)[:200]})"
            f"{'; retrying' if attempt + 1 < attempts else ''}", d)
    raise RuntimeError("remotion failed: " + " | ".join(tail))


def stage_render(d: Path) -> None:
    conc = int(load_settings().get("render.concurrency", 4))
    tl = read_json(d / "timeline.json") or {}
    dur = float(tl.get("duration") or 60)
    out = _remotion(d, ["render", "src/clip.ts", "ClipReel", str(d / "render" / "reel.mp4"), f"--concurrency={conc}",
                        "--codec=h264", "--crf=18", "--audio-codec=aac", "--audio-bitrate=192k"],
                    d / "render" / "reel.mp4", "render.log", timeout_s=max(300.0, dur * 12))
    render_cover(d, tl)
    log(f"rendered {out.relative_to(d)}", d)


def render_cover(d: Path, tl: dict) -> None:
    """cover.jpg: the headline over the cover frame. A cover chosen after the headline has gone (the speaker
    only appears later) is rendered with the headline kept on screen."""
    cover = int(tl.get("coverFrame") or 0)
    props = d / "render" / "timeline_cover.json"  # the cover never shows a subtitle
    head = tl["headline"]
    if cover / tl.get("fps", 30) > float(head["end"]) - 0.3:
        head = {**head, "end": cover / tl.get("fps", 30) + 1.0}
    write_json(props, {**tl, "headline": head, "captions": []})
    _remotion(d, ["still", "src/clip.ts", "ClipReel", str(d / "render" / "cover.jpg"), f"--frame={cover}",
                  "--image-format=jpeg", "--jpeg-quality=92"], d / "render" / "cover.jpg", "cover.log", timeout_s=300,
              props=props)


def stage_qc(d: Path) -> None:
    reel = d / "render" / "reel.mp4"
    pr = ffprobe(reel)
    tl = read_json(d / "timeline.json")
    c, info = read_json(d / "clip.json"), read_json(d / "source.json")
    issues, warnings = [], []
    if (pr["width"], pr["height"]) != (tl["width"], tl["height"]):
        issues.append(f"size {pr['width']}x{pr['height']}")
    if not pr["audio"]:
        issues.append("no audio")
    if abs(pr["duration"] - tl["duration"]) > 0.5:
        issues.append(f"duration {pr['duration']:.1f} s, expected {tl['duration']:.1f} s")
    if pr["duration"] > float(cfg("post_max_s")):
        warnings.append(f"{pr['duration']:.0f} s: longer than clips.post_max_s ({cfg('post_max_s')} s)")
    elif pr["duration"] > 40:
        warnings.append(f"{pr['duration']:.0f} s: social-autopost saw Instagram reject reels over ~40 s (Meta's "
                        "documented limit is 15 min); watch the first long post")
    p = subprocess.run(["ffmpeg", "-v", "info", "-i", str(reel), "-af", "ebur128", "-f", "null", "-"],
                       capture_output=True, text=True)
    lufs = re.findall(r"I:\s+(-?[\d.]+) LUFS", p.stderr)
    loud = float(lufs[-1]) if lufs else None
    if loud is None or loud < -24:
        issues.append(f"audio too quiet ({loud} LUFS)")
    if not tl["captions"]:
        warnings.append("no subtitles (no speech after the headline?)")
    m = read_json(d / "moment.json") or {}
    src = [w for w in (read_json(d / "transcript.json") or {}).get("words", []) if not NOISE.match(w["text"])
           and _within(w, m.get("cut", {}).get("source_start", m.get("cut", {}).get("start", 0)),
                       m.get("cut", {}).get("source_end", m.get("cut", {}).get("end", 0)))]
    heard = read_json(d / "captions_words.json", []) or []
    if clip_lang(c, info) != "en":  # captions in other languages rarely have punctuation: judge the English line
        ends = bool(tl["captions"]) and bool(SENT_END.search(tl["captions"][-1]["text"]))
    else:
        ends = bool(src) and bool(SENT_END.search(src[-1]["text"]))
    cw_warn = content_warnings(heard, tl, source_ends_sentence=ends)
    drift = drift_warnings(heard, src)
    warnings += cw_warn + drift
    hold = [x for x in cw_warn if x.startswith("ends mid-sentence")] + drift
    if pr["duration"] > float(cfg("post_max_s")):
        hold.append(f"{pr['duration']:.0f} s, over clips.post_max_s")
    rights = rights_check(info, c.get("target")) if c["kind"] == "url" else info.get("rights") or {}
    if c["kind"] == "file":
        warnings.append("local file: check you may use this footage and credit it")
    elif rights.get("status") not in ("official", "licensed"):
        warnings.append(f"rights: {rights.get('why')}")
    n = max(1, min(18, int(pr["duration"] // 2)))
    step = max(0.5, pr["duration"] / n)
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(reel), "-vf",
                    f"fps=1/{step:.3f},scale=270:-2,tile=6x{math.ceil(n / 6)}", "-frames:v", "1",
                    str(d / "render" / "sheet.jpg")], capture_output=True)
    res = {"ok": not issues, "issues": issues, "warnings": warnings, "duration": round(pr["duration"], 2),
           "loudness_lufs": loud, "layout": tl["layout"], "captions": len(tl["captions"])}
    if not issues and cfg("visual_check"):
        v = visual_check(d, pr["duration"])
        res["visual"] = v
        warnings += [f"visual: {x}" for x in v.get("issues") or []]
        if not v.get("cover_ok", True) and v.get("cover_issue"):
            warnings.append(f"visual: {v['cover_issue']}")
        if not c.get("visual_fixed") and (_num(v.get("better_cover_s")) or v.get("subtitle_fixes") or v.get("masks")):
            write_json(d / "qc.json", res)
            apply_visual_fixes(d, v)
            return
        hold += [f"visual: {x}" for x in v.get("blocking") or [] if isinstance(x, str)]
        why = logo_hold(v.get("other_logo"), info, c, rights)
        if why:
            hold.append(why)
    ok_rights = (c.get("overrides") or {}).get("rights_ok")
    if c["kind"] == "url" and rights.get("action") in ("review", "block") and not ok_rights:
        hold.append(f"rights: {rights.get('why')} - check before posting")
    if (c.get("overrides") or {}).get("hold"):  # a person's hold (e.g. post it on another day)
        hold.append(str(c["overrides"]["hold"]))
    res["hold"] = hold
    write_json(d / "qc.json", res)
    log(f"qc: {'ok' if res['ok'] else 'FAILED'} {issues or ''} {warnings or ''}", d)
    if hold:
        log(f"held for review: {'; '.join(hold)[:400]}", d)
    if issues:
        raise RuntimeError("qc failed: " + "; ".join(issues))


def logo_hold(logo, info: dict, c: dict, rights: dict) -> str | None:
    """The hold for another source's logo seen by the visual check on a non-official upload (a likely re-upload),
    or None: no logo, an official channel, a person's --rights-ok, or the logo is the uploader's own."""
    logo = str(logo or "").strip()
    if not logo or c.get("kind") != "url" or rights.get("status") in ("official", "licensed") \
            or (c.get("overrides") or {}).get("rights_ok"):
        return None
    norm = lambda x: re.sub(r"[^a-z0-9]", "", str(x or "").lower())   # noqa: E731
    own = {norm(info.get("channel")), norm((info.get("handle") or "").lstrip("@"))} - {""}
    if any(o in norm(logo) or norm(logo) in o for o in own):
        return None
    return (f"rights: another source's logo on screen ({logo}) on a {info.get('channel')} upload - probably a "
            "re-upload; use the original (or --rights-ok)")


def uploader_note(info: dict) -> str:
    """For the visual check: who uploaded the video, so its own logo/bug is not taken for another source's."""
    ch, handle = info.get("channel") or "", info.get("handle") or ""
    if not ch and not handle:
        return ""
    return (f"Uploaded by: {ch}{f' ({handle})' if handle else ''} - this channel's own logo, bug or watermark is "
            "NOT another source's logo (leave other_logo empty for it).\n")


def visual_check(d: Path, dur: float) -> dict:
    """The clip-visual-check agent looks at the reel at 1 frame per second and the cover (advisory; it may
    suggest a better cover second and subtitle fixes)."""
    from .agent import skill_text
    reel, sheet, out = d / "render" / "reel.mp4", d / "render" / "visual.jpg", d / "visual.json"
    n = max(1, int(dur))
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(reel), "-vf",
                    f"fps=1,scale=216:-2,tile=8x{math.ceil(n / 8)}", "-frames:v", "1", str(sheet)],
                   capture_output=True)
    out.unlink(missing_ok=True)
    tl, m, c = read_json(d / "timeline.json") or {}, read_json(d / "moment.json") or {}, read_json(d / "clip.json")
    subs = "\n".join(f"[{x['start']:.1f}-{x['end']:.1f}] {x['text']}" for x in tl.get("captions", []))
    cut = m.get("cut") or {}
    words = (read_json(d / "transcript.json") or {}).get("words") or []
    said = passage_lines(words, float(cut.get("source_start", cut.get("start", 0))),
                         float(cut.get("source_end", cut.get("end", 0)))) if words else "(not available)"
    brief = c.get("brief") or {}
    prompt = (skill_text("clip-visual-check") + "\n\n---\n"
              f"Reel: {dur:.1f} s. Sheet: render/visual.jpg ({n} frames, 8 per row). Cover: render/cover.jpg.\n"
              + uploader_note(read_json(d / "source.json", {}) or {}) +
              f"Kicker: {m.get('kicker') or ''}\nHeadline: {m.get('headline')}\nFeatured speaker: {m.get('speaker')}"
              f"{' (' + brief['credential'] + ')' if brief.get('credential') else ''}\n"
              f"Names to check: {', '.join(list(m.get('verify') or []) + list(brief.get('verify') or [])) or 'none'}\n"
              f"Caption: {m.get('caption')}\nSubtitles (reel seconds):\n{subs}\n\n"
              f"The video's own transcript of this passage (source seconds; use it to correct garbled subtitles):\n"
              f"{said}\n\nWrite {out} (working folder {d}).")
    clip_agent(prompt, cwd=d, log_file=d / "logs" / "visual-check.log", writes=[out], name="clip-visual-check",
               timeout_min=8)
    v = read_json(out, None)
    if not isinstance(v, dict):
        log("visual check wrote nothing", d)
        return {}
    log(f"visual check: {'ok' if v.get('ok') else '; '.join((v.get('issues') or [])[:3])[:300]}", d)
    return v


def apply_visual_fixes(d: Path, v: dict) -> None:
    """Once per clip: take the visual check's cover second and subtitle fixes, then frame, render and check
    again."""
    c, m = read_json(d / "clip.json"), read_json(d / "moment.json")
    c["visual_fixed"] = True
    if _num(v.get("better_cover_s")) and not (c.get("overrides") or {}).get("cover_pinned"):
        c.setdefault("overrides", {})["cover_s"] = float(v["better_cover_s"]) + 0.5
    write_json(d / "clip.json", c)
    if v.get("subtitle_fixes") or v.get("masks"):
        m["subtitle_fixes"] = list(m.get("subtitle_fixes") or []) + [f for f in v.get("subtitle_fixes") or []
                                                                      if isinstance(f, dict)]
        ss = float((m.get("cut") or {}).get("source_start") or 0)
        for k in v.get("masks") or []:  # kept in source seconds, so they survive a re-cut
            if isinstance(k, dict) and _num(k.get("from")) and _num(k.get("to")) and k.get("edge") in ("top", "bottom"):
                m.setdefault("masks", []).append({"src_from": round(float(k["from"]) + ss, 2),
                                                  "src_to": round(float(k["to"]) + ss, 2), "edge": k["edge"],
                                                  "share": min(0.3, max(0.05, float(k.get("share") or 0.18)))})
        write_json(d / "moment.json", m)
    log(f"visual fixes: cover at {v.get('better_cover_s')} s, {len(v.get('subtitle_fixes') or [])} subtitle fix(es), "
        f"{len(v.get('masks') or [])} mask(s); re-rendering", d)
    stage_frame(d)
    stage_render(d)
    stage_qc(d)


def drift_warnings(heard: list[dict], src: list[dict]) -> list[str]:
    """The reel's subtitles (what the cut audio says) against the editor's passage: if the first or last words
    differ, the cut is offset from the chosen moment (the setup or the payoff is lost)."""
    import difflib
    a = [x for x in (norm_text(w["text"]) for w in heard) if x]
    b = [x for x in (norm_text(w["text"]) for w in src) if x]
    if len(a) < 8 or len(b) < 8:
        return []
    out = []
    for name, x, y in (("start", a[:8], b[:8]), ("end", a[-8:], b[-8:])):
        if difflib.SequenceMatcher(None, " ".join(x), " ".join(y)).ratio() < 0.5:
            out.append(f"the cut does not match the chosen passage at the {name} (audio offset?): heard "
                       f"\"{' '.join(x)}\", passage \"{' '.join(y)}\"")
    return out


def content_warnings(words: list[dict], tl: dict, source_ends_sentence: bool = False) -> list[str]:
    """Checks for problems seen when watching reels: a clip that stops mid-sentence, one-word subtitles,
    long silent stretches, and a layout that keeps switching. `source_ends_sentence`: the video's own
    transcript ends the passage on a full stop (whisper sometimes drops punctuation in run-on speech)."""
    out = []
    spoken = [w for w in words if not NOISE.match(w["text"])]
    if spoken and not SENT_END.search(spoken[-1]["text"]) and not source_ends_sentence:
        out.append(f"ends mid-sentence (last words: \"{' '.join(w['text'] for w in spoken[-4:])}\")")
    tiny = [c["text"] for c in tl.get("captions", []) if len(c["text"].split()) == 1]
    if tiny:
        out.append(f"one-word subtitles: {tiny[:3]}")
    caps, dur, hs = tl.get("captions", []), tl["duration"], tl["headline"]["end"]
    covered = sum(c["end"] - c["start"] for c in caps)
    if dur - hs > 8 and covered < 0.5 * (dur - hs):
        out.append(f"subtitles cover only {covered:.0f} of {dur - hs:.0f} s after the headline (music or silence?)")
    switches = len(tl.get("scenes") or []) - 1
    if switches > max(2, dur / 6):
        out.append(f"layout switches {switches} times")
    return out


def caption_text(m: dict, info: dict, c: dict) -> str:
    tags = " ".join("#" + re.sub(r"[^\w]", "", str(h).lstrip("#")) for h in (m.get("hashtags") or []) if str(h).strip())
    channel = info.get("channel") or ""
    credit = f"🎥 Video: {channel}" + (" on YouTube" if c["kind"] == "url" else "") if channel else ""
    parts = [smart_quotes(m["headline"].strip()), (m.get("caption") or "").strip(), credit, tags]
    return "\n\n".join(x for x in parts if x) + "\n"


def stage_export(d: Path, inbox: bool = False, account: str | None = None) -> Path:
    s = load_settings()
    c, info, m = read_json(d / "clip.json"), read_json(d / "source.json"), read_json(d / "moment.json")
    hold = (read_json(d / "qc.json", {}) or {}).get("hold") or []
    root = s.path("exports") / "clips"
    out = root / ("_review" if hold else "") / d.name
    for other in (root / d.name, root / "_review" / d.name):  # one copy: held or ready
        if other != out and other.exists():
            shutil.rmtree(other, ignore_errors=True)
    out.mkdir(parents=True, exist_ok=True)
    if hold:
        (out / "HOLD.txt").write_text("Held for review:\n- " + "\n- ".join(hold) + "\n", encoding="utf-8")
    shutil.copy2(d / "render" / "reel.mp4", out / "reel.mp4")
    for f in ["cover.jpg", "sheet.jpg"]:
        if (d / "render" / f).exists():
            shutil.copy2(d / "render" / f, out / f)
    shutil.copy2(d / "captions.srt", out / "captions.srt")
    shutil.copy2(d / "moment.json", out / "moment.json")
    (out / "caption.txt").write_text(caption_text(m, info, c), encoding="utf-8")
    cut = m["cut"]
    src = info.get("url") or info.get("file") or c["input"]
    (out / "credits.txt").write_text(
        f"Video: \"{info.get('title')}\" by {info.get('channel') or 'unknown'}"
        f"{', uploaded ' + info['upload_date'] if info.get('upload_date') else ''}\n"
        f"Source: {src}\nClip: {_fmt_len(cut.get('source_start', cut['start']))}-"
        f"{_fmt_len(cut.get('source_end', cut['end']))} of the source, original audio\n"
        f"Rights: {_rights_line(info, c)}\n",
        encoding="utf-8")
    log(f"exported {out}" + (" (held for review)" if hold else ""), d)
    if inbox and hold:
        log("not queued for posting: held for review", d)
    elif inbox:
        box = Path(os.environ.get("AUTOPOST_INBOX") or Path.home() / "SocialInbox")
        dest = (box / f"@{account.lstrip('@')}" if account else box) / d.name
        dest.mkdir(parents=True, exist_ok=True)
        shutil.copy2(out / "reel.mp4", dest / "video.mp4")
        shutil.copy2(out / "caption.txt", dest / "caption.txt")
        tl = read_json(d / "timeline.json") or {}
        yml = instagram_post_yaml(tl, m)
        if yml:
            (dest / "post.yaml").write_text(yml, encoding="utf-8")
        log(f"queued for posting: {dest}", d)
    return out


def _rights_line(info: dict, c: dict) -> str:
    if c.get("kind") == "file":
        return "local file - NOT VERIFIED, check before posting"
    r = rights_check(info, c.get("target"))
    if r["status"] in ("official", "licensed"):
        return f"{r['status']} channel listed in clip_targets.yaml"
    ok = " (cleared by a person: --rights-ok)" if (c.get("overrides") or {}).get("rights_ok") else ""
    return f"{r['status'].upper()} - {r['why']}{ok}" + ("" if ok else " - NOT VERIFIED, check before posting")


def instagram_post_yaml(tl: dict, m: dict) -> str:
    """post.yaml for social-autopost: the Instagram cover frame (the headline over the speaker) and, for reels
    longer than clips.instagram_max_s, an Instagram-only cut at the editor's `ig_end` (a sentence end) - or, when
    that cut would stop before the payoff, Facebook only (no Instagram copy without its payoff)."""
    lines, extra = [], ""
    if tl.get("coverFrame"):
        lines.append(f"  thumb_offset: {int(round(tl['coverFrame'] / tl.get('fps', 30) * 1000))}")
    cap, dur = cfg("instagram_max_s"), float(tl.get("duration") or 0)
    if cap and dur > float(cap) + 0.5:
        cut = m.get("cut") or {}
        ig, src0 = m.get("ig_end"), cut.get("source_start", cut.get("start"))
        payoff = (m.get("beats") or {}).get("payoff")
        if _num(ig) and _num(src0) and (not _num(payoff) or float(payoff) <= float(ig) + 0.5):
            lines.append(f"  trim_to: {min(float(cap) + 0.5, max(5.0, float(ig) - float(src0) + 0.35)):.2f}")
        else:
            extra = "platforms: [facebook]   # the Instagram cut would stop before the payoff\n"
            lines = []
    return ("instagram:\n" + "\n".join(lines) + "\n" if lines else "") + extra


# ------------------------------------------------------------------ targets + discovery
def load_targets() -> list[dict]:
    p = Path(cfg("targets"))
    p = p if p.is_absolute() else ROOT / p
    return (yaml.safe_load(p.read_text(encoding="utf-8")) or {}).get("targets") or [] if p.exists() else []


def _chan_key(url: str) -> str:
    return re.sub(r"/(videos|featured|streams)?/?$", "", (url or "").lower()).rstrip("/")


def _target_for(info: dict) -> dict | None:
    """The clip_targets.yaml target whose channel uploaded this video (by handle, URL or name), or None."""
    ch = (info.get("channel") or "").lower().replace(" ", "")
    handle = (info.get("handle") or "").lower().lstrip("@")
    curls = {_chan_key(info.get("channel_url") or "")}
    for t in load_targets():
        for u in t.get("channels") or []:
            h = _chan_key(u).rsplit("/", 1)[-1].lstrip("@")
            if _chan_key(u) in curls or (handle and h == handle) or (ch and h and ch == h):
                return t
        if ch and ch in [x.lower().replace(" ", "") for x in t.get("channel_names") or []]:
            return t
    return None


def _official(info: dict) -> bool:
    """The video comes from a channel listed in clip_targets.yaml (by handle, URL or name) whose content we may
    clip: a `rights: newsroom` target (another outlet's journalism) does not count."""
    t = _target_for(info)
    return bool(t) and (t.get("rights") or "official") in ("official", "licensed")


RIGHTS_DEFAULTS = {"newsroom": "review", "reupload": "block", "unverified": "allow", "newsrooms": [],
                   "reuploaders": []}
# channel names of clip/compilation channels that re-post other people's footage
REUPLOAD_CHANNEL = re.compile(r"\b(clips?|shorts|highlights?|moments|motivation(al)?|best of|fan ?(page|club)?s?|"
                              r"daily|uncut|archives?|re-?uploads?|edits|podcast clips|wisdom|mindset|speeches|"
                              r"interviews|insights|lectures)\b", re.I)
REUPLOAD_TEXT = re.compile(r"fair use|copyright disclaimer|section 107|i do not own|no copyright infringement|"
                           r"all rights (?:belong|go|reserved to)|not affiliated with|credits? ?(?:to|:)|\bsource ?:|"
                           r"original video|full (?:new )?(?:interview|speech|video|talk|conversation)|re-?upload", re.I)


def load_rights() -> dict:
    """The `rights:` policy in clip_targets.yaml: what to do with newsroom footage, re-uploads and other channels
    (allow | review | block) and the known newsroom and re-uploader channels."""
    p = Path(cfg("targets"))
    p = p if p.is_absolute() else ROOT / p
    data = (yaml.safe_load(p.read_text(encoding="utf-8")) or {}) if p.exists() else {}
    return {**RIGHTS_DEFAULTS, **(data.get("rights") or {})}


def _named(info: dict, names: list) -> bool:
    ch = re.sub(r"[^a-z0-9]", "", (info.get("channel") or "").lower())
    handle = (info.get("handle") or "").lower().lstrip("@")
    for x in names or []:
        k = re.sub(r"[^a-z0-9]", "", str(x).lower().lstrip("@"))
        if k and (k == ch or k == re.sub(r"[^a-z0-9]", "", handle)):
            return True
    return False


def rights_check(info: dict, target: str | None = None) -> dict:
    """Whose footage this is and what to do about it: {"status": official | licensed | newsroom | unverified |
    reupload | local, "action": allow | review | block, "why"}. Re-uploads of someone else's footage (a clips or
    fan channel, "fair use" disclaimers, "full interview" of a famous person on a channel that is not theirs) are
    blocked by default - use the original; another newsroom's footage is held for a person's review."""
    pol = load_rights()
    if info.get("file"):
        return {"status": "local", "action": "allow", "why": "local file: check you may use it"}
    ch = info.get("channel") or "?"
    t = _target_for(info)
    if t:
        r = t.get("rights") or "official"
        if r in ("official", "licensed"):
            return {"status": r, "action": "allow", "why": f"{ch}: {r} channel in clip_targets.yaml"}
        return {"status": "newsroom", "action": pol["newsroom"], "why": f"{ch}: another newsroom's footage"}
    if _named(info, pol.get("reuploaders")):
        return {"status": "reupload", "action": pol["reupload"],
                "why": f"{ch} is listed as a re-uploader in clip_targets.yaml"}
    if _named(info, pol.get("newsrooms")):
        return {"status": "newsroom", "action": pol["newsroom"], "why": f"{ch}: another newsroom's footage"}
    signals, score = [], 0
    if REUPLOAD_CHANNEL.search(ch):
        signals.append(f"channel name '{ch}' looks like a clips channel")
        score += 2
    text = f"{info.get('title') or ''}\n{info.get('description') or ''}"
    hits = sorted({h.lower() for h in REUPLOAD_TEXT.findall(text)})
    if hits:
        signals.append("title/description: " + ", ".join(f"'{h}'" for h in hits[:3]))
        score += 3 if any(x in " ".join(hits) for x in ("fair use", "disclaimer", "107", "do not own", "infringement"))\
            else 2
    title = (info.get("title") or "").lower()
    chl = ch.lower()
    for tg in load_targets():   # a famous person's interview on a channel that is not theirs
        name = (tg.get("name") or "").lower()
        if tg.get("match") and name and name in title and name.split()[-1] not in chl:
            signals.append(f"{tg['name']} on a channel that is not theirs")
            score += 2
            break
    if target and target.lower() in title and target.lower().split()[-1] not in chl and score:
        score += 1
    if score >= 3:
        return {"status": "reupload", "action": pol["reupload"],
                "why": f"{ch}: looks like a re-upload ({'; '.join(signals)}) - use the original source"}
    return {"status": "unverified", "action": pol["unverified"],
            "why": f"{ch}: not in clip_targets.yaml" + (f" ({'; '.join(signals)})" if signals else "")}


class RightsBlocked(SkipVideo):
    """The video is someone else's footage re-uploaded (or the rights policy blocks this channel)."""


SCAN_STATS: dict[str, int] = {}


def _median_views(videos: list[dict]) -> int | None:
    vs = sorted(int(v["view_count"]) for v in videos if v.get("view_count"))
    return vs[len(vs) // 2] if vs else None


def scan(days: int | None = None, per: int | None = None, min_len: float | None = None,
         region: str | None = None) -> list[dict]:
    """New videos on the target channels, best first. SCAN_STATS counts why others were skipped."""
    days = int(days or cfg("scan_days"))
    per = int(per or cfg("scan_per_channel"))
    seen = seen_ids()
    lo, hi = float(min_len if min_len is not None else cfg("scan_min_source_s")), float(cfg("scan_max_source_s"))
    cutoff = date.today() - timedelta(days=days)
    found: dict[str, dict] = {}
    listed: dict[str, list] = {}
    SCAN_STATS.clear()
    skipped: dict[str, str] = {}
    infos: dict[str, dict] = {}
    old_from: dict[str, int] = {}

    def skip(why: str) -> None:
        skipped[v["id"]] = why
    tabs = ["videos"] + (["shorts"] if cfg("scan_shorts") else [])
    for t in load_targets():
        if region and (t.get("region") or "global") != region:
            continue
        for ch, tab in ((c, tb) for c in t.get("channels") or [] for tb in tabs):
            key = ch if tab == "videos" else f"{ch}#{tab}"
            if key not in listed:
                try:
                    listed[key] = ytdl("latest", ch, per, tab)["videos"]
                except Exception as e:  # noqa: BLE001
                    print(f"  {ch} ({tab}): {e}", file=sys.stderr)
                    listed[key] = []
            vlo, vhi = (lo, hi) if tab == "videos" else (float(cfg("min_s")), 180.0)
            for k, v in enumerate(listed[key]):
                if k >= old_from.get(key, len(listed[key])):
                    skip(f"older than {days} days")  # uploads are listed newest first
                    continue
                if v["id"] in found:
                    continue
                if v["id"] in seen:
                    skip("already made")
                    continue
                if v.get("duration") and not vlo <= float(v["duration"]) <= vhi:   # Shorts are listed without
                    skip(f"shorter than {vlo:.0f} s or longer than {vhi:.0f} s")      # one: checked after info
                    continue
                words = [w.lower() for w in t.get("match") or []]
                if words and not any(w in (v.get("title") or "").lower() for w in words):
                    continue
                try:
                    info = infos.get(v["id"]) or ytdl("info", v["url"], retries=0)
                    infos[v["id"]] = info
                except Exception:  # noqa: BLE001
                    skip("unreadable")
                    continue
                up = info.get("upload_date")
                if not up or date.fromisoformat(up) < cutoff:
                    skip(f"older than {days} days")
                    if up:
                        old_from[key] = k
                    continue
                if not v.get("duration") and not vlo <= float(info.get("duration") or 0) <= vhi:
                    skip(f"shorter than {vlo:.0f} s or longer than {vhi:.0f} s")
                    continue
                if not (info.get("has_en_subs") or info.get("has_en_auto")) and info.get("duration", 0) > 3600:
                    skip("no captions and over an hour")
                    continue
                age = max(1, (date.today() - date.fromisoformat(up)).days + 1)
                w, h = info.get("width") or 0, info.get("height") or 0
                found[v["id"]] = {"target": t["name"], "url": info["url"], "title": info.get("title"),
                                  "height": min(w, h) if w and h and h > w else (info.get("max_height") or h or None),
                                  "aspect": round(w / h, 2) if w and h else None, "short": tab == "shorts",
                                  "format": video_format_tags(info),
                                  "channel": info.get("channel"), "uploaded": up, "duration": info.get("duration"),
                                  "views": info.get("view_count") or 0,
                                  "score": round((info.get("view_count") or 0) / age),
                                  "description": (info.get("description") or "")[:800],
                                  "chapters": [f"{_fmt_len(s)} {x}" for s, x in (info.get("chapters") or [])[:30]
                                               if s is not None],
                                  "captions": bool(info.get("has_en_subs") or info.get("has_en_auto")),
                                  "channel_median_views": _median_views(listed[key]),
                                  "rights": t.get("rights") or "official", "region": t.get("region") or "global",
                                  "language": info.get("language")}
    for vid, why in skipped.items():
        if vid not in found:
            SCAN_STATS[why] = SCAN_STATS.get(why, 0) + 1
    return sorted(found.values(), key=lambda x: -x["score"])


def video_format_tags(info: dict) -> list[str]:
    """What the video looks like, from a few of YouTube's storyboard frames: talking head, two-shot, wide shot,
    composite/slides, slides/graphics, B-roll, burned-in captions ([] when unknown)."""
    if not cfg("scan_format_tags") or not info.get("storyboard"):
        return []
    try:
        from . import clip_layout
        return clip_layout.format_tags(clip_layout.storyboard_frames(info["storyboard"]))["tags"]
    except Exception as e:  # noqa: BLE001 - a nice-to-have for the picker
        print(f"  format tags for {info.get('url')}: {str(e)[:120]}", file=sys.stderr)
        return []


# ------------------------------------------------------------------ driver
def process(d: Path, start: str = "transcript", only: str | None = None, inbox: bool = False,
            account: str | None = None) -> Path | None:
    fns = {"transcript": stage_transcript, "moment": stage_moment, "cut": stage_cut, "frame": stage_frame,
           "render": stage_render, "qc": stage_qc}
    order = STAGES[STAGES.index(start):] if not only else [only]
    check_rights(d)
    c = read_json(d / "clip.json")
    if order[0] in ("transcript", "moment", "cut"):  # a new cut: the visual check's cover/fix pass starts over
        c.pop("visual_fixed", None)
        if not (c.get("overrides") or {}).get("cover_pinned"):
            (c.get("overrides") or {}).pop("cover_s", None)
        write_json(d / "clip.json", c)
    out = None

    def status(s: str) -> None:
        cur = read_json(d / "clip.json")  # stages may have updated clip.json (e.g. the visual fixes)
        cur["status"] = s
        write_json(d / "clip.json", cur)
    for st in order:
        if st == "source":
            continue
        log(f"{d.name}: {st}", d)
        try:
            if st == "export":
                out = stage_export(d, inbox=inbox, account=account)
            else:
                fns[st](d)
        except Exception as e:
            status(f"failed at {st}: {str(e)[:300]}")
            raise
        status(f"done {st}")
    if order[-1] == "export":
        status("done")
    return out


def cmd_make(a):
    ov = {"start": a.start, "end": a.end, "headline": a.headline, "kicker": a.kicker, "layout": a.layout,
          "place": a.place, "channel": a.channel, "rights_ok": True if a.rights_ok else None}
    try:
        d = new_clip(a.input, a.target, ov, a.name)
    except RightsBlocked as e:
        raise SystemExit(f"not making a reel: {e}\n(pass --rights-ok if you have the rights to this footage)")
    log(f"clip folder: {d}", d)
    if a.n and a.n > 1:
        print_parts(make_many(d, a.n, inbox=a.inbox, account=a.account))
        return
    out = process(d, inbox=a.inbox, account=a.account)
    print(f"\nreel ready: {out / 'reel.mp4'}")


def make_many(d: Path, n: int, inbox: bool = False, account: str | None = None) -> list[tuple[Path, str]]:
    """Several reels from one video: one transcript, one editor pass for n different moments, then one clip
    folder per moment (<folder>_1 ... _n). Returns (folder, result) per reel; one failure does not stop the rest."""
    stage_transcript(d)
    parts = make_parts(d, stage_moments(d, n))
    c = read_json(d / "clip.json")
    c["status"] = f"split into {len(parts)} reels"
    write_json(d / "clip.json", c)
    results = []
    for p in parts:
        try:
            out = process(p, start="cut", inbox=inbox, account=account)
            results.append((p, str(out / "reel.mp4")))
        except Exception as e:  # noqa: BLE001
            log(f"{p.name} failed: {str(e)[:200]}", p)
            results.append((p, f"FAILED: {str(e)[:200]}"))
    return results


def print_parts(results: list[tuple[Path, str]]) -> None:
    ok = [r for r in results if not r[1].startswith("FAILED")]
    print(f"\n{len(ok)} of {len(results)} reel(s) ready")
    for p, r in results:
        m = read_json(p / "moment.json") or {}
        print(f"  {p.name}: {m.get('headline', '')}\n    {r}")


def cmd_redo(a):
    d = Path(a.folder)
    d = (d if d.exists() else clips_dir() / a.folder).resolve()  # Remotion runs in remotion/: needs absolute paths
    c = read_json(d / "clip.json")
    if a.layout or a.headline or a.cover is not None or a.date or a.rights_ok:
        ov = c.setdefault("overrides", {})
        if a.rights_ok:  # a person's decision: they have the rights (or this is the original upload)
            ov["rights_ok"] = True
        if a.layout:
            ov["layout"] = a.layout
        if a.date:
            ov["date"] = a.date
        if a.cover is not None:  # a person's choice: kept through re-cuts and the visual check
            ov["cover_s"], ov["cover_pinned"] = float(a.cover), True
        write_json(d / "clip.json", c)
        if a.headline:
            m = read_json(d / "moment.json")
            m["headline"] = a.headline
            write_json(d / "moment.json", m)
    try:
        out = process(d, start=a.start, inbox=a.inbox, account=a.account)
    except RightsBlocked as e:
        raise SystemExit(f"not making a reel: {e}\n(pass --rights-ok if you have the rights to this footage)")
    print(f"\nreel ready: {out / 'reel.mp4'}")


def _why_none() -> str:
    return "no new videos on the target channels" + (
        " (skipped: " + ", ".join(f"{n} {why}" for why, n in SCAN_STATS.items()) + ")" if SCAN_STATS else "")


def cmd_scan(a):
    rows = scan(a.days, a.per, a.min_len, a.region)
    if not rows:
        print(_why_none())
    for i, r in enumerate(rows, 1):
        print(f"{i:>2}. [{r['target']}] {r['title']}  ({r['channel']}, {r['uploaded']}, {_fmt_len(r['duration'])}, "
              f"{r['views']:,} views)\n    {r['url']}")


def spread(rows: list[dict], n: int) -> list[dict]:
    """The best n rows, taking each channel's best video before anyone's second (one busy channel such as a
    daily podcast must not fill the whole batch). Order within a round keeps the score order."""
    seen: dict[str, int] = {}
    ranked = []
    for i, r in enumerate(rows):
        key = (r.get("channel") or r.get("target") or "").lower()
        ranked.append((seen.get(key, 0), i, r))
        seen[key] = seen.get(key, 0) + 1
    return [r for _, _, r in sorted(ranked, key=lambda x: x[:2])][:n]


def recent_headlines(days: int = 7) -> list[str]:
    """Headlines of clip reels exported in the last `days` days, newest first (so the picker avoids repeats)."""
    root = load_settings().path("exports") / "clips"
    cutoff = time.time() - days * 86400
    files = [f for f in root.glob("*/moment.json") if f.stat().st_mtime >= cutoff] if root.exists() else []
    out = []
    for f in sorted(files, key=lambda f: -f.stat().st_mtime):
        h = (read_json(f, {}) or {}).get("headline")
        if h:
            out.append(h)
    return out


def pick_videos(rows: list[dict], n: int, focus: str | None = None) -> list[dict]:
    """The clip-picker agent reads the candidate videos and returns up to 2n of them, best first, each with a
    brief for the editor (who the speaker is to a general audience, the story, where to look). Falls back to
    `spread` when the agent writes nothing usable. `focus` steers the batch ("Indian politics, startups and
    sports for an Indian audience")."""
    from .agent import skill_text
    pool = spread(rows, int(cfg("pick_pool")))
    if not pool:
        return []
    wd = clips_dir() / "_picks" / datetime.now().strftime("%Y-%m-%d_%H%M%S")
    wd.mkdir(parents=True, exist_ok=True)
    cands = [{"id": i, "url": r["url"], "title": r["title"], "channel": r["channel"], "uploaded": r["uploaded"],
              "length": _fmt_len(r["duration"]), "views": r["views"], "views_per_day": r["score"],
              "channel_median_views": r.get("channel_median_views"), "rights": r.get("rights", "official"),
              "region": r.get("region", "global"), "language": r.get("language"),
              "height": r.get("height"), "aspect": r.get("aspect"), "format": r.get("format") or [],
              "short": bool(r.get("short")),
              "captions": r.get("captions"), "description": r.get("description", ""),
              "chapters": r.get("chapters", [])} for i, r in enumerate(pool, 1)]
    write_json(wd / "candidates.json", cands)
    out = wd / "picks.json"
    recent = recent_headlines()
    prompt = (skill_text("clip-picker") + "\n\n---\n"
              f"Today is {date.today():%Y-%m-%d}. Candidates: {wd / 'candidates.json'} ({len(cands)} videos).\n"
              + (f"FOCUS FOR THIS BATCH: {focus}\n" if focus else "") +
              f"Pick up to {2 * n} videos, best first (the first {n} that yield a good moment become reels; the "
              f"rest are backups). Fewer is fine when the rest are not worth a reel.\n"
              + ("Stories already posted this week (do not repeat them):\n- " + "\n- ".join(recent[:40]) + "\n"
                 if recent else "") +
              f"Write {out}.")
    clip_agent(prompt, cwd=wd, log_file=wd / "picker.log", writes=[out], name="clip-picker",
               timeout_min=float(cfg("agent_timeout_min")) * 1.5)
    picks = read_json(out, None)
    by_url = {c["url"]: pool[c["id"] - 1] for c in cands}
    by_id = {c["id"]: pool[c["id"] - 1] for c in cands}
    chosen = []
    for p in picks if isinstance(picks, list) else []:
        if not isinstance(p, dict):
            continue
        r = by_url.get(p.get("url")) or by_id.get(p.get("id"))
        if r and all(r is not x for x in chosen) \
                and sum(1 for x in chosen if x.get("channel") == r.get("channel")) < 2:
            brief = {k: p.get(k) for k in ("speaker", "credential", "story", "look_for", "audience", "why",
                                           "confidence", "sensitivity", "verify") if p.get(k)}
            r = {**r, "brief": brief, "speaker": p.get("speaker") or r["target"]}
            chosen.append(r)
    if not chosen:
        log("clip picker returned no usable picks; using the views-per-day ranking")
        return spread(rows, 2 * n)
    log(f"clip picker chose {len(chosen)} of {len(cands)} videos ({wd})")
    for s in (x for p in picks if isinstance(p, dict) for x in p.get("skipped") or []) if isinstance(picks, list) \
            else []:
        if isinstance(s, dict) and by_id.get(s.get("id")):
            log(f"  skipped: {by_id[s['id']]['title']} - {str(s.get('why'))[:160]}")
    for i, r in enumerate(chosen, 1):
        log(f"  {i}. {r['title']} ({r['channel']}) - {(r['brief'].get('story') or '')[:140]}")
    return chosen


def cmd_auto(a):
    rows = scan(a.days, a.per, a.min_len, a.region)
    if not rows:
        print(_why_none())
    picks = spread(rows, a.n) if a.no_picker else pick_videos(rows, a.n, a.focus)
    made, failed, skipped = [], [], []
    for r in picks:
        if len(made) >= a.n:
            break
        try:
            d = new_clip(r["url"], r.get("speaker") or r["target"], {}, brief=r.get("brief"))
            log(f"clip folder: {d}", d)
            made.append(process(d, inbox=a.inbox, account=a.account))
        except SkipVideo as e:
            skipped.append((r["url"], str(e)[:200]))
            print(f"SKIPPED {r['url']}: {e}", file=sys.stderr)
        except Exception as e:  # noqa: BLE001
            failed.append((r["url"], str(e)[:200]))
            print(f"FAILED {r['url']}: {e}", file=sys.stderr)
    print(f"\n{len(made)} reel(s) ready" + "".join(f"\n  {x}" for x in made if x)
          + "".join(f"\nskipped (no strong moment, or rights): {u} ({e})" for u, e in skipped)
          + "".join(f"\nfailed: {u} ({e})" for u, e in failed))


def add_cli(sp) -> None:
    p = sp.add_parser("clip", help="clip reels: a real video moment with a headline and subtitles")
    cs = p.add_subparsers(dest="clip_cmd", required=True)
    m = cs.add_parser("make", help="make a clip reel from a YouTube URL or a local video file")
    m.add_argument("input")
    m.add_argument("--n", type=int, default=1, help="make this many reels (different moments) from the video")
    m.add_argument("--target", help="person or company the reel is about (helps the editor and the subtitles)")
    m.add_argument("--start", type=float, help="source seconds (skip the editor's choice; use with --end)")
    m.add_argument("--end", type=float)
    m.add_argument("--headline", help="headline to use (with --start/--end the editor agent is skipped)")
    m.add_argument("--kicker")
    m.add_argument("--place")
    m.add_argument("--channel", help="credit for a local file")
    m.add_argument("--layout", choices=["auto", "crop", "contain"])
    m.add_argument("--rights-ok", action="store_true",
                   help="you have the rights to this footage (a re-upload or blocked channel is made anyway)")
    m.add_argument("--name", help="clip folder name")
    m.add_argument("--inbox", action="store_true", help="also drop video.mp4 + caption.txt into SocialInbox")
    m.add_argument("--account", help="SocialInbox @account sub-folder")
    m.set_defaults(fn=cmd_make)
    r = cs.add_parser("redo", help="re-run a clip from a stage")
    r.add_argument("folder")
    r.add_argument("--from", dest="start", choices=STAGES[1:], default="frame")
    r.add_argument("--layout", choices=["auto", "crop", "contain"])
    r.add_argument("--rights-ok", action="store_true", help="you have the rights to this footage (kept)")
    r.add_argument("--headline")
    r.add_argument("--cover", type=float, help="reel second for the cover (kept through re-cuts)")
    r.add_argument("--date", help="YYYY-MM-DD the person spoke, for the on-screen credit (default: editor's, else upload)")
    r.add_argument("--inbox", action="store_true")
    r.add_argument("--account")
    r.set_defaults(fn=cmd_redo)
    s = cs.add_parser("scan", help="list new videos on the target channels (config/clip_targets.yaml)")
    s.add_argument("--days", type=int)
    s.add_argument("--per", type=int, help="newest videos to look at per channel")
    s.add_argument("--min-len", type=float, help="shortest source video in seconds (default clips.scan_min_source_s)")
    s.add_argument("--region", help="only targets with this region in clip_targets.yaml (e.g. india)")
    s.set_defaults(fn=cmd_scan)
    au = cs.add_parser("auto", help="make reels from the best new videos found by scan")
    au.add_argument("--n", type=int, default=2)
    au.add_argument("--days", type=int)
    au.add_argument("--per", type=int)
    au.add_argument("--min-len", type=float)
    au.add_argument("--region", help="only targets with this region in clip_targets.yaml (e.g. india)")
    au.add_argument("--focus", help="what this batch should be about, for the clip-picker agent")
    au.add_argument("--inbox", action="store_true")
    au.add_argument("--account")
    au.add_argument("--no-picker", action="store_true",
                    help="rank by views per day instead of asking the clip-picker agent")
    au.set_defaults(fn=cmd_auto)
