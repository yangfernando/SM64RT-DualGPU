// Compare packed, little-endian primary buffers on the CPU, including misses.
#include <DirectXPackedVector.h>
#include <algorithm>
#include <array>
#include <charconv>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <optional>
#include <stdexcept>
#include <string>
#include <vector>

namespace {
using namespace DirectX::PackedVector;
using Count=std::uint64_t;
using Normal=std::array<HALF,4>;
constexpr size_t blockSize=4096;
static_assert(sizeof(Normal)==8 && sizeof(float)==4 && std::numeric_limits<float>::is_iec559);

unsigned dimension(const char* text) {
    const auto end=text+std::strlen(text);
    unsigned n=0;
    const auto result=std::from_chars(text,end,n);
    if (result.ec!=std::errc{} || result.ptr!=end || !n)
        throw std::invalid_argument("width and rows must be positive integers");
    return n;
}

template<class T> struct Plane {
    std::ifstream file;
    std::array<T,blockSize> data;

    Plane(const std::string& path, Count pixels) : file(path,std::ios::binary|std::ios::ate) {
        if (!file) throw std::runtime_error("cannot open "+path);
        if (file.tellg()!=static_cast<std::streamoff>(pixels*sizeof(T)))
            throw std::runtime_error("byte count mismatch: "+path);
        file.seekg(0);
    }

    void read(size_t n) {
        if (!file.read(reinterpret_cast<char*>(data.data()),std::streamsize(n*sizeof(T))))
            throw std::runtime_error("short primary buffer read");
    }
};

struct Capture {
    Plane<std::int32_t> id;
    Plane<float> depth;
    Plane<Normal> normal;

    Capture(const std::string& base, Count pixels)
        : id(base+"-id.r32s",pixels), depth(base+"-depth.r32f",pixels),
          normal(base+"-normal.rgba16f",pixels) {}

    void read(size_t n) {
        id.read(n);
        depth.read(n);
        normal.read(n);
    }
};

struct Peak {
    std::optional<double> value;
    bool add(float a, float b) {
        if (!std::isfinite(a) || !std::isfinite(b)) return false;
        // A difference of two finite R32_FLOAT values may overflow float.
        value=std::max(value.value_or(0.),std::abs(double(a)-double(b)));
        return true;
    }
    void print() const {
        if (value) std::cout << *value;
        else std::cout << "null";
    }
};

struct Audit {
    std::vector<Count> slotHits;
    Count hits=0, idDiff=0, depthDiff=0, normalDiff=0, nonfinite=0;
    Count maskDiff=0, upperHits=0;
    std::optional<Count> first;
    Peak depth,normal;

    void compare(const Capture& a, const Capture& b, Count start, size_t n) {
        for (size_t i=0;i<n;++i) {
            hits+=a.id.data[i]>=0;
            if (!slotHits.empty()) {
                for (auto id : {a.id.data[i],b.id.data[i]}) {
                    if (id < -1 || (id>=0 && size_t(id)>=slotHits.size()))
                        throw std::runtime_error("invalid DXR slot "+std::to_string(id)+
                                                 " at pixel "+std::to_string(start+i));
                }
                if (a.id.data[i]>=0) ++slotHits[a.id.data[i]];
            }
            const bool idChanged=a.id.data[i]!=b.id.data[i];
            // Count signed-zero and NaN payload differences before conversion.
            const bool depthChanged=std::memcmp(&a.depth.data[i],&b.depth.data[i],sizeof(float))!=0;
            const auto& u=a.normal.data[i];
            const auto& v=b.normal.data[i];
            const bool normalChanged=u!=v;
            idDiff+=idChanged;
            depthDiff+=depthChanged;
            normalDiff+=normalChanged;
            bool invalid=!depth.add(a.depth.data[i],b.depth.data[i]);
            for (size_t c=0;c<u.size();++c) {
                if (!normal.add(XMConvertHalfToFloat(u[c]),XMConvertHalfToFloat(v[c]))) invalid=true;
            }
            nonfinite+=invalid;
            if (!first && (idChanged || depthChanged || normalChanged || invalid)) first=start+i;
        }
    }

    void coverage(const Capture& a, const Plane<Normal>& gi, Count start, size_t n, Count topPixels) {
        for (size_t i=0;i<n;++i) {
            const bool hit=a.id.data[i]>=0;
            const float history=XMConvertHalfToFloat(gi.data[i][3]);
            if (hit && start+i<topPixels) ++upperHits;
            if (!(history>=0.f && history<=64.f) || (history>0.f)!=hit) {
                ++maskDiff;
                if (!first || start+i<*first) first=start+i;
            }
        }
    }

    void print(unsigned width, unsigned rows, Count pixels, bool coverageEnabled) const {
        std::cout << std::setprecision(17)
                  << "{\"width\":" << width << ",\"rows\":" << rows << ",\"pixels\":" << pixels
                  << ",\"hits\":" << hits << ",\"misses\":" << pixels-hits
                  << ",\"id_mismatches\":" << idDiff << ",\"depth_mismatches\":" << depthDiff
                  << ",\"normal_mismatches\":" << normalDiff << ",\"nonfinite_pixels\":" << nonfinite
                  << ",\"first_mismatch_index\":";
        if (first) std::cout << *first;
        else std::cout << "null";
        std::cout << ",\"max_depth_abs\":";
        depth.print();
        std::cout << ",\"max_normal_abs\":";
        normal.print();
        if (coverageEnabled) std::cout << ",\"mask_mismatches\":" << maskDiff
                                       << ",\"upper_hits\":" << upperHits;
        if (!slotHits.empty()) {
            std::cout << ",\"slot_hits\":[";
            for (size_t i=0;i<slotHits.size();++i)
                std::cout << (i ? "," : "") << slotHits[i];
            std::cout << "]";
        }
        std::cout << "}\n";
    }
};
} // namespace

int main(int argc, char** argv) try {
    unsigned slots=0;
    if (argc>=7 && std::strcmp(argv[argc-2],"--slots")==0) {
        slots=dimension(argv[argc-1]);
        if (slots>0x800000) throw std::invalid_argument("invalid DXR slot count");
        argc-=2;
    }
    if (argc!=5 && argc!=6) throw std::invalid_argument("primary_diff WIDTH ROWS master_base worker_base [full_gi] [--slots N]");
    const auto width=dimension(argv[1]), rows=dimension(argv[2]);
    const Count pixels=Count(width)*rows;
    if (pixels>Count(std::numeric_limits<std::streamoff>::max())/sizeof(Normal))
        throw std::invalid_argument("primary buffer dimensions overflow");
    Capture master(argv[3],pixels), worker(argv[4],pixels);
    std::optional<Plane<Normal>> gi;
    if (argc==6) gi.emplace(argv[5],pixels);
    Audit audit;
    audit.slotHits.resize(slots);
    for (Count start=0;start<pixels;) {
        const auto n=size_t(std::min<Count>(pixels-start,blockSize));
        master.read(n);
        worker.read(n);
        audit.compare(master,worker,start,n);
        if (gi) {
            gi->read(n);
            audit.coverage(master,*gi,start,n,Count(width)*(rows/2));
        }
        start+=n;
    }
    audit.print(width,rows,pixels,bool(gi));
    if (audit.nonfinite) return 2;
    return audit.first ? 3 : 0;
} catch (const std::exception& e) {
    std::cerr << "primary_diff: " << e.what() << '\n';
    return 1;
}
