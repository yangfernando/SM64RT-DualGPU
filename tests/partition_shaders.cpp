// Built by src/renderer/shaders/check_shaders.py from a disposable copy.
#include "partition.h"
#include <cstring>
#include <iostream>
#include <string>
#include "private/rt64_shader_hlsli.h"

namespace {
using uint = std::uint32_t;
struct { float y; } resolution;
uint mgpuWorkerRows, mgpuStripeRows, mgpuIsWorker, mgpuRowOffset;

#include "row.inc"

void verify(bool ok) {
    if (!ok) throw std::runtime_error("mismatch between shader and host partition");
}

void spatial(const mgpu::Partition &p) {
    const uint height = p.worker_rows + p.master_rows;
    resolution.y = float(height);
    mgpuWorkerRows = p.worker_rows;
    mgpuStripeRows = p.stripe_rows;
    for (mgpuIsWorker = 0; mgpuIsWorker <= 1; ++mgpuIsWorker) {
        const uint partial = mgpuIsWorker ? p.worker_rows : p.master_rows;
        mgpuRowOffset = p.global_y(0, mgpuIsWorker != 0u);
        for (uint y = 0; y < partial; ++y)
            verify(mgpuGlobalRow(y, partial) == p.global_y(y, mgpuIsWorker != 0));
        for (uint y = 0; y < height; ++y)
            verify(mgpuGlobalRow(y, height) == y);
    }
}

void sample_loop(uint diSamples, uint diReproject) {
    const uint maxSamples = (std::max)(diSamples, 1u);
    uint samples = maxSamples;
    #include "counts.inc"
    const bool expected = mgpuWorkerRows == 1080 && !diReproject && diSamples >= 2;
    verify(splitShadow == expected);
    float lShadowFactor = 0.f;
    float reference = 0.f;
    uint count = 0;
    while (samples > 0) {
        #include "owner.inc"
        const bool owner = !expected || mgpu::sample_partition(diSamples).worker_owns(samples)
            == (mgpuIsWorker != 0u);
        verify(takeShadow == owner);
        const float sampleShadowFactor = float(samples) / float(maxSamples);
        if (owner) {
            ++count;
            reference += sampleShadowFactor;
        }
        #include "visibility.inc"
        --samples;
    }
    verify(count == (expected ? localSamples : maxSamples));
    verify(std::abs(lShadowFactor - reference / float(count)) < 1e-5f);
}
} // namespace

int main() {
    // Ensure the shared C++ string contains the same helper as DirectRayGen.
    const std::string globals = INCLUDE_HLSLI(GlobalParamsHLSLI);
    verify(globals.find("cbuffer gParams") != std::string::npos);
    verify(globals.find("uint mgpuGlobalRow(") != std::string::npos);
    for (uint h : {2u, 3u, 64u, 65u, 127u, 129u, 1080u, 2160u, 4095u}) {
        for (uint s : {1u, 2u, 7u, 64u, 128u}) spatial(mgpu::striped_partition(h, s));
        for (double f : {0.25, 0.5, 0.75}) spatial(mgpu::fixed_partition(h, f));
        for (uint p : {20u, 25u, 35u}) spatial(mgpu::percent_partition(h, p, true));
        if (h >= 64) {
            mgpuWorkerRows = h / 3;
            mgpuStripeRows = 0;
            mgpuIsWorker = 1;
            mgpuRowOffset = h - mgpuWorkerRows;
            const uint tail = (mgpuWorkerRows + 6u) / 7u;
            const uint prefix = mgpuWorkerRows - tail;
            for (uint y=0; y<prefix; ++y) verify(mgpuGlobalRow(y,prefix) == mgpuRowOffset+y);
            for (uint y=0; y<tail; ++y) verify(mgpuGlobalRow(y,tail) == h-tail+y);
        }
    }
    resolution.y = 1080.f;
    mgpuStripeRows = 0;
    for (uint rows : {0u, 540u, 1080u}) {
        mgpuWorkerRows = rows;
        for (mgpuIsWorker = 0; mgpuIsWorker <= 1; ++mgpuIsWorker) {
            for (uint n = 0; n <= 256; ++n) {
                sample_loop(n, 0);
                sample_loop(n, 1);
            }
        }
    }
    std::cout << "CPU shader expression checks passed (no DXIL compilation)\n";
}
