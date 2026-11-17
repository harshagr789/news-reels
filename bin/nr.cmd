@echo off
rem nr - news-reels tools for agents (only these commands are allowed to research/script agents)
setlocal
set "PYTHONPATH=%~dp0..;%PYTHONPATH%"
set "PYTHONIOENCODING=utf-8"
"%~dp0..\.venv\Scripts\python.exe" -m newsreels.tools %*
