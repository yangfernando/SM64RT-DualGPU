@echo off
setlocal
cd /d "%~dp0..\.." || exit /b 1
where msbuild.exe >nul 2>nul || (echo Run in an x64 Developer Command Prompt. & exit /b 1)
if not exist build mkdir build
if not exist docs\renderer.lock.json (echo Run python tools\phase0\source.py first. & exit /b 1)
python -B tools\phase0\source.py || exit /b 1
set "config=Release"
set "platform=x64"
if not "%~1"=="" set "config=%~1"
if not "%~2"=="" set "platform=%~2"
msbuild.exe src\sm64rt-legacy-renderer\src\RT64.sln /m /t:Build "/p:Configuration=%config%" "/p:Platform=%platform%" /bl:build\renderer.binlog
exit /b %errorlevel%
