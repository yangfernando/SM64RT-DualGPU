@echo off
setlocal
cd /d "%~dp0..\.." || exit /b 1
if not exist build mkdir build
if not exist runs mkdir runs
where cl.exe >nul 2>nul || (echo Run in an x64 Developer Command Prompt. & exit /b 1)
cl /nologo /std:c++17 /EHsc /W4 /Fobuild\dxr_inventory.obj /Febuild\dxr_inventory.exe tools\phase0\dxr_inventory.cpp d3d12.lib dxgi.lib gdi32.lib || exit /b 1
build\dxr_inventory.exe > runs\adapters.csv
set "rc=%errorlevel%"
type runs\adapters.csv
exit /b %rc%
