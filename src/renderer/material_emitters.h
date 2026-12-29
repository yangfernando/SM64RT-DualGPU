#pragma once
// Private RT64 extension. No GPU addresses or material indices from another
// adapter are retained. The suffix is rebuilt after the final TLAS ordering.
#include <DirectXMath.h>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <stdexcept>
#include <vector>

namespace mgpu {
static_assert(sizeof(RT64_MATERIAL)==132 && sizeof(DirectX::XMFLOAT3)==12 &&
              offsetof(RT64_MATERIAL,reflectionFactor)==20 &&
              offsetof(RT64_MATERIAL,specularColor)==36 &&
              offsetof(RT64_MATERIAL,selfLight)==68 &&
              offsetof(RT64_MATERIAL,lightGroupMaskBits)==80 &&
              offsetof(RT64_MATERIAL,fogColor)==84 &&
              offsetof(RT64_MATERIAL,fogEnabled)==120,
              "Unexpected RT64 structured material or position stride");
constexpr uint32_t emitterBins=1u<<23; // ptRand returns midpoints of these bins.
// Pinned host texture_mods.json: both segment2 water materials. Bubbles,
// ghosts and snow also refract but have different coefficients.
inline bool waterMaterial(const RT64_MATERIAL& m) {
    return std::abs(m.refractionFactor-0.95f)<0.001f &&
        std::abs(m.solidAlphaMultiplier-0.75f)<0.001f &&
        (std::abs(m.uvDetailScale-0.2f)<0.001f || std::abs(m.uvDetailScale-0.4f)<0.001f);
}
struct EmitterMesh {
    std::vector<DirectX::XMFLOAT3> positions;
    std::vector<unsigned> indices;

    void update(const void* vertices, int count, int stride, const unsigned* elements, int size) {
        if (!vertices || !elements || count<=0 || stride<12 || size<=0 || size%3)
            throw std::runtime_error("Invalid triangle input for material PT");
        // Pinned RT64 layout: the first three floats of every vertex are xyz.
        positions.resize(count);
        for (int i=0;i<count;++i)
            std::memcpy(&positions[i],static_cast<const char*>(vertices)+size_t(i)*stride,12);
        indices.assign(elements,elements+size);
        for (auto index:indices)
            if (index>=positions.size()) throw std::runtime_error("Emitter mesh index out of bounds");
    }

    // Test the camera against actual XZ triangle footprints. A single
    // infinite plane would incorrectly flood neighbouring dry rooms.
    bool submerged(const DirectX::XMMATRIX& transform,DirectX::FXMVECTOR eye) const {
        using namespace DirectX;
        auto relative=[&](size_t k) {
            XMFLOAT3 v;
            XMStoreFloat3(&v,XMVectorSubtract(XMVector3TransformCoord(
                XMLoadFloat3(&positions[indices[k]]),transform),eye));
            return v;
        };
        auto cross=[](const XMFLOAT3& a,const XMFLOAT3& b) { return a.x*b.z-a.z*b.x; };
        for (size_t i=0;i<indices.size();i+=3) {
            auto a=relative(i),b=relative(i+1),c=relative(i+2);
            float u=cross(b,c),v=cross(c,a),w=cross(a,b),sum=u+v+w;
            if (std::abs(sum)<1e-6f || u*sum<0 || v*sum<0 || w*sum<0) continue;
            if ((u*a.y+v*b.y+w*c.y)/sum>0.f) return true;
        }
        return false;
    }

    void append(std::vector<RT64_MATERIAL>& table, unsigned slot, const DirectX::XMMATRIX& transform,
                const RT64_VECTOR3& emission) const {
        using namespace DirectX;
        if (indices.empty()) throw std::runtime_error("Missing material PT mesh upload");
        // Only a proposal. Textured colour and coverage come from the actual ray hit.
        const float luminance=float(0.2126*std::fmax(emission.x,0.f)+
                                    0.7152*std::fmax(emission.y,0.f)+
                                    0.0722*std::fmax(emission.z,0.f));
        if (!std::isfinite(luminance)) throw std::runtime_error("Nonfinite emitter luminance");
        auto world=[&](size_t k) {
            return XMVector3TransformCoord(XMLoadFloat3(&positions[indices[k]]),transform);
        };
        auto xyz=[](FXMVECTOR v) {
            XMFLOAT3 p;
            XMStoreFloat3(&p,v);
            return RT64_VECTOR3{p.x,p.y,p.z};
        };
        // One suffix element per nondegenerate emissive primitive. Reuse the
        // existing structured SRV's stride and keep raster instance IDs intact.
        // Entries are sorted on (slot, primitive), including for shared meshes.
        for (size_t i=0;i<indices.size();i+=3) {
            const auto a=world(i),b=world(i+1),c=world(i+2);
            const auto cross=XMVector3Cross(XMVectorSubtract(b,a),XMVectorSubtract(c,a));
            const float area=0.5f*XMVectorGetX(XMVector3Length(cross));
            if (!std::isfinite(area)) throw std::runtime_error("Nonfinite emissive triangle");
            if (!(area>0.0f)) continue;
            if (table.size()>=emitterBins) throw std::runtime_error("Emitter count exceeds RNG resolution");
            RT64_MATERIAL t{};
            t.diffuseTexIndex=int(slot);
            t.normalTexIndex=int(i/3);
            t.specularColor=xyz(a);
            t.selfLight=xyz(b);
            t.fogColor=xyz(c);
            t.reflectionFactor=area;
            t.uvDetailScale=luminance;
            table.push_back(t);
        }
    }
};

// Keep (slot, primitive) order for the inverse lookup on BSDF hits. Reserve
// one bin per triangle, so even dim emitters survive cumulative rounding.
inline void buildEmitterCdf(std::vector<RT64_MATERIAL>& table) {
    if (table.empty()) return;
    const auto weight=[](const RT64_MATERIAL& t) { return double(t.reflectionFactor)*t.uvDetailScale; };
    double sum=0.0, cumulative=0.0;
    for (const auto& t:table) sum+=weight(t);
    const auto count=static_cast<uint32_t>(table.size());
    uint32_t previous=0;
    for (uint32_t i=0;i<count;++i) {
        auto& t=table[i];
        cumulative+=weight(t);
        const double fraction=sum>0.0 ? cumulative/sum : double(i+1u)/count;
        const uint32_t end=(i+1u==count) ? emitterBins :
            i+1u+static_cast<uint32_t>((emitterBins-count)*fraction);
        t.lightGroupMaskBits=end; // exclusive upper bound
        t.fogEnabled=end-previous; // exact discrete mass in bins
        previous=end;
    }
}

inline uint32_t materialElements(size_t instances,size_t emitters) {
    // View keeps a 32-bit, 256-byte rounded allocation size.
    constexpr size_t limit=(UINT32_MAX-255u)/sizeof(RT64_MATERIAL);
    if (instances>limit || emitters>limit-instances)
        throw std::runtime_error("Material and emitter SRV size overflow");
    return static_cast<uint32_t>(instances+emitters);
}
} // namespace mgpu
