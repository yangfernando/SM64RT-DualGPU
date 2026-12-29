#pragma once
#include <windows.h>
#include <d3dkmthk.h>
#include <cstdio>
#include <string>

#pragma comment(lib, "gdi32.lib")

// Virtual outputs can have different LUIDs but share one physical renderer.
// The display address cannot stand in for the render address on such systems.
inline std::string render_address(LUID luid) {
    D3DKMT_OPENADAPTERFROMLUID open{};
    open.AdapterLuid = luid;
    if (D3DKMTOpenAdapterFromLuid(&open) != 0) return {};
    D3DKMT_ADAPTERADDRESS address{};
    D3DKMT_QUERYADAPTERINFO query{};
    query.hAdapter = open.hAdapter;
    query.Type = KMTQAITYPE_ADAPTERADDRESS_RENDER;
    query.pPrivateDriverData = &address;
    query.PrivateDriverDataSize = sizeof(address);
    const auto status = D3DKMTQueryAdapterInfo(&query);
    D3DKMT_CLOSEADAPTER close{};
    close.hAdapter = open.hAdapter;
    D3DKMTCloseAdapter(&close);
    if (status != 0 || address.BusNumber > 255 || address.DeviceNumber > 31 ||
        address.FunctionNumber > 7) return {};
    char text[16];
    std::snprintf(text, sizeof(text), "%02X:%02X.%X", address.BusNumber,
                  address.DeviceNumber, address.FunctionNumber);
    return text;
}
