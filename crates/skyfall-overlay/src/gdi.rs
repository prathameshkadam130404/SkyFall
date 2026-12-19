//! RAII guards for every Win32 GDI / window handle used by `skyfall-overlay`.
//!
//! All guards are created and dropped on the overlay GUI thread that owns the
//! underlying handles; none of them are `Send`.

use std::ptr;

use windows::core::{w, PCWSTR};
use windows::Win32::Foundation::{HWND, RECT};
use windows::Win32::Graphics::Gdi::{
    BeginPaint, CreateCompatibleDC, CreateDIBSection, CreateFontW, DeleteDC, DeleteObject,
    EndPaint, ReleaseDC, SelectObject, ANTIALIASED_QUALITY, BITMAPINFO, BITMAPINFOHEADER, BI_RGB,
    CLEARTYPE_QUALITY, CLIP_DEFAULT_PRECIS, DEFAULT_CHARSET, DEFAULT_PITCH, DIB_RGB_COLORS,
    FONT_WEIGHT, HDC, HGDIOBJ, OUT_DEFAULT_PRECIS, PAINTSTRUCT,
};
use windows::Win32::UI::WindowsAndMessaging::{DestroyWindow, IsWindow};

/// `BeginPaint` / `EndPaint` pair.
pub(crate) struct PaintGuard {
    hwnd: HWND,
    ps: PAINTSTRUCT,
    hdc: HDC,
}

impl PaintGuard {
    /// Begin painting `hwnd`; returns `None` when no DC could be obtained.
    pub(crate) fn begin(hwnd: HWND) -> Option<Self> {
        let mut ps = PAINTSTRUCT::default();
        // SAFETY: Called from the window procedure of `hwnd` on its owning GUI thread while
        // handling `WM_PAINT`; `ps` is a valid out-pointer for the duration of the call.
        let hdc = unsafe { BeginPaint(hwnd, &mut ps) };
        let guard = Self { hwnd, ps, hdc };
        if hdc.is_invalid() {
            // Dropping still calls `EndPaint`, which is harmless and validates the region.
            drop(guard);
            None
        } else {
            Some(guard)
        }
    }

    pub(crate) const fn hdc(&self) -> HDC {
        self.hdc
    }
}

impl Drop for PaintGuard {
    fn drop(&mut self) {
        // SAFETY: Paired with the `BeginPaint` in `begin` on the same thread and window; the
        // stored `PAINTSTRUCT` is the one `BeginPaint` filled in.
        unsafe {
            let _ = EndPaint(self.hwnd, &self.ps);
        }
    }
}

/// DC obtained with `GetDC(hwnd)` (or `GetDC(None)` for the screen), released on drop.
pub(crate) struct WindowDcGuard {
    hwnd: Option<HWND>,
    hdc: HDC,
}

impl WindowDcGuard {
    /// Wrap a DC returned by `GetDC(hwnd)` (`hwnd = None` for the whole screen).
    pub(crate) const fn new(hwnd: Option<HWND>, hdc: HDC) -> Self {
        Self { hwnd, hdc }
    }

    pub(crate) const fn hdc(&self) -> HDC {
        self.hdc
    }

    pub(crate) fn is_valid(&self) -> bool {
        !self.hdc.is_invalid()
    }
}

impl Drop for WindowDcGuard {
    fn drop(&mut self) {
        if !self.hdc.is_invalid() {
            // SAFETY: Paired with the `GetDC` call that produced `self.hdc` for the same window
            // (or the screen); released exactly once on the owning thread.
            unsafe {
                let _ = ReleaseDC(self.hwnd.unwrap_or_default(), self.hdc);
            }
        }
    }
}

/// Owned GDI object (font, brush, pen, bitmap) deleted with `DeleteObject` on drop.
///
/// The object must be deselected from every DC before the guard drops; callers use
/// [`SelectRestore`] guards declared *after* the object guard so they drop first.
pub(crate) struct GdiObjGuard(pub(crate) HGDIOBJ);

impl GdiObjGuard {
    pub(crate) fn is_valid(&self) -> bool {
        !self.0.is_invalid()
    }
}

impl Drop for GdiObjGuard {
    fn drop(&mut self) {
        if !self.0.is_invalid() {
            // SAFETY: The guard exclusively owns this GDI object and it is no longer selected
            // into any DC (see type docs), so deleting it once here is valid.
            unsafe {
                let _ = DeleteObject(self.0);
            }
        }
    }
}

/// Memory DC from `CreateCompatibleDC`, deleted on drop.
pub(crate) struct MemDcGuard(pub(crate) HDC);

impl Drop for MemDcGuard {
    fn drop(&mut self) {
        if !self.0.is_invalid() {
            // SAFETY: Owns a DC created by `CreateCompatibleDC`; all objects selected into it
            // are restored by `SelectRestore` guards that drop before this one.
            unsafe {
                let _ = DeleteDC(self.0);
            }
        }
    }
}

/// Selects a GDI object into a DC and restores the previous selection on drop.
pub(crate) struct SelectRestore {
    hdc: HDC,
    prev: HGDIOBJ,
}

impl SelectRestore {
    /// Select `obj` into `hdc`, remembering the previously selected object.
    pub(crate) fn select(hdc: HDC, obj: HGDIOBJ) -> Self {
        // SAFETY: `hdc` is a live DC owned by the caller on this thread and `obj` is a live
        // GDI object (owned by a guard that outlives this `SelectRestore`).
        let prev = unsafe { SelectObject(hdc, obj) };
        Self { hdc, prev }
    }
}

impl Drop for SelectRestore {
    fn drop(&mut self) {
        if !self.hdc.is_invalid() && !self.prev.is_invalid() {
            // SAFETY: Restores the object that was selected before `select`, so the owned
            // object can be safely deleted by its own guard afterwards.
            unsafe {
                let _ = SelectObject(self.hdc, self.prev);
            }
        }
    }
}

/// Top-level window destroyed on drop (if it still exists) on its owning GUI thread.
pub(crate) struct OwnedHwnd(pub(crate) HWND);

impl Drop for OwnedHwnd {
    fn drop(&mut self) {
        // SAFETY: Created by `CreateWindowExW` on this same GUI thread; `IsWindow` guards against
        // a window that was already destroyed through `WM_CLOSE`.
        unsafe {
            if !self.0.is_invalid() && IsWindow(self.0).as_bool() {
                let _ = DestroyWindow(self.0);
            }
        }
    }
}

/// Create a cached `Segoe UI` font of `height_px` and `weight`.
pub(crate) fn make_font(height_px: i32, weight: FONT_WEIGHT, cleartype: bool) -> GdiObjGuard {
    let face: PCWSTR = w!("Segoe UI");
    let quality = if cleartype {
        CLEARTYPE_QUALITY
    } else {
        ANTIALIASED_QUALITY
    };
    // SAFETY: `CreateFontW` only reads its arguments; the static face-name literal outlives the
    // call and the returned handle is immediately owned by `GdiObjGuard`.
    let font = unsafe {
        CreateFontW(
            -height_px.max(1),
            0,
            0,
            0,
            i32::try_from(weight.0).unwrap_or(400),
            0,
            0,
            0,
            u32::from(DEFAULT_CHARSET.0),
            u32::from(OUT_DEFAULT_PRECIS.0),
            u32::from(CLIP_DEFAULT_PRECIS.0),
            u32::from(quality.0),
            u32::from(DEFAULT_PITCH.0),
            face,
        )
    };
    GdiObjGuard(HGDIOBJ(font.0))
}

/// Top-down 32bpp premultiplied DIB bound to its own memory DC.
pub(crate) struct DibSurface {
    pub(crate) hdc: HDC,
    hbmp: HGDIOBJ,
    prev_bmp: HGDIOBJ,
    bits: *mut u32,
    pub(crate) width: i32,
    pub(crate) height: i32,
}

impl DibSurface {
    pub(crate) fn new(screen_dc: HDC, width: i32, height: i32) -> Option<Self> {
        if width <= 0 || height <= 0 {
            return None;
        }
        let bmi = BITMAPINFO {
            bmiHeader: BITMAPINFOHEADER {
                biSize: u32::try_from(std::mem::size_of::<BITMAPINFOHEADER>()).unwrap_or(40),
                biWidth: width,
                biHeight: -height,
                biPlanes: 1,
                biBitCount: 32,
                biCompression: BI_RGB.0,
                ..Default::default()
            },
            ..Default::default()
        };
        let mut bits_raw: *mut core::ffi::c_void = ptr::null_mut();
        // SAFETY: Allocates a top-down 32bpp DIB section and binds it to a fresh memory DC; every
        // failure path releases what was already created, and on success the handles are owned by
        // the returned `DibSurface` (released in `Drop`).
        unsafe {
            let hdc = CreateCompatibleDC(screen_dc);
            if hdc.is_invalid() {
                return None;
            }
            let Ok(dib_bmp) = CreateDIBSection(hdc, &bmi, DIB_RGB_COLORS, &mut bits_raw, None, 0)
            else {
                let _ = DeleteDC(hdc);
                return None;
            };
            if dib_bmp.is_invalid() || bits_raw.is_null() {
                if !dib_bmp.is_invalid() {
                    let _ = DeleteObject(HGDIOBJ(dib_bmp.0));
                }
                let _ = DeleteDC(hdc);
                return None;
            }
            let prev_bmp = SelectObject(hdc, HGDIOBJ(dib_bmp.0));
            Some(Self {
                hdc,
                hbmp: HGDIOBJ(dib_bmp.0),
                prev_bmp,
                bits: bits_raw.cast::<u32>(),
                width,
                height,
            })
        }
    }

    pub(crate) fn pixels_mut(&mut self) -> &mut [u32] {
        let len = usize::try_from(self.width.max(0))
            .unwrap_or(0)
            .saturating_mul(usize::try_from(self.height.max(0)).unwrap_or(0));
        // SAFETY: `CreateDIBSection` allocated `width * height` 32-bit pixels at `bits`, valid
        // until `DeleteObject` in `Drop`; `&mut self` guarantees exclusive access.
        unsafe { std::slice::from_raw_parts_mut(self.bits, len) }
    }
}

impl Drop for DibSurface {
    fn drop(&mut self) {
        // SAFETY: Deselects the DIB before deleting it, then deletes the DC, in exact reverse
        // order of creation; all handles are exclusively owned by this surface.
        unsafe {
            if !self.hdc.is_invalid() && !self.prev_bmp.is_invalid() {
                let _ = SelectObject(self.hdc, self.prev_bmp);
            }
            if !self.hbmp.is_invalid() {
                let _ = DeleteObject(self.hbmp);
            }
            if !self.hdc.is_invalid() {
                let _ = DeleteDC(self.hdc);
            }
        }
    }
}

/// Convert a [`crate::panel_layout::PxRect`] into a Win32 `RECT`.
pub(crate) const fn to_rect(r: crate::panel_layout::PxRect) -> RECT {
    RECT {
        left: r.left,
        top: r.top,
        right: r.right,
        bottom: r.bottom,
    }
}
