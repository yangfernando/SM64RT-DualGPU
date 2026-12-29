#pragma once
#include <cstdint>
#include <iomanip>
#include <limits>
#include <locale>
#include <ostream>
#include <stdexcept>

namespace mgpu {
// Only subtract tick values from the same queue and the same frame.
inline double elapsed_ms(std::uint64_t begin, std::uint64_t end, std::uint64_t frequency) {
    if (frequency == 0 || end < begin)
        throw std::invalid_argument("invalid timestamp interval");
    return static_cast<double>(end - begin) * 1000.0 / static_cast<double>(frequency);
}

// frame_ms is the interval between consecutive frame completions on the host.
// GPU durations describe the recorded frame, not necessarily additive to frame_ms.
struct FrameMetrics {
    std::uint64_t frame;
    double frame_ms, bvh_ms, primary_ms, trace_ms, post_ms;
};

class CsvWriter {
    std::ostream& out;
public:
    explicit CsvWriter(std::ostream& stream) : out(stream) {
        out.imbue(std::locale::classic());
        out << std::setprecision(std::numeric_limits<double>::max_digits10);
        out << "frame,frame_ms,bvh_ms,primary_ms,trace_ms,post_ms\n";
    }

    void append(const FrameMetrics& sample) {
        out << sample.frame << ',' << sample.frame_ms << ',' << sample.bvh_ms << ','
            << sample.primary_ms << ',' << sample.trace_ms << ',' << sample.post_ms << '\n';
        if (!out) throw std::runtime_error("cannot write frame metrics");
    }
};
}
