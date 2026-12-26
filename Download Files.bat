@echo off
cd /d "%~dp0"
if exist "python\python.exe" (
  "python\python.exe" setup.py
) else (
  py -3.12 setup.py
)
pause
