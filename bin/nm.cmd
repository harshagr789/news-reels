@echo off
rem nm - news-media-agent's tools.py, for the media agent (NEWSMEDIA_OUT/NEWSMEDIA_PROFILE are set per story)
setlocal
if not defined NEWS_MEDIA_AGENT set "NEWS_MEDIA_AGENT=C:\Repos\news-media-agent"
if not defined NEWSMEDIA_PYTHON set "NEWSMEDIA_PYTHON=python"
set "PYTHONIOENCODING=utf-8"
"%NEWSMEDIA_PYTHON%" "%NEWS_MEDIA_AGENT%\tools.py" %*
