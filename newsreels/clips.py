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
    "min_s": 12, "max_s": 36,            # clip length the editor may pick (sentence edges can add a few seconds)
    "post_max_s": 40,                    # Instagram's API rejects Reels longer than ~40 s (social-autopost)
    "headline_s": 3.4,                   # headline on screen (longer headlines get up to +1.2 s)
    "lead_s": 0.12, "tail_s": 0.45,      # air before the first and after the last word
    "margin_s": 6.0,                     # extra seconds downloaded on each side (alignment + sentence edges)
    "layout": "auto",                    # auto | crop (follow the speaker's face) | contain (whole frame, blurred fill)
    "captions_during_headline": False,   # the outlets hide subtitles while the headline is up
    "credit_after_headline": True,       # small "Video: <channel>" tag after the headline goes away
    "whisper_model": None,               # null = voice.whisper_model
    "max_source_min": 120,               # longest source video transcribed with whisper (no captions)
    "agent_timeout_min": 12,
    "fix_rounds": 2,
    "caption_max_chars": 62,
    "loudness_lufs": -14,
    "targets": "config/clip_targets.yaml",
    "scan_days": 3, "scan_per_channel": 6, "scan_min_source_s": 240, "scan_max_source_s": 10800,
}
NOISE = re.compile(r"^\[.*\]$|^\(.*\)$")
SENT_END = re.compile(r"[.?!][\"'”’)\]]*$")
EMOJI = re.compile("[\U0001F300-\U0001FAFF\u2600-\u27BF]")


def cfg(key: str):
    return load_settings().get(f"clips.{key}", DEFAULTS[key])


def log(msg: str, d: Path | None = None) -> None:
    line = f"[{datetime.now():%H:%M:%S}] {msg}"
    print(line, flush=True)
    if d is not None:
        with open(d / "log.txt", "a", encoding="utf-8") as fh:
            fh.write(line + "\n")


# ------------------------------------------------------------------ yt-dlp (news-media-agent's interpreter)
TRANSIENT = re.compile(r"HTTP Error (403|429|5\d\d)|timed out|Connection reset|Remote end closed|IncompleteRead|"
                       r"ffmpeg exited with code", re.I)


def ytdl(job: str, *args, timeout: int = 1200, retries: int = 1) -> dict:
    """Run one yt-dlp job with news-media-agent's interpreter. YouTube's throttling errors are usually
    temporary, so those are retried after a pause."""
    s = load_settings()
    cmd = [s.get("paths.media_python", "python"), str(HELPER), str(s.path("news_media_agent")), job, *map(str, args)]
    for attempt in range(retries + 1):
        p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
        lines = [x for x in (p.stdout or "").strip().splitlines() if x.startswith("{")]
        if p.returncode == 0 and lines:
            return json.loads(lines[-1])
        tail = (p.stderr or p.stdout or "").strip().splitlines()[-1:] or ["no output"]
        if attempt < retries and TRANSIENT.search(p.stderr or ""):
            time.sleep(20 * (attempt + 1))
            continue
        raise RuntimeError(f"yt-dlp {job} failed: {tail[0][:300]}")
    raise RuntimeError(f"yt-dlp {job} failed")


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
                  fast: bool = False) -> list[dict]:
    """Word times from faster-whisper (times relative to `start`). `fast` (greedy decoding, skips silence) is for
    whole-video transcripts used only to choose the moment; the cut clip is transcribed again carefully."""
    import numpy as np
    from faster_whisper import WhisperModel
    name = cfg("whisper_model") or load_settings().get("voice.whisper_model", "small.en")
    if name not in _wmodel:
        _wmodel[name] = WhisperModel(name, device="cpu", compute_type="int8")
    cmd = ["ffmpeg", "-v", "error"] + (["-ss", f"{start:.3f}"] if start else []) + ["-i", str(media)]
    cmd += (["-t", f"{dur:.3f}"] if dur else []) + ["-vn", "-ar", "16000", "-ac", "1", "-f", "f32le", "-"]
    pcm = subprocess.run(cmd, capture_output=True, check=True).stdout
    segs, _ = _wmodel[name].transcribe(np.frombuffer(pcm, np.float32), word_timestamps=True, language="en",
                                       beam_size=1 if fast else 5, vad_filter=fast,
                                       condition_on_previous_text=False, initial_prompt=prompt or None)
    return [{"text": w.word.strip(), "start": round(float(w.start), 3), "end": round(float(w.end), 3)}
            for s in segs for w in (s.words or []) if w.word.strip()]


# ------------------------------------------------------------------ moment checks
def norm_text(t: str) -> str:
    t = (t or "").lower().replace("’", "'").replace("‘", "'")
    t = re.sub(r"[^a-z0-9' ]+", " ", t).replace("'", "")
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


def check_moment(m: dict, words: list[dict], duration: float, fixed: tuple | None = None) -> list[str]:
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
    if st < 0 or (duration and en > duration + 0.5):
        errs.append(f"start/end must be inside the video (0-{duration:.0f} s)")
    passage = norm_text(" ".join(w["text"] for w in words_between(words, st, en, pad=1.0)))
    if not passage:
        errs.append("no speech between start and end")
    h = (m.get("headline") or "").strip()
    n = len(h.split())
    if not 5 <= n <= 18 or len(h) > 120:
        errs.append(f"headline has {n} words / {len(h)} characters; use 8-16 words, at most 110 characters")
    if EMOJI.search(h):
        errs.append("no emojis in the headline")
    banned = [b for b in load_settings().get("script.banned_words", []) or [] if re.search(rf"\b{b}\b", h, re.I)]
    if banned:
        errs.append(f"avoid hype words in the headline: {', '.join(banned)}")
    for q in headline_quotes(h):
        parts = [norm_text(x) for x in re.split(r"\.\.\.|…", q) if norm_text(x)]
        if passage and not all(p in passage for p in parts):
            errs.append(f"the quote ‘{q}’ is not word for word in the chosen passage")
    q = norm_text(m.get("quote") or "")
    if q and passage and q not in passage:
        errs.append("`quote` must be copied exactly from the chosen passage")
    if len((m.get("caption") or "").strip()) < 40:
        errs.append("write a 2-3 paragraph `caption`")
    if not isinstance(m.get("hashtags"), list):
        errs.append("`hashtags` must be a list")
    return errs


def snap(words: list[dict], start: float, end: float) -> tuple[float, float]:
    """Move start/end onto word edges so no word is cut, with a little air. A stray sentence fragment at either
    edge (under 3 s) is dropped."""
    ws = [w for w in words if not NOISE.match(w["text"])]
    inside = [i for i, w in enumerate(ws) if _within(w, start, end)]
    if inside:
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
    return max(0.0, start - float(cfg("lead_s"))), end + float(cfg("tail_s"))


def align_delta(ref: list[dict], raw: list[dict], expected: float) -> float | None:
    """Offset (raw time - source time) that lines the passage's first words up with the downloaded cut's words."""
    ref = [w for w in ref if not NOISE.match(w["text"])][:5]
    raw = [w for w in raw if not NOISE.match(w["text"])]
    if len(ref) < 3:
        return None
    i = match_index(ref, raw, ref[0]["start"] + expected)
    return None if i is None else raw[i]["start"] - ref[0]["start"]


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


def match_index(ref: list[dict], raw: list[dict], expected: float) -> int | None:
    """Index in `raw` where the word run `ref` (3-5 words) is heard, nearest to the expected raw time."""
    if len(ref) < 3:
        return None
    rt = [norm_text(w["text"]) for w in ref]
    best = None
    for i in range(len(raw)):
        tok = [norm_text(w["text"]) for w in raw[i:i + len(rt)]]
        if sum(a == b for a, b in zip(rt, tok)) >= min(3, len(rt)):
            if best is None or abs(raw[i]["start"] - expected) < abs(raw[best]["start"] - expected):
                best = i
    return best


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


def fix_word_terms(words: list[dict], terms: list[str]) -> list[dict]:
    """fix_terms on a word list: "alpha" + "genome" become one word "AlphaGenome" (keeping punctuation)."""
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
            out.append({**words[i], "text": fix_terms(words[i]["text"], terms)})
            i += 1
    return out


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
    for a, b in zip(chunks, chunks[1:]):
        a["end"] = min(a["end"] + 0.35, b["start"]) if b["start"] - a["end"] < 0.6 else a["end"] + 0.35
    if chunks:
        chunks[-1]["end"] += 0.35
    for c in chunks:
        c["text"] = re.sub(r"\s+", " ", c["text"]).strip()
        c["start"], c["end"] = round(c["start"], 3), round(max(c["end"], c["start"] + 0.6), 3)
    return chunks


def after_headline(chunks: list[dict], hs: float) -> list[dict]:
    """Subtitles start when the headline goes; a chunk mostly spoken under the headline is dropped."""
    out = []
    for x in chunks:
        if x["end"] - hs >= max(0.6, 0.5 * (x["end"] - x["start"])):
            out.append({**x, "start": max(x["start"], hs)})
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


def main_faces(samples: list[list], cuts: set[int], window: int = 7) -> list[list | None]:
    """The speaker's face per sample. Around each sample (±`window` samples, same camera shot) detections are
    grouped by position and the group with the most face area wins, so a short or static false detection
    (a hand, a plant, a poster) or a small face in the background loses, and a moving handheld camera is
    followed. Detections low in the frame count less."""
    n = len(samples)
    bounds = [0] + sorted(c for c in cuts if 0 < c < n) + [n]
    shot = [0] * n
    for k, (a, b) in enumerate(zip(bounds, bounds[1:])):
        for i in range(a, b):
            shot[i] = k
    out: list[list | None] = [None] * n
    for i in range(n):
        if not samples[i]:
            continue
        lo_i, hi_i = max(0, i - window), min(n, i + window + 1)
        dets = [f for j in range(lo_i, hi_i) if shot[j] == shot[i] for f in samples[j]]
        groups: list[dict] = []
        for f in sorted(dets, key=lambda d: d[0] + d[2] / 2):
            cx = f[0] + f[2] / 2
            weight = f[2] * f[3] * (0.4 if f[1] + f[3] / 2 > 0.65 else 1.0)
            g = groups[-1] if groups and cx - groups[-1]["hi"] <= 0.06 else None
            if g is None:
                g = {"lo": cx, "hi": cx, "score": 0.0}
                groups.append(g)
            g["hi"] = cx
            g["score"] += weight
        best = max(groups, key=lambda g: g["score"])
        mine = [f for f in samples[i] if best["lo"] - 0.02 <= f[0] + f[2] / 2 <= best["hi"] + 0.02]
        if mine:
            out[i] = max(mine, key=lambda f: f[2] * f[3])
    return out


def keep_faces_inside(keys: list[list[float]], main: list[list | None], fps: float, crop_w: float) -> list[list[float]]:
    """Shift the crop where the speaker's face would be cut by its edge (smoothing lags behind fast moves)."""
    lo, hi = crop_w / 2, 1 - crop_w / 2
    out = []
    for t, cx in keys:
        i = int(t * fps + 1e-6)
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
                       deadzone: float = 0.03) -> list[list[float]]:
    """samples[i] = faces [(x, y, w, h) normalised] at time i/fps. Returns keyframes [[t, cx]]: the crop centre
    follows the speaker's face (main_faces), steady (median + mean + dead zone) and jumps only on scene cuts."""
    n = len(samples)
    lo, hi = crop_w / 2, 1 - crop_w / 2
    bounds = [0] + sorted(c for c in cuts if 0 < c < n) + [n]
    main = main_faces(samples, cuts)
    keys: list[list[float]] = []
    for a, b in zip(bounds, bounds[1:]):
        if b <= a:
            continue
        xs: list[float | None] = [f[0] + f[2] / 2 if f else None for f in main[a:b]]
        known = [x for x in xs if x is not None]
        if not known:
            filled = [0.5] * len(xs)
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
            c = round(min(hi, max(lo, cam)), 4)
            if i == 0 and keys:
                keys.append([round(t - 0.001, 3), keys[-1][1]])
            keys.append([round(t, 3), c])
    return keep_faces_inside(keys, main, fps, crop_w)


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


def sample_faces(video: Path, fps: float = 5.0, width: int = 640) -> tuple[list[list], set[int]]:
    import cv2
    import numpy as np

    from .media_analysis import _faces
    info = ffprobe(video)
    w, h = info["width"], info["height"]
    hh = int(round(width * h / w / 2)) * 2
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(video), "-vf",
                          f"fps={fps},scale={width}:{hh},format=gray", "-f", "rawvideo", "-"],
                         capture_output=True, check=True).stdout
    n = len(raw) // (width * hh)
    frames = np.frombuffer(raw[:n * width * hh], np.uint8).reshape(n, hh, width)
    samples, cuts, prev, prevh = [], set(), None, None
    for i, g in enumerate(frames):
        samples.append([list(f) for f in _faces(cv2.equalizeHist(g))])
        small = cv2.resize(g, (32, 18), interpolation=cv2.INTER_AREA).astype(np.int16)
        hist = cv2.calcHist([g], [0], None, [32], [0, 256])
        hist = hist / max(1.0, float(hist.sum()))
        # a camera cut changes the picture (dark shots) or its brightness mix (charts, slides) at once
        if prev is not None and (float(np.abs(small - prev).mean()) > 15 or float(np.abs(hist - prevh).sum()) > 0.3):
            cuts.add(i)
        prev, prevh = small, hist
    return samples, cuts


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


def new_clip(inp: str, target: str | None, overrides: dict, name: str | None = None) -> Path:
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
    write_json(d / "source.json", info)
    write_json(d / "clip.json", {"input": inp, "kind": "url" if is_url(inp) else "file", "video_id": vid,
                                 "target": target, "overrides": {k: v for k, v in overrides.items() if v is not None},
                                 "created": now_iso(), "status": "new"})
    return d


# ------------------------------------------------------------------ stages
def stage_transcript(d: Path) -> None:
    c, info = read_json(d / "clip.json"), read_json(d / "source.json")
    words, how = None, None
    if c["kind"] == "url" and (info.get("has_en_subs") or info.get("has_en_auto")):
        for attempt in range(2):
            try:
                r = ytdl("subs", c["input"], d / "source" / "subs.json3")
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
        log(f"transcribing {min(info.get('duration') or limit, limit) / 60:.0f} min with whisper ...", d)
        words = whisper_words(media, dur=limit if (info.get("duration") or 0) > limit else None, fast=True)
        how = "whisper"
    if not words:
        raise RuntimeError("no speech found in the video")
    lines = transcript_lines(words)
    write_json(d / "transcript.json", {"source": how, "words": words})
    (d / "transcript.txt").write_text(transcript_text(lines), encoding="utf-8")
    log(f"transcript: {len(words)} words from {how}", d)


def _fmt_len(s: float) -> str:
    m, s = divmod(int(s or 0), 60)
    return f"{m}:{s:02d}"


def _num(x) -> bool:
    try:
        float(x)
        return True
    except (TypeError, ValueError):
        return False


def stage_moment(d: Path) -> None:
    from .agent import run_agent, skill_text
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
        rng = (f"\nUse exactly this passage: start={fixed[0]} end={fixed[1]} (write the words for it)." if fixed
               else "")
        prompt = (skill_text("clip-editor") + "\n\n---\n"
                  f"Featured: {c.get('target') or 'the main speaker'}\n"
                  f"Video: \"{info.get('title')}\" by {info.get('channel') or 'unknown'}, uploaded "
                  f"{info.get('upload_date') or 'unknown'}, {_fmt_len(dur)} long. {info.get('url') or ''}\n"
                  f"Description: {(info.get('description') or '').strip()[:900]}\n"
                  f"Allowed clip length: {cfg('min_s')}-{cfg('max_s')} seconds (aim for 20-32; reels over 40 s cannot be posted to Instagram).{rng}\n"
                  f"Your working folder: {d}. Read transcript.txt there and write moment.json.")
        logf = d / "logs" / "clip-editor.log"
        res = run_agent(prompt, cwd=d, log=logf, allow=[f"write({out})"],
                        timeout_min=float(cfg("agent_timeout_min")), name="clip-editor")
        for rnd in range(int(cfg("fix_rounds")) + 1):
            m = read_json(out, None)
            if isinstance(m, dict) and not fixed and _num(m.get("start")) and _num(m.get("end")) \
                    and boundary_problems(words, float(m["start"]), float(m["end"])):
                sn = sentence_snap(words, float(m["start"]), float(m["end"]), float(cfg("min_s")),
                                   float(cfg("max_s")))
                if sn:
                    log(f"moved {m['start']}-{m['end']} to sentence edges {sn[0]:.1f}-{sn[1]:.1f}", d)
                    m["start"], m["end"] = sn
                    write_json(out, m)
            errs = ["moment.json is missing or not valid JSON"] if not isinstance(m, dict) else \
                check_moment(m, words, dur, fixed)
            if not errs:
                break
            log("editor: " + "; ".join(errs), d)
            if rnd == int(cfg("fix_rounds")):
                raise RuntimeError("clip editor could not produce a valid moment: " + "; ".join(errs))
            res = run_agent("Fix these problems in moment.json, then write it again:\n- " + "\n- ".join(errs),
                            cwd=d, log=logf, allow=[f"write({out})"], timeout_min=float(cfg("agent_timeout_min")),
                            resume=res.session_id, name="clip-editor fix")
        m = read_json(out)
    st, en = snap(words, float(m["start"]), float(m["end"]))
    m["cut"] = {"start": round(st, 3), "end": round(min(en, dur), 3)}
    write_json(out, m)
    log(f"moment {_fmt_len(st)}-{_fmt_len(en)} ({en - st:.1f} s): {m['headline']}", d)


def download_range(d: Path, url: str, a: float, b: float, work: Path) -> Path:
    """Only the needed seconds; on failure (YouTube throttling, ffmpeg hiccups) retry once, then download the
    whole video and cut it locally."""
    for attempt in range(2):
        try:
            f = ytdl("cut", url, f"{a:.3f}", f"{b:.3f}", work, "raw")["file"]
            if f:
                return Path(f)
        except Exception as e:  # noqa: BLE001
            log(f"range download failed ({str(e)[:160]}){'; retrying in 15 s' if attempt == 0 else ''}", d)
            if attempt == 0:
                time.sleep(15)
    log("downloading the whole video and cutting locally", d)
    full = ytdl("video", url, work / "full", timeout=3600)["file"]
    if not full:
        raise RuntimeError("could not download the video")
    raw = work / "raw_local.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{a:.3f}", "-i", full, "-t", f"{b - a:.3f}", "-c:v",
                    "libx264", "-crf", "14", "-preset", "fast", "-c:a", "aac", "-b:a", "256k", str(raw)],
                   check=True, capture_output=True)
    Path(full).unlink(missing_ok=True)
    return raw


def stage_cut(d: Path) -> None:
    c, info, m = read_json(d / "clip.json"), read_json(d / "source.json"), read_json(d / "moment.json")
    words = read_json(d / "transcript.json")["words"]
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
    m["glossary"] = terms
    # No initial prompt: with small models a prompt can make whisper skip whole sentences. Names and product
    # terms are respelled afterwards from the glossary (fix_terms).
    rw = [w for w in whisper_words(raw) if not NOISE.match(w["text"])]
    lead, tail = float(cfg("lead_s")), float(cfg("tail_s"))
    delta = align_delta(passage, rw, expected=-a)
    if delta is None:
        log("could not match the cut to the transcript; using the requested times", d)
        delta = -a
    s0, e0 = st + delta, en + delta
    inside = [w for w in rw if w["end"] > s0 + 0.1 and w["start"] < e0 - 0.1]
    if inside:  # never clip a word: widen to the words actually heard at the start
        s0 = min(s0, inside[0]["start"] - lead)
    last_ref = passage[-4:]
    k = match_index(last_ref, rw, last_ref[0]["start"] + delta) if len(last_ref) >= 3 else None
    if k is not None and k + len(last_ref) - 1 < len(rw):  # end right after the passage's last word is heard
        last = rw[k + len(last_ref) - 1]
        e0 = last["end"] + tail
        if k + len(last_ref) < len(rw):
            e0 = min(e0, max(last["end"] + 0.08, rw[k + len(last_ref)]["start"] - 0.05))
    elif inside:
        e0 = max(e0, inside[-1]["end"] + tail)
    before = (s0, e0)
    s0, e0 = heard_sentence_edges(rw, s0, e0, lead, tail, reach=max(1.0, margin - 0.5))
    if e0 - s0 > float(cfg("post_max_s")):  # widening would make it too long to post: drop the fragment instead
        s0, e0 = before[0], trim_trailing_fragment(rw, before[0], before[1], tail)
    rawdur = ffprobe(raw)["duration"]
    s0, e0 = max(0.0, s0), min(rawdur, e0)
    dur = e0 - s0
    pub = d / "public"
    pub.mkdir(exist_ok=True)
    out = pub / "clip.mp4"
    lufs = float(cfg("loudness_lufs"))
    af = (f"loudnorm=I={lufs}:TP=-1.5:LRA=11,afade=t=in:d=0.06,afade=t=out:st={max(0.0, dur - 0.25):.3f}:d=0.25,"
          "aresample=48000")
    p = subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{s0:.3f}", "-i", str(raw), "-t", f"{dur:.3f}",
                        "-vf", "fps=30,format=yuv420p", "-c:v", "libx264", "-crf", "16", "-preset", "medium",
                        "-af", af, "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(out)],
                       capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError("trim failed: " + p.stderr.strip()[-300:])
    cw = [{**w, "start": round(max(0.0, w["start"] - s0), 3), "end": round(w["end"] - s0, 3)} for w in rw
          if _within(w, s0, e0)]
    if (read_json(d / "transcript.json") or {}).get("source") == "youtube captions":
        cw = consensus_fix(cw, passage)
    write_json(d / "captions_words.json", cw)
    m["cut"].update({"raw_start": round(s0, 3), "duration": round(dur, 3), "source_start": round(s0 - delta, 3),
                     "source_end": round(e0 - delta, 3)})
    write_json(d / "moment.json", m)
    log(f"cut {dur:.1f} s -> {out.relative_to(d)}", d)


def _headline_s(h: str) -> float:
    return round(min(float(cfg("headline_s")) + 1.2, max(float(cfg("headline_s")), len(h.split()) / 3.6)), 2)


def _nice_date(iso: str | None) -> str:
    if not iso:
        return ""
    dt = datetime.strptime(iso, "%Y-%m-%d")
    mon = dt.strftime("%b") + ("." if dt.month not in (5, 6, 7) else "")
    if dt.month == 9:
        mon = "Sept."
    return f"{mon} {dt.day}, {dt.year}"


def cover_frame(samples: list[list], scenes: list[list], fps: float, until: float, out_fps: int) -> int:
    """Frame for the cover image: the first moment under the headline where the speaker's face is on screen in
    a cropped scene (a title card or a chart is a poor cover); frame 0 when there is none."""
    for i, faces in enumerate(samples):
        t = i / fps
        if t > until - 0.5:
            break
        mode = next((m for a, b, m in scenes if a <= t < b), "crop")
        if faces and mode == "crop" and (i + 1 >= len(samples) or samples[i + 1]):
            return int(round(t * out_fps))
    return 0


def stage_frame(d: Path) -> None:
    c, info, m = read_json(d / "clip.json"), read_json(d / "source.json"), read_json(d / "moment.json")
    video = d / "public" / "clip.mp4"
    pr = ffprobe(video)
    aspect = pr["width"] / pr["height"]
    fps = 5.0
    samples, cuts = sample_faces(video, fps)
    samples = [[f] if f else [] for f in main_faces(samples, cuts)]  # only the speaker's face counts
    crop_w = min(1.0, (9 / 16) / aspect)
    with_face = sum(1 for x in samples if x) / max(1, len(samples))
    layout = (c.get("overrides") or {}).get("layout") or cfg("layout")
    dur = float(m["cut"]["duration"])
    if aspect <= 9 / 16 + 0.02:
        layout = "fill"
    if layout == "auto":
        scenes = scene_layouts(samples, cuts, fps, dur)
        layout = "crop" if any(s[2] == "crop" for s in scenes) else "contain"
    else:
        scenes = [[0.0, round(dur, 3), layout]]
    track = track_from_samples(samples, cuts, fps, crop_w) if layout == "crop" else [[0, 0.5]]
    hs = _headline_s(m["headline"])
    write_json(d / "track.json", {"layout": layout, "scenes": scenes, "faces_share": round(with_face, 3),
                                  "cuts": sorted(cuts), "track": track})
    words = read_json(d / "captions_words.json")
    terms = m.get("glossary") or []
    chunks = caption_chunks(fix_word_terms(words, terms), int(cfg("caption_max_chars")))
    for x in chunks:
        x["text"] = fix_terms(x["text"], terms)
    if not cfg("captions_during_headline"):
        chunks = after_headline(chunks, hs)
    chunks = [{**x, "end": round(min(x["end"], dur), 3)} for x in chunks if x["start"] < dur - 0.3]
    write_json(d / "captions.json", chunks)
    (d / "captions.srt").write_text(srt(chunks), encoding="utf-8")
    s = load_settings()
    fpsr = int(s.get("render.fps", 30))
    place = (m.get("place") or "").strip()
    when = _nice_date(info.get("upload_date"))
    channel = info.get("channel") or (c.get("overrides") or {}).get("channel") or ""
    tl = {
        "fps": fpsr, "width": int(s.get("render.width", 1080)), "height": int(s.get("render.height", 1920)),
        "duration": dur, "durationInFrames": max(1, int(round(dur * fpsr))),
        "coverFrame": cover_frame(samples, scenes, fps, hs, fpsr),
        "video": {"src": "clip.mp4", "width": pr["width"], "height": pr["height"]},
        "layout": layout, "scenes": scenes, "track": track,
        "headline": {"text": smart_quotes(m["headline"].strip()), "kicker": (m.get("kicker") or "").strip(), "end": hs,
                     "position": headline_position(samples, fps, hs, layout)},
        "tag": [x for x in [f"{channel} via YouTube" if c["kind"] == "url" and channel else channel,
                            " | ".join(x for x in [place, when] if x)] if x],
        "credit": f"Video: {channel}" if channel and cfg("credit_after_headline") else "",
        "captions": chunks,
    }
    write_json(d / "timeline.json", tl)
    log(f"frame: layout={layout} scenes={len(scenes)} ({sum(1 for x in scenes if x[2] == 'contain')} whole-frame) "
        f"faces={with_face:.0%} cuts={len(cuts)} headline={tl['headline']['position']} captions={len(chunks)}", d)


def _remotion(d: Path, args: list[str], out: Path, log_name: str, timeout_s: float = 900, attempts: int = 2) -> Path:
    """Run the Remotion CLI. A render can hang when headless Chrome loses its page (e.g. after the PC slept):
    it gets a time limit, the whole process tree is killed, and it is tried once more."""
    from .agent import kill_tree
    cli = REMOTION / "node_modules" / "@remotion" / "cli" / "remotion-cli.js"
    if not cli.exists():
        raise RuntimeError("Remotion is not installed: run `npm install` in remotion/")
    out.parent.mkdir(parents=True, exist_ok=True)
    lg = d / "logs" / log_name
    lg.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["node", str(cli), *args, f"--props={d / 'timeline.json'}", f"--public-dir={d / 'public'}",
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
    dur = float((read_json(d / "timeline.json") or {}).get("duration") or 60)
    out = _remotion(d, ["render", "src/clip.ts", "ClipReel", str(d / "render" / "reel.mp4"), f"--concurrency={conc}",
                        "--codec=h264", "--crf=18", "--audio-codec=aac", "--audio-bitrate=192k"],
                    d / "render" / "reel.mp4", "render.log", timeout_s=max(300.0, dur * 12))
    cover = int((read_json(d / "timeline.json") or {}).get("coverFrame") or 0)
    _remotion(d, ["still", "src/clip.ts", "ClipReel", str(d / "render" / "cover.jpg"), f"--frame={cover}",
                  "--image-format=jpeg", "--jpeg-quality=92"], d / "render" / "cover.jpg", "cover.log", timeout_s=300)
    log(f"rendered {out.relative_to(d)}", d)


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
        warnings.append(f"{pr['duration']:.0f} s: longer than {cfg('post_max_s')} s, Instagram's API may reject it "
                        "(social-autopost would cut it with instagram.trim_to)")
    p = subprocess.run(["ffmpeg", "-v", "info", "-i", str(reel), "-af", "ebur128", "-f", "null", "-"],
                       capture_output=True, text=True)
    lufs = re.findall(r"I:\s+(-?[\d.]+) LUFS", p.stderr)
    loud = float(lufs[-1]) if lufs else None
    if loud is None or loud < -24:
        issues.append(f"audio too quiet ({loud} LUFS)")
    if not tl["captions"]:
        warnings.append("no subtitles (no speech after the headline?)")
    warnings += content_warnings(read_json(d / "captions_words.json", []) or [], tl)
    if c["kind"] == "file":
        warnings.append("local file: check you may use this footage and credit it")
    elif not _official(info):
        warnings.append(f"channel '{info.get('channel')}' is not in config/clip_targets.yaml: check rights")
    n = max(1, min(18, int(pr["duration"] // 2)))
    step = max(0.5, pr["duration"] / n)
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(reel), "-vf",
                    f"fps=1/{step:.3f},scale=270:-2,tile=6x{math.ceil(n / 6)}", "-frames:v", "1",
                    str(d / "render" / "sheet.jpg")], capture_output=True)
    res = {"ok": not issues, "issues": issues, "warnings": warnings, "duration": round(pr["duration"], 2),
           "loudness_lufs": loud, "layout": tl["layout"], "captions": len(tl["captions"])}
    write_json(d / "qc.json", res)
    log(f"qc: {'ok' if res['ok'] else 'FAILED'} {issues or ''} {warnings or ''}", d)
    if issues:
        raise RuntimeError("qc failed: " + "; ".join(issues))


def content_warnings(words: list[dict], tl: dict) -> list[str]:
    """Checks for problems seen when watching reels: a clip that stops mid-sentence, one-word subtitles,
    long silent stretches, and a layout that keeps switching."""
    out = []
    spoken = [w for w in words if not NOISE.match(w["text"])]
    if spoken and not SENT_END.search(spoken[-1]["text"]):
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
    out = s.path("exports") / "clips" / d.name
    out.mkdir(parents=True, exist_ok=True)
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
        f"Rights: {'official channel listed in clip_targets.yaml' if _official(info) else 'NOT VERIFIED - check before posting'}\n",
        encoding="utf-8")
    log(f"exported {out}", d)
    if inbox:
        box = Path(os.environ.get("AUTOPOST_INBOX") or Path.home() / "SocialInbox")
        dest = (box / f"@{account.lstrip('@')}" if account else box) / d.name
        dest.mkdir(parents=True, exist_ok=True)
        shutil.copy2(out / "reel.mp4", dest / "video.mp4")
        shutil.copy2(out / "caption.txt", dest / "caption.txt")
        tl = read_json(d / "timeline.json") or {}
        if tl.get("coverFrame"):  # Instagram cover = the frame with the headline and the speaker
            ms = int(round(tl["coverFrame"] / tl.get("fps", 30) * 1000))
            (dest / "post.yaml").write_text(f"instagram:\n  thumb_offset: {ms}\n", encoding="utf-8")
        log(f"queued for posting: {dest}", d)
    return out


# ------------------------------------------------------------------ targets + discovery
def load_targets() -> list[dict]:
    p = Path(cfg("targets"))
    p = p if p.is_absolute() else ROOT / p
    return (yaml.safe_load(p.read_text(encoding="utf-8")) or {}).get("targets") or [] if p.exists() else []


def _chan_key(url: str) -> str:
    return re.sub(r"/(videos|featured|streams)?/?$", "", (url or "").lower()).rstrip("/")


def _official(info: dict) -> bool:
    ch = (info.get("channel") or "").lower()
    curls = {_chan_key(info.get("channel_url") or "")}
    for t in load_targets():
        for u in t.get("channels") or []:
            handle = _chan_key(u).rsplit("/", 1)[-1].lstrip("@")
            if _chan_key(u) in curls or (ch and handle and ch.replace(" ", "") == handle.lower()):
                return True
        if ch and ch in [x.lower() for x in t.get("channel_names") or []]:
            return True
    return False


SCAN_STATS: dict[str, int] = {}


def scan(days: int | None = None, per: int | None = None, min_len: float | None = None) -> list[dict]:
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

    def skip(why: str) -> None:
        skipped[v["id"]] = why
    for t in load_targets():
        for ch in t.get("channels") or []:
            if ch not in listed:
                try:
                    listed[ch] = ytdl("latest", ch, per)["videos"]
                except Exception as e:  # noqa: BLE001
                    print(f"  {ch}: {e}", file=sys.stderr)
                    listed[ch] = []
            for v in listed[ch]:
                if v["id"] in found:
                    continue
                if v["id"] in seen:
                    skip("already made")
                    continue
                if not lo <= float(v.get("duration") or 0) <= hi:
                    skip(f"shorter than {lo:.0f} s or longer than {hi:.0f} s")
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
                    continue
                if not (info.get("has_en_subs") or info.get("has_en_auto")) and info.get("duration", 0) > 3600:
                    skip("no captions and over an hour")
                    continue
                age = max(1, (date.today() - date.fromisoformat(up)).days + 1)
                found[v["id"]] = {"target": t["name"], "url": info["url"], "title": info.get("title"),
                                  "channel": info.get("channel"), "uploaded": up, "duration": info.get("duration"),
                                  "views": info.get("view_count") or 0,
                                  "score": round((info.get("view_count") or 0) / age)}
    for vid, why in skipped.items():
        if vid not in found:
            SCAN_STATS[why] = SCAN_STATS.get(why, 0) + 1
    return sorted(found.values(), key=lambda x: -x["score"])


# ------------------------------------------------------------------ driver
def process(d: Path, start: str = "transcript", only: str | None = None, inbox: bool = False,
            account: str | None = None) -> Path | None:
    fns = {"transcript": stage_transcript, "moment": stage_moment, "cut": stage_cut, "frame": stage_frame,
           "render": stage_render, "qc": stage_qc}
    order = STAGES[STAGES.index(start):] if not only else [only]
    c = read_json(d / "clip.json")
    out = None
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
            c["status"] = f"failed at {st}: {str(e)[:300]}"
            write_json(d / "clip.json", c)
            raise
        c["status"] = f"done {st}"
        write_json(d / "clip.json", c)
    c["status"] = "done" if order[-1] == "export" else c["status"]
    write_json(d / "clip.json", c)
    return out


def cmd_make(a):
    ov = {"start": a.start, "end": a.end, "headline": a.headline, "kicker": a.kicker, "layout": a.layout,
          "place": a.place, "channel": a.channel}
    d = new_clip(a.input, a.target, ov, a.name)
    log(f"clip folder: {d}", d)
    out = process(d, inbox=a.inbox, account=a.account)
    print(f"\nreel ready: {out / 'reel.mp4'}")


def cmd_redo(a):
    d = Path(a.folder)
    d = d if d.exists() else clips_dir() / a.folder
    c = read_json(d / "clip.json")
    if a.layout or a.headline:
        ov = c.setdefault("overrides", {})
        if a.layout:
            ov["layout"] = a.layout
        write_json(d / "clip.json", c)
        if a.headline:
            m = read_json(d / "moment.json")
            m["headline"] = a.headline
            write_json(d / "moment.json", m)
    out = process(d, start=a.start, inbox=a.inbox, account=a.account)
    print(f"\nreel ready: {out / 'reel.mp4'}")


def _why_none() -> str:
    return "no new videos on the target channels" + (
        " (skipped: " + ", ".join(f"{n} {why}" for why, n in SCAN_STATS.items()) + ")" if SCAN_STATS else "")


def cmd_scan(a):
    rows = scan(a.days, a.per, a.min_len)
    if not rows:
        print(_why_none())
    for i, r in enumerate(rows, 1):
        print(f"{i:>2}. [{r['target']}] {r['title']}  ({r['channel']}, {r['uploaded']}, {_fmt_len(r['duration'])}, "
              f"{r['views']:,} views)\n    {r['url']}")


def cmd_auto(a):
    rows = scan(a.days, a.per, a.min_len)[: a.n]
    if not rows:
        print(_why_none())
    made, failed = [], []
    for r in rows:
        try:
            d = new_clip(r["url"], r["target"], {})
            log(f"clip folder: {d}", d)
            made.append(process(d, inbox=a.inbox, account=a.account))
        except Exception as e:  # noqa: BLE001
            failed.append((r["url"], str(e)[:200]))
            print(f"FAILED {r['url']}: {e}", file=sys.stderr)
    print(f"\n{len(made)} reel(s) ready" + "".join(f"\n  {x}" for x in made if x)
          + "".join(f"\nfailed: {u} ({e})" for u, e in failed))


def add_cli(sp) -> None:
    p = sp.add_parser("clip", help="clip reels: a real video moment with a headline and subtitles")
    cs = p.add_subparsers(dest="clip_cmd", required=True)
    m = cs.add_parser("make", help="make a clip reel from a YouTube URL or a local video file")
    m.add_argument("input")
    m.add_argument("--target", help="person or company the reel is about (helps the editor and the subtitles)")
    m.add_argument("--start", type=float, help="source seconds (skip the editor's choice; use with --end)")
    m.add_argument("--end", type=float)
    m.add_argument("--headline", help="headline to use (with --start/--end the editor agent is skipped)")
    m.add_argument("--kicker")
    m.add_argument("--place")
    m.add_argument("--channel", help="credit for a local file")
    m.add_argument("--layout", choices=["auto", "crop", "contain"])
    m.add_argument("--name", help="clip folder name")
    m.add_argument("--inbox", action="store_true", help="also drop video.mp4 + caption.txt into SocialInbox")
    m.add_argument("--account", help="SocialInbox @account sub-folder")
    m.set_defaults(fn=cmd_make)
    r = cs.add_parser("redo", help="re-run a clip from a stage")
    r.add_argument("folder")
    r.add_argument("--from", dest="start", choices=STAGES[1:], default="frame")
    r.add_argument("--layout", choices=["auto", "crop", "contain"])
    r.add_argument("--headline")
    r.add_argument("--inbox", action="store_true")
    r.add_argument("--account")
    r.set_defaults(fn=cmd_redo)
    s = cs.add_parser("scan", help="list new videos on the target channels (config/clip_targets.yaml)")
    s.add_argument("--days", type=int)
    s.add_argument("--per", type=int, help="newest videos to look at per channel")
    s.add_argument("--min-len", type=float, help="shortest source video in seconds (default clips.scan_min_source_s)")
    s.set_defaults(fn=cmd_scan)
    au = cs.add_parser("auto", help="make reels from the best new videos found by scan")
    au.add_argument("--n", type=int, default=2)
    au.add_argument("--days", type=int)
    au.add_argument("--per", type=int)
    au.add_argument("--min-len", type=float)
    au.add_argument("--inbox", action="store_true")
    au.add_argument("--account")
    au.set_defaults(fn=cmd_auto)
