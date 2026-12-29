#pragma once
#include <cstdint>

namespace bench {
struct Case {
    const char* name;
    unsigned width, height, rows;
};

// The decimal MB cases use one additional row as an overrun detector.
inline Case payload_case(unsigned mb, unsigned bytes) {
    const unsigned rows = mb * 1000000u / (2000u * bytes);
    return {mb == 16 ? "16MB" : mb == 32 ? "32MB" : mb == 64 ? "64MB" : "128MB",
            2000, rows + 1, rows};
}

constexpr Case images[] = {
    {"720p", 1280, 720, 360}, {"720p25", 1280, 720, 180}, {"720p75", 1280, 720, 540},
    {"odd", 1921, 1081, 541}, {"1080p", 1920, 1080, 540}, {"1440p", 2560, 1440, 720},
    {"1080p25", 1920, 1080, 270}, {"1080p75", 1920, 1080, 810},
    {"1440p25", 2560, 1440, 360}, {"1440p75", 2560, 1440, 1080},
    {"4k", 3840, 2160, 1080}, {"4k25", 3840, 2160, 540}, {"4k75", 3840, 2160, 1620},
    {"4kfull", 3840, 2160, 2160}
};

constexpr std::uint32_t guard = 0x5a5a5a5a;
// First row words expose frame, slot and row directly in a capture. The
// remainder varies with all coordinates, including subpixel word index.
inline std::uint32_t pattern(std::uint64_t serial, unsigned slot, unsigned y, unsigned word) {
    if (word == 0) return std::uint32_t(serial);
    if (word == 1) return std::uint32_t(serial >> 32);
    if (word == 2) return slot;
    if (word == 3) return y;
    if (word == 4) return (y & 1u) ? 0x3c003c00u : 0u; // static alternating stripe
    const auto tag = std::uint32_t(serial) ^ std::uint32_t(serial >> 32) ^ (slot << 28);
    return tag * 0x85ebca6bu + y * 0x9e3779b9u + word * 0x7f4a7c15u;
}
} // namespace bench
