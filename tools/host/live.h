#pragma once
#include <algorithm>
#include <unordered_set>
#include "texture_trace.h"
#include "entry_view.h"

namespace live {
static RT64_LIBRARY paired;
static std::unordered_set<RT64_MESH*> rayMeshes;
static std::unordered_set<RT64_INSTANCE*> visible;
static TraceTag tag{}, last{};
static unsigned sub = 0;
static bool canReproject = false, warming = false;
static const bool auditEntry = tickLimit && std::getenv("SM64RT_AUDIT_ENTRY_HISTORY");
static const bool traceEntry = tickLimit && std::getenv("SM64RT_AUDIT_CAMERA");
static EntryView priorEntry{}, currentEntry{};
static bool entryCut = false;
static RT64_MATRIX4 lastEntryMatrix{};
static bool originalReprojection = false;

static void install(RT64_LIBRARY &lib) {
    paired = lib;
    lib.CreateMesh = [](RT64_DEVICE *d, int flags) {
        auto mesh = paired.CreateMesh(d, flags);
        if (flags & RT64_MESH_RAYTRACE_ENABLED) rayMeshes.insert(mesh);
        return mesh;
    };
    lib.DestroyMesh = [](RT64_MESH *m) {
        rayMeshes.erase(m);
        paired.DestroyMesh(m);
    };
    lib.SetInstanceDescription = [](RT64_INSTANCE *i, RT64_INSTANCE_DESC desc) {
        if (rayMeshes.count(desc.mesh)) visible.insert(i);
        else visible.erase(i);
        paired.SetInstanceDescription(i, desc);
    };
    lib.DestroyInstance = [](RT64_INSTANCE *i) {
        visible.erase(i);
        paired.DestroyInstance(i);
    };
    lib.SetViewPerspective = [](RT64_VIEW *v, RT64_MATRIX4 m, float fov, float n, float f, bool reproj) {
        originalReprojection = reproj;
        if (!warming && (tag.inLevel == 1 || entryCut) && renderAlpha == 1.f) {
            currentEntry = {v, tag.tick, sub, tag.level, tag.area, tag.demo, fov, n, f};
            lastEntryMatrix = m;
            std::memcpy(currentEntry.matrix, m.m, sizeof(currentEntry.matrix));
            // A cut blocks history from the previous tick, not an identical
            // view already drawn from the current immutable frame slot.
            if (sub) reproj = activeKey >= 8 && currentEntry.follows(priorEntry);
            else if (entryCut) reproj = false;
        }
        canReproject = reproj;
        paired.SetViewPerspective(v, m, fov, n, f, reproj);
    };
    lib.DrawDevice = [](RT64_DEVICE *d, int sync, float delta) {
        // Only decide after this frame's instances have been updated and retired.
        const bool active = !visible.empty() && (warming || tag.inLevel);
        const bool changed = !active || !activeKey || !canReproject || tag.level != last.level ||
                             tag.area != last.area || tag.demo != last.demo;
        const bool gap = tag.tick - last.tick > 2;
        resetGI = changed || gap || (tag.inLevel == 1 && !sub);
        // A dropped snapshot invalidates image history. In the same room it
        // need not restart load balancing at a fixed 25% worker allocation.
        static const bool replaceSnapshots = uncapped && std::getenv("HOST_REALTIME");
        const bool keepSplit = (replaceSnapshots || snapshotGap) && !changed && gap && tag.tick > last.tick;
        last = tag;
        // A fast frame can have many more than eight interpolations per tick.
        // Reserve keys 0 and 7 for uploads and warmup. Keep replay keys stable.
        static unsigned sequence = 0;
        const unsigned frameId = uncapped ? 8u + sequence % 9999990u :
                              ((tag.tick-1u) % 1200000u + 1u) * 8u + sub;
        if (tag.tick && !warming) ++sequence;
        activeKey = warming ? 7 : active ? frameId : 0;
        host_bridge::frame = activeKey;
        const bool entry = activeKey >= 8 && currentEntry.view;
        if (tickLimit && entry && entryCut && !sub)
            std::fprintf(stderr, "EntryCut %u %u\n", priorEntry.tick, tag.tick);
        if (traceEntry && entry)
            std::fprintf(stderr, "EntryView %u %d %d\n", activeKey, int(originalReprojection), int(canReproject));
        if (auditEntry && !SetEnvironmentVariableA("SM64RT_ENTRY_DRAW", entry ? "1" : "0"))
            host_bridge::fail("entry history selection");
        if (texture_trace::enabled)
            texture_trace::draw(activeKey);
        char key[24];
        std::snprintf(key, sizeof(key), "%u", activeKey);
        if (!SetEnvironmentVariableA("SM64RT_HOST_FRAME", key) ||
            !SetEnvironmentVariableA("SM64RT_RESET", resetGI ? "1" : "0") ||
            !SetEnvironmentVariableA("SM64RT_KEEP_SPLIT", keepSplit ? "1" : "0"))
            host_bridge::fail("live frame selection");
        paired.DrawDevice(d, sync, delta);
        if (entry) priorEntry = currentEntry;
        else priorEntry.view = nullptr;
        currentEntry.view = nullptr;
    };
}
static void warmup(RT64_SHADER *shader) {
    if (std::getenv("HOST_TRACE") && std::getenv("HOST_NO_WARMUP")) return;
    // Drive both ping-pong buffers through real DXR, copies and filtering
    // before gameplay. Exercise surface and miss paths with a dark material.
    auto start = GetTickCount64();
    auto &lib = RT64.lib;
    lib.SetViewDescription(RT64.view, RT64.renderViewDesc);
    RT64_INSTANCE_DESC inst{};
    inst.mesh = lib.CreateMesh(RT64.device, RT64_MESH_RAYTRACE_ENABLED);
    float v[6][13] = {};
    for (int i=0; i<6; ++i) {
        v[i][0] = i%3 == 0 ? -3.f : i%3 == 1 ? 3.f : 0.f;
        v[i][1] = i%3 == 2 ? 3.f : -2.f;
        v[i][2] = i<3 ? 3.f : -3.f;
        v[i][3] = v[i][12] = 1.f;
        v[i][6] = i<3 ? -1.f : 1.f;
    }
    unsigned indices[] = {0,1,2,3,4,5};
    lib.SetMesh(inst.mesh, v, 6, sizeof(v[0]), indices, 6);
    auto obj = lib.CreateInstance(RT64.scene);
    inst.shader = shader;
    inst.flags = RT64_INSTANCE_DISABLE_BACKFACE_CULLING;
    inst.material.solidAlphaMultiplier = inst.material.shadowAlphaMultiplier = 1.f;
    lib.SetSceneDescription(RT64.scene, RT64_SCENE_DESC{});
    inst.transform = inst.previousTransform = RT64.identityTransform;
    inst.diffuseTexture = RT64.blankTexture;
    // The host normally caches its textures for the entire process. In an
    // audited capture only, use an equivalent temporary white texture on
    // the first warmup draw, then rebind before retiring the pair.
    RT64_TEXTURE *probe = nullptr;
    const auto originalCount = host_bridge::textures.handles.size();
    if (host_bridge::audit) {
        static unsigned char white[64*64*4];
        std::fill_n(white, sizeof(white), 255);
        RT64_TEXTURE_DESC desc{};
        desc.bytes = white;
        desc.byteCount = sizeof(white);
        desc.format = RT64_TEXTURE_FORMAT_RGBA8;
        desc.width = desc.height = 64;
        desc.rowPitch = 64*4;
        probe = lib.CreateTexture(RT64.device, desc);
        inst.diffuseTexture = probe;
    }
    lib.SetInstanceDescription(obj, inst);
    lib.SetViewPerspective(RT64.view, RT64.identityTransform, 0.8f, 0.1f, 1000.f, true);
    warming = true;
    lib.DrawDevice(RT64.device, 0, 16.f);
    if (probe) {
        inst.diffuseTexture = RT64.blankTexture;
        lib.SetInstanceDescription(obj, inst);
    }
    lib.DrawDevice(RT64.device, 0, 16.f);
    if (probe) {
        lib.DestroyTexture(probe);
        if (host_bridge::textures.handles.size() != originalCount)
            host_bridge::fail("texture probe count mismatch");
        host_bridge::audit->validate();
        std::fprintf(stderr, "Live texture probe rebound and retired\n");
    }
    warming = false;
    activeKey = 0;
    lib.DestroyInstance(obj);
    lib.DestroyMesh(inst.mesh);
    std::fprintf(stderr, "Live warmup_ms=%llu\n", GetTickCount64()-start);
    std::fflush(stderr);
}
}
