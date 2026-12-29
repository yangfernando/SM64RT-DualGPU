#pragma once
#include <d3d12.h>
#include <wrl/client.h>
#include <DirectXMath.h>
#include <array>
#include <cstring>
#include <fstream>
#include <map>
#include <stdexcept>
#include <string>
#include <vector>

namespace mgpu {
// Creation ordinals are local to each device and resource type. They
// survive changes in allocation order between the two D3D12 devices.
class SlotAudit {
    struct Object { bool worker; UINT64 ordinal,uploads; };
    using Registry=std::map<const void*,Object>;
    Registry meshes,instances;
    UINT64 meshCount[2]{},instanceCount[2]{};
    bool invalid=false;
    static const Object& find(const Registry& objects,const void* handle,bool worker) {
        const auto it=objects.find(handle);
        if (it==objects.end() || it->second.worker!=worker)
            throw std::runtime_error("Missing or foreign DXR slot object");
        return it->second;
    }
public:
    using Slot=std::array<UINT64,3>;
    void create(const void* handle,bool mesh,bool worker) {
        auto& table=mesh ? meshes : instances;
        auto& count=mesh ? meshCount[worker] : instanceCount[worker];
        if (!handle || !table.emplace(handle,Object{worker,count+1,0}).second)
            throw std::runtime_error("Duplicate or null DXR slot object");
        ++count;
    }
    void retire(const void* handle,bool mesh) noexcept {
        // Destructors cannot propagate errors. Reject the next dispatch.
        if (!(mesh ? meshes : instances).erase(handle)) invalid=true;
    }
    void upload(const void* mesh) {
        const auto it=meshes.find(mesh);
        if (it==meshes.end()) throw std::runtime_error("Upload to unknown DXR mesh");
        ++it->second.uploads;
    }
    Slot identify(const void* instance,const void* mesh,bool worker) const {
        const auto& i=find(instances,instance,worker);
        const auto& m=find(meshes,mesh,worker);
        if (invalid || !m.uploads) throw std::runtime_error("Invalid DXR resource lifetime");
        return {i.ordinal,m.ordinal,m.uploads};
    }
};

// Scripted captures only. No readback of GPU-only acceleration structures.
// Inspect the submitted TLAS inputs, local shader records and descriptor writes.
class DeviceAudit {
    using Bytes = std::vector<unsigned char>;
    struct Snapshot {
        unsigned key = 0, descriptors = 0, samplers = 0;
        UINT64 luid = 0;
        std::vector<D3D12_RAYTRACING_INSTANCE_DESC> instances;
        std::vector<std::wstring> groups;
        std::vector<SlotAudit::Slot> bindings;
    } worker;
    std::ofstream out;
    std::ofstream slotLog;
    ID3D12Resource* bound = nullptr;
    ID3D12DescriptorHeap* boundHeap = nullptr;
    unsigned boundKey = 0;

    static void owns(ID3D12Device* device, ID3D12DeviceChild* object) {
        Microsoft::WRL::ComPtr<IUnknown> expected, actual;
        if (!object || FAILED(device->QueryInterface(IID_PPV_ARGS(&expected))) ||
            FAILED(object->GetDevice(IID_PPV_ARGS(&actual))) || expected.Get()!=actual.Get())
            throw std::runtime_error("DXR object belongs to a different device");
    }
    static UINT64 buffer(ID3D12Device* device, ID3D12Resource* res) {
        owns(device,res);
        const auto address=res->GetGPUVirtualAddress();
        if (!address || res->GetDesc().Dimension!=D3D12_RESOURCE_DIMENSION_BUFFER)
            throw std::runtime_error("Invalid DXR buffer");
        return address;
    }
    static Bytes read(ID3D12Resource* res, size_t count) {
        if (!count || count>res->GetDesc().Width) throw std::runtime_error("Invalid DXR upload range");
        Bytes bytes(count);
        D3D12_RANGE range{0,count}, none{0,0};
        void* data=nullptr;
        if (FAILED(res->Map(0,&range,&data))) throw std::runtime_error("Cannot inspect DXR upload");
        std::memcpy(bytes.data(),data,count);
        res->Unmap(0,&none);
        return bytes;
    }
    static unsigned capacity(ID3D12Device* device, ID3D12DescriptorHeap* heap, D3D12_DESCRIPTOR_HEAP_TYPE type) {
        owns(device,heap);
        const auto d=heap->GetDesc();
        if (d.Type!=type || !(d.Flags&D3D12_DESCRIPTOR_HEAP_FLAG_SHADER_VISIBLE) ||
            !d.NumDescriptors || !heap->GetGPUDescriptorHandleForHeapStart().ptr)
            throw std::runtime_error("Invalid DXR descriptor heap");
        return d.NumDescriptors;
    }
public:
    SlotAudit slots;
    void open(const std::string& path,bool traceSlots=false) {
        if (traceSlots) {
            slotLog.exceptions(std::ios::failbit | std::ios::badbit);
            slotLog.open(path+".slots.csv");
            slotLog<<"key,slot,instance,mesh,upload\n";
        }
        out.exceptions(std::ios::failbit | std::ios::badbit);
        out.open(path+".devices.csv");
        out<<"key,master_luid,worker_luid,instances,unique_blas,raygen,miss,hit_groups,descriptors,samplers\n";
    }
    void bvh(unsigned key, ID3D12Device* device, ID3D12DescriptorHeap* heap, unsigned slot,
             D3D12_CPU_DESCRIPTOR_HANDLE dst, const D3D12_SHADER_RESOURCE_VIEW_DESC& view, ID3D12Resource* result) {
        const auto stride=device->GetDescriptorHandleIncrementSize(D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV);
        if (slot>=heap->GetDesc().NumDescriptors ||
            dst.ptr!=heap->GetCPUDescriptorHandleForHeapStart().ptr+size_t(slot)*stride ||
            view.ViewDimension!=D3D12_SRV_DIMENSION_RAYTRACING_ACCELERATION_STRUCTURE ||
            view.RaytracingAccelerationStructure.Location!=buffer(device,result))
            throw std::runtime_error("Incorrect SceneBVH descriptor");
        bound=result;
        boundHeap=heap;
        boundKey=key;
    }
    static void record(const unsigned char* data, const void* id, std::initializer_list<UINT64> args) {
        constexpr auto bytes=D3D12_SHADER_IDENTIFIER_SIZE_IN_BYTES;
        if (!id || std::memcmp(data,id,bytes) ||
            (args.size() && std::memcmp(data+bytes,args.begin(),args.size()*sizeof(UINT64))))
            throw std::runtime_error("SBT shader identifier or local arguments differ");
    }
    static void instance(const D3D12_RAYTRACING_INSTANCE_DESC& input, size_t i, UINT flags,
                         const DirectX::XMMATRIX& transform, UINT64 blas) {
        const auto matrix=DirectX::XMMatrixTranspose(transform);
        if (input.InstanceID!=i || input.InstanceContributionToHitGroupIndex!=2*i ||
            input.InstanceMask!=255 || input.Flags!=flags || input.AccelerationStructure!=blas ||
            std::memcmp(input.Transform,&matrix,sizeof(input.Transform)))
            throw std::runtime_error("Incorrect TLAS instance "+std::to_string(i));
    }

    template<class Device, class Instances, class Buffers>
    void dispatch(unsigned key, bool secondary, Device* rt, const Instances& scene, Buffers& tlas,
                  ID3D12DescriptorHeap* heap, ID3D12DescriptorHeap* sampler, ID3D12Resource* sbt,
                  const D3D12_DISPATCH_RAYS_DESC& rays) {
        ID3D12Device* device=rt->getD3D12Device();
        Snapshot current;
        const auto luid=device->GetAdapterLuid();
        current.luid=(UINT64(UINT(luid.HighPart))<<32)|luid.LowPart;
        current.key=key;
        current.descriptors=capacity(device,heap,D3D12_DESCRIPTOR_HEAP_TYPE_CBV_SRV_UAV);
        current.samplers=capacity(device,sampler,D3D12_DESCRIPTOR_HEAP_TYPE_SAMPLER);
        owns(device,rt->getD3D12RtStateObject());
        if (boundKey!=key || bound!=tlas.result.Get() || boundHeap!=heap)
            throw std::runtime_error("Missing or stale TLAS descriptor");
        boundKey=0;
        bound=nullptr;
        boundHeap=nullptr;
        buffer(device,tlas.scratch.Get());
        buffer(device,tlas.result.Get());
        buffer(device,tlas.instanceDesc.Get());
        const auto base=buffer(device,sbt);
        const auto& ray=rays.RayGenerationShaderRecord;
        const auto& miss=rays.MissShaderTable;
        const auto& hit=rays.HitGroupTable;
        // The pinned generator aligns each entry to the shader table alignment.
        constexpr UINT64 stride=D3D12_RAYTRACING_SHADER_TABLE_BYTE_ALIGNMENT;
        if (scene.empty() || scene.size()>0x800000 || ray.StartAddress!=base ||
            ray.SizeInBytes!=stride || miss.StartAddress!=base+5*stride ||
            miss.StrideInBytes!=stride || miss.SizeInBytes!=2*stride ||
            hit.StartAddress!=miss.StartAddress+miss.SizeInBytes ||
            hit.StrideInBytes!=stride || hit.SizeInBytes!=2*scene.size()*stride)
            throw std::runtime_error("Incorrect SBT dispatch layout");
        const auto data=read(sbt,size_t(hit.StartAddress-base+hit.SizeInBytes));
        auto cursor=data.data();
        const UINT64 srv=heap->GetGPUDescriptorHandleForHeapStart().ptr;
        const UINT64 sam=sampler->GetGPUDescriptorHandleForHeapStart().ptr;
        for (auto id : {rt->getPrimaryRayGenID(),rt->getDirectRayGenID(),rt->getIndirectRayGenID(),
                        rt->getReflectionRayGenID(),rt->getRefractionRayGenID()}) {
            record(cursor,id,{srv});
            cursor+=stride;
        }
        for (auto id : {rt->getSurfaceMissID(),rt->getShadowMissID()}) {
            record(cursor,id,{});
            cursor+=stride;
        }
        using Desc=D3D12_RAYTRACING_INSTANCE_DESC;
        const auto inputs=read(tlas.instanceDesc.Get(),scene.size()*sizeof(Desc));
        current.instances.resize(scene.size());
        std::memcpy(current.instances.data(),inputs.data(),inputs.size());
        std::map<UINT64,size_t> unique;
        for (size_t i=0;i<scene.size();++i) {
            const auto& item=scene[i];
            auto& desc=current.instances[i];
            auto* mesh=item.instance->getMesh();
            const auto address=buffer(device,item.bottomLevelAS);
            const auto vb=buffer(device,mesh->getVertexBuffer());
            const auto ib=buffer(device,mesh->getIndexBuffer());
            if (mesh->getBottomLevelASResult()!=item.bottomLevelAS ||
                vb!=item.vertexBufferView->BufferLocation || ib!=item.indexBufferView->BufferLocation)
                throw std::runtime_error("Stale raytracing mesh binding");
            instance(desc,i,item.flags,item.transform,address);
            if (slotLog.is_open())
                current.bindings.push_back(slots.identify(item.instance,mesh,secondary));
            // GPU virtual addresses are device-local. Compare sharing by first use.
            desc.AccelerationStructure=unique.emplace(address,i).first->second;
            for (auto* group : {&item.shader->getSurfaceHitGroup(),&item.shader->getShadowHitGroup()}) {
                auto* id=rt->getD3D12RtStateObjectProperties()->GetShaderIdentifier(group->hitGroupName.c_str());
                record(cursor,id,{vb,ib,srv,sam});
                cursor+=stride;
                current.groups.push_back(group->hitGroupName);
            }
        }
        if (secondary) {
            if (worker.key) throw std::runtime_error("Duplicate worker DXR snapshot");
            worker=std::move(current);
            return;
        }
        if (worker.bindings!=current.bindings)
            throw std::runtime_error("DXR slot generations disagree at key "+std::to_string(key));
        if (worker.key!=key || worker.luid==current.luid || current.descriptors!=worker.descriptors ||
            current.samplers!=worker.samplers || current.groups!=worker.groups ||
            current.instances.size()!=worker.instances.size() ||
            std::memcmp(current.instances.data(),worker.instances.data(),inputs.size()))
            throw std::runtime_error("DXR snapshots disagree at key "+std::to_string(key));
        if (slotLog.is_open() && key>=8) {
            for (size_t i=0;i<current.bindings.size();++i) {
                const auto& s=current.bindings[i];
                slotLog<<key<<','<<i<<','<<s[0]<<','<<s[1]<<','<<s[2]<<'\n';
            }
            slotLog.flush();
        }
        out<<key<<','<<current.luid<<','<<worker.luid<<','<<scene.size()<<','<<unique.size()
           <<",5,2,"<<current.groups.size()<<','<<current.descriptors<<','<<current.samplers<<std::endl;
        worker={};
    }
};
} // namespace mgpu
