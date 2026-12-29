// Smoke test for the untouched Sample. Only interact with the spawned PID.
// Capture its own window, never the desktop or a foreground window by position.
#include <windows.h>
#include <d3d11.h>
#include <windows.graphics.capture.interop.h>
#include <windows.graphics.directx.direct3d11.interop.h>
#include <winrt/Windows.Foundation.h>
#include <winrt/Windows.Graphics.Capture.h>
#include <winrt/Windows.Graphics.DirectX.Direct3D11.h>
#include <winrt/Windows.Graphics.Imaging.h>
#include <winrt/Windows.Storage.h>
#include <winrt/Windows.Storage.Streams.h>
#include <cstdio>
#include <stdexcept>
#include <string>

#pragma comment(lib, "windowsapp.lib")
#pragma comment(lib, "d3d11.lib")
#pragma comment(lib, "user32.lib")

namespace cap = winrt::Windows::Graphics::Capture;
namespace dx = winrt::Windows::Graphics::DirectX;
namespace img = winrt::Windows::Graphics::Imaging;
namespace storage = winrt::Windows::Storage;

struct WindowsForPid {
    DWORD pid;
    HWND prompt = nullptr;
    HWND sample = nullptr;
    bool error = false;
};

static BOOL CALLBACK findWindow(HWND window, LPARAM arg) {
    auto &state = *reinterpret_cast<WindowsForPid *>(arg);
    DWORD pid = 0;
    GetWindowThreadProcessId(window, &pid);
    if (pid != state.pid) return TRUE;
    wchar_t kind[64]{}, title[128]{};
    GetClassNameW(window, kind, 64);
    GetWindowTextW(window, title, 128);
    if (wcscmp(kind, L"#32770") == 0) {
        if (wcscmp(title, L"RT64 Sample") == 0) state.prompt = window;
        else state.error = true;
    }
    if (wcscmp(kind, L"RT64Sample") == 0 && wcscmp(title, L"RT64 Sample") == 0)
        state.sample = window;
    return TRUE;
}

static HWND waitForSample(DWORD pid) {
    const auto deadline = GetTickCount64() + 12000;
    bool confirmed = false;
    while (GetTickCount64() < deadline) {
        WindowsForPid windows{pid};
        EnumWindows(findWindow, reinterpret_cast<LPARAM>(&windows));
        if (windows.error) throw std::runtime_error("Sample displayed an error dialog");
        if (windows.prompt && !confirmed) {
            HWND ok = GetDlgItem(windows.prompt, IDOK);
            std::fprintf(stderr,"Sample startup prompt visible=%d ok=%p enabled=%d\n",
                         IsWindowVisible(windows.prompt), static_cast<void*>(ok),IsWindowEnabled(ok));
            // The upstream MB_OK prompt has no cancel action. Closing that
            // dialog returns into main(), which creates the render window.
            DWORD_PTR result = 0;
            if (!SendMessageTimeoutW(windows.prompt, WM_CLOSE, 0, 0, SMTO_ABORTIFHUNG, 3000, &result))
                throw std::runtime_error("Sample startup prompt failed");
            confirmed = true;
        }
        if (confirmed && windows.sample) {
            if (!IsWindowVisible(windows.sample)) ShowWindowAsync(windows.sample,SW_SHOWNOACTIVATE);
            return windows.sample;
        }
        Sleep(100);
    }
    throw std::runtime_error(confirmed ? "Sample render window timeout" : "Sample prompt timeout");
}

static void capture(HWND hwnd, DWORD pid, wchar_t const *output) {
    if (!cap::GraphicsCaptureSession::IsSupported())
        throw std::runtime_error("Window capture unavailable");
    winrt::com_ptr<ID3D11Device> device;
    winrt::check_hresult(D3D11CreateDevice(nullptr, D3D_DRIVER_TYPE_HARDWARE, nullptr,
        D3D11_CREATE_DEVICE_BGRA_SUPPORT, nullptr, 0, D3D11_SDK_VERSION, device.put(), nullptr, nullptr));
    winrt::com_ptr<IInspectable> wrapper;
    winrt::check_hresult(CreateDirect3D11DeviceFromDXGIDevice(device.as<IDXGIDevice>().get(), wrapper.put()));
    auto interop = winrt::get_activation_factory<cap::GraphicsCaptureItem, IGraphicsCaptureItemInterop>();
    cap::GraphicsCaptureItem item{nullptr};
    winrt::check_hresult(interop->CreateForWindow(hwnd,winrt::guid_of<cap::GraphicsCaptureItem>(),
                                                winrt::put_abi(item)));
    const auto size = item.Size();
    auto pool = cap::Direct3D11CaptureFramePool::CreateFreeThreaded(wrapper.as<dx::Direct3D11::IDirect3DDevice>(),
        dx::DirectXPixelFormat::B8G8R8A8UIntNormalized, 2, size);
    auto session = pool.CreateCaptureSession(item);
    session.IsCursorCaptureEnabled(false);
    session.StartCapture();
    const auto deadline = GetTickCount64() + 35000;
    std::int64_t first = -1;
    unsigned count = 0;
    bool saved = false;
    while (GetTickCount64() < deadline) {
        Sleep(150);
        WindowsForPid windows{pid};
        EnumWindows(findWindow, reinterpret_cast<LPARAM>(&windows));
        if (windows.error || windows.sample != hwnd)
            throw std::runtime_error("Sample closed or displayed an error");
        auto frame = pool.TryGetNextFrame();
        if (!frame) continue;
        const auto timestamp = frame.SystemRelativeTime().count();
        if (frame.ContentSize().Width != size.Width || frame.ContentSize().Height != size.Height)
            throw std::runtime_error("Sample changed capture size");
        auto bitmap = img::SoftwareBitmap::CreateCopyFromSurfaceAsync(frame.Surface()).get();
        if (bitmap.BitmapPixelFormat()!=img::BitmapPixelFormat::Bgra8)
            throw std::runtime_error("Unexpected sample format");
        storage::Streams::Buffer bytes(size.Width*size.Height*4);
        bitmap.CopyToBuffer(bytes);
        auto pixels = bytes.data();
        // Exclude non-client chrome and the window border from the contrast check.
        unsigned lo = 255, hi = 0, lit = 0, total = 0;
        for (int y=size.Height/5; y<4*size.Height/5; y+=4) {
            for (int x=size.Width/5; x<4*size.Width/5; x+=4) {
                auto p = pixels + (y*size.Width+x)*4;
                unsigned l = (p[0]+2*p[1]+p[2])/4;
                if (l > hi) hi = l;
                if (l < lo) lo = l;
                if (l > 10) ++lit;
                ++total;
            }
        }
        if (!total || hi-lo<32 || lit*10<total) continue;
        if (!count) first = timestamp;
        ++count;
        if (count < 4 || timestamp-first < 10000000) continue;
        DWORD_PTR reply = 0;
        if (!SendMessageTimeoutW(hwnd, WM_NULL, 0, 0, SMTO_ABORTIFHUNG, 3000, &reply))
            throw std::runtime_error("Sample window unresponsive");
        auto folder = storage::StorageFolder::GetFolderFromPathAsync(output).get();
        auto file = folder.CreateFileAsync(L"sample.png",storage::CreationCollisionOption::FailIfExists).get();
        auto stream = file.OpenAsync(storage::FileAccessMode::ReadWrite).get();
        auto encoder = img::BitmapEncoder::CreateAsync(img::BitmapEncoder::PngEncoderId(),stream).get();
        encoder.SetSoftwareBitmap(bitmap);
        encoder.FlushAsync().get();
        stream.Close();
        RECT rect{};
        if (!GetClientRect(hwnd,&rect)) throw std::runtime_error("Missing client");
        std::printf("{\"window_width\":%d,\"window_height\":%d,\"client_width\":%ld,\"client_height\":%ld,"
                    "\"captures\":%u,\"elapsed_ms\":%.3f,\"min_luma\":%u,\"max_luma\":%u,"
                    "\"lit\":%u,\"samples\":%u}\n",size.Width,size.Height,rect.right,rect.bottom,
                    count,(timestamp-first)/10000.0,lo,hi,lit,total);
        saved = true;
        break;
    }
    session.Close();
    pool.Close();
    if (!saved) throw std::runtime_error("No sustained nonblank output from Sample");
}

int wmain(int argc, wchar_t **argv) {
    if (argc!=3) return 2;
    try {
        winrt::init_apartment();
        DWORD pid = std::stoul(argv[1]);
        if (!pid) return 2;
        HWND hwnd = waitForSample(pid);
        capture(hwnd,pid,argv[2]);
        DWORD owner = 0;
        GetWindowThreadProcessId(hwnd,&owner);
        if (owner!=pid || !PostMessageW(hwnd,WM_CLOSE,0,0))
            throw std::runtime_error("Sample close failed");
        return 0;
    } catch (winrt::hresult_error const &error) {
        std::fprintf(stderr,"Window capture: %08X %ls\n",unsigned(error.code()),error.message().c_str());
    } catch (std::exception const &error) {
        std::fprintf(stderr,"Window capture: %s\n",error.what());
    }
    return 1;
}
