#pragma once
#include <condition_variable>
#include <mutex>

// Main thread owns the 30 Hz game clock. Render throughput never advances it.
// Deadlines use an absolute QPC origin to avoid adding sleep overshoot every tick.
namespace pacing {
static std::condition_variable consumed;
static LONGLONG origin = 0, steps = 0;
static unsigned iterations = 0;
// Benchmark only: exactly one fully interpolated render per update. No
// real-time deadlines, but retain the same producer/consumer backpressure.
static const bool fixedWork = uncapped && tickLimit && std::getenv("HOST_FIXED_WORK");
static const bool realtime = uncapped && !fixedWork && std::getenv("HOST_REALTIME");
static const bool latest = realtime || snapshotGap;
// All mailbox operations hold renderFrameIndexMutex. A stalled GPU owns
// two immutable slots. The producer alternates between the other two,
// replacing only snapshots that have not yet been claimed for drawing.
static int current = MAX_RENDER_FRAMES - 1, previous = -1;
static bool discontinuity = false;
static void publishLatest() {
    RT64.GPUFrameIndex = RT64.CPUFrameIndex;
    do {
        RT64.CPUFrameIndex = (RT64.CPUFrameIndex + 1) % MAX_RENDER_FRAMES;
    } while (RT64.CPUFrameIndex == current || RT64.CPUFrameIndex == previous);
}
static void acquireLatest(int frame, int& prev) {
    if (frame < 0) { prev = -1; return; }
    previous = current;
    current = frame;
    prev = previous;
    discontinuity = tags[current].tick != tags[previous].tick + 1;
}
static void recordLogic(const TraceTag& t) {
    static const char *path = std::getenv("HOST_LOGIC_TRACE");
    if (!latest || !path) return;
    static FILE *fp = nullptr;
    if (!fp) {
        fp = std::fopen(path,"wb");
        if (!fp) std::abort();
        std::fprintf(fp,"tick,logic_ms,level,area,in_level\n");
    }
    std::fprintf(fp,"%u,%.6f,%d,%d,%u\n", t.tick, t.logic*1000.0/RT64.Frequency.QuadPart,
                 t.level,t.area,t.inLevel);
    if (t.tick % 120 == 0 || t.tick == tickLimit) std::fflush(fp);
}
static bool waitingForClose() {
    return (uncapped || snapshotGap) && tickLimit && iterations >= tickLimit;
}
static void beginLogic(LONGLONG now) {
    logicStart = now;
    ++iterations;
    if (!origin) origin = now;
}
static void endLogic(bool ran) {
    if (!ran) {
        origin = steps = 0;
        Sleep(1);
        return;
    }
    if (fixedWork) return;
    const auto hz = RT64.Frequency.QuadPart;
    const auto deadline = origin + (++steps * hz) / 30;
    LARGE_INTEGER now;
    QueryPerformanceCounter(&now);
    // Never replay seconds of work after suspension or a debugger stop.
    if (now.QuadPart - deadline > hz / 4) {
        origin = steps = 0;
        return;
    }
    while (now.QuadPart < deadline) {
        const auto ms = (deadline - now.QuadPart) * 1000 / hz;
        if (ms > 1) Sleep(DWORD(ms-1));
        else YieldProcessor();
        QueryPerformanceCounter(&now);
    }
}

// One queued update, one being written, and two immutable interpolation endpoints.
static_assert(MAX_RENDER_FRAMES >= 4, "Need four frame slots");
static void beforePublish(std::unique_lock<std::mutex>& lock) {
    consumed.wait(lock, [] { return RT64.GPUFrameIndex < 0 || !RT64.renderThreadRunning; });
}
static bool more() {
    if (fixedWork) return false;
    if (traceClosed || !RT64.renderThreadRunning || RT64.pauseMode || renderAlpha >= 1.f)
        return false;
    const std::lock_guard<std::mutex> lock(RT64.renderFrameIndexMutex);
    return RT64.GPUFrameIndex < 0;
}
static float cappedSample(const TraceTag& tag, unsigned sub, float weight) {
    // Keep the requested presentation cadence, but never blend a new
    // room with a loading screen, even if later subframes are skipped.
    return tag.inLevel == 1 ? 1.f : (sub + 1) * weight;
}
static float sample(const TraceTag& tag, LONGLONG now) {
    // A loading screen or a different room has no valid interpolation
    // endpoint for the first update of this visit, even on adjacent ticks.
    if (fixedWork || tag.inLevel == 1 || (realtime && discontinuity)) return 1.f;
    const double t = (now - tag.logic) * 30.0 / RT64.Frequency.QuadPart;
    return t <= 0.0 ? 0.f : t >= 1.0 ? 1.f : float(t);
}
static double delta(LONGLONG now) {
    if (fixedWork) return 1000.0 / 30.0;
    static LONGLONG prior = 0;
    const double elapsed = (now - prior) * 1000.0 / RT64.Frequency.QuadPart;
    const bool valid = prior && elapsed > 0 && elapsed < 250;
    prior = now;
    return valid ? elapsed : 1000.0 / 30.0;
}
}
