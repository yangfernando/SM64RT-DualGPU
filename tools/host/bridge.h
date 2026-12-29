#pragma once
#include <unordered_map>
#include <cstdio>
#include <cstdlib>
#include "resource_audit.h"

// Single game instance, one render thread. All device-owned handles in an
// instance must be translated, including optional normal and specular maps.
namespace host_bridge {
static RT64_LIBRARY raw;
static RT64_DEVICE *worker = nullptr;
static HWND hidden = nullptr;
static unsigned frame = 0, pairs = 0;

[[noreturn]] static void fail(const char *reason) {
    std::fprintf(stderr, "Host bridge: %s\n", reason);
    std::fflush(stderr);
    ExitProcess(4);
}

static ResourceAudit *audit = nullptr;
template<class T, Kind kind> struct Pairs {
    std::unordered_map<T*, T*> handles;
    T *put(T *a, T *b, bool ray = false) {
        if (!a || !b || !handles.emplace(a, b).second) fail("invalid resource creation");
        if (audit) audit->put(kind, a, b, ray);
        return a;
    }
    T *get(T *a) const {
        if (!a) return nullptr;
        auto it = handles.find(a);
        if (it == handles.end()) fail("unmapped resource");
        if (audit) audit->pair(kind, a, it->second);
        return it->second;
    }
    void drop(T *a, void (*destroy)(T*)) {
        if (!a) return;
        T *b = get(a);
        if (audit) audit->drop(kind, a, b);
        destroy(b);
        handles.erase(a);
        destroy(a);
    }
};
static Pairs<RT64_SCENE, Kind::Scene> scenes;
static Pairs<RT64_VIEW, Kind::View> views;
static Pairs<RT64_TEXTURE, Kind::Texture> textures;
static Pairs<RT64_SHADER, Kind::Shader> shaders;
static Pairs<RT64_MESH, Kind::Mesh> meshes;
static Pairs<RT64_INSTANCE, Kind::Instance> instances;

static void select(unsigned tick, unsigned sub) {
    frame = (tick > 60 && tick <= 300) ? tick * 8 + sub : 0;
    char key[24];
    std::snprintf(key, sizeof(key), "%u", frame);
    if (!SetEnvironmentVariableA("SM64RT_HOST_FRAME", key)) fail("frame selection");
}

static void install(RT64_LIBRARY &lib, HWND window) {
    raw = lib;
    if (!std::getenv("SM64RT_HOST") || !std::getenv("SM64RT_DI") ||
        !std::getenv("SM64RT_GI")) fail("use tools/host/run.py");
    lib.SetViewDescription = [](RT64_VIEW *v, RT64_VIEW_DESC d) {
        d.denoiserEnabled = liveHost && std::getenv("SM64RT_DENOISE") && std::atoi(std::getenv("SM64RT_DENOISE")) == 1;
        d.resolutionScale = 1.0f;
        d.upscaler = RT64_UPSCALER_OFF;
        d.diSamples = std::atoi(std::getenv("SM64RT_DI"));
        d.giSamples = std::atoi(std::getenv("SM64RT_GI"));
        raw.SetViewDescription(v, d);
        d.denoiserEnabled = false;
        if (worker) raw.SetViewDescription(views.get(v), d);
    };
    if (!std::getenv("SM64RT_WORKER")) return;
    if (liveHost && std::getenv("HOST_TRACE") && std::getenv("HOST_LOCKSTEP")) {
        if (auto path = std::getenv("HOST_RESOURCE_TRACE")) {
            static ResourceAudit state(fail);
            state.open(path, std::getenv("HOST_BINDING_TRACE"));
            audit = &state;
        }
    }
    RECT rect{};
    GetClientRect(window, &rect);
    hidden = CreateWindowA("STATIC", "RT64 worker", WS_POPUP, 0, 0, rect.right, rect.bottom,
                           nullptr, nullptr, GetModuleHandle(nullptr), nullptr);
    if (!hidden || !SetEnvironmentVariableA("SM64RT_ROLE", "worker")) fail("worker window");
    worker = raw.CreateDevice(hidden);
    if (!SetEnvironmentVariableA("SM64RT_ROLE", "master") || !worker) fail("worker device");

    lib.CreateScene = [](RT64_DEVICE *d) {
        auto a = raw.CreateScene(d);
        return scenes.put(a, raw.CreateScene(worker));
    };
    lib.CreateView = [](RT64_SCENE *s) {
        auto a = raw.CreateView(s);
        return views.put(a, raw.CreateView(scenes.get(s)));
    };
    lib.CreateMesh = [](RT64_DEVICE *d, int flags) {
        auto a = raw.CreateMesh(d, flags);
        return meshes.put(a, raw.CreateMesh(worker, flags), (flags & RT64_MESH_RAYTRACE_ENABLED)!=0);
    };
    lib.CreateTexture = [](RT64_DEVICE *d, RT64_TEXTURE_DESC desc) {
        auto a = raw.CreateTexture(d, desc);
        return textures.put(a, raw.CreateTexture(worker, desc));
    };
    lib.CreateShader = [](RT64_DEVICE *d, unsigned id, unsigned filter, unsigned u, unsigned v, int flags) {
        auto a = raw.CreateShader(d, id, filter, u, v, flags);
        return shaders.put(a, raw.CreateShader(worker, id, filter, u, v, flags));
    };
    lib.CreateInstance = [](RT64_SCENE *s) {
        auto a = raw.CreateInstance(s);
        return instances.put(a, raw.CreateInstance(scenes.get(s)));
    };
    lib.SetMesh = [](RT64_MESH *m, void *vb, int n, int stride, unsigned *ib, int count) {
        raw.SetMesh(m, vb, n, stride, ib, count);
        raw.SetMesh(meshes.get(m), vb, n, stride, ib, count);
        if (audit) audit->mesh(m);
    };
    lib.SetInstanceDescription = [](RT64_INSTANCE *i, RT64_INSTANCE_DESC d) {
        raw.SetInstanceDescription(i, d);
        struct Refs {
            RT64_MESH *mesh;
            RT64_SHADER *shader;
            RT64_TEXTURE *diffuseTexture, *normalTexture, *specularTexture;
        };
        const Refs original{d.mesh, d.shader, d.diffuseTexture, d.normalTexture, d.specularTexture};
        d.mesh = meshes.get(d.mesh);
        d.shader = shaders.get(d.shader);
        d.diffuseTexture = textures.get(d.diffuseTexture);
        d.normalTexture = textures.get(d.normalTexture);
        d.specularTexture = textures.get(d.specularTexture);
        if (audit) audit->bind(i, original, d);
        raw.SetInstanceDescription(instances.get(i), d);
    };
    lib.SetSceneDescription = [](RT64_SCENE *s, RT64_SCENE_DESC d) {
        raw.SetSceneDescription(s, d);
        raw.SetSceneDescription(scenes.get(s), d);
    };
    lib.SetSceneLights = [](RT64_SCENE *s, RT64_LIGHT *lights, int n) {
        raw.SetSceneLights(s, lights, n);
        raw.SetSceneLights(scenes.get(s), lights, n);
        if (audit) audit->setLights(n);
    };
    lib.SetViewSkyPlane = [](RT64_VIEW *v, RT64_TEXTURE *t) {
        raw.SetViewSkyPlane(v, t);
        raw.SetViewSkyPlane(views.get(v), textures.get(t));
        if (audit) audit->setSky(v, t);
    };
    lib.SetViewPerspective = [](RT64_VIEW *v, RT64_MATRIX4 m, float fov, float n, float f, bool reproj) {
        raw.SetViewPerspective(v, m, fov, n, f, reproj);
        raw.SetViewPerspective(views.get(v), m, fov, n, f, reproj);
    };
    lib.DestroyTexture = [](RT64_TEXTURE *p) { textures.drop(p, raw.DestroyTexture); };
    lib.DestroyMesh = [](RT64_MESH *p) { meshes.drop(p, raw.DestroyMesh); };
    lib.DestroyInstance = [](RT64_INSTANCE *p) { instances.drop(p, raw.DestroyInstance); };
    lib.DestroyShader = [](RT64_SHADER *p) { shaders.drop(p, raw.DestroyShader); };
    lib.DestroyView = [](RT64_VIEW *p) { views.drop(p, raw.DestroyView); };
    lib.DestroyScene = [](RT64_SCENE *p) { scenes.drop(p, raw.DestroyScene); };
    lib.DrawDevice = [](RT64_DEVICE *d, int sync, float delta) {
        // Even a title frame can contain pending BLAS and texture uploads.
        if (audit) audit->validate();
        raw.DrawDevice(worker, 0, delta);
        raw.DrawDevice(d, sync, delta);
        if (audit && frame >= 8 && !traceClosed) audit->write(frame);
        if (frame && (!liveHost || std::getenv("HOST_TRACE")) && (++pairs == 1 || pairs % 60 == 0)) {
            std::fprintf(stderr, "Host pairs=%u key=%u textures=%zu shaders=%zu meshes=%zu instances=%zu\n",
                pairs, frame, textures.handles.size(), shaders.handles.size(),
                meshes.handles.size(), instances.handles.size());
            std::fflush(stderr);
        }
    };
}
}
