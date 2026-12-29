@echo off
setlocal
cd /d "%~dp0..\.." || exit /b 1
where cl.exe >nul 2>nul || (echo Run in an x64 Developer Command Prompt. & exit /b 1)
if not exist src\sm64rt-legacy-renderer\src\RT64.sln echo Source checkout unavailable. Renderer integration tests will be skipped.
if not exist build mkdir build
set "TEMP=%CD%\build"
set "TMP=%TEMP%"
set "PYTHONUTF8=1"
set "PYTHONDONTWRITEBYTECODE=1"
cl /nologo /std:c++17 /EHsc /utf-8 /O2 /W4 /Fobuild\compare.obj /Febuild\compare.exe tools\host\compare.cpp || exit /b 1
cl /nologo /std:c++17 /EHsc /utf-8 /O2 /W4 /Fobuild\gi_range.obj /Febuild\gi_range.exe tools\host\gi_range.cpp || exit /b 1
cl /nologo /std:c++17 /EHsc /utf-8 /O2 /W4 /Fobuild\primary_diff.obj /Febuild\primary_diff.exe tools\host\primary_diff.cpp || exit /b 1
cl /nologo /std:c++17 /EHsc /utf-8 /O2 /W4 /Fobuild\history_diff.obj /Febuild\history_diff.exe tools\host\history_diff.cpp || exit /b 1
cl /nologo /std:c++17 /EHsc /utf-8 /O2 /W4 /Fobuild\filter_diff.obj /Febuild\filter_diff.exe tools\host\filter_diff.cpp || exit /b 1
for %%T in (frame_fixture replay_fixture partition transfer_test reference_renderer resource_audit device_audit entry_view) do (
    cl /nologo /std:c++17 /EHsc /utf-8 /W4 /Isrc /Isrc\mgpu_pt_core /Fobuild\%%T.obj /Febuild\%%T.exe tests\%%T.cpp || exit /b 1
)
build\partition.exe || exit /b 1
build\reference_renderer.exe || exit /b 1
build\transfer_test.exe || exit /b 1
build\resource_audit.exe || exit /b 1
build\device_audit.exe || exit /b 1
build\entry_view.exe || exit /b 1
python -B -m unittest discover -s tests -v || exit /b 1
exit /b 0
