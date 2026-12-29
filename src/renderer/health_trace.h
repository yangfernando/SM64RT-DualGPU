#pragma once
#include "runtime.h"
#include <dxgi1_4.h>
#include <d3d12.h>
#include <wrl/client.h>
#include <fstream>
#include <iomanip>

namespace mgpu {
// Per-process DXGI accounting on these two unlinked devices. No reservation,
// residency adjustment, or extra GPU wait is issued by this diagnostic.
class HealthTrace {
    struct Card {
        Microsoft::WRL::ComPtr<IDXGIAdapter3> adapter;
        std::string name;
        void bind(IDXGIAdapter1* selected, ID3D12Device* device) {
            DXGI_ADAPTER_DESC1 desc{};
            if (!selected || FAILED(selected->GetDesc1(&desc)) ||
                luid(desc.AdapterLuid)!=luid(device->GetAdapterLuid()) ||
                FAILED(selected->QueryInterface(IID_PPV_ARGS(&adapter))))
                throw std::runtime_error("Cannot query memory on selected DXGI adapter");
            name=luid(desc.AdapterLuid);
        }
        void sample(std::ostream& out) const {
            DXGI_QUERY_VIDEO_MEMORY_INFO local{}, other{};
            if (!adapter ||
                FAILED(adapter->QueryVideoMemoryInfo(0,DXGI_MEMORY_SEGMENT_GROUP_LOCAL,&local)) ||
                FAILED(adapter->QueryVideoMemoryInfo(0,DXGI_MEMORY_SEGMENT_GROUP_NON_LOCAL,&other)))
                throw std::runtime_error("DXGI video memory query failed");
            out<<','<<name<<','<<local.CurrentUsage<<','<<local.Budget<<','<<other.CurrentUsage;
        }
    } master, worker;
    std::ofstream out;
    bool dual=false;
public:
    void attach(const Config& cfg, bool secondary, IDXGIAdapter1* adapter, ID3D12Device* device) {
        if (secondary) {
            worker.bind(adapter,device);
            return;
        }
        dual=cfg.dual;
        master.bind(adapter,device);
        out.exceptions(std::ios::failbit|std::ios::badbit);
        out.open(cfg.path+".health.csv");
        out<<"serial,key,start_ms,before_present_ms,after_present_ms,completed_ms,"
               "master_luid,master_local,master_budget,master_nonlocal,"
               "worker_luid,worker_local,worker_budget,worker_nonlocal\n";
        out<<std::fixed<<std::setprecision(6);
    }
    void record(uint64_t serial, unsigned key, uint64_t start, uint64_t beforePresent,
                uint64_t afterPresent, uint64_t completed, uint64_t frequency) {
        if (!frequency || !key || !(start<=beforePresent && beforePresent<=afterPresent && afterPresent<=completed))
            throw std::runtime_error("Invalid health trace timestamps");
        const double ms=1000./double(frequency);
        out<<serial<<','<<key<<','<<start*ms<<','<<beforePresent*ms<<','<<afterPresent*ms<<','<<completed*ms;
        master.sample(out);
        if (dual) worker.sample(out);
        else out<<",,0,0,0";
        out<<'\n';
        if (serial%30==0) out.flush();
    }
    void close() {
        if (out.is_open()) out.close();
        master.adapter.Reset();
        worker.adapter.Reset();
    }
};
} // namespace mgpu
