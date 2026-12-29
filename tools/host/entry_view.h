#pragma once
#include <cmath>
#include <cstring>

// The previous game tick may belong to a loading screen. Only a completed
// draw of this same entry snapshot can seed a later presentation of it.
struct EntryView {
    const void *view = nullptr;
    unsigned tick = 0, sub = 0;
    int level = 0, area = 0;
    bool demo = false;
    float fov = 0, nearZ = 0, farZ = 0;
    float matrix[4][4]{};

    bool follows(const EntryView &previous) const {
        if (!view || view != previous.view || !tick || tick != previous.tick ||
            sub <= previous.sub || level != previous.level || area != previous.area ||
            demo != previous.demo || fov != previous.fov || nearZ != previous.nearZ ||
            farZ != previous.farZ || !std::isfinite(fov) || !std::isfinite(nearZ) ||
            !std::isfinite(farZ) || !(fov > 0 && nearZ > 0 && farZ > nearZ)) return false;
        for (const auto &row : matrix)
            for (float value : row)
                if (!std::isfinite(value)) return false;
        return std::memcmp(matrix, previous.matrix, sizeof(matrix)) == 0;
    }
};
