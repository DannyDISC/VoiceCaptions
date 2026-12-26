@echo off
cd /d "%~dp0"
if exist "Voice Captions.exe" (
  start "" "Voice Captions.exe"
) else (
  start "" pyw -3.12 -I run.py
)
