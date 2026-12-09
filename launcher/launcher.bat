@echo off
rem mc-launcher: double-click to run. Keeps the console window open on error.
rem Graceful shutdown: Ctrl+C in this window (server 'stop' + world push + tunnel teardown).
cd /d "%~dp0"
python launcher.py
if errorlevel 1 (
  echo.
  echo launcher exited with an error. See logs\launcher-*.log
  pause
)