---
name: win32-rust-systems
description: >-
  Production Windows 11 systems programming patterns in Rust (`windows = "0.58"`)
  for SkyFall: Per-Monitor V2 DPI, Optimus-safe DXGI Desktop Duplication with GDI
  fallback, WDA_EXCLUDEFROMCAPTURE layered overlays, WH_MOUSE_LL/WH_KEYBOARD_LL
  hardware takeover hooks, and COM-safe IUIAutomation.
---

# Win32 Rust Systems Patterns (`windows = "0.58"`)

## 1. Per-Monitor V2 DPI Awareness
Call `SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)` once at daemon startup (`skyfall-input` / `skyfall-daemon`). Ignore `ERROR_ACCESS_ALREADY_EXISTS` if already set by a parent manifest, and surface other errors cleanly.

## 2. Virtual Desktop Coordinate Normalization
Windows multi-monitor setups can place secondary displays at **negative** X/Y coordinates:
- `vx = GetSystemMetrics(SM_XVIRTUALSCREEN)`
- `vy = GetSystemMetrics(SM_YVIRTUALSCREEN)`
- `vw = GetSystemMetrics(SM_CXVIRTUALSCREEN)`
- `vh = GetSystemMetrics(SM_CYVIRTUALSCREEN)`
Map normalized `[0.0, 1000.0]` coordinates to Win32 `SendInput` `MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK` space `[0, 65535]` using `(norm / 1000.0 * 65535.0).round() as i32` clamped to `[0, 65535]`.

## 3. Optimus-Safe DXGI Desktop Duplication + GDI Fallback
Laptops with Intel UHD + NVIDIA RTX 4050 split outputs across adapters:
- Enumerate all `IDXGIAdapter1` via `CreateDXGIFactory1` and all `IDXGIOutput` via `EnumOutputs`.
- Query `IDXGIOutput1::DuplicateOutput(&d3d_device)` on the adapter owning the primary/target output (`AttachedToDesktop != 0`).
- Reuse a single `D3D11_USAGE_STAGING` (`D3D11_CPU_ACCESS_READ`) `ID3D11Texture2D` across frames; only reallocate on resolution change.
- If `DuplicateOutput` returns `E_ACCESSDENIED`, `DXGI_ERROR_UNSUPPORTED`, or `DXGI_ERROR_ACCESS_LOST` (e.g., UAC/secure desktop or session lock), fall back cleanly to an RAII-guarded GDI `BitBlt` capture (`GetDC(None)` -> `CreateCompatibleDC` -> `CreateCompatibleBitmap` -> `GetDIBits`).

## 4. Capture-Invisible Transparent Overlay (`WDA_EXCLUDEFROMCAPTURE`)
- Create the overlay window on a dedicated Win32 GUI thread running `GetMessageW` / `DispatchMessageW`.
- Extended styles: `WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE`.
- Color-key transparency: `SetLayeredWindowAttributes(hwnd, COLORREF(0x00000000), 235, LWA_COLORKEY | LWA_ALPHA)`.
- Call `SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)` and verify with `GetWindowDisplayAffinity` so annotations never feed back into screen capture.
- Wrap every `HDC`, `HBITMAP`, `HPEN`, `HBRUSH`, and `HFONT` in RAII `Drop` guards—never leak GDI handles across repaints.

## 5. Low-Level Input Hooks (`WH_MOUSE_LL` / `WH_KEYBOARD_LL`)
- Run hooks on a dedicated Win32 message-pump thread; shut down cleanly via `PostThreadMessageW(tid, WM_QUIT, ...)` + `UnhookWindowsHookEx`.
- Check `(ms.flags & LLMHF_INJECTED) == 0` and `(kb.flags & LLKHF_INJECTED) == 0` so synthetic `SendInput` actions NEVER falsely trip human takeover or double-`Escape` kill.
- Hook callbacks MUST return via `CallNextHookEx` in microseconds—use lock-free `AtomicBool` / `AtomicI64` / `try_send` channels only, never blocking I/O or mutex locks inside the hook proc.

## 6. COM Safety for `IUIAutomation`
- Initialize COM per worker thread (`CoInitializeEx(None, COINIT_MULTITHREADED)`) wrapped in an RAII `ComGuard` (`CoUninitialize` only if `S_OK` or `S_FALSE`).
- Bound tree traversal depth and max node count (e.g., 250 nodes) to guarantee `< 5 ms` extraction even on deep Electron/Chrome accessibility trees.
