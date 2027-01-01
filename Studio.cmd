@echo off
cd /d "%~dp0"
echo Open http://127.0.0.1:7860/ in your browser
python -m comic_studio.web
if errorlevel 1 pause
