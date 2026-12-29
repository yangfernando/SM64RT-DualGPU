#pragma once
#include "partition.h"

namespace mgpu {
// Renderer-independent GI scheduler. All times are elapsed milliseconds in
// one frame. The adapter owns resource lifetime and supplies calibrated times.
class GIScheduler {
    const bool wide_, poseEnabled_, path_, heavy_, fast_;
    AdaptiveGI adaptive_;
    CameraMotion camera_;
    unsigned idle_ = 0, cold_ = 0;
    bool probe_ = false;
    struct Cost {
        double gi = 0, out = 0;
        bool improvedFrom(const Cost& prior) const noexcept {
            return gi * 2 < prior.gi && out * 3 < prior.out;
        }
    };
    Cost previous_, older_;
    bool recovered_ = false;
    void clearRates() noexcept {
        previous_ = older_ = {};
        recovered_ = false;
    }
public:
    PoseStep pose{};
    GIScheduler(bool wide, bool predict, unsigned depth, unsigned samples, bool fast = false)
        : wide_(wide), poseEnabled_(predict), path_(depth != 0),
          heavy_(depth >= 2 && samples >= 4), fast_(fast && heavy_ && wide),
          adaptive_(wide, predict) {}
    bool recovered() const noexcept { return recovered_; }
    void resetCamera(bool preserveSplit = false) {
        clearRates();
        if (!preserveSplit) adaptive_ = AdaptiveGI(wide_, poseEnabled_);
        camera_ = CameraMotion{};
        pose = {};
    }
    void idle() {
        clearRates();
        if (idle_ < 24) ++idle_;
        if (idle_ == 24) cold_ = heavy_ ? 2 : 12;
    }
    Partition begin(unsigned height, double pitchSin, double pitchCos, double fov) {
        if (poseEnabled_) pose = camera_.advance(pitchSin, pitchCos, fov, height);
        probe_ = cold_ != 0;
        idle_ = 0;
        // The first probe includes startup costs. If we need a second heavy
        // probe, use its actual coverage as the base for the next correction.
        if (probe_ && heavy_ && wide_ && cold_ == 1) return adaptive_.start(height, 12);
        if (probe_) return percent_partition(height, heavy_ ? 12 : 5, true);
        return adaptive_.plan(height, pose.rows);
    }
    void finish(double master, double worker, double masterGI, double workerGI,
                double copyOut, double transferredBytes) {
        // A small first tile may run slowly until both compute and copy
        // throughput recover. Compare costs per byte, not whole tile times.
        recovered_ = false;
        if (fast_ && !pose.cut && workerGI > 0 && copyOut > 0 && transferredBytes > 0 &&
            masterGI > 0 && master > 0 && worker > 0 &&
            std::isfinite(master + worker + masterGI + workerGI + copyOut + transferredBytes)) {
            // COPY can recover a frame earlier than compute. Both costs
            // must improve against the same sample. Consume it only once.
            const Cost current{workerGI / transferredBytes, copyOut / transferredBytes};
            recovered_ = (!probe_ || cold_ == 1) && worker < master * .5 &&
                         (current.improvedFrom(previous_) || current.improvedFrom(older_));
            older_ = recovered_ ? Cost{} : previous_;
            previous_ = current;
        } else {
            clearRates();
        }
        if (probe_) {
            if (heavy_ && wide_ && cold_ == 1)
                adaptive_.observe(master, worker, workerGI, masterGI, recovered_);
            --cold_;
            if (copyOut > 0 && transferredBytes / copyOut >= 8.0e6) cold_ = 0;
            probe_ = false;
        } else {
            adaptive_.observe(master, worker, workerGI, path_ ? masterGI : 0, recovered_);
        }
    }
};
} // namespace mgpu
