#pragma once
#include "mgpu_pt_core/transfer_layout.h"
#include <d3d12.h>
#include <wrl/client.h>
#include <fstream>
#include <string>

namespace mgpu {
// Only the master records this sequence. A worker returns before filtering.
// References are borrowed during one draw. Import slots belong to Transfer.
class FilterAudit {
    struct Table {
        ID3D12DescriptorHeap* heap=nullptr;
        ID3D12Resource* input=nullptr;
        ID3D12Resource* output=nullptr;
    } tables[2];
    ID3D12Resource* compose=nullptr;
    ID3D12Resource* slots[transfer_detail::slot_count]{};
    ID3D12Resource *merged=nullptr, *converted=nullptr;
    UINT64 ticket=0;
    unsigned width=0, height=0, passes=0;
    int slot=-1;
    bool started=false;
    std::ofstream trace;

    static void owns(ID3D12Device* device, ID3D12DeviceChild* object) {
        Microsoft::WRL::ComPtr<IUnknown> expected, actual;
        if (!object || FAILED(device->QueryInterface(IID_PPV_ARGS(&expected))) ||
            FAILED(object->GetDevice(IID_PPV_ARGS(&actual))) || expected.Get()!=actual.Get())
            throw std::runtime_error("GI filter resource on wrong device");
    }
    void texture(ID3D12Device* device, ID3D12Resource* image) const {
        owns(device,image);
        const auto desc=image->GetDesc();
        if (desc.Dimension!=D3D12_RESOURCE_DIMENSION_TEXTURE2D || desc.Width!=width || desc.Height!=height ||
            desc.Format!=DXGI_FORMAT_R16G16B16A16_FLOAT || desc.SampleDesc.Count!=1 ||
            (desc.Flags&D3D12_RESOURCE_FLAG_ALLOW_CROSS_ADAPTER))
            throw std::runtime_error("Unexpected GI filter texture");
    }
    static void handle(ID3D12Device* device, ID3D12DescriptorHeap* heap, unsigned index,
                       D3D12_CPU_DESCRIPTOR_HANDLE cpu) {
        owns(device,heap);
        const auto type=D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV;
        const auto d=heap->GetDesc();
        if (d.Type!=type || !(d.Flags&D3D12_DESCRIPTOR_HEAP_FLAG_SHADER_VISIBLE) || index>=d.NumDescriptors ||
            heap->GetCPUDescriptorHandleForHeapStart().ptr+size_t(index)*device->GetDescriptorHandleIncrementSize(type)!=cpu.ptr)
            throw std::runtime_error("GI descriptor in wrong slot");
    }
public:
    void open(const std::string& path, unsigned w, unsigned h) {
        width=w;
        height=h;
        trace.exceptions(std::ios::failbit|std::ios::badbit);
        trace.open(path+".filter.csv");
        trace<<"serial,key,slot,passes,groups_x,groups_y\n";
    }
    void composition(ID3D12Device* device, ID3D12DescriptorHeap* heap, D3D12_CPU_DESCRIPTOR_HANDLE cpu,
                     ID3D12Resource* image) {
        handle(device,heap,3,cpu);
        if (compose) throw std::runtime_error("Repeated GI composition SRV");
        compose=image;
    }
    void descriptor(ID3D12Device* device, unsigned index, ID3D12DescriptorHeap* heap,
                    D3D12_CPU_DESCRIPTOR_HANDLE cpu, ID3D12Resource* image, bool write) {
        if (index>1) throw std::runtime_error("Invalid filter table");
        handle(device,heap,write ? 1 : 0,cpu);
        Table& entry=tables[index];
        if (!write) {
            if (entry.heap) throw std::runtime_error("Repeated GI filter SRV");
            entry={heap,image,nullptr};
        } else {
            if (entry.heap!=heap || entry.output) throw std::runtime_error("Unpaired GI filter UAV");
            entry.output=image;
        }
    }
    void merge(ID3D12Device* device, UINT64 serial, ID3D12Resource* imported,
               ID3D12Resource* target, ID3D12Resource* source) {
        if (ticket || started || !serial) throw std::runtime_error("Unexpected audited merge");
        ticket=serial;
        slot=int(transfer_detail::Ring::index(serial));
        texture(device,imported);
        texture(device,source);
        texture(device,target);
        D3D12_HEAP_PROPERTIES props{};
        D3D12_HEAP_FLAGS flags{};
        if (FAILED(imported->GetHeapProperties(&props,&flags)) || props.Type!=D3D12_HEAP_TYPE_DEFAULT ||
            (flags&(D3D12_HEAP_FLAG_SHARED|D3D12_HEAP_FLAG_SHARED_CROSS_ADAPTER)))
            throw std::runtime_error("GI import must be a local DEFAULT texture");
        if (slots[slot] && slots[slot]!=imported) throw std::runtime_error("GI import slot changed");
        slots[slot]=imported;
        for (int i=0;i<int(transfer_detail::slot_count);++i)
            if (i!=slot && slots[i]==imported) throw std::runtime_error("GI import slot alias");
        merged=target;
        converted=source==imported ? nullptr : source;
    }
    // Keep pure checks available for CPU fault injection with no D3D device.
    template<class T> static void distinct(T current, T history, T a, T b, T incoming, T intermediate) {
        const T local[]={current,history,a,b};
        for (unsigned i=0;i<4;++i) {
            if (!local[i] || local[i]==incoming || local[i]==intermediate)
                throw std::runtime_error("GI import aliases a local texture");
            for (unsigned j=0;j<i;++j)
                if (local[i]==local[j]) throw std::runtime_error("GI local textures overlap");
        }
        if (intermediate && incoming==intermediate)
            throw std::runtime_error("GI conversion aliases import");
    }
    void begin(ID3D12Device* device, UINT64 serial, bool dual, ID3D12Resource* current,
               ID3D12Resource* history, ID3D12Resource* dest, ID3D12Resource* a, ID3D12Resource* b) {
        if (started || !serial || (dual ? ticket!=serial || merged!=current : ticket!=0) ||
            dest!=a || compose!=b || !tables[0].heap || !tables[1].heap || tables[0].heap==tables[1].heap ||
            tables[0].input!=a || tables[0].output!=b || tables[1].input!=b || tables[1].output!=a)
            throw std::runtime_error("Incorrect GI merge, filter or composition bindings");
        for (auto* image : {current,history,a,b}) texture(device,image);
        for (auto* image : slots) distinct(current,history,a,b,image,converted);
        ticket=serial;
        started=true;
    }
    static void check_pass(unsigned pass, unsigned index, unsigned w, unsigned h, UINT x, UINT y) {
        if (pass>=5 || index!=pass%2 || x!=(w+7)/8 || y!=(h+7)/8)
            throw std::runtime_error("Incorrect GI filter pass order or dimensions");
    }
    void dispatch(ID3D12DescriptorHeap* heap, D3D12_GPU_DESCRIPTOR_HANDLE gpu, UINT x, UINT y) {
        if (!started || !heap || heap->GetGPUDescriptorHandleForHeapStart().ptr!=gpu.ptr)
            throw std::runtime_error("Unexpected GI compute descriptor handle");
        check_pass(passes,heap==tables[0].heap ? 0u : heap==tables[1].heap ? 1u : 2u,width,height,x,y);
        ++passes;
    }
    void finish(UINT64 serial, unsigned key, ID3D12Resource* result) {
        if (!started || ticket!=serial || passes!=5 || compose!=result)
            throw std::runtime_error("Missing or incomplete GI filter chain");
        trace<<ticket<<','<<key<<','<<slot<<','<<passes<<','<<(width+7)/8<<','<<(height+7)/8<<std::endl;
        tables[0]=tables[1]={};
        merged=converted=compose=nullptr;
        ticket=passes=0;
        slot=-1;
        started=false;
    }
};
} // namespace mgpu
