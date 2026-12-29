#pragma once
#include "transfer_layout.h"

#include <windows.h>
#include <d3d12.h>
#include <wrl/client.h>
#include <sstream>
#include <utility>

namespace mgpu {
namespace transfer_detail {

using Microsoft::WRL::ComPtr;

inline void check(HRESULT hr, const char* operation) {
    if (FAILED(hr)) {
        std::ostringstream s;
        s << operation << " failed, HRESULT 0x" << std::hex << static_cast<unsigned long>(hr);
        throw std::runtime_error(s.str());
    }
}

struct Handle {
    HANDLE value = nullptr;
    Handle() = default;
    Handle(const Handle&) = delete;
    Handle& operator=(const Handle&) = delete;
    ~Handle() { if (value) CloseHandle(value); }
};

inline bool done(ID3D12Fence* fence, std::uint64_t target) {
    const auto value = fence->GetCompletedValue();
    if (value == removed) throw std::runtime_error("D3D12 device removed during transfer");
    return value >= target;
}

inline void await_fence(ID3D12Fence* fence, std::uint64_t target, DWORD timeout_ms = 30000) {
    if (done(fence, target)) return;
    Handle event;
    event.value = CreateEventW(nullptr, FALSE, FALSE, nullptr);
    if (!event.value) check(HRESULT_FROM_WIN32(GetLastError()), "CreateEvent");
    check(fence->SetEventOnCompletion(target, event.value), "SetEventOnCompletion");
    const auto result = WaitForSingleObject(event.value, timeout_ms);
    if (result == WAIT_FAILED) check(HRESULT_FROM_WIN32(GetLastError()), "WaitForSingleObject");
    if (!done(fence, target)) throw std::runtime_error("D3D12 transfer fence timed out");
}

inline ComPtr<ID3D12CommandQueue> queue(ID3D12Device* d, D3D12_COMMAND_LIST_TYPE type) {
    D3D12_COMMAND_QUEUE_DESC desc{};
    desc.Type = type;
    ComPtr<ID3D12CommandQueue> q;
    check(d->CreateCommandQueue(&desc, IID_PPV_ARGS(&q)), "CreateCommandQueue");
    return q;
}

inline ComPtr<ID3D12Fence> fence(ID3D12Device* d, bool shared = false) {
    const auto flags = shared ? D3D12_FENCE_FLAG_SHARED | D3D12_FENCE_FLAG_SHARED_CROSS_ADAPTER
                              : D3D12_FENCE_FLAG_NONE;
    ComPtr<ID3D12Fence> f;
    check(d->CreateFence(0, flags, IID_PPV_ARGS(&f)), "CreateFence");
    return f;
}

template<class T>
ComPtr<T> share(ID3D12Device* owner, T* object, ID3D12Device* peer) {
    Handle h;
    check(owner->CreateSharedHandle(object, nullptr, GENERIC_ALL, nullptr, &h.value),
          "CreateSharedHandle");
    ComPtr<T> opened;
    check(peer->OpenSharedHandle(h.value, IID_PPV_ARGS(&opened)), "OpenSharedHandle");
    return opened;
}

inline D3D12_RESOURCE_DESC buffer_desc(std::uint64_t size) {
    D3D12_RESOURCE_DESC desc{};
    desc.Dimension = D3D12_RESOURCE_DIMENSION_BUFFER;
    desc.Width = size;
    desc.Height = desc.DepthOrArraySize = desc.MipLevels = 1;
    desc.SampleDesc.Count = 1;
    desc.Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
    return desc;
}

inline D3D12_RESOURCE_DESC texture_desc(const Layout& layout, DXGI_FORMAT format) {
    auto desc = buffer_desc(layout.width);
    desc.Dimension = D3D12_RESOURCE_DIMENSION_TEXTURE2D;
    desc.Height = layout.height;
    desc.Format = format;
    desc.Layout = D3D12_TEXTURE_LAYOUT_UNKNOWN;
    return desc;
}

inline ComPtr<ID3D12Resource> local(ID3D12Device* d, const D3D12_RESOURCE_DESC& desc,
                                    D3D12_HEAP_TYPE type, D3D12_RESOURCE_STATES state) {
    D3D12_HEAP_PROPERTIES heap{};
    heap.Type = type;
    heap.CreationNodeMask = heap.VisibleNodeMask = 1;
    ComPtr<ID3D12Resource> r;
    check(d->CreateCommittedResource(&heap, D3D12_HEAP_FLAG_NONE, &desc, state, nullptr,
                                     IID_PPV_ARGS(&r)), "CreateCommittedResource");
    return r;
}

inline D3D12_PLACED_SUBRESOURCE_FOOTPRINT footprint(ID3D12Device* d,
                                                    const D3D12_RESOURCE_DESC& texture) {
    D3D12_PLACED_SUBRESOURCE_FOOTPRINT result{};
    UINT rows = 0;
    UINT64 row_size = 0, bytes = 0;
    d->GetCopyableFootprints(&texture, 0, 1, 0, &result, &rows, &row_size, &bytes);
    const auto& f = result.Footprint;
    if (bytes == UINT64_MAX || !bytes || rows != texture.Height || result.Offset != 0 ||
        f.Format != texture.Format || f.Width != texture.Width || f.Height != texture.Height ||
        f.Depth != 1 || !row_size || f.RowPitch < row_size ||
        f.RowPitch % D3D12_TEXTURE_DATA_PITCH_ALIGNMENT != 0)
        throw std::runtime_error("invalid texture copy footprint");
    return result;
}

inline D3D12_TEXTURE_COPY_LOCATION subresource(ID3D12Resource* texture) {
    D3D12_TEXTURE_COPY_LOCATION l{};
    l.pResource = texture;
    l.Type = D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX;
    l.SubresourceIndex = 0;
    return l;
}

inline D3D12_TEXTURE_COPY_LOCATION linear(ID3D12Resource* buffer,
                                         D3D12_PLACED_SUBRESOURCE_FOOTPRINT fp) {
    D3D12_TEXTURE_COPY_LOCATION l{};
    l.pResource = buffer;
    l.Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT;
    l.PlacedFootprint = fp;
    return l;
}

inline void execute(ID3D12CommandQueue* q, ID3D12GraphicsCommandList* list) {
    ID3D12CommandList* lists[] = {list};
    q->ExecuteCommandLists(1, lists);
}

inline void flush(ID3D12Device* d, ID3D12CommandQueue* q) {
    if (!q) return;
    auto f = fence(d);
    check(q->Signal(f.Get(), 1), "drain Signal");
    await_fence(f.Get(), 1);
}

struct Timing {
    std::uint64_t begin_qpc = 0, end_qpc = 0;
    double active_ms = 0.0;
    std::array<std::uint64_t, max_segments> starts{}, ends{};
    double before_ms(std::uint64_t cutoff, std::uint64_t hz) const {
        std::uint64_t total = 0;
        for (unsigned i=0; i<max_segments; ++i) {
            const auto stop = ends[i] < cutoff ? ends[i] : cutoff;
            if (starts[i] && stop > starts[i]) total += stop - starts[i];
        }
        return hz ? 1000. * double(total) / double(hz) : 0.;
    }
};

// One query pair per submitted copy, resolved in the final list on the same
// queue. Report active time separately from the interval including queue waits.
class Timestamps {
    ComPtr<ID3D12QueryHeap> heap_;
    ComPtr<ID3D12Resource> readback_;
    UINT64 frequency_ = 0;
public:
    void init(ID3D12Device* d, ID3D12CommandQueue* q) {
        const bool copy = q->GetDesc().Type == D3D12_COMMAND_LIST_TYPE_COPY;
        if (copy) {
            D3D12_FEATURE_DATA_D3D12_OPTIONS3 features{};
            if (FAILED(d->CheckFeatureSupport(D3D12_FEATURE_D3D12_OPTIONS3, &features,
                                               sizeof features)) ||
                !features.CopyQueueTimestampQueriesSupported) return;
        }
        if (FAILED(q->GetTimestampFrequency(&frequency_)) || !frequency_) return;
        D3D12_QUERY_HEAP_DESC desc{};
        desc.Type = copy ? D3D12_QUERY_HEAP_TYPE_COPY_QUEUE_TIMESTAMP
                         : D3D12_QUERY_HEAP_TYPE_TIMESTAMP;
        desc.Count = 2 * max_segments;
        if (FAILED(d->CreateQueryHeap(&desc, IID_PPV_ARGS(&heap_)))) return;
        readback_ = local(d, buffer_desc(sizeof(UINT64) * desc.Count),
                          D3D12_HEAP_TYPE_READBACK, D3D12_RESOURCE_STATE_COPY_DEST);
    }

    void mark(ID3D12GraphicsCommandList* list, unsigned index) const {
        if (heap_) list->EndQuery(heap_.Get(), D3D12_QUERY_TYPE_TIMESTAMP, index);
    }

    void resolve(ID3D12GraphicsCommandList* list, unsigned pieces = 1) const {
        if (heap_)
            list->ResolveQueryData(heap_.Get(), D3D12_QUERY_TYPE_TIMESTAMP, 0,
                                   2 * pieces, readback_.Get(), 0);
    }

    Timing read(ID3D12CommandQueue* q, unsigned pieces = 1) const {
        if (!heap_) return {};
        UINT64 gpu = 0, cpu = 0;
        LARGE_INTEGER hz{};
        if (FAILED(q->GetClockCalibration(&gpu, &cpu)) || !QueryPerformanceFrequency(&hz)) return {};
        D3D12_RANGE bytes{0, sizeof(UINT64) * 2 * pieces}, empty{};
        void* data = nullptr;
        check(readback_->Map(0, &bytes, &data), "map GPU timestamps");
        const auto ticks = static_cast<const UINT64*>(data);
        Timing t{};
        t.begin_qpc = calibrated_qpc(ticks[0], gpu, cpu, frequency_, hz.QuadPart);
        t.end_qpc = calibrated_qpc(ticks[2 * pieces - 1], gpu, cpu, frequency_, hz.QuadPart);
        bool ordered = t.begin_qpc && t.end_qpc >= t.begin_qpc;
        for (unsigned i = 0; i < pieces; ++i) {
            const auto first = ticks[2 * i], last = ticks[2 * i + 1];
            t.starts[i] = calibrated_qpc(first, gpu, cpu, frequency_, hz.QuadPart);
            t.ends[i] = calibrated_qpc(last, gpu, cpu, frequency_, hz.QuadPart);
            if (last < first || (i && first < ticks[2 * i - 1])) ordered = false;
            else t.active_ms += double(last - first) * 1000.0 / double(frequency_);
        }
        readback_->Unmap(0, &empty);
        return ordered ? t : Timing{};
    }
};

struct Copies {
    ComPtr<ID3D12CommandAllocator> allocator;
    std::array<ComPtr<ID3D12GraphicsCommandList>, max_segments> lists;
    Timestamps timestamps;

    void init(ID3D12Device* d, ID3D12CommandQueue* q, unsigned segments) {
        const auto type = q->GetDesc().Type;
        if (type != D3D12_COMMAND_LIST_TYPE_COPY && type != D3D12_COMMAND_LIST_TYPE_DIRECT)
            throw std::invalid_argument("unsupported transfer queue type");
        check(d->CreateCommandAllocator(type, IID_PPV_ARGS(&allocator)), "create transfer allocator");
        for (unsigned i = 0; i < segments; ++i) {
            check(d->CreateCommandList(0, type, allocator.Get(), nullptr,
                                       IID_PPV_ARGS(&lists[i])), "create transfer list");
            check(lists[i]->Close(), "initial COPY close");
        }
        timestamps.init(d, q);
    }

    void record(unsigned i, unsigned parts, const D3D12_TEXTURE_COPY_LOCATION& dst,
                unsigned y, const D3D12_TEXTURE_COPY_LOCATION& src, const D3D12_BOX* region) {
        if (!i) check(allocator->Reset(), "reset COPY allocator");
        auto* list = lists[i].Get();
        check(list->Reset(allocator.Get(), nullptr), "reset COPY list");
        // A non-simultaneous texture promoted to COPY_DEST on DIRECT does
        // not decay like one on COPY. Keep it writable across the segments
        // and return it to COMMON before the renderer receives the slot.
        // The source is read-only and the cross-adapter resources are buffers.
        const bool directImport = dst.Type == D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX &&
                                  list->GetType() == D3D12_COMMAND_LIST_TYPE_DIRECT;
        D3D12_RESOURCE_BARRIER barrier{};
        if (directImport) {
            barrier.Type = D3D12_RESOURCE_BARRIER_TYPE_TRANSITION;
            barrier.Transition.pResource = dst.pResource;
            barrier.Transition.Subresource = D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES;
            barrier.Transition.StateBefore = D3D12_RESOURCE_STATE_COMMON;
            barrier.Transition.StateAfter = D3D12_RESOURCE_STATE_COPY_DEST;
            if (!i) list->ResourceBarrier(1, &barrier);
        }
        timestamps.mark(list, 2 * i);
        list->CopyTextureRegion(&dst, 0, y, 0, &src, region);
        timestamps.mark(list, 2 * i + 1);
        if (directImport && i + 1 == parts) {
            std::swap(barrier.Transition.StateBefore, barrier.Transition.StateAfter);
            list->ResourceBarrier(1, &barrier);
        }
        if (i + 1 == parts) timestamps.resolve(list, parts);
        check(list->Close(), "COPY close");
    }
};

inline void bind_direct(ID3D12Device* device, ID3D12CommandQueue* direct,
                        ComPtr<ID3D12CommandQueue>& bound) {
    if (!direct || (bound && direct != bound.Get()) ||
        direct->GetDesc().Type != D3D12_COMMAND_LIST_TYPE_DIRECT)
        throw std::invalid_argument("transfer requires a fixed DIRECT queue per device");
    if (!bound) {
        ComPtr<ID3D12Device> owner;
        check(direct->GetDevice(IID_PPV_ARGS(&owner)), "DIRECT GetDevice");
        if (owner.Get() != device) throw std::invalid_argument("DIRECT queue on wrong device");
        bound = direct;
    }
}

inline unsigned pixel_size(DXGI_FORMAT format) {
    if (format == DXGI_FORMAT_R16G16B16A16_FLOAT) return 8;
    if (format == DXGI_FORMAT_R11G11B10_FLOAT) return 4;
    throw std::invalid_argument("unsupported transfer format");
}

} // namespace transfer_detail

// Single submitting thread. Read only the first 'rows' of the returned texture.
// Both external textures enter and leave each handoff in COMMON.
class Transfer {
    template<class T> using Ptr = Microsoft::WRL::ComPtr<T>;
    struct Slot {
        Ptr<ID3D12Resource> source, imported;
        std::array<Ptr<ID3D12Resource>, transfer_detail::max_segments> output, input;
        transfer_detail::Copies out, in;
        unsigned parts = 0;
    };

    Ptr<ID3D12Device> master_, worker_;
    Ptr<ID3D12CommandQueue> master_direct_, worker_direct_, master_copy_, worker_copy_;
    Ptr<ID3D12Fence> produced_, exported_, imported_, released_;
    Ptr<ID3D12Fence> prefix_ready_;
    Ptr<ID3D12Resource> prefix_;
    std::uint64_t prefix_serial_ = 0;
    Ptr<ID3D12Fence> ready_worker_, ready_master_, consumed_master_, consumed_worker_;
    Ptr<ID3D12Heap> worker_heap_, master_heap_;
    const transfer_detail::Layout layout_;
    const DXGI_FORMAT format_;
    D3D12_PLACED_SUBRESOURCE_FOOTPRINT footprint_{};
    std::uint64_t slot_bytes_ = 0, ticket_ = 0;
    transfer_detail::Ring ring_;
    std::array<Slot, transfer_detail::slot_count> slots_;

    void create_slots() {
        using namespace transfer_detail;
        const auto texture = texture_desc(layout_, format_);
        footprint_ = footprint(worker_.Get(), texture);
        const auto master_fp = footprint(master_.Get(), texture);
        const auto pitch = footprint_.Footprint.RowPitch;
        if (pitch != master_fp.Footprint.RowPitch || pitch < layout_.payload(1))
            throw std::runtime_error("incompatible copy row pitches");
        auto buffer = buffer_desc(std::uint64_t(pitch) * layout_.segment_rows());
        buffer.Flags = D3D12_RESOURCE_FLAG_ALLOW_CROSS_ADAPTER;
        const auto w = worker_->GetResourceAllocationInfo(0, 1, &buffer);
        const auto m = master_->GetResourceAllocationInfo(0, 1, &buffer);
        const auto align = w.Alignment > m.Alignment ? w.Alignment : m.Alignment;
        const auto bytes = w.SizeInBytes > m.SizeInBytes ? w.SizeInBytes : m.SizeInBytes;
        if (!m.Alignment || !w.Alignment || bytes == UINT64_MAX ||
            m.SizeInBytes < buffer.Width || w.SizeInBytes < buffer.Width ||
            align % m.Alignment || align % w.Alignment)
            throw std::runtime_error("cross-adapter buffer placement unsupported");
        const auto stride = ((bytes + align - 1) / align) * align;
        slot_bytes_ = stride * layout_.segments;
        D3D12_HEAP_DESC h{};
        h.SizeInBytes = slot_count * slot_bytes_;
        h.Properties.Type = D3D12_HEAP_TYPE_DEFAULT;
        h.Properties.CreationNodeMask = h.Properties.VisibleNodeMask = 1;
        // Cross-adapter heaps can reject the texture-deny flags implied by
        // ALLOW_ONLY_BUFFERS (E_INVALIDARG on RTX 5090). Place buffers only.
        h.Flags = D3D12_HEAP_FLAG_SHARED | D3D12_HEAP_FLAG_SHARED_CROSS_ADAPTER;
        check(worker_->CreateHeap(&h, IID_PPV_ARGS(&worker_heap_)), "create shared DEFAULT heap");
        master_heap_ = share(worker_.Get(), worker_heap_.Get(), master_.Get());
        if (master_heap_->GetDesc().SizeInBytes != worker_heap_->GetDesc().SizeInBytes ||
            master_heap_->GetDesc().SizeInBytes < h.SizeInBytes)
            throw std::runtime_error("shared heap size mismatch");

        for (unsigned s = 0; s < slot_count; ++s) {
            auto& slot = slots_[s];
            for (unsigned i = 0; i < layout_.segments; ++i) {
                const auto offset = s * slot_bytes_ + i * stride;
                check(worker_->CreatePlacedResource(worker_heap_.Get(), offset, &buffer,
                        D3D12_RESOURCE_STATE_COMMON, nullptr, IID_PPV_ARGS(&slot.output[i])),
                      "place worker transfer buffer");
                check(master_->CreatePlacedResource(master_heap_.Get(), offset, &buffer,
                        D3D12_RESOURCE_STATE_COMMON, nullptr, IID_PPV_ARGS(&slot.input[i])),
                      "place master transfer buffer");
                for (auto* r : {slot.output[i].Get(), slot.input[i].Get()}) {
                    const auto desc = r->GetDesc();
                    if (desc.Dimension != buffer.Dimension || desc.Layout != buffer.Layout ||
                        desc.Width != buffer.Width || !(desc.Flags & buffer.Flags))
                        throw std::runtime_error("shared buffer description mismatch");
                }
            }
            slot.imported = local(master_.Get(), texture, D3D12_HEAP_TYPE_DEFAULT,
                                  D3D12_RESOURCE_STATE_COMMON);
            slot.out.init(worker_.Get(), worker_copy_.Get(), layout_.segments);
            slot.in.init(master_.Get(), master_copy_.Get(), layout_.segments);
        }
    }

public:
    Transfer(ID3D12Device* master, ID3D12Device* worker, unsigned width, unsigned height,
             DXGI_FORMAT format = DXGI_FORMAT_R16G16B16A16_FLOAT, unsigned segments = 1,
             bool streaming = false, ID3D12CommandQueue* masterDirect = nullptr,
             ID3D12CommandQueue* workerDirect = nullptr)
        : master_(master), worker_(worker),
          layout_(width, height, transfer_detail::pixel_size(format), segments), format_(format) {
        using namespace transfer_detail;
        if (!master || !worker) throw std::invalid_argument("missing transfer device");
        const auto a = master->GetAdapterLuid(), b = worker->GetAdapterLuid();
        if (a.HighPart == b.HighPart && a.LowPart == b.LowPart)
            throw std::invalid_argument("transfer requires different adapter LUIDs");
        if (masterDirect || workerDirect) {
            if (streaming || !masterDirect || !workerDirect)
                throw std::invalid_argument("DIRECT transfers require both render queues and no streaming");
            bind_direct(master, masterDirect, master_direct_);
            bind_direct(worker, workerDirect, worker_direct_);
            master_copy_ = master_direct_;
            worker_copy_ = worker_direct_;
        } else {
            master_copy_ = queue(master, D3D12_COMMAND_LIST_TYPE_COPY);
            worker_copy_ = queue(worker, D3D12_COMMAND_LIST_TYPE_COPY);
        }
        produced_ = fence(worker);
        if (streaming) {
            if (segments != 4) throw std::invalid_argument("streaming needs four segments");
            prefix_ready_ = fence(worker);
            prefix_ = local(worker, texture_desc(layout_, format_), D3D12_HEAP_TYPE_DEFAULT,
                            D3D12_RESOURCE_STATE_COMMON);
        }
        exported_ = fence(worker);
        imported_ = fence(master);
        released_ = fence(master);
        ready_worker_ = fence(worker, true);
        ready_master_ = share(worker, ready_worker_.Get(), master);
        consumed_master_ = fence(master, true);
        consumed_worker_ = share(master, consumed_master_.Get(), worker);
        create_slots();
    }

    Transfer(const Transfer&) = delete;
    Transfer& operator=(const Transfer&) = delete;
    ~Transfer() noexcept {
        try { drain(); }
        catch (const std::exception& e) { OutputDebugStringA(e.what()); }
    }

    bool on_render_queues() const noexcept {
        return master_copy_.Get() == master_direct_.Get() && worker_copy_.Get() == worker_direct_.Get();
    }
    unsigned tail_rows(unsigned rows) const { return prefix_ ? layout_.tail(rows) : 0; }
    ID3D12Resource* prefix_texture() const { return prefix_.Get(); }
    void prefix_ready(ID3D12CommandQueue* direct, std::uint64_t serial) {
        if (!prefix_ || serial <= prefix_serial_) throw std::logic_error("unexpected GI prefix");
        transfer_detail::bind_direct(worker_.Get(), direct, worker_direct_);
        transfer_detail::check(direct->Signal(prefix_ready_.Get(), serial), "GI prefix Signal");
        prefix_serial_ = serial;
    }

    void send(ID3D12CommandQueue* workerDirect, ID3D12Resource* workerTexture,
              std::uint64_t serial, unsigned rows) {
        using namespace transfer_detail;
        const auto parts = layout_.parts(rows);
        const bool streaming = tail_rows(rows) != 0;
        if (streaming && serial != prefix_serial_) throw std::logic_error("missing GI prefix");
        if (!workerTexture || ticket_ >= UINT64_MAX - parts)
            throw std::invalid_argument("missing worker texture or exhausted transfer tickets");
        const auto desc = workerTexture->GetDesc();
        Ptr<ID3D12Device> owner;
        check(workerTexture->GetDevice(IID_PPV_ARGS(&owner)), "source GetDevice");
        if (owner.Get() != worker_.Get() || desc.Dimension != D3D12_RESOURCE_DIMENSION_TEXTURE2D ||
            desc.Width != layout_.width || desc.Height != layout_.height ||
            desc.DepthOrArraySize != 1 || desc.MipLevels != 1 ||
            desc.SampleDesc.Count != 1 || desc.Format != format_)
            throw std::invalid_argument("worker texture does not match transfer");
        bind_direct(worker_.Get(), workerDirect, worker_direct_);
        const auto previous = ring_.send(serial);
        auto& slot = slots_[Ring::index(serial)];
        // Allocators and query heaps must be idle before CPU reuse. No CPU
        // wait for the master's DIRECT consumer of the previous import.
        if (previous) {
            await_fence(exported_.Get(), previous);
            await_fence(imported_.Get(), previous);
        }
        slot.source = workerTexture;
        slot.parts = parts;
        const auto target = subresource(slot.imported.Get());
        for (unsigned i = 0; i < parts; ++i) {
            const auto part = streaming ? layout_.stream_region(rows,i) : layout_.region(rows, i);
            const auto source = subresource(streaming && i < 3 ? prefix_.Get() : workerTexture);
            const unsigned y = streaming && i == 3 ? 0 : part.first;
            auto fp = footprint_;
            fp.Footprint.Height = part.count;
            const D3D12_BOX box{0, y, 0, layout_.width, y + part.count, 1};
            // Each segment has a disjoint placed buffer. Copies::record
            // handles the texture state differences between COPY and DIRECT.
            slot.out.record(i, parts, linear(slot.output[i].Get(), fp), 0, source, &box);
            slot.in.record(i, parts, target, part.first, linear(slot.input[i].Get(), fp), nullptr);
        }
        check(workerDirect->Signal(produced_.Get(), serial), "worker production Signal");
        check(worker_copy_->Wait(streaming ? prefix_ready_.Get() : produced_.Get(), serial), "worker COPY Wait");
        if (previous) {
            check(worker_copy_->Wait(consumed_worker_.Get(), previous), "shared slot Wait");
            check(master_copy_->Wait(released_.Get(), previous), "master texture Wait");
        }
        for (unsigned i = 0; i < parts; ++i) {
            if (streaming && i == 3) check(worker_copy_->Wait(produced_.Get(), serial), "GI tail Wait");
            execute(worker_copy_.Get(), slot.out.lists[i].Get());
            if (i + 1 == parts)
                check(worker_copy_->Signal(exported_.Get(), serial), "worker export Signal");
            check(worker_copy_->Signal(ready_worker_.Get(), ++ticket_), "cross-device ready Signal");
            check(master_copy_->Wait(ready_master_.Get(), ticket_), "cross-device ready Wait");
            execute(master_copy_.Get(), slot.in.lists[i].Get());
        }
        check(workerDirect->Wait(exported_.Get(), serial), "worker source reuse Wait");
        check(master_copy_->Signal(consumed_master_.Get(), serial), "cross-device consumed Signal");
        check(master_copy_->Signal(imported_.Get(), serial), "master import Signal");
    }

    ID3D12Resource* receive(ID3D12CommandQueue* masterDirect, std::uint64_t serial) {
        using namespace transfer_detail;
        bind_direct(master_.Get(), masterDirect, master_direct_);
        ring_.receive(serial);
        check(masterDirect->Wait(imported_.Get(), serial), "master import Wait");
        return slots_[Ring::index(serial)].imported.Get();
    }

    void release(ID3D12CommandQueue* masterDirect, std::uint64_t serial) {
        using namespace transfer_detail;
        bind_direct(master_.Get(), masterDirect, master_direct_);
        ring_.release(serial);
        check(masterDirect->Signal(released_.Get(), serial), "master release Signal");
    }

    std::uint64_t slot_bytes() const noexcept { return slot_bytes_; }
    std::uint64_t payload_bytes(unsigned rows) const { return layout_.payload(rows); }

    transfer_detail::Timing timing(std::uint64_t serial, bool copy_in) const {
        using namespace transfer_detail;
        if (!ring_.matches(serial)) return {};
        const auto& slot = slots_[Ring::index(serial)];
        if (copy_in) {
            if (!done(imported_.Get(), serial)) return {};
            return slot.in.timestamps.read(master_copy_.Get(), slot.parts);
        }
        if (!done(exported_.Get(), serial)) return {};
        return slot.out.timestamps.read(worker_copy_.Get(), slot.parts);
    }

    std::uint64_t ready_qpc(std::uint64_t serial) const { return timing(serial, true).end_qpc; }

    // A CPU wait for serial latency measurements only. The rendering path
    // should use receive() to queue the dependency without blocking the CPU.
    void await_import(std::uint64_t serial) const {
        if (!ring_.matches(serial)) throw std::invalid_argument("expired transfer frame");
        transfer_detail::await_fence(imported_.Get(), serial);
    }

    void drain() {
        using namespace transfer_detail;
        flush(worker_.Get(), worker_copy_.Get());
        flush(master_.Get(), master_copy_.Get());
        if (!on_render_queues()) {
            flush(worker_.Get(), worker_direct_.Get());
            flush(master_.Get(), master_direct_.Get());
        }
    }
};
} // namespace mgpu
