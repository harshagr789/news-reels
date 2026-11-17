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
