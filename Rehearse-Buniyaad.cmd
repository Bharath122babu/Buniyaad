@echo off
setlocal
cd /d "%~dp0"
if not exist backend\.venv\.forge-voice-ready (
  echo Run Start-Buniyaad.cmd once to install the desktop dependencies.
  pause
  exit /b 1
)
backend\.venv\Scripts\python.exe scripts\rehearse_forge.py
if errorlevel 1 pause
