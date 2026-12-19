//! `SkyFall` Windows 11 overlay: two capture-excluded top-level windows on one GUI thread.
//!
//! 1. **Annotation window** — a full-virtual-desktop, click-through (`WS_EX_TRANSPARENT`)
//!    per-pixel-alpha layered window (`UpdateLayeredWindow`) used **only** for marks
//!    (circles, arrows, highlight boxes, floating labels) and cursor ripples. It is redrawn
//!    only on state change or TTL timer expiry, and when there is nothing to show it is hidden
//!    with `ShowWindow(SW_HIDE)` and its full-screen DIB is released (no `UpdateLayeredWindow`).
//! 2. **"`SkyTag`" panel** — a small, draggable, *interactive* panel (see the `panel` module) that renders
//!    the HUD pill, the user / assistant / action transcript bubbles, a typed-input box and the
//!    Stop / Clear-marks buttons. Panel input is reported through [`OverlayWindow::set_event_sink`].
//!
//! Both windows use `SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE)` so neither ever appears
//! in `SkyFall`'s own screen captures.

#![allow(
    clippy::cast_possible_truncation,
    clippy::cast_possible_wrap,
    clippy::cast_precision_loss,
    clippy::cast_sign_loss,
    clippy::many_single_char_names,
    clippy::similar_names,
    clippy::struct_excessive_bools,
    clippy::too_many_arguments,
    clippy::too_many_lines
)]

mod anim;
mod capsule;
mod capsule_layout;
mod gdi;
mod gfx;
mod ink;
mod marks;
mod note_layout;
mod notes;
mod occupied;
mod overlay_math;
mod panel;
mod panel_layout;
mod provenance;

pub use self::occupied::{
    overlay_capture_mask_rects, overlay_capture_visible, overlay_occupied_rects,
};

use std::cell::RefCell;
use std::rc::Rc;
use std::sync::atomic::{AtomicBool, AtomicIsize, Ordering};
use std::sync::mpsc;
use std::sync::{Arc, Mutex};
use std::thread::{self, JoinHandle};
use std::time::Instant;

use skyfall_proto::{
    clamp_panel_font_scale, clamp_panel_max_lines, clamp_panel_opacity, AgentRunState,
    AnnotationItem, InputAction, OverlayCommand, PanelAnchor, RectPx, SafetyInterrupt, StatusPhase,
};
use thiserror::Error;
use tracing::{debug, warn};
use windows::core::{w, PCWSTR};
use windows::Win32::Foundation::{
    COLORREF, HINSTANCE, HWND, LPARAM, LRESULT, POINT, RECT, SIZE, WPARAM,
};
use windows::Win32::Graphics::Gdi::{GetDC, AC_SRC_ALPHA, AC_SRC_OVER, BLENDFUNCTION, HDC};
use windows::Win32::UI::HiDpi::GetDpiForWindow;
use windows::Win32::UI::WindowsAndMessaging::{
    CreateWindowExW, DefWindowProcW, DestroyWindow, DispatchMessageW, GetForegroundWindow,
    GetMessageW, GetSystemMetrics, GetWindowDisplayAffinity, GetWindowLongPtrW, GetWindowRect,
    IsWindowVisible, KillTimer, PostMessageW, PostQuitMessage, RegisterClassW, SendMessageW,
    SetTimer, SetWindowDisplayAffinity, SetWindowLongPtrW, SetWindowPos, ShowWindow,
    TranslateMessage, UpdateLayeredWindow, CREATESTRUCTW, GWLP_USERDATA, HTTRANSPARENT,
    HWND_TOPMOST, MSG, SM_CXSCREEN, SM_CXVIRTUALSCREEN, SM_CYSCREEN, SM_CYVIRTUALSCREEN,
    SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN, SWP_NOACTIVATE, SW_HIDE, SW_SHOWNOACTIVATE, ULW_ALPHA,
    WDA_EXCLUDEFROMCAPTURE, WM_APP, WM_CLOSE, WM_DESTROY, WM_DISPLAYCHANGE, WM_NCCREATE,
    WM_NCDESTROY, WM_NCHITTEST, WM_PAINT, WM_TIMER, WNDCLASSW, WS_EX_LAYERED, WS_EX_NOACTIVATE,
    WS_EX_TOOLWINDOW, WS_EX_TOPMOST, WS_EX_TRANSPARENT, WS_POPUP,
};

use self::gdi::{DibSurface, OwnedHwnd, PaintGuard};
use self::overlay_math::{clean_bubble_text, draw_aa_ring, StrokeStyle};
use self::panel::{PanelCtx, WM_APP_PANEL_REFRESH};

const WM_APP_REFRESH: u32 = WM_APP + 1;
const TIMER_POINTER_ID: usize = 2;
const TIMER_TTL_ID: usize = 1;
const TIMER_RIPPLE_TTL_ID: usize = 3;
const TIMER_FADE_ID: usize = 4;
const ANNOTATION_CLASS: PCWSTR = w!("SkyFallOverlayWindowClass");

/// Errors raised by `skyfall-overlay`.
#[derive(Debug, Error)]
pub enum OverlayError {
    #[error("win32 overlay call failed: {0}")]
    Win32(#[from] windows::core::Error),
    #[error("overlay window thread failed to initialize: {0}")]
    Init(&'static str),
}

/// Conversation panel style requested via [`OverlayCommand::SetPanelStyle`] (already clamped).
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct PanelStyle {
    /// Body text scale, `0.6..=2.5` (1.0 = default 17 px body text).
    pub font_scale: f32,
    /// Text colour `0xRRGGBB`.
    pub text_rgb: u32,
    /// Panel background colour `0xRRGGBB`.
    pub bg_rgb: u32,
    /// Panel opacity, `40..=255`.
    pub opacity: u8,
    /// Screen anchor of the panel.
    pub anchor: PanelAnchor,
    /// Transcript lines shown per bubble, `1..=12`.
    pub max_lines: u8,
}

impl Default for PanelStyle {
    fn default() -> Self {
        Self {
            font_scale: 1.0,
            text_rgb: 0x0018_1A20,
            bg_rgb: 0x00F6_F8FB,
            opacity: 246,
            anchor: PanelAnchor::TopCenter,
            max_lines: 4,
        }
    }
}

impl PanelStyle {
    /// Build a style from raw command values, clamping each field into its documented range.
    #[must_use]
    pub fn clamped(
        font_scale: f32,
        text_rgb: u32,
        bg_rgb: u32,
        opacity: u8,
        anchor: PanelAnchor,
        max_lines: u8,
    ) -> Self {
        Self {
            font_scale: clamp_panel_font_scale(font_scale),
            text_rgb: text_rgb & 0x00FF_FFFF,
            bg_rgb: bg_rgb & 0x00FF_FFFF,
            opacity: clamp_panel_opacity(opacity),
            anchor,
            max_lines: clamp_panel_max_lines(max_lines),
        }
    }
}

/// Mutable overlay state written by [`OverlayWindow::apply_command`] and read by both windows.
#[derive(Debug, Clone)]
pub(crate) struct OverlaySharedState {
    pub(crate) virtual_screen: RectPx,
    pub(crate) master_alpha: u8,
    pub(crate) annotations: Vec<AnnotationItem>,
    pub(crate) pending_ttl_ms: Option<u32>,
    pub(crate) hud_enabled: bool,
    pub(crate) hud_state: AgentRunState,
    pub(crate) hud_headline: String,
    pub(crate) hud_latency_ms: Option<u32>,
    pub(crate) hud_tier_badge: Option<String>,
    pub(crate) speech_user_text: Option<String>,
    pub(crate) speech_assistant_text: Option<String>,
    pub(crate) speech_action_text: Option<String>,
    pub(crate) pending_speech_ttl_ms: Option<u32>,
    pub(crate) cursor_ripple: Option<(f64, f64, u32)>,
    pub(crate) pending_ripple_ttl_ms: Option<u32>,
    pub(crate) panel_style: PanelStyle,
    /// Set when a `SetPanelStyle` changed the anchor: the panel snaps back to its anchor even if
    /// the user dragged it somewhere else.
    pub(crate) panel_reanchor: bool,
    /// Queued `ShowNote` / `DismissNote` / `ClearNotes` commands for the notes controller.
    pub(crate) pending_note_ops: Vec<notes::NoteOp>,
    /// Latest `SetStatusCapsule` request not yet consumed by the capsule window.
    pub(crate) capsule_request: Option<(StatusPhase, String)>,
    /// `SetCaptureVisible` state (`true` = overlay windows use `WDA_NONE`).
    pub(crate) capture_visible: bool,
}

/// State shared between the public handle and the GUI thread's window procedures.
pub(crate) struct OverlayShared {
    pub(crate) busy: AtomicBool,
    suppress_panel: AtomicBool,
    pub(crate) state: Mutex<OverlaySharedState>,
    event_sink: Mutex<Option<mpsc::Sender<SafetyInterrupt>>>,
    /// Raw HWNDs published once by the GUI thread before the handshake completes.
    pub(crate) panel_hwnd: AtomicIsize,
    pub(crate) capsule_hwnd: AtomicIsize,
}

impl OverlayShared {
    pub(crate) fn new(state: OverlaySharedState) -> Self {
        Self {
            busy: AtomicBool::new(false),
            suppress_panel: AtomicBool::new(false),
            state: Mutex::new(state),
            event_sink: Mutex::new(None),
            panel_hwnd: AtomicIsize::new(0),
            capsule_hwnd: AtomicIsize::new(0),
        }
    }

    /// Forward a panel event to the registered sink (silently dropped if none / disconnected).
    pub(crate) fn emit(&self, event: SafetyInterrupt) {
        if self.busy.load(Ordering::Acquire) && !matches!(event, SafetyInterrupt::PanelStop) {
            return;
        }
        let Ok(guard) = self.event_sink.lock() else {
            return;
        };
        if let Some(sink) = guard.as_ref() {
            if sink.send(event).is_err() {
                debug!("overlay event sink disconnected; panel event dropped");
            }
        } else {
            debug!("no overlay event sink registered; panel event dropped");
        }
    }
}

/// Which window must repaint after a command.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum RefreshTarget {
    Annotations,
    Panel,
    Notes,
    Capsule,
    Capture,
}

/// Apply `cmd` to `state` and report which window needs a refresh.
fn apply_to_state(state: &mut OverlaySharedState, cmd: OverlayCommand) -> RefreshTarget {
    match cmd {
        OverlayCommand::SetAnnotations { items, ttl_ms } => {
            if items
                .iter()
                .any(|a| matches!(a, AnnotationItem::AssistantPointer { .. }))
            {
                state.cursor_ripple = None;
                state.pending_ripple_ttl_ms = Some(0);
            }
            state.annotations = items;
            state.pending_ttl_ms = Some(ttl_ms.max(200));
            RefreshTarget::Annotations
        }
        OverlayCommand::ClearAnnotations => {
            state.annotations.clear();
            state.cursor_ripple = None;
            state.pending_ripple_ttl_ms = Some(0);
            state.pending_ttl_ms = Some(0);
            RefreshTarget::Annotations
        }
        OverlayCommand::SetCursorRipple {
            x_norm,
            y_norm,
            color_rgb,
            ttl_ms,
        } => {
            state
                .annotations
                .retain(|a| !matches!(a, AnnotationItem::AssistantPointer { .. }));
            state.cursor_ripple = Some((x_norm, y_norm, color_rgb));
            state.pending_ripple_ttl_ms = Some(ttl_ms.max(150));
            RefreshTarget::Annotations
        }
        OverlayCommand::UpdateHudStatus {
            state: run_state,
            headline,
            latency_ms,
            tier_badge,
        } => {
            state.hud_state = run_state;
            state.hud_headline = headline;
            state.hud_latency_ms = latency_ms;
            if tier_badge.is_some() {
                state.hud_tier_badge = clean_bubble_text(tier_badge);
            }
            RefreshTarget::Panel
        }
        OverlayCommand::SetSpeechBubbles {
            user_text,
            assistant_text,
            action_text,
            ttl_ms,
        } => {
            state.speech_user_text = clean_bubble_text(user_text);
            state.speech_assistant_text = clean_bubble_text(assistant_text);
            state.speech_action_text = clean_bubble_text(action_text);
            state.pending_speech_ttl_ms = Some(ttl_ms);
            RefreshTarget::Panel
        }
        OverlayCommand::ClearSpeechBubbles => {
            state.speech_user_text = None;
            state.speech_assistant_text = None;
            state.speech_action_text = None;
            state.pending_speech_ttl_ms = Some(0);
            RefreshTarget::Panel
        }
        OverlayCommand::SetPanelStyle {
            font_scale,
            text_rgb,
            bg_rgb,
            opacity,
            anchor,
            max_lines,
        } => {
            let next =
                PanelStyle::clamped(font_scale, text_rgb, bg_rgb, opacity, anchor, max_lines);
            if next.anchor != state.panel_style.anchor {
                state.panel_reanchor = true;
            }
            state.panel_style = next;
            RefreshTarget::Panel
        }
        OverlayCommand::ShowNote {
            note_id,
            text,
            target,
            font_scale,
            streaming,
            ttl_ms,
        } => {
            notes::push_note_op(
                &mut state.pending_note_ops,
                notes::NoteOp::Show {
                    note_id,
                    text,
                    target,
                    font_scale,
                    streaming,
                    ttl_ms,
                },
            );
            RefreshTarget::Notes
        }
        OverlayCommand::DismissNote { note_id } => {
            notes::push_note_op(&mut state.pending_note_ops, notes::NoteOp::Dismiss(note_id));
            RefreshTarget::Notes
        }
        OverlayCommand::ClearNotes => {
            notes::push_note_op(&mut state.pending_note_ops, notes::NoteOp::Clear);
            RefreshTarget::Notes
        }
        OverlayCommand::SetStatusCapsule { phase, label } => {
            state.capsule_request = Some((phase, label));
            RefreshTarget::Capsule
        }
        OverlayCommand::SetCaptureVisible { visible } => {
            state.capture_visible = visible;
            RefreshTarget::Capture
        }
    }
}

/// Present a premultiplied-BGRA `surface` on the layered window `hwnd` at `pos` (physical px)
/// with constant opacity `alpha`. Returns `false` if the call failed.
pub(crate) fn present_layered(
    hwnd: HWND,
    screen_dc: HDC,
    surface: &gdi::DibSurface,
    pos: (i32, i32),
    alpha: u8,
) -> bool {
    let dst_pt = POINT { x: pos.0, y: pos.1 };
    let dst_sz = SIZE {
        cx: surface.width,
        cy: surface.height,
    };
    let src_pt = POINT { x: 0, y: 0 };
    let blend = BLENDFUNCTION {
        BlendOp: u8::try_from(AC_SRC_OVER).unwrap_or(0),
        BlendFlags: 0,
        SourceConstantAlpha: alpha,
        AlphaFormat: u8::try_from(AC_SRC_ALPHA).unwrap_or(1),
    };
    // SAFETY: `hwnd` is a live layered window of this GUI thread; `screen_dc` and `surface.hdc`
    // are live DCs owned by guards in the caller; the point/size/blend structs are on the stack.
    unsafe {
        UpdateLayeredWindow(
            hwnd,
            screen_dc,
            Some(&dst_pt),
            Some(&dst_sz),
            surface.hdc,
            Some(&src_pt),
            COLORREF(0),
            Some(&blend),
            ULW_ALPHA,
        )
        .is_ok()
    }
}

/// Convert `0x00RRGGBB` into Win32 `COLORREF` (`0x00BBGGRR`).
#[must_use]
pub const fn rgb_to_colorref(rgb: u32) -> COLORREF {
    let r = (rgb >> 16) & 0xFF;
    let g = (rgb >> 8) & 0xFF;
    let b = rgb & 0xFF;
    COLORREF((b << 16) | (g << 8) | r)
}

/// Virtual-desktop bounds (`SM_XVIRTUALSCREEN..+SM_CXVIRTUALSCREEN`, may start negative).
fn query_virtual_screen() -> RectPx {
    // SAFETY: `GetSystemMetrics` is stateless and thread-safe for predefined metric IDs.
    unsafe {
        let x = GetSystemMetrics(SM_XVIRTUALSCREEN);
        let y = GetSystemMetrics(SM_YVIRTUALSCREEN);
        let w = GetSystemMetrics(SM_CXVIRTUALSCREEN);
        let h = GetSystemMetrics(SM_CYVIRTUALSCREEN);
        if w > 0 && h > 0 {
            RectPx::new(x, y, w, h)
        } else {
            RectPx::new(
                0,
                0,
                GetSystemMetrics(SM_CXSCREEN).max(1),
                GetSystemMetrics(SM_CYSCREEN).max(1),
            )
        }
    }
}

/// Handle to the running capture-excluded overlay (annotation window + `SkyTag` panel).
pub struct OverlayWindow {
    annotation_hwnd: isize,
    panel_hwnd: isize,
    capsule_hwnd: isize,
    controller_hwnd: isize,
    shared: Arc<OverlayShared>,
    handle: Option<JoinHandle<()>>,
}

/// Restores the panel after the serialized input request, including error exits.
pub struct PanelInputGuard<'a>(&'a OverlayWindow);

impl Drop for PanelInputGuard<'_> {
    fn drop(&mut self) {
        self.0.shared.busy.store(false, Ordering::Release);
        self.0.broadcast_busy();
        if self.0.shared.suppress_panel.swap(false, Ordering::AcqRel) {
            // SAFETY: The borrowed overlay owns the GUI thread and HWND. No pointers are sent.
            unsafe {
                SendMessageW(
                    HWND(self.0.panel_hwnd as *mut _),
                    WM_APP_PANEL_REFRESH,
                    WPARAM(0),
                    LPARAM(0),
                );
            }
        }
    }
}

fn overlaps_panel(action: &InputAction, desktop: RectPx, panel: RECT) -> bool {
    let covered = |x: f64, y: f64| {
        let (px, py) = desktop.norm_to_px(x, y);
        (panel.left..panel.right).contains(&px) && (panel.top..panel.bottom).contains(&py)
    };
    match action {
        InputAction::ActivateControl { x_norm, y_norm, .. }
        | InputAction::Click { x_norm, y_norm, .. }
        | InputAction::Scroll { x_norm, y_norm, .. }
        | InputAction::MouseButtonState {
            pressed: true,
            x_norm,
            y_norm,
            ..
        } => covered(*x_norm, *y_norm),
        InputAction::Drag {
            start_x_norm,
            start_y_norm,
            end_x_norm,
            end_y_norm,
            ..
        } => covered(*start_x_norm, *start_y_norm) || covered(*end_x_norm, *end_y_norm),
        InputAction::StrokePath { points, .. } => points.iter().any(|&(x, y)| covered(x, y)),
        _ => false,
    }
}

impl OverlayWindow {
    /// Synchronously tell the capsule and panel that the busy flag changed so their
    /// `WS_EX_TRANSPARENT` state is in place when this returns.
    fn broadcast_busy(&self) {
        for raw in [self.capsule_hwnd, self.panel_hwnd] {
            // SAFETY: Both HWNDs belong to the overlay GUI thread and stay valid until this
            // handle drops; the message carries no pointers, so a synchronous cross-thread
            // send is sound (the GUI thread never waits on the caller).
            unsafe {
                SendMessageW(
                    HWND(raw as *mut _),
                    capsule::WM_APP_BUSY,
                    WPARAM(0),
                    LPARAM(0),
                );
            }
        }
    }

    /// Guard panel input while executing a serialized desktop action. Short pointer
    /// commands hide the panel synchronously, long actions leave physical Stop available.
    ///
    /// # Errors
    /// Reject targets covered by the capture-excluded panel, concurrent use and unsafe focus.
    pub fn guard_input(&self, action: &InputAction) -> Result<PanelInputGuard<'_>, &'static str> {
        if self.shared.busy.swap(true, Ordering::AcqRel) {
            return Err("panel already guarding another action");
        }
        let guard = PanelInputGuard(self);
        // The capsule and panel become click-through (and drop events) before any synthetic
        // input is dispatched.
        self.broadcast_busy();
        let hwnd = HWND(self.panel_hwnd as *mut _);
        // SAFETY: Win32 queries are cross-thread safe, the overlay owns the panel for
        // the guard lifetime, and the GUI thread receives only a pointer-free refresh.
        unsafe {
            if GetForegroundWindow() == hwnd {
                return Err("SkyTag has focus. Focus the target window first.");
            }
            if IsWindowVisible(hwnd).as_bool() {
                let mut rect = RECT::default();
                GetWindowRect(hwnd, &mut rect).map_err(|_| "cannot verify SkyTag bounds")?;
                if overlaps_panel(action, query_virtual_screen(), rect) {
                    return Err("SkyTag covers this target. Move the panel first.");
                }
                if matches!(
                    action,
                    InputAction::Click { .. }
                        | InputAction::MouseButtonState { .. }
                        | InputAction::Scroll { .. }
                ) {
                    self.shared.suppress_panel.store(true, Ordering::Release);
                    SendMessageW(hwnd, WM_APP_PANEL_REFRESH, WPARAM(0), LPARAM(0));
                    if IsWindowVisible(hwnd).as_bool() {
                        return Err("cannot hide SkyTag for pointer action");
                    }
                }
            }
        }
        Ok(guard)
    }

    /// Launch the overlay windows on a dedicated Win32 GUI thread.
    ///
    /// # Errors
    /// Returns [`OverlayError`] if Win32 class registration or window creation fails.
    pub fn spawn(hud_enabled: bool, alpha: u8) -> Result<Self, OverlayError> {
        let vscreen = query_virtual_screen();
        let shared = Arc::new(OverlayShared::new(OverlaySharedState {
            virtual_screen: vscreen,
            master_alpha: alpha.clamp(80, 255),
            annotations: Vec::new(),
            pending_ttl_ms: None,
            hud_enabled,
            hud_state: AgentRunState::Idle,
            hud_headline: "SkyFall Ready".to_owned(),
            hud_latency_ms: None,
            hud_tier_badge: Some("Free Tier".to_owned()),
            speech_user_text: None,
            speech_assistant_text: None,
            speech_action_text: None,
            pending_speech_ttl_ms: None,
            cursor_ripple: None,
            pending_ripple_ttl_ms: None,
            panel_style: PanelStyle::default(),
            panel_reanchor: false,
            pending_note_ops: Vec::new(),
            capsule_request: None,
            capture_visible: false,
        }));

        let shared_thread = Arc::clone(&shared);
        let (ready_tx, ready_rx) = mpsc::sync_channel::<Result<[isize; 4], OverlayError>>(1);
        let handle = thread::Builder::new()
            .name("skyfall-overlay-gui".into())
            .spawn(move || {
                if let Err(err) = run_overlay_loop(vscreen, &shared_thread, &ready_tx) {
                    let _ = ready_tx.send(Err(err));
                }
            })
            .map_err(|_| OverlayError::Init("failed to spawn overlay GUI thread"))?;

        let [annotation_hwnd, panel_hwnd, capsule_hwnd, controller_hwnd] = match ready_rx.recv() {
            Ok(Ok(handles)) => handles,
            Ok(Err(err)) => {
                let _ = handle.join();
                return Err(err);
            }
            Err(_) => {
                let _ = handle.join();
                return Err(OverlayError::Init(
                    "overlay GUI thread exited before handshake",
                ));
            }
        };

        Ok(Self {
            annotation_hwnd,
            panel_hwnd,
            capsule_hwnd,
            controller_hwnd,
            shared,
            handle: Some(handle),
        })
    }

    /// Verify via `GetWindowDisplayAffinity` that `WDA_EXCLUDEFROMCAPTURE` is active on both
    /// the annotation window and the panel.
    #[must_use]
    pub fn is_capture_excluded(&self) -> bool {
        [self.annotation_hwnd, self.panel_hwnd, self.capsule_hwnd]
            .iter()
            .all(|&raw| {
                let mut affinity = 0u32;
                // SAFETY: Both HWNDs stay valid until `OverlayWindow` drops (the GUI thread only
                // destroys them on shutdown); the out-pointer is a live stack variable.
                let ok = unsafe { GetWindowDisplayAffinity(HWND(raw as *mut _), &mut affinity) };
                ok.is_ok() && affinity == WDA_EXCLUDEFROMCAPTURE.0
            })
    }

    /// Current (clamped) conversation panel style.
    #[must_use]
    pub fn panel_style(&self) -> PanelStyle {
        self.shared
            .state
            .lock()
            .map_or_else(|_| PanelStyle::default(), |guard| guard.panel_style)
    }

    /// Register the channel that receives panel events (`PanelStop`, `PanelTextSubmitted`,
    /// `PanelClearMarks`). Replaces any previous sink; send errors are ignored.
    pub fn set_event_sink(&self, sink: mpsc::Sender<SafetyInterrupt>) {
        if let Ok(mut guard) = self.shared.event_sink.lock() {
            *guard = Some(sink);
        }
    }

    /// Apply an [`OverlayCommand`] and wake only the window whose content changed.
    pub fn apply_command(&self, cmd: OverlayCommand) {
        let target = match self.shared.state.lock() {
            Ok(mut guard) => apply_to_state(&mut guard, cmd),
            Err(_) => return,
        };
        let (raw, msg) = match target {
            RefreshTarget::Annotations => (self.annotation_hwnd, WM_APP_REFRESH),
            RefreshTarget::Panel => (self.panel_hwnd, WM_APP_PANEL_REFRESH),
            RefreshTarget::Notes => (self.controller_hwnd, notes::WM_APP_NOTES),
            RefreshTarget::Capsule => (self.capsule_hwnd, capsule::WM_APP_CAPSULE),
            RefreshTarget::Capture => {
                self.apply_capture_visibility();
                return;
            }
        };
        // SAFETY: `PostMessageW` is thread-safe; the HWND belongs to the overlay GUI thread and
        // stays valid until this handle drops.
        unsafe {
            let _ = PostMessageW(HWND(raw as *mut _), msg, WPARAM(0), LPARAM(0));
        }
    }
}

impl OverlayWindow {
    /// Apply the requested capture visibility to every overlay window.
    ///
    /// Becoming visible: the daemon-side mask is armed *before* the windows change affinity, so
    /// no unmasked overlay pixel can reach the brain. Becoming hidden: the windows are excluded
    /// again (synchronously) *before* the mask is disarmed.
    fn apply_capture_visibility(&self) {
        let visible = self.shared.state.lock().is_ok_and(|g| g.capture_visible);
        let hwnd = HWND(self.controller_hwnd as *mut _);
        if visible {
            occupied::set_capture_visible(true);
            // SAFETY: `PostMessageW` is thread-safe; the controller outlives this handle.
            unsafe {
                let _ = PostMessageW(hwnd, notes::WM_APP_CAPTURE, WPARAM(0), LPARAM(0));
            }
        } else {
            // SAFETY: Pointer-free synchronous message to the controller on the GUI thread,
            // which never blocks on the caller.
            unsafe {
                SendMessageW(hwnd, notes::WM_APP_CAPTURE, WPARAM(0), LPARAM(0));
            }
            occupied::set_capture_visible(false);
        }
    }
}

impl Drop for OverlayWindow {
    fn drop(&mut self) {
        if self.annotation_hwnd != 0 {
            // SAFETY: Posting `WM_CLOSE` requests `DestroyWindow` on the owning GUI thread, whose
            // `WM_DESTROY` ends the message loop; the panel is then destroyed by its RAII guard.
            unsafe {
                let _ = PostMessageW(
                    HWND(self.annotation_hwnd as *mut _),
                    WM_CLOSE,
                    WPARAM(0),
                    LPARAM(0),
                );
            }
        }
        if let Some(handle) = self.handle.take() {
            let _ = handle.join();
        }
    }
}

/// Per-window context of the annotation window (owned by the GUI thread's stack frame).
struct AnnotationCtx {
    shared: Arc<OverlayShared>,
    gfx: Rc<gfx::Gfx>,
    epoch: Instant,
    cache: RefCell<AnnotationCache>,
}

/// Cached GDI resources of the annotation window.
#[derive(Default)]
struct AnnotationCache {
    trace: Option<ink::Trace>,
    restart_trace: bool,
    traced: Option<AnnotationItem>,
    motion: overlay_math::PointerMotion,
    animating: bool,
    /// Full virtual-desktop canvas; released while nothing is shown.
    surface: Option<DibSurface>,
    visible: bool,
    /// Items the fade-in clock belongs to; a different set restarts the fade-in.
    faded_items: Vec<AnnotationItem>,
    /// Milliseconds (on the context epoch) at which the current mark set appeared.
    marks_born_ms: Option<u64>,
    /// Milliseconds at which the TTL fade-out began.
    marks_dying_ms: Option<u64>,
}

fn run_overlay_loop(
    vscreen: RectPx,
    shared: &Arc<OverlayShared>,
    ready_tx: &mpsc::SyncSender<Result<[isize; 4], OverlayError>>,
) -> Result<(), OverlayError> {
    // SAFETY: Retrieves this executable's module handle; no ownership is transferred.
    let hinstance: HINSTANCE =
        unsafe { windows::Win32::System::LibraryLoader::GetModuleHandleW(None)? }.into();

    // Contexts are declared before the window guards so the windows are destroyed first.
    let gfx = Rc::new(gfx::Gfx::new()?);
    let ann_ctx = AnnotationCtx {
        shared: Arc::clone(shared),
        gfx: Rc::clone(&gfx),
        epoch: Instant::now(),
        cache: RefCell::new(AnnotationCache::default()),
    };
    let panel_ctx = PanelCtx::new(Arc::clone(shared));
    let notes_ctx = notes::NotesCtx::new(Arc::clone(shared), Rc::clone(&gfx), hinstance);
    let capsule_ctx = capsule::CapsuleCtx::new(Arc::clone(shared), Rc::clone(&gfx));

    let annotation = create_annotation_window(hinstance, vscreen, &ann_ctx)?;
    let panel_window = panel::create_panel_window(hinstance, &panel_ctx)?;
    let capsule_window = capsule::create_capsule_window(hinstance, &capsule_ctx)?;
    let controller = notes::create_controller(hinstance, &notes_ctx)?;
    notes_ctx.set_peers([annotation.0, panel_window.0, capsule_window.0]);
    shared
        .panel_hwnd
        .store(panel_window.0 .0 as isize, Ordering::Release);
    shared
        .capsule_hwnd
        .store(capsule_window.0 .0 as isize, Ordering::Release);

    present_annotations(annotation.0);
    panel::refresh_panel(panel_window.0);
    debug!(
        x = vscreen.x,
        y = vscreen.y,
        "SkyFall annotation overlay + SkyTag panel active"
    );
    let _ = ready_tx.send(Ok([
        annotation.0 .0 as isize,
        panel_window.0 .0 as isize,
        capsule_window.0 .0 as isize,
        controller.0 .0 as isize,
    ]));

    let mut msg = MSG::default();
    // SAFETY: Standard Win32 message pump on the thread that owns both windows.
    unsafe {
        while GetMessageW(&mut msg, HWND::default(), 0, 0).as_bool() {
            let _ = TranslateMessage(&msg);
            DispatchMessageW(&msg);
        }
    }
    occupied::set_capsule(None);
    occupied::set_panel(None);
    occupied::set_notes(Vec::new());
    occupied::set_marks(Vec::new());
    drop(controller);
    drop(capsule_window);
    drop(panel_window);
    drop(annotation);
    drop(notes_ctx);
    drop(capsule_ctx);
    drop(panel_ctx);
    drop(ann_ctx);
    Ok(())
}

fn create_annotation_window(
    hinstance: HINSTANCE,
    vscreen: RectPx,
    ctx: &AnnotationCtx,
) -> Result<OwnedHwnd, OverlayError> {
    let wc = WNDCLASSW {
        lpfnWndProc: Some(annotation_wnd_proc),
        hInstance: hinstance,
        lpszClassName: ANNOTATION_CLASS,
        ..Default::default()
    };
    // SAFETY: `wc` references a static class name and a valid window procedure; re-registering an
    // existing class just fails harmlessly (e.g. on a second `spawn`).
    unsafe {
        let _ = RegisterClassW(&wc);
    }
    let ctx_ptr: *const AnnotationCtx = ctx;
    // SAFETY: Creates the click-through layered window on this GUI thread. `ctx_ptr` points to an
    // `AnnotationCtx` that outlives the window (it is dropped after the `OwnedHwnd` guard).
    let hwnd = unsafe {
        CreateWindowExW(
            WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE,
            ANNOTATION_CLASS,
            w!("SkyFall Overlay"),
            WS_POPUP,
            vscreen.x,
            vscreen.y,
            vscreen.width.max(1),
            vscreen.height.max(1),
            None,
            None,
            hinstance,
            Some(ctx_ptr.cast()),
        )?
    };
    let owned = OwnedHwnd(hwnd);
    // SAFETY: `hwnd` is a live top-level window owned by this thread.
    if let Err(err) = unsafe { SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE) } {
        warn!(
            ?err,
            "SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE) failed on annotation window"
        );
        return Err(OverlayError::Win32(err));
    }
    Ok(owned)
}

/// Borrow the context stored in `GWLP_USERDATA` (set during `WM_NCCREATE`).
///
/// # Safety
/// Must be called on the GUI thread that owns `hwnd`, whose `GWLP_USERDATA` is either 0 or a
/// pointer to a live `T` that outlives the window.
pub(crate) unsafe fn window_ctx<'a, T>(hwnd: HWND) -> Option<&'a T> {
    // SAFETY: Upheld by the caller contract above.
    let raw = unsafe { GetWindowLongPtrW(hwnd, GWLP_USERDATA) } as *const T;
    if raw.is_null() {
        None
    } else {
        // SAFETY: Non-null pointer to a live `T` per the caller contract.
        Some(unsafe { &*raw })
    }
}

/// Store `CREATESTRUCTW::lpCreateParams` into `GWLP_USERDATA` during `WM_NCCREATE`.
///
/// # Safety
/// `l_param` must be the `LPARAM` of a `WM_NCCREATE` message for `hwnd`.
pub(crate) unsafe fn store_create_param(hwnd: HWND, l_param: LPARAM) {
    // SAFETY: For `WM_NCCREATE`, `l_param` points to a valid `CREATESTRUCTW` for the duration of
    // the message; `lpCreateParams` is the context pointer passed to `CreateWindowExW`.
    unsafe {
        let cs = &*(l_param.0 as *const CREATESTRUCTW);
        SetWindowLongPtrW(hwnd, GWLP_USERDATA, cs.lpCreateParams as isize);
    }
}

fn update_timer(hwnd: HWND, timer_id: usize, pending: Option<u32>, min_ms: u32) {
    if let Some(ttl) = pending {
        // SAFETY: Timer management for a window owned by the calling GUI thread.
        unsafe {
            let _ = KillTimer(hwnd, timer_id);
            if ttl > 0 {
                let _ = SetTimer(hwnd, timer_id, ttl.max(min_ms), None);
            }
        }
    }
}

fn handle_annotation_refresh(hwnd: HWND) {
    // SAFETY: Called from the annotation window procedure on its GUI thread.
    let Some(ctx) = (unsafe { window_ctx::<AnnotationCtx>(hwnd) }) else {
        return;
    };
    let pending = ctx.shared.state.lock().ok().map(|mut guard| {
        (
            guard.pending_ttl_ms.take(),
            guard.pending_ripple_ttl_ms.take(),
        )
    });
    if let Some((ann_ttl, rp_ttl)) = pending {
        if ann_ttl.is_some() {
            if let Ok(mut cache) = ctx.cache.try_borrow_mut() {
                cache.restart_trace = true;
                let items = ctx
                    .shared
                    .state
                    .lock()
                    .map(|g| g.annotations.clone())
                    .unwrap_or_default();
                if items.is_empty() {
                    cache.faded_items.clear();
                    cache.marks_born_ms = None;
                } else if items != cache.faded_items {
                    // A new mark set fades in; an identical re-send only refreshes the TTL.
                    cache.faded_items = items;
                    cache.marks_born_ms = Some(ctx.now_ms());
                }
                cache.marks_dying_ms = None;
                // SAFETY: Timer owned by this window on its GUI thread.
                unsafe {
                    let _ = KillTimer(hwnd, TIMER_FADE_ID);
                }
            }
        }
        update_timer(hwnd, TIMER_TTL_ID, ann_ttl, 200);
        update_timer(hwnd, TIMER_RIPPLE_TTL_ID, rp_ttl, 150);
    }
    present_annotations(hwnd);
}

fn handle_annotation_timer(hwnd: HWND, timer_id: usize) {
    if timer_id == TIMER_POINTER_ID {
        present_annotations(hwnd);
        return;
    }
    if timer_id == TIMER_FADE_ID {
        handle_annotation_fade_tick(hwnd);
        return;
    }
    if timer_id != TIMER_TTL_ID && timer_id != TIMER_RIPPLE_TTL_ID {
        return;
    }
    if timer_id == TIMER_TTL_ID {
        // TTL expiry: fade the marks out (220 ms) instead of dropping them.
        // SAFETY: Timer owned by this window on its GUI thread.
        unsafe {
            let _ = KillTimer(hwnd, TIMER_TTL_ID);
        }
        // SAFETY: Called from the annotation window procedure on its GUI thread.
        if let Some(ctx) = unsafe { window_ctx::<AnnotationCtx>(hwnd) } {
            if let Ok(mut cache) = ctx.cache.try_borrow_mut() {
                if cache.marks_born_ms.is_some() && cache.marks_dying_ms.is_none() {
                    cache.marks_dying_ms = Some(ctx.now_ms());
                    drop(cache);
                    // SAFETY: Frame timer on this window's GUI thread.
                    unsafe {
                        let _ = SetTimer(hwnd, TIMER_FADE_ID, 16, None);
                    }
                    present_annotations(hwnd);
                    return;
                }
            }
        }
    }
    // SAFETY: Timer owned by this window on its GUI thread.
    unsafe {
        let _ = KillTimer(hwnd, timer_id);
    }
    // SAFETY: Called from the annotation window procedure on its GUI thread.
    if let Some(ctx) = unsafe { window_ctx::<AnnotationCtx>(hwnd) } {
        if let Ok(mut guard) = ctx.shared.state.lock() {
            if timer_id == TIMER_TTL_ID {
                guard.annotations.clear();
            } else {
                guard.cursor_ripple = None;
            }
        }
    }
    present_annotations(hwnd);
}

fn handle_annotation_fade_tick(hwnd: HWND) {
    // SAFETY: Called from the annotation window procedure on its GUI thread.
    let Some(ctx) = (unsafe { window_ctx::<AnnotationCtx>(hwnd) }) else {
        return;
    };
    let done = ctx.cache.try_borrow().is_ok_and(|c| {
        c.marks_dying_ms
            .is_some_and(|d| ctx.now_ms().saturating_sub(d) >= marks::FADE_OUT_MS)
    });
    if done {
        // SAFETY: Timer owned by this window on its GUI thread.
        unsafe {
            let _ = KillTimer(hwnd, TIMER_FADE_ID);
        }
        if let Ok(mut guard) = ctx.shared.state.lock() {
            guard.annotations.clear();
        }
        if let Ok(mut cache) = ctx.cache.try_borrow_mut() {
            cache.marks_dying_ms = None;
            cache.marks_born_ms = None;
            cache.faded_items.clear();
        }
    }
    present_annotations(hwnd);
}

impl AnnotationCtx {
    fn now_ms(&self) -> u64 {
        u64::try_from(self.epoch.elapsed().as_millis()).unwrap_or(u64::MAX)
    }
}

fn handle_annotation_display_change(hwnd: HWND) {
    let vs = query_virtual_screen();
    // SAFETY: Called from the annotation window procedure on its GUI thread.
    if let Some(ctx) = unsafe { window_ctx::<AnnotationCtx>(hwnd) } {
        if let Ok(mut guard) = ctx.shared.state.lock() {
            guard.virtual_screen = vs;
        }
    }
    // SAFETY: Repositions this thread's own window over the new virtual desktop bounds.
    unsafe {
        let _ = SetWindowPos(
            hwnd,
            HWND_TOPMOST,
            vs.x,
            vs.y,
            vs.width.max(1),
            vs.height.max(1),
            SWP_NOACTIVATE,
        );
    }
    present_annotations(hwnd);
}

unsafe extern "system" fn annotation_wnd_proc(
    hwnd: HWND,
    msg: u32,
    w_param: WPARAM,
    l_param: LPARAM,
) -> LRESULT {
    match msg {
        WM_NCCREATE => {
            // SAFETY: `msg == WM_NCCREATE`, so `l_param` carries the `CREATESTRUCTW`.
            unsafe { store_create_param(hwnd, l_param) };
            // SAFETY: Default processing completes window creation.
            unsafe { DefWindowProcW(hwnd, msg, w_param, l_param) }
        }
        WM_NCHITTEST => LRESULT(HTTRANSPARENT as isize),
        WM_APP_REFRESH => {
            handle_annotation_refresh(hwnd);
            LRESULT(0)
        }
        WM_TIMER => {
            handle_annotation_timer(hwnd, w_param.0);
            LRESULT(0)
        }
        WM_DISPLAYCHANGE => {
            handle_annotation_display_change(hwnd);
            LRESULT(0)
        }
        WM_PAINT => {
            // Layered (`UpdateLayeredWindow`) content is not painted here; just validate.
            drop(PaintGuard::begin(hwnd));
            LRESULT(0)
        }
        WM_CLOSE => {
            // SAFETY: Destroys the annotation window on its owning GUI thread.
            unsafe {
                let _ = DestroyWindow(hwnd);
            }
            LRESULT(0)
        }
        WM_DESTROY => {
            // SAFETY: Ends the overlay GUI thread's message loop.
            unsafe { PostQuitMessage(0) };
            LRESULT(0)
        }
        WM_NCDESTROY => {
            // SAFETY: Detaches the borrowed context pointer; the context itself is owned by
            // `run_overlay_loop` and outlives the window.
            unsafe {
                SetWindowLongPtrW(hwnd, GWLP_USERDATA, 0);
                DefWindowProcW(hwnd, msg, w_param, l_param)
            }
        }
        // SAFETY: Default Win32 processing.
        _ => unsafe { DefWindowProcW(hwnd, msg, w_param, l_param) },
    }
}

fn sample_pointer(
    hwnd: HWND,
    cache: &mut AnnotationCache,
    vs: RectPx,
    ripple: Option<(f64, f64, u32)>,
    annotations: &[AnnotationItem],
    dpi: u32,
    progress: f32,
    fading: bool,
) -> Option<((i32, i32), bool)> {
    let pointer = ripple
        .map(|(x, y, _)| (x, y))
        .or_else(|| {
            annotations.iter().find_map(|a| match a {
                AnnotationItem::AssistantPointer { x_norm, y_norm } => Some((*x_norm, *y_norm)),
                _ => None,
            })
        })
        .map(|(x, y)| {
            let (px, py) = vs.norm_to_px(x, y);
            (px - vs.x, py - vs.y)
        });
    let sample = cache.motion.sample(
        pointer,
        std::time::Instant::now(),
        i32::try_from(dpi / 2).unwrap_or(48),
    );
    let sample = match (&cache.trace, ripple) {
        (Some(trace), None) if pointer.is_some() => Some((trace.tip(progress), progress < 1.)),
        _ => sample,
    };
    let animating = sample.is_some_and(|(_, moving)| moving) || fading;
    if animating != cache.animating {
        update_timer(
            hwnd,
            TIMER_POINTER_ID,
            Some(if animating { 16 } else { 0 }),
            16,
        );
        cache.animating = animating;
    }
    sample
}

impl AnnotationCache {
    fn trace_progress(&mut self, items: &[AnnotationItem], vs: RectPx, ripple: bool) -> f32 {
        if items.is_empty() {
            self.trace = None;
            self.traced = None;
        } else if self.restart_trace {
            // The cloud tool may confirm the local preview. Refresh the TTL without
            // replaying the pen movement on an identical mark.
            let same = self
                .trace
                .as_ref()
                .is_some_and(|trace| items.get(trace.index) == self.traced.as_ref());
            if !same {
                self.trace = ink::Trace::new(items, vs);
                self.traced = self.trace.as_ref().map(|trace| items[trace.index].clone());
            }
        }
        self.restart_trace = false;
        if ripple {
            1.
        } else {
            self.trace.as_ref().map_or(1., ink::Trace::progress)
        }
    }

    fn prepare_surface(&mut self, dc: HDC, width: i32, height: i32) {
        let needs_surface = self
            .surface
            .as_ref()
            .is_none_or(|s| s.width != width || s.height != height);
        if needs_surface {
            self.surface = DibSurface::new(dc, width, height);
        }
    }
}
/// Redraw the annotation layer. Hides the window (no `UpdateLayeredWindow`) when empty.
fn present_annotations(hwnd: HWND) {
    // SAFETY: Called on the annotation window's GUI thread.
    let Some(ctx) = (unsafe { window_ctx::<AnnotationCtx>(hwnd) }) else {
        return;
    };
    let Ok((vs, alpha, annotations, ripple)) = ctx.shared.state.lock().map(|g| {
        (
            g.virtual_screen,
            g.master_alpha,
            g.annotations.clone(),
            g.cursor_ripple,
        )
    }) else {
        return;
    };
    let Ok(mut cache) = ctx.cache.try_borrow_mut() else {
        return;
    };

    // SAFETY: The annotation HWND is live on its owning GUI thread throughout this paint.
    let dpi = unsafe { GetDpiForWindow(hwnd) };
    let now = ctx.now_ms();
    let (mark_alpha, fading) = match cache.marks_born_ms {
        Some(born) => marks::fade_alpha(
            now.saturating_sub(born),
            cache.marks_dying_ms.map(|d| now.saturating_sub(d)),
        ),
        None => (1.0, false),
    };
    let progress = cache.trace_progress(&annotations, vs, ripple.is_some());
    let sample = sample_pointer(
        hwnd,
        &mut cache,
        vs,
        ripple,
        &annotations,
        dpi,
        progress,
        fading,
    );
    if annotations.is_empty() && ripple.is_none() {
        cache.surface = None;
        occupied::set_marks(Vec::new());
        if cache.visible {
            cache.visible = false;
            drop(cache);
            // SAFETY: Hides this thread's own window; no content needs presenting.
            unsafe {
                let _ = ShowWindow(hwnd, SW_HIDE);
            }
        }
        return;
    }

    let width = vs.width.max(1);
    let height = vs.height.max(1);
    // SAFETY: `GetDC(None)` returns the screen DC, released by `WindowDcGuard`.
    let screen_dc = gdi::WindowDcGuard::new(None, unsafe { GetDC(None) });
    if !screen_dc.is_valid() {
        return;
    }
    cache.prepare_surface(screen_dc.hdc(), width, height);
    let AnnotationCache {
        trace,
        surface,
        visible,
        ..
    } = &mut *cache;
    let Some(canvas) = surface.as_mut() else {
        return;
    };
    let skip = trace
        .as_ref()
        .filter(|path| path.replaces(progress))
        .map(|path| path.index);
    // Direct2D pass: thin white marks over a 1 DIP black outline (also clears the canvas).
    let mut rects = marks::draw_marks(
        &ctx.gfx,
        canvas,
        &annotations,
        skip,
        vs,
        dpi,
        mark_alpha.clamp(0.0, 1.0),
    );
    // Software pass: pen replay of the first path-like mark, ripple and the assistant pointer.
    if let Some(path) = trace.as_ref().filter(|path| path.replaces(progress)) {
        path.draw(canvas.pixels_mut(), width, height, dpi, progress);
    }
    if let Some((xn, yn, color_rgb)) = ripple {
        draw_ripple(canvas, vs, xn, yn, color_rgb);
        let (px, py) = vs.norm_to_px(xn, yn);
        rects.push(RectPx::new(px - 30, py - 30, 60, 60));
    }
    if let Some((tip, _)) = sample {
        overlay_math::draw_pointer(canvas.pixels_mut(), width, height, tip, dpi);
        rects.push(RectPx::new(vs.x + tip.0 - 8, vs.y + tip.1 - 8, 48, 48));
    }
    if let Some(path) = trace.as_ref().filter(|path| path.replaces(progress)) {
        if let Some(b) = path.bounds() {
            rects.push(RectPx::new(vs.x + b.0, vs.y + b.1, b.2, b.3));
        }
    }
    occupied::set_marks(rects);

    if !present_layered(hwnd, screen_dc.hdc(), canvas, (vs.x, vs.y), alpha) {
        debug!("annotation UpdateLayeredWindow failed");
    }
    if !*visible {
        *visible = true;
        drop(cache);
        // SAFETY: Shows this thread's own window without activating it.
        unsafe {
            let _ = ShowWindow(hwnd, SW_SHOWNOACTIVATE);
        }
    }
}

fn draw_ripple(canvas: &mut DibSurface, vs: RectPx, xn: f64, yn: f64, color_rgb: u32) {
    let width = canvas.width;
    let height = canvas.height;
    let (px, py) = vs.norm_to_px(xn, yn);
    let center = ((px - vs.x) as f32, (py - vs.y) as f32);
    for (radius, stroke) in [
        (
            18.0,
            StrokeStyle {
                thickness: 4.5,
                rgb: 0x0008_0C16,
                alpha: 150,
            },
        ),
        (
            18.0,
            StrokeStyle {
                thickness: 2.4,
                rgb: color_rgb,
                alpha: 240,
            },
        ),
        (
            7.0,
            StrokeStyle {
                thickness: 2.0,
                rgb: color_rgb,
                alpha: 220,
            },
        ),
    ] {
        draw_aa_ring(canvas.pixels_mut(), width, height, center, radius, &stroke);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    pub(super) fn fresh_state() -> OverlaySharedState {
        OverlaySharedState {
            virtual_screen: RectPx::new(-1920, 0, 3840, 1080),
            master_alpha: 255,
            annotations: Vec::new(),
            pending_ttl_ms: None,
            hud_enabled: true,
            hud_state: AgentRunState::Idle,
            hud_headline: String::new(),
            hud_latency_ms: None,
            hud_tier_badge: None,
            speech_user_text: None,
            speech_assistant_text: None,
            speech_action_text: None,
            pending_speech_ttl_ms: None,
            cursor_ripple: None,
            pending_ripple_ttl_ms: None,
            panel_style: PanelStyle::default(),
            panel_reanchor: false,
            pending_note_ops: Vec::new(),
            capsule_request: None,
            capture_visible: false,
        }
    }

    #[test]
    fn colorref_swaps_rgb_bytes() {
        assert_eq!(rgb_to_colorref(0x00FF_0000), COLORREF(0x0000_00FF));
        assert_eq!(rgb_to_colorref(0x0038_BDF8), COLORREF(0x00F8_BD38));
    }

    #[test]
    fn panel_style_clamps_every_field() {
        let s = PanelStyle::clamped(9.0, 0xFF12_3456, 0xAB00_0000, 0, PanelAnchor::BottomLeft, 0);
        assert!((s.font_scale - 2.5).abs() < f32::EPSILON);
        assert_eq!(s.text_rgb, 0x0012_3456);
        assert_eq!(s.bg_rgb, 0);
        assert_eq!(s.opacity, 40);
        assert_eq!(s.anchor, PanelAnchor::BottomLeft);
        assert_eq!(s.max_lines, 1);

        let s = PanelStyle::clamped(f32::NAN, 0, 0, 255, PanelAnchor::TopCenter, 200);
        assert!((s.font_scale - 1.0).abs() < f32::EPSILON);
        assert_eq!(s.opacity, 255);
        assert_eq!(s.max_lines, 12);

        let s = PanelStyle::clamped(0.1, 0, 0, 120, PanelAnchor::TopCenter, 5);
        assert!((s.font_scale - 0.6).abs() < f32::EPSILON);
        assert_eq!((s.opacity, s.max_lines), (120, 5));
    }

    #[test]
    fn commands_route_to_the_right_window() {
        let mut st = fresh_state();
        assert_eq!(
            apply_to_state(&mut st, OverlayCommand::ClearAnnotations),
            RefreshTarget::Annotations
        );
        assert_eq!(
            apply_to_state(
                &mut st,
                OverlayCommand::SetCursorRipple {
                    x_norm: 10.0,
                    y_norm: 20.0,
                    color_rgb: 1,
                    ttl_ms: 10,
                }
            ),
            RefreshTarget::Annotations
        );
        assert_eq!(st.pending_ripple_ttl_ms, Some(150));
        assert_eq!(
            apply_to_state(
                &mut st,
                OverlayCommand::SetSpeechBubbles {
                    user_text: Some("  hi ".into()),
                    assistant_text: Some("   ".into()),
                    action_text: None,
                    ttl_ms: 4000,
                }
            ),
            RefreshTarget::Panel
        );
        assert_eq!(st.speech_user_text.as_deref(), Some("hi"));
        assert_eq!(st.speech_assistant_text, None);
        assert_eq!(
            apply_to_state(&mut st, OverlayCommand::ClearSpeechBubbles),
            RefreshTarget::Panel
        );
        assert_eq!(st.speech_user_text, None);
        assert_eq!(st.pending_speech_ttl_ms, Some(0));
    }

    #[test]
    fn set_panel_style_clamps_and_flags_reanchor_only_on_anchor_change() {
        let mut st = fresh_state();
        let cmd = |anchor| OverlayCommand::SetPanelStyle {
            font_scale: 1.5,
            text_rgb: 0x00FF_FFFF,
            bg_rgb: 0,
            opacity: 10,
            anchor,
            max_lines: 30,
        };
        assert_eq!(
            apply_to_state(&mut st, cmd(PanelAnchor::TopCenter)),
            RefreshTarget::Panel
        );
        assert!(!st.panel_reanchor);
        assert_eq!(st.panel_style.opacity, 40);
        assert_eq!(st.panel_style.max_lines, 12);
        let _ = apply_to_state(&mut st, cmd(PanelAnchor::BottomRight));
        assert!(st.panel_reanchor);
        assert_eq!(st.panel_style.anchor, PanelAnchor::BottomRight);
    }

    #[test]
    fn panel_guard_uses_virtual_coordinates_and_never_blocks_release() {
        let desktop = RectPx::new(-1000, -500, 2001, 1001);
        let rect = RECT {
            left: -1000,
            top: -500,
            right: -900,
            bottom: -400,
        };
        let button = |x_norm, pressed| InputAction::MouseButtonState {
            x_norm,
            y_norm: 0.0,
            pressed,
            button: skyfall_proto::MouseButton::Left,
        };
        assert!(overlaps_panel(&button(0.0, true), desktop, rect));
        assert!(!overlaps_panel(&button(50.0, true), desktop, rect));
        assert!(!overlaps_panel(&button(0.0, false), desktop, rect));
    }

    #[test]
    fn event_sink_forwards_and_ignores_disconnects() {
        let shared = OverlayShared::new(fresh_state());
        // No sink: silently dropped.
        shared.emit(SafetyInterrupt::PanelStop);
        let (tx, rx) = mpsc::channel();
        if let Ok(mut g) = shared.event_sink.lock() {
            *g = Some(tx);
        }
        shared.emit(SafetyInterrupt::PanelTextSubmitted {
            text: "open notepad".into(),
        });
        shared.emit(SafetyInterrupt::PanelClearMarks);
        assert_eq!(
            rx.try_recv().ok(),
            Some(SafetyInterrupt::PanelTextSubmitted {
                text: "open notepad".into()
            })
        );
        assert_eq!(rx.try_recv().ok(), Some(SafetyInterrupt::PanelClearMarks));
        shared.busy.store(true, Ordering::Release);
        shared.emit(SafetyInterrupt::PanelTextSubmitted {
            text: "ignored".into(),
        });
        shared.emit(SafetyInterrupt::PanelClearMarks);
        shared.emit(SafetyInterrupt::PanelStop);
        assert_eq!(rx.try_recv().ok(), Some(SafetyInterrupt::PanelStop));
        assert!(rx.try_recv().is_err());
        drop(rx);
        // Receiver gone: send error is ignored.
        shared.emit(SafetyInterrupt::PanelStop);
    }
}
