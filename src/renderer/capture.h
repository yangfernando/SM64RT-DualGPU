#pragma once
#include "merge.h"
#include "mgpu_pt_core/partition.h"

namespace mgpu {
// Captures are opt-in. The normal performance runs never allocate readback textures.
class Capture {
    ComPtr<ID3D12Resource> staging;
    D3D12_PLACED_SUBRESOURCE_FOOTPRINT layout{};
    UINT rows = 0;
public:
    void record(ID3D12Device* device, ID3D12GraphicsCommandList* cmd, ID3D12Resource* src,
                D3D12_RESOURCE_STATES state, const Partition* worker = nullptr, bool packedRows = false) {
        auto desc = src->GetDesc();
        if (!staging) {
            UINT64 size = 0;
            device->GetCopyableFootprints(&desc, 0, 1, 0, &layout, nullptr, nullptr, &size);
            D3D12_HEAP_PROPERTIES props{};
            props.Type = D3D12_HEAP_TYPE_READBACK;
            props.CreationNodeMask = props.VisibleNodeMask = 1;
            D3D12_RESOURCE_DESC buf{};
            buf.Dimension = D3D12_RESOURCE_DIMENSION_BUFFER;
            buf.Width = size;
            buf.Height = buf.DepthOrArraySize = buf.MipLevels = buf.SampleDesc.Count = 1;
            buf.Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
            check_hr(device->CreateCommittedResource(&props, D3D12_HEAP_FLAG_NONE, &buf,
                D3D12_RESOURCE_STATE_COPY_DEST, nullptr, IID_PPV_ARGS(&staging)), "capture buffer");
        }
        if (desc.Width != layout.Footprint.Width || desc.Height != layout.Footprint.Height ||
            desc.Format != layout.Footprint.Format) throw std::runtime_error("Capture dimensions changed");
        transition(cmd, src, state, D3D12_RESOURCE_STATE_COPY_SOURCE);
        D3D12_TEXTURE_COPY_LOCATION from{}, to{};
        from.pResource = src;
        from.Type = D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX;
        to.pResource = staging.Get();
        to.Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT;
        to.PlacedFootprint = layout;
        rows = desc.Height;
        if (worker) {
            // Only the imported GI is packed. Both primary passes use global coordinates.
            rows = 0;
            for (const auto& span : worker->worker_spans) {
                const UINT y = packedRows ? span.packed_y : span.global_y;
                if (!span.rows || span.packed_y != rows || span.rows > desc.Height - rows ||
                    y > desc.Height - span.rows)
                    throw std::runtime_error("Invalid import capture span");
                const D3D12_BOX box{0, y, 0, layout.Footprint.Width, y + span.rows, 1};
                cmd->CopyTextureRegion(&to, 0, rows, 0, &from, &box);
                rows += span.rows;
            }
            if (!rows || rows != worker->worker_rows)
                throw std::runtime_error("Incomplete import capture");
        } else cmd->CopyTextureRegion(&to, 0, 0, 0, &from, nullptr);
        transition(cmd, src, D3D12_RESOURCE_STATE_COPY_SOURCE, state);
    }
    void save(const std::string& base) {
        if (!staging) throw std::runtime_error("Capture missing");
        auto info = layout.Footprint;
        bool ppm = info.Format == DXGI_FORMAT_R8G8B8A8_UNORM;
        const bool ids = info.Format == DXGI_FORMAT_R32_SINT;
        const bool depth = info.Format == DXGI_FORMAT_R32_FLOAT;
        const bool flow = info.Format == DXGI_FORMAT_R16G16_FLOAT;
        const bool position = info.Format == DXGI_FORMAT_R32G32B32A32_FLOAT;
        if (!ppm && !ids && !depth && !flow && !position && info.Format != DXGI_FORMAT_R16G16B16A16_FLOAT)
            throw std::runtime_error("Unexpected capture format");
        std::ofstream file(base + (ppm ? ".ppm" : ids ? ".r32s" : depth ? ".r32f" : flow ? ".rg16f" :
            position ? ".rgba32f" : ".rgba16f"), std::ios::binary);
        file.exceptions(std::ios::failbit | std::ios::badbit);
        if (ppm) file << "P6\n" << info.Width << " " << rows << "\n255\n";
        std::vector<char> rgb(ppm ? info.Width * 3 : 0);
        const UINT bytes = info.Width * (ppm || ids || depth || flow ? 4 : position ? 16 : 8);
        D3D12_RANGE read{SIZE_T(layout.Offset), SIZE_T(layout.Offset + SIZE_T(rows-1)*info.RowPitch + bytes)}, noWrites{0,0};
        void* raw = nullptr;
        check_hr(staging->Map(0, &read, &raw), "map capture");
        try {
            for (UINT y = 0; y < rows; ++y) {
                auto p = static_cast<const char*>(raw) + layout.Offset + size_t(y) * info.RowPitch;
                if (ppm) {
                    for (UINT x = 0; x < info.Width; ++x) std::memcpy(rgb.data()+3*x, p+4*x, 3);
                    file.write(rgb.data(), rgb.size());
                } else file.write(p, bytes);
            }
            file.close();
        } catch (...) { staging->Unmap(0, &noWrites); throw; }
        staging->Unmap(0, &noWrites);
    }
};

struct PrimaryCapture {
    Capture id, depth, normal;
    uint64_t frame = 0;
    void record(ID3D12Device* device, ID3D12GraphicsCommandList* cmd, uint64_t serial,
                const Partition* crop, ID3D12Resource* ids, ID3D12Resource* z, ID3D12Resource* normals) {
        if (frame == serial) throw std::runtime_error("Duplicate Primary capture");
        constexpr auto state = D3D12_RESOURCE_STATE_UNORDERED_ACCESS;
        id.record(device, cmd, ids, state, crop);
        depth.record(device, cmd, z, state, crop);
        normal.record(device, cmd, normals, state, crop);
        frame = serial;
    }
    void save(const std::string& base, uint64_t serial) {
        if (frame != serial) throw std::runtime_error("Missing or stale Primary capture");
        id.save(base + "-id");
        depth.save(base + "-depth");
        normal.save(base + "-normal");
    }
};
}
