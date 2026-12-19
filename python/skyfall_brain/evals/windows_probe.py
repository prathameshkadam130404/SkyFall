"""Read-only look at the desktop's top-level windows for task checks: title, process, whether it
is minimized, and where it sits on its monitor. It sends no input and changes nothing."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

_ENUM_PROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_MONITOR_DEFAULTTONEAREST = 2
_GWL_EXSTYLE = -20
_WS_EX_TOOLWINDOW = 0x00000080


_user32.MonitorFromWindow.restype = wintypes.HMONITOR
_user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
_user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.c_void_p]
_user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
_kernel32.OpenProcess.restype = wintypes.HANDLE
_kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel32.QueryFullProcessImageNameW.argtypes = [
    wintypes.HANDLE,
    wintypes.DWORD,
    wintypes.LPWSTR,
    ctypes.POINTER(wintypes.DWORD),
]


class _MonitorInfo(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


@dataclass(frozen=True, slots=True)
class Rect:
    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self) -> int:
        return self.right - self.left

    @property
    def height(self) -> int:
        return self.bottom - self.top


@dataclass(frozen=True, slots=True)
class TopWindow:
    hwnd: int
    title: str
    process: str
    minimized: bool
    rect: Rect
    work_area: Rect
    """The usable area of the monitor the window is on (screen minus taskbar)."""


def _rect(r: wintypes.RECT) -> Rect:
    return Rect(int(r.left), int(r.top), int(r.right), int(r.bottom))


def _process_name(hwnd: int) -> str:
    pid = wintypes.DWORD(0)
    _user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
    handle = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
    if not handle:
        return ""
    try:
        size = wintypes.DWORD(1024)
        buf = ctypes.create_unicode_buffer(size.value)
        if not _kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return ""
        return Path(buf.value).name
    finally:
        _kernel32.CloseHandle(handle)


def _describe(hwnd: int) -> TopWindow | None:
    h = wintypes.HWND(hwnd)
    if not _user32.IsWindowVisible(h):
        return None
    if _user32.GetWindowLongW(h, _GWL_EXSTYLE) & _WS_EX_TOOLWINDOW:
        return None
    length = int(_user32.GetWindowTextLengthW(h))
    if length <= 0:
        return None
    buf = ctypes.create_unicode_buffer(length + 1)
    _user32.GetWindowTextW(h, buf, length + 1)
    rect = wintypes.RECT()
    _user32.GetWindowRect(h, ctypes.byref(rect))
    info = _MonitorInfo()
    info.cbSize = ctypes.sizeof(_MonitorInfo)
    monitor = _user32.MonitorFromWindow(h, _MONITOR_DEFAULTTONEAREST)
    found = bool(monitor) and bool(_user32.GetMonitorInfoW(monitor, ctypes.byref(info)))
    work = _rect(info.rcWork) if found else _rect(rect)
    return TopWindow(
        hwnd=hwnd,
        title=buf.value,
        process=_process_name(hwnd),
        minimized=bool(_user32.IsIconic(h)),
        rect=_rect(rect),
        work_area=work,
    )


def top_windows() -> list[TopWindow]:
    """Visible, titled top-level app windows, front to back."""
    handles: list[int] = []

    def collect(hwnd: wintypes.HWND, _lparam: wintypes.LPARAM) -> bool:
        handles.append(int(hwnd or 0))
        return True

    _user32.EnumWindows(_ENUM_PROC(collect), 0)
    out: list[TopWindow] = []
    for hwnd in handles:
        described = _describe(hwnd)
        if described is not None:
            out.append(described)
    return out


def snapped_left(win: TopWindow, tolerance: int = 24) -> bool:
    """The window fills the left half of its monitor's work area."""
    area = win.work_area
    half = area.width / 2
    return (
        not win.minimized
        and abs(win.rect.left - area.left) <= tolerance
        and abs(win.rect.width - half) <= tolerance * 2
        and win.rect.height >= area.height - tolerance * 2
    )
