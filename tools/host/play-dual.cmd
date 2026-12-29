@echo off
setlocal
cd /d "%~dp0..\.." || exit /b 1
python -B tools\host\live.py %*
if errorlevel 1 (
    echo Check runs\host-live-play\err.log and the build steps in docs\host.md
    pause
    exit /b 1
)
exit /b 0
