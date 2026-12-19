//! Top-centre status capsule: orb + label + round Stop button.
//!
//! A small per-pixel-alpha layered window (Direct2D / `DirectWrite` into a premultiplied DIB,
//! presented with `UpdateLayeredWindow`) fixed 10 DIPs below the top of the primary monitor's
//! work area. Unlike notes it is interactive but never activates: `WS_EX_NOACTIVATE`,
//! `WS_EX_TOOLWINDOW`, `MA_NOACTIVATE`.
//!
//! * Clicking **Stop** emits `SafetyInterrupt::PanelStop`.
//! * Clicking the orb or label toggles the typed-input panel (which opens directly below).
//! * Only physical input counts: injected mouse messages are ignored, and while `SkyFall` is
//!   actuating (`OverlayShared::busy`) the window is click-through (`WS_EX_TRANSPARENT`) and
//!   drops every event.
//!
//! Theme: chosen once per `WM_SETTINGCHANGE` from the system app theme
//! (`AppsUseLightTheme`), not from the pixels under the capsule.

use std::cell::{Cell, RefCell};
use std::rc::Rc;
use std::sync::atomic::Ordering;
use std::sync::Arc;
use std::time::Instant;

use skyfall_proto::{RectPx, SafetyInterrupt, StatusPhase};
use windows::core::{w, PCWSTR};
use windows::Win32::Foundation::{HINSTANCE, HWND, LPARAM, LRESULT, POINT, WPARAM};
use windows::Win32::Graphics::Gdi::{
    GetDC, GetMonitorInfoW, MonitorFromPoint, MONITORINFO, MONITOR_DEFAULTTOPRIMARY,
};
use windows::Win32::System::Registry::{RegGetValueW, HKEY_CURRENT_USER, RRF_RT_REG_DWORD};
use windows::Win32::UI::HiDpi::{GetDpiForMonitor, MDT_EFFECTIVE_DPI};
use windows::Win32::UI::Input::KeyboardAndMouse::{
    ReleaseCapture, SetCapture, TrackMouseEvent, TME_LEAVE, TRACKMOUSEEVENT,
};
use windows::Win32::UI::WindowsAndMessaging::{
    CreateWindowExW, DefWindowProcW, GetWindowLongPtrW, KillTimer, LoadCursorW, PostMessageW,
    RegisterClassW, SetCursor, SetTimer, SetWindowDisplayAffinity, SetWindowLongPtrW, ShowWindow,
    GWLP_USERDATA, GWL_EXSTYLE, HTCLIENT, IDC_ARROW, IDC_HAND, MA_NOACTIVATE, MA_NOACTIVATEANDEAT,
    SW_HIDE, SW_SHOWNOACTIVATE, WDA_EXCLUDEFROMCAPTURE, WM_APP, WM_CLOSE, WM_DISPLAYCHANGE,
    WM_ERASEBKGND, WM_LBUTTONDOWN, WM_LBUTTONUP, WM_MOUSEACTIVATE, WM_MOUSEMOVE, WM_NCCREATE,
    WM_NCDESTROY, WM_NCHITTEST, WM_PAINT, WM_SETCURSOR, WM_SETTINGCHANGE, WM_TIMER, WNDCLASSW,
    WS_EX_LAYERED, WS_EX_NOACTIVATE, WS_EX_TOOLWINDOW, WS_EX_TOPMOST, WS_EX_TRANSPARENT, WS_POPUP,
};

use crate::anim::{CapsuleAnim, OrbFrame};
use crate::capsule_layout::{
    capsule_width, effective_label, ellipsize, geometry, hit_test, top_center_origin, CapsuleGeom,
    Hit, Theme, LABEL_FONT_DIP, MAX_LABEL_DIP,
};
use crate::gdi::{DibSurface, OwnedHwnd, PaintGuard, WindowDcGuard};
use crate::gfx::{Gfx, WEIGHT_SEMIBOLD};
use crate::note_layout::FRect;
use crate::panel::WM_APP_PANEL_TOGGLE;
use crate::{
    occupied, present_layered, provenance, store_create_param, window_ctx, OverlayError,
    OverlayShared,
};

/// Posted when a `SetStatusCapsule` request is waiting in the shared state.
pub(crate) const WM_APP_CAPSULE: u32 = WM_APP + 11;
/// Sent (synchronously) when the busy flag changed so the click-through style is in place
/// before any synthetic input is dispatched.
pub(crate) const WM_APP_BUSY: u32 = WM_APP + 13;

const CAPSULE_CLASS: PCWSTR = w!("SkyFallCapsuleWindowClass");
/// `WM_MOUSELEAVE` (not exported by the `windows` crate's `WindowsAndMessaging`).
const WM_MOUSELEAVE: u32 = 0x02A3;
const TIMER_FRAME: usize = 1;

struct CapsuleState {
    anim: CapsuleAnim,
    label: String,
    theme: Theme,
    scale: f32,
    work: FRect,
    hover: Hit,
    pressed: Hit,
    visible: bool,
    /// Current frame-timer period in ms (`0` = no timer).
    timer_ms: u32,
    tracking: bool,
    geom: CapsuleGeom,
}

/// Per-window context of the capsule, owned by the GUI thread's stack frame.
pub(crate) struct CapsuleCtx {
    shared: Arc<OverlayShared>,
    gfx: Rc<Gfx>,
    epoch: Instant,
    st: RefCell<CapsuleState>,
    hwnd: Cell<HWND>,
}

/// Read `AppsUseLightTheme` (defaults to light when unavailable).
fn system_uses_light_theme() -> bool {
    let mut data = 1u32;
    let mut size = 4u32;
    // SAFETY: `data`/`size` are valid out-pointers describing a 4-byte DWORD buffer; the key
    // and value names are static NUL-terminated strings; `HKEY_CURRENT_USER` is a predefined key.
    let status = unsafe {
        RegGetValueW(
            HKEY_CURRENT_USER,
            w!("Software\\Microsoft\\Windows\\CurrentVersion\\Themes\\Personalize"),
            w!("AppsUseLightTheme"),
            RRF_RT_REG_DWORD,
            None,
            Some((&raw mut data).cast()),
            Some(&raw mut size),
        )
    };
    status.is_err() || data != 0
}

/// Work area and effective DPI scale of the primary monitor.
fn primary_metrics() -> (FRect, f32) {
    let mut mi = MONITORINFO {
        cbSize: u32::try_from(std::mem::size_of::<MONITORINFO>()).unwrap_or(40),
        ..Default::default()
    };
    let (mut dx, mut dy) = (96u32, 96u32);
    // SAFETY: Plain-value monitor lookup; `mi` is a correctly sized out-struct and the DPI
    // out-pointers are valid stack values.
    let ok = unsafe {
        let monitor = MonitorFromPoint(POINT { x: 0, y: 0 }, MONITOR_DEFAULTTOPRIMARY);
        let _ = GetDpiForMonitor(monitor, MDT_EFFECTIVE_DPI, &mut dx, &mut dy);
        GetMonitorInfoW(monitor, &mut mi).as_bool()
    };
    let work = if ok {
        FRect::new(
            mi.rcWork.left as f32,
            mi.rcWork.top as f32,
            mi.rcWork.right as f32,
            mi.rcWork.bottom as f32,
        )
    } else {
        FRect::new(0.0, 0.0, 1920.0, 1040.0)
    };
    (work, dx.max(48) as f32 / 96.0)
}

fn signed_word(v: isize) -> i32 {
    i32::from(i16::from_ne_bytes(((v as u32) as u16).to_ne_bytes()))
}

fn rgb_u32(c: (f32, f32, f32)) -> u32 {
    let q = |v: f32| (v * 255.0).round().clamp(0.0, 255.0) as u32;
    (q(c.0) << 16) | (q(c.1) << 8) | q(c.2)
}

/// Add or remove `WS_EX_TRANSPARENT` on `hwnd` (click-through while `SkyFall` actuates).
pub(crate) fn set_click_through(hwnd: HWND, click_through: bool) {
    // SAFETY: Cross-thread `Get/SetWindowLongPtrW(GWL_EXSTYLE)` on a live window of this
    // process is permitted; the extended style is a plain integer, no pointers involved.
    unsafe {
        let ex = GetWindowLongPtrW(hwnd, GWL_EXSTYLE);
        let flag = WS_EX_TRANSPARENT.0 as isize;
        let next = if click_through { ex | flag } else { ex & !flag };
        if next != ex {
            SetWindowLongPtrW(hwnd, GWL_EXSTYLE, next);
        }
    }
}

impl CapsuleCtx {
    pub(crate) fn new(shared: Arc<OverlayShared>, gfx: Rc<Gfx>) -> Self {
        let (work, scale) = primary_metrics();
        Self {
            shared,
            gfx,
            epoch: Instant::now(),
            st: RefCell::new(CapsuleState {
                anim: CapsuleAnim::default(),
                label: String::new(),
                theme: Theme::from_apps_use_light_theme(system_uses_light_theme()),
                scale,
                work,
                hover: Hit::None,
                pressed: Hit::None,
                visible: false,
                timer_ms: 0,
                tracking: false,
                geom: geometry(capsule_width(0.0, scale), scale),
            }),
            hwnd: Cell::new(HWND::default()),
        }
    }

    fn now_ms(&self) -> u64 {
        u64::try_from(self.epoch.elapsed().as_millis()).unwrap_or(u64::MAX)
    }

    fn label_font_px(scale: f32) -> f32 {
        LABEL_FONT_DIP * scale
    }

    /// Apply the pending `SetStatusCapsule` request.
    fn on_request(&self) {
        // Borrow first: if the state is busy (re-entrant message), leave the request queued and
        // retry from the message loop instead of dropping it.
        let Ok(mut st) = self.st.try_borrow_mut() else {
            let hwnd = self.hwnd.get();
            if !hwnd.is_invalid() {
                // SAFETY: Posts a pointer-free message to this thread's own window.
                unsafe {
                    let _ = PostMessageW(hwnd, WM_APP_CAPSULE, WPARAM(0), LPARAM(0));
                }
            }
            return;
        };
        let (request, hud_enabled) = self
            .shared
            .state
            .lock()
            .map(|mut g| (g.capsule_request.take(), g.hud_enabled))
            .unwrap_or((None, true));
        let Some((phase, label)) = request else {
            return;
        };
        let (work, scale) = primary_metrics();
        st.work = work;
        st.scale = scale;
        let phase = if hud_enabled {
            phase
        } else {
            StatusPhase::Hidden
        };
        let now = self.now_ms();
        if phase == StatusPhase::Hidden {
            let width = st.anim.width(now);
            st.anim.set(now, phase, width);
        } else {
            let text = effective_label(phase, &label);
            let max_w = (MAX_LABEL_DIP * scale).min(work.width() * 0.45);
            let px = Self::label_font_px(scale);
            let mut measure = |s: &str| self.gfx.text_width(s, px, WEIGHT_SEMIBOLD);
            st.label = ellipsize(&text, max_w, &mut measure);
            let label_w = self.gfx.text_width(&st.label, px, WEIGHT_SEMIBOLD);
            let width = capsule_width(label_w, scale);
            st.anim.set(now, phase, width);
        }
        self.present(&mut st, now);
    }

    fn present(&self, st: &mut CapsuleState, now: u64) {
        let hwnd = self.hwnd.get();
        if hwnd.is_invalid() {
            return;
        }
        if st.anim.is_gone(now) {
            if st.visible {
                // SAFETY: Hides this thread's own window; nothing to present.
                unsafe {
                    let _ = ShowWindow(hwnd, SW_HIDE);
                }
                st.visible = false;
            }
            occupied::set_capsule(None);
            self.sync_timer(st, now);
            return;
        }
        let scale = st.scale;
        let width = st.anim.width(now).ceil().max(capsule_width(0.0, scale));
        let geom = geometry(width, scale);
        st.geom = geom;
        let (x, y) = top_center_origin(&st.work, width, scale);
        let (w_px, h_px) = (width as i32, geom.height as i32);
        // SAFETY: `GetDC(None)` returns the screen DC, released by `WindowDcGuard`.
        let dc = WindowDcGuard::new(None, unsafe { GetDC(None) });
        if !dc.is_valid() {
            return;
        }
        let Some(surface) = DibSurface::new(dc.hdc(), w_px, h_px) else {
            return;
        };
        self.draw(&surface, st, now);
        let alpha = (st.anim.opacity(now) * 255.0).round() as u8;
        if present_layered(hwnd, dc.hdc(), &surface, (x as i32, y as i32), alpha) && !st.visible {
            // SAFETY: Shows this thread's own window without activating it.
            unsafe {
                let _ = ShowWindow(hwnd, SW_SHOWNOACTIVATE);
            }
            st.visible = true;
        }
        occupied::set_capsule(Some(RectPx::new(x as i32, y as i32, w_px, h_px)));
        self.sync_timer(st, now);
    }

    fn sync_timer(&self, st: &mut CapsuleState, now: u64) {
        let hwnd = self.hwnd.get();
        // `0` = timer off; otherwise the period in ms.
        let want = st.anim.frame_interval_ms(now).unwrap_or(0);
        if want == st.timer_ms || hwnd.is_invalid() {
            return;
        }
        // SAFETY: Timer on this GUI thread's own window; `SetTimer` with the same id replaces
        // the period of an existing timer.
        unsafe {
            if want == 0 {
                let _ = KillTimer(hwnd, TIMER_FRAME);
            } else {
                let _ = SetTimer(hwnd, TIMER_FRAME, want, None);
            }
        }
        st.timer_ms = want;
    }

    fn draw(&self, surface: &DibSurface, st: &CapsuleState, now: u64) {
        let Some(canvas) = self.gfx.begin(surface) else {
            return;
        };
        let g = st.geom;
        let s = st.scale;
        let pal = st.theme.palette();
        let (w, h) = (g.width, g.height);
        canvas.fill_round_rect((0.0, 0.0, w, h), h / 2.0, pal.fill.0, pal.fill.1);
        canvas.stroke_round_rect(
            (0.5, 0.5, w - 0.5, h - 0.5),
            (h - 1.0) / 2.0,
            1.0,
            pal.border.0,
            pal.border.1,
        );

        let orb: OrbFrame = st.anim.orb(now);
        let color = rgb_u32(orb.rgb);
        let r = g.orb_radius;
        let c = g.orb_center;
        canvas.fill_circle(c, r * orb.scale, color, 0.28 * orb.alpha);
        canvas.fill_circle(c, r * orb.scale * 0.78, color, orb.alpha);
        canvas.fill_circle(
            (c.0 - 0.22 * r, c.1 - 0.26 * r),
            0.32 * r * orb.scale,
            0x00FF_FFFF,
            0.32 * orb.alpha,
        );
        if let Some(start) = orb.arc_angle {
            let ring = r * orb.scale * 0.78;
            let pts: Vec<(f32, f32)> = (0..=14)
                .map(|i| {
                    let a = start + 1.6 * (i as f32 / 14.0);
                    (c.0 + ring * a.cos(), c.1 + ring * a.sin())
                })
                .collect();
            canvas.stroke_polyline(&pts, (1.8 * s).max(1.5), 0x00FF_FFFF, 0.95);
        }
        if let Some((radius, alpha)) = orb.ripple {
            canvas.stroke_ellipse(
                c,
                (r * radius, r * radius),
                (1.4 * s).max(1.0),
                color,
                0.6 * alpha,
            );
        }

        let px = Self::label_font_px(s);
        let lh = px * 1.3;
        if let Some(layout) = self
            .gfx
            .text_layout(&st.label, px, lh, WEIGHT_SEMIBOLD, 100_000.0)
        {
            canvas.text(&layout, (g.label.left, (h - lh) / 2.0), pal.text, 1.0);
        }

        let hot = st.hover == Hit::Stop || st.pressed == Hit::Stop;
        let sc = g.stop_center;
        canvas.fill_circle(
            sc,
            g.stop_radius,
            if hot {
                pal.stop_fill_hot
            } else {
                pal.stop_fill
            },
            1.0,
        );
        let half = g.stop_radius * 0.36;
        canvas.fill_round_rect(
            (sc.0 - half, sc.1 - half, sc.0 + half, sc.1 + half),
            (1.6 * s).min(half),
            pal.stop_glyph,
            1.0,
        );
    }

    fn physical_and_idle(&self) -> bool {
        provenance::is_physical() && !self.shared.busy.load(Ordering::Acquire)
    }

    fn client_hit(st: &CapsuleState, l_param: LPARAM) -> Hit {
        let x = signed_word(l_param.0);
        let y = signed_word(l_param.0 >> 16);
        hit_test(&st.geom, x as f32, y as f32)
    }

    fn on_mouse_move(&self, hwnd: HWND, l_param: LPARAM) {
        if !self.physical_and_idle() {
            return;
        }
        let Ok(mut st) = self.st.try_borrow_mut() else {
            return;
        };
        let hit = Self::client_hit(&st, l_param);
        if !st.tracking {
            let mut tme = TRACKMOUSEEVENT {
                cbSize: u32::try_from(std::mem::size_of::<TRACKMOUSEEVENT>()).unwrap_or(24),
                dwFlags: TME_LEAVE,
                hwndTrack: hwnd,
                dwHoverTime: 0,
            };
            // SAFETY: `tme` is a valid, fully initialised struct for this live window.
            if unsafe { TrackMouseEvent(&mut tme) }.is_ok() {
                st.tracking = true;
            }
        }
        if hit != st.hover {
            st.hover = hit;
            let now = self.now_ms();
            self.present(&mut st, now);
        }
    }

    fn on_mouse_leave(&self) {
        if let Ok(mut st) = self.st.try_borrow_mut() {
            st.tracking = false;
            if st.hover != Hit::None {
                st.hover = Hit::None;
                let now = self.now_ms();
                self.present(&mut st, now);
            }
        }
    }

    fn on_button_down(&self, hwnd: HWND, l_param: LPARAM) {
        if !self.physical_and_idle() {
            return;
        }
        let Ok(mut st) = self.st.try_borrow_mut() else {
            return;
        };
        let hit = Self::client_hit(&st, l_param);
        if hit == Hit::None {
            return;
        }
        st.pressed = hit;
        // SAFETY: Captures the mouse for this live window so the release is delivered here.
        unsafe {
            let _ = SetCapture(hwnd);
        }
        let now = self.now_ms();
        self.present(&mut st, now);
    }

    fn on_button_up(&self, l_param: LPARAM) {
        let accepted = self.physical_and_idle();
        let (pressed, hit) = {
            let Ok(mut st) = self.st.try_borrow_mut() else {
                return;
            };
            let pressed = std::mem::replace(&mut st.pressed, Hit::None);
            let hit = Self::client_hit(&st, l_param);
            let now = self.now_ms();
            self.present(&mut st, now);
            (pressed, hit)
        };
        if pressed == Hit::None {
            return;
        }
        // SAFETY: Releases the capture taken in `on_button_down` on the owning thread.
        unsafe {
            let _ = ReleaseCapture();
        }
        if !accepted || pressed != hit {
            return;
        }
        match hit {
            Hit::Stop => self.shared.emit(SafetyInterrupt::PanelStop),
            Hit::Toggle => {
                let panel = self.shared.panel_hwnd.load(Ordering::Acquire);
                if panel != 0 {
                    // SAFETY: Posts a pointer-free message to the panel window on this thread.
                    unsafe {
                        let _ = PostMessageW(
                            HWND(panel as *mut _),
                            WM_APP_PANEL_TOGGLE,
                            WPARAM(0),
                            LPARAM(0),
                        );
                    }
                }
            }
            Hit::None => {}
        }
    }

    fn on_busy_changed(&self, hwnd: HWND) {
        let busy = self.shared.busy.load(Ordering::Acquire);
        set_click_through(hwnd, busy);
        if busy {
            if let Ok(mut st) = self.st.try_borrow_mut() {
                st.hover = Hit::None;
                st.pressed = Hit::None;
            }
            // SAFETY: Releasing capture is always safe; it is a no-op when not captured.
            unsafe {
                let _ = ReleaseCapture();
            }
        }
    }

    fn on_environment_changed(&self) {
        let Ok(mut st) = self.st.try_borrow_mut() else {
            return;
        };
        st.theme = Theme::from_apps_use_light_theme(system_uses_light_theme());
        let (work, scale) = primary_metrics();
        st.work = work;
        st.scale = scale;
        let now = self.now_ms();
        self.present(&mut st, now);
    }

    fn on_timer(&self) {
        if let Ok(mut st) = self.st.try_borrow_mut() {
            let now = self.now_ms();
            self.present(&mut st, now);
        }
    }

    fn wants_hand_cursor(&self) -> bool {
        self.st
            .try_borrow()
            .is_ok_and(|st| st.hover != Hit::None && st.anim.phase() != StatusPhase::Hidden)
    }
}

/// Create the (initially hidden) capsule window.
pub(crate) fn create_capsule_window(
    hinstance: HINSTANCE,
    ctx: &CapsuleCtx,
) -> Result<OwnedHwnd, OverlayError> {
    // SAFETY: Loads the shared system arrow cursor (not owned, never destroyed).
    let cursor = unsafe { LoadCursorW(None, IDC_ARROW) }.unwrap_or_default();
    let wc = WNDCLASSW {
        lpfnWndProc: Some(capsule_wnd_proc),
        hInstance: hinstance,
        lpszClassName: CAPSULE_CLASS,
        hCursor: cursor,
        ..Default::default()
    };
    // SAFETY: `wc` references a static class name and a valid window procedure; re-registering
    // an existing class fails harmlessly.
    unsafe {
        let _ = RegisterClassW(&wc);
    }
    let ctx_ptr: *const CapsuleCtx = ctx;
    // SAFETY: Creates the capsule on this GUI thread; `ctx_ptr` points to a `CapsuleCtx` that
    // outlives the window (it is dropped after the returned `OwnedHwnd`).
    let hwnd = unsafe {
        CreateWindowExW(
            WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE,
            CAPSULE_CLASS,
            w!("SkyFall Status"),
            WS_POPUP,
            0,
            0,
            1,
            1,
            None,
            None,
            hinstance,
            Some(ctx_ptr.cast()),
        )?
    };
    let owned = OwnedHwnd(hwnd);
    ctx.hwnd.set(hwnd);
    // SAFETY: `hwnd` is a live top-level window owned by this thread.
    unsafe {
        SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)?;
    }
    Ok(owned)
}

unsafe extern "system" fn capsule_wnd_proc(
    hwnd: HWND,
    msg: u32,
    w_param: WPARAM,
    l_param: LPARAM,
) -> LRESULT {
    if msg == WM_NCCREATE {
        // SAFETY: `msg == WM_NCCREATE`, so `l_param` carries the `CREATESTRUCTW`.
        unsafe { store_create_param(hwnd, l_param) };
        // SAFETY: Default processing completes window creation.
        return unsafe { DefWindowProcW(hwnd, msg, w_param, l_param) };
    }
    if msg == WM_NCDESTROY {
        // SAFETY: Detaches the borrowed context pointer (owned by `run_overlay_loop`).
        return unsafe {
            SetWindowLongPtrW(hwnd, GWLP_USERDATA, 0);
            DefWindowProcW(hwnd, msg, w_param, l_param)
        };
    }
    // SAFETY: On the owning GUI thread; `GWLP_USERDATA` is 0 or the live `CapsuleCtx`.
    let Some(ctx) = (unsafe { window_ctx::<CapsuleCtx>(hwnd) }) else {
        // SAFETY: Default Win32 processing.
        return unsafe { DefWindowProcW(hwnd, msg, w_param, l_param) };
    };
    match msg {
        WM_APP_CAPSULE => {
            ctx.on_request();
            LRESULT(0)
        }
        WM_APP_BUSY => {
            ctx.on_busy_changed(hwnd);
            LRESULT(0)
        }
        WM_TIMER if w_param.0 == TIMER_FRAME => {
            ctx.on_timer();
            LRESULT(0)
        }
        WM_NCHITTEST => LRESULT(HTCLIENT as isize),
        // Never activate, but still deliver the click (injected activation is eaten).
        WM_MOUSEACTIVATE => {
            if provenance::is_injected() {
                LRESULT(MA_NOACTIVATEANDEAT as isize)
            } else {
                LRESULT(MA_NOACTIVATE as isize)
            }
        }
        WM_MOUSEMOVE => {
            ctx.on_mouse_move(hwnd, l_param);
            LRESULT(0)
        }
        WM_MOUSELEAVE => {
            ctx.on_mouse_leave();
            LRESULT(0)
        }
        WM_LBUTTONDOWN => {
            ctx.on_button_down(hwnd, l_param);
            LRESULT(0)
        }
        WM_LBUTTONUP => {
            ctx.on_button_up(l_param);
            LRESULT(0)
        }
        WM_SETCURSOR => {
            let id = if ctx.wants_hand_cursor() {
                IDC_HAND
            } else {
                IDC_ARROW
            };
            // SAFETY: Loads and selects a shared system cursor (never destroyed by us).
            unsafe {
                if let Ok(cursor) = LoadCursorW(None, id) {
                    SetCursor(cursor);
                }
            }
            LRESULT(1)
        }
        WM_SETTINGCHANGE | WM_DISPLAYCHANGE => {
            ctx.on_environment_changed();
            LRESULT(0)
        }
        WM_ERASEBKGND => LRESULT(1),
        WM_PAINT => {
            // Layered content is presented with `UpdateLayeredWindow`; just validate.
            drop(PaintGuard::begin(hwnd));
            LRESULT(0)
        }
        // Destroyed only by the overlay shutdown (RAII guard); ignore Alt+F4.
        WM_CLOSE => LRESULT(0),
        // SAFETY: Default Win32 processing.
        _ => unsafe { DefWindowProcW(hwnd, msg, w_param, l_param) },
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn signed_word_extracts_negative_client_coordinates() {
        assert_eq!(signed_word(0x0000_FFFF), -1);
        assert_eq!(signed_word(0x0010_0020), 0x20);
        assert_eq!(signed_word((0x0010_0020_isize) >> 16), 0x10);
    }

    #[test]
    fn orb_colour_round_trips_to_rgb() {
        assert_eq!(rgb_u32((1.0, 0.0, 0.5)), 0x00FF_0080);
        assert_eq!(rgb_u32((0.0, 0.0, 0.0)), 0);
    }
}
