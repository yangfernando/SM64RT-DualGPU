#include "transfer_layout.h"
#include "../tools/phase1/results.h"
#include <sstream>

#include <algorithm>
#include <iostream>
#include <vector>

using namespace mgpu::transfer_detail;

static void require(bool condition) {
    if (!condition) throw std::runtime_error("transfer contract violation");
}

template<class F> void reject(F attempt) {
    try { attempt(); }
    catch (const std::logic_error&) { return; }
    throw std::runtime_error("accepted invalid transfer");
}

static void check_ring() {
    Ring ring;
    reject([&] { ring.send(0); });
    reject([&] { ring.send(UINT64_MAX); });
    reject([&] { ring.receive(1); });
    require(ring.send(1) == 0 && ring.send(2) == 0 && ring.send(3) == 0);
    reject([&] { ring.send(4); });
    reject([&] { ring.receive(3); });
    reject([&] { ring.release(1); });
    ring.receive(1);
    ring.receive(2);
    reject([&] { ring.release(2); });
    reject([&] { ring.receive(2); });
    reject([&] { ring.send(4); });
    ring.release(1);
    require(ring.send(4) == 1 && !ring.matches(1) && ring.matches(4));
    reject([&] { ring.release(1); });
    ring.receive(3);
    ring.receive(4);
    ring.release(2);
    ring.release(3);
    ring.release(4);
    reject([&] { ring.send(2); });
    std::array<std::uint64_t, slot_count> old{4, 2, 3};
    for (std::uint64_t frame = 5; frame < 100000; frame += frame % 7 + 1) {
        auto& last = old[Ring::index(frame)];
        require(ring.send(frame) == last);
        ring.receive(frame);
        ring.release(frame);
        last = frame;
    }
}

static void check_segments() {
    for (const auto bytes : {4u, 8u}) {
        for (const auto mb : {16u, 32u, 64u, 128u}) {
            const auto c = bench::payload_case(mb, bytes);
            const Layout layout(c.width, c.height, bytes);
            require(layout.payload(c.rows) == 1000000ull * mb);
            require(c.height > c.rows);
        }
        for (unsigned pieces = 1; pieces <= 4; ++pieces) {
            for (const auto& c : bench::images) {
                const Layout layout(c.width, c.height, bytes, pieces);
                for (unsigned rows = 1; rows <= c.height; ++rows) {
                    unsigned end = 0;
                    for (unsigned i = 0; i < layout.parts(rows); ++i) {
                        auto r = layout.region(rows, i);
                        require(r.first == end && r.count && r.count <= layout.segment_rows());
                        end += r.count;
                    }
                    require(end == rows);
                }
            }
        }
    }
    reject([] { Layout(0, 1); });
    reject([] { Layout(1, 16385); });
    reject([] { Layout(1, 1, 3); });
    reject([] { Layout(1, 1, 4, 5); });
    reject([] { Layout(1, 1).parts(0); });
    reject([] { Layout(1, 1).payload(2); });
    reject([] { Layout(1, 1).region(1, 1); });
    require(Layout(3840, 2160).payload(1080) == 33177600);
    for (unsigned h : {64u, 135u, 721u, 2160u, 4320u}) {
        const Layout layout(3840,h,8,4);
        for (unsigned rows=4; rows<=h; ++rows) {
            unsigned end=0;
            for (unsigned i=0; i<4; ++i) {
                const auto part = layout.stream_region(rows,i);
                require(part.first==end && part.count && part.count<=layout.segment_rows());
                if (i==3) require(part.count==layout.tail(rows) && part.count*2<rows);
                end += part.count;
            }
            require(end==rows);
        }
    }
    require(Layout(16384, 16384).payload(16384) == 2147483648ull);
}

// Exercise pitched vs. payload bytes and partial-height writes with a CPU
// model. The real D3D12 fences and copies need the Windows verify run.
static void check_packing() {
    for (unsigned bytes : {4u, 8u}) {
        const Layout layout(37, 17, bytes, 4);
        const auto words = layout.width * bytes / 4;
        const auto pitch = ((words + 63) / 64) * 64;
        std::vector<std::uint32_t> src(words * layout.height), dst(src.size());
        std::vector<std::uint32_t> shared(layout.segment_rows() * pitch, 0xdeadbeef);
        for (unsigned rows = 1; rows <= layout.height; ++rows) {
            const std::uint64_t serial = (1ull << 40) + rows;
            const auto slot = Ring::index(serial);
            std::fill(dst.begin(), dst.end(), bench::guard);
            for (unsigned y = 0; y < layout.height; ++y)
                for (unsigned x = 0; x < words; ++x)
                    src[y * words + x] = bench::pattern(serial, slot, y, x);
            for (unsigned i = 0; i < layout.parts(rows); ++i) {
                const auto part = layout.region(rows, i);
                for (unsigned y = 0; y < part.count; ++y)
                    std::copy_n(&src[(part.first + y) * words], words, &shared[y * pitch]);
                for (unsigned y = 0; y < part.count; ++y) {
                    require(shared[y * pitch + words] == 0xdeadbeef);
                    std::copy_n(&shared[y * pitch], words, &dst[(part.first + y) * words]);
                }
            }
            require(dst[0] == rows && dst[1] == 256 && dst[2] == slot && dst[3] == 0);
            require(dst[(rows - 1) * words + 3] == rows - 1);
            for (unsigned i = 0; i < dst.size(); ++i)
                require(dst[i] == (i < rows * words ? src[i] : bench::guard));
        }
    }
}

static void check_csv() {
    std::ostringstream stream;
    bench::Record::header(stream);
    bench::Record r{stream, {"4k", 3840, 2160, 1080}, "idle", "rgba16f",
                    "00000000-00000001", "00000000-00000002", 1, 8, 66387968};
    r.verified(4, 25, true);
    r.verified(5, 0, false);
    r.measured(11, 2, 3, true, 0.5, 1, 1.5);
    r.measured(12, 4, 5, false, 0, 0, 0);
    std::istringstream csv(stream.str());
    std::string line;
    unsigned count = 0;
    while (std::getline(csv, line)) {
        require(std::count(line.begin(), line.end(), ',') == 22);
        ++count;
    }
    require(count == 5);
    const auto text = stream.str();
    require(text.find("4k,verify,idle,4,0,3840,2160,1080,rgba16f,1,33177600,66387968,25,1,") != std::string::npos);
    require(text.find(",gpu,0.5,1,2,1.5,3,16.5888,") != std::string::npos);
    require(text.find(",host,,,4,,5,8.2944,") != std::string::npos);

    std::ostringstream hardware;
    bench::Record::header(hardware, true);
    bench::Record devices{hardware, r.c, r.load, r.format, r.master_luid, r.worker_luid,
                          r.segments, r.bytes, r.slot_bytes, "01:00.0", "0A:00.0"};
    devices.verified(1, 0, true);
    devices.measured(2, 2, 3, true, 0.5, 1, 1.5);
    devices.measured(3, 4, 5, false, 0, 0, 0);
    std::istringstream extended(hardware.str());
    count = 0;
    while (std::getline(extended, line)) {
        require(std::count(line.begin(), line.end(), ',') == 24);
        const std::string suffix = count ? ",01:00.0,0A:00.0" : ",master_pci,worker_pci";
        require(line.size() >= suffix.size() && line.compare(line.size()-suffix.size(),
                                                             suffix.size(), suffix) == 0);
        ++count;
    }
    require(count == 4);
}

int main() {
    check_csv();
    check_ring();
    check_segments();
    check_packing();
    require(calibrated_qpc(109, 100, 25, 30, 10) == 28);
    require(calibrated_qpc(91, 100, 25, 30, 10) == 22);
    require(calibrated_qpc(1, 1000, 1, 1, 1) == 0);
    require(calibrated_qpc(2, 1, 1, 0, 1) == 0);
    require(calibrated_qpc(UINT64_MAX - 7, UINT64_MAX - 9, 15, 2, 1) == 16);
    std::cout << "Transfer layout, slot order, CPU packing and clock conversion passed\n";
}
