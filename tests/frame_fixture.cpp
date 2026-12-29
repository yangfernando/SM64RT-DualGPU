#include "frame_metrics.h"
#include <cassert>
#include <fstream>
#include <string>

// Artificial clock ticks for format verification. No GPU is involved.
int main() {
    using namespace mgpu;
    assert(elapsed_ms(1000, 1300, 1000000) == 0.3);
    for (auto hz : {0, 1000}) {
        try {
            (void)elapsed_ms(500, hz == 0 ? 600 : 400, hz);
            return 1;
        } catch (const std::invalid_argument&) {}
    }
    for (std::string gpu : {"A", "B"}) {
        for (int repeat = 1; repeat <= 3; ++repeat) {
            std::ofstream file(gpu + std::to_string(repeat) + ".csv");
            CsvWriter writer(file);
            for (std::uint64_t i = 0; i < 1300; ++i) {
                double trace = elapsed_ms(0, gpu == "A" ? 20000 : 25000, 1000000);
                writer.append({i, i < 300 ? 100. : trace + 4 + repeat - 2, 1, 1, trace, 2});
            }
        }
    }
}
