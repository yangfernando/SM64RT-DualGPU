#pragma once
#include "mgpu_pt_core/transfer.h"
#include "../phase0/render_address.h"
#include <climits>
#include <dxgi1_6.h>
#include <iomanip>
#include <vector>

// Shared by the transfer microbenchmark and the independent compute renderer.
// Devices holds references to its enumerated adapters. Keep that list alive.
namespace mgpu::d3d {
using namespace mgpu::transfer_detail;

inline std::string luid(LUID id) {
    std::ostringstream s;
    s << std::uppercase << std::hex << std::setfill('0') << std::setw(8)
      << static_cast<DWORD>(id.HighPart) << '-' << std::setw(8) << id.LowPart;
    return s.str();
}

struct Adapter {
    unsigned index;
    bool primary;
    std::string id;
    ComPtr<ID3D12Device8> device;
    std::string render_pci;
    unsigned vendor_id, device_id;
};

inline std::vector<Adapter> enumerate() {
    ComPtr<IDXGIFactory1> factory;
    check(CreateDXGIFactory1(IID_PPV_ARGS(&factory)), "CreateDXGIFactory1");
    const auto primary = MonitorFromPoint(POINT{0, 0}, MONITOR_DEFAULTTOPRIMARY);
    std::vector<Adapter> result;
    for (unsigned i = 0; ; ++i) {
        ComPtr<IDXGIAdapter1> adapter;
        const auto hr = factory->EnumAdapters1(i, &adapter);
        if (hr == DXGI_ERROR_NOT_FOUND) break;
        check(hr, "EnumAdapters1");
        DXGI_ADAPTER_DESC1 desc{};
        check(adapter->GetDesc1(&desc), "adapter GetDesc1");
        if (desc.Flags & DXGI_ADAPTER_FLAG_SOFTWARE) continue;
        Adapter a{i, false, luid(desc.AdapterLuid), {}, render_address(desc.AdapterLuid),
                  desc.VendorId, desc.DeviceId};
        for (unsigned j = 0; ; ++j) {
            ComPtr<IDXGIOutput> out;
            const auto status = adapter->EnumOutputs(j, &out);
            if (status == DXGI_ERROR_NOT_FOUND) break;
            check(status, "EnumOutputs");
            DXGI_OUTPUT_DESC od{};
            check(out->GetDesc(&od), "output GetDesc");
            if (od.AttachedToDesktop && od.Monitor == primary) a.primary = true;
        }
        D3D12_FEATURE_DATA_D3D12_OPTIONS5 ray{};
        if (FAILED(D3D12CreateDevice(adapter.Get(), D3D_FEATURE_LEVEL_12_1,
                                     IID_PPV_ARGS(&a.device))) ||
            FAILED(a.device->CheckFeatureSupport(D3D12_FEATURE_D3D12_OPTIONS5, &ray, sizeof ray)) ||
            ray.RaytracingTier < D3D12_RAYTRACING_TIER_1_0) a.device.Reset();
        result.push_back(std::move(a));
    }
    return result;
}

inline const Adapter& select_adapter(const std::vector<Adapter>& adapters, unsigned requested) {
    for (const auto& a : adapters) {
        if (a.device && (requested == UINT_MAX ? a.primary : requested == a.index)) return a;
    }
    throw std::runtime_error("no matching Device8 / FL12_1 / DXR adapter, use --list and select indices");
}

inline const Adapter& select_worker(const std::vector<Adapter>& adapters,
                                    const Adapter& master, unsigned requested) {
    if (master.render_pci.empty())
        throw std::runtime_error("unknown master render PCI address");
    // Explicit indices allow heterogeneous cards and either transfer direction.
    if (requested != UINT_MAX) {
        const auto& worker = select_adapter(adapters, requested);
        if (worker.render_pci.empty())
            throw std::runtime_error("unknown worker render PCI address");
        if (worker.id == master.id)
            throw std::runtime_error("master and worker have the same LUID");
        if (worker.render_pci == master.render_pci)
            throw std::runtime_error("master and worker share render PCI address " + master.render_pci);
        return worker;
    }

    const Adapter* match = nullptr;
    for (const auto& a : adapters) {
        if (!a.device || a.id == master.id || a.render_pci.empty() ||
            a.render_pci == master.render_pci || a.vendor_id != master.vendor_id ||
            a.device_id != master.device_id) continue;
        if (match) throw std::runtime_error("multiple same-model workers, specify --worker");
        match = &a;
    }
    if (!match) throw std::runtime_error("no distinct same-model worker, use --list and specify --worker");
    return *match;
}

struct Devices {
    const Adapter &m, &w;
    ComPtr<ID3D12CommandQueue> direct_m, direct_w;

    Devices(const std::vector<Adapter>& adapters, unsigned master, unsigned worker)
        : m(select_adapter(adapters, master)), w(select_worker(adapters, m, worker)),
          direct_m(queue(m.device.Get(), D3D12_COMMAND_LIST_TYPE_DIRECT)),
          direct_w(queue(w.device.Get(), D3D12_COMMAND_LIST_TYPE_DIRECT)) {}
};

class Batch {
    ComPtr<ID3D12CommandAllocator> allocator_;
    ComPtr<ID3D12GraphicsCommandList> list_;
    ComPtr<ID3D12Fence> done_;
    UINT64 serial_ = 0;
public:
    Batch(ID3D12Device* d, D3D12_COMMAND_LIST_TYPE type = D3D12_COMMAND_LIST_TYPE_DIRECT)
        : done_(fence(d)) {
        check(d->CreateCommandAllocator(type, IID_PPV_ARGS(&allocator_)), "bench allocator");
        check(d->CreateCommandList(0, type, allocator_.Get(), nullptr, IID_PPV_ARGS(&list_)),
              "bench list");
        close();
    }
    void wait() const { if (serial_) await_fence(done_.Get(), serial_); }
    ID3D12GraphicsCommandList* begin() {
        wait();
        check(allocator_->Reset(), "bench allocator Reset");
        check(list_->Reset(allocator_.Get(), nullptr), "bench list Reset");
        return list_.Get();
    }
    void close() { check(list_->Close(), "bench list Close"); }
    void submit(ID3D12CommandQueue* q) {
        execute(q, list_.Get());
        check(q->Signal(done_.Get(), ++serial_), "bench Signal");
    }
};

inline void transition(ID3D12GraphicsCommandList* cmd, ID3D12Resource* texture,
                D3D12_RESOURCE_STATES before, D3D12_RESOURCE_STATES after) {
    D3D12_RESOURCE_BARRIER b{};
    b.Type = D3D12_RESOURCE_BARRIER_TYPE_TRANSITION;
    b.Transition.pResource = texture;
    b.Transition.StateBefore = before;
    b.Transition.StateAfter = after;
    cmd->ResourceBarrier(1, &b);
}

} // namespace mgpu::d3d
