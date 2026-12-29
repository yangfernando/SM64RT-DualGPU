#include "gi_scheduler.h"

#include <array>
#include <chrono>
#include <cstdlib>
#include <iostream>
#include <limits>
#include <random>
#include <string>

namespace {
using u32 = std::uint32_t;
using u64 = std::uint64_t;
using namespace mgpu;

// Never use assert for acceptance tests. The Release build also runs these.
#define CHECK(c) do { if (!(c)) throw std::runtime_error( \
    "line " + std::to_string(__LINE__) + ": " #c); } while (false)

template <class Exception = std::invalid_argument, class F>
void rejects(F fn) {
    try {
        fn();
    } catch (const Exception &) {
        return;
    }
    throw std::runtime_error("invalid input was accepted");
}

void scheduler_adapter() {
    // Export recovers one frame earlier. Compare against one complete
    // sample, and do not reuse that sample after the correction.
    for (bool reset : {false,true}) {
        GIScheduler recovery(true,true,8,8,true);
        for (int i=0; i<24; ++i) recovery.idle();
        recovery.begin(2160,0,1,1);
        recovery.finish(32,27,24,20,4,8000000);
        recovery.begin(2160,0,1,1);
        recovery.finish(30,18,24,12,.3,8000000);
        CHECK(!recovery.recovered());
        if (reset) recovery.resetCamera(true);
        recovery.begin(2160,0,1,1);
        recovery.finish(30,8,24,6,.45,12000000);
        CHECK(recovery.recovered()!=reset);
        recovery.begin(2160,0,1,1);
        recovery.finish(30,8,24,6,.45,12000000);
        CHECK(!recovery.recovered());
    }
    // Same tile size. Only a joint improvement in both rates and a large
    // master delay can widen the next step from 16% to 36% of the image.
    for (int scenario=0; scenario<8; ++scenario) {
        GIScheduler recovery(true, true, 8, 8, scenario!=1);
        for (int i=0; i<24; ++i) recovery.idle();
        CHECK(recovery.begin(2160,0,1,1).worker_rows==259);
        recovery.finish(50,40,25,20,4,8000000);
        CHECK(!recovery.recovered());
        if (scenario==5) recovery.resetCamera(true);
        const auto tile=recovery.begin(2160,scenario==6 ? .3 : 0,1,1);
        CHECK(tile.worker_rows==259);
        recovery.finish(32,scenario==4 ? 17 : 7,25,scenario==2 ? 11 : 4,
                        scenario==3 ? 2 : .4,scenario==7 ? 1000000 : 8000000);
        CHECK(recovery.recovered()==(scenario==0));
        auto next=recovery.begin(2160,scenario==6 ? .3 : 0,1,1);
        CHECK(next.worker_rows+next.master_rows==2160);
        if (scenario==0) CHECK(next.worker_rows==1036);
        else CHECK(next.worker_rows<=604);
        recovery.finish(22,22,17,17,1,32000000);
        CHECK(!recovery.recovered());
    }
    // At low transfer rates a second probe is available. If it is balanced,
    // don't double worker coverage on the very next frame.
    for (double worker : {10., 14., 18.}) {
        GIScheduler resume(true, true, 4, 4);
        for (int i = 0; i < 24; ++i) resume.idle();
        CHECK(resume.begin(2160, 0, 1, 1).worker_rows == 259);
        resume.finish(60, 55, 32, 29, 4, 8000000);
        CHECK(resume.begin(2160, 0, 1, 1).worker_rows == 259);
        resume.finish(14, worker, 10, 8, 4, 8000000);
        auto rows = resume.begin(2160, 0, 1, 1).worker_rows;
        CHECK(worker < 14 ? rows > 259 : worker > 14 ? rows < 259 : rows == 259);
        resume.finish(14, 14, 10, 8, 4, 8000000);
        resume.resetCamera();
        CHECK(resume.begin(2160, 0, 1, 1).worker_rows == 540);
    }
    // Simulate a renderer with a 10 ms movable pass, 1 ms primary-only
    // overhead and 2 ms import cost. Balance is at 45% worker coverage.
    GIScheduler planner(true, true, 4, 8);
    for (unsigned h : {1080u, 2160u, 721u}) {
        planner.resetCamera();
        for (int i = 0; i < 24; ++i) planner.idle();
        auto cold = planner.begin(h, 0, 1, 1);
        CHECK(cold.worker_rows == percent_partition(h, 12, true).worker_rows);
        planner.finish(7, 2, 6, 1, 1, 9000000);
        double fraction = 0;
        for (int frame = 0; frame < 60; ++frame) {
            auto tile = planner.begin(h, 0, 1, 1);
            CHECK(tile.master_rows + tile.worker_rows == h);
            fraction = double(tile.worker_rows) / h;
            if (!frame) CHECK(std::abs(fraction - .25) < .001);
            const double a = 10 * (1 - fraction), b = 10 * fraction;
            planner.finish(a + 1, b + 2, a, b, 2, 10000000);
        }
        CHECK(std::abs(fraction - .45) < .01);
        planner.resetCamera(true);
        auto resumed = planner.begin(h, -.15, .99, 1);
        CHECK(!planner.pose.cut && planner.pose.rows == 0);
        CHECK(std::abs(double(resumed.worker_rows) / h - .45) < .01);
        planner.finish(6, 6, 5, 4, 2, 10000000);
        planner.begin(h, .22, .97, 1);
        CHECK(planner.pose.cut && planner.pose.rows > 0);
        planner.finish(6, 6, 5, 4, 2, 10000000);
        planner.resetCamera();
        planner.begin(h, -.22, .97, 1);
        CHECK(!planner.pose.cut && planner.pose.rows == 0);
        planner.finish(6, 6, 5, 4, 2, 10000000);
    }
}

void boundaries() {
    rejects([] { fixed_partition(0); });
    rejects([] { fixed_partition(1); });
    rejects([] { fixed_partition(100, 0.5, 0); });
    rejects([] { striped_partition(1, 64); });
    rejects([] { striped_partition(100, 0); });
    rejects([] { DynamicPartition{}.plan(0); });
    rejects([] { sample_partition(0); });
    rejects([] { sample_partition(1); });
    for (double bad : {-1., 0., 1., 1.5, std::nan(""), std::numeric_limits<double>::infinity()})
        rejects([bad] { fixed_partition(1080, bad); });
    rejects<std::out_of_range>([] { fixed_partition(5).global_y(3, true); });
    rejects<std::out_of_range>([] { fixed_partition(5).global_y(2, false); });
    rejects<std::out_of_range>([] { sample_partition(3).worker_owns(0); });
    rejects<std::out_of_range>([] { sample_partition(3).worker_owns(4); });

    CHECK(fixed_partition(5).worker_rows == 3);
    CHECK(percent_partition(90, 35, false).worker_rows == 32);
    CHECK(percent_partition(90, 35, true).global_y(0, true) == 58);
    rejects([] { percent_partition(1, 25, true); });
    rejects([] { percent_partition(100, 100, false); });
    CHECK(fixed_partition(2, 0.01, 8).worker_rows == 1);
    CHECK(fixed_partition(2, 0.99, 8).worker_rows == 1);
    CHECK(fixed_partition(1080, 0.25).worker_rows == 270);
    CHECK(fixed_partition(1080, 0.75).worker_rows == 810);
    CHECK(fixed_partition(1080, 0.5, 8).worker_rows == 544);
    CHECK(striped_partition(64, 64).stripe_rows == 0);
    CHECK(striped_partition(65, 64).master_rows == 1);
    CHECK(striped_partition(129, 64).worker_spans.back().rows == 1);

    // Check overflow behavior without allocating these hypothetical images.
    const u32 high = (std::numeric_limits<u32>::max)();
    CHECK(fixed_partition(high, 0.5, high).worker_rows == 2147483648u);
    CHECK(DynamicPartition{}.plan(high).worker_rows == 2147483648u);
    const auto p = striped_partition(high, high - 1);
    CHECK(p.worker_spans.size() == 1 && p.global_y(0, false) == high - 1);
    const auto s = sample_partition(high);
    CHECK(s.worker_samples == 2147483648u && s.worker_owns(high));
    CHECK(s.merge(1., 1.) == 1.);
}

// Walk screen rows in order and independently derive their ownership. This
// checks both dispatch mappings plus every source and destination of Copy*.
void rows(const Partition &p, u32 height) {
    CHECK(p.worker_rows && p.master_rows && p.worker_rows + p.master_rows == height);
    u32 w = 0, m = 0;
    for (u32 y = 0; y < height; ++y) {
        const bool worker = p.stripe_rows ? (y / p.stripe_rows) % 2 == 0 :
            (p.worker_spans.front().global_y ? y >= p.master_rows : y < p.worker_rows);
        CHECK(p.global_y(worker ? w++ : m++, worker) == y);
    }
    CHECK(w == p.worker_rows && m == p.master_rows);
    u32 packed = 0;
    for (auto span : p.worker_spans) {
        CHECK(span.rows && span.packed_y == packed && span.global_y + span.rows <= height);
        for (u32 i = 0; i < span.rows; ++i)
            CHECK(p.global_y(packed + i, true) == span.global_y + i);
        packed += span.rows;
    }
    CHECK(packed == p.worker_rows);
}

// Synthetic signature contains the full-resolution projection, frame ID
// and linear shadow RNG index. A blank background still writes a signature.
u64 signature(u32 w, u32 h, u32 x, u32 y, u32 frame) {
    const u32 seed = x + w * y;
    const u32 background = (seed + frame) % 7 == 0;
    return (u64(frame) << 48) | (u64(h) << 33) | (u64(background) << 32) | seed;
}

void image(const Partition &p, u32 width, u32 height, u32 frame) {
    const auto sentinel = (std::numeric_limits<u64>::max)();
    std::vector<u64> master(width * height, sentinel), worker(width * p.worker_rows, sentinel);
    for (const bool remote : {false, true}) {
        auto &target = remote ? worker : master;
        for (u32 y = 0; y < (remote ? p.worker_rows : p.master_rows); ++y) {
            const u32 global = p.global_y(y, remote);
            const u32 out = remote ? y : global;
            for (u32 x = 0; x < width; ++x) {
                auto &pixel = target.at(out * width + x);
                CHECK(pixel == sentinel);
                pixel = signature(width, height, x, global, frame);
            }
        }
    }
    for (const auto &span : p.worker_spans) {
        for (u32 offset = 0; offset < span.rows * width; ++offset) {
            auto &dst = master.at(span.global_y * width + offset);
            CHECK(dst == sentinel);
            dst = worker.at(span.packed_y * width + offset);
        }
    }
    for (u32 y = 0; y < height; ++y)
        for (u32 x = 0; x < width; ++x)
            CHECK(master[y * width + x] == signature(width, height, x, y, frame));
}

void spatial() {
    for (u32 h = 2; h <= 257; ++h) {
        rows(percent_partition(h, 25, true), h);
        image(percent_partition(h, 35, true), 17, h, 5);
        for (u32 step : {1u, 2u, 7u, 8u, 16u, 64u, 128u, 257u}) {
            rows(striped_partition(h, step), h);
            for (double f : {0.01, 0.25, 0.5, 0.75, 0.99}) {
                const auto p = fixed_partition(h, f, step);
                CHECK(step >= h || p.worker_rows % step == 0);
                rows(p, h);
            }
        }
    }
    image(fixed_partition(2), 1, 2, 1);
    image(striped_partition(129, 64), 641, 129, 2);
    image(striped_partition(1079, 128), 1919, 1079, 3);
    image(fixed_partition(1080, 0.25), 1920, 1080, 4);
    image(striped_partition(2160, 64), 3840, 2160, 5);
}

void adaptive_gi() {
    // A cut swaps the cost of the same number of rows. The controller must
    // converge on equal completion times including a fixed transfer cost.
    AdaptiveGI paths(true, true);
    for (double rate : {.020, .033, .013, .020}) {
        for (int i=0; i<36; ++i) {
            const auto part = paths.plan(2160);
            const double a = .02 * part.master_rows, b = rate * part.worker_rows;
            CHECK(paths.observe(a + 1., b + 3., b, a));
            const auto next = paths.plan(2160);
            CHECK(next.worker_rows >= 108 && next.worker_rows <= 2052);
            CHECK(std::abs(double(next.worker_rows)-part.worker_rows) <= 345);
        }
        const auto p = paths.plan(2160);
        CHECK(std::abs(.02*p.master_rows - rate*p.worker_rows - 2.) < .18);
    }
    CameraMotion camera;
    constexpr double fov = 0.78539816;
    CHECK(camera.advance(0.,1.,fov,2160).rows==0);
    auto turn = camera.advance(.065,1.,fov,2160);
    CHECK(turn.cut && turn.rows > 135 && turn.rows < 145);
    CHECK(camera.advance(.065,1.,fov,2160).rows==0);
    CHECK(camera.advance(-.065,1.,fov,2160).rows < -270);
    CHECK(camera.advance(std::nan(""),1.,fov,2160).rows==0);
    CHECK(camera.advance(.1,1.,fov,2160).rows==0);
    AdaptiveGI pose(true,true);
    CHECK(pose.plan(2160).worker_rows==540);
    CHECK(pose.plan(2160,-300).worker_rows==240);
    CHECK(pose.plan(2160,-300).worker_rows==108);
    AdaptiveGI g;
    rejects([&] { g.plan(0); });
    CHECK(!g.observe(1,1,1));
    CHECK(g.plan(2160).worker_rows == 540);
    CHECK(!g.observe(2., 1., 0.) && !g.observe(std::nan(""), 1., 1.));
    CHECK(g.observe(12., 12.04, 10.) && g.plan(2160).worker_rows == 540);
    CHECK(g.observe(20., 5., 4.) && g.plan(2160).worker_rows == 583);
    CHECK(g.observe(5., 20., 12.) && g.plan(2160).worker_rows == 540);
    for (unsigned target : {355u, 736u, 440u, 540u}) {
        for (int f=0; f<12; ++f) {
            const auto part = g.plan(2160);
            const double delta = (target - double(part.worker_rows)) * .02;
            CHECK(part.global_y(0,true) == part.master_rows);
            CHECK(g.observe(16.+delta, 16.-delta, .02*part.worker_rows));
            CHECK(std::abs(double(part.worker_rows)-g.plan(2160).worker_rows) <= 43);
        }
        CHECK(std::abs(double(g.plan(2160).worker_rows)-target) <= 3);
    }
    for (unsigned i=0; i<100; ++i) g.observe(1, 50, 20);
    CHECK(g.plan(2160).worker_rows == 324);
    for (unsigned i=0; i<100; ++i) g.observe(50, 1, 1);
    CHECK(g.plan(2160).worker_rows == 1836);
    CHECK(g.plan(721).worker_rows == 180);
    AdaptiveGI fast(true);
    CHECK(fast.plan(2160).worker_rows == 540);
    CHECK(fast.observe(5, 20, 10) && fast.plan(2160).worker_rows == 195);
    CHECK(fast.observe(10, 11, 1) && fast.plan(2160).worker_rows == 152);
    CHECK(fast.observe(1, 25, 4) && fast.plan(2160).worker_rows == 108);
    CHECK(fast.observe(18, 3, 1) && fast.plan(2160).worker_rows == 453);
    CHECK(fast.observe(12, 12, 10) && fast.plan(2160).worker_rows == 453);
}

void controller() {
    DynamicPartition d;
    for (double v : {0., -1., std::nan(""), std::numeric_limits<double>::infinity()}) {
        CHECK(!d.observe(v, 12.) && !d.observe(12., v));
    }
    CHECK(d.observe(102., 98.) && d.fraction() == 0.5);
    d.reset();
    CHECK(d.observe(103., 97.) && std::abs(d.fraction() - 0.5075) < 1e-14);
    CHECK(d.observe(97., 103.) && std::abs(d.fraction() - 0.5075) < 1e-14);
    d.reset();
    CHECK(d.observe(10., 1.) && d.fraction() == 0.52);
    CHECK(!d.observe(0., 1.) && d.fraction() == 0.52);
    // A one-frame reversal should not immediately flip a slow EMA.
    CHECK(d.observe(1., 10.) && d.fraction() == 0.54);
    for (int i = 0; i < 100; ++i) d.observe(1., 10.);
    CHECK(d.fraction() == 0.15 && d.plan(1080).worker_rows == 168);
    for (int i = 0; i < 100; ++i) d.observe(10., 1.);
    CHECK(d.fraction() == 0.85 && d.plan(1080).worker_rows == 912);
    d.reset();
    CHECK(d.fraction() == 0.5);
    CHECK(d.observe(1., 10.) && d.fraction() == 0.48);

    // At 64 rows a single update is sub-grid. Preserve its residual so a
    // persistent imbalance eventually moves the quantized boundary.
    d.reset();
    for (int i = 0; i < 4; ++i) {
        d.observe(20., 1.);
        CHECK(d.plan(64).worker_rows == (i == 3 ? 40u : 32u));
    }

    // Synthetic changes of slope. Compare against an exhaustive scan of
    // all usable aligned boundaries, including a fixed return cost.
    d.reset();
    for (double cost : {12., 37., 6., 24.}) {
        const auto duration = [cost](u32 y) {
            const double a = y / 1080.;
            return (std::max)(4. + 20. * (1. - a), 5. + cost * a);
        };
        double best = duration(168);
        for (u32 y = 176; y <= 912; y += 8)
            best = (std::min)(best, duration(y));
        for (int i = 0; i < 180; ++i) {
            const double a = d.plan(1080).worker_rows / 1080.;
            CHECK(d.observe(4. + 20. * (1. - a), 5. + cost * a));
        }
        CHECK(duration(d.plan(1080).worker_rows) <= 1.06 * best);
    }

    std::mt19937 rng(20261228u);
    const auto next = [&rng] { return static_cast<u32>(rng()); };
    for (u32 frame = 0; frame < 10000; ++frame) {
        if (frame % 113 == 0) d.reset();
        const double prev = d.fraction();
        const double m = 0.01 + (next() % 10000) / 100.;
        const double w = 0.01 + (next() % 10000) / 100.;
        CHECK(d.observe(m, w));
        CHECK(std::abs(prev - d.fraction()) <= 0.02000001);
        CHECK(d.fraction() >= 0.15 && d.fraction() <= 0.85);
        const u32 h = 2 + next() % 4095;
        const auto plan = d.plan(h, frame % 2 ? 8 : 16);
        CHECK(plan.worker_rows * 100 >= 15 * h && plan.master_rows * 100 >= 15 * h);
        rows(plan, h);
        rows(striped_partition(h, 1 + next() % 257), h);
        if (frame % 113 == 0) image(plan, 31, h, frame);
    }
}

// One channel of ComputeLight, including colored specular and the light's
// probability weight. Lambert and specular are evaluated on both devices.
void samples() {
    std::mt19937 rng(0x64u);
    const auto draw = [&rng] { return double(rng() % 1025) / 1024.; };
    for (u32 n : {2u, 3u, 4u, 7u, 8u, 63u, 64u, 65u, 257u}) {
        const auto plan = sample_partition(n);
        CHECK(plan.worker_samples == (n + 1) / 2 && plan.master_samples == n / 2);
        for (u32 pixel = 0; pixel < 250; ++pixel) {
            const double eye_and_self = draw();
            double reference = eye_and_self;
            std::array<double, 2> local{eye_and_self, eye_and_self};
            for (u32 light = 0; light < pixel % 17; ++light) {
                const double diffuse_color = draw(), specular_color = draw(), inv_prob = 1. + draw();
                struct Sample { double diffuse, specular, shadow; };
                std::vector<Sample> sequence(n + 1);
                std::vector<u32> rays(n + 1);
                double direct = 0., visibility = 0.;
                for (u32 id = 1; id <= n; ++id) {
                    const Sample s{draw(), draw(), draw()};
                    sequence[id] = s;
                    direct += diffuse_color * s.diffuse + specular_color * s.specular;
                    visibility += s.shadow;
                }
                reference += inv_prob * (direct / n) * (visibility / n);
                for (u32 gpu = 0; gpu < 2; ++gpu) {
                    const auto count = gpu ? plan.worker_samples : plan.master_samples;
                    double diffuse = 0., specular = 0., shadow = 0.;
                    u32 traced = 0;
                    for (u32 id = n; id > 0; --id) {
                        const auto s = sequence[id];
                        diffuse += s.diffuse / n;
                        specular += s.specular / n;
                        if (plan.worker_owns(id) == bool(gpu)) {
                            CHECK(id % 2 == gpu);
                            shadow += s.shadow / count;
                            ++rays[id];
                            ++traced;
                        }
                    }
                    CHECK(traced == count);
                    local[gpu] += inv_prob * (diffuse_color * diffuse + specular_color * specular) * shadow;
                }
                for (u32 id = 1; id <= n; ++id) CHECK(rays[id] == 1);
            }
            CHECK(std::abs(plan.merge(local[0], local[1]) - reference) < 1e-11);
        }
    }

    // Counterexample for naive local shading: (L,V) = (0,1), (1,0).
    const auto two = sample_partition(2);
    CHECK(two.merge(0. * 1., 1. * 0.) == 0.);
    CHECK(two.merge(0.5 * 1., 0.5 * 0.) == 0.25);
}
// Optional microbenchmark, compiled with optimization separately from CI.
// Construct and retire the same vector of spans as the renderer does.
void plan_cost() {
    constexpr unsigned count = 50000;
    std::array<double,21> times{};
    std::cout << "stripe_rows,worker_rows,spans,median_ns,p95_batch_ns\n";
    for (unsigned stripe : {0u,64u,128u}) {
        u64 checksum = 0;
        const auto plan = [stripe]() {
            return stripe ? striped_partition(2160,stripe) : percent_partition(2160,50,true);
        };
        auto reference = plan();
        for (int batch=-1;batch<int(times.size());++batch) {
            const auto begin = std::chrono::steady_clock::now();
            for (unsigned i=0;i<count;++i) {
                auto p = plan();
                checksum += p.worker_rows + p.worker_spans.back().rows;
            }
            const auto elapsed = std::chrono::steady_clock::now()-begin;
            if (batch>=0) times[batch]=std::chrono::duration<double,std::nano>(elapsed).count()/count;
        }
        CHECK(checksum==(times.size()+1)*count*(reference.worker_rows+reference.worker_spans.back().rows));
        std::sort(times.begin(),times.end());
        std::cout << stripe << ',' << reference.worker_rows << ',' << reference.worker_spans.size()
                  << ',' << times[10] << ',' << times[19] << '\n';
    }
}
} // namespace

int main(int argc, char** argv) {
    try {
        if (argc==2 && std::string(argv[1])=="--plan-cost") {
            plan_cost();
            return EXIT_SUCCESS;
        }
        CHECK(argc==1);
        boundaries();
        spatial();
        controller();
        adaptive_gi();
        scheduler_adapter();
        samples();
        std::cout << "CPU partition checks passed (spatial, EMA, GI scheduler, 10000 stress steps, samples)\n";
        return EXIT_SUCCESS;
    } catch (const std::exception &error) {
        std::cerr << error.what() << '\n';
        return EXIT_FAILURE;
    }
}
