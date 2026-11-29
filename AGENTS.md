# Agent instructions: news-reels

- Run the pipeline with `.\.venv\Scripts\python.exe -m newsreels ...` (see README.md). Do not edit code
  while a run is in progress; runs write only under `runs/` (git-ignored, contains copyrighted articles).
- Stage agents get their instructions from `.github/skills/*/SKILL.md` (embedded in the prompt) and may
  only run `nr` (`bin/nr.cmd`, this repo's tools) or `nm` (`bin/nm.cmd`, news-media-agent's tools).
  Keep new agent-facing tools inside `newsreels/tools.py` so the permission rule `shell(nr:*)` covers them.
- Quality gates live in `newsreels/validate.py`. When you tighten a skill rule, enforce it there too and
  add a test in `tests/`.
- Do not modify `../news-pipeline` or `../news-media-agent` from here; they are reused as they are.
- After code changes run `.\.venv\Scripts\python.exe -m pytest -q`; after template changes run
  `npx tsc --noEmit` in `remotion/`.
- When editing the Remotion template (`remotion/`), follow the Remotion skills in `.github/skills/remotion-*`
  (markup, maps, elements, render, docs, upgrade). They are for coding work, not stage agents. Remotion is
  pinned to one exact version for every `remotion`/`@remotion/*` package (npm's `latest` tag can be an alpha):
  upgrade by pinning the newest stable 4.0.x, not with a bare `npx remotion upgrade`. Elements installed with
  `npx remotion elements use` live in `remotion/src/*.element.tsx` and may be adapted.
- Director features the template draws from `video.json` (maps, lower-third labels, headline highlights,
  transitions) are checked in `newsreels/video.py` (`check_video`); keep that, `timeline.py` and the
  reel-director skill in step.
