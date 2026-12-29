#pragma once
#include <array>
#include <cstdint>
#include <stdexcept>

namespace mgpu {
namespace transfer_detail {

constexpr unsigned slot_count = 3;
constexpr unsigned max_segments = 4;
constexpr std::uint64_t removed = UINT64_MAX;

struct Region {
    unsigned first, count;
};

struct Layout {
    unsigned width, height, bytes_per_pixel, segments;

    Layout(unsigned w, unsigned h, unsigned bytes = 8, unsigned pieces = 1)
        : width(w), height(h), bytes_per_pixel(bytes), segments(pieces) {
        if (width == 0 || height == 0 || width > 16384 || height > 16384 ||
            (bytes != 8 && bytes != 4) || pieces < 1 || pieces > max_segments)
            throw std::invalid_argument("invalid transfer dimensions, pixel size or segment count");
    }

    unsigned parts(unsigned rows) const {
        if (rows == 0 || rows > height)
            throw std::invalid_argument("invalid packed row count");
        return rows < segments ? rows : segments;
    }

    Region region(unsigned rows, unsigned i) const {
        const auto n = parts(rows);
        if (i >= n) throw std::out_of_range("invalid segment index");
        const auto first = i * rows / n;
        return {first, (i + 1) * rows / n - first};
    }

    unsigned segment_rows() const { return (height + segments - 1) / segments; }
    // Reserve the final segment for the second GI dispatch. Keep the
    // first three pieces within their preallocated cross-adapter buffers.
    unsigned tail(unsigned rows) const {
        if (segments != 4 || parts(rows) != 4) return 0;
        const unsigned cap = segment_rows() * 3;
        const unsigned target = (rows + 6) / 7;
        return rows > cap + target ? rows - cap : target;
    }
    Region stream_region(unsigned rows, unsigned i) const {
        const unsigned last = tail(rows);
        if (!last || i >= 4) throw std::invalid_argument("invalid streamed GI split");
        const auto prefix = rows - last;
        if (i == 3) return {prefix, last};
        const auto first = i * prefix / 3;
        return {first, (i + 1) * prefix / 3 - first};
    }
    std::uint64_t payload(unsigned rows) const {
        parts(rows);
        return std::uint64_t(width) * bytes_per_pixel * rows;
    }
};

// Tracks submission order only. GPU ownership is enforced separately by fences.
// The public serial may skip values, e.g. after a scene switch.
class Ring {
    enum class Phase { Free, Sent, Received, Released };
    struct Entry {
        std::uint64_t serial = 0;
        Phase phase = Phase::Free;
    };
    std::array<Entry, slot_count> entries_{};
    std::uint64_t last_ = 0;

    void advance(std::uint64_t serial, Phase from, Phase to) {
        auto& current = entries_[index(serial)];
        if (current.serial != serial || current.phase != from)
            throw std::logic_error("wrong frame or duplicate transfer operation");
        for (const auto& other : entries_)
            if (other.phase == from && other.serial < serial)
                throw std::logic_error("out-of-order transfer operation");
        current.phase = to;
    }

public:
    static unsigned index(std::uint64_t serial) {
        if (!serial || serial == removed) throw std::invalid_argument("reserved fence value");
        return unsigned((serial - 1) % slot_count);
    }

    std::uint64_t send(std::uint64_t serial) {
        auto& current = entries_[index(serial)];
        if (serial <= last_ || (current.phase != Phase::Free && current.phase != Phase::Released))
            throw std::logic_error("non-increasing serial or unreleased transfer slot");
        const auto previous = current.serial;
        current = {serial, Phase::Sent};
        last_ = serial;
        return previous;
    }

    void receive(std::uint64_t serial) { advance(serial, Phase::Sent, Phase::Received); }
    void release(std::uint64_t serial) { advance(serial, Phase::Received, Phase::Released); }
    bool matches(std::uint64_t serial) const { return entries_[index(serial)].serial == serial; }
};

// Raw timestamp counters on two adapters have unrelated origins. Subtract
// integers before converting to double. Missing or invalid calibrations map to 0.
inline std::uint64_t calibrated_qpc(std::uint64_t tick, std::uint64_t gpu_base,
                                    std::uint64_t cpu_base, std::uint64_t gpu_hz,
                                    std::uint64_t cpu_hz) {
    if (!gpu_hz || !cpu_hz || !cpu_base) return 0;
    const auto distance = tick >= gpu_base ? tick - gpu_base : gpu_base - tick;
    const double delta = double(distance) * double(cpu_hz) / double(gpu_hz);
    if (delta >= double(UINT64_MAX)) return 0;
    const auto offset = std::uint64_t(delta + 0.5);
    if (tick >= gpu_base)
        return offset < UINT64_MAX - cpu_base ? cpu_base + offset : 0;
    return offset < cpu_base ? cpu_base - offset : 0;
}

} // namespace transfer_detail
} // namespace mgpu
