@echo off
setlocal
cd /d "%~dp0..\.." || exit /b 1
where msbuild.exe >nul 2>nul || (echo Run in an x64 Developer Command Prompt. & exit /b 1)
if not "%CD: =%"=="%CD%" (echo Extract to a path without spaces. & exit /b 1)
if exist build\offline\manifest.json if not exist src\sm64rt-legacy-renderer\.git (echo Run START-WINDOWS.cmd first. & exit /b 1)
if exist src\sm64rt-legacy-renderer\.git (
    python -B tools\dev\prepare.py || exit /b 1
)
python -B tools\dev\prepare.py --verify || exit /b 1
set /p tree=<build\dev-path.txt
set "tree=%tree:/=\%"
msbuild.exe "%tree%\src\RT64.sln" /m /t:Rebuild /p:Configuration=Release /p:Platform=x64 /bl:build\dev.binlog %* || exit /b 1
if not exist "%tree%\bin\Release\sample.exe" exit /b 1
if not exist "%tree%\bin\Release\rt64lib.dll" exit /b 1
python -B tools\dev\prepare.py --verify || exit /b 1
echo Ready at %tree%\bin\Release
