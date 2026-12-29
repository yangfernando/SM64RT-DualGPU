// CPU-only integration fixture. All timing values are fabricated test inputs.
#include "partition.h"
#include "transfer_layout.h"
#include "pass_metrics.h"
#include <algorithm>
#include <iostream>

using namespace mgpu;
using namespace mgpu::transfer_detail;
constexpr unsigned w = 67, h = 135;
using Image = std::vector<std::uint64_t>;

static std::uint64_t pixel(unsigned x, unsigned y, unsigned f) {
    // Four finite FP16 values. Each triple identifies a pixel in a frame.
    return (0x3c00ull << 48) | (std::uint64_t(0x3400 + f) << 32)
        | (std::uint64_t(0x3000 + y) << 16) | (0x2800 + x);
}

static void save(const std::string& path, const Image& img) {
    std::ofstream rgba(path+".rgba16f", std::ios::binary), ppm(path+".ppm", std::ios::binary);
    ppm << "P6\n" << w << " " << h << "\n255\n";
    for (auto v: img) {
        for (int i=0; i<8; ++i) rgba.put(char(v >> (8*i)));
        for (int i=0; i<3; ++i) ppm.put(char(v >> (16*i)));
    }
    if (!rgba || !ppm) throw std::runtime_error("fixture write failed");
}

int main(int argc, char** argv) {
    if (argc != 7 && argc != 8) return 1;
    const std::string path=argv[1], mode=argv[2];
    const unsigned split=std::stoul(argv[3]), stripe=std::stoul(argv[4]), segments=std::stoul(argv[5]);
    const bool capture = std::stoi(argv[6]) != 0;
    const bool dual = mode != "single";
    Layout layout(w,h,8,segments);
    Ring ring;
    DynamicPartition control;
    AdaptiveGI adaptive(argc == 8 && std::stoi(argv[7]) != 0);
    std::vector<Row> results;
    std::array<Image,slot_count> slots;
    for (auto& slot : slots) slot.resize(w*h);
    for (unsigned f=0; f<8; ++f) {
        const auto plan = mode == "stripe" ? striped_partition(h,stripe) :
            mode == "adaptive" ? adaptive.plan(h) :
            mode == "dynamic" ? control.plan(h) :
            dual ? percent_partition(h, split, mode == "bottom") : Partition{0,h,0,{}};
        Image output(w*h);
        for (unsigned y=0;y<plan.master_rows;++y) {
            unsigned gy = plan.global_y(y,false);
            for (unsigned x=0;x<w;++x) output[gy*w+x]=pixel(x,gy,f);
        }
        if (dual) {
            const unsigned serial=f+1;
            ring.send(serial);
            auto& imported=slots[Ring::index(serial)];
            for (unsigned i=0; i<layout.parts(plan.worker_rows); ++i) {
                auto part=layout.region(plan.worker_rows,i);
                for (unsigned y=part.first;y<part.first+part.count;++y)
                    for (unsigned x=0;x<w;++x) imported[y*w+x]=pixel(x,plan.global_y(y,true),f);
            }
            ring.receive(serial);
            for (auto span: plan.worker_spans)
                std::copy_n(imported.begin()+span.packed_y*w,span.rows*w,output.begin()+span.global_y*w);
            ring.release(serial);
        }
        for (unsigned y=0;y<h;++y)
            for (unsigned x=0;x<w;++x)
                if (output[y*w+x] != pixel(x,y,f)) throw std::runtime_error("bad merged pixel");
        Row row{};
        row.rows=plan.worker_rows;
        row.frame=10;
        row.master=5;
        row.m.ms[Primary]=1;
        row.m.ms[Direct]=2;
        row.m.ms[Indirect]=1;
        row.m.ms[Post]=1;
        if (dual) {
            row.worker=3;
            row.copyOut=.1;
            row.copyIn=.2;
            row.m.ms[Merge]=.5;
            if (mode == "adaptive") {
                row.w.ms[Indirect]=1;
                adaptive.observe(row.master,row.worker,row.w.ms[Indirect]);
            } else row.w.ms[Direct]=1;
            control.observe(row.master,row.worker);
        }
        results.push_back(row);
        if (capture) save(path+"-"+std::to_string(f),output);
    }
    write_results(results,path,mode,h);
}
