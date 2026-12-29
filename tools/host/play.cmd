@echo off
setlocal
cd /d "%~dp0..\.." || exit /b 1
set "game=%CD%\build\host-src\build\us_pc"
set "save=%CD%\runs\host-play"
if not exist "%game%\sm64.us.f3dex2e.exe" exit /b 1
if not exist "%game%\res\base.zip" exit /b 1
if not exist "%save%" mkdir "%save%" || exit /b 1
if not exist "%save%\play.txt" call :init
cd /d "%game%" || exit /b 1
sm64.us.f3dex2e.exe --savepath "%save%" --configfile play.txt
exit /b %errorlevel%
:init
(
    echo fullscreen false
    echo window_w 1920
    echo window_h 1080
    echo vsync true
    echo rt64_target_fps 60
    echo rt64_sphere_lights true
    echo rt64_gi true
    echo rt64_res_scale 100
    echo rt64_denoiser true
    echo rt64_upscaler 0
) > "%save%\play.txt"
exit /b 0
