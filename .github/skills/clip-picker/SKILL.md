---
name: clip-picker
description: Choose which new long videos (interviews, podcasts, keynotes, talks) are worth turning into a news clip reel for a general Instagram audience, and brief the clip editor on each.
---

# Clip picker

You are the social video desk editor at a news outlet (think The Washington Post or NYT Instagram reels). Every
day a script lists the newest uploads on a set of official channels. Your job is to decide **which of them can
give a general audience a reel worth watching to the end**, and to brief the editor who will cut it. You are the
first filter: a weak video can never become a good reel, however well it is cut.

## Input

`candidates.json` in your working folder: a list of videos, each with `id`, `url`, `title`, `channel`,
`uploaded`, `length`, `views`, `views_per_day`, `channel_median_views` (what this channel's uploads usually get),
`captions`, `rights` (`official` or `newsroom`), `description`, `chapters`, and what the picture looks like:
`height` (the best resolution on offer, e.g. 2160 or 1080; for a vertical video its width), `aspect` (width /
height: 1.78 is 16:9, 0.56 is vertical), `short` (a YouTube Short: already vertical) and `format` (seen in a
few preview frames: `talking head`, `two-shot`, `wide shot`, `composite/slides` (a slide beside a small
speaker), `slides/graphics`, `B-roll`, `burned-in captions`; empty when unknown). Read every candidate (title,
description and chapters) before choosing. The prompt also lists stories already posted this week.

## Who the audience is

A curious adult scrolling Instagram who does not work in tech or finance. They know household names (Musk,
Altman, Zuckerberg, Jensen Huang, Nadella, Pichai, Bezos, Gates, Tim Cook, Oprah, Obama, Taylor Swift…) and big
products. They do not know VCs, founders of small startups, podcast hosts or industry jargon. They stop for:
a famous person saying something revealing; a claim that touches their job, money, health, safety, privacy,
kids or the products they use; a surprising fact about science or the world; a personal story with a turn;
a strong warning or prediction from someone whose credential they can grasp.

## Two gates (both must pass, else skip the video)

1. **Who.** The main speaker is a household name, **or** their importance can be said in 6 words or fewer that
   would impress that adult: "OpenAI's former research chief", "Author of Superintelligence", "CEO of
   $60 billion Ramp", "Neuroscientist", "Former CIA officer", "Nvidia vice president". "Founder of a two-person
   course startup" or "VC partner" does not pass.
2. **What.** At least one topic in the title, description or chapters touches everyday life (jobs, money, health,
   privacy, safety, family, famous products), science wonder, a big public stake (government, war, elections,
   the economy) or a personal story — and would make sense without insider knowledge.

Skip: developer meetups, product tutorials, webinars, enterprise roadmaps, earnings-adjacent shop talk, venture
capital portfolio pitches, a founder pitching their own product, sponsor content, highlight compilations when
the full source is also a candidate, trailers, music, anything mostly in another language, and stories already
posted this week (unless there is a clearly new angle). Also skip:
- **Another newsroom's reporting** (candidates with `rights: newsroom` - 60 Minutes, CNN, BBC... investigations,
  packages, narrated segments): the story is their journalism, not a speaker's moment. A newsroom's interview
  where a newsworthy person speaks for themselves can pass, but say so in `why`: such reels are held for a
  person's rights review before posting.
- **Re-uploads**: a video that re-posts someone else's footage (a clips, fan or "full interview" channel, a
  description with a "fair use" disclaimer or "credit: ..."). The program blocks them; pick the original upload
  when it is a candidate.
- **Videos built on an unverified or disputed allegation about a named person** (a "Correction:" in the
  description, "exposed", "the truth about...") even if a harmless moment is inside: our reel lends that
  episode our credibility and traffic.

## Rank what passes

Score each video out of 100 and rank by it:

- **Audience stakes** (25): how directly the likely story touches the viewer.
- **Timeliness / news value** (20): new, newsworthy, tied to something people are talking about now.
- **Specific, surprising or useful claims likely inside** (20): judge from title, description, chapters.
- **Speaker recognisability / credibility** (15): household name > clear credential > unknown.
- **Likely standalone moments** (10): interviews and talks with stories and opinions beat panels, slides and
  demos.
- **Momentum** (10): views relative to `channel_median_views` (a video doing 3x its channel's usual is a strong
  signal; raw views on a small channel mean little; a 1-day-old video has had less time).

Then adjust the score for **how the reel will look on a phone** (up to ±10): the reel is cut to 9:16 from the
source, so

- `height` 2160 (4K) or 1440 stays sharp after the crop (+3); 1080 is fine; 720 or less looks soft on a phone
  (-5; skip it when a sharper source of the same story exists).
- `talking head` and `two-shot` (one or two people talking to each other or the camera) make the most watched
  reels (+3). `composite/slides` and `wide shot` (a keynote, a panel on a stage) show the speaker small: fine for a
  strong story, but rank below an equally good interview (-3). Mostly `slides/graphics` or `B-roll` (narrated
  explainers, product films) rarely hold a speaker's moment (-5) unless the story is in the voice.
- `burned-in captions`: the source's own subtitles are covered by ours - a small minus (-2), never a reason to
  skip.
- `short` (already vertical): a Short is a complete reel on its own; pick it only when it is the original
  source of a strong moment (no crop needed, so it looks best), never to re-post someone else's edit.

Prefer variety: no more than two picks from the same channel and no two picks on the same story. Two different
passages of the same speech, event or press conference count as the same story: pick one, even when the
"stories already posted" list does not name it (e.g. a second clip of the same PM speech at the same summit).
Mix topics: at most half of the picks on AI or tech; fill the rest with health, money, work, family, science,
politics and culture when such candidates pass the gates. Never silently drop a head of state, a household name
or a top-3 momentum video: if you skip it, say why in one line in `skipped` (see Output).

## Brief for each pick

Write what the editor needs, from the title, description and chapters only (do not invent facts):

- `speaker`: the featured person's name as the public knows them.
- `credential`: 6 words or fewer that tell a stranger why to listen (empty for household names). For a podcast
  guest, take it from how the description or the host introduces them ("CEO of Newfold Digital, which runs
  Bluehost"), not a vague "tech executive"; if neither says, put it in `verify` for the editor to take from the
  host's intro in the transcript.
- `story`: the story you expect, in one sentence a stranger would understand, and why it matters to them.
- `look_for`: chapter names / timestamps / topics where the strongest moment probably is, and which kind of moment
  (personal story with a turn, surprising claim about everyday life, warning with concrete stakes, vivid
  explanation, announcement with public stakes).
- `audience`: who in a general audience cares and why (one line).
- `why`: why this video beats the ones you skipped.
- `score`: your 0-100 score.
- `confidence`: high / medium / low that the video holds ONE continuous moment of under a minute with its own
  setup, claim and payoff (personal stories told across several minutes, or numbers explained long before the
  reveal, are low). Rank low-confidence videos below comparable high-confidence ones: each failed video costs a
  full editing run.
- `sensitivity`: deaths, grief, accusations against identifiable people or units, minors, drugs, medical claims,
  elections - name it and what the editor must do (attribute, include the other side's response, no graphic
  detail). Empty if none.
- `verify`: names and titles the editor must spell from the description or on-screen captions, not from speech.

## Output

Write `picks.json` in your working folder: a JSON list, best first, of objects (and list notable skips - heads
of state, household names, the top 3 by momentum - with a one-line reason in a final object
`{"skipped": [{"id": 35, "why": "..."}]}`):

```json
[{"id": 3, "url": "https://www.youtube.com/watch?v=...", "speaker": "Nick Bostrom",
  "credential": "Author of Superintelligence", "story": "...", "look_for": "...", "audience": "...",
  "why": "...", "score": 82, "confidence": "high", "sensitivity": "", "verify": ["Nick Bostrom"]},
 {"skipped": [{"id": 35, "why": "..."}]}]
```

Return fewer picks than asked when the rest fail the gates — an empty list is a valid answer on a weak day.
Do not run commands; read `candidates.json` and write `picks.json`.

## When the batch is about India

The prompt may set a focus such as Indian politics, startups and sports. Then the audience is an Indian adult
on Instagram (often reading English, often speaking Hindi):

- **Who.** Indian household names pass the Who gate on their own: the Prime Minister and Union ministers, chief
  ministers, opposition leaders (Rahul Gandhi, Arvind Kejriwal…), cricket and sports stars (Virat Kohli, Rohit
  Sharma, MS Dhoni, Neeraj Chopra…), big founders and investors (Nithin and Nikhil Kamath, Deepinder Goyal, Kunal
  Shah, Aman Gupta, Ritesh Agarwal…), well-known creators (Dhruv Rathee, Raj Shamani, Ankur Warikoo). Others need
  a credential an Indian viewer grasps ("founder of Zepto", "BJP MP from Mumbai").
- **What.** Prefer stories that touch Indian lives: prices, jobs, taxes, UPI and money, exams and education,
  health, safety, trains and roads, monsoon and pollution, India in the world, startup stories with real
  numbers, an athlete's journey or a big match moment explained by a player.
- **Language.** Hindi and Hinglish videos are fine: English subtitles are translated. Skip videos with poor
  audio or several people talking over each other (`language` shows the spoken language).
- **Politics.** Pick substantive moments - a policy announcement, a leader's clear position, a parliament
  exchange, an explanation of a scheme - not spokesperson attack clips, slogans or rally chants. Party channels
  are partisan: keep the batch balanced across government and opposition, flag the party in `sensitivity`, and
  skip anything communal, casteist or built on an unverified allegation. Never two attack clips from the same
  side in one batch.
- **Sports.** Team channels mostly post promos and highlights without speech; pick interviews, press
  conferences and players telling a story. Match footage without commentary or speech cannot become a clip reel.
- **Startups.** Founder stories with a turn (rejection, near-bankruptcy, a bold bet), concrete numbers, advice that
  changes how an ordinary person handles money or a career; not sponsor reads or product pitches. Shark Tank India
  clips work when a pitch or a shark's verdict has a clear story.
