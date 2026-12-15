@echo off
cd /d "%~dp0"
".\.build_venv\Scripts\python.exe" "%~dp0build_release.py"
pause
