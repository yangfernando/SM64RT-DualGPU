#pragma once
#include <array>
#include <cstdio>
#include <unordered_map>
#include <vector>

// Capture-only shadow state. Callers must supply a non-returning error handler.
namespace host_bridge {
enum class Kind { Scene, View, Texture, Shader, Mesh, Instance, Count };
class ResourceAudit {
    using Handle = const void*;
    using Id = unsigned long long;
    using Mapping = std::unordered_map<Handle, Id>;
    struct Pool {
        Mapping master, worker;
        Id created = 0, dropped = 0;
    };
    Pool pools[static_cast<unsigned>(Kind::Count)];
    Pool &pool(Kind k) { return pools[static_cast<unsigned>(k)]; }
    void (*fail)(const char*);
    std::FILE *out = nullptr;
    std::FILE *trace = nullptr;
    // Keep an ordinal per address across retirements. No process address
    // enters the capture. Pair lifetimes have independent, monotonic IDs.
    Mapping slots;
    struct Event {
        const char *name;
        Id id;
        std::array<Id,5> data;
    };
    std::vector<Event> pending;
    Id slot(Handle handle) {
        return slots.emplace(handle,slots.size()+1).first->second;
    }
    Id next = 0, meshWrites = 0, instanceWrites = 0, rebinds = 0, lightUpdates = 0;
    int lights = 0;
    // Keep references by generation so address reuse cannot revive an old binding.
    std::unordered_map<Id, bool> ready;
    using Binding = std::array<Id, 5>;
    std::unordered_map<Id, Binding> bindings;
    std::unordered_map<Id, Id> sky;

    Id lookup(Kind kind, Handle a) {
        auto &map = pool(kind).master;
        auto it = map.find(a);
        if (it == map.end()) fail("unknown master handle");
        return it->second;
    }
    void requireLive(Id id) {
        if (!id) return;
        auto it = ready.find(id);
        if (it == ready.end()) fail("retired generation referenced at draw");
        if (!it->second) fail("uninitialized mesh referenced at draw");
    }
public:
    explicit ResourceAudit(void (*error)(const char*)) : fail(error) {}
    void open(const char *path, const char *bindingPath = nullptr) {
        if (bindingPath) {
            trace = std::fopen(bindingPath,"wb");
            if (!trace) fail("binding trace open");
            std::fputs("event,id,a,b,c,d,e\n",trace);
        }
        out = std::fopen(path, "wb");
        if (!out) fail("resource trace open");
        std::fprintf(out, "key,lights,mesh_writes,instance_writes,rebinds,light_updates,bindings");
        for (auto k : {"scene","view","texture","shader","mesh","instance"})
            std::fprintf(out, ",%s_created,%s_dropped,%s_live", k,k,k);
        std::fputc('\n', out);
    }
    void put(Kind k, Handle a, Handle b, bool ray = false) {
        auto &p = pool(k);
        if (!a || !b || a == b || p.master.count(a) || p.worker.count(b) ||
            p.master.count(b) || p.worker.count(a)) fail("duplicate resource handle");
        p.master.emplace(a, ++next);
        p.worker.emplace(b, next);
        ready.emplace(next, k != Kind::Mesh);
        ++p.created;
        if (trace && (k==Kind::Instance || k==Kind::Mesh)) {
            pending.push_back({k==Kind::Mesh ? "mesh" : "instance", next,
                               {slot(a),slot(b),Id(ray),0,0}});
        }
    }
    Id pair(Kind k, Handle a, Handle b) {
        if (!a && !b) return 0;
        Id id = lookup(k, a);
        auto &other = pool(k).worker;
        auto it = other.find(b);
        if (it == other.end() || it->second != id) fail("worker generation mismatch");
        return id;
    }
    void drop(Kind k, Handle a, Handle b) {
        Id id = pair(k, a, b);
        if (!id) fail("missing pair at retirement");
        auto &p = pool(k);
        p.master.erase(a);
        p.worker.erase(b);
        ++p.dropped;
        if (trace && (k==Kind::Instance || k==Kind::Mesh))
            pending.push_back({k==Kind::Mesh ? "drop_mesh" : "drop_instance",id,{}});
        ready.erase(id);
        if (k == Kind::Instance) bindings.erase(id);
        if (k == Kind::View) sky.erase(id);
    }
    void mesh(Handle m) {
        const auto id = lookup(Kind::Mesh, m);
        ready.at(id) = true;
        if (trace) pending.push_back({"upload",id,{}});
        ++meshWrites;
    }
    template<class Master, class Worker>
    void bind(Handle i, const Master &a, const Worker &b) {
        Id id = lookup(Kind::Instance, i);
        Binding refs{pair(Kind::Mesh, a.mesh, b.mesh), pair(Kind::Shader, a.shader, b.shader),
                     pair(Kind::Texture, a.diffuseTexture, b.diffuseTexture),
                     pair(Kind::Texture, a.normalTexture, b.normalTexture),
                     pair(Kind::Texture, a.specularTexture, b.specularTexture)};
        if (!refs[0] || !refs[1]) fail("missing mesh or shader");
        auto prev = bindings.find(id);
        if (prev != bindings.end() && prev->second != refs) ++rebinds;
        bindings[id] = refs;
        if (trace) pending.push_back({"bind",id,refs});
        ++instanceWrites;
    }
    void setSky(Handle v, Handle t) {
        sky[lookup(Kind::View, v)] = t ? lookup(Kind::Texture, t) : 0;
    }
    void setLights(int count) {
        if (count < 0) fail("negative light count");
        lights = count;
        ++lightUpdates;
    }
    void validate() {
        if (bindings.size() != pool(Kind::Instance).master.size()) fail("unbound live instance");
        for (auto &entry : bindings)
            for (Id id : entry.second) requireLive(id);
        for (auto &entry : sky) requireLive(entry.second);
    }
    void write(unsigned key) {
        if (trace) {
            // Commit only through the last active draw, just like resources.csv.
            for (const auto &event : pending) {
                const auto &v = event.data;
                std::fprintf(trace,"%s,%llu,%llu,%llu,%llu,%llu,%llu\n",
                             event.name,event.id,v[0],v[1],v[2],v[3],v[4]);
            }
            pending.clear();
            std::fprintf(trace,"draw,%u,0,0,0,0,0\n",key);
            if (std::fflush(trace) || std::ferror(trace)) fail("binding trace write");
        }
        std::fprintf(out, "%u,%d,%llu,%llu,%llu,%llu,%zu", key, lights, meshWrites,
                     instanceWrites, rebinds, lightUpdates, bindings.size());
        for (auto &p : pools)
            std::fprintf(out, ",%llu,%llu,%zu", p.created, p.dropped, p.master.size());
        std::fputc('\n', out);
        if (std::fflush(out) || std::ferror(out)) fail("resource trace write");
    }
};
}
