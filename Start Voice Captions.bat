@echo off
cd /d "%~dp0"
if exist "Voice Captions.exe" (
  start "" "Voice Captions.exe"
) else (
  start "" pyw -3.14 -I run.py
)
