#pragma once
#include <cstdio>
#include <cstdlib>
extern "C" struct DemoInput *gCurrDemoInput;

// Publish with the same ring slot and mutex as the CPU GameFrame.
struct TraceTag { unsigned tick, inLevel; int level, area; bool demo; LONGLONG logic; };
static TraceTag tags[MAX_RENDER_FRAMES];
static unsigned activeKey = 0, resetGI = 0;
static const bool liveHost = std::getenv("SM64RT_LIVE") != nullptr;
static const bool uncapped = liveHost && std::getenv("HOST_UNCAPPED");
static const unsigned tickLimit = std::getenv("HOST_TICKS") ? std::atoi(std::getenv("HOST_TICKS")) : 0;
// Capture-only test. Hold two unclaimed snapshots until the producer
// replaces them, without pausing or skipping either game update.
static const unsigned snapshotGap = liveHost && tickLimit && std::getenv("HOST_LOCKSTEP") &&
    std::getenv("HOST_SNAPSHOT_GAP") ? std::atoi(std::getenv("HOST_SNAPSHOT_GAP")) : 0;
static bool deferSnapshot(unsigned tick) {
    return snapshotGap && (tick == snapshotGap || tick == snapshotGap + 1);
}
static LONGLONG logicStart = 0;
static float renderAlpha = 1.f;
static bool traceClosed = false;
static constexpr UINT cycleBorderlessMessage = WM_APP + 74;

static void trace_frame(int index, int level, int area, bool demo) {
    static unsigned tick = 0, inLevel = 0;
    static int last = -1, lastArea = -1;
    bool playing = (liveHost || demo) && area > 0 && level > 0;
    if (!playing || lastArea != area || level != last) inLevel = 0;
    lastArea = area;
    last = level;
    tags[index] = {++tick, playing ? ++inLevel : 0, level, area, demo, logicStart};
    static const bool cycleBorderless = liveHost && tickLimit && std::getenv("HOST_CYCLE_BORDERLESS");
    if (cycleBorderless && (tick == 245 || tick == 300))
        PostMessage(RT64.hwnd, cycleBorderlessMessage, tick, 0);
}

static void trace_draw(int index, int sub, LARGE_INTEGER begin, LARGE_INTEGER end, int target) {
    static FILE *out = nullptr;
    static LONGLONG prev = 0;
    static unsigned frame = 0;
    static const char *path = std::getenv("HOST_TRACE");
    if (!path || traceClosed) return;
    if (!out) {
        out = std::fopen(path, "wb");
        if (!out) std::abort();
        std::fprintf(out, "frame,tick,in_level,level,area,demo,sub,target,width,height,static,dynamic,lights,interval_ms,draw_ms,key,reset,logic_ms,alpha\n");
    }
    const auto tag = tags[index];
    RECT rect{};
    GetClientRect(RT64.hwnd, &rect);
    const double scale = 1000.0 / RT64.Frequency.QuadPart;
    std::fprintf(out, "%u,%u,%u,%d,%d,%d,%d,%d,%ld,%ld,%d,%d,%d,%.6f,%.6f,%u,%u,%.6f,%.9g\n",
                 frame++, tag.tick, tag.inLevel, tag.level, tag.area, int(tag.demo), sub,
                 target, rect.right, rect.bottom, int(RT64.staticMeshesDrawn),
                 int(RT64.dynamicMeshesDrawn), int(RT64.renderLightCount),
                 prev ? (end.QuadPart - prev) * scale : 0, (end.QuadPart - begin.QuadPart) * scale,
                 activeKey, resetGI, tag.logic * scale, renderAlpha);
    prev = end.QuadPart;
    if (!(frame % 120)) std::fflush(out);
    static const bool cycle = liveHost && tickLimit && std::getenv("HOST_CYCLE_WINDOW");
    static unsigned shift = 0;
    if (cycle && shift < 2 && tag.tick >= 245 + shift * 55) {
        ++shift;
        PostMessage(RT64.hwnd, WM_APP + 73, 0, 0);
    }
    static const char *stop = std::getenv("HOST_TEST_STOP");
    const bool cancelled = liveHost && tickLimit && stop && !(frame % 30) &&
                           GetFileAttributesA(stop) != INVALID_FILE_ATTRIBUTES;
    if (liveHost ? (tickLimit && (tag.tick >= tickLimit || cancelled)) : tag.inLevel > 300) {
        traceClosed = true;
        std::fclose(out);
        PostMessage(RT64.hwnd, WM_CLOSE, 0, 0);
    }
}
