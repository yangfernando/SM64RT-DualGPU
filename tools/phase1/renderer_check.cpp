// Headless D3D12 compute renderer. No RT64 or game resources.
// Checks GPU composition against a full-frame dispatch on the selected master.
#define NOMINMAX
#include "d3d_context.h"
#include "mgpu_pt_core/frame_partition.h"
#include <DirectXPackedVector.h>
#include <d3dcompiler.h>
#include <charconv>
#include <cstring>
#include <iostream>
#include <optional>
#include <string_view>

namespace {
using namespace mgpu::d3d;
using namespace mgpu::transfer_detail;
constexpr auto format = DXGI_FORMAT_R16G16B16A16_FLOAT;
constexpr char source[] = R"(
cbuffer Frame : register(b0) {
    uint width, height, rows, firstY;
    uint frame; float shift; uint stripeRows, workerPass;
    uint budget, localSamples;
}
RWTexture2D<float4> result : register(u0);
[numthreads(8,8,1)]
void main(uint3 local : SV_DispatchThreadID) {
    if (local.x >= width || local.y >= rows) return;
    uint globalY = local.y + firstY;
    if (stripeRows != 0) globalY += (local.y / stripeRows) * stripeRows;
    uint2 pixel = uint2(local.x, globalY);
    float3 sum = 0;
    // Both lanes index the same full-budget sequence as the reference.
    // Odd budgets assign the extra path to the worker (even IDs).
    uint first = localSamples < budget && workerPass == 0 ? 1 : 0;
    uint stepSize = localSamples < budget ? 2 : 1;
    [loop] for (uint s=first; s<budget; s+=stepSize) {
        float2 offset = budget == 4 ? float2(s & 1, s >> 1)*.5 + .25 :
            float2((s+.5)/budget, frac(float(reversebits(s))*2.3283064365386963e-10 + .5/budget));
        float2 uv = (2*(float2(pixel)+offset)-float2(width,height))/float(height);
        float3 ray = normalize(float3(uv.x, shift-uv.y, 1.65));
        float3 center = float3(.28*sin(frame*.13), 0, 3.2);
        float a = dot(center, ray);
        float disc = a*a-dot(center,center)+1.4;
        float3 sky = lerp(float3(.14,.22,.38),float3(.75,.87,1),.5+.5*ray.y);
        if (disc>0) {
            float3 n = normalize((a-sqrt(disc))*ray-center);
            float light = .12+.88*saturate(dot(n,normalize(float3(-.6,.8,-.4))));
            sum += float3(.92,.44,.17)*light;
        } else sum += sky;
    }
    uint2 dstPixel = workerPass != 0 ? local.xy : pixel;
    // Signed exact FP16 frame numbers identify the source GPU even on
    // flat regions where a wrong row could have identical RGB.
    result[dstPixel] = float4(sum/float(localSamples),workerPass ? -float(frame) : float(frame));
})";

constexpr char mergeSource[] = R"(
cbuffer Merge : register(b0) { uint width, height, masterSamples, workerSamples, frame; }
Texture2D<float4> masterImage : register(t0);
Texture2D<float4> workerImage : register(t1);
RWTexture2D<float4> merged : register(u0);
[numthreads(8,8,1)]
void main(uint3 local : SV_DispatchThreadID) {
    if (local.x >= width || local.y >= height) return;
    float4 a = masterImage.Load(int3(local.xy,0));
    float4 b = workerImage.Load(int3(local.xy,0));
    float3 rgb = (masterSamples*a.rgb + workerSamples*b.rgb)/float(masterSamples+workerSamples);
    // Never hide a stale lane by averaging the frame tags.
    merged[local.xy] = float4(rgb, a.a==float(frame) && b.a==-float(frame) ? a.a : 0.0);
})";

struct Policy {
    mgpu::FramePartitionPolicy partition;
    unsigned samples=0;
    bool adaptive() const { return partition.mode==mgpu::FramePartitionMode::Adaptive; }
};

Policy parsePolicy(std::string_view mode) {
    using Mode=mgpu::FramePartitionMode;
    if (mode=="adaptive") return {{Mode::Adaptive}};
    if (mode=="stripe64") return {{Mode::Stripe,64}};
    if (mode=="stripe128") return {{Mode::Stripe,128}};
    if (mode=="bottom12") return {{Mode::Bottom,12}};
    if (mode=="bottom25") return {{Mode::Bottom,25}};
    if (mode=="bottom50") return {{Mode::Bottom,50}};
    if (mode=="bottom75") return {{Mode::Bottom,75}};
    if (mode=="bottom87") return {{Mode::Bottom,87}};
    if (mode=="sample2") return {{Mode::Sample},2};
    if (mode=="sample3") return {{Mode::Sample},3};
    if (mode=="sample8") return {{Mode::Sample},8};
    throw std::invalid_argument("unsupported GPU partition mode");
}

void checkCoverage(const mgpu::Partition& plan, unsigned height) {
    if (!plan.master_rows || plan.master_rows>=height || plan.worker_rows!=height-plan.master_rows)
        throw std::runtime_error("invalid partition size");
    if (!plan.stripe_rows && plan.global_y(0,false)!=0)
        throw std::runtime_error("expected worker at bottom");
    std::vector<unsigned char> covered(height);
    const auto claim=[&](unsigned y) {
        if (y>=height || covered[y]) throw std::runtime_error("overlapping or invalid row");
        covered[y]=1;
    };
    for (unsigned y=0;y<plan.master_rows;++y) claim(plan.global_y(y,false));
    unsigned packed=0;
    for (const auto& span:plan.worker_spans) {
        if (!span.rows || span.packed_y!=packed || span.rows>plan.worker_rows-packed)
            throw std::runtime_error("non-contiguous packed rows");
        for (unsigned j=0;j<span.rows;++j) {
            const auto y=plan.global_y(packed++,true);
            if (y!=span.global_y+j) throw std::runtime_error("worker and merge coordinates differ");
            claim(y);
        }
    }
    if (packed!=plan.worker_rows || std::find(covered.begin(),covered.end(),0)!=covered.end())
        throw std::runtime_error("incomplete partition coverage");
}

struct Kernel {
    ComPtr<ID3D12RootSignature> root;
    ComPtr<ID3D12PipelineState> pipeline;
    ComPtr<ID3D12DescriptorHeap> heap;
    ComPtr<ID3D12Resource> image;
    unsigned width, height;

    Kernel(ID3D12Device* d, unsigned w, unsigned h, ID3DBlob* shader, unsigned constants, unsigned inputs)
        : width(w), height(h) {
        auto desc = texture_desc(Layout(w,h,8,1),format);
        desc.Flags = D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS;
        image=local(d,desc,D3D12_HEAP_TYPE_DEFAULT,D3D12_RESOURCE_STATE_COMMON);
        D3D12_DESCRIPTOR_HEAP_DESC hd{};
        hd.NumDescriptors=1+inputs;
        hd.Flags=D3D12_DESCRIPTOR_HEAP_FLAG_SHADER_VISIBLE;
        check(d->CreateDescriptorHeap(&hd,IID_PPV_ARGS(&heap)),"create UAV heap");
        d->CreateUnorderedAccessView(image.Get(),nullptr,nullptr,heap->GetCPUDescriptorHandleForHeapStart());
        D3D12_DESCRIPTOR_RANGE ranges[]={{D3D12_DESCRIPTOR_RANGE_TYPE_UAV,1,0,0,0},
                                         {D3D12_DESCRIPTOR_RANGE_TYPE_SRV,inputs,0,0,1}};
        D3D12_ROOT_PARAMETER param[2]{};
        param[0].ParameterType=D3D12_ROOT_PARAMETER_TYPE_32BIT_CONSTANTS;
        param[0].Constants={0,0,constants};
        param[1].ParameterType=D3D12_ROOT_PARAMETER_TYPE_DESCRIPTOR_TABLE;
        param[1].DescriptorTable={inputs ? 2u : 1u,ranges};
        D3D12_ROOT_SIGNATURE_DESC rd{};
        rd.NumParameters=2;
        rd.pParameters=param;
        ComPtr<ID3DBlob> blob;
        check(D3D12SerializeRootSignature(&rd,D3D_ROOT_SIGNATURE_VERSION_1,&blob,nullptr),"serialize root");
        check(d->CreateRootSignature(0,blob->GetBufferPointer(),blob->GetBufferSize(),IID_PPV_ARGS(&root)),"create root");
        D3D12_COMPUTE_PIPELINE_STATE_DESC pd{};
        pd.pRootSignature=root.Get();
        pd.CS={shader->GetBufferPointer(),shader->GetBufferSize()};
        check(d->CreateComputePipelineState(&pd,IID_PPV_ARGS(&pipeline)),"create compute pipeline");
    }
    template<class Params> void bind(ID3D12GraphicsCommandList* cmd, const Params& params) {
        static_assert(sizeof(Params)%sizeof(UINT)==0);
        transition(cmd,image.Get(),D3D12_RESOURCE_STATE_COMMON,D3D12_RESOURCE_STATE_UNORDERED_ACCESS);
        auto* heaps=heap.Get();
        cmd->SetDescriptorHeaps(1,&heaps);
        cmd->SetPipelineState(pipeline.Get());
        cmd->SetComputeRootSignature(root.Get());
        cmd->SetComputeRoot32BitConstants(0,UINT(sizeof(Params)/sizeof(UINT)),&params,0);
        cmd->SetComputeRootDescriptorTable(1,heap->GetGPUDescriptorHandleForHeapStart());
    }
};

struct Renderer : Kernel {
    Batch batch;
    Timestamps timestamps;
    ID3D12CommandQueue* queue;

    Renderer(ID3D12Device* d, ID3D12CommandQueue* q, unsigned w, unsigned h, ID3DBlob* shader)
        : Kernel(d,w,h,shader,10,0), batch(d), queue(q) {
        timestamps.init(d,q);
    }
    void render(unsigned serial, float shift, unsigned budget, unsigned localSamples,
                const mgpu::Partition* plan=nullptr, bool workerPass=false) {
        const unsigned rows=plan ? (workerPass ? plan->worker_rows : plan->master_rows) : height;
        const unsigned firstY=plan ? plan->global_y(0,workerPass) : 0;
        struct { unsigned w,h,count,start,frame; float pitch; unsigned stripe,worker,budget,samples; }
            params{width,height,rows,firstY,serial,shift,plan ? plan->stripe_rows : 0u,
                   unsigned(workerPass),budget,localSamples};
        static_assert(sizeof(params)==10*sizeof(UINT));
        auto cmd=batch.begin();
        bind(cmd,params);
        timestamps.mark(cmd,0);
        cmd->Dispatch((width+7)/8,(rows+7)/8,1);
        timestamps.mark(cmd,1);
        transition(cmd,image.Get(),D3D12_RESOURCE_STATE_UNORDERED_ACCESS,D3D12_RESOURCE_STATE_COMMON);
        timestamps.resolve(cmd);
        batch.close();
        batch.submit(queue);
    }
};

struct SampleMerger : Kernel {
    SampleMerger(ID3D12Device* d, unsigned w, unsigned h, ID3DBlob* shader)
        : Kernel(d,w,h,shader,5,2) {}
    void record(ID3D12Device* d, ID3D12GraphicsCommandList* cmd, ID3D12Resource* primary,
                ID3D12Resource* imported, mgpu::SamplePartition counts, unsigned frame) {
        // The merge batch waits for its prior fence before these descriptors
        // are updated for the next imported ring slot.
        auto cpu=heap->GetCPUDescriptorHandleForHeapStart();
        const auto step=d->GetDescriptorHandleIncrementSize(D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV);
        for (auto src : {primary,imported}) {
            cpu.ptr+=step;
            d->CreateShaderResourceView(src,nullptr,cpu);
            transition(cmd,src,D3D12_RESOURCE_STATE_COMMON,D3D12_RESOURCE_STATE_NON_PIXEL_SHADER_RESOURCE);
        }
        const UINT params[]={width,height,counts.master_samples,counts.worker_samples,frame};
        bind(cmd,params);
        cmd->Dispatch((width+7)/8,(height+7)/8,1);
        transition(cmd,image.Get(),D3D12_RESOURCE_STATE_UNORDERED_ACCESS,D3D12_RESOURCE_STATE_COMMON);
        for (auto src : {primary,imported})
            transition(cmd,src,D3D12_RESOURCE_STATE_NON_PIXEL_SHADER_RESOURCE,D3D12_RESOURCE_STATE_COMMON);
    }
};

// The primary dispatch already wrote its own global rows in this full-size texture.
// Copy only the valid packed rows from the imported slot, leaving a complete
// GPU-local image available for subsequent passes even without readback.
void mergeWorker(ID3D12GraphicsCommandList* cmd, ID3D12Resource* primary,
                 ID3D12Resource* imported, unsigned width, const mgpu::Partition& plan) {
    const auto dst=subresource(primary), src=subresource(imported);
    transition(cmd,primary,D3D12_RESOURCE_STATE_COMMON,D3D12_RESOURCE_STATE_COPY_DEST);
    transition(cmd,imported,D3D12_RESOURCE_STATE_COMMON,D3D12_RESOURCE_STATE_COPY_SOURCE);
    for (const auto& span:plan.worker_spans) {
        const D3D12_BOX box{0,span.packed_y,0,width,span.packed_y+span.rows,1};
        cmd->CopyTextureRegion(&dst,0,span.global_y,0,&src,&box);
    }
    transition(cmd,imported,D3D12_RESOURCE_STATE_COPY_SOURCE,D3D12_RESOURCE_STATE_COMMON);
    transition(cmd,primary,D3D12_RESOURCE_STATE_COPY_DEST,D3D12_RESOURCE_STATE_COMMON);
}

struct Readback {
    D3D12_PLACED_SUBRESOURCE_FOOTPRINT fp;
    ComPtr<ID3D12Resource> buffer;
    Readback(ID3D12Device* d, ID3D12Resource* image) : fp(footprint(d,image->GetDesc())) {
        buffer=local(d,buffer_desc(UINT64(fp.Footprint.RowPitch)*fp.Footprint.Height),
                     D3D12_HEAP_TYPE_READBACK,D3D12_RESOURCE_STATE_COPY_DEST);
    }
    void copyImage(ID3D12GraphicsCommandList* cmd, ID3D12Resource* src) {
        auto to=linear(buffer.Get(),fp), from=subresource(src);
        transition(cmd,src,D3D12_RESOURCE_STATE_COMMON,D3D12_RESOURCE_STATE_COPY_SOURCE);
        cmd->CopyTextureRegion(&to,0,0,0,&from,nullptr);
        transition(cmd,src,D3D12_RESOURCE_STATE_COPY_SOURCE,D3D12_RESOURCE_STATE_COMMON);
    }
    std::vector<unsigned short> pixels() const {
        auto& f=fp.Footprint;
        std::vector<unsigned short> out(size_t(f.Width)*f.Height*4);
        void* data=nullptr;
        check(buffer->Map(0,nullptr,&data),"map output");
        for (unsigned y=0;y<f.Height;++y)
            std::memcpy(out.data()+size_t(y)*f.Width*4,static_cast<char*>(data)+size_t(y)*f.RowPitch,size_t(f.Width)*8);
        D3D12_RANGE empty{};
        buffer->Unmap(0,&empty);
        return out;
    }
};

struct Error {
    double peak=0, rmse=0;
    size_t workerPixels=0;
};

Error compare(const std::vector<unsigned short>& actual, const std::vector<unsigned short>& expected,
              unsigned frame, unsigned width, unsigned height, unsigned workerRows, Policy policy) {
    using namespace DirectX::PackedVector;
    if (actual.size()!=expected.size() || actual.empty() || actual.size()!=size_t(width)*height*4)
        throw std::runtime_error("invalid frame size");
    const auto tag=XMConvertFloatToHalf(float(frame));
    const auto workerTag=XMConvertFloatToHalf(-float(frame));
    const bool splitSamples=policy.samples!=0;
    size_t workerPixels=0;
    unsigned short ownerTag=tag;
    size_t nextRow=0;
    double peak=0, squared=0;
    for (size_t j=0;j<actual.size();j+=4) {
        if (j==nextRow) {
            const auto y=j/(4*width);
            // Independent oracle, without calling Partition::global_y or using the copy spans.
            const bool worker=policy.partition.mode==mgpu::FramePartitionMode::Stripe
                ? (y/policy.partition.extent)%2==0 : y>=height-workerRows;
            ownerTag=!splitSamples && worker ? workerTag : tag;
            nextRow+=4*width;
        }
        if (actual[j+3]!=ownerTag || expected[j+3]!=tag)
            throw std::runtime_error("wrong GPU or stale tag at frame "+std::to_string(frame)+
                                     " x="+std::to_string(j/4%width)+" y="+std::to_string(j/4/width));
        if (splitSamples || actual[j+3]==workerTag) ++workerPixels;
        for (size_t c=j;c<j+3;++c) {
            if ((actual[c]&0x7c00)==0x7c00 || (expected[c]&0x7c00)==0x7c00)
                throw std::runtime_error("nonfinite RGB in GPU image");
            if (actual[c]==expected[c]) continue;
            if (!splitSamples)
                throw std::runtime_error("pixel mismatch at frame "+std::to_string(frame)+" pixel "+
                                         std::to_string(j/4));
            const double delta=double(XMConvertHalfToFloat(actual[c]))-XMConvertHalfToFloat(expected[c]);
            peak=std::max(peak,std::abs(delta));
            squared+=delta*delta;
        }
    }
    const double rms=std::sqrt(squared/double(actual.size()/4*3));
    // This scene has linear RGB in [0,1]. FP16 lane means and the recombined
    // result round separately. Spatial merges still require bitwise equality.
    if (peak>1./1024 || rms>1./2048)
        throw std::runtime_error("sample error at frame "+std::to_string(frame)+
                                 " peak="+std::to_string(peak)+" rmse="+std::to_string(rms));
    if (workerPixels!=size_t(width)*workerRows) throw std::runtime_error("worker pixel count");
    return {peak,rms,workerPixels};
}

void verify(const Devices& devices, unsigned width, unsigned height, ID3DBlob* shader,
            ID3DBlob* mergeShader, Policy policy, bool directCopy) {
    auto m=devices.m.device.Get(), w=devices.w.device.Get();
    auto mq=devices.direct_m.Get(), wq=devices.direct_w.Get();
    Renderer primary(m,mq,width,height,shader), worker(w,wq,width,height,shader), full(m,mq,width,height,shader);
    const unsigned budget=policy.samples ? policy.samples : 4;
    const auto counts=policy.samples ? mgpu::sample_partition(budget) : mgpu::SamplePartition{budget,budget};
    std::optional<SampleMerger> merger;
    if (policy.samples) merger.emplace(m,width,height,mergeShader);
    auto* output=merger ? merger->image.Get() : primary.image.Get();
    Readback assembled(m,output), reference(m,full.image.Get());
    Batch merge(m), copy(m);
    mgpu::Transfer link(m,w,width,height,format,4,false,directCopy ? mq : nullptr,directCopy ? wq : nullptr);
    if (link.on_render_queues()!=directCopy) throw std::runtime_error("unexpected transfer queues");
    std::cerr<<"transfer="<<(link.on_render_queues() ? "DIRECT" : "COPY")<<" "<<width<<"x"<<height<<'\n';
    mgpu::FramePartitioner partitioner(policy.partition,true,true,2,budget);
    mgpu::CameraMotion motion;
    mgpu::Partition plan{};
    if (!policy.adaptive()) plan=partitioner.begin(height);
    LARGE_INTEGER hz{};
    QueryPerformanceFrequency(&hz);
    unsigned firstRows=0;
    bool moved=false;
    for (unsigned i=1;i<=48;++i) {
        const double pitch=i<=24 ? i*.003 : -.25+.004*(i-25);
        bool cut;
        if (policy.adaptive()) {
            plan=partitioner.begin(height,{std::sin(pitch),std::cos(pitch),1.04});
            cut=partitioner.pose().cut;
        } else {
            cut=motion.advance(std::sin(pitch),std::cos(pitch),1.04,height).cut;
        }
        if (cut!=(i==25))
            throw std::runtime_error("unexpected cut state at frame "+std::to_string(i));
        const auto* region=policy.samples ? nullptr : &plan;
        if (region) checkCoverage(plan,height);
        const unsigned workerRows=plan.worker_rows;
        if (i==1) firstRows=workerRows;
        moved |= workerRows!=firstRows;
        const float shift=float(std::tan(pitch)*1.65);
        LARGE_INTEGER start{};
        QueryPerformanceCounter(&start);
        worker.render(i,shift,budget,counts.worker_samples,region,true);
        primary.render(i,shift,budget,counts.master_samples,region);
        link.send(wq,worker.image.Get(),i,workerRows);
        // receive queues the import wait on the master's DIRECT queue.
        // Release the slot on that queue after the final GPU read of it.
        auto imported=link.receive(mq,i);
        auto* mergeCmd=merge.begin();
        if (merger) merger->record(m,mergeCmd,primary.image.Get(),imported,counts,i);
        else mergeWorker(mergeCmd,primary.image.Get(),imported,width,plan);
        merge.close();
        merge.submit(mq);
        link.release(mq,i);

        // Only the verifier needs the reference dispatch and CPU-visible copies.
        full.render(i,shift,budget,budget);
        auto cmd=copy.begin();
        assembled.copyImage(cmd,output);
        reference.copyImage(cmd,full.image.Get());
        copy.close();
        copy.submit(mq);
        copy.wait();
        const auto a=primary.timestamps.read(mq), b=worker.timestamps.read(wq);
        const auto out=link.timing(i,false), in=link.timing(i,true);
        const auto elapsed=[&](UINT64 end) {
            if (end<=UINT64(start.QuadPart)) throw std::runtime_error("missing calibrated timestamp");
            return 1000.*double(end-start.QuadPart)/double(hz.QuadPart);
        };
        if (policy.adaptive())
            partitioner.finish({elapsed(a.end_qpc),elapsed(in.end_qpc),a.active_ms,b.active_ms,out.active_ms,
                                double(plan.worker_rows)*width*8});
        const auto error=compare(assembled.pixels(),reference.pixels(),i,width,height,workerRows,policy);
        std::cout<<width<<','<<height<<','<<i<<','<<workerRows<<','<<cut
                 <<','<<a.active_ms<<','<<b.active_ms<<','<<out.active_ms<<','<<in.active_ms
                 <<','<<counts.master_samples<<','<<counts.worker_samples<<','<<error.peak<<','<<error.rmse
                 <<','<<error.workerPixels<<'\n';
    }
    link.drain();
    if (policy.adaptive() && !moved) throw std::runtime_error("partition did not move during validation");
}

unsigned indexOf(const char* text) {
    unsigned value=0;
    auto end=text+std::strlen(text);
    auto result=std::from_chars(text,end,value);
    if (result.ec!=std::errc{} || result.ptr!=end || value>65535)
        throw std::invalid_argument("invalid adapter index");
    return value;
}

ComPtr<ID3DBlob> compileShader(std::string_view code) {
    ComPtr<ID3DBlob> shader, errors;
    auto hr=D3DCompile(code.data(),code.size(),nullptr,nullptr,nullptr,"main","cs_5_1",
                       D3DCOMPILE_OPTIMIZATION_LEVEL3,0,&shader,&errors);
    if (errors) std::cerr<<static_cast<const char*>(errors->GetBufferPointer());
    check(hr,"compile renderer");
    return shader;
}
} // namespace

int main(int argc,char** argv) try {
    if (argc<3 || argc>5 || (argc==5 && std::string_view(argv[4])!="--direct-copy"))
        throw std::invalid_argument("renderer_check MASTER_INDEX WORKER_INDEX [MODE [--direct-copy]]");
    const auto policy=parsePolicy(argc>=4 ? argv[3] : "adaptive");
    const auto adapters=enumerate();
    const Devices devices(adapters,indexOf(argv[1]),indexOf(argv[2]));
    std::cerr<<"master="<<devices.m.id<<" worker="<<devices.w.id<<'\n';
    auto shader=compileShader(source);
    ComPtr<ID3DBlob> mergeShader;
    if (policy.samples) mergeShader=compileShader(mergeSource);
    std::cout<<"width,height,frame,worker_rows,cut,master_ms,worker_ms,export_ms,import_ms,"
                "master_samples,worker_samples,max_abs_error,rgb_rmse,worker_pixels\n";
    for (auto size : {std::pair{641u,361u},std::pair{1280u,720u},std::pair{1920u,1080u}})
        verify(devices,size.first,size.second,shader.Get(),mergeShader.Get(),policy,argc==5);
    std::cerr<<"144 dual-GPU frames matched full-frame reference\n";
    return 0;
} catch (const std::exception& e) {
    std::cerr<<e.what()<<'\n';
    return 1;
}
