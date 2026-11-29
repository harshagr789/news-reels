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
                   2  MEDIA     agent: news-media-agent + `nr` footage tools (news/organiser video, X, wire photos), supervisor, checker
                   3  SCRIPT    agent: plan (angle, stake, 3 scored hooks) -> script.json, checked against
                                the dossier; editor agent fact-checks every claim and scores it (2 rounds)
                   4a VOICE     agent: directs the read (tone, stress, pauses, IPA names) -> audio/delivery.json;
                                Sarvam Bulbul per segment (+ Vosk word timing) or edge-tts, -14 LUFS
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
| media | yes | `nm ...` (news-media-agent tools), `nr yt-search/yt-channels/video-info/storyboard/clip/page-media/add-photo`; checker: `nr media-sheets/media-label` | `media/`, `media/extra/`, `media/check.json`, `media_index.json` | supervisor: enough different material that no picture repeats - `media.target_units` shot units (photo = 1, clip = 1 per `media.unit_s` s; default 18) incl. 3 clips (`media.min_clips`; markets 1), a shot of each of the first two people, `finish` called; else up to 4 follow-ups (stops when a round adds nothing; never loops). Items another reel of the run already shows are flagged `run_reuse` and do not count. At most `concurrency.media_machine` media agents run at once on the machine. Then the `media-checker` agent labels every item (relevance, category, problems); wrong/other-event/stale/studio/AI-made items and duplicate pool feeds are blocked (ids stay), plus one more follow-up if that left gaps |
| script | yes, plus the editor | `nr dossier/media/check-script` | `script.json`, `edit.json` | `nr dossier` adds a `brief`: theme (the run's area wins when the scout's label belongs to another voice group), scout angle, freshness, sensitivity, the ending to use (rotates per theme: question, prediction, next date, twist; sensitive stories always end on the next step) and recent hooks and endings. Gates: a `plan` (angle, viewer stake, 3 scored hooks), 48-70 words, no time words ("just", "hours later") without a fact or fresh sources, no loaded adjectives (`script.banned_words`), no initials outside `script.allowed_initials` or the pronunciations, no "3-1" or "252/8" in the narration, no headline-style hook ("X just ..."), no hook or ending that starts like a recent reel, no "Should ...?" or "YOUR TAKE?", plus the number, attribution and media rules. Then the narration is synthesized and measured (19-24 s). Then the `reel-editor` agent marks every claim SUPPORTED, OVERCLAIM, UNSUPPORTED or UNATTRIBUTED and scores 8 rubric items; anything below 4 goes back to the writer with line edits (`script.editor_rounds`) |
| voice | yes, first (`voice-director`) | `nr check-delivery` | `audio/delivery.json`, `audio/voiceover.wav`, `audio/words.json` | before voicing, the director turns the approved script into a performance: one tone (`serious`/`upbeat`/`urgent`/`warm`/`neutral`), at most one CAPS word per segment (3 per reel), commas, an em dash before a payoff, one "..." per reel, and IPA for hard names. `validate.delivery_problems` requires exactly the script's words in order; one correction round, then the voice reads the plain script (never blocks; `voice.director.enabled`, `voice.director.timeout_min`). A stored delivery is reused while the script (`script_hash`) and the skill are unchanged |
| video | yes (`reel-director`) | `nr narration/media/dossier/check-video` | `video.json` | the narration is fixed; the director picks what is on screen: every later shot cuts on a spoken `anchor` word, a long segment uses 2+ media, the hook opens on a clip or photo, the headline must add to the voice (number, date, who-is-who) and fails if it repeats the narration, on-screen numbers must match dossier facts. Picture gates (`newsreels/gates.py`, thresholds in `gates:`; the same checks run on the script's media lists, where the opening, cards, people, clip and accuracy rules block): open on a person, action or the event (not a card, logo, building, chart, dark frame or generic b-roll) when such an item exists; 5+ different items when 6+ are usable; no item over 30% of the reel; buildings/logos at most 30%; a clip when an `exact`/`related` one exists; a named person shown when an item of them exists; no plain card in the hook or a beat; no generic b-roll or pre-event `exact` footage under the hook; each stretch of non-official footage under 6 s, one outlet under half the reel when others have footage; a hook headline that is more than a date. Each is an error only when the index has a better item (the message names it). Animated text cards (list, timeline, price, explain) only when the story has `"cards": true` (`python -m newsreels cards <story>`; default `video.cards: false`). If the director fails after `video.max_attempts`, the reel uses the script's own plan (`video.rejected.json` keeps the attempt) |
| timeline | no | | `timeline.json` | |
| render | no | | `render/reel.mp4` (or `reel.ffmpeg.mp4`) | |
| qc | reviewer | file view + write `render/review.json` | `render/*.qc.json`, `cover.jpg`, `captions.srt`, contact sheet | 15-28 s, 1080x1920, audio, < 0.5 s black, loudness ±3 LU, audio warnings (`audio.qc`: loudness off the master target by > 1 LU, true peak > -0.5 dBTP, music less than 12 dB under the voice during speech, voice-over speech with no caption words for > 1.5 s; metrics under `audio`), no shot over 4 s, hook not a screenshot, plus the picture gates on the built timeline: only clear defects fail (a blocked item on screen, a broken shot, `exact` footage uploaded before the event under the hook, a source enlarged over 4x); everything else is a `picture:` warning (variety, opening, faces cut by the crop, clip subject lost, enlargement over 2.7x, low-resolution sources on screen, boxed share, dark footage, one outlet's share), with metrics under `picture`; `rights_to_review` lists every non-official item as "credit [origin, kind start-end] source link" (`rights_items` has the fields); the cover still shows the strongest shot (the opening shot unless another is clearly stronger), framed as in the reel; warnings for faces under text and possibly mispronounced words; other outlets' logos and an in-range length never fail the review (`qc.screen_review` drops such notes); the reviewer sees 1 frame per second plus the heard transcript; if the reviewer agent fails the reel, its notes go back to the scriptwriter once (`render.max_revisions`) and the earlier reel is kept as `reel.revN.mp4` |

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

Measure visual changes on past reels without re-rendering (`--rebuild` rebuilds the media index and timeline
with the current code in `runs\_bench\work`; the runs are not changed):

```powershell
python -m newsreels bench (Get-ChildItem runs -Directory -Filter '2026-*').FullName --rebuild --save after --compare before
```

It reports, per reel and on average: video share of runtime, reels with no video, distinct visuals, the most
used item's share, text-card share, whole-frame (`contain`) and split-screen (`stack`) share, back-to-back
repeats of one photo, faces cut by the crop (photos and clips; `faces_cut_p0` = the same faces under the old
static framing), the share of clip moments whose subject (a face or the moving thing) leaves the crop
(`subject_lost`, and `subject_lost_p0` for the old framing), reels enlarged past 2.5x, and weak openings (card
or screenshot). `--bench-dir` sets where `--save`/`--compare` results live (default `runs\_bench`).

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

## Media sources (Phase 2)

Video and photos may come from the subject's own pages/channels (`nm`) and, through this repo's `nr`
footage tools (`newsreels/footage.py`), from organiser/league and country-brand channels, news agencies
and channels, rights-holder sports highlights (key moments only), exec/journalist X posts, creators and
news-site/wire photos. The allow-list per beat (story theme -> beat) and the block-list (Prasar Bharati,
PIB, re-uploaders, AI-avatar channels, business-TV studio packages, Hindi packages) are in
`config/settings.yaml` `sources`; download limits and YouTube throttling in `footage`.

- `nr yt-search` (by upload date or inside a channel; each result dated against the dossier's `event_date`,
  STALE uploads flagged, blocked channels dropped), `nr yt-channels`, `nr video-info`,
  `nr storyboard` (a contact sheet from YouTube's storyboards, no download), `nr clip` (only the needed
  seconds, the best resolution up to `footage.max_height` = 2160p, re-encoded at the cut points with x264
  CRF `footage.crf` = 17 instead of ffmpeg's default 23), `nr page-media` (YouTube/X/mp4 embeds and credited
  photos on a page), `nr add-photo` (saves the biggest verified rendition of the photo), `nr upgrade-photos`.
- **Picture quality** (`newsreels/media_quality.py`, thresholds in `media.quality`): a 9:16 frame needs a
  landscape source 1920 px tall, so every item gets a tier: `poor` under 480 px on the short side, `low` under
  720 px or when filling the frame would enlarge it more than `render.max_upscale` (a 1200x675 social card,
  720p video), or a clip with a starved bitrate. Low items count half a shot unit (poor a quarter) towards
  `media.target_units`, so the supervisor asks the media agent for sharper material. **Different shots** are
  counted per camera scene (`media.clip_scenes` from the clip's cuts): a photo is one, a clip one per scene
  (two for a continuous scene of `media.long_scene_s` 10 s+), so a single 8 s shot is one shot however long -
  the target is `media.target_units` (15). The timeline lets a clip come back later only with a scene not shown
  yet; the director check warns when a one-scene clip is planned twice, and when the media is short it asks for
  a map, stat or text card (`video.cards: true`, at most `video.max_cards` 2) instead. Archive footage the
  checker calls `stale` stays usable as file footage (`media.stale_blocks: false`): never the hook, tagged
  "File footage" under event lines (`video.file_tags`). `nr commons "<person/place>"` searches Wikimedia
  Commons (free licences, full size, author + licence as the credit, a contact sheet to look at); every
  Wikimedia request uses a named User-Agent, `footage.wikimedia_interval_s` apart, and retries after HTTP 429.
  The media prompt overrides news-media-agent's hand-made-post budget (12 image searches, 8 video commands); `nr video-info` /
  `nr yt-search` flag LOW-RES videos; `nr clip` first refuses formats under 720p (or under the best the
  video has), so a YouTube client that only offers a 360p fallback makes yt-dlp try the next one, and keeps a
  low-res copy only as a last resort (`low_res` on the item). After the media agent, small photos are swapped
  for bigger renditions of the same picture (CDN size parameters, size tokens in paths, The Hindu's uncropped
  FREE_1200, Hindustan Times/Mint 1600x900, Wikimedia thumbnails, Next.js/Drupal originals ...), each accepted
  only when it matches the small one and carries real extra detail (CDNs that enlarge on request are refused);
  `media/upgrades.json` records them. Planners prefer sharper items, `nr media` marks `low_res` ones, and QC
  warns (`picture: low-resolution source on screen ...`, metric `low_res_s`) - never fails - when one is used.
- YouTube: one player request at a time per machine (lock + pause in `~/.newsreels`); on its bot check or
  HTTP 429 (or when a client offers no sharp enough format): back off, retry with the `tv_embedded` client,
  then with visitor cookies from a dedicated Edge profile (`footage.cookies: edge`). Deno (`~/.deno/bin`) is
  passed to yt-dlp as its JS runtime.
- Extras live in `media/extra/` (`extra.json`, ids `x01` ...) and are merged into `media_index.json` after
  news-media-agent's items. Every item carries `origin` (official|wire|news|creator|social|fan|web),
  `rights`, `credit`, `published`/`days_after_event`, `generic`, the checker's `check`
  (`relevance`: exact|related|generic|wrong, `category`: person|action|crowd|place|building|logo|product|
  screen|chart|document|other, `problems`, `text_matches`) and `blocked`/`blocked_why`/`duplicate_of`.
- No credits on screen: credits go to credits.txt and QC's `rights_to_review`; other outlets' logos in
  footage are acceptable and are never blurred or removed.

## Search engines

`nr search` combines **Bing News** (through news-media-agent's browser tool), **GDELT** (free API over
thousands of outlets; it rate-limits shared IPs, so the pipeline cools down for 3 minutes after a 429),
and the **news-pipeline feeds**. Choose engines in `search.engines`.

## Rendering

`timeline.json` (built by `newsreels/timeline.py`) describes every shot; renderers only draw it.

- **Pace:** every segment is split into shots of at most `render.max_shot_s` (3.2 s), cut at caption
  boundaries. A segment's media list (1-3 items from the scriptwriter) is spread over its shots; repeated
  shots of one item get different framing: a slow push-in, a punch-in on the subject, a pan, or a later
  part of the clip. Hard cuts land with a small punch; segment changes cross-fade (or slide/wipe when the
  director asks).
- **Framing** (`newsreels/reframe.py`, analysed once per item into `media/analysis.json`): faces come from
  OpenCV's YuNet detector. A photo is framed on its main face, or on every face of similar size when they fit
  one 9:16 crop together (never on the gap between two people); the camera move (push, punch-in, pan) is
  chosen so those faces stay fully inside from the first frame to the last. Two big faces too far apart
  become a split screen (`stack`, top/bottom panels; `render.stack: false` shows the whole frame instead);
  groups, screenshots, charts and panoramas (`graphic`) are shown whole, full width, on a blurred backdrop
  and may not open a reel. A product on a flat (white) background is not a graphic: its border is trimmed
  and it is shown large on that colour. Landscape clips get a moving crop: per camera shot it follows the
  speaker (mouth motion picks them in a two-shot), or - without faces - whatever moves against the camera's
  own motion and the most detail (burned-in timing towers and logos, which stand still, are ignored), held
  steady and jumping only at cuts. Letterbox bars and persistent tickers/caption bars are cropped off when
  the picture stays sharp enough (`render.max_upscale`); other outlets' logos are never blurred. A clip shot
  starts away from seconds the media checker flags (`avoid` ranges, or times its note names next to avoid /
  split-screen / presenter). Faces likely
  to sit under the headline are listed in the timeline `warnings` and the QC file, and so are captions that
  stay over a face (clean captions; classic: faces under the caption zone).
- **Hook:** the hook headline is on screen from the very first frame. "JUST IN" appears only when the
  newest source is under `render.fresh_hours` (6) old.
- **Data cards:** a segment can carry a `stat` (value, label, up/down): a card that pops in showing its final
  value (no count-up: a frame caught mid-count shows a number that is not in the story).
- **Maps** (`video.maps`, `newsreels/maps.py`, `remotion/src/MapShot.tsx`): the director can give a segment a
  `map` (places with an OpenStreetMap query each, a `line`/`arc` route, a short tag) and cut to it with a
  `{"media": "map"}` shot. The program geocodes the places (Nominatim, cached in `media/maps/geocode.json` and
  `runs/_cache/geocode.json`; `nr geocode "<query>"`), frames them between the headline and the subtitles,
  pops each in on its spoken word and draws the route; back-to-back map segments become one map whose camera
  moves. MapLibre with OpenFreeMap's dark style (no key), credited on screen, "Route approximate" when a route
  is drawn. Country borders are never drawn; state borders are hidden when the frame reaches J&K, Ladakh,
  Aksai Chin or Arunachal. Checks: a place must be spoken in the segment, never the opening shot, at most
  `video.map.max_share` (35%) of the reel, tag numbers match facts. If the tiles cannot load the map renders
  its markers and routes on a plain background rather than failing.
- **Lower thirds** (`video.labels`, Remotion Elements `name-lower-third` / `location-lower-third` in
  `remotion/src/*.element.tsx`): a shot can carry `"label": {"name", "role"}` or `{"place", "detail"}`; a
  person's name must appear in that item's description (once per reel), "File" is added for footage older
  than the event, and subtitles keep clear of the label band (y 1190-1335). Only with clean subtitles.
- **Headline highlight / transitions:** `"highlight"` underlines up to 3 words of a segment's headline
  (`@remotion/rough-notation`, 3 per reel); `"transition": "slide" | "wipe" | "cut"` replaces the default
  fade into a segment (`@remotion/transitions` TransitionSeries; 2 slides/wipes per reel).
- **Source text and dark items** (`@remotion/effects`): text burned into a clip that would compete with ours
  is blurred with `regionBlur` - the source's subtitles, still graphics over moving footage ("1,125 TRACK KM"),
  and name straps kept all clip long (`media_analysis.text_masks`, cached per clip; corner logos stay;
  `render.blur_source_text`). Charts and screenshots keep their text. Items whose bright parts (90th
  percentile luma) are under `render.lift_below` get an exposure/shadows lift (`colorCorrection`). Shots with
  effects use `@remotion/media`'s `<Video>`; renders run with `--gl=angle` (`render.gl`) for WebGL.
- **Theme styling:** `brand.themes` sets the accent colour and top-bar label per theme
  (MARKETS, TECH, AI, SPORTS, POLITICS).
- **Text style:** `render.style: plain` (default) uses calm sentence-case headlines with a thin accent line,
  one readable phrase per caption, a small "NewsBuddy · Markets" label and simple stat
  cards. ALL-CAPS on-screen text from the script is converted to sentence case, keeping names and acronyms
  as the narration writes them. `bold` is the earlier look (uppercase Anton headline boxes, word-by-word
  highlighted captions).
- **Captions:** `render.caption_style: clean` (default, any `render.style`): Libre Franklin 700, 52 px,
  white with a 9 px dark outline and a soft shadow, no box, centred in 940 px, each line fading in over 3
  frames. `newsreels/captions.py` places every line: its bottom edge at y=1540 (above Instagram's/Facebook's
  post caption and buttons); 40 px above the head when a face (YuNet, mapped through the shot's crop, zoom and
  camera move) would reach that low, if that stays below y=330 and clear of the headline, a stat card or a
  visual panel - else low anyway (warned in QC); 80 px under the picture on letterboxed (whole-frame) shots.
  A line gets a soft dark backing only when the picture behind it (measured on the source pixels as the reel
  shows them) is dark and cluttered, decided per camera shot. Stat cards that move down for faces sit above a
  two-line caption. The font file is bundled (`remotion/src/fonts`, OFL). `classic` keeps each style's own
  captions (plain: a soft box at y=1150; bold: word-by-word).
- **Credits:** not shown on screen (`render.credits: false`); `render/credits.txt` lists them for the post
  caption where a licence asks for attribution.
- **Closing card:** after the narration, the frame dims and a brand/follow card plays (`render.tail_s`),
  so it never covers a face mid-story.
- **Cover:** `render/cover.jpg` is a separate Remotion still with the hook text inside the middle 3:4
  (what Instagram's profile grid shows).
- **Sound:** a music bed under the voice, ducked while words are spoken, and a soft pop when a stat card
  lands (whooshes on cuts are off by default: `audio.sfx_on_cuts`). Licensed tracks in `assets/music/<theme>/`
  (or `assets/music/default/`) are used first; otherwise a bed is synthesised per mood (no licensing
  questions; replace with real tracks for a more polished sound). Every bed is staged at `audio.music_lufs`
  (-16) so `audio.music_volume`/`music_duck` (0.30/0.12) mean the same for any track: after the master the
  music sits about -27 LUFS in pauses and ~18 dB under the voice while it speaks. See `audio.*` in settings.

Engines:
- **Remotion** (`remotion/src/NewsReel.tsx`, `Cover.tsx`), pinned to one exact 4.0.x version for every
  `remotion`/`@remotion/*` package. Coding work on the template follows the Remotion agent skills in
  `.github/skills/remotion-*`. Preview with `cd remotion; npx remotion studio`.
  Remotion is free for individuals and companies with up to 3 employees; larger companies need a
  [company license](https://www.remotion.dev/license).
- **ffmpeg** fallback (`render.py`): the same timeline with zoompan motion, ASS text, music ducked on the
  same curve as Remotion (`render.music_gain`, from the timeline's speech spans) and SFX. Simpler, but needs
  only FFmpeg. `--engine both` renders both for comparison.

## Voice

`voice.provider` picks the narrator; if it fails (no key, no credits, outage) the pipeline falls back to
`voice.fallback` and records why in the voice stage result and `audio/words.json`.

- **elevenlabs** (current): `eleven_v4` with the Adarsh voice (~160 wpm), one take per reel through
  `/with-timestamps` (`setx ELEVENLABS_API_KEY "<key>"`). Takes are cached in `audio/cache/` by voice, model,
  settings, seed and exact text. Word timing comes from the engine's character alignment, mapped back to the
  script's words, snapped to the words Whisper hears within 0.7 s (v4's alignment runs late in places).
  The text sent is `speakable()` (287/6 -> "287 for 6", ₹500 crore -> "500 crore rupees", FY26, Q3, dates,
  "India A" -> "India-A"; the em dash stays) plus `config/pronunciations.elevenlabs.yaml` (aliases; IPA
  names sent inline as `/.../`, v4 only). When `audio/delivery.json` (the director's performance text) matches
  the script, its text and tone tag are used. A listening check (Whisper prompted with the script's names,
  silences in the audio) writes `qa` to `words.json` and makes one more take with another seed when a name is
  misheard, a mid-sentence pause is over 0.6 s or the read is under 135 wpm (`voice.qa`). The script length
  check does not pay for takes: it estimates the length from the text (`voice.elevenlabs.estimate`).
- **sarvam**: Sarvam AI **Bulbul** (`bulbul:v4-flash`, ₹1 per 1,000 characters, about ₹0.5 per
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

The voice-over is normalised to -14 LUFS, and every rendered reel (either engine) gets a final two-pass
EBU R128 master (`audio.master`: -14 LUFS, -1 dBTP, linear gain, video stream copied, AAC 192k 48 kHz;
`render/<reel>.master.json`). If the master fails the unmastered reel is kept and QC warns.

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
# one video: the clip-editor agent picks the strongest self-contained 20-85 s story and writes the headline + post caption;
# the clip-judge agent then reads it as a stranger would and sends weak picks back (or skips the video)
.\.venv\Scripts\python.exe -m newsreels clip make "https://www.youtube.com/watch?v=..." --target "Jensen Huang"
# several reels from one video: one transcript, one editor pass for N different, non-overlapping moments
.\.venv\Scripts\python.exe -m newsreels clip make "https://www.youtube.com/watch?v=..." --n 5 --name allin_ep
# your own range and headline (no agent); also works with a local video file (--channel for the credit)
.\.venv\Scripts\python.exe -m newsreels clip make <url|file> --start 812 --end 851 --headline "..." --kicker KEYNOTE
# newest videos on the official channels in config/clip_targets.yaml; auto hands them to the clip-picker agent,
# which keeps only videos with a story for a general audience and briefs the editor on each
# (scan stops reading a channel at its first upload older than --days; --no-picker ranks by views per day)
.\.venv\Scripts\python.exe -m newsreels clip scan --days 3
.\.venv\Scripts\python.exe -m newsreels clip auto --n 2 [--inbox] [--account tech]   # --account tech: AI/tech reels (YouTube on Harsh's channel)
# re-run a clip from a stage (e.g. another layout or headline; --from moment asks the editor and judge again;
# --cover pins the cover second through re-cuts; "hold" in clip.json overrides holds it for review on purpose)
.\.venv\Scripts\python.exe -m newsreels clip redo <clip folder> --from frame --layout contain
.\.venv\Scripts\python.exe -m newsreels clip redo <clip folder> --from cut --cover 5
# a re-upload (or a channel the rights policy blocks) is refused; a person who has the rights clears it
.\.venv\Scripts\python.exe -m newsreels clip make <url> --rights-ok
```

**Choosing what to clip** is done by three agents (Copilot CLI with `clips.agent_model`, default
`claude-opus-5.5`, at `clips.agent_effort` high), with instructions in `.github/skills/`:

- `clip-picker` (auto only): reads every candidate's title, description, chapters and momentum (views against
  the channel's median) and keeps only videos that pass two gates: the speaker is a household name or has a
  credential a stranger grasps in 6 words, and a topic touches everyday life, public stakes, science or a
  personal story. It ranks them, skips stories posted this week, and writes a brief per pick (credential,
  expected story, where to look). Each candidate also says how it will look: the best resolution on offer
  (`height`, 2160 for 4K), `aspect`, whether it is a Short, and `format` tags from a few of YouTube's storyboard
  preview frames (talking head, two-shot, wide shot, composite/slides, slides/graphics, B-roll, burned-in
  captions; `clips.scan_format_tags`); the picker prefers sharp sources and people talking over slides and
  B-roll. `clips.scan_shorts: true` also lists each target's newest Shorts (native vertical originals). Its
  files: `runs/clips/_picks/<time>/`.
- `clip-editor`: shortlists three moments of different kinds, needs setup, claim and payoff inside the clip
  (`beats` in `moment.json`), opens cleanly (no "and so…"; the host's question is included when needed),
  explains jargon, and frames non-famous speakers credential-first with a topic kicker.
- `clip-judge`: an independent agent reads the reel as a stranger (headline, what is heard, what comes before
  and after in the video, the editor's shortlist and its own earlier rounds) and scores
  who/hook/standalone/jargon/stakes/accuracy. It passes only at `clips.judge_min_score` (7/10) with accuracy 5 and
  standalone 4+ (any factual, name, credential, tense or subtitle error is sent back with the exact fix); else the
  editor tries again with its notes (`clips.judge_rounds`, 2); a video with no good moment is skipped and `auto`
  moves on to the next pick (`judge_history.json` in the clip folder).
- `clip-visual-check` (after rendering, `clips.visual_check`): looks at the reel at 1 frame per second
  (`render/visual.jpg`), the cover and the video's own transcript of the passage for the wrong person on the
  cover, sponsor banners, other outlets' logos, on-screen name spellings and garbled subtitles (`visual.json`,
  warnings in `qc.json`). Once per clip it applies its fixes - a cover second where the featured speaker is on
  screen (the cover is then rendered with the headline kept on), subtitle corrections (a word, matched loosely,
  or a whole line by its time and text - also for wrong translations; `|` splits a line where the speaker
  changes; fixes that match nothing are logged) and `masks` over source pop-ups at the frame's edge - and
  renders again.

**Held for review**: a reel with a blocking problem - the visual check's `blocking` list (sponsor overlay, face
cut off, speaker tiny for most of it, a contradicting on-screen name, an unfixable subtitle), an ending
mid-sentence, a cut whose first or last words don't match the chosen passage (audio offset), or a length over
`clips.post_max_s` - is exported to `exports/clips/_review/<folder>/` with a `HOLD.txt` and is not dropped into
SocialInbox.

Length: 20-85 s (`clips.min_s`/`max_s`), usually 35-55. Meta documents 15 min for Reels, but social-autopost saw
Instagram reject longer ones, so for a reel over `clips.instagram_max_s` (40 s) the editor gives `ig_end` (snapped
to a sentence end or pause), and `--inbox` writes `instagram.trim_to` for it in
`post.yaml` (Facebook and YouTube get the whole reel); when there is no clean cut before the payoff, `post.yaml`
says `platforms: [facebook]` instead. Set `clips.instagram_max_s: null` once a long Instagram
post has gone through. **Rights**: see the end of this section.

**India and other languages.** Targets with `region: india` (leaders, parliament and ministries, party channels,
founders and podcasters, IPL teams, cricketers) are used with
`clip auto --region india --focus "Indian politics, startups and sports"`; the picker then applies its India
rules (Indian household names, balanced politics, no attack clips or communal framing, sports only with speech).
Videos in Hindi, Tamil, Punjabi and other languages work: YouTube's own language is detected, its captions in
that language become the transcript (whisper `clips.whisper_model_multi` when there are none), the editor and
judge read them and write English, the `clip-translator` agent turns the timed subtitle lines into English
(cached in `translation.json`), and the caption says "Translated from …". Cut edges follow the captions' times;
when the cut's words can't be matched, the cut is lined up by the rhythm of speech (audio loudness against the
captions' word times).

When YouTube answers with "Sign in to confirm you're not a bot", the clip commands open youtube.com once in
headless Edge (own profile `runs/.edge-yt-profile`, not signed in), save its visitor cookies to
`runs/yt_cookies.txt` and retry; every later yt-dlp job sends those cookies.

Stages (folder `runs/clips/<date>_<slug>/`):

1. **transcript**: YouTube's own captions (word times, `>>` speaker turns; one English track per video, the
   uploader's before the automatic one) via news-media-agent's yt-dlp
   setup (`newsreels/ytdl_helper.py`, run with `paths.media_python`); when there are none or YouTube
   rate-limits them (HTTP 429), a fast whisper pass over the audio (~10x real time on CPU).
2. **moment**: the `clip-editor` agent reads `transcript.txt` (with the picker's brief, chapters and description)
   and writes `moment.json` (start/end, headline, kicker, quote, caption, hashtags, type, beats, candidates). The
   program checks it: length (20-85 s; usually 35-55), a clean opening, setup/claim/payoff inside the clip, quotes in the
   headline word for word in the passage, no hype words; the edges are moved to sentence boundaries
   automatically; other problems go back to the agent (`clips.fix_rounds`). Then the `clip-judge` agent decides
   (see above).
3. **cut**: downloads only the passage at up to 2160p (`clips.max_height`; +6 s margin; retried, then the
   whole video - at most 1080p when it is over 30 minutes - if YouTube throttles),
   transcribes it with whisper, lines it up with the transcript at both ends and widens it to the sentence
   edges whisper hears (no clipped words, no stray next sentence, never past `clips.post_max_s`, 90 s), trims it exactly and
   normalises the loudness to -14 LUFS (`public/clip.mp4`, at the source's own resolution). Subtitle words take YouTube's spelling where
   whisper misheard one word; names from the title and from the editor's headline/caption are respelled
   (`AlphaGenome`, `OpenAI`, `Anthropic`), including near-misses of the editor's names (`Ruben` → `Rubin`).
   When whisper returns the cut without punctuation but the uploader's own captions have it, the subtitles
   use the captions. Fillers ("Mm-hmm." from the host) are ignored when lining up, and a match far from
   where the download put the passage is rejected.
4. **frame** (`newsreels/clip_layout.py`): burned-in sponsor/brand bars ("Presented by …", logo strips, still
   letterbox bands) are cut off first (the uncut file stays in `source/clip_full.mp4`). One pass over the clip
   (every 0.2 s, `clips.analysis_width` 960 px) finds faces with OpenCV's YuNet detector
   (`models/face_detection_yunet_2023mar.onnx`, downloaded once and checksum-verified; the Haar cascade is the
   fallback) with mouth motion, eye contrast and sharpness, camera cuts on their exact frame, and text-like
   lines. Who is framed is decided per **speaking turn**: in a shot with two or more people the transcript's `>>`
   speaker changes (else whose mouth clearly moves most) split the shot, each turn frames its talker for at least
   `clips.turn_hold_s` (1.5 s) and the crop cuts to the other person on the turn - so a listening host is not on
   screen while the guest talks. Then per camera shot a layout:
   - **crop**: a steady 9:16 window on the speaker that keeps the face (and a lower third that fits next to it)
     inside and jumps only on cuts and turns;
   - **stack**: two people talking to each other (a podcast two-shot, a remote split screen) one above the other,
     subtitles on the seam (after the headline; under the headline the talker alone);
   - **slide**: a slide or screen beside a small speaker (keynote composites, a stage with a screen): the slide
     on top, read whole, the speaker cropped below; the headline sits on the slide;
   - **broll**: faceless footage cropped to its most salient part (or to the people in a wide shot);
   - **contain**: charts, slides and text cards: the whole frame over a blurred copy, subtitles under it.
   Layouts never flip faster than every 2 s. The source's burned-in subtitles (centred, low, steady, changing
   words) are covered with a darkened blur for the whole clip so ours are the only ones; pop-up banners and
   lower thirds the picture would cut in half are covered while they show; logos and bugs are never covered.
   The picture is then cut from the source's own pixels (Lanczos when enlarging, area-averaging when shrinking)
   into `public/picture.mp4` (`clips.compose`; when that fails Remotion crops the source itself, crop/contain
   only). `track.json` keeps the plan and its numbers (`stats`: time per layout, enlargement, share of time
   the speaker's face is small). The headline goes where the face is not. Sentence subtitles (≤2 lines) also run under the headline (`clips.captions_during_headline`:
   true; `"translated"` limits that to translated reels, false starts them when the headline goes, and one that
   continues a sentence begun under the headline then starts with "…") - the opening line is often the hook;
   with the headline at the bottom they sit inside the headline block at full size. `masks` in `moment.json`
   (source seconds; from the visual check) cover a source pop-up at the picture's top or bottom edge with a
   darkened blur. `cut_start`/`cut_end` in `moment.json` (source seconds) pin exact cut edges, e.g. to end
   before applause.
5. **render** (Remotion, 1080x1920 30 fps) + cover (from the whole clip: the talking speaker's face big in a
   cropped scene, sharp, eyes open, away from cuts, no text on screen; a cover after the headline is rendered
   with the headline kept on), **qc** (size, duration ≤ `clips.post_max_s`, audio, loudness, rights, mid-sentence ending,
   one-word subtitles, silent stretches, layout switching) with a contact sheet `render/sheet.jpg`,
   **export** to `exports/clips/<folder>/` (`reel.mp4`, `cover.jpg`, `caption.txt`, `credits.txt`,
   `captions.srt`). `--inbox` also drops `video.mp4` + `caption.txt` + `post.yaml` (Instagram cover frame)
   into SocialInbox for social-autopost.

Settings: optional `clips:` block in `config/settings.yaml` (defaults in `clips.DEFAULTS`: `min_s`, `max_s`,
`headline_s`, `layout`, `captions_during_headline`, `credit_after_headline`, `scan_*`, ...).
**Rights** (`rights:` in `config/clip_targets.yaml`): only channels listed there count as official. Another
newsroom's footage (a `rights: newsroom` target such as 60 Minutes, or a channel in `rights.newsrooms`) is made
but held for review (`rights.newsroom: review`); a **re-upload** of someone else's footage (a channel in
`rights.reuploaders`, or signals such as a clips-style channel name, a "fair use" disclaimer, a famous person's
"full interview" on a channel that is not theirs, or another source's logo spotted by the visual check) is
refused by `clip make`/`auto` and held if it got through (`rights.reupload: block`) - use the original upload,
or pass `--rights-ok` when you have the rights; any other channel gets a QC warning (`rights.unverified: allow`).
`credits.txt` says which. Other outlets' logos are never blurred.

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```
