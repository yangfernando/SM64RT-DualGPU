// Read back every light index. The CPU oracle uses integer ranks and
// erases selected items, independent of the shader's float CDF walk.
#define NOMINMAX
#include "d3d_context.h"
#include "light_dxil.h"
#include <algorithm>
#include <array>
#include <iostream>
#include <numeric>

namespace {
using namespace mgpu::d3d;
using namespace mgpu::transfer_detail;

void test(const Adapter& a, ID3D12CommandQueue* q) {
    auto* device = a.device.Get();
    D3D12_ROOT_PARAMETER param{};
    param.ParameterType = D3D12_ROOT_PARAMETER_TYPE_UAV;
    D3D12_ROOT_SIGNATURE_DESC rd{};
    rd.NumParameters = 1;
    rd.pParameters = &param;
    ComPtr<ID3DBlob> blob;
    check(D3D12SerializeRootSignature(&rd,D3D_ROOT_SIGNATURE_VERSION_1,&blob,nullptr),"serialize light root");
    ComPtr<ID3D12RootSignature> root;
    check(device->CreateRootSignature(0,blob->GetBufferPointer(),blob->GetBufferSize(),
                                      IID_PPV_ARGS(&root)),"create light root");
    D3D12_COMPUTE_PIPELINE_STATE_DESC pipelineDesc{};
    pipelineDesc.pRootSignature = root.Get();
    pipelineDesc.CS = {lightDXIL,sizeof lightDXIL};
    ComPtr<ID3D12PipelineState> pipeline;
    check(device->CreateComputePipelineState(&pipelineDesc,IID_PPV_ARGS(&pipeline)),"light pipeline");

    constexpr UINT bytes = 17*256*16*sizeof(UINT);
    auto desc = buffer_desc(bytes);
    desc.Flags = D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS;
    auto output = local(device,desc,D3D12_HEAP_TYPE_DEFAULT,D3D12_RESOURCE_STATE_UNORDERED_ACCESS);
    auto readback = local(device,buffer_desc(bytes),D3D12_HEAP_TYPE_READBACK,D3D12_RESOURCE_STATE_COPY_DEST);
    Batch batch(device);
    auto* cmd = batch.begin();
    cmd->SetComputeRootSignature(root.Get());
    cmd->SetPipelineState(pipeline.Get());
    cmd->SetComputeRootUnorderedAccessView(0,output->GetGPUVirtualAddress());
    cmd->Dispatch(4,17,1);
    transition(cmd,output.Get(),D3D12_RESOURCE_STATE_UNORDERED_ACCESS,D3D12_RESOURCE_STATE_COPY_SOURCE);
    cmd->CopyBufferRegion(readback.Get(),0,output.Get(),0,bytes);
    batch.close();
    batch.submit(q);
    batch.wait();

    D3D12_RANGE read{0,bytes}, noWrite{0,0};
    void* raw = nullptr;
    check(readback->Map(0,&read,&raw),"map light choices");
    const auto* choices = static_cast<const UINT*>(raw);
    UINT failed = 0, draws = 0;
    for (UINT y=0; y<17; ++y) {
        const UINT n = y==16 ? 3 : y+1;
        for (UINT u=0; u<256; ++u) {
            std::array<UINT,16> ids;
            std::iota(ids.begin(),ids.end(),1u);
            for (UINT s=0; s<n; ++s) {
                const UINT count = n-s;
                const UINT rank = y!=16 ? std::min(count-1,u*count/255)
                                         : UINT(s==1 && u>=170);
                const UINT got = choices[(256*y+u)*16+s];
                if (got!=ids[rank] && ++failed==1)
                    std::cerr << "case " << y << " UNORM " << u << " draw " << s
                              << " expected " << ids[rank] << " got " << got << '\n';
                ++draws;
                for (UINT k=rank; k+1<count; ++k) ids[k]=ids[k+1];
            }
        }
    }
    readback->Unmap(0,&noWrite);
    std::cout << a.id << " draws=" << draws << " mismatches=" << failed << '\n';
    if (failed) throw std::runtime_error("Light selection differs from integer oracle");
}
}

int main(int argc, char** argv) try {
    if (argc != 3 || std::string(argv[1]) == argv[2])
        throw std::invalid_argument("Expected the host's distinct master and worker LUIDs");
    const auto adapters = mgpu::d3d::enumerate();
    auto index = [&](const char* id) {
        for (const auto& a : adapters)
            if (a.device && a.id == id) return a.index;
        throw std::invalid_argument("Requested DXR device unavailable");
    };
    mgpu::d3d::Devices devices(adapters,index(argv[1]),index(argv[2]));
    test(devices.m,devices.direct_m.Get());
    test(devices.w,devices.direct_w.Get());
    return 0;
} catch (const std::exception& e) {
    std::cerr << e.what() << '\n';
    return 1;
}
