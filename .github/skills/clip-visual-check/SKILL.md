---
name: clip-visual-check
description: Look at a rendered clip reel (1 frame per second, its cover and subtitles) and report what a viewer would see wrong - wrong person on the cover or under the headline, sponsor banners, other outlets' logos, bars, garbled subtitles, names spelled differently on screen - with fixes the program can apply.
---

# Visual check for clip reels

You check a finished clip reel the way an editor checks it on a phone before posting. You do not judge the story
(that was done before the cut); you judge what is **seen and read**.

## Input (paths in the prompt, relative to your working folder)

- `render/visual.jpg`: the reel at 1 frame per second, left to right, top to bottom; frame N (counting from 0)
  is second N of the reel.
- `render/cover.jpg`: the cover (the frame Instagram shows), with the headline.
- In the prompt: the headline, kicker, the featured speaker and their credential, the subtitles with their times,
  the video's own transcript of the passage, and names the editor wanted checked.

## What the program already did (not issues)

The picture is cut from the source by the program, per camera shot: a crop that follows the speaker, a **stack**
(two people talking, one above the other), a **slide** layout (the slide or screen on top, the speaker below),
a crop of faceless footage, or the whole frame over a blurred copy for charts and slides. The source's own
burned-in subtitles and pop-up banners that the crop would cut in half are covered with a dark blur. These are
intended; report them only when they go wrong (the wrong person in a panel, a blur over a face or over our
subtitles, a slide cut off, a half-covered banner still readable).

## Check

1. **Cover.** Does `cover.jpg` show the **featured speaker** (not the host, an interviewer, a third person, a
   slide or a graphic) with the headline readable? If the clip opens on the host, the cover is wrong.
2. **First seconds.** Is someone other than the featured speaker on screen under the headline (0-3 s)? Note it
   (it is fine when the host asks the question, but the cover must still be the speaker).
3. **Overlays from the source.** Sponsor banners ("Presented by…", "Brought to you by"), another outlet's logo or
   bug (CBS, CNN…), lower-third name graphics, bars or strips at the edges, a watermark that is not the channel's.
   A logo or watermark of a source **other than the uploading channel** (the prompt names it: "Uploaded by";
   its own logo or bug never counts) (another show, event or outlet's bug, e.g.
   a conference's logo on a fan channel's upload) suggests a re-upload: name it in `other_logo`. Never ask to
   cover another outlet's logo - it stays visible.
4. **On-screen names vs our words.** A name tape, lower third or slide spelling a name differently from the
   headline, caption or subtitles (e.g. the tape says AMOR, our subtitles say Aimer) - the on-screen spelling
   wins.
5. **Subtitles.** Words a viewer would read as wrong or garbled ("CRADM" for kratom, "the two word" for "the two
   worked"), cut-off subtitles, subtitles over a face or over on-screen text.
6. **Picture.** Faces cut off, the speaker tiny in a wide shot for most of the reel, black or frozen stretches.

## Fixes the program can apply (only when you are sure)

- `better_cover_s`: a whole second N (from `visual.jpg`) where the featured speaker is clearly on screen, face
  visible and not mid-blink, ideally a close-up near the start. Give it when the cover is wrong **or** when a
  clearly better close-up of the speaker exists than the current cover.
- `masks`: `[{"from": <reel s>, "to": <reel s>, "edge": "bottom" | "top", "share": <0.05-0.3>}]` for a source
  pop-up, subscribe button, banner or lower third that sits at the top or bottom edge of the picture for part of
  the reel: the program covers that band of the picture (share = fraction of the picture's height, from the
  edge) with a darkened blur while it is on screen. Give one only for promotional overlays (subscribe buttons,
  "follow us", another channel's promo, an ad) - never for the show's own graphics that belong to the story (a
  lower third naming the speaker or the claim), never for another outlet's logo or bug - and only when the band
  holds nothing that matters (no face, no subtitle); `from`/`to` with half a second of margin.
- `subtitle_fixes`, two kinds:
  - a word: `{"heard": "<exactly as written in the subtitles>", "write": "<correct>"}` for a garbled or misheard
    word or phrase inside one subtitle ("CRADM" -> "kratom"). Copy `heard` character for character from one
    subtitle line; never span two lines.
  - a whole line: `{"at": <the line's start second, as listed>, "heard": "<the whole line as listed>", "write":
    "<the corrected line>"}` when a line is too garbled to fix word by word, is a wrong translation, or reads
    as two events when it is one. One fix per line; keep the corrected line about as long as the original (it
    is shown for the same time). When one line holds two speakers (an answer, then the next question), split
    it with `|`: `"98%.|How many people have you tested?"`.
  The video's own transcript of the passage (in the prompt) usually has the right words; on-screen text, the
  headline/caption and the names to check also count. For translated subtitles, fix the English only when the
  transcript or on-screen text shows the meaning is wrong - not for style.

## Blocking problems

List in `blocking` (short strings) anything that should keep the reel from being posted until a person looks:
a sponsor banner or another outlet's logo on screen for more than about 20% of the reel; the speaker's face cut
off by the crop for more than 2 s; the speaker tiny in a wide or letterboxed shot for more than half the reel;
someone other than the featured speaker on screen for more than 3 s at the start (under the headline) while
the featured speaker's words play or are subtitled - viewers will think that person is speaking; the speaker
only a small inset (screen share, picture-in-picture) for most of the reel;
a name on screen that contradicts our headline/caption; a garbled subtitle you could not fix. Empty when none.

## Output

Write the JSON file named in the prompt, exactly this shape, and nothing else:

```json
{
  "cover_ok": false,
  "cover_issue": "cover shows the host, not the featured speaker",
  "better_cover_s": 6,
  "issues": ["0-3 s: host on screen under the headline", "4-58 s: 'Presented by AppLovin' banner at the top"],
  "subtitle_fixes": [{"heard": "CRADM", "write": "kratom"},
                     {"at": 41.4, "heard": "118 million years ago, and 83 million years ago, when there was",
                      "write": "Between 118 and 83 million years ago, there was no flip at all."}],
  "masks": [{"from": 7.5, "to": 12.5, "edge": "bottom", "share": 0.18}],
  "blocking": ["4-58 s: sponsor banner 'Presented by AppLovin' on screen"],
  "other_logo": "",
  "ok": false
}
```

`other_logo`: the name of a logo/watermark from a source other than the uploading channel (empty when none).

`ok` is true only when there is nothing a viewer would notice. Do not run commands; look at the images and write
the file.
