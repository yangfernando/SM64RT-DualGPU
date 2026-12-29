#pragma once
// Shared only by the instrumented Sample and DLL. Leave normal RT64 use opt-in.
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#include <cstdint>
#include <cstdlib>
#include <cstdio>
#include <string>
#include <stdexcept>
#include <vector>

namespace mgpu {
inline std::string option(const char* key, const char* fallback = "") {
    char value[2048]{};
    const DWORD n = GetEnvironmentVariableA(key, value, sizeof(value));
    if (n >= sizeof(value)) throw std::runtime_error(std::string("Oversized option: ") + key);
    return n ? value : fallback;
}
inline unsigned number(const char* key, unsigned fallback, unsigned lo, unsigned hi) {
    auto text = option(key);
    if (text.empty()) return fallback;
    char* end = nullptr;
    auto value = std::strtoul(text.c_str(), &end, 10);
    if (*end || value < lo || value > hi || text.front() == '-')
        throw std::runtime_error(std::string("Invalid option: ") + key);
    return static_cast<unsigned>(value);
}
inline std::string luid(LUID id) {
    char name[24];
    std::snprintf(name, sizeof(name), "%08lX-%08lX", static_cast<DWORD>(id.HighPart), id.LowPart);
    return name;
}
struct Config {
    const std::string path = option("SM64RT_RUN");
    const bool active = !path.empty();
    const bool host = active && number("SM64RT_HOST", 0, 0, 1) != 0;
    const bool live = host && number("SM64RT_LIVE", 0, 0, 1) != 0;
    const bool scaledWindow = live && number("SM64RT_SCALED_WINDOW", 0, 0, 1) != 0;
    const std::string mode = active ? option("SM64RT_MODE", "single") : "single";
    const bool dual = mode != "single";
    const std::string splitPass = active ? option("SM64RT_SPLIT_PASS", "di") : "di";
    const bool splitGI = splitPass == "gi";
    const std::string present = active ? option("SM64RT_PRESENT", "default") : "default";
    const std::string master = option("SM64RT_MASTER"), worker = option("SM64RT_WORKER");
    const unsigned frames = number("SM64RT_FRAMES", 1300, 1, 1000000);
    const unsigned width = number("SM64RT_WIDTH", 1280, 64, 7680);
    const unsigned height = number("SM64RT_HEIGHT", 720, 64, 4320);
    const unsigned di = number("SM64RT_DI", 4, 0, 32);
    const unsigned gi = number("SM64RT_GI", 2, 0, 32);
    const unsigned bounces = number("SM64RT_BOUNCES", 0, 0, 8);
    const bool glossy = live && number("SM64RT_GLOSSY", 0, 0, 1) != 0;
    const bool materialPT = active && number("SM64RT_MATERIAL_PT", 0, 0, 1) != 0;
    const bool mediumDebug = materialPT && number("SM64RT_MEDIUM_DEBUG", 0, 0, 1) != 0;
    const bool batchHistory = live && number("SM64RT_BATCH_HISTORY", 0, 0, 1) != 0;
    const unsigned reflections = number("SM64RT_REFLECTIONS", 2, 0, 32);
    const unsigned split = number("SM64RT_SPLIT", 50, 1, 99);
    const unsigned stripe = number("SM64RT_STRIPE", 64, 1, 4096);
    const unsigned segments = number("SM64RT_SEGMENTS", 1, 1, 4);
    const unsigned warmup = number("SM64RT_WARMUP", 0, 0, frames-1);
    const unsigned capture = number("SM64RT_CAPTURE_EVERY", 0, 0, frames);
    const unsigned captureStart = live && capture ? number("SM64RT_CAPTURE_START",capture,1,1200000) : 0;
    const bool packed = number("SM64RT_PACKED", 0, 0, 1) != 0;
    const bool roundGI = number("SM64RT_ROUND_GI", 0, 0, 1) != 0;
    const bool motion = number("SM64RT_MOTION", 0, 0, 1) != 0;
    const bool sweep = number("SM64RT_SWEEP", 0, 0, 1) != 0;
    const bool swing = number("SM64RT_SWING", 0, 0, 1) != 0;
    const bool localPrimary = number("SM64RT_LOCAL_PRIMARY", 0, 0, 1) != 0;
    const bool wide = number("SM64RT_WIDE", 0, 0, 1) != 0;
    const bool pose = number("SM64RT_POSE", 0, 0, 1) != 0;
    const bool fastRebalance = number("SM64RT_FAST_REBALANCE", 0, 0, 1) != 0;
    const bool stream = number("SM64RT_STREAM", 0, 0, 1) != 0;
    const bool directCopy = number("SM64RT_DIRECT_COPY", 0, 0, 1) != 0;
    const bool auditImport = number("SM64RT_AUDIT_IMPORT", 0, 0, 1) != 0;
    const bool auditPrimary = number("SM64RT_AUDIT_PRIMARY", 0, 0, 1) != 0;
    const bool auditRows = number("SM64RT_AUDIT_ROWS", 0, 0, 1) != 0;
    const bool auditPositions = number("SM64RT_AUDIT_POSITIONS", 0, 0, 1) != 0;
    const bool auditHistory = number("SM64RT_AUDIT_HISTORY", 0, 0, 1) != 0;
    const bool auditEntryHistory = number("SM64RT_AUDIT_ENTRY_HISTORY", 0, 0, 1) != 0;
    const bool auditDevices = number("SM64RT_AUDIT_DEVICES", 0, 0, 1) != 0;
    const bool auditSlots = number("SM64RT_AUDIT_SLOTS", 0, 0, 1) != 0;
    const bool auditCamera = number("SM64RT_AUDIT_CAMERA", 0, 0, 1) != 0;
    const bool levelCamera = number("SM64RT_LEVEL_CAMERA", 0, 0, 1) != 0;
    const bool auditFilter = number("SM64RT_AUDIT_FILTER", 0, 0, 1) != 0;
    const bool auditHealth = number("SM64RT_AUDIT_HEALTH", 0, 0, 1) != 0;
    const bool denoise = number("SM64RT_DENOISE", 0, 0, 1) != 0;
    std::vector<unsigned> captureSplits;
    Config() {
        if (!active) return;
        const auto splits = option("SM64RT_CAPTURE_SPLITS");
        if (!splits.empty()) {
            if (host || mode != "adaptive" || !splitGI || capture != 1 || segments != 4 ||
                pose || frames > 128 || splits.back() == ',')
                throw std::runtime_error("Row replay requires a short Sample GI capture");
            const auto margin = (height + 19u) / 20u;
            size_t pos = 0;
            while (pos < splits.size()) {
                const auto end = splits.find(',', pos);
                const auto token = splits.substr(pos, end - pos);
                if (token.empty() || token.size() > 4 || token.find_first_not_of("0123456789") != std::string::npos)
                    throw std::runtime_error("Invalid capture split");
                const unsigned row = static_cast<unsigned>(std::stoul(token));
                if (row < margin || row > height - margin)
                    throw std::runtime_error("Capture split outside 5-95 percent");
                captureSplits.push_back(row);
                if (end == std::string::npos) break;
                pos = end + 1;
            }
            if (captureSplits.size() != frames)
                throw std::runtime_error("Need a capture split for each frame including warmup");
        }
        if (fastRebalance && (!live || mode != "adaptive" || !wide || !pose || !stream ||
                              bounces < 2 || gi < 4 || option("HOST_TRACE").empty() ||
                              (capture ? option("HOST_LOCKSTEP") != "1" : option("HOST_FIXED_WORK") != "1")))
            throw std::runtime_error("Fast rebalance requires a scripted adaptive path test");
        if (roundGI && (!splitGI || !packed))
            throw std::runtime_error("GI rounding requires packed GI");
        if (host && (!splitGI || (dual && mode != "bottom" && mode != "adaptive" &&
                                  !(live && (mode == "sample" || mode == "stripe")))))
            throw std::runtime_error("Unsupported host GI mode");
        if (present != "default" && present != "tearing" && present != "off")
            throw std::runtime_error("Invalid SM64RT_PRESENT");
        if (splitPass != "di" && !splitGI) throw std::runtime_error("Invalid SM64RT_SPLIT_PASS");
        if (splitGI && (!gi || (denoise && !live)))
            throw std::runtime_error("GI requires samples and a live host for denoising");
        if (splitGI && packed && (!live || !bounces || stream || auditImport ||
                (mode != "bottom" && mode != "stripe") || option("HOST_TRACE").empty() ||
                (capture ? option("HOST_LOCKSTEP") != "1" : option("HOST_FIXED_WORK") != "1")))
            throw std::runtime_error("Packed GI requires a fixed spatial path capture or throughput test");
        if (bounces && !splitGI) throw std::runtime_error("Path GI needs GI scheduling");
        if (glossy && !bounces) throw std::runtime_error("Glossy transport requires path GI");
        if (materialPT && (!bounces || glossy || (host && !live)))
            throw std::runtime_error("Material PT requires path GI without the legacy glossy option");
        if (batchHistory && (!splitGI || dual || bounces || !denoise || !capture ||
                             option("HOST_TRACE").empty() || option("HOST_LOCKSTEP") != "1"))
            throw std::runtime_error("Batch history reference requires a single legacy GI capture");
        if (auditHealth && (!live || capture || option("HOST_REALTIME")!="1" ||
                            option("HOST_TRACE").empty() || option("HOST_LOGIC_TRACE").empty()))
            throw std::runtime_error("Health trace requires a scripted real-time run");
        if (auditFilter && (!live || !bounces || !denoise || !capture || packed ||
                            option("HOST_TRACE").empty() || option("HOST_LOCKSTEP") != "1"))
            throw std::runtime_error("Filter audit requires a scripted unpacked path capture");
        if (levelCamera && (!auditCamera || !auditPrimary || mode != "bottom" || localPrimary || !captureStart))
            throw std::runtime_error("Horizontal control requires a full-height Primary camera audit");
        const bool scriptedTrace = live && !capture && !option("HOST_TRACE").empty() &&
                                   !option("HOST_TICKS").empty() && option("HOST_REALTIME").empty() &&
                                   option("HOST_FIXED_WORK").empty();
        const bool cappedTrace = scriptedTrace && option("HOST_UNCAPPED").empty();
        const bool uncappedTrace = scriptedTrace && option("HOST_UNCAPPED")=="1";
        if (auditCamera && !auditDevices && !(mode == "adaptive" && (auditHealth || cappedTrace || uncappedTrace)))
            throw std::runtime_error("Camera trace requires a device audit or scripted adaptive dual GPU trace");
        if (auditEntryHistory && (!cappedTrace || !auditCamera || mode != "adaptive" ||
                                  !bounces || !denoise || packed || width != 1280 || height != 720))
            throw std::runtime_error("Entry history requires a capped 720p adaptive dual camera test");
        if (auditSlots && (!auditDevices || option("HOST_BINDING_TRACE").empty()))
            throw std::runtime_error("DXR slots require device and binding traces");
        if (auditDevices && (!live || !dual || !capture || option("HOST_RESOURCE_TRACE").empty() ||
                             option("HOST_TRACE").empty() || option("HOST_LOCKSTEP") != "1"))
            throw std::runtime_error("Device audit requires a scripted dual GPU resource capture");
        if (auditHistory && (!live || mode != "adaptive" || !bounces || !denoise || capture != 1 ||
                             packed || option("HOST_TRACE").empty() || option("HOST_LOCKSTEP") != "1"))
            throw std::runtime_error("History audit requires an adaptive lockstep path capture");
        if (auditPositions && !auditRows)
            throw std::runtime_error("Position capture requires a Sample row audit");
        if (auditRows && (host || mode != "adaptive" || !splitGI || capture != 1 ||
                          packed || frames-warmup > 12))
            throw std::runtime_error("Row audit requires a short Sample adaptive GI capture");
        if (auditPrimary && (!live || !dual || !capture || packed ||
                             option("HOST_TRACE").empty() || option("HOST_LOCKSTEP") != "1"))
            throw std::runtime_error("Primary audit requires a scripted dual GPU capture");
        if (auditImport && (!live || !dual || !bounces || !capture || packed ||
                            option("HOST_TRACE").empty() || option("HOST_LOCKSTEP") != "1"))
            throw std::runtime_error("Import audit requires a scripted dual GPU path capture");
        if (master.empty() || (dual && (worker.empty() || _stricmp(worker.c_str(), master.c_str()) == 0)))
            throw std::runtime_error("Specify distinct adapter LUIDs");
        if ((mode == "adaptive" || localPrimary) && (!splitGI || (mode != "adaptive" && mode != "bottom")))
            throw std::runtime_error("Adaptive or local Primary requires a bottom GI split");
        if (sweep + swing + motion > 1) throw std::runtime_error("Choose only one camera path");
        if (wide && mode != "adaptive") throw std::runtime_error("Wide steps require adaptive GI");
        if (directCopy && (!live || mode != "bottom" || stream || option("HOST_TRACE").empty()))
            throw std::runtime_error("DIRECT copies require a scripted bottom GI comparison");
        if ((pose || stream) && (!wide || !localPrimary || segments != 4))
            throw std::runtime_error("Pose and streaming need four-segment adaptive GI with local Primary");
        if (dual && mode != "fixed" && mode != "bottom" && mode != "adaptive" && mode != "dynamic" && mode != "stripe" && mode != "sample")
            throw std::runtime_error("Invalid SM64RT_MODE");
        if (mode == "sample" && (splitGI ? (!live || !bounces || gi < 2 || di != 1) : di < 2))
            throw std::runtime_error("Sample split needs DI >= 2 or live PT with GI >= 2 and DI 1");
        if (!dual && packed) throw std::runtime_error("Packing requires dual mode");
    }
};
inline const Config& config() {
    static const Config cfg;
    return cfg;
}
inline bool creating_worker() {
    return config().dual && option("SM64RT_ROLE") == "worker";
}
}
