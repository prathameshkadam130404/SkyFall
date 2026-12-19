"""Where each window sits on its monitor, so the model knows the layout, not just the front window.

Placement is measured against the work area of the monitor the window is on (the same area the
daemon snaps to), so it is correct on any monitor of a multi-monitor desktop, including monitors
left of or above the primary one (negative virtual-desktop coordinates).
"""

from __future__ import annotations

import ctypes
import sys
from collections.abc import Callable
from typing import Any

from skyfall_brain.proto import RectPx, WindowInfo

# Edges within this many pixels (or 2% of the work area) count as touching.
_EDGE_PX = 24


def monitor_work_area(bounds: RectPx) -> RectPx | None:
    """Work area (screen minus taskbar) of the monitor nearest to `bounds`; None off Windows."""
    if sys.platform != "win32":
        return None

    class _Rect(ctypes.Structure):
        _fields_ = [
            ("left", ctypes.c_long),
            ("top", ctypes.c_long),
            ("right", ctypes.c_long),
            ("bottom", ctypes.c_long),
        ]

    class _MonitorInfo(ctypes.Structure):
        _fields_ = [
            ("cbSize", ctypes.c_ulong),
            ("rcMonitor", _Rect),
            ("rcWork", _Rect),
            ("dwFlags", ctypes.c_ulong),
        ]

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.MonitorFromRect.restype = ctypes.c_void_p
    user32.MonitorFromRect.argtypes = [ctypes.POINTER(_Rect), ctypes.c_ulong]
    user32.GetMonitorInfoW.restype = ctypes.c_int
    user32.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_MonitorInfo)]
    rect = _Rect(bounds.x, bounds.y, bounds.x + bounds.width, bounds.y + bounds.height)
    monitor_nearest = 2  # MONITOR_DEFAULTTONEAREST
    handle = user32.MonitorFromRect(ctypes.byref(rect), monitor_nearest)
    if not handle:
        return None
    info = _MonitorInfo()
    info.cbSize = ctypes.sizeof(_MonitorInfo)
    if not user32.GetMonitorInfoW(handle, ctypes.byref(info)):
        return None
    work = info.rcWork
    return RectPx(x=work.left, y=work.top, width=work.right - work.left, height=work.bottom - work.top)


def placement(bounds: RectPx, work: RectPx | None, *, minimized: bool, maximized: bool) -> str:
    """Name a window's position: maximized, left half, right half, a quarter, full or floating."""
    if minimized:
        return "minimized"
    if maximized:
        return "maximized"
    if work is None or work.width <= 0 or work.height <= 0:
        return "floating"
    tol_x = max(_EDGE_PX, work.width // 50)
    tol_y = max(_EDGE_PX, work.height // 50)
    left = abs(bounds.x - work.x) <= tol_x
    right = abs((bounds.x + bounds.width) - (work.x + work.width)) <= tol_x
    top = abs(bounds.y - work.y) <= tol_y
    bottom = abs((bounds.y + bounds.height) - (work.y + work.height)) <= tol_y
    half_w = abs(bounds.width - work.width / 2) <= tol_x
    half_h = abs(bounds.height - work.height / 2) <= tol_y
    if left and right and top and bottom:
        return "full screen"
    if half_w and top and bottom:
        if left:
            return "left half"
        if right:
            return "right half"
    if half_w and half_h:
        vertical = "top" if top else ("bottom" if bottom else "")
        horizontal = "left" if left else ("right" if right else "")
        if vertical and horizontal:
            return f"{vertical}-{horizontal} quarter"
    return "floating"


def window_placement(
    win: WindowInfo, work_area: Callable[[RectPx], RectPx | None] = monitor_work_area
) -> str:
    """`placement` for one window, measured on its own monitor."""
    work = None if win.is_minimized or win.is_maximized else work_area(win.bounds)
    return placement(win.bounds, work, minimized=win.is_minimized, maximized=win.is_maximized)


def describe_layout(
    windows: list[WindowInfo],
    reference: Callable[[WindowInfo], str],
    *,
    limit: int = 10,
    work_area: Callable[[RectPx], RectPx | None] = monitor_work_area,
) -> list[dict[str, Any]]:
    """Main windows front to back with id, app, title and placement (owned/overlay windows skipped)."""
    main = [w for w in windows if not w.is_overlay and not w.owner_hwnd and w.title.strip()]
    main.sort(key=lambda w: (w.is_minimized, w.z_order))
    return [
        {
            "window_id": reference(w),
            "app": w.process_name,
            "title": w.title[:80],
            "where": window_placement(w, work_area),
            **({"front": True} if w.is_foreground else {}),
        }
        for w in main[:limit]
    ]
