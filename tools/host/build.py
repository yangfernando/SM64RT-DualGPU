"""Build stock or an independently linked telemetry host without editing the checkout."""
import argparse
from pathlib import Path
import os
import subprocess
import sys
if __package__:
    from .setup import HOST, ROOT, SDK, REVISION
else:
    from setup import HOST, ROOT, SDK, REVISION

OUT = HOST / 'build/us_pc'


def once(text, key, replacement):
    if text.count(key) != 1:
        raise ValueError(f'Host anchor changed: {key}')
    return text.replace(key, replacement)


def patch_mounts(text):
    # On Windows the working directory and executable directory can be the
    # same search root. Compare full names without changing the opened path.
    start = 'static inline fs_dir_t *fs_find_dir(const char *realpath) {'
    text = once(text, start, start + '''
    char candidate[SYS_MAX_PATH], mounted[SYS_MAX_PATH];
    const char *absolute = _fullpath(candidate, realpath, sizeof(candidate));''')
    return once(text, 'if (!sys_strcasecmp(realpath, dir->realpath))',
                '''if (!sys_strcasecmp(realpath, dir->realpath) ||
            (absolute && _fullpath(mounted, dir->realpath, sizeof(mounted)) &&
             !sys_strcasecmp(absolute, mounted)))''')


def patch_pacing(text):
    text = once(text, '#include "live.h"', '#include "live.h"\n#include "pacing.h"')
    text = once(text, 'return RT64.useVsync && !RT64.turboMode;',
                'return !uncapped && RT64.useVsync && !RT64.turboMode;')
    key = 'if (!RT64.pauseMode && (RT64.run_one_game_iter != nullptr)) {'
    text = once(text, key, '''const bool runLogic = !RT64.pauseMode && RT64.run_one_game_iter != nullptr
                                  && !pacing::waitingForClose();
        if (runLogic) {''')
    text = once(text, 'RT64.run_one_game_iter();', '''pacing::beginLogic(GameStartTime.QuadPart);
            RT64.run_one_game_iter();''')
    text = once(text, 'if (!RT64.turboMode) {', '''if (uncapped) {
            pacing::endLogic(runLogic);
        } else if (!RT64.turboMode) {''')
    text = once(text, 'bool waitForBarrier = false;', '''const bool deferred = deferSnapshot(tags[RT64.CPUFrameIndex].tick);
    pacing::recordLogic(tags[RT64.CPUFrameIndex]);
    bool waitForBarrier = false;''')
    text = once(text, 'if (std::getenv("HOST_LOCKSTEP")) {',
                'if (!deferred && std::getenv("HOST_LOCKSTEP")) {')
    key = 'const std::lock_guard<std::mutex> lock(RT64.renderFrameIndexMutex);\n\t\tRT64.GPUFrameIndex = RT64.CPUFrameIndex;\n\t\tRT64.CPUFrameIndex = (RT64.CPUFrameIndex + 1) % MAX_RENDER_FRAMES;'
    text = once(text, key, '''std::unique_lock<std::mutex> lock(RT64.renderFrameIndexMutex);
        if (pacing::latest) {
            pacing::publishLatest();
        } else {
            if (uncapped) pacing::beforePublish(lock);
            RT64.GPUFrameIndex = RT64.CPUFrameIndex;
            RT64.CPUFrameIndex = (RT64.CPUFrameIndex + 1) % MAX_RENDER_FRAMES;
        }''')
    text = once(text, 'curFrameIndex = RT64.GPUFrameIndex;', '''curFrameIndex = RT64.GPUFrameIndex;
            // Leave this slot pending for the next publishLatest(). The lock
            // is released on continue. Texture uploads still run every loop.
            if (curFrameIndex >= 0 && deferSnapshot(tags[curFrameIndex].tick)) continue;''')
    text = once(text, 'RT64.BarrierFrameIndex = prevFrameIndex;', '''if (pacing::latest)
                pacing::acquireLatest(curFrameIndex, prevFrameIndex);
            RT64.BarrierFrameIndex = prevFrameIndex;''')
    text = once(text, 'RT64.GPUFrameIndex = -1;', '''RT64.GPUFrameIndex = -1;
            if (uncapped && curFrameIndex >= 0) pacing::consumed.notify_one();''')
    text = once(text, 'renderTargetFPS = RT64.targetFPS;',
                'renderTargetFPS = uncapped ? 0 : RT64.targetFPS;')
    text = once(text, '\t\t\t\ttargetDeltaTimeMs = (1000.0 / renderTargetFPS);',
                '                if (!uncapped) targetDeltaTimeMs = (1000.0 / renderTargetFPS);')
    text = once(text, 'const float weightPerFrame = 1.0f / framesPerUpdate;',
                'const float weightPerFrame = uncapped ? 0.f : 1.0f / framesPerUpdate;')
    # WM_CLOSE is asynchronous. Once the test trace is sealed, consume
    # queued slots and release their barriers without submitting more draws.
    text = once(text, 'for (int f = 0; f < framesPerUpdate; f++) {',
                'for (int f = 0; !traceClosed && (uncapped ? (f == 0 || pacing::more()) : f < framesPerUpdate); ++f) {')
    text = once(text, 'frameStart = gfx_rt64_profile_marker();', '''frameStart = gfx_rt64_profile_marker();
                // A dropped update can hide the cut from the adjacent CPU
                // slots. Test the actual last presented entry view instead.
                if (!f) {
                    live::entryCut = !pacing::fixedWork && live::priorEntry.view && live::last.inLevel == 1 &&
                        live::tag.inLevel > 1 && live::last.level == live::tag.level &&
                        live::last.area == live::tag.area && live::last.demo == live::tag.demo &&
                        gfx_rt64_skip_matrix_lerp(live::lastEntryMatrix, RT64.frames[curFrameIndex].viewMatrix, 0.f);
                }
                // A hard cut has no intermediate poses. At full weight
                // pacing::more stops after the first uncapped submission.
                renderAlpha = live::entryCut ? 1.f : uncapped ? pacing::sample(live::tag, frameStart.QuadPart) :
                              pacing::cappedSample(live::tag, f, weightPerFrame);
                const double renderDelta = uncapped ? pacing::delta(frameStart.QuadPart) :
                                           targetDeltaTimeMs * (1 + framesSkipped);''')
    text = once(text, '(f + 1) * weightPerFrame, targetDeltaTimeMs * (1 + framesSkipped));',
                'renderAlpha, renderDelta);')
    text = once(text, 'if (frameDeltaTimeMs > (targetDeltaTimeMs * FrameSkippingMultiplier))',
                'if (!uncapped && !snapshotGap && !(live::auditEntry && (live::tag.inLevel == 1 || live::entryCut)) && '
                'frameDeltaTimeMs > (targetDeltaTimeMs * FrameSkippingMultiplier))')
    return text


def probe(bridge=False, capture=False, live=False):
    text = (HOST / 'src/pc/gfx/gfx_rt64.cpp').read_text(encoding='utf-8')
    text = once(text, '// Register window class.', 'SetProcessDPIAware();\n    // Register window class.')
    text = once(text, 'switch (message) {', '''switch (message) {
    case WM_GETMINMAXINFO:
        reinterpret_cast<MINMAXINFO*>(lParam)->ptMaxTrackSize = {8192, 4608};
        return 0;''')
    text = once(text, 'void gfx_rt64_render_thread();', '''void gfx_rt64_render_thread();
#include "telemetry.h"''')
    key = 'gfx_rt64_rapi_set_special_stage_lights(levelIndex, areaIndex);'
    text = once(text, key, key + '''
    trace_frame(RT64.CPUFrameIndex, levelIndex, areaIndex, gCurrDemoInput != nullptr);''')
    key = 'frameDeltaTimeMs = elapsedMicro.QuadPart / 1000.0;'
    text = once(text, key, key + '''
                trace_draw(curFrameIndex, f, frameStart, frameEnd, renderTargetFPS);''')
    if bridge:
        key = '#include "telemetry.h"'
        text = once(text, key, key + '\n#include "bridge.h"')
        key = '// Create the render thread.'
        text = once(text, key, 'host_bridge::install(RT64.lib, RT64.hwnd);\n    ' + key)
        key = 'frameStart = gfx_rt64_profile_marker();'
        text = once(text, key, '''host_bridge::select(tags[curFrameIndex].inLevel, f);
                ''' + key)
    if live:
        text = once(text, '#include "bridge.h"', '#include "bridge.h"\n#include "live.h"')
        anchor = 'static void gfx_rt64_rapi_upload_texture_file(const char *file_path, const uint8_t *file_buf, uint64_t file_buf_size) {'
        text = once(text, anchor, anchor + '''
    if (texture_trace::enabled)
        texture_trace::requested(RT64.currentTextureIds[RT64.currentTile], file_path);''')
        anchor = 'gpuTexture.texture = RT64.lib.CreateTexture(RT64.device, uploadTexture.desc);'
        text = once(text, anchor, anchor + '''
        if (texture_trace::enabled)
            texture_trace::created(uploadTexture.key, uploadTexture.desc, gpuTexture.texture);''')
        anchor = 'RT64.lib.SetViewSkyPlane(RT64.view, (curFrame->skyTextureId > 0) ? RT64.GPUTextures[curFrame->skyTextureId].texture : nullptr);'
        text = once(text, anchor, anchor + '''
    if (texture_trace::enabled)
        texture_trace::selected(curFrame->skyTextureId, curFrame->skyTextureId ?
                                RT64.GPUTextures[curFrame->skyTextureId].texture : nullptr);''')
        text = once(text, 'host_bridge::install(RT64.lib, RT64.hwnd);',
                    'host_bridge::install(RT64.lib, RT64.hwnd);\n    live::install(RT64.lib);')
        text = once(text, 'host_bridge::select(tags[curFrameIndex].inLevel, f);',
                    'live::tag = tags[curFrameIndex]; live::sub = f;')
        text = once(text, 'curFrame->farDist, curFrame->interpolateView);',
                    'curFrame->farDist, interpolateView);')
        key = '// Unpause the game once the render thread has finished loading.'
        text = once(text, key, '''live::warmup(gfx_rt64_render_thread_load_shader_variant(
        gfx_rt64_rapi_lookup_shader(0x45), true, 1, 0, 0, false, false));
    ''' + key)
        text = once(text, 'gfx_rt64_toggle_full_screen(!RT64.isFullScreen);',
                    'host_toggle_borderless(hWnd, 0);')
        # WAPI dimensions drive the game's projection, viewport and scissor.
        # Keep them in render pixels. The OS client is only a presentation
        # target and is measured separately by the telemetry code.
        key = 'static void gfx_rt64_wapi_get_dimensions(uint32_t *width, uint32_t *height) {'
        text = once(text, key, key + '''
    if (std::getenv("HOST_WINDOW_WIDTH")) {
        *width = std::atoi(std::getenv("SM64RT_WIDTH"));
        *height = std::atoi(std::getenv("SM64RT_HEIGHT"));
        return;
    }''')
        text = once(text, 'case WM_SYSKEYDOWN:', '''case cycleBorderlessMessage:
        if (std::getenv("HOST_CYCLE_BORDERLESS"))
            host_toggle_borderless(hWnd, static_cast<unsigned>(wParam));
        return 0;
    case WM_APP + 73: {
        if (!RT64.isFullScreen && std::getenv("HOST_WINDOW_WIDTH")) {
            RECT client{};
            GetClientRect(hWnd, &client);
            const int w = client.right == 1280 ? 1920 : 1280;
            RECT frame = { 0, 0, w, w * 9 / 16 };
            const auto style = DWORD(GetWindowLongPtr(hWnd, GWL_STYLE));
            const auto ex = DWORD(GetWindowLongPtr(hWnd, GWL_EXSTYLE));
            if (AdjustWindowRectEx(&frame, style, FALSE, ex)) {
                const int dx = frame.right - frame.left, dy = frame.bottom - frame.top;
                SetWindowPos(hWnd, nullptr, (GetSystemMetrics(SM_CXSCREEN)-dx)/2,
                    (GetSystemMetrics(SM_CYSCREEN)-dy)/2, dx, dy, SWP_NOACTIVATE | SWP_NOZORDER);
            }
        }
        return 0;
    }
    case WM_SYSKEYDOWN:''')
        text = once(text, 'case WM_KEYDOWN:', '''case WM_KEYDOWN:
        if (wParam == VK_F8 && std::getenv("HOST_WINDOW_WIDTH")) {
            if (!(lParam & (1 << 30))) PostMessage(hWnd, WM_APP + 73, 0, 0);
            return 0;
        }''')
        text = once(text, 'gfx_rt64_toggle_inspector();', 'return 0;')
        text = once(text, 'void gfx_rt64_apply_config() {', r'''static void host_toggle_borderless(HWND window, unsigned tick) {
    const LONG width = std::atoi(std::getenv("SM64RT_WIDTH"));
    const LONG height = std::atoi(std::getenv("SM64RT_HEIGHT"));
    const HMONITOR display = MonitorFromWindow(window, MONITOR_DEFAULTTONEAREST);
    MONITORINFO monitor{};
    monitor.cbSize = sizeof(monitor);
    RECT before{}, after{}, bounds{};
    const DWORD oldStyle = static_cast<DWORD>(GetWindowLongPtr(window, GWL_STYLE));
    const bool oldPopup = (oldStyle & WS_POPUP) != 0;
    const bool previous = RT64.isFullScreen;
    const bool allowed = GetMonitorInfo(display, &monitor) && (monitor.dwFlags & MONITORINFOF_PRIMARY) &&
        monitor.rcMonitor.right - monitor.rcMonitor.left == width &&
        monitor.rcMonitor.bottom - monitor.rcMonitor.top == height && GetClientRect(window, &before) &&
        before.right == width && before.bottom == height && !std::getenv("HOST_WINDOW_WIDTH");
    if (allowed)
        gfx_rt64_toggle_full_screen(!previous);
    const DWORD style = static_cast<DWORD>(GetWindowLongPtr(window, GWL_STYLE));
    const bool popup = (style & WS_POPUP) != 0;
    const bool clientOK = GetClientRect(window, &after) && after.right == width && after.bottom == height;
    const bool chromeOK = popup ? !(style & WS_CAPTION) && GetWindowRect(window, &bounds) &&
        EqualRect(&bounds, &monitor.rcMonitor) : (style & WS_CAPTION) == WS_CAPTION;
    const bool ok = allowed && clientOK && chromeOK && oldPopup == previous && popup != oldPopup &&
                    RT64.isFullScreen == popup;
    if (tick || (std::getenv("HOST_BORDERLESS") && !ok))
        std::fprintf(stderr, "Host borderless tick=%u before=%d after=%d width=%ld height=%ld ok=%d\n",
                     tick, int(oldPopup), int(popup), after.right, after.bottom, int(ok));
}

void gfx_rt64_apply_config() {
    // Apply sizing in windowed mode first, so leaving a borderless launch
    // restores the requested client size instead of the bootstrap window.
    configWindow.fullscreen = RT64.isFullScreen;
    const char* windowWidth = std::getenv("HOST_WINDOW_WIDTH");
    configWindow.w = std::atoi(windowWidth ? windowWidth : std::getenv("SM64RT_WIDTH"));
    configWindow.h = configWindow.w * 9 / 16;''')
        key = '// Apply loaded configuration.\n\tgfx_rt64_apply_config();'
        text = once(text, key, key + '''
    if (std::getenv("HOST_BORDERLESS"))
        host_toggle_borderless(RT64.hwnd, 0);''')
        text = text.replace('WS_OVERLAPPEDWINDOW', '(WS_OVERLAPPEDWINDOW & ~(WS_THICKFRAME | WS_MAXIMIZEBOX))')
    if capture or live:
        # A long first worker draw otherwise overwrites queued CPU frames.
        # This is strictly an image-validation executable, never timed.
        text = once(text, 'RT64.dropNextFrame = (cyclesWaited == 1);',
                    'RT64.dropNextFrame = !std::getenv("HOST_LOCKSTEP") && (cyclesWaited == 1);'
                    if live else 'RT64.dropNextFrame = false;')
        key = '// Reset display lists for the next CPU frame.'
        text = once(text, key, ('if (std::getenv("HOST_LOCKSTEP")) ' if live else '') + '''{
    const auto deadline = GetTickCount64() + 15000;
    for (;;) {
        {
            const std::lock_guard<std::mutex> lock(RT64.renderFrameIndexMutex);
            if (RT64.GPUFrameIndex < 0 && RT64.BarrierFrameIndex < 0) break;
        }
        if (GetTickCount64() > deadline) host_bridge::fail("capture frame timeout");
        MSG msg{};
        PeekMessage(&msg, nullptr, 0, 0, PM_NOREMOVE);
        Sleep(1);
    }
    }
    ''' + key)
    return patch_pacing(text) if live else text


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--probe', action='store_true')
    group.add_argument('--bridge', action='store_true')
    group.add_argument('--capture', action='store_true')
    group.add_argument('--live', action='store_true')
    args = parser.parse_args()
    args.bridge = args.bridge or args.capture or args.live
    if subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=HOST, text=True).strip() != REVISION:
        raise RuntimeError('Unexpected host source revision')
    env = dict(os.environ, PYTHONHOME=str(Path(sys.executable).parent), MSYSTEM='UCRT64',
               PYTHONDONTWRITEBYTECODE='1', PYTHONUTF8='1', TEMP=str(ROOT/'build/tmp'), TMP=str(ROOT/'build/tmp'))
    shell = SDK / 'usr/bin/bash.exe'
    init = 'export PATH=/ucrt64/bin:/usr/bin:$PATH HOME=/home TMPDIR=/tmp; '
    flags = ' CC="gcc -std=gnu11 -include stdio.h -fpermissive -fcommon" CXX="g++ -std=gnu++17 -fpermissive"'
    if not (args.probe or args.bridge):
        subprocess.run([shell, '-c', init+'make -C tools -j1'+flags], env=env, cwd=HOST, check=True)
    command = 'make -j16 VERSION=us RENDER_API=RT64 EXTERNAL_DATA=1 WINDOWS_CONSOLE=1'+flags
    if args.probe or args.bridge:
        target = 'host_capture' if args.capture else 'host_bridge' if args.bridge else 'host_probe'
        if args.live:
            target = 'host_live'
        (OUT/(target+'.cpp')).write_text(probe(args.bridge, args.capture, args.live), encoding='utf-8')
        command += f' -f Makefile -f ../../tools/host/probe.mk NAME={target} build/us_pc/{target}.exe'
        if args.live:
            command += ' build/us_pc/host_route.exe'
            fs = (HOST/'src/pc/fs/fs.c').read_text(encoding='utf-8')
            (OUT/'live_fs.c').write_text(patch_mounts(fs),encoding='utf-8')
            pad = (HOST/'src/game/game_init.c').read_text(encoding='utf-8')
            pad = once(pad, 'void read_controller_inputs(void) {',
                       '#include "route.h"\nvoid read_controller_inputs(void) {')
            pad = once(pad, '    run_demo_inputs();', '    run_demo_inputs();\n    route_pad();')
            (OUT/'route_pad.c').write_text(pad, encoding='utf-8')
            level = (HOST/'src/game/level_update.c').read_text(encoding='utf-8')
            level = once(level, '    initiate_delayed_warp();', '''    initiate_delayed_warp();
    extern int route_warp(void);
    extern int route_destination(void);
    if (sWarpDest.type == WARP_TYPE_NOT_WARPING && !gWarpTransition.isActive &&
        !sDelayedWarpOp && route_warp()) {
        if (route_destination() == LEVEL_BOB || route_destination() == LEVEL_JRB)
            initiate_warp(route_destination(), 1, 0x0A, 0);
        else if (gCurrLevelNum == LEVEL_CASTLE_GROUNDS)
            initiate_warp(LEVEL_CASTLE, 1, 0x1F, 0);
        else if (gCurrLevelNum == LEVEL_CASTLE)
            // 0x0A requests a course-completion dialog without a completed course.
            initiate_warp(LEVEL_CASTLE_COURTYARD, 1, 0x0B, 0);
        else
            initiate_warp(LEVEL_CASTLE_GROUNDS, 1, 0x04, 0);
        level_set_transition(12, NULL);
        play_transition(WARP_TRANSITION_FADE_INTO_COLOR, 12, 0, 0, 0);
    }''')
            (OUT/'route_level.c').write_text(level, encoding='utf-8')
        elif args.bridge:
            # Only shorten the idle wait before the first built-in demo.
            menu = (HOST/'src/menu/level_select_menu.c').read_text(encoding='utf-8')
            menu = once(menu, '#define PRESS_START_DEMO_TIMER 800', '#define PRESS_START_DEMO_TIMER 30')
            (OUT/'host_menu.c').write_text(menu, encoding='utf-8')
    subprocess.run([shell, '-c', init+command], env=env, cwd=HOST, check=True)


if __name__ == '__main__':
    main()
