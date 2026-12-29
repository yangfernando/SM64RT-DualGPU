#define _CRT_SECURE_NO_WARNINGS
#include "../tools/host/resource_audit.h"
#include <cassert>
#include <cstring>

using namespace host_bridge;
template<class F> void reject(const char *expected, F run) {
    try { run(); }
    catch (const char *why) { assert(std::strcmp(why, expected) == 0); return; }
    assert(false);
}

struct Description {
    int *mesh, *shader, *diffuseTexture, *normalTexture, *specularTexture;
};
int main() {
    ResourceAudit state([](const char *why){ throw why; });
    int a[8]{}, b[8]{};
    state.put(Kind::Instance, a, b);
    reject("unbound live instance", [&]{ state.validate(); });
    state.put(Kind::Mesh, a+1, b+1);
    state.put(Kind::Shader, a+2, b+2);
    state.put(Kind::Texture, a+3, b+3);
    state.put(Kind::Texture, a+4, b+4);
    reject("duplicate resource handle", [&]{ state.put(Kind::Texture, a+5, b+3); });
    Description master{a+1, a+2, nullptr, a+3, a+4};
    Description worker{b+1, b+2, nullptr, b+4, b+3};
    reject("worker generation mismatch", [&]{ state.bind(a, master, worker); });
    worker.normalTexture = b+3;
    worker.specularTexture = b+4;
    state.bind(a, master, worker);
    reject("uninitialized mesh referenced at draw", [&]{ state.validate(); });
    state.mesh(a+1);
    state.validate();

    // A replacement may reuse BOTH addresses. Neither the old texture nor
    // the old mesh becomes valid until the instance is explicitly rebound.
    state.drop(Kind::Texture, a+4, b+4);
    state.put(Kind::Texture, a+4, b+4);
    reject("retired generation referenced at draw", [&]{ state.validate(); });
    state.bind(a, master, worker);
    state.validate();
    state.drop(Kind::Mesh, a+1, b+1);
    state.put(Kind::Mesh, a+1, b+1);
    state.mesh(a+1);
    reject("retired generation referenced at draw", [&]{ state.validate(); });
    state.bind(a, master, worker);
    state.validate();

    state.put(Kind::View, a+6, b+6);
    state.setSky(a+6, a+3);
    state.drop(Kind::Instance, a, b);
    state.drop(Kind::Texture, a+3, b+3);
    reject("retired generation referenced at draw", [&]{ state.validate(); });
    state.setSky(a+6, nullptr);
    state.validate();
    reject("unknown master handle", [&]{ state.drop(Kind::Instance, a, b); });
    reject("negative light count", [&]{ state.setLights(-1); });
    std::puts("Resource audit: 9 invalid states rejected, rebind and retirement passed.");
}
