#pragma once
#include <mutex>
#include <string>
#include <unordered_map>

// Only the diagnostic route enables this. File requests originate on the
// producer; paired resource creation and selection run on the render thread.
namespace texture_trace {
static const bool enabled = std::getenv("HOST_TEXTURE_TRACE") && std::getenv("HOST_TRACE") &&
                            std::getenv("SM64RT_AUDIT_CAMERA") && std::getenv("SM64RT_WORKER");
static std::mutex guard;
static std::unordered_map<unsigned, std::string> pending;
struct Pair { RT64_TEXTURE *master, *worker; };
static std::unordered_map<unsigned, Pair> uploaded;
static unsigned sky = 0;
static bool selectedThisDraw = false;

static void requested(unsigned id, const char *path) {
    std::string name(path);
    if (name.rfind("gfx/textures/skyboxes/", 0) != 0 && name != "gfx/levels/ending/cake.png") return;
    if (!id || name.find_first_not_of("abcdefghijklmnopqrstuvwxyz_/.0123456789") != std::string::npos)
        host_bridge::fail("unexpected texture name or key");
    const std::lock_guard<std::mutex> lock(guard);
    if (!pending.emplace(id, name).second) host_bridge::fail("duplicate texture request");
    std::fprintf(stderr, "TextureTrace file %u %s\n", id, name.c_str());
}

static void created(unsigned id, const RT64_TEXTURE_DESC &desc, RT64_TEXTURE *master) {
    const std::lock_guard<std::mutex> lock(guard);
    auto it = pending.find(id);
    if (it == pending.end()) return;
    auto worker = host_bridge::textures.get(master);
    if (!master || !worker || worker == master || !desc.bytes ||
        !uploaded.emplace(id, Pair{master, worker}).second)
        host_bridge::fail("invalid texture upload pair");
    pending.erase(it);
    std::fprintf(stderr, "TextureTrace upload %u %d %d %d %d %d\n", id,
                 int(desc.format == RT64_TEXTURE_FORMAT_RGBA8), int(desc.width),
                 int(desc.height), int(desc.rowPitch), int(desc.byteCount));
}

static void selected(unsigned id, RT64_TEXTURE *texture) {
    if (id) {
        auto it = uploaded.find(id);
        if (it == uploaded.end() || it->second.master != texture ||
            it->second.worker != host_bridge::textures.get(texture))
            host_bridge::fail("sky pair does not match uploaded texture");
    }
    sky = id;
    selectedThisDraw = true;
}

static void draw(unsigned key) {
    // Inactive draws also consume their selection. A subsequent active
    // frame cannot inherit the last selection from a loading screen.
    if (key >= 8 && !traceClosed) {
        if (!selectedThisDraw) host_bridge::fail("missing sky selection");
        std::fprintf(stderr, "TextureTrace draw %u %u\n", key, sky);
    }
    selectedThisDraw = false;
}
}
