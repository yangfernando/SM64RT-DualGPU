@echo off
setlocal
cd /d "%~dp0" || exit /b 1
if not "%CD: =%"=="%CD%" (echo Extract to a short path without spaces. & exit /b 1)
where git.exe >nul 2>nul || (echo Install Git for Windows and reopen the terminal. & exit /b 1)
python -c "import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)" || (echo Python 3.10+ must be available as python. & exit /b 1)
set "PYTHONUTF8=1"
set "PYTHONDONTWRITEBYTECODE=1"
set "TEMP=%CD%\build"
set "TMP=%TEMP%"
if not exist build\offline\manifest.json (echo This command only restores offline kits. For a source checkout see START-HERE.md. & exit /b 1)
python -B tools\dev\restore.py || exit /b 1
python -B tools\dev\prepare.py --verify || exit /b 1
git status --short --branch
echo Next: read START-HERE.md and README.md.
exit /b 0
