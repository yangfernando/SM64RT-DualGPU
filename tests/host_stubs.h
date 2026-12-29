#pragma once
// Declarations for Linux -fsyntax-only checks of Sample and its real public
// RT64 API. No implementations. Never put this in a Windows build.
#include <cstddef>
#include <cstdint>
#include <cstring>
#define CALLBACK
#define TEXT(s) s
#define _countof(a) (sizeof(a)/sizeof((a)[0]))
using HWND=void*;
using HMODULE=void*;
using HBRUSH=void*;
using UINT=unsigned;
using DWORD=unsigned long;
using LRESULT=long;
using LPARAM=long;
using WPARAM=unsigned long;
struct LUID { DWORD LowPart; long HighPart; };
struct POINT { long x,y; };
struct RECT { long left,top,right,bottom; };
struct WNDCLASS {
    LRESULT (*lpfnWndProc)(HWND,UINT,WPARAM,LPARAM);
    HMODULE hInstance;
    HBRUSH hbrBackground;
    const char* lpszClassName;
};
struct MSG { UINT message; WPARAM wParam; };
enum { WM_PAINT=1, WM_CLOSE, WM_RBUTTONDOWN, WM_KEYDOWN, VK_F1, WM_QUIT, PM_REMOVE,
    WS_POPUP, WS_OVERLAPPEDWINDOW, WS_VISIBLE, COLOR_BACKGROUND, SM_CXSCREEN, SM_CYSCREEN,
    MB_OK, MB_ICONINFORMATION, MB_ICONERROR, FORMAT_MESSAGE_FROM_SYSTEM,
    FORMAT_MESSAGE_IGNORE_INSERTS, LANG_NEUTRAL, SUBLANG_DEFAULT };
int _stricmp(const char*, const char*);
DWORD GetEnvironmentVariableA(const char*,char*,DWORD);
int SetEnvironmentVariableA(const char*,const char*);
HMODULE LoadLibrary(const char*);
void* GetProcAddress(HMODULE,const char*);
int FreeLibrary(HMODULE);
void FormatMessageA(...);
DWORD GetLastError();
int MAKELANGID(int,int);
void MessageBox(...);
void PostQuitMessage(int);
void ValidateRect(HWND,void*);
void GetCursorPos(POINT*);
void ScreenToClient(HWND,POINT*);
LRESULT DefWindowProc(HWND,UINT,WPARAM,LPARAM);
void SetProcessDPIAware();
HMODULE GetModuleHandle(const char*);
int RegisterClass(WNDCLASS*);
int GetSystemMetrics(int);
int AdjustWindowRectEx(RECT*,DWORD,int,DWORD);
HWND CreateWindow(...);
HWND CreateWindowA(...);
void DestroyWindow(HWND);
int PeekMessage(MSG*,HWND,UINT,UINT,UINT);
void TranslateMessage(MSG*);
void DispatchMessage(MSG*);
