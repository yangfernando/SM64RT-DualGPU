// CPU audit of two consecutive spatial GI captures. Only the prior frame
// requires random access. Keep it packed and stream the other four planes.
#include <DirectXPackedVector.h>
#include <algorithm>
#include <array>
#include <charconv>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <fstream>
#include <iostream>
#include <limits>
#include <optional>
#include <stdexcept>
#include <string>
#include <vector>

namespace {
using namespace DirectX::PackedVector;
using Pixel=std::array<HALF,4>;
using Flow=std::array<HALF,2>;
using Color=std::array<float,4>;
constexpr size_t block=4096;
static_assert(sizeof(Pixel)==8 && sizeof(Flow)==4);

unsigned argument(const char* text, const char* name, unsigned lo, unsigned hi) {
    const auto end=text+std::strlen(text);
    unsigned n=0;
    const auto parsed=std::from_chars(text,end,n);
    if (parsed.ec!=std::errc{} || parsed.ptr!=end || n<lo || n>hi)
        throw std::invalid_argument(std::string("invalid ")+name);
    return n;
}

[[noreturn]] void fail(size_t i, const std::string& reason) {
    throw std::runtime_error("pixel "+std::to_string(i)+": "+reason);
}

template<class T> struct Plane {
    std::string path;
    std::ifstream file;
    std::array<T,block> data;

    Plane(const std::string& filename, size_t count)
        : path(filename),file(filename,std::ios::binary|std::ios::ate) {
        if (!file) throw std::runtime_error("cannot open "+path);
        if (file.tellg()!=static_cast<std::streamoff>(count*sizeof(T)))
            throw std::runtime_error("byte count mismatch: "+path);
        file.seekg(0);
    }

    void read(size_t start, size_t n) {
        if (!file.read(reinterpret_cast<char*>(data.data()),std::streamsize(n*sizeof(T))))
            fail(start,"short read: "+path);
    }
};

Color unpack(const Pixel& p) {
    return {XMConvertHalfToFloat(p[0]),XMConvertHalfToFloat(p[1]),
            XMConvertHalfToFloat(p[2]),XMConvertHalfToFloat(p[3])};
}

Color validate(const Pixel& p, size_t i, const char* name) {
    const Color c=unpack(p);
    for (float v:c)
        if (!std::isfinite(v)) fail(i,std::string(name)+" nonfinite GI");
    if (c[3]<0 || c[3]>64) fail(i,std::string(name)+" alpha outside [0,64]");
    return c;
}

// Bound binary16 round-to-nearest error (including subnormals) at the
// endpoint, plus float arithmetic error at the scale of the lerp inputs.
float tolerance(float endpoint, float scale) {
    return std::max(std::abs(endpoint),0x1p-14f)*0x1p-11f
           +4*std::numeric_limits<float>::epsilon()*scale;
}

// Slots are frame-local. The host replay supplies per-type creation ordinals
// in slot order after checking both devices against the host lifecycle.
struct Binding {
    std::uint64_t instance,mesh,upload;
};

struct CapturedIds {
    size_t offset;
    std::vector<Binding> bindings;
    std::vector<std::int32_t> ids;

    CapturedIds(const std::string& base, size_t first, size_t pixels) : offset(first) {
        auto number=[]() {
            std::string token;
            std::uint64_t v=0;
            if (std::cin>>token) {
                const auto end=token.data()+token.size();
                const auto result=std::from_chars(token.data(),end,v);
                if (result.ec==std::errc{} && result.ptr==end && v) return v;
            }
            throw std::invalid_argument("invalid or missing slot data");
        };
        const auto count=number();
        if (count>(1u<<24)) throw std::invalid_argument("too many DXR slots");
        for (size_t s=0;s<count;++s) {
            Binding b{number(),number(),number()};
            if (s && bindings.back().instance>=b.instance)
                throw std::invalid_argument("unordered instance ordinals");
            bindings.push_back(b);
        }
        Plane<std::int32_t> plane(base+"-master-id.r32s",pixels-first);
        ids.reserve(pixels-first);
        for (size_t start=first;start<pixels;start+=block) {
            const auto n=std::min(pixels-start,block);
            plane.read(start,n);
            for (size_t k=0;k<n;++k) {
                const auto id=plane.data[k];
                if (id < -1 || (id>=0 && size_t(id)>=bindings.size())) fail(start+k,"invalid slot");
                ids.push_back(id);
            }
        }
    }

    void check(size_t i,bool hit) const {
        if (i>=offset && (ids[i-offset]>=0)!=hit) fail(i,"Primary and GI disagree on hit");
    }
};

struct Origins {
    CapturedIds prior,current;
    size_t both=0,currentOnly=0,previousOnly=0,neither=0;
    size_t same=0,moved=0,replaced=0,changedMesh=0,reuploaded=0,sharedMesh=0;
    size_t strong=0;
    float maxRetained=0;

    Origins(const std::string& before,const std::string& after,size_t oldOffset,size_t offset,size_t pixels)
        : prior(before,oldOffset,pixels),current(after,offset,pixels) {
        std::string extra;
        if (std::cin>>extra) throw std::invalid_argument("extra slot data");
    }

    void record(size_t i,size_t p,float retained,float batch) {
        if (i<current.offset) {
            if (p<prior.offset) ++neither;
            else ++previousOnly;
            return;
        }
        if (p<prior.offset) { ++currentOnly; return; }
        ++both;
        const auto a=prior.ids[p-prior.offset],b=current.ids[i-current.offset];
        const auto& from=prior.bindings[a];
        const auto& to=current.bindings[b];
        if (from.instance==to.instance) {
            ++same;
            moved+=a!=b;
            changedMesh+=from.mesh!=to.mesh;
        } else {
            replaced+=a==b;
            sharedMesh+=from.mesh==to.mesh;
            strong+=retained>=batch;
            maxRetained=std::max(maxRetained,retained);
        }
        reuploaded+=from.mesh==to.mesh && from.upload!=to.upload;
    }

    void print() const {
        std::cout << ",\"origins\":{\"covered\":" << both
                  << ",\"current_only\":" << currentOnly << ",\"previous_only\":" << previousOnly
                  << ",\"neither\":" << neither << ",\"same_instance\":" << same
                  << ",\"different_instance\":" << both-same << ",\"same_instance_moved_slot\":" << moved
                  << ",\"different_instance_same_slot\":" << replaced
                  << ",\"same_instance_changed_mesh\":" << changedMesh
                  << ",\"same_mesh_reuploaded\":" << reuploaded
                  << ",\"different_instance_same_mesh\":" << sharedMesh
                  << ",\"different_instance_half_or_more\":" << strong
                  << ",\"different_instance_max_retained\":" << maxRetained << "}";
    }
};

struct Audit {
    unsigned width,height,samples,oldSplit,split;
    size_t hits=0,reused=0,toWorker=0,toMaster=0,motion=0;
    std::optional<Origins> origins{};

    void inspect(size_t i, const Pixel& batch, const Pixel& output, const Flow& flow,
                 const std::vector<Pixel>& previous) {
        const auto b=validate(batch,i,"batch");
        const auto o=validate(output,i,"output");
        if (origins) origins->current.check(i,b[3]>0);
        if (b[3]==0) {
            if (batch!=output) fail(i,"miss changed");
            return;
        }
        if (b[3]!=float(samples)) fail(i,"batch alpha differs from samples");
        ++hits;
        if (o[3]<b[3]) fail(i,"output alpha lost batch samples");
        // A small positive retained weight can round away in FP16 alpha.
        if (o[3]==b[3]) return;

        const auto x=unsigned(i%width),y=unsigned(i/width);
        const float u=float(x)+0.5f+XMConvertHalfToFloat(flow[0]);
        const float v=float(y)+0.5f+XMConvertHalfToFloat(flow[1]);
        // Match the shader's bounds check before conversion, including NaNs.
        if (!(u>=0 && v>=0 && u<float(width) && v<float(height)))
            fail(i,"reused with invalid prior coordinates");
        const unsigned priorX=unsigned(std::floor(u)),priorY=unsigned(std::floor(v));
        const auto p=unpack(previous[size_t(priorY)*width+priorX]);
        if (p[3]<=0) fail(i,"reused empty history");
        const float cap=std::min(64.f,b[3]+p[3]);
        if (o[3]>cap+tolerance(cap,cap)) fail(i,"output alpha exceeds available history");
        // Reconstruct the range of totals that encode to this half alpha.
        // Include both nearest-even and truncating typed UAV writes. The
        // latter can discard almost one full half-precision step.
        // The shader interpolates with the unrounded total, so comparing
        // against a single blend computed from the stored alpha is too strict.
        const float totalLo=(XMConvertHalfToFloat(HALF(output[3]-1))+o[3])*.5f;
        const float totalHi=std::min(cap,XMConvertHalfToFloat(HALF(output[3]+1)));
        const float wLo=b[3]/totalHi, wHi=b[3]/totalLo;
        for (size_t c=0;c<3;++c) {
            const auto lo=std::min(b[c],p[c]),hi=std::max(b[c],p[c]);
            const float scale=std::max(std::abs(lo),std::abs(hi));
            if (o[c]<lo-tolerance(lo,scale) || o[c]>hi+tolerance(hi,scale))
                fail(i,"reused RGB outside blend interval, channel "+std::to_string(c));
            const float edge0=p[c]+wLo*(b[c]-p[c]);
            const float edge1=p[c]+wHi*(b[c]-p[c]);
            const float near=tolerance(o[c],scale);
            const float next=XMConvertHalfToFloat(HALF(output[c]+1));
            const float step=std::isfinite(next) ? std::abs(next-o[c]) : 32.f;
            const float far=step+4*std::numeric_limits<float>::epsilon()*scale;
            if (o[c]<std::min(edge0,edge1)-(o[c]>=0 ? far : near) ||
                o[c]>std::max(edge0,edge1)+(o[c]<=0 ? far : near))
                fail(i,"RGB inconsistent with history weight, channel "+std::to_string(c));
        }

        ++reused;
        if (origins) origins->record(i,size_t(priorY)*width+priorX,o[3]-b[3],b[3]);
        const bool worker=y>=split,oldWorker=priorY>=oldSplit;
        toWorker+=worker && !oldWorker;
        toMaster+=!worker && oldWorker;
        motion+=oldWorker!=(y>=oldSplit);
    }

    void print() const {
        const size_t w=width;
        std::cout << "{\"pixels\":" << w*height << ",\"hits\":" << hits
                  << ",\"reused\":" << reused
                  << ",\"moved_to_worker\":" << (oldSplit>split ? w*(oldSplit-split) : 0)
                  << ",\"moved_to_master\":" << (split>oldSplit ? w*(split-oldSplit) : 0)
                  << ",\"reused_to_worker\":" << toWorker
                  << ",\"reused_to_master\":" << toMaster
                  << ",\"motion_crossed\":" << motion;
        if (origins) origins->print();
        std::cout << "}\n";
    }
};
} // namespace

int main(int argc, char** argv) try {
    const bool origins=argc==9 && std::strcmp(argv[8],"--origins")==0;
    if (origins) --argc;
    const bool reset=argc==6 && std::strcmp(argv[4],"--reset")==0;
    if (!reset && argc!=8) throw std::invalid_argument(
        "history_diff WIDTH HEIGHT SAMPLES (OLD_SPLIT SPLIT previousBase currentBase [--origins] | --reset currentBase)");
    constexpr auto maxDim=std::numeric_limits<unsigned>::max();
    const auto width=argument(argv[1],"width",1,maxDim);
    const auto height=argument(argv[2],"height",1,maxDim);
    const auto samples=argument(argv[3],"samples",1,32);
    const auto count=std::uint64_t(width)*height;
    if (count>std::uint64_t(std::numeric_limits<std::streamoff>::max())/sizeof(Pixel)
        || count>std::vector<Pixel>().max_size())
        throw std::invalid_argument("GI dimensions overflow");
    const size_t pixels=size_t(count);
    const std::string current=argv[argc-1];
    if (reset) {
        Plane<Pixel> output(current+".rgba16f",pixels);
        size_t hits=0;
        for (size_t start=0;start<pixels;start+=block) {
            const auto n=std::min(pixels-start,block);
            output.read(start,n);
            for (size_t k=0;k<n;++k) {
                const auto weight=validate(output.data[k],start+k,"reset")[3];
                if (weight!=0 && weight!=float(samples)) fail(start+k,"invalid reset alpha");
                hits+=weight!=0;
            }
        }
        std::cout << "{\"pixels\":" << pixels << ",\"hits\":" << hits << "}\n";
        return 0;
    }
    Audit audit{width,height,samples,argument(argv[4],"oldSplit",0,height),argument(argv[5],"split",0,height)};
    if (origins) audit.origins.emplace(argv[6],current,size_t(audit.oldSplit)*width,size_t(audit.split)*width,pixels);
    Plane<Pixel> previous(std::string(argv[6])+".rgba16f",pixels);
    Plane<Pixel> cached(current+"-prev.rgba16f",pixels);
    Plane<Pixel> batch(current+"-batch.rgba16f",pixels);
    Plane<Flow> flow(current+"-flow.rg16f",pixels);
    Plane<Pixel> output(current+".rgba16f",pixels);

    std::vector<Pixel> history;
    history.reserve(pixels);
    for (size_t start=0;start<pixels;start+=block) {
        const auto n=std::min(pixels-start,block);
        previous.read(start,n);
        cached.read(start,n);
        for (size_t k=0;k<n;++k) {
            const auto& p=previous.data[k];
            // Compare all four raw half words, including signed zeros.
            if (p!=cached.data[k]) fail(start+k,"previous frame differs from cached history");
            const auto value=validate(p,start+k,"previous");
            if (audit.origins) audit.origins->prior.check(start+k,value[3]>0);
            history.push_back(p);
        }
    }
    for (size_t start=0;start<pixels;start+=block) {
        const auto n=std::min(pixels-start,block);
        batch.read(start,n);
        flow.read(start,n);
        output.read(start,n);
        for (size_t k=0;k<n;++k)
            audit.inspect(start+k,batch.data[k],output.data[k],flow.data[k],history);
    }
    audit.print();
    return 0;
} catch (const std::exception& e) {
    std::cerr << "history_diff: " << e.what() << '\n';
    return 1;
}
