// Compare paired P6 and raw RGBA16F captures. The seam follows the actual worker split.
#include <DirectXPackedVector.h>
#include <algorithm>
#include <cmath>
#include <cstdio>
#include <fstream>
#include <limits>
#include <optional>
#include <stdexcept>
#include <vector>
#include <string>
using namespace DirectX::PackedVector;

struct Error {
    double squared = 0, peak = 0;
    size_t count = 0;
    void add(double d) {
        squared += d*d;
        peak = std::max(peak, std::abs(d));
        ++count;
    }
    double rms() const { return std::sqrt(squared/count); }
};

// Non-overlapping 8x8 RGB windows, population moments, unit channel weights.
struct Window {
    double a=0, b=0, aa=0, bb=0, ab=0, n=0;
    void add(double x, double y) {
        a+=x; b+=y; aa+=x*x; bb+=y*y; ab+=x*y; ++n;
    }
    double score() const {
        double x=a/n, y=b/n;
        const double c1=2.55*2.55, c2=7.65*7.65;
        return (2*x*y+c1)*(2*(ab/n-x*y)+c2) /
               ((x*x+y*y+c1)*((aa+bb)/n-x*x-y*y+c2));
    }
};

struct Image {
    std::ifstream color, light;
    std::vector<unsigned char> rgb;
    std::vector<HALF> rgba;
    Image(const std::string& base, int w, int h)
        : color(base+".ppm",std::ios::binary), light(base+".rgba16f",std::ios::binary), rgb(3*w), rgba(4*w) {
        color.exceptions(std::ios::failbit|std::ios::badbit);
        light.exceptions(std::ios::failbit|std::ios::badbit);
        std::string magic;
        int width, height, peak;
        color >> magic >> width >> height >> peak;
        if (magic!="P6" || width!=w || height!=h || peak!=255 || color.get()!='\n')
            throw std::runtime_error("PPM format mismatch");
    }
    void row() {
        color.read(reinterpret_cast<char*>(rgb.data()),rgb.size());
        light.read(reinterpret_cast<char*>(rgba.data()),rgba.size()*sizeof(HALF));
    }
};

static bool nearSeam(int y, int h, int split, int stripe) {
    if (!stripe) return !split || (y>=split-16 && y<split+16);
    return (y>=stripe && y%stripe<16) || (y%stripe>=stripe-16 && (y/stripe+1)*stripe<h);
}

int main(int argc, char** argv) try {
    if (argc!=7 && argc!=8 && argc!=11)
        throw std::runtime_error("compare ref dual width height splitY samples [stripe [prevRef prevDual prevSplit]]");
    int w=std::stoi(argv[3]), h=std::stoi(argv[4]), split=std::stoi(argv[5]), samples=std::stoi(argv[6]);
    const int stripe=argc>=8 ? std::stoi(argv[7]) : 0;
    const bool lanes=split==0;
    if (split<0 || split>=h || w<=0 || samples<=0 || stripe<0 || stripe>=h ||
        (lanes && (stripe || samples<2))) throw std::runtime_error("Invalid dimensions");
    Image a(argv[1],w,h), b(argv[2],w,h);
    std::optional<Image> oldA, oldB;
    const int oldSplit=argc==11 ? std::stoi(argv[10]) : split;
    if (argc==11) {
        if (oldSplit<0 || oldSplit>=h || (oldSplit==0)!=lanes)
            throw std::runtime_error("Invalid previous split");
        oldA.emplace(argv[8],w,h);
        oldB.emplace(argv[9],w,h);
    }
    Error rgb, seam, gi, giSeam, giHdr;
    constexpr float lowest=std::numeric_limits<float>::lowest();
    float refPeak=lowest, testPeak=lowest;
    int negativeRef=0, negativeTest=0, hdrPixels=0, hdrLost=0, hdrGained=0;
    // Scale Rec.709 weights to integers so equal FP16 luminances compare
    // exactly, including equal brightness from different RGB triplets.
    constexpr double weights[]={1063,3576,361};
    constexpr double scale=5000;
    double lumaChange=0, hdrChange=0, hdrReference=0;
    int hdrDarker=0, hdrBrighter=0;
    Error flicker, giFlicker, seamFlicker, giSeamFlicker, alpha;
    std::vector<Window> windows(3*((w+7)/8));
    double ssim=0;
    int blocks=0;
    int hits=0, reused=0, below=0, above=0;
    for (int y=0;y<h;++y) {
        a.row();
        b.row();
        const bool worker = stripe ? ((y/stripe)%2 == 0) : y>=split;
        if (oldA) { oldA->row(); oldB->row(); }
        const bool near = nearSeam(y,h,split,stripe);
        const bool unionSeam = near || nearSeam(y,h,oldSplit,stripe);
        for (int x=0;x<w;++x) {
            double delta[3];
            double refY=0, testY=0;
            float refMax=lowest, testMax=lowest;
            bool refNegative=false, testNegative=false;
            for (int c=0;c<3;c++) {
                int i=x*3+c, j=x*4+c;
                windows[3*(x/8)+c].add(a.rgb[i],b.rgb[i]);
                double d=int(a.rgb[i])-int(b.rgb[i]);
                const float ref=XMConvertHalfToFloat(a.rgba[j]), test=XMConvertHalfToFloat(b.rgba[j]);
                double g=ref-test;
                if (!std::isfinite(g)) throw std::runtime_error("Nonfinite GI");
                delta[c]=g;
                refY+=weights[c]*ref;
                testY+=weights[c]*test;
                refMax=std::max(refMax,ref);
                testMax=std::max(testMax,test);
                refNegative |= ref<0;
                testNegative |= test<0;
                rgb.add(d);
                gi.add(g);
                if (near) { seam.add(d); giSeam.add(g); }
                if (oldA) {
                    // Temporal change of the error, not scene motion.
                    const double td = d - (int(oldA->rgb[i])-int(oldB->rgb[i]));
                    const double tg = g - (XMConvertHalfToFloat(oldA->rgba[j])-XMConvertHalfToFloat(oldB->rgba[j]));
                    if (!std::isfinite(tg)) throw std::runtime_error("Nonfinite previous GI");
                    flicker.add(td);
                    giFlicker.add(tg);
                    if (unionSeam) { seamFlicker.add(td); giSeamFlicker.add(tg); }
                }
            }
            refPeak=std::max(refPeak,refMax);
            testPeak=std::max(testPeak,testMax);
            negativeRef+=refNegative;
            negativeTest+=testNegative;
            const double change=testY-refY;
            lumaChange+=change;
            // Use one reference mask for all channels, including highlights
            // which fell below the threshold in the dual-GPU result.
            if (refMax>1) {
                ++hdrPixels;
                hdrLost+=testMax<=1;
                hdrReference+=refY;
                hdrChange+=change;
                hdrDarker+=change<0;
                hdrBrighter+=change>0;
                for (double d:delta) giHdr.add(d);
            } else if (testMax>1) {
                ++hdrGained;
            }
            float history=XMConvertHalfToFloat(b.rgba[4*x+3]);
            float reference=XMConvertHalfToFloat(a.rgba[4*x+3]);
            if (!(history>=0 && history<=64 && reference>=0 && reference<=64))
                throw std::runtime_error("Invalid history");
            hits += history>0;
            alpha.add(history-reference);
            if (history>samples) {
                ++reused;
                if (!worker) ++above;
                else ++below;
            }
        }
        if (y%8==7 || y==h-1) {
            for (auto& window:windows) {
                ssim+=window.score();
                ++blocks;
                window={};
            }
        }
    }
    if (!hits) throw std::runtime_error("Missing surface pixels");
    std::printf("{\"ssim\":%.10g,\"rgb_rmse\":%.8g,\"rgb_max\":%.8g,\"seam_rmse\":%.8g,\"gi_rmse\":%.8g,"
                "\"gi_seam_rmse\":%.8g,\"hits\":%d,\"reused\":%d,\"master_reused\":%d,\"worker_reused\":%d,"
                "\"history_rmse\":%.8g,\"history_max\":%.8g",
                ssim/blocks,rgb.rms(),rgb.peak,seam.rms(),gi.rms(),giSeam.rms(),hits,reused,above,below,
                alpha.rms(),alpha.peak);
    std::printf(",\"gi_max\":%.10g,\"gi_ref_peak\":%.10g,\"gi_test_peak\":%.10g,"
                "\"gi_negative_ref_pixels\":%d,\"gi_negative_test_pixels\":%d,"
                "\"gi_hdr_pixels\":%d,\"gi_hdr_lost\":%d,\"gi_hdr_gained\":%d",
                gi.peak,refPeak,testPeak,negativeRef,negativeTest,hdrPixels,hdrLost,hdrGained);
    std::printf(",\"gi_luma_bias\":%.12g,\"gi_hdr_darker\":%d,\"gi_hdr_brighter\":%d",
                lumaChange/(scale*w*h),hdrDarker,hdrBrighter);
    if (hdrPixels)
        std::printf(",\"gi_hdr_rmse\":%.10g,\"gi_hdr_max\":%.10g,"
                    "\"gi_hdr_luma_bias\":%.12g,\"gi_hdr_ref_luma\":%.12g",
                    giHdr.rms(),giHdr.peak,hdrChange/(scale*hdrPixels),hdrReference/(scale*hdrPixels));
    else
        std::printf(",\"gi_hdr_rmse\":null,\"gi_hdr_max\":null,"
                    "\"gi_hdr_luma_bias\":null,\"gi_hdr_ref_luma\":null");
    if (oldA) std::printf(",\"temporal_rmse\":%.8g,\"gi_temporal_rmse\":%.8g,"
                          "\"seam_temporal_rmse\":%.8g,\"gi_seam_temporal_rmse\":%.8g",
                          flicker.rms(),giFlicker.rms(),seamFlicker.rms(),giSeamFlicker.rms());
    std::puts("}");
    return 0;
} catch (const std::exception& e) {
    std::fprintf(stderr,"%s\n",e.what());
    return 1;
}
