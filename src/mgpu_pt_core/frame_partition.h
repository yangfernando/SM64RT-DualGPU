#pragma once
#include "gi_scheduler.h"
#include <optional>

namespace mgpu {

enum class FramePartitionMode { Single, Top, Bottom, Stripe, Sample, Dynamic, Adaptive, Replay };

struct FramePartitionPolicy {
    FramePartitionMode mode;
    // Worker percentage for Top/Bottom, stripe height for Stripe.
    unsigned extent = 0;
};

struct PartitionView {
    double pitchSin = 0, pitchCos = 1, verticalFovRadians = 0;
};

struct PartitionFeedback {
    // Both ready times are measured from the same frame start. Worker readiness
    // includes the import. GI and export are individual GPU pass durations.
    double masterReadyMs, workerReadyMs, masterGiMs, workerGiMs, exportMs, transferredBytes;
};

// Keep one planner per frame stream. Backends own GPU resources, select the
// policy at setup and supply completed frames in submission order.
class FramePartitioner {
    FramePartitionPolicy policy_;
    DynamicPartition dynamic_;
    GIScheduler adaptive_;
public:
    FramePartitioner(FramePartitionPolicy policy, bool wide, bool predict,
                     unsigned bounces, unsigned samples, bool fast = false)
        : policy_(policy), adaptive_(wide, predict, bounces, samples, fast) {}

    FramePartitionMode mode() const noexcept { return policy_.mode; }
    const PoseStep& pose() const noexcept { return adaptive_.pose; }
    bool recovered() const noexcept { return adaptive_.recovered(); }
    void resetCamera(bool preserveSplit = false) {
        if (!preserveSplit) dynamic_.reset();
        adaptive_.resetCamera(preserveSplit);
    }
    void idle() { adaptive_.idle(); }

    // Sample dispatches cover the full image on each device; use the pixel
    // coordinates directly and weight the merge by sample_partition().
    // Replay takes the first worker row in full-frame coordinates.
    Partition begin(unsigned height, PartitionView view = {},
                    std::optional<unsigned> replayMasterRows = std::nullopt) {
        if (!height || (height<2 && mode()!=FramePartitionMode::Single &&
                       mode()!=FramePartitionMode::Sample))
            throw std::invalid_argument("insufficient height for partition mode");
        if (replayMasterRows && mode() != FramePartitionMode::Replay)
            throw std::invalid_argument("replay boundary requires replay mode");
        switch (mode()) {
        case FramePartitionMode::Single: return {0, height, 0, {}};
        case FramePartitionMode::Sample: return {height, height, 0, {{0, 0, height}}, true};
        case FramePartitionMode::Stripe: return striped_partition(height, policy_.extent);
        case FramePartitionMode::Top:
        case FramePartitionMode::Bottom:
            return percent_partition(height, policy_.extent, mode() == FramePartitionMode::Bottom);
        case FramePartitionMode::Dynamic: return dynamic_.plan(height);
        case FramePartitionMode::Adaptive:
            return adaptive_.begin(height, view.pitchSin, view.pitchCos, view.verticalFovRadians);
        case FramePartitionMode::Replay:
            if (!replayMasterRows || *replayMasterRows == 0 || *replayMasterRows >= height)
                throw std::invalid_argument("replay boundary must leave work on both devices");
            const auto master = *replayMasterRows;
            return {height - master, master, 0, {{0, master, height - master}}};
        }
        throw std::invalid_argument("unknown frame partition mode");
    }

    void finish(const PartitionFeedback& feedback) {
        if (mode() == FramePartitionMode::Dynamic)
            dynamic_.observe(feedback.masterReadyMs, feedback.workerReadyMs);
        else if (mode() == FramePartitionMode::Adaptive)
            adaptive_.finish(feedback.masterReadyMs, feedback.workerReadyMs, feedback.masterGiMs,
                             feedback.workerGiMs, feedback.exportMs, feedback.transferredBytes);
    }
};
} // namespace mgpu
