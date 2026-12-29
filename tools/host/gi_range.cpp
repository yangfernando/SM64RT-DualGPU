// CPU-only range audit of tightly packed little-endian RGBA16F captures.
// DirectXMath round-trip error describes stored RGB, not GPU transfer speed.
#include <DirectXPackedVector.h>
#include <algorithm>
#include <array>
#include <bitset>
#include <charconv>
#include <cmath>
#include <cstdint>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <stdexcept>
#include <string>

namespace {
using namespace DirectX;
using namespace DirectX::PackedVector;
using Count = std::uint64_t;
static_assert(sizeof(XMHALF4)==8);

unsigned positive(const char* text, const char* message) {
    const auto end = text + std::char_traits<char>::length(text);
    unsigned n = 0;
    const auto result = std::from_chars(text,end,n);
    if (result.ec!=std::errc{} || result.ptr!=end || !n)
        throw std::invalid_argument(message);
    return n;
}

std::ifstream openCapture(const std::string& path, Count bytes, const char* format) {
    std::ifstream file(path,std::ios::binary|std::ios::ate);
    if (!file) throw std::runtime_error("cannot open "+path);
    if (file.tellg()!=static_cast<std::streamoff>(bytes))
        throw std::runtime_error(std::string(format)+" byte count mismatch: "+path);
    file.seekg(0);
    return file;
}

struct Bounds {
    float low = std::numeric_limits<float>::infinity(), high = -low;
    void add(float value) {
        low = std::min(low,value);
        high = std::max(high,value);
    }
};

// JSON has no infinities. A channel with no finite observations has no range.
void number(double value) {
    if (std::isfinite(value)) std::cout << value;
    else std::cout << "null";
}

struct Audit {
    std::array<Bounds,3> rgb{};
    Bounds alpha;
    std::bitset<65536> history;
    Count negativePixels=0, abovePixels=0, invalidPixels=0;
    Count negative=0, above=0, invalid=0, invalidAlpha=0, nonzeroAlpha=0;
    Count samples=0;
    Count hits=0, misses=0, mismatches=0, firstMismatch=0;
    double squared=0, peak=0;

    float add(const XMHALF4& raw) {
        XMFLOAT4 v;
        XMStoreFloat4(&v,XMLoadHalf4(&raw));
        if (std::isfinite(v.w)) {
            alpha.add(v.w);
            nonzeroAlpha += v.w!=0;
            history.set(v.w==0 ? 0 : raw.w); // One distinct value for both signs of zero.
        } else {
            ++invalidAlpha;
        }

        const float input[]={v.x,v.y,v.z};
        bool neg=false, bright=false, bad=!std::isfinite(v.w);
        for (unsigned c=0;c<3;++c) {
            const auto x=input[c];
            if (!std::isfinite(x)) { ++invalid; bad=true; continue; }
            rgb[c].add(x);
            if (x<0) { ++negative; neg=true; }
            if (x>1) { ++above; bright=true; }
        }
        negativePixels+=neg;
        abovePixels+=bright;
        invalidPixels+=bad;

        // The three fields are independent. Exclude only the invalid lanes
        // from the error denominator. SDK 10.0.26100's blue denormal path
        // can shift by 113 for +0. Use its sign clamp for either signed zero.
        XMFLOAT3PK packed;
        XMStoreFloat3PK(&packed,XMVectorSet(v.x,v.y,v.z==0 ? -0.0f : v.z,0));
        XMFLOAT3 decoded;
        XMStoreFloat3(&decoded,XMLoadFloat3PK(&packed));
        const float output[]={decoded.x,decoded.y,decoded.z};
        for (unsigned c=0;c<3;++c) {
            if (!std::isfinite(input[c])) continue;
            if (!std::isfinite(output[c])) throw std::runtime_error("nonfinite decoded RGB");
            const double error=double(input[c])-output[c];
            squared+=error*error;
            peak=std::max(peak,std::abs(error));
            ++samples;
        }
        return v.w;
    }

    void read(const std::string& path, Count pixels, const char* hitPath=nullptr, unsigned spp=0) {
        auto file=openCapture(path,pixels*sizeof(XMHALF4),"RGBA16F");
        std::ifstream hitFile;
        if (hitPath) hitFile=openCapture(hitPath,pixels*sizeof(std::int32_t),"R32_SINT");
        std::array<XMHALF4,4096> block;
        std::array<std::int32_t,4096> ids;
        while (pixels) {
            const auto n=std::min<Count>(pixels,block.size());
            if (!file.read(reinterpret_cast<char*>(block.data()),std::streamsize(n*sizeof(XMHALF4))))
                throw std::runtime_error("short read: "+path);
            if (hitPath && !hitFile.read(reinterpret_cast<char*>(ids.data()),std::streamsize(n*sizeof(ids[0]))))
                throw std::runtime_error(std::string("short read: ")+hitPath);
            for (Count i=0;i<n;++i) {
                const float value=add(block[i]);
                if (!hitPath) continue;
                // Pre-reprojection alpha is either the exact sample budget or zero.
                const bool hit=ids[i]>=0;
                if (value!=(hit ? float(spp) : 0.f)) {
                    if (!mismatches) firstMismatch=hits+misses;
                    ++mismatches;
                }
                if (hit) ++hits;
                else ++misses;
            }
            pixels-=n;
        }
    }

    void report(unsigned width, unsigned height, Count files) const {
        std::cout << std::setprecision(17)
                  << "{\"width\":" << width << ",\"height\":" << height
                  << ",\"files\":" << files << ",\"pixels\":" << files*width*height
                  << ",\"rgb_min\":[";
        for (unsigned i=0;i<3;++i) { if (i) std::cout << ','; number(rgb[i].low); }
        std::cout << "],\"rgb_max\":[";
        for (unsigned i=0;i<3;++i) { if (i) std::cout << ','; number(rgb[i].high); }
        std::cout << "],\"negative_pixels\":" << negativePixels
                  << ",\"above_one_pixels\":" << abovePixels
                  << ",\"nonfinite_pixels\":" << invalidPixels
                  << ",\"negative_rgb\":" << negative
                  << ",\"above_one_rgb\":" << above
                  << ",\"nonfinite_rgb\":" << invalid
                  << ",\"alpha_min\":";
        number(alpha.low);
        std::cout << ",\"alpha_max\":";
        number(alpha.high);
        std::cout << ",\"alpha_nonzero\":" << nonzeroAlpha
                  << ",\"alpha_distinct\":" << history.count()
                  << ",\"nonfinite_alpha\":" << invalidAlpha
                  << ",\"r11g11b10_rgb_samples\":" << samples
                  << ",\"r11g11b10_rgb_rmse\":";
        if (samples) number(std::sqrt(squared/double(samples)));
        else std::cout << "null";
        std::cout << ",\"r11g11b10_rgb_max_abs_error\":";
        if (samples) number(peak);
        else std::cout << "null";
        if (hits || misses) {
            std::cout << ",\"hits\":" << hits << ",\"misses\":" << misses
                      << ",\"alpha_mismatches\":" << mismatches
                      << ",\"first_mismatch_index\":";
            if (mismatches) std::cout << firstMismatch;
            else std::cout << "null";
        }
        std::cout << "}\n";
    }
};
} // namespace

int main(int argc, char** argv) try {
    const bool verify=argc>=4 && std::string(argv[3])=="--verify-alpha";
    if (argc<4 || (verify && argc!=7))
        throw std::invalid_argument("gi_range WIDTH ROWS file.rgba16f [more.rgba16f ...]\n"
                                    "gi_range WIDTH ROWS --verify-alpha SPP packed.rgba16f hits.r32s");
    const auto width=positive(argv[1],"invalid width"), height=positive(argv[2],"invalid row count");
    const Count pixels=Count(width)*height, files=verify ? 1 : Count(argc-3);
    if (pixels>Count(std::numeric_limits<std::streamoff>::max())/sizeof(XMHALF4) ||
        pixels>std::numeric_limits<Count>::max()/files/3)
        throw std::invalid_argument("capture dimensions overflow");
    Audit audit;
    if (verify) {
        const auto spp=positive(argv[4],"expected SPP in 1..32");
        if (spp>32) throw std::invalid_argument("expected SPP in 1..32");
        audit.read(argv[5],pixels,argv[6],spp);
    } else {
        for (int i=3;i<argc;++i) audit.read(argv[i],pixels);
    }
    audit.report(width,height,files);
    if (audit.invalidPixels) {
        std::cerr << "nonfinite RGBA16F samples, statistics exclude invalid components\n";
        return 2;
    }
    if (audit.mismatches) {
        std::cerr << "alpha mismatch at pixel " << audit.firstMismatch << '\n';
        return 3;
    }
    return 0;
} catch (const std::exception& e) {
    std::cerr << "gi_range: " << e.what() << '\n';
    return 1;
}
