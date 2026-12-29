#pragma once
#include "metrics.h"
#include "mgpu_pt_core/partition.h"
#include <cstring>
#include <d3dcompiler.h>
#pragma comment(lib, "d3dcompiler.lib")

namespace mgpu {
inline void transition(ID3D12GraphicsCommandList* cmd, ID3D12Resource* resource,
                       D3D12_RESOURCE_STATES before, D3D12_RESOURCE_STATES after) {
    if (before == after) return;
    D3D12_RESOURCE_BARRIER b{};
    b.Type = D3D12_RESOURCE_BARRIER_TYPE_TRANSITION;
    b.Transition.pResource = resource;
    b.Transition.Subresource = D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES;
    b.Transition.StateBefore = before;
    b.Transition.StateAfter = after;
    cmd->ResourceBarrier(1, &b);
}

// Used only for packed transfers or sample merging. One descriptor set per
// device; RT64 completes the previous frame before writing descriptors again.
class Converter {
    ComPtr<ID3D12RootSignature> root;
    ComPtr<ID3D12PipelineState> pipeline;
    ComPtr<ID3D12DescriptorHeap> heap;
    ComPtr<ID3D12Resource> output;
    ID3D12Device* device = nullptr;
    UINT stride = 0;
    bool encoder = false;
    static constexpr const char* code = R"(
Texture2D<float4> incoming : register(t0);
Texture2D<float4> localDI : register(t1);
Texture2D<int> firstHit : register(t2);
#ifdef PACK
RWTexture2D<float3> dst : register(u0);
#else
RWTexture2D<float4> dst : register(u0);
#endif
cbuffer Params : register(b0) {
    uint width, count, packedY, globalY;
    uint samplesM, samplesW, restoreAlpha, roundGI;
};
#ifdef PACK
// The source is RGBA16F. Unsigned R11/G11 and B10 share its exponent
// encoding. Round the discarded mantissa bits before the typed UAV store.
float3 nearestPacked(float3 value) {
    uint3 h = f32tof16(value);
    uint3 shift = uint3(4,4,5);
    uint3 unit = uint3(16,16,32);
    uint3 tie = (h >> shift) & 1u;
    uint3 rounded = (h + (unit >> 1u) - 1u + tie) & ~(unit - 1u);
    return f16tof32(min(rounded, 0x7c00u - unit));
}
#endif
[numthreads(8,8,1)]
void main(uint3 tid:SV_DispatchThreadID) {
    if (tid.x >= width || tid.y >= count) return;
    uint2 packedPos = tid.xy + uint2(0, packedY);
    float4 value = incoming[packedPos];
#ifdef PACK
    float3 rgb = max(value.rgb, 0.0);
    dst[packedPos] = roundGI != 0 ? nearestPacked(rgb) : rgb;
#else
    uint2 p = tid.xy + uint2(0, globalY);
    if (samplesM != 0) {
        value.rgb = (localDI[p].rgb * samplesM + value.rgb * samplesW) / float(samplesM + samplesW);
        value.a = localDI[p].a;
    }
    // Before reprojection, path GI stores the full sample budget for a hit.
    // DI with history disabled stores one. Both paths use zero on a miss.
    if (restoreAlpha != 0) value.a = firstHit[p] < 0 ? 0.0 : float(restoreAlpha);
    dst[packedPos] = value;
#endif
})";
public:
    void init(ID3D12Device* dev, UINT w, UINT h, bool pack) {
        device = dev;
        encoder = pack;
        const DXGI_FORMAT format = pack ? DXGI_FORMAT_R11G11B10_FLOAT : DXGI_FORMAT_R16G16B16A16_FLOAT;
        D3D12_FEATURE_DATA_FORMAT_SUPPORT support{format};
        check_hr(dev->CheckFeatureSupport(D3D12_FEATURE_FORMAT_SUPPORT, &support, sizeof support), "check format");
        if (!(support.Support2 & D3D12_FORMAT_SUPPORT2_UAV_TYPED_STORE))
            throw std::runtime_error("Transfer output does not support typed UAV stores");
        D3D12_DESCRIPTOR_HEAP_DESC hd{};
        hd.Type = D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV;
        hd.NumDescriptors = 4;
        hd.Flags = D3D12_DESCRIPTOR_HEAP_FLAG_SHADER_VISIBLE;
        check_hr(dev->CreateDescriptorHeap(&hd, IID_PPV_ARGS(&heap)), "converter heap");
        stride = dev->GetDescriptorHandleIncrementSize(hd.Type);
        D3D12_DESCRIPTOR_RANGE ranges[] = {
            {D3D12_DESCRIPTOR_RANGE_TYPE_SRV, 3, 0, 0, 0},
            {D3D12_DESCRIPTOR_RANGE_TYPE_UAV, 1, 0, 0, 3}
        };
        D3D12_ROOT_PARAMETER params[2]{};
        params[0].ParameterType = D3D12_ROOT_PARAMETER_TYPE_DESCRIPTOR_TABLE;
        params[0].DescriptorTable = {2, ranges};
        params[1].ParameterType = D3D12_ROOT_PARAMETER_TYPE_32BIT_CONSTANTS;
        params[1].Constants = {0, 0, 8};
        D3D12_ROOT_SIGNATURE_DESC rd{2, params, 0, nullptr, D3D12_ROOT_SIGNATURE_FLAG_NONE};
        ComPtr<ID3DBlob> blob, errors;
        check_hr(D3D12SerializeRootSignature(&rd, D3D_ROOT_SIGNATURE_VERSION_1, &blob, &errors), "converter root");
        check_hr(dev->CreateRootSignature(0, blob->GetBufferPointer(), blob->GetBufferSize(),
                                          IID_PPV_ARGS(&root)), "create converter root");
        D3D_SHADER_MACRO defines[] = {{"PACK","1"}, {nullptr,nullptr}};
        HRESULT hr = D3DCompile(code, std::strlen(code), "transfer-converter", pack ? defines : nullptr,
                                nullptr, "main", "cs_5_1", D3DCOMPILE_OPTIMIZATION_LEVEL3, 0, &blob, &errors);
        if (FAILED(hr) && errors) throw std::runtime_error((const char*)errors->GetBufferPointer());
        check_hr(hr, "compile converter");
        D3D12_COMPUTE_PIPELINE_STATE_DESC ps{};
        ps.pRootSignature = root.Get();
        ps.CS = {blob->GetBufferPointer(), blob->GetBufferSize()};
        check_hr(dev->CreateComputePipelineState(&ps, IID_PPV_ARGS(&pipeline)), "converter PSO");
        D3D12_HEAP_PROPERTIES props{};
        props.Type = D3D12_HEAP_TYPE_DEFAULT;
        props.CreationNodeMask = props.VisibleNodeMask = 1;
        D3D12_RESOURCE_DESC desc{};
        desc.Dimension = D3D12_RESOURCE_DIMENSION_TEXTURE2D;
        desc.Width = w;
        desc.Height = h;
        desc.DepthOrArraySize = desc.MipLevels = desc.SampleDesc.Count = 1;
        desc.Format = format;
        desc.Flags = D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS;
        check_hr(dev->CreateCommittedResource(&props, D3D12_HEAP_FLAG_NONE, &desc,
            D3D12_RESOURCE_STATE_COMMON, nullptr, IID_PPV_ARGS(&output)), "converter texture");
    }
    void bind(ID3D12GraphicsCommandList* cmd, ID3D12Resource* incoming,
              ID3D12Resource* local = nullptr, ID3D12Resource* first = nullptr) {
        auto slot = heap->GetCPUDescriptorHandleForHeapStart();
        for (auto res : {incoming, local, first}) {
            if (res) device->CreateShaderResourceView(res, nullptr, slot);
            else {
                D3D12_SHADER_RESOURCE_VIEW_DESC d{};
                d.Format = DXGI_FORMAT_R16G16B16A16_FLOAT;
                d.ViewDimension = D3D12_SRV_DIMENSION_TEXTURE2D;
                d.Shader4ComponentMapping = D3D12_DEFAULT_SHADER_4_COMPONENT_MAPPING;
                d.Texture2D.MipLevels = 1;
                device->CreateShaderResourceView(nullptr, &d, slot);
            }
            slot.ptr += stride;
        }
        device->CreateUnorderedAccessView(output.Get(), nullptr, nullptr, slot);
        transition(cmd, output.Get(), D3D12_RESOURCE_STATE_COMMON, D3D12_RESOURCE_STATE_UNORDERED_ACCESS);
        ID3D12DescriptorHeap* heaps[] = {heap.Get()};
        cmd->SetDescriptorHeaps(1, heaps);
        cmd->SetComputeRootSignature(root.Get());
        cmd->SetPipelineState(pipeline.Get());
        cmd->SetComputeRootDescriptorTable(0, heap->GetGPUDescriptorHandleForHeapStart());
    }
    void run(ID3D12GraphicsCommandList* cmd, UINT rows, UINT packedY = 0, UINT globalY = 0) {
        const auto& c = config();
        const auto weights = (!encoder && c.mode == "sample")
            ? sample_partition(c.splitGI ? c.gi : c.di) : SamplePartition{};
        const UINT hitAlpha = c.packed ? (c.splitGI ? c.gi : 1u) : 0u;
        const UINT constants[] = {c.width, rows, packedY, globalY, weights.master_samples, weights.worker_samples,
                                  hitAlpha, c.roundGI ? 1u : 0u};
        cmd->SetComputeRoot32BitConstants(1, _countof(constants), constants, 0);
        cmd->Dispatch((c.width + 7) / 8, (rows + 7) / 8, 1);
    }
    ID3D12Resource* finish(ID3D12GraphicsCommandList* cmd, D3D12_RESOURCE_STATES next) {
        transition(cmd, output.Get(), D3D12_RESOURCE_STATE_UNORDERED_ACCESS, next);
        return output.Get();
    }
};
}
