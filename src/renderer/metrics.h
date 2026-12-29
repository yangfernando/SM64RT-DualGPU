#pragma once
#include "runtime.h"
#include "mgpu_pt_core/pass_metrics.h"
#include <d3d12.h>
#include <wrl/client.h>
#include <array>
#include <cstring>
#include <fstream>
#include <vector>
#include <memory>

namespace mgpu {
using Microsoft::WRL::ComPtr;
inline void check_hr(HRESULT hr, const char* where) {
    if (FAILED(hr)) {
        char hex[16];
        std::snprintf(hex, sizeof(hex), "%08lX", (unsigned long)hr);
        throw std::runtime_error(std::string(where) + " HRESULT=" + hex);
    }
}
inline uint64_t qpc() {
    LARGE_INTEGER tick;
    QueryPerformanceCounter(&tick);
    return tick.QuadPart;
}
inline uint64_t qpc_hz() {
    LARGE_INTEGER rate;
    QueryPerformanceFrequency(&rate);
    return rate.QuadPart;
}
class Timer {
    static constexpr unsigned Capacity = 2048;
    struct Event { Pass pass; unsigned first; };
    std::vector<Event> events;
    ComPtr<ID3D12QueryHeap> heap;
    ComPtr<ID3D12Resource> data;
    ID3D12CommandQueue* queue = nullptr;
    UINT64 frequency = 0;
    unsigned count = 0, breakpoint = Capacity;
    Pass running = PassCount;
    unsigned stamp(ID3D12GraphicsCommandList* list) {
        if (count >= Capacity) throw std::runtime_error("Timestamp capacity exceeded");
        list->EndQuery(heap.Get(), D3D12_QUERY_TYPE_TIMESTAMP, count);
        return count++;
    }
public:
    void init(ID3D12Device* device, ID3D12CommandQueue* direct) {
        if (!config().active) return;
        queue = direct;
        check_hr(queue->GetTimestampFrequency(&frequency), "DIRECT clock");
        D3D12_QUERY_HEAP_DESC desc{D3D12_QUERY_HEAP_TYPE_TIMESTAMP, Capacity, 0};
        check_hr(device->CreateQueryHeap(&desc, IID_PPV_ARGS(&heap)), "timestamp heap");
        D3D12_HEAP_PROPERTIES props{};
        props.Type = D3D12_HEAP_TYPE_READBACK;
        props.CreationNodeMask = props.VisibleNodeMask = 1;
        D3D12_RESOURCE_DESC buffer{};
        buffer.Dimension = D3D12_RESOURCE_DIMENSION_BUFFER;
        buffer.Width = Capacity * sizeof(UINT64);
        buffer.Height = buffer.DepthOrArraySize = buffer.MipLevels = buffer.SampleDesc.Count = 1;
        buffer.Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
        check_hr(device->CreateCommittedResource(&props, D3D12_HEAP_FLAG_NONE, &buffer,
            D3D12_RESOURCE_STATE_COPY_DEST, nullptr, IID_PPV_ARGS(&data)), "timestamp readback");
        events.reserve(Capacity / 2);
    }
    void begin(ID3D12GraphicsCommandList* list, Pass p) {
        if (!queue) return;
        if (running != PassCount) throw std::runtime_error("Overlapping timer scopes");
        running = p;
        events.push_back({p, stamp(list)});
    }
    void end(ID3D12GraphicsCommandList* list) {
        if (!queue) return;
        if (running == PassCount) throw std::runtime_error("Unpaired timer end");
        stamp(list);
        running = PassCount;
    }
    void ready(ID3D12GraphicsCommandList* list) {
        if (queue) breakpoint = stamp(list);
    }
    void discard() {
        if (running != PassCount) throw std::runtime_error("Unfinished timer on unmeasured frame");
        events.clear();
        count = 0;
        breakpoint = Capacity;
    }
    void resolve(ID3D12GraphicsCommandList* list) {
        if (!queue) return;
        if (!count || running != PassCount) throw std::runtime_error("Incomplete timed frame");
        list->ResolveQueryData(heap.Get(), D3D12_QUERY_TYPE_TIMESTAMP, 0, count, data.Get(), 0);
    }
    // Called after the engine's frame fence. No additional GPU synchronisation.
    Readings collect() {
        Readings result;
        D3D12_RANGE read{0, sizeof(UINT64) * count};
        void* raw = nullptr;
        check_hr(data->Map(0, &read, &raw), "map GPU timestamps");
        std::array<UINT64, Capacity> times;
        std::memcpy(times.data(), raw, read.End);
        D3D12_RANGE noWrites{0,0};
        data->Unmap(0, &noWrites);
        for (auto e : events)
            result.ms[e.pass] += elapsed_ms(times[e.first], times[e.first + 1], frequency);
        UINT64 gpu = 0, cpu = 0;
        if (breakpoint < count && SUCCEEDED(queue->GetClockCalibration(&gpu, &cpu))) {
            const double seconds = (double(times[breakpoint]) - double(gpu)) / double(frequency);
            result.ready = uint64_t(double(cpu) + seconds * double(qpc_hz()));
        }
        events.clear();
        count = 0;
        breakpoint = Capacity;
        return result;
    }
};

}
