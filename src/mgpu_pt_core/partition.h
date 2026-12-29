#pragma once

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <stdexcept>
#include <vector>

namespace mgpu {

struct RowSpan {
    std::uint32_t packed_y, global_y, rows;
};

// The worker exports one tightly stacked image. The master renders directly
// into the original image, leaving the destinations of worker_spans untouched.
struct Partition {
    std::uint32_t worker_rows, master_rows, stripe_rows;
    std::vector<RowSpan> worker_spans;
    bool sample_parallel = false;

    std::uint32_t global_y(std::uint32_t local_y, bool worker) const {
        if (local_y >= (worker ? worker_rows : master_rows))
            throw std::out_of_range("row outside dispatch");
        if (sample_parallel) return local_y;
        if (!stripe_rows) {
            const auto offset = worker_spans.empty() ? 0u : worker_spans.front().global_y;
            return local_y + (worker ? offset : (offset ? 0u : worker_rows));
        }
        return local_y + (local_y / stripe_rows + (worker ? 0u : 1u)) * stripe_rows;
    }
};

namespace partition_detail {
inline Partition split(std::uint32_t height, double fraction, std::uint32_t alignment,
                       std::uint32_t margin) {
    if (height < 2 || !alignment || !(fraction > 0.0 && fraction < 1.0))
        throw std::invalid_argument("invalid split height, alignment or fraction");

    // Quantize only the selected boundary. Prefer valid nonempty regions
    // over alignment when no multiple lies inside the permitted interval.
    const std::uint32_t first = 1u + (margin - 1u) / alignment;
    const std::uint32_t last = (height - margin) / alignment;
    const double target = height * fraction;
    const auto rows = first <= last
        ? static_cast<std::uint32_t>(std::clamp(std::round(target / alignment),
              double(first), double(last))) * alignment
        : static_cast<std::uint32_t>(std::clamp(std::round(target),
              double(margin), double(height - margin)));
    return {rows, height - rows, 0, {{0, 0, rows}}};
}
} // namespace partition_detail

inline Partition fixed_partition(std::uint32_t height, double worker_fraction = 0.5,
                                 std::uint32_t alignment = 1) {
    return partition_detail::split(height, worker_fraction, alignment, 1);
}

// Keep integer CLI percentages exact at half rows, e.g. 35% of 90 is 31.5.
inline Partition percent_partition(std::uint32_t height, std::uint32_t percent, bool bottom) {
    if (height < 2 || !percent || percent >= 100)
        throw std::invalid_argument("invalid split height or percentage");
    const auto rounded = static_cast<std::uint32_t>((height * std::uint64_t(percent) + 50) / 100);
    const auto rows = std::clamp(rounded, 1u, height - 1u);
    return {rows, height - rows, 0, {{0, bottom ? height - rows : 0u, rows}}};
}

inline Partition striped_partition(std::uint32_t height, std::uint32_t stripe_rows) {
    if (!stripe_rows)
        throw std::invalid_argument("stripe height must be positive");
    if (height <= stripe_rows)
        return fixed_partition(height);

    Partition plan{0, 0, stripe_rows, {}};
    for (std::uint64_t y = 0; y < height; y += 2ull * stripe_rows) {
        const auto start = static_cast<std::uint32_t>(y);
        const auto rows = (std::min)(height - start, stripe_rows);
        plan.worker_spans.push_back({plan.worker_rows, start, rows});
        plan.worker_rows += rows;
    }
    plan.master_rows = height - plan.worker_rows;
    return plan;
}

class DynamicPartition {
    double alpha_ = 0.5;
    double master_ = 0.0, worker_ = 0.0;

public:
    // The caller supplies one completed frame at a time, in order, and
    // discards old measurements on a resize, mode change or camera cut.
    void reset() noexcept { *this = DynamicPartition{}; }
    double fraction() const noexcept { return alpha_; }

    bool observe(double master_ms, double worker_ms) noexcept {
        if (!(master_ms > 0 && worker_ms > 0 && std::isfinite(master_ms + worker_ms)))
            return false;
        if (master_ == 0) {
            master_ = master_ms;
            worker_ = worker_ms;
        } else {
            master_ += 0.2 * (master_ms - master_);
            worker_ += 0.2 * (worker_ms - worker_);
        }
        const double e = (master_ - worker_) / (std::max)(master_ + worker_, 1e-9);
        if (std::abs(e) >= 0.03)
            alpha_ = std::clamp(alpha_ + std::clamp(0.25 * e, -0.02, 0.02), 0.15, 0.85);
        return true;
    }

    Partition plan(std::uint32_t height, std::uint32_t alignment = 8) const {
        const auto margin = static_cast<std::uint32_t>((height * 15ull + 99) / 100);
        return partition_detail::split(height, alpha_, alignment, margin);
    }
};

// Predict displacement of the projected horizon, then correct the prediction
// with the newly submitted view before dispatch. No frame or replay index.
struct PoseStep {
    double horizon = 0, predicted = 0;
    int rows = 0;
    bool cut = false;
};

class CameraMotion {
    double previous_ = 0., velocity_ = 0.;
    bool valid_ = false;
public:
    PoseStep advance(double sinPitch, double cosPitch, double fov, unsigned height) {
        if (!(cosPitch > 0.1 && fov > 0.01 && fov < 3.13 && std::isfinite(sinPitch+cosPitch))) {
            valid_ = false;
            return {};
        }
        const double current = std::clamp(sinPitch / (cosPitch * 2. * std::tan(fov * .5)), -.5, .5);
        const double predicted = valid_ ? previous_ + velocity_ : current;
        const double innovation = current - predicted;
        const bool cut = valid_ && std::abs(innovation) > .035;
        const double delta = valid_ ? current - previous_ : 0.;
        // Smooth small residuals. Accept the measured pose on a discontinuity
        // and discard the old velocity to prevent overshooting one frame later.
        const double shift = cut ? delta : (valid_ ? velocity_ + .75 * innovation : 0.);
        velocity_ = cut ? 0. : delta;
        previous_ = current;
        valid_ = true;
        return {current, predicted, int(std::round(height * std::clamp(.83*shift, -.28, .28))), cut};
    }
};

// Bottom-up GI scheduling. The time to import the worker result is part
// of the feedback, but only the movable work determines the controller gain.
class AdaptiveGI {
    std::uint32_t rows_ = 0, height_ = 0;
    bool wide_, pose_;
public:
    explicit AdaptiveGI(bool wide = false, bool pose = false) : wide_(wide), pose_(pose) {}
    Partition start(std::uint32_t height, unsigned percent) {
        auto initial = percent_partition(height, percent, true);
        height_ = height;
        rows_ = initial.worker_rows;
        return initial;
    }
    Partition plan(std::uint32_t height, int shift = 0) {
        if (height < 2) throw std::invalid_argument("invalid GI height");
        if (height != height_) {
            return start(height, 25);
        } else if (pose_) {
            const auto margin = (height + 19ull) / 20;
            rows_ = static_cast<std::uint32_t>(std::clamp(double(rows_) + shift,
                                                           double(margin), double(height-margin)));
        }
        return {rows_, height - rows_, 0, {{0, height - rows_, rows_}}};
    }

    bool observe(double master, double worker, double workerGI, double masterGI = 0,
                 bool recovered = false) noexcept {
        if (!height_ || !(master > 0 && worker > 0 && workerGI > 0 &&
                          std::isfinite(master + worker + workerGI))) return false;
        const double gap = master - worker;
        if (std::abs(gap) <= (std::max)(0.055, 0.005 * (std::max)(master, worker))) return true;
        // Moving one row changes both branches. Dampen the estimated
        // correction and bound the response to a cut or a timing outlier.
        const double relative = std::abs(gap) / (std::max)(master, worker);
        const bool large = wide_ && relative > 0.20;
        const bool expand = recovered && large && gap > 0;
        const double step = (std::max)(1., std::floor(height_ * (expand ? 0.36 : large ? 0.16 : 0.02)));
        // A large gap needs a fast correction. At steady state damp the
        // gain for tall regions where the bottom rows can be much cheaper
        // than the marginal row near the boundary.
        const double gain = !wide_ ? 0.35 : large ? (gap < 0 ? 0.50 : 0.35)
                               : pose_ ? std::clamp(.075 * height_ / rows_, .14, .26)
                               : std::clamp(0.11 * height_ / rows_, 0.19, 0.43);
        double correction = gain * gap * rows_ / workerGI;
        if (masterGI > 0 && std::isfinite(masterGI)) {
            // Deep paths make cost per row very different on either side.
            // A moved row adds to one branch and subtracts from the other.
            // Include the transfers in the gap, never in the movable cost.
            const double slope = workerGI / rows_ + masterGI / (height_ - rows_);
            const double damping = expand ? 0.90 : large ? 0.72 : relative > 0.05 ? 0.51 : 0.30;
            correction = damping * gap / slope;
        }
        const double change = std::clamp(correction, -step, step);
        const double margin = std::ceil(height_ * (wide_ ? 0.05 : 0.15));
        rows_ = static_cast<std::uint32_t>(std::clamp(std::round(rows_ + change),
                                                       margin, height_ - margin));
        return true;
    }
};

struct SamplePartition {
    std::uint32_t master_samples, worker_samples;

    // Path integrators use zero-based global IDs. Neither changing devices
    // nor an odd total budget may change the sequence or duplicate a sample.
    std::uint32_t path_id(std::uint32_t local, bool worker) const {
        if (local >= (worker ? worker_samples : master_samples))
            throw std::out_of_range("path outside device budget");
        return local*2u + (worker ? 0u : 1u);
    }

    // ComputeLight loops backwards from diSamples through 1.
    bool worker_owns(std::uint32_t sample_id) const {
        if (!sample_id || sample_id > master_samples + worker_samples)
            throw std::out_of_range("shadow sample outside frame budget");
        return (sample_id & 1u) != 0;
    }

    // Weighted mean of disjoint path batches, or of shadow visibility for
    // legacy DI. The caller handles history alpha separately.
    double merge(double master, double worker) const {
        return (master * master_samples + worker * worker_samples)
            / (master_samples + worker_samples);
    }
};

inline SamplePartition sample_partition(std::uint32_t spp) {
    if (spp < 2)
        throw std::invalid_argument("two devices require at least two shadow samples");
    return {spp / 2, spp - spp / 2};
}

} // namespace mgpu
