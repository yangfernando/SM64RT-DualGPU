// Compare the two actual Generate() upload blocks without a GPU or a command queue.
#include <Windows.h>
#include <d3d12.h>
#include <DirectXMath.h>
#include <vector>
#include <stdexcept>
#include <iostream>

using namespace DirectX;
using Descriptor = D3D12_RAYTRACING_INSTANCE_DESC;

struct Bottom {
    UINT64 address;
    UINT64 GetGPUVirtualAddress() const { return address; }
};

struct Instance {
    Bottom* bottomLevelAS;
    XMMATRIX transform;
    UINT instanceID, hitGroupIndex, flags;
};

struct Buffer {
    std::vector<Descriptor> data;
    D3D12_RANGE dirty{};
    bool reads = false, fail = false;
    int maps = 0, unmaps = 0;

    explicit Buffer(size_t bytes) : data(bytes / sizeof(Descriptor) + 1) {
        memset(data.data(), 0xab, data.size() * sizeof(Descriptor));
    }
    HRESULT Map(UINT, const D3D12_RANGE* read, void** dst) {
        ++maps;
        reads = !read || read->Begin != read->End;
        *dst = fail ? nullptr : data.data();
        return fail ? E_FAIL : S_OK;
    }
    void Unmap(UINT, const D3D12_RANGE* written) {
        ++unmaps;
        if (written) dirty = *written;
    }
};

struct Generator {
    std::vector<Instance> m_instances;
    std::vector<Descriptor> m_cpuDescriptors;
    UINT64 m_instanceDescsSizeInBytes = 0;
    void reference(Buffer* descriptorsBuffer, bool updateOnly) {
#include "original.inc"
    }
    void staged(Buffer* descriptorsBuffer, bool updateOnly) {
#include "staged.inc"
    }
};

int main() {
    Generator g;
    Bottom bottoms[] = {{0x1234567800001000ULL}, {0x8765432100002000ULL}};
    for (unsigned count : {1u, 3u, 4u, 255u, 256u, 257u, 5u, 1u, 0u}) {
        g.m_instances.clear();
        for (unsigned i = 0; i < count; ++i) {
            XMMATRIX m = XMMatrixRotationZ(float(i) * .17f) * XMMatrixTranslation(2.f, -float(i), float(count));
            g.m_instances.push_back({&bottoms[i%2], m, 0xffffffu-i, 17u*i, i%4});
        }
        const size_t active = count * sizeof(Descriptor);
        const size_t bytes = (active + 255) & ~size_t(255);
        g.m_instanceDescsSizeInBytes = bytes;
        for (bool update : {false,true}) {
            Buffer a(bytes), b(bytes);
            g.reference(&a,update);
            g.staged(&b,update);
            if (memcmp(a.data.data(),b.data.data(),bytes+sizeof(Descriptor)) ||
                b.reads || b.maps != (count ? 1 : 0) || b.maps != b.unmaps ||
                b.dirty.Begin != 0 || b.dirty.End != (update ? active : bytes)) return 1;
        }
    }
    g.m_instances.push_back({bottoms,XMMatrixIdentity(),0,0,0});
    Buffer buf(256);
    try { g.staged(&buf,false); return 2; } catch (const std::logic_error&) {}
    if (buf.maps) return 3;
    g.m_instanceDescsSizeInBytes = 256;
    buf.fail = true;
    try { g.staged(&buf,false); return 4; } catch (const std::logic_error&) {}
    if (buf.maps != 1 || buf.unmaps) return 5;
    std::cout << "Matched TLAS bytes, padding and guard region in 18 cases. Map and size errors passed.\n";
}
