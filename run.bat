@echo off
REM screen-translater 실행 (개발용 — 빌드 불필요). 더블클릭으로 켜기.
cd /d "%~dp0"
.venv\Scripts\python.exe main.py
pause
