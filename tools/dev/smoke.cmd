@echo off
setlocal
cd /d "%~dp0..\.." || exit /b 1
if not exist build mkdir build
if not exist build\tmp mkdir build\tmp
set "TEMP=%CD%\build\tmp"
set "TMP=%TEMP%"
call tools\dev\build.cmd %* || exit /b 1
call tools\phase1\build.cmd || exit /b 1
call tools\phase0\inventory.cmd || exit /b 1
python -B tools\dev\smoke.py
exit /b %errorlevel%
