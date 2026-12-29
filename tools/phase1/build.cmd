@echo off
setlocal
cd /d "%~dp0..\.." || exit /b 1
where cl.exe >nul 2>nul || (echo Run in an x64 Developer Command Prompt. & exit /b 1)
if not exist build mkdir build
set "TEMP=%CD%\build"
set "TMP=%TEMP%"
cl /nologo /std:c++17 /EHsc /O2 /W4 /Isrc /Fobuild\renderer_check.obj /Febuild\renderer_check.exe tools\phase1\renderer_check.cpp /link d3d12.lib dxgi.lib d3dcompiler.lib user32.lib || exit /b 1
cl /nologo /std:c++17 /EHsc /O2 /W4 /Isrc /Fobuild\transfer_bench.obj /Febuild\transfer_bench.exe tools\phase1\transfer_bench.cpp /link d3d12.lib dxgi.lib d3dcompiler.lib user32.lib || exit /b 1
cl /nologo /std:c++17 /EHsc /W4 /Isrc\mgpu_pt_core /Fobuild\transfer_test.obj /Febuild\transfer_test.exe tests\transfer_test.cpp || exit /b 1
build\transfer_test.exe
exit /b %errorlevel%
