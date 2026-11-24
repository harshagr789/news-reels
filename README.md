# news-reels

Give it an **area** ("India technology", "US politics", "cricket"). It picks the 3 strongest stories,
researches each one from several outlets, collects photos and official video, writes a 20-30 second
script, voices it, and renders an animated 1080x1920 reel with word-by-word captions, ready for
Instagram Reels / YouTube Shorts.

```powershell
python -m newsreels run "India technology"            # 3 reels
python -m newsreels run "ISRO" --stories 1 --since 1d  # 1 reel, last 24 h
```

The thinking is done by **GitHub Copilot CLI** agents (`copilot -p`), each allowed to run only its
stage's tools. Everything else is plain Python, so each step can be tuned or replaced on its own.

## Pipeline

```
area ──► 1a SCOUT ──► stories.json (3 picks + reserves)
              │
              ├─► story 1 ─┐
              ├─► story 2 ─┼─ in parallel, each:
              └─► story 3 ─┘
                   1b RESEARCH  agent: search -> fetch -> replace failed sources -> dossier.json
                   2  MEDIA     agent: news-media-agent (photos + official clips) + supervisor follow-ups
                   3  SCRIPT    agent: plan (angle, stake, 3 scored hooks) -> script.json, checked against
                                the dossier; editor agent fact-checks every claim and scores it (2 rounds)
                   4a VOICE     Sarvam Bulbul per segment (+ Vosk word timing) or edge-tts, -14 LUFS
                   4b VIDEO     agent: plans the picture on the voiced words -> video.json (shots cut
                                on spoken words, headlines that add to the voice; text cards opt-in)
                   4c TIMELINE  timeline.json: segments, media, onscreen text, caption chunks
                   4d RENDER    Remotion template (ffmpeg fallback) -> render/reel.mp4
                   4e QC        duration, resolution, black frames, loudness, contact sheet, reviewer agent
```

If a story fails at any stage (too few sources, invalid script after retries...), the worker drops
it and takes the next reserve story, so a run still ends with the number of reels you asked for.

| Stage | Agent? | Tools it may run | Output (in the story folder) | Quality gate |
|---|---|---|---|---|
| scout | yes | `nr search`, `nr check-stories` | `_scout/stories.json` (run folder) | seed URLs must come from a real search, 2+ outlets per story |
| research | yes | `nr search/fetch/sources/read/check-dossier` | `dossier.json`, `research/` | 3+ full articles from 3+ outlets; numbers must appear in cited articles; fact status recomputed (2+ outlets = confirmed) |
| media | yes | `nm ...` (news-media-agent tools) | `media/`, `media_index.json` | supervisor: 4+ kept photos/clips and `finish` called, else up to 2 follow-ups naming the uncovered shots (asks for official clips when material is thin) |
| script | yes, plus the editor | `nr dossier/media/check-script` | `script.json`, `edit.json` | `nr dossier` adds a `brief`: theme (the run's area wins when the scout's label belongs to another voice group), scout angle, freshness, sensitivity, the ending to use (rotates per theme: question, prediction, next date, twist; sensitive stories always end on the next step) and recent hooks and endings. Gates: a `plan` (angle, viewer stake, 3 scored hooks), 48-70 words, no time words ("just", "hours later") without a fact or fresh sources, no loaded adjectives (`script.banned_words`), no initials outside `script.allowed_initials` or the pronunciations, no "3-1" or "252/8" in the narration, no headline-style hook ("X just ..."), no hook or ending that starts like a recent reel, no "Should ...?" or "YOUR TAKE?", plus the number, attribution and media rules. Then the narration is synthesized and measured (19-24 s). Then the `reel-editor` agent marks every claim SUPPORTED, OVERCLAIM, UNSUPPORTED or UNATTRIBUTED and scores 8 rubric items; anything below 4 goes back to the writer with line edits (`script.editor_rounds`) |
| voice | no | | `audio/voiceover.wav`, `audio/words.json` | |
| video | yes (`reel-director`) | `nr narration/media/dossier/check-video` | `video.json` | the narration is fixed; the director picks what is on screen: every later shot cuts on a spoken `anchor` word, a long segment uses 2+ media, the hook opens on a clip or photo, the headline must add to the voice (number, date, who-is-who) and fails if it repeats the narration, on-screen numbers must match dossier facts. Animated text cards (list, timeline, price, explain) only when the story has `"cards": true` (`python -m newsreels cards <story>`; default `video.cards: false`). If the director fails after `video.max_attempts`, the reel uses the script's own plan (`video.rejected.json` keeps the attempt) |
| timeline | no | | `timeline.json` | |
| render | no | | `render/reel.mp4` (or `reel.ffmpeg.mp4`) | |
| qc | reviewer | file view + write `render/review.json` | `render/*.qc.json`, `cover.jpg`, `captions.srt`, contact sheet | 15-28 s, 1080x1920, audio, < 0.5 s black, loudness ±3 LU, no shot over 4 s, hook not a screenshot; warnings for faces under text and possibly mispronounced words; the reviewer sees 1 frame per second plus the heard transcript; if the reviewer agent fails the reel, its notes go back to the scriptwriter once (`render.max_revisions`) and the earlier reel is kept as `reel.revN.mp4` |

Each stage stores a fingerprint of its inputs in `state.json`; re-running skips stages whose inputs
did not change. Re-run one stage after a tweak:

```powershell
python -m newsreels story runs\<run>\stories\01_<slug> --only script     # rewrite the script
python -m newsreels story runs\<run>\stories\01_<slug> --from voice      # re-voice and re-render
python -m newsreels story runs\<run>\stories\01_<slug> --from video      # re-plan the picture only
python -m newsreels cards runs\<run>\stories\01_<slug> [--off]          # add/remove animated text cards
python -m newsreels render runs\<run>\stories\01_<slug> --engine both    # Remotion vs ffmpeg
python -m newsreels resume runs\<run>                                    # continue an interrupted run
python -m newsreels status runs\<run>                                    # writes and prints report.md
```

## Run folder

```
runs/2026-11-17_1945_india-technology/
  run.json  report.md  pipeline.log
  _scout/   candidates.txt  feeds.json  stories.json
  _search/  seen.jsonl              every URL any search/fetch returned (agents can't invent URLs)
  stories/01_<slug>/
    story.json  state.json  dossier.json  media_index.json  script.json  video.json  timeline.json
    research/   articles/*.json (news-pipeline schema)  sources.md  links_*.txt
    media/      <date>_<slug>/ images/ clips/ clips_9x16/ manifest.json credits.txt  (news-media-agent)
    audio/      voiceover.wav  words.json
    render/     reel.mp4  cover.jpg  captions.srt  reel.contact.jpg  reel.qc.json  review.json
    logs/       research.log  media.log  script.log  review.log  render-remotion.log
```

Every reel that passes QC is also copied, ready to post, to
`exports/<theme>/<date>_<story>/` (`reel.mp4`, `cover.jpg`, `caption.txt`, `credits.txt`, `captions.srt`,
`qc.json`). A reel voiced by the fallback engine (for example, Sarvam out of credits) goes to
`exports/_needs_revoice/<theme>/...` instead. Re-run its voice stage once credits are back
(`python -m newsreels story <story dir> --from voice --no-review`) and it moves into the ready folder.
Re-export a run with `python -m newsreels export runs/<run>`.

## Setup (Windows, once)

```powershell
cd C:\Repos\news-reels
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt -r ..\news-pipeline\requirements.txt
.\.venv\Scripts\python.exe -m playwright install chromium chromium-headless-shell   # browser fallback for blocked pages
cd remotion; npm install; cd ..
.\.venv\Scripts\python.exe -m newsreels doctor
```

Also needed: Copilot CLI signed in (`copilot`), FFmpeg on PATH, and
[news-media-agent](../news-media-agent) set up (its own `python` with its requirements). Paths are in
`config/settings.yaml`.

## Reused projects

- **news-pipeline** is imported as a library: feed discovery (`discover`) and the article extractor
  with its headless-browser fallback (`fetch_links`). Its article JSON schema is kept as is.
- **news-media-agent** is driven unchanged through its `tools.py` (as the `nm` command) by a Copilot
  CLI agent that follows its `news-media` skill, with a brief built from the dossier instead of a single
  URL. Each story gets its own `NEWSMEDIA_OUT` and browser profile, so stories run in parallel.

## Search engines

`nr search` combines **Bing News** (through news-media-agent's browser tool), **GDELT** (free API over
thousands of outlets; it rate-limits shared IPs, so the pipeline cools down for 3 minutes after a 429),
and the **news-pipeline feeds**. Choose engines in `search.engines`.

## Rendering

`timeline.json` (built by `newsreels/timeline.py`) describes every shot; renderers only draw it.

- **Pace:** every segment is split into shots of at most `render.max_shot_s` (3.2 s), cut at caption
  boundaries. A segment's media list (1-3 items from the scriptwriter) is spread over its shots; repeated
  shots of one item get different framing: a slow push-in, a punch-in on the subject, a pan, or a later
  part of the clip. Hard cuts land with a small punch; segment changes cross-fade.
- **Framing:** photos fill the 9:16 frame, cropped around faces (OpenCV) or the most detailed area, instead of
  a band on a blurred backdrop. Screenshots, charts and panoramas (`graphic`) are shown whole on a blurred
  backdrop and may not open a reel. Faces likely to sit under the headline/captions are listed in the
  timeline `warnings` and the QC file.
- **Hook:** the hook headline is on screen from the very first frame. "JUST IN" appears only when the
  newest source is under `render.fresh_hours` (6) old.
- **Data cards:** a segment can carry a `stat` (value, label, up/down): an animated count-up card.
- **Theme styling:** `brand.themes` sets the accent colour and top-bar label per theme
  (MARKETS, TECH, AI, SPORTS, POLITICS).
- **Text style:** `render.style: plain` (default) uses calm sentence-case headlines with a thin accent line,
  one readable phrase per caption in a soft box, a small "NewsBuddy · Markets" label and simple stat
  cards. ALL-CAPS on-screen text from the script is converted to sentence case, keeping names and acronyms
  as the narration writes them. `bold` is the earlier look (uppercase Anton headline boxes, word-by-word
  highlighted captions).
- **Credits:** not shown on screen (`render.credits: false`); `render/credits.txt` lists them for the post
  caption where a licence asks for attribution.
- **Closing card:** after the narration, the frame dims and a brand/follow card plays (`render.tail_s`),
  so it never covers a face mid-story.
- **Cover:** `render/cover.jpg` is a separate Remotion still with the hook text inside the middle 3:4
  (what Instagram's profile grid shows).
- **Sound:** a music bed under the voice, ducked while words are spoken, and a soft pop when a stat card
  lands (whooshes on cuts are off by default: `audio.sfx_on_cuts`). Licensed tracks in `assets/music/<theme>/`
  (or `assets/music/default/`) are used first; otherwise a bed is synthesised per mood (no licensing
  questions; replace with real tracks for a more polished sound). See `audio.*` in settings.

Engines:
- **Remotion** (`remotion/src/NewsReel.tsx`, `Cover.tsx`). Preview with `cd remotion; npx remotion studio`.
  Remotion is free for individuals and companies with up to 3 employees; larger companies need a
  [company license](https://www.remotion.dev/license).
- **ffmpeg** fallback (`render.py`): the same timeline with zoompan motion, ASS text, sidechain-ducked
  music and SFX. Simpler, but needs only FFmpeg. `--engine both` renders both for comparison.

## Voice

`voice.provider` picks the narrator; if it fails (no key, no credits, outage) the pipeline falls back to
`voice.fallback` and records why in the voice stage result and `audio/words.json`.

- **sarvam** (default): Sarvam AI **Bulbul** (`bulbul:v4-flash`, ₹1 per 1,000 characters, about ₹0.5 per
  reel; Indian-English voices). Each script segment is one request, cached in `audio/cache/`, so the
  script's length check and the voice stage pay once and scene cuts land exactly between segments.
  Sarvam's API returns no word timings, so words are timed inside each segment by **faster-whisper**
  (`small.en`, CPU, ~1.6 s per segment; much better than Vosk on Indian English and acronyms), with the
  offline Vosk model as fallback. Sarvam's own speech-to-text (`saarika:v2.5`, `voice.check_stt: sarvam`,
  cached as `*.stt.txt`) then listens to each segment: script words it did not hear are listed as "possibly
  mispronounced" in QC. Whisper `small.en` alone misheard correct Indian names ("Kejriwal" failed 8 of 8
  takes on Whisper, 2 of 2 on Sarvam), so it only times words now.
  **Pronunciations:** before the voice engine sees the text, `speakable()` rewrites codes it misreads
  (scores like 3-1 -> "three-one", dashes -> commas), then `config/pronunciations.yaml` respells words
  (ICRA -> Ikra, Axar -> Uk-shar ...); captions keep the script's spelling. **Name fixer:** when Whisper
  mishears a capitalised name, the voice stage tries a few respellings (Ak-shar, Akshar ...), keeps the one
  heard best, re-voices once and saves it to `config/pronunciations.learned.yaml` (manual entries win;
  only names the voice gets wrong on their own are changed; turn off with `voice.auto_fix_names: false`).
  Audio generated with consumed credits, including the free ₹100, comes with Sarvam's commercial
  production licence.
  Set the key once (never commit it): `setx SARVAM_API_KEY "<key>"`.
  **Voice per theme:** the scout labels each story `ai`, `finance`, `tech`, `sports`, `politics` or
  `other` (keywords decide if the label is missing), and `voice.sarvam.themes` maps the theme to a
  speaker and pace (temperature 0.35 for steadier reads): Shubh (narration) at 1.3 for AI, finance and
  tech; Sunny (social) at 1.15 for sports (fewest misheard words, 5%, of 6 voices tested on news lines with
  names and scores); Anand (news) at 1.1 for politics.
  Audition voices: `python -m newsreels voices` writes samples to `runs/_voices/`; v4-flash persona ids
  look like `shubh_en_narration`, `simran_en_narration`, `ritu_en_reels`.
- **edge**: Microsoft Edge neural voices through `edge-tts` (free, online), with engine word timings.
- **sapi**: offline Windows voice with estimated timings (last resort).

The final mix is normalised to -14 LUFS.

## Rights

Photos/clips with rights `official` and `cc` are usable with credit (credits are burned in and listed in
`media/.../credits.txt`); anything else is listed under `rights_to_review` in the QC file. Articles are
copyrighted; they are used as research input only and `runs/` is git-ignored.

## Tuning points

| Want to change | Where |
|---|---|
| how stories are picked | `.github/skills/news-scout/SKILL.md` |
| research depth, source rules | `.github/skills/news-researcher/SKILL.md`, `research.*` in settings |
| media choices | news-media-agent's skill + `MEDIA_PROMPT` in `newsreels/media.py`, `media.*` |
| script style, length | `.github/skills/reel-scriptwriter/SKILL.md`, `script.*` |
| voice | `voice.*` |
| look of the reel | `remotion/src/NewsReel.tsx`, `brand.*` |
| clip reels: moment choice, headline style | `.github/skills/clip-editor/SKILL.md`, `clips.*`, `config/clip_targets.yaml` |
| clip reels: look | `remotion/src/ClipReel.tsx` |
| parallelism | `concurrency.*` |

Possible next optimisations: draft the script while media is being collected (only shot binding needs
the media), cache searches across stories, background music with ducking, publish via social-autopost.

## Clip reels (a real video moment + headline + subtitles)

A second reel format, modelled on news outlets' Instagram reels (e.g. The Washington Post): a real moment
from a video of a famous person or company, with its **original sound** (no voiceover, no music). A large
serif headline and a source/date tag sit on the footage for the first ~3.5 s, then only sentence subtitles
remain. Code: `newsreels/clips.py`; template: `remotion/src/ClipReel.tsx` (own entry `src/clip.ts`).

```powershell
# one video: the clip-editor agent picks the best 12-36 s moment (Instagram's API takes reels up to ~40 s) and writes the headline + post caption
.\.venv\Scripts\python.exe -m newsreels clip make "https://www.youtube.com/watch?v=..." --target "Jensen Huang"
# your own range and headline (no agent); also works with a local video file (--channel for the credit)
.\.venv\Scripts\python.exe -m newsreels clip make <url|file> --start 812 --end 851 --headline "..." --kicker KEYNOTE
# newest videos on the official channels in config/clip_targets.yaml, then make reels from the best ones
.\.venv\Scripts\python.exe -m newsreels clip scan --days 3
.\.venv\Scripts\python.exe -m newsreels clip auto --n 2 [--inbox] [--account politics]
# re-run a clip from a stage (e.g. another layout or headline)
.\.venv\Scripts\python.exe -m newsreels clip redo <clip folder> --from frame --layout contain
```

Stages (folder `runs/clips/<date>_<slug>/`):

1. **transcript**: YouTube's own captions (word times, `>>` speaker turns) via news-media-agent's yt-dlp
   setup (`newsreels/ytdl_helper.py`, run with `paths.media_python`); when there are none or YouTube
   rate-limits them (HTTP 429), a fast whisper pass over the audio (~10x real time on CPU).
2. **moment**: the `clip-editor` agent (`.github/skills/clip-editor/SKILL.md`) reads `transcript.txt` and writes
   `moment.json` (start/end, headline, kicker, quote, caption, hashtags). The program checks it: length,
   quotes in the headline must be word for word in the passage, no hype words; the edges are moved to sentence
   boundaries automatically; other problems go back to the agent (`clips.fix_rounds`).
3. **cut**: downloads only the passage (+6 s margin; retried, then whole-video download if YouTube throttles),
   transcribes it with whisper, lines it up with the transcript at both ends and widens it to the sentence
   edges whisper hears (no clipped words, no stray next sentence, never past 40 s), trims it exactly and
   normalises the loudness to -14 LUFS (`public/clip.mp4`). Subtitle words take YouTube's spelling where
   whisper misheard one word; names from the title and from the editor's headline/caption are respelled
   (`AlphaGenome`, `OpenAI`, `Anthropic`).
4. **frame**: faces every 0.2 s; per camera shot the speaker is the face group with the most area nearby in
   time (false detections on hands or plants lose) → a steady 9:16 crop that keeps the face inside and jumps
   only on cuts. Shots without the speaker (charts, slides, wide shots, B-roll) show the whole frame over a
   blurred copy with subtitles under it; layouts never flip faster than every 2 s. The headline goes where
   the face is not. Sentence subtitles (≤2 lines) start when the headline goes.
5. **render** (Remotion, 1080x1920 30 fps) + cover (the first frame under the headline with the speaker on
   screen), **qc** (size, duration ≤ 40 s for Instagram, audio, loudness, rights, mid-sentence ending,
   one-word subtitles, silent stretches, layout switching) with a contact sheet `render/sheet.jpg`,
   **export** to `exports/clips/<folder>/` (`reel.mp4`, `cover.jpg`, `caption.txt`, `credits.txt`,
   `captions.srt`). `--inbox` also drops `video.mp4` + `caption.txt` + `post.yaml` (Instagram cover frame)
   into SocialInbox for social-autopost.

Settings: optional `clips:` block in `config/settings.yaml` (defaults in `clips.DEFAULTS`: `min_s`, `max_s`,
`headline_s`, `layout`, `captions_during_headline`, `credit_after_headline`, `scan_*`, ...).
**Rights**: only channels listed in `config/clip_targets.yaml` count as official; anything else (and every
local file) gets a QC warning and `Rights: NOT VERIFIED` in `credits.txt`. Check before posting.

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```
