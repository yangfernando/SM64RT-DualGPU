// Build from a Visual Studio x64 developer prompt. Does not create a window.
#include <windows.h>
#include <dxgi1_6.h>
#include <d3d12.h>
#include "render_address.h"
#include <wrl/client.h>
#include <cstdio>
#include <string>
using Microsoft::WRL::ComPtr;

static std::string csv_text(const wchar_t* input) {
    std::string text = "\"";
    char utf8[1024] = {};
    if (!WideCharToMultiByte(CP_UTF8, 0, input, -1, utf8, sizeof utf8, nullptr, nullptr))
        return "\"unknown\"";
    for (const char* p = utf8; *p; ++p) {
        if (*p == '"') text += '"';
        text += *p;
    }
    return text + '"';
}

int main() {
    ComPtr<IDXGIFactory1> factory;
    if (FAILED(CreateDXGIFactory1(IID_PPV_ARGS(&factory)))) return 1;
    std::puts("luid,name,vram_bytes,outputs,device8_fl12_1,dxr_tier,copy_timestamps,render_pci");
    unsigned capable = 0;
    for (UINT i = 0; ; ++i) {
        ComPtr<IDXGIAdapter1> adapter;
        HRESULT hr = factory->EnumAdapters1(i, &adapter);
        if (hr == DXGI_ERROR_NOT_FOUND) break;
        if (FAILED(hr)) return 1;
        DXGI_ADAPTER_DESC1 desc{};
        if (FAILED(adapter->GetDesc1(&desc))) return 1;
        if (desc.Flags & DXGI_ADAPTER_FLAG_SOFTWARE) continue;
        UINT attached = 0;
        for (UINT j = 0; ; ++j) {
            ComPtr<IDXGIOutput> out;
            hr = adapter->EnumOutputs(j, &out);
            if (hr == DXGI_ERROR_NOT_FOUND) break;
            if (FAILED(hr)) return 1;
            DXGI_OUTPUT_DESC od{};
            if (FAILED(out->GetDesc(&od))) return 1;
            if (od.AttachedToDesktop) ++attached;
        }
        // Match rt64_device.h and rt64_device.cpp at the locked renderer revision.
        ComPtr<ID3D12Device8> device;
        const bool ok = SUCCEEDED(D3D12CreateDevice(adapter.Get(), D3D_FEATURE_LEVEL_12_1,
                                                    IID_PPV_ARGS(&device)));
        D3D12_FEATURE_DATA_D3D12_OPTIONS5 ray{};
        D3D12_FEATURE_DATA_D3D12_OPTIONS3 copy{};
        const char* tier = "unknown";
        const char* timestamps = "unknown";
        if (ok && SUCCEEDED(device->CheckFeatureSupport(D3D12_FEATURE_D3D12_OPTIONS5, &ray, sizeof ray))) {
            if (ray.RaytracingTier < D3D12_RAYTRACING_TIER_1_0) tier = "none";
            else {
                ++capable;
                tier = ray.RaytracingTier == D3D12_RAYTRACING_TIER_1_0 ? "1.0" :
                       ray.RaytracingTier == D3D12_RAYTRACING_TIER_1_1 ? "1.1" :
                       static_cast<unsigned>(ray.RaytracingTier) == 12 ? "1.2" : "other";
            }
        }
        if (ok && SUCCEEDED(device->CheckFeatureSupport(D3D12_FEATURE_D3D12_OPTIONS3, &copy, sizeof copy)))
            timestamps = copy.CopyQueueTimestampQueriesSupported ? "yes" : "no";
        std::printf("%08lX-%08lX,%s,%llu,%u,%s,%s,%s,%s\n",
            static_cast<DWORD>(desc.AdapterLuid.HighPart), desc.AdapterLuid.LowPart,
            csv_text(desc.Description).c_str(),
            static_cast<unsigned long long>(desc.DedicatedVideoMemory), attached,
            ok ? "yes" : "no", tier, timestamps, render_address(desc.AdapterLuid).c_str());
    }
    std::fprintf(stderr, "Device8 / FL12_1 / DXR 1.0+ hardware adapters: %u\n", capable);
    return capable >= 2 ? 0 : 2;
}
