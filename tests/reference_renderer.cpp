// Standalone CPU renderer exercising the same scheduler as the RT64 adapter.
// No game assets, graphics API, shader compiler or calibrated GPU clocks.
#include "gi_scheduler.h"
#include <chrono>
#include <iostream>
#include <stdexcept>

namespace {
using Image = std::vector<float>;
using Clock = std::chrono::steady_clock;
constexpr unsigned width = 152;
constexpr double fov = 1.04;

// Orthographic rays through a moving sphere onto a background plane.
// Within each pixel all samples are functions of global coordinates only.
float sample(unsigned x, unsigned y, unsigned h, unsigned id, double pitch) {
    double u = (2 * x + .5 + (id & 1u) - width) / h;
    double v = (2 * y + .25 + .5 * id - h) / h + std::tan(pitch);
    double z2 = .62 * .62 - u*u - v*v;
    if (z2 <= 0.) return .1f;
    double cosine = (.36*u + .48*v + .8*std::sqrt(z2)) / .62;
    return float(.2 + .75 * std::max(0.,cosine));
}

double draw(Image& pixels, unsigned h, double pitch, const mgpu::Partition* tile, bool worker) {
    const auto start = Clock::now();
    unsigned rows = tile ? (worker ? tile->worker_rows : tile->master_rows) : h;
    for (unsigned y = 0; y < rows; ++y) {
        unsigned global = tile ? tile->global_y(y,worker) : y;
        for (unsigned x = 0; x < width; ++x) {
            double total = 0.;
            for (unsigned id = 0; id < 4; ++id) total += sample(x,global,h,id,pitch);
            pixels[y*width+x] = float(total*.25);
        }
    }
    return std::chrono::duration<double,std::milli>(Clock::now()-start).count();
}

void compare(unsigned h, mgpu::GIScheduler& scheduler) {
    Image expected(width*h), result(width*h), packed(width*h);
    scheduler.resetCamera();
    for (int i = 0; i < 48; ++i) {
        const double pitch = i < 24 ? i * .003 : -.3 + .002 * (i-24);
        auto tile = scheduler.begin(h, std::sin(pitch), std::cos(pitch), fov);
        if (i == 24 && !scheduler.pose.cut) throw std::runtime_error("Missed camera cut");
        draw(expected,h,pitch,nullptr,false);
        std::fill(result.begin(),result.end(),-1.f);
        double a = draw(result,h,pitch,&tile,false);
        double b = draw(packed,h,pitch,&tile,true);
        const auto start = Clock::now();
        for (const auto& span: tile.worker_spans) {
            std::copy_n(packed.begin()+span.packed_y*width, span.rows*width,
                        result.begin()+span.global_y*width);
        }
        double copy = std::chrono::duration<double,std::milli>(Clock::now()-start).count();
        scheduler.finish(a,b+copy,a,b,copy,double(tile.worker_rows*width*sizeof(float)));
        if (result != expected) throw std::runtime_error("Incorrect global coordinate or merge");
    }
}
} // namespace

int main() {
    mgpu::GIScheduler scheduler(true,true,4,4);
    for (unsigned height : {85u, 96u, 107u}) compare(height,scheduler);
    std::cout << "CPU renderer matched 144 reference frames across cuts and resizes\n";
}
