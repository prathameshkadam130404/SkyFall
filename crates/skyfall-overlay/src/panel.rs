//! "`SkyTag`" conversation panel: a small, draggable, capture-excluded top-level window.
//!
//! # Design
//! * Extended styles `WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE | WS_EX_LAYERED`
//!   (deliberately **not** `WS_EX_TRANSPARENT`: the panel takes clicks) plus
//!   `SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE)`.
//! * A per-pixel-alpha `UpdateLayeredWindow` surface cannot host child controls, so the panel
//!   uses **`SetLayeredWindowAttributes(LWA_ALPHA)`** (whole-window opacity from
//!   `PanelStyle::opacity`) and paints normally in `WM_PAINT`, double-buffered through a memory
//!   DC + compatible bitmap, with `WS_CLIPCHILDREN` so the real child controls (a single-line
//!   `EDIT` and two owner-drawn `BUTTON`s) paint themselves on top.
//! * The panel never takes activation, except when the user clicks into the edit box:
//!   `WM_MOUSEACTIVATE` returns `MA_ACTIVATE` (and brings the panel to the foreground) only for
//!   clicks inside the input field, `MA_NOACTIVATE` everywhere else (buttons, header, bubbles).
//! * The header row returns `HTCAPTION` from `WM_NCHITTEST`, so it can be dragged. A dragged
//!   panel keeps its position (clamped into the monitor work area) until a `SetPanelStyle`
//!   changes the anchor.
//! * Fonts are cached per `(font_scale, dpi)` and brushes per `(bg_rgb, text_rgb)`; nothing is
//!   created per paint except a handful of short-lived accent pens/brushes in RAII guards.
//! * Enter in the edit box sends `SafetyInterrupt::PanelTextSubmitted`, Stop sends `PanelStop`
//!   and "Clear marks" sends `PanelClearMarks` through the overlay's event sink.

use std::cell::{Cell, RefCell};
use std::sync::atomic::Ordering;
use std::sync::Arc;
use windows::Win32::UI::Input::{IMO_HARDWARE, IMO_INJECTED};

use skyfall_proto::{AgentRunState, SafetyInterrupt};
use windows::core::{w, PCWSTR};
use windows::Win32::Foundation::{
    COLORREF, HINSTANCE, HWND, LPARAM, LRESULT, POINT, RECT, SIZE, WPARAM,
};
use windows::Win32::Graphics::Dwm::{
    DwmSetWindowAttribute, DWMWA_WINDOW_CORNER_PREFERENCE, DWMWCP_ROUND,
};
use windows::Win32::Graphics::Gdi::{
    BitBlt, CreateCompatibleBitmap, CreateCompatibleDC, CreatePen, CreateSolidBrush, DrawTextW,
    Ellipse, FillRect, GetDC, GetMonitorInfoW, GetStockObject, GetTextExtentPoint32W,
    GetTextMetricsW, InvalidateRect, MonitorFromWindow, RoundRect, ScreenToClient, SetBkColor,
    SetBkMode, SetTextColor, DRAW_TEXT_FORMAT, DT_CENTER, DT_END_ELLIPSIS, DT_LEFT, DT_NOPREFIX,
    DT_RIGHT, DT_SINGLELINE, DT_VCENTER, FW_BOLD, FW_NORMAL, FW_SEMIBOLD, HBRUSH, HDC, HGDIOBJ,
    MONITORINFO, MONITOR_DEFAULTTONEAREST, NULL_PEN, PS_SOLID, SRCCOPY, TEXTMETRICW, TRANSPARENT,
};
use windows::Win32::UI::Controls::{DRAWITEMSTRUCT, EM_LIMITTEXT, ODS_SELECTED};
use windows::Win32::UI::HiDpi::GetDpiForWindow;
use windows::Win32::UI::Input::KeyboardAndMouse::{SetFocus, VK_ESCAPE, VK_RETURN};
use windows::Win32::UI::WindowsAndMessaging::{
    CallWindowProcW, CreateWindowExW, DefWindowProcW, GetCursorPos, GetForegroundWindow,
    GetMessagePos, GetParent, GetSystemMetrics, GetWindowLongPtrW, GetWindowRect,
    GetWindowTextLengthW, GetWindowTextW, IsWindowVisible, KillTimer, LoadCursorW, MoveWindow,
    RegisterClassW, SendMessageW, SetForegroundWindow, SetLayeredWindowAttributes,
    SetWindowDisplayAffinity, SetWindowLongPtrW, SetWindowPos, SetWindowTextW, ShowWindow,
    BN_CLICKED, BS_OWNERDRAW, ES_AUTOHSCROLL, GWLP_USERDATA, GWLP_WNDPROC, GWL_EXSTYLE, HMENU,
    HTCAPTION, HTCLIENT, HWND_TOPMOST, IDC_ARROW, LWA_ALPHA, LWA_COLORKEY, MA_ACTIVATE,
    MA_NOACTIVATE, MA_NOACTIVATEANDEAT, SM_CXSCREEN, SM_CYSCREEN, SWP_NOACTIVATE, SWP_NOZORDER,
    SW_HIDE, SW_SHOWNOACTIVATE, WDA_EXCLUDEFROMCAPTURE, WINDOW_EX_STYLE, WINDOW_STYLE, WM_APP,
    WM_CHAR, WM_CLOSE, WM_COMMAND, WM_CTLCOLOREDIT, WM_DISPLAYCHANGE, WM_DPICHANGED, WM_DRAWITEM,
    WM_ENTERSIZEMOVE, WM_ERASEBKGND, WM_EXITSIZEMOVE, WM_KEYDOWN, WM_KEYUP, WM_LBUTTONDOWN,
    WM_LBUTTONUP, WM_MOUSEACTIVATE, WM_NCCREATE, WM_NCDESTROY, WM_NCHITTEST, WM_PAINT, WM_SETFONT,
    WM_SETTINGCHANGE, WM_TIMER, WNDCLASSW, WNDPROC, WS_CHILD, WS_CLIPCHILDREN, WS_EX_LAYERED,
    WS_EX_NOACTIVATE, WS_EX_TOOLWINDOW, WS_EX_TOPMOST, WS_POPUP, WS_TABSTOP, WS_VISIBLE,
};

use crate::capsule_layout::panel_origin_below;
use crate::gdi::{
    make_font, to_rect, GdiObjGuard, MemDcGuard, OwnedHwnd, PaintGuard, SelectRestore,
    WindowDcGuard,
};
use crate::note_layout::FRect;
use crate::occupied;
use crate::overlay_math::truncate_chars;
use crate::panel_layout::{
    accent_for_state, anchor_position, bubble_text_width, clamp_into_work, compute_panel_layout,
    dip_to_px, mix_rgb, panel_width_px, readable_text_on, scaled_font_px, wrap_text, LayoutMetrics,
    PanelLayout, PxRect, ANCHOR_MARGIN_DIP, BODY_FONT_DIP, TAG_FONT_DIP,
};
use crate::{
    rgb_to_colorref, store_create_param, update_timer, window_ctx, OverlayError, OverlayShared,
    PanelStyle,
};

/// Posted by [`crate::OverlayWindow::apply_command`] when HUD / bubbles / style changed.
pub(crate) const WM_APP_PANEL_REFRESH: u32 = WM_APP + 2;
/// Posted by the status capsule when the user clicks its orb or label.
pub(crate) const WM_APP_PANEL_TOGGLE: u32 = WM_APP + 14;
thread_local! {
    // Child buttons deliver WM_COMMAND synchronously, which obscures message provenance.
    // Record the control only while its physical release event is being handled.
    static PHYSICAL_RELEASE: Cell<HWND> = Cell::new(HWND::default());
}

use crate::provenance::input_origin;

const TIMER_SPEECH_TTL_ID: usize = 2;
const ID_EDIT: usize = 1001;
const ID_STOP: usize = 1002;
const ID_CLEAR: usize = 1003;
const PANEL_CLASS: PCWSTR = w!("SkyFallPanelWindowClass");
const MAX_BUBBLE_CHARS: usize = 520;
const MAX_INPUT_CHARS: usize = 2000;
const STOP_RGB: u32 = 0x007E_3442;
const STOP_LABEL: &str = "Stop";
const CLEAR_LABEL: &str = "Clear";

/// Per-window context of the panel, owned by the GUI thread's stack frame.
pub(crate) struct PanelCtx {
    shared: Arc<OverlayShared>,
    ui: RefCell<PanelUi>,
}

impl PanelCtx {
    pub(crate) fn new(shared: Arc<OverlayShared>) -> Self {
        Self {
            shared,
            ui: RefCell::new(PanelUi::default()),
        }
    }
}

/// Cached fonts for one `(font_scale, dpi)` pair.
struct FontSet {
    body: GdiObjGuard,
    strong: GdiObjGuard,
    tag: GdiObjGuard,
    scale_bits: u32,
    dpi: u32,
    body_line_h: i32,
    tag_line_h: i32,
}

/// Cached brushes for one `(bg_rgb, text_rgb)` pair.
struct BrushSet {
    bg: GdiObjGuard,
    field: GdiObjGuard,
    bg_rgb: u32,
    text_rgb: u32,
    field_rgb: u32,
}

struct BubbleContent {
    accent: u32,
    lines: Vec<String>,
}

#[derive(Default)]
struct PanelContent {
    accent: u32,
    headline: String,
    badge: String,
    badge_rgb: u32,
    bubbles: Vec<BubbleContent>,
}

#[derive(Default)]
struct PanelUi {
    /// `true` while the panel is open (opened from the status capsule); hidden otherwise.
    open: bool,
    editing: bool,
    edit: HWND,
    stop: HWND,
    clear: HWND,
    fonts: Option<FontSet>,
    brushes: Option<BrushSet>,
    style: PanelStyle,
    applied_opacity: Option<u8>,
    layout: PanelLayout,
    content: PanelContent,
    pad: i32,
    user_moved: bool,
    dragging: bool,
    /// Borrowed foreground window, validated at restore time. Windows owns this HWND.
    prior_foreground: HWND,
}

/// Everything the panel needs from the shared state for one refresh.
struct PanelSnapshot {
    hud_state: AgentRunState,
    headline: String,
    latency_ms: Option<u32>,
    badge: Option<String>,
    texts: [Option<String>; 3],
    speech_ttl: Option<u32>,
    style: PanelStyle,
    reanchor: bool,
}

/// Window geometry and side effects computed under the `RefCell` borrow, applied afterwards
/// (so re-entrant messages sent by `SetWindowPos` / `MoveWindow` never hit a held borrow).
struct PlacementPlan {
    x: i32,
    y: i32,
    w: i32,
    h: i32,
    edit_hwnd: HWND,
    stop_hwnd: HWND,
    clear_hwnd: HWND,
    edit: PxRect,
    stop: PxRect,
    clear: PxRect,
    opacity: Option<u8>,
    new_body_font: Option<HGDIOBJ>,
    /// Kept alive until the edit control has been switched to the new font.
    retired_fonts: Option<FontSet>,
}

fn lresult(v: u32) -> LRESULT {
    LRESULT(isize::try_from(v).unwrap_or(0))
}

/// Sign-extend the low 16 bits (`GET_X_LPARAM` semantics).
fn signed_word(v: u32) -> i32 {
    i32::from(i16::from_ne_bytes((v as u16).to_ne_bytes()))
}

fn wide(text: &str) -> Vec<u16> {
    text.encode_utf16().collect()
}

fn line_height(hdc: HDC, font: &GdiObjGuard, fallback_px: i32) -> i32 {
    let _sel = SelectRestore::select(hdc, font.0);
    let mut tm = TEXTMETRICW::default();
    // SAFETY: `hdc` is a live DC owned by the caller on this thread; `tm` is a valid out-pointer.
    let ok = unsafe { GetTextMetricsW(hdc, &mut tm) }.as_bool();
    if ok && tm.tmHeight > 0 {
        tm.tmHeight + tm.tmExternalLeading
    } else {
        fallback_px + fallback_px / 3
    }
}

fn text_width(hdc: HDC, text: &str) -> i32 {
    if text.is_empty() {
        return 0;
    }
    let buf = wide(text);
    let mut sz = SIZE::default();
    // SAFETY: Measures with the font currently selected into the caller's live DC; `buf` and
    // `sz` are valid for the duration of the call.
    let ok = unsafe { GetTextExtentPoint32W(hdc, &buf, &mut sz) }.as_bool();
    if ok {
        sz.cx
    } else {
        0
    }
}

impl FontSet {
    fn create(hdc: HDC, font_scale: f32, dpi: u32) -> Self {
        let body_px = scaled_font_px(BODY_FONT_DIP - 3.0, font_scale, dpi);
        let tag_px = scaled_font_px(TAG_FONT_DIP - 1.0, font_scale, dpi);
        let body = make_font(body_px, FW_NORMAL, true);
        let strong = make_font(body_px, FW_SEMIBOLD, true);
        let tag = make_font(tag_px, FW_BOLD, true);
        let body_line_h = line_height(hdc, &body, body_px);
        let tag_line_h = line_height(hdc, &tag, tag_px);
        Self {
            body,
            strong,
            tag,
            scale_bits: font_scale.to_bits(),
            dpi,
            body_line_h,
            tag_line_h,
        }
    }

    fn matches(&self, font_scale: f32, dpi: u32) -> bool {
        self.scale_bits == font_scale.to_bits() && self.dpi == dpi
    }
}

fn solid_brush(rgb: u32) -> GdiObjGuard {
    // SAFETY: Creates a GDI brush that is immediately owned by `GdiObjGuard`.
    GdiObjGuard(HGDIOBJ(unsafe { CreateSolidBrush(rgb_to_colorref(rgb)) }.0))
}

fn solid_pen(rgb: u32, width: i32) -> GdiObjGuard {
    // SAFETY: Creates a GDI pen that is immediately owned by `GdiObjGuard`.
    GdiObjGuard(HGDIOBJ(
        unsafe { CreatePen(PS_SOLID, width.max(1), rgb_to_colorref(rgb)) }.0,
    ))
}

impl BrushSet {
    fn create(style: &PanelStyle) -> Self {
        let field_rgb = mix_rgb(style.bg_rgb, style.text_rgb, 0.10);
        Self {
            bg: solid_brush(style.bg_rgb),
            field: solid_brush(field_rgb),
            bg_rgb: style.bg_rgb,
            text_rgb: style.text_rgb,
            field_rgb,
        }
    }

    const fn matches(&self, style: &PanelStyle) -> bool {
        self.bg_rgb == style.bg_rgb && self.text_rgb == style.text_rgb
    }
}

/// Work area of the monitor the panel is currently on (primary-screen fallback).
fn work_area_for(hwnd: HWND) -> PxRect {
    let mut mi = MONITORINFO {
        cbSize: u32::try_from(std::mem::size_of::<MONITORINFO>()).unwrap_or(40),
        ..Default::default()
    };
    // SAFETY: `hwnd` is a live window of this thread; `mi` is a properly sized out-struct.
    let ok = unsafe {
        let monitor = MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST);
        GetMonitorInfoW(monitor, &mut mi).as_bool()
    };
    if ok && mi.rcWork.right > mi.rcWork.left && mi.rcWork.bottom > mi.rcWork.top {
        PxRect::new(
            mi.rcWork.left,
            mi.rcWork.top,
            mi.rcWork.right,
            mi.rcWork.bottom,
        )
    } else {
        // SAFETY: `GetSystemMetrics` is stateless for predefined metric IDs.
        let (w, h) = unsafe { (GetSystemMetrics(SM_CXSCREEN), GetSystemMetrics(SM_CYSCREEN)) };
        PxRect::new(0, 0, w.max(1), h.max(1))
    }
}

/// Work area of the monitor containing the physical point `(x, y)`.
fn work_area_at(x: i32, y: i32) -> PxRect {
    let mut mi = MONITORINFO {
        cbSize: u32::try_from(std::mem::size_of::<MONITORINFO>()).unwrap_or(40),
        ..Default::default()
    };
    // SAFETY: Plain-value monitor lookup; `mi` is a correctly sized out-struct.
    let ok = unsafe {
        let monitor = windows::Win32::Graphics::Gdi::MonitorFromPoint(
            POINT { x, y },
            MONITOR_DEFAULTTONEAREST,
        );
        GetMonitorInfoW(monitor, &mut mi).as_bool()
    };
    if ok && mi.rcWork.right > mi.rcWork.left && mi.rcWork.bottom > mi.rcWork.top {
        PxRect::new(
            mi.rcWork.left,
            mi.rcWork.top,
            mi.rcWork.right,
            mi.rcWork.bottom,
        )
    } else {
        PxRect::new(0, 0, 1920, 1040)
    }
}

fn take_snapshot(shared: &OverlayShared) -> Option<PanelSnapshot> {
    let mut g = shared.state.lock().ok()?;
    let reanchor = std::mem::replace(&mut g.panel_reanchor, false);
    Some(PanelSnapshot {
        hud_state: g.hud_state,
        headline: g.hud_headline.clone(),
        latency_ms: g.hud_latency_ms,
        badge: g.hud_tier_badge.clone(),
        texts: [
            g.speech_user_text.clone(),
            g.speech_assistant_text.clone(),
            g.speech_action_text.clone(),
        ],
        speech_ttl: g.pending_speech_ttl_ms.take(),
        style: g.panel_style,
        reanchor,
    })
}

/// Re-read shared state, recompute fonts / layout / placement and repaint the panel.
pub(crate) fn refresh_panel(hwnd: HWND) {
    // SAFETY: Called on the panel's GUI thread; `GWLP_USERDATA` holds the live `PanelCtx`.
    let Some(ctx) = (unsafe { window_ctx::<PanelCtx>(hwnd) }) else {
        return;
    };
    let Some(snap) = take_snapshot(&ctx.shared) else {
        return;
    };
    update_timer(hwnd, TIMER_SPEECH_TTL_ID, snap.speech_ttl, 200);
    let open = ctx.ui.try_borrow().is_ok_and(|ui| ui.open);
    if !open || ctx.shared.suppress_panel.load(Ordering::Acquire) {
        // SAFETY: Hides this thread's own window.
        unsafe {
            let _ = ShowWindow(hwnd, SW_HIDE);
        }
        occupied::set_panel(None);
        return;
    }
    if let Some(plan) = rebuild_ui(hwnd, ctx, &snap) {
        apply_plan(hwnd, plan);
    }
}

fn build_content(snap: &PanelSnapshot) -> PanelContent {
    let headline = match snap.latency_ms {
        Some(ms) => format!("SkyFall \u{b7} {} ({ms} ms)", snap.headline),
        None => format!("SkyFall \u{b7} {}", snap.headline),
    };
    let badge = snap.badge.clone().unwrap_or_else(|| "Free Tier".to_owned());
    let badge_rgb = if badge.to_ascii_lowercase().contains("claude") {
        0x00C0_84FC
    } else {
        0x0038_BDF8
    };
    PanelContent {
        accent: accent_for_state(snap.hud_state),
        headline,
        badge,
        badge_rgb,
        bubbles: Vec::new(),
    }
}

fn active_message(texts: &[Option<String>; 3]) -> Option<(u32, &str)> {
    [(1, 0x0082_E1CC), (2, 0x00FC_CE85), (0, 0x009D_BFFF)]
        .into_iter()
        .find_map(|(i, color)| {
            texts[i]
                .as_deref()
                .filter(|text| !text.trim().is_empty())
                .map(|text| (color, text))
        })
}

fn rebuild_ui(hwnd: HWND, ctx: &PanelCtx, snap: &PanelSnapshot) -> Option<PlacementPlan> {
    let mut ui = ctx.ui.try_borrow_mut().ok()?;
    let style = snap.style;
    // SAFETY: Live window owned by this thread.
    let dpi = unsafe { GetDpiForWindow(hwnd) };
    // SAFETY: `GetDC(hwnd)` returns this window's DC, released by `WindowDcGuard`.
    let dc = WindowDcGuard::new(Some(hwnd), unsafe { GetDC(hwnd) });
    if !dc.is_valid() {
        return None;
    }

    let mut retired_fonts = None;
    let mut new_body_font = None;
    if !ui
        .fonts
        .as_ref()
        .is_some_and(|f| f.matches(style.font_scale, dpi))
    {
        let fonts = FontSet::create(dc.hdc(), style.font_scale, dpi);
        new_body_font = Some(fonts.body.0);
        retired_fonts = ui.fonts.replace(fonts);
    }
    if !ui.brushes.as_ref().is_some_and(|b| b.matches(&style)) {
        ui.brushes = Some(BrushSet::create(&style));
    }
    let opacity = (ui.applied_opacity != Some(style.opacity)).then_some(style.opacity);
    ui.applied_opacity = Some(style.opacity);
    if snap.reanchor && !ui.dragging {
        ui.user_moved = false;
    }
    ui.style = style;

    let capsule = occupied::capsule_rect();
    let work = capsule.map_or_else(
        || work_area_for(hwnd),
        |c| work_area_at(c.x + c.width / 2, c.y + c.height / 2),
    );
    let fonts = ui.fonts.as_ref()?;
    let pad = dip_to_px(4.0 + 2.0 * style.font_scale, dpi);
    let gap = dip_to_px(4.0, dpi);
    let (stop_w, clear_w) = {
        let _sel = SelectRestore::select(dc.hdc(), fonts.tag.0);
        (
            text_width(dc.hdc(), STOP_LABEL) + 2 * pad,
            text_width(dc.hdc(), CLEAR_LABEL) + 2 * pad,
        )
    };
    let metrics = LayoutMetrics {
        width: panel_width_px(style.font_scale, dpi, work.width()),
        pad,
        gap,
        body_line_h: fonts.body_line_h,
        tag_line_h: fonts.tag_line_h,
        stop_w,
        clear_w,
    };

    let mut content = build_content(snap);
    {
        let _sel = SelectRestore::select(dc.hdc(), fonts.body.0);
        let mut measure = |s: &str| text_width(dc.hdc(), s);
        let max_w = bubble_text_width(&metrics);
        // Only one message is visible. A completed answer replaces its prompt.
        if let Some((accent, text)) = active_message(&snap.texts) {
            let clipped = truncate_chars(text, MAX_BUBBLE_CHARS);
            let lines = wrap_text(&clipped, max_w, usize::from(style.max_lines), &mut measure);
            if !lines.is_empty() {
                content.bubbles.push(BubbleContent { accent, lines });
            }
        }
    }
    let (layout, margin) = layout_content(
        &mut content,
        snap,
        ui.editing,
        &metrics,
        fonts,
        dc.hdc(),
        work.height(),
    );
    content.bubbles.truncate(layout.bubbles.len());

    let (w, h) = (layout.width, layout.height);
    let (x, y) = if ui.user_moved || ui.dragging {
        let mut rc = RECT::default();
        // SAFETY: Live window owned by this thread; `rc` is a valid out-pointer.
        let _ = unsafe { GetWindowRect(hwnd, &mut rc) };
        clamp_into_work(rc.left, rc.top, w, h, work)
    } else if let Some(cap) = capsule {
        // Opens directly below the status capsule.
        let (ox, oy) = panel_origin_below(
            &FRect::from_xywh(
                cap.x as f32,
                cap.y as f32,
                cap.width as f32,
                cap.height as f32,
            ),
            w as f32,
            h as f32,
            dpi as f32 / 96.0,
            &FRect::new(
                work.left as f32,
                work.top as f32,
                work.right as f32,
                work.bottom as f32,
            ),
        );
        (ox as i32, oy as i32)
    } else {
        anchor_position(style.anchor, work, w, h, margin)
    };

    let plan = PlacementPlan {
        x,
        y,
        w,
        h,
        edit_hwnd: ui.edit,
        stop_hwnd: ui.stop,
        clear_hwnd: ui.clear,
        edit: layout.edit,
        stop: layout.stop,
        clear: layout.clear,
        opacity,
        new_body_font,
        retired_fonts,
    };
    ui.layout = layout;
    ui.content = content;
    ui.pad = pad;

    Some(plan)
}

fn layout_content(
    content: &mut PanelContent,
    snap: &PanelSnapshot,
    editing: bool,
    metrics: &LayoutMetrics,
    fonts: &FontSet,
    hdc: HDC,
    height: i32,
) -> (PanelLayout, i32) {
    let dpi = fonts.dpi;
    let compact = !editing
        && matches!(
            snap.hud_state,
            AgentRunState::Listening | AgentRunState::Idle | AgentRunState::Acting
        )
        && content.bubbles.first().is_none_or(|b| b.lines.len() == 1);
    let margin = dip_to_px(if compact { 3.0 } else { ANCHOR_MARGIN_DIP }, dpi);
    let counts: Vec<usize> = content.bubbles.iter().map(|b| b.lines.len()).collect();
    let layout = if compact {
        content.headline =
            if snap.hud_state == AgentRunState::Acting || snap.headline == "Hearing you" {
                snap.headline.clone()
            } else {
                content
                    .bubbles
                    .first()
                    .map_or_else(|| snap.headline.clone(), |b| b.lines[0].clone())
            };
        let _sel = SelectRestore::select(hdc, fonts.strong.0);
        compact_layout(text_width(hdc, &content.headline), metrics, dpi)
    } else {
        compute_panel_layout(metrics, &counts, height - 2 * margin)
    };
    (layout, margin)
}

fn compact_layout(text: i32, m: &LayoutMetrics, dpi: u32) -> PanelLayout {
    let h = dip_to_px(34.0, dpi).max(m.body_line_h + 2 * m.pad);
    let w = (text + 2 * h + m.pad).max(4 * h).min(m.width);
    let edge = h / 6;
    let hidden = PxRect::new(-2, -2, -1, -1);
    PanelLayout {
        width: w,
        height: h,
        header: PxRect::new(0, 0, h, h),
        field: PxRect::new(h, 0, w - h, h),
        stop: PxRect::new(w - h + edge, edge, w - edge, h - edge),
        edit: hidden,
        clear: hidden,
        bubbles: Vec::new(),
    }
}

fn move_child(child: HWND, r: PxRect) {
    if child.is_invalid() {
        return;
    }
    // SAFETY: `child` is a live child control of the panel on this GUI thread.
    unsafe {
        let _ = MoveWindow(
            child,
            r.left,
            r.top,
            r.width().max(1),
            r.height().max(1),
            true,
        );
        let _ = InvalidateRect(child, None, false);
    }
}

fn apply_plan(hwnd: HWND, plan: PlacementPlan) {
    // SAFETY: All HWNDs belong to this GUI thread; no `RefCell` borrow is held here, so messages
    // sent synchronously by these calls can safely re-enter the window procedures.
    unsafe {
        if let Some(alpha) = plan.opacity {
            let _ = SetLayeredWindowAttributes(
                hwnd,
                COLORREF(0x00FF_01FE),
                alpha,
                LWA_ALPHA | LWA_COLORKEY,
            );
        }
        if let Some(font) = plan.new_body_font {
            if !plan.edit_hwnd.is_invalid() {
                let _ = SendMessageW(
                    plan.edit_hwnd,
                    WM_SETFONT,
                    WPARAM(font.0 as usize),
                    LPARAM(1),
                );
            }
        }
    }
    // The edit control now references the new font, so the old set can be deleted.
    drop(plan.retired_fonts);
    // SAFETY: Repositions this thread's own top-level window without activating it.
    unsafe {
        let _ = SetWindowPos(
            hwnd,
            HWND_TOPMOST,
            plan.x,
            plan.y,
            plan.w,
            plan.h,
            SWP_NOACTIVATE,
        );
    }
    occupied::set_panel(Some(skyfall_proto::RectPx::new(
        plan.x, plan.y, plan.w, plan.h,
    )));
    move_child(plan.edit_hwnd, plan.edit);
    move_child(plan.stop_hwnd, plan.stop);
    move_child(plan.clear_hwnd, plan.clear);
    // SAFETY: Invalidates / shows this thread's own window without activating it.
    unsafe {
        let _ = InvalidateRect(hwnd, None, false);
        if !IsWindowVisible(hwnd).as_bool() {
            let _ = ShowWindow(hwnd, SW_SHOWNOACTIVATE);
        }
    }
}

fn draw_text(hdc: HDC, text: &str, r: PxRect, flags: DRAW_TEXT_FORMAT, rgb: u32) {
    if text.is_empty() || r.width() <= 0 || r.height() <= 0 {
        return;
    }
    let mut buf = wide(text);
    let mut rc = to_rect(r);
    // SAFETY: Draws into the caller's live (memory) DC; `buf` and `rc` live for the call.
    unsafe {
        let _ = SetTextColor(hdc, rgb_to_colorref(rgb));
        let _ = DrawTextW(hdc, &mut buf, &mut rc, flags | DT_NOPREFIX);
    }
}

fn fill_rect(hdc: HDC, r: PxRect, brush: HGDIOBJ) {
    let rc = to_rect(r);
    // SAFETY: Live DC and brush owned by the caller; `rc` is on the stack.
    unsafe {
        let _ = FillRect(hdc, &rc, HBRUSH(brush.0));
    }
}

fn round_rect(hdc: HDC, r: PxRect, radius: i32, fill_rgb: u32, border_rgb: u32) {
    let brush = solid_brush(fill_rgb);
    let pen = solid_pen(border_rgb, 1);
    if !brush.is_valid() || !pen.is_valid() {
        return;
    }
    let _sel_b = SelectRestore::select(hdc, brush.0);
    let _sel_p = SelectRestore::select(hdc, pen.0);
    // SAFETY: Draws on the caller's live DC with the pen/brush selected above (restored by the
    // `SelectRestore` guards before the owning guards delete them).
    unsafe {
        let _ = RoundRect(
            hdc,
            r.left,
            r.top,
            r.right,
            r.bottom,
            radius * 2,
            radius * 2,
        );
    }
}

fn draw_header(hdc: HDC, ui: &PanelUi, fonts: &FontSet) {
    let header = ui.layout.header;
    let pad = ui.pad;
    let content = &ui.content;
    let dot = (fonts.tag_line_h * 3 / 5).max(6);
    let dot_top = header.top + (header.height() - dot) / 2;
    let dot_rect = PxRect::new(
        header.left + pad,
        dot_top,
        header.left + pad + dot,
        dot_top + dot,
    );
    {
        let brush = solid_brush(content.accent);
        let _sel_b = SelectRestore::select(hdc, brush.0);
        // SAFETY: `GetStockObject` returns a shared stock pen that must not be deleted; it is only
        // selected (and restored) here.
        let _sel_p = SelectRestore::select(hdc, unsafe { GetStockObject(NULL_PEN) });
        // SAFETY: Draws on the caller's live DC with the objects selected above.
        unsafe {
            let _ = Ellipse(
                hdc,
                dot_rect.left,
                dot_rect.top,
                dot_rect.right,
                dot_rect.bottom,
            );
        }
    }
    let badge_w = {
        let _sel = SelectRestore::select(hdc, fonts.tag.0);
        let bw = text_width(hdc, &content.badge).min(header.width() / 3);
        let badge_rect = PxRect::new(
            header.right - pad - bw,
            header.top,
            header.right - pad,
            header.bottom,
        );
        draw_text(
            hdc,
            &content.badge,
            badge_rect,
            DT_RIGHT | DT_VCENTER | DT_SINGLELINE | DT_END_ELLIPSIS,
            content.badge_rgb,
        );
        bw
    };
    let _sel = SelectRestore::select(hdc, fonts.strong.0);
    let headline_rect = PxRect::new(
        dot_rect.right + pad,
        header.top,
        header.right - 2 * pad - badge_w,
        header.bottom,
    );
    draw_text(
        hdc,
        &content.headline,
        headline_rect,
        DT_LEFT | DT_VCENTER | DT_SINGLELINE | DT_END_ELLIPSIS,
        ui.style.text_rgb,
    );
}

fn draw_bubbles(hdc: HDC, ui: &PanelUi, fonts: &FontSet) {
    let style = &ui.style;
    let radius = (ui.pad * 3 / 4).max(4);
    for (lay, bubble) in ui.layout.bubbles.iter().zip(ui.content.bubbles.iter()) {
        let line = solid_brush(bubble.accent);
        let rail = PxRect::new(
            lay.card.left,
            lay.card.top + 2,
            lay.card.left + radius / 2,
            lay.card.bottom - 2,
        );
        fill_rect(hdc, rail, line.0);
        let _sel = SelectRestore::select(hdc, fonts.body.0);
        let mut top = lay.text.top;
        for line in bubble.lines.iter().take(lay.lines) {
            let r = PxRect::new(lay.text.left, top, lay.text.right, top + fonts.body_line_h);
            draw_text(hdc, line, r, DT_LEFT | DT_SINGLELINE, style.text_rgb);
            top += fonts.body_line_h;
        }
    }
}

fn draw_panel_contents(
    hdc: HDC,
    ui: &PanelUi,
    fonts: &FontSet,
    brushes: &BrushSet,
    w: i32,
    h: i32,
) {
    let full = PxRect::new(0, 0, w, h);
    if ui.layout.edit.left < 0 {
        fill_rect(hdc, full, solid_brush(0x00FE_01FF).0);
        let bg = ui.style.bg_rgb;
        round_rect(hdc, full, h / 2, bg, mix_rgb(bg, ui.style.text_rgb, 0.17));
        for (inset, color) in [
            (10, 0x00D8_F5FF),
            (17, 0x008F_E8FF),
            (23, 0x003E_CAFF),
            (30, 0x0027_82FC),
        ] {
            let p = h * inset / 100;
            round_rect(hdc, PxRect::new(p, p, h - p, h - p), h / 2, color, color);
        }
        let radius = h / 10;
        let center = h / 2;
        let white = solid_brush(0x00FF_FFFF);
        for offset in -radius..=radius {
            let y = center + offset;
            fill_rect(
                hdc,
                PxRect::new(center - offset.abs(), y, center + offset.abs() + 1, y + 1),
                white.0,
            );
        }
        let _sel = SelectRestore::select(hdc, fonts.strong.0);
        // SAFETY: The caller holds the live backbuffer DC on this panel thread.
        unsafe {
            let _ = SetBkMode(hdc, TRANSPARENT);
        }
        draw_text(
            hdc,
            &ui.content.headline,
            ui.layout.field,
            DT_SINGLELINE | DT_VCENTER | DT_CENTER | DT_END_ELLIPSIS,
            ui.style.text_rgb,
        );
        return;
    }
    fill_rect(hdc, full, brushes.bg.0);
    let border = solid_brush(mix_rgb(ui.style.bg_rgb, ui.style.text_rgb, 0.16));
    for edge in [
        PxRect::new(0, 0, w, 1),
        PxRect::new(0, h - 1, w, h),
        PxRect::new(0, 0, 1, h),
        PxRect::new(w - 1, 0, w, h),
    ] {
        fill_rect(hdc, edge, border.0);
    }
    // SAFETY: Live memory DC owned by the caller.
    unsafe {
        let _ = SetBkMode(hdc, TRANSPARENT);
    }
    draw_header(hdc, ui, fonts);
    draw_bubbles(hdc, ui, fonts);
    round_rect(
        hdc,
        ui.layout.field,
        ui.pad.max(4),
        brushes.field_rgb,
        mix_rgb(ui.style.bg_rgb, ui.style.text_rgb, 0.15),
    );
}

fn paint_panel(hwnd: HWND) {
    let Some(pg) = PaintGuard::begin(hwnd) else {
        return;
    };
    // SAFETY: Called on the panel's GUI thread; `GWLP_USERDATA` holds the live `PanelCtx`.
    let Some(ctx) = (unsafe { window_ctx::<PanelCtx>(hwnd) }) else {
        return;
    };
    let Ok(ui) = ctx.ui.try_borrow() else {
        return;
    };
    let (Some(fonts), Some(brushes)) = (ui.fonts.as_ref(), ui.brushes.as_ref()) else {
        return;
    };
    let mut rc = RECT::default();
    // SAFETY: Live window owned by this thread; `rc` is a valid out-pointer.
    if unsafe { windows::Win32::UI::WindowsAndMessaging::GetClientRect(hwnd, &mut rc) }.is_err() {
        return;
    }
    let (w, h) = (rc.right - rc.left, rc.bottom - rc.top);
    if w <= 0 || h <= 0 {
        return;
    }
    // SAFETY: Creates a memory DC compatible with the paint DC, owned by `MemDcGuard`.
    let mem = MemDcGuard(unsafe { CreateCompatibleDC(pg.hdc()) });
    // SAFETY: Creates an offscreen bitmap owned by `GdiObjGuard` (declared after `mem`, so it is
    // deleted before the DC, and deselected by the inner `SelectRestore` before both).
    let bmp = GdiObjGuard(HGDIOBJ(unsafe { CreateCompatibleBitmap(pg.hdc(), w, h) }.0));
    if mem.0.is_invalid() || !bmp.is_valid() {
        return;
    }
    {
        let _sel = SelectRestore::select(mem.0, bmp.0);
        draw_panel_contents(mem.0, &ui, fonts, brushes, w, h);
        // SAFETY: Copies the finished back buffer to the paint DC; both DCs are live.
        unsafe {
            let _ = BitBlt(pg.hdc(), 0, 0, w, h, mem.0, 0, 0, SRCCOPY);
        }
    }
}

fn draw_button(ctx: &PanelCtx, dis: &DRAWITEMSTRUCT) -> bool {
    let Ok(ui) = ctx.ui.try_borrow() else {
        return false;
    };
    let (Some(fonts), Some(brushes)) = (ui.fonts.as_ref(), ui.brushes.as_ref()) else {
        return false;
    };
    let style = &ui.style;
    let (base, label) = match dis.CtlID as usize {
        ID_STOP => (STOP_RGB, STOP_LABEL),
        ID_CLEAR => (mix_rgb(style.bg_rgb, style.text_rgb, 0.09), CLEAR_LABEL),
        _ => return false,
    };
    let pressed = (dis.itemState.0 & ODS_SELECTED.0) != 0;
    let fill = if pressed {
        mix_rgb(base, 0, 0.30)
    } else {
        base
    };
    let r = PxRect::new(
        dis.rcItem.left,
        dis.rcItem.top,
        dis.rcItem.right,
        dis.rcItem.bottom,
    );
    let hdc = dis.hDC;
    fill_rect(hdc, r, brushes.bg.0);
    if ui.layout.edit.left < 0 && dis.CtlID as usize == ID_STOP {
        let d = r.width();
        let black = if pressed { 0x0043_4851 } else { 0x0015_171B };
        round_rect(hdc, r, d / 2, black, black);
        let p = d / 3;
        fill_rect(
            hdc,
            PxRect::new(p, p, d - p, d - p),
            solid_brush(0x00FF_FFFF).0,
        );
        return true;
    }
    round_rect(
        hdc,
        r,
        ui.pad.max(4),
        fill,
        mix_rgb(fill, style.text_rgb, 0.25),
    );
    // SAFETY: `dis.hDC` is the live DC supplied by the button for this `WM_DRAWITEM`.
    unsafe {
        let _ = SetBkMode(hdc, TRANSPARENT);
    }
    let _sel = SelectRestore::select(hdc, fonts.tag.0);
    draw_text(
        hdc,
        label,
        r,
        DT_CENTER | DT_VCENTER | DT_SINGLELINE,
        readable_text_on(fill),
    );
    true
}

fn submit_text(hwnd: HWND, ctx: &PanelCtx) {
    if ctx.shared.busy.load(Ordering::Acquire) {
        return;
    }
    let Ok(edit) = ctx.ui.try_borrow().map(|u| u.edit) else {
        return;
    };
    if edit.is_invalid() {
        return;
    }
    // SAFETY: `edit` is the panel's live edit child on this GUI thread; the buffer is sized
    // from `GetWindowTextLengthW` plus the terminator.
    let text = unsafe {
        let len = usize::try_from(GetWindowTextLengthW(edit)).unwrap_or(0);
        if len == 0 {
            return;
        }
        let mut buf = vec![0u16; len + 1];
        let copied = usize::try_from(GetWindowTextW(edit, &mut buf)).unwrap_or(0);
        let _ = SetWindowTextW(edit, w!(""));
        String::from_utf16_lossy(&buf[..copied.min(len)])
    };
    let trimmed = text.trim();
    if trimmed.is_empty() {
        return;
    }
    let clipped: String = trimmed.chars().take(MAX_INPUT_CHARS).collect();
    // Hide the panel and give the foreground back before the daemon sees the text.
    close_panel(hwnd, ctx, true);
    ctx.shared
        .emit(SafetyInterrupt::PanelTextSubmitted { text: clipped });
}

/// Open the panel below the capsule and move keyboard focus to its text box.
///
/// Only called in response to a physical click on the capsule, so this process owns the last
/// input event and may take the foreground. `GetForegroundWindow()` is saved so focus can be
/// handed back on Enter / Esc.
fn open_panel(hwnd: HWND, ctx: &PanelCtx) {
    if ctx.shared.busy.load(Ordering::Acquire) {
        return;
    }
    let Ok(mut ui) = ctx.ui.try_borrow_mut() else {
        return;
    };
    if ui.open {
        return;
    }
    // SAFETY: Reads the foreground window handle; no ownership is transferred.
    let previous = unsafe { GetForegroundWindow() };
    ui.prior_foreground = if previous == hwnd {
        HWND::default()
    } else {
        previous
    };
    ui.open = true;
    ui.editing = true;
    ui.user_moved = false;
    let edit = ui.edit;
    drop(ui);
    refresh_panel(hwnd);
    // SAFETY: Drops `WS_EX_NOACTIVATE` only while open so the user can type; it is restored in
    // `close_panel`. `SetForegroundWindow` / `SetFocus` act on this thread's own live windows.
    unsafe {
        let ex = GetWindowLongPtrW(hwnd, GWL_EXSTYLE);
        SetWindowLongPtrW(hwnd, GWL_EXSTYLE, ex & !(WS_EX_NOACTIVATE.0 as isize));
        let _ = SetForegroundWindow(hwnd);
        if !edit.is_invalid() {
            let _ = SetFocus(edit);
        }
    }
}

/// Hide the panel; when `restore_focus` the previously focused window gets the foreground back.
fn close_panel(hwnd: HWND, ctx: &PanelCtx, restore_focus: bool) {
    let previous = {
        let Ok(mut ui) = ctx.ui.try_borrow_mut() else {
            return;
        };
        if !ui.open {
            return;
        }
        ui.open = false;
        ui.editing = false;
        std::mem::take(&mut ui.prior_foreground)
    };
    // SAFETY: Restores `WS_EX_NOACTIVATE`, hides this thread's own window, and (only while we
    // still hold the foreground) hands it back to the borrowed previous HWND, which Windows
    // validates.
    unsafe {
        let ex = GetWindowLongPtrW(hwnd, GWL_EXSTYLE);
        SetWindowLongPtrW(hwnd, GWL_EXSTYLE, ex | WS_EX_NOACTIVATE.0 as isize);
        let had_focus = GetForegroundWindow() == hwnd;
        let _ = ShowWindow(hwnd, SW_HIDE);
        if restore_focus && had_focus && !previous.is_invalid() {
            let _ = SetForegroundWindow(previous);
        }
    }
    occupied::set_panel(None);
}

fn handle_mouse_activate(hwnd: HWND, ctx: &PanelCtx) -> LRESULT {
    if input_origin().originId == IMO_INJECTED {
        return lresult(MA_NOACTIVATEANDEAT);
    }
    if ctx.shared.busy.load(Ordering::Acquire) {
        return lresult(MA_NOACTIVATE);
    }
    // SAFETY: Reads the cursor position of the message being processed on this thread.
    let pos = unsafe { GetMessagePos() };
    let mut pt = POINT {
        x: signed_word(pos),
        y: signed_word(pos >> 16),
    };
    // SAFETY: Live window owned by this thread; `pt` is a valid in/out pointer.
    let _ = unsafe { ScreenToClient(hwnd, &mut pt) };
    let target = ctx
        .ui
        .try_borrow()
        .ok()
        .and_then(|ui| ui.layout.field.contains(pt.x, pt.y).then_some(ui.edit));
    match target {
        Some(edit) if !edit.is_invalid() => {
            if let Ok(mut ui) = ctx.ui.try_borrow_mut() {
                ui.editing = true;
            }
            refresh_panel(hwnd);
            // SAFETY: The user physically clicked into our edit box (this process received the
            // last input event), so taking foreground + focus here is permitted and intended.
            unsafe {
                let previous = GetForegroundWindow();
                if previous != hwnd {
                    if let Ok(mut ui) = ctx.ui.try_borrow_mut() {
                        ui.prior_foreground = previous;
                    }
                }
                let _ = SetForegroundWindow(hwnd);
                let _ = SetFocus(edit);
            }
            lresult(MA_ACTIVATE)
        }
        _ => lresult(MA_NOACTIVATE),
    }
}

fn handle_hit_test(hwnd: HWND, ctx: &PanelCtx, w_param: WPARAM, l_param: LPARAM) -> LRESULT {
    // SAFETY: Default hit-testing for this thread's own window.
    let hit = unsafe { DefWindowProcW(hwnd, WM_NCHITTEST, w_param, l_param) };
    if hit != lresult(HTCLIENT) {
        return hit;
    }
    let raw = l_param.0 as u32;
    let mut pt = POINT {
        x: signed_word(raw),
        y: signed_word(raw >> 16),
    };
    // SAFETY: Live window owned by this thread; `pt` is a valid in/out pointer.
    let _ = unsafe { ScreenToClient(hwnd, &mut pt) };
    let in_header = ctx
        .ui
        .try_borrow()
        .is_ok_and(|ui| ui.layout.header.contains(pt.x, pt.y));
    if in_header {
        lresult(HTCAPTION)
    } else {
        hit
    }
}

fn handle_speech_timer(hwnd: HWND, ctx: &PanelCtx) {
    // SAFETY: Timer owned by this window on its GUI thread.
    unsafe {
        let _ = KillTimer(hwnd, TIMER_SPEECH_TTL_ID);
    }
    if let Ok(mut g) = ctx.shared.state.lock() {
        g.speech_user_text = None;
        g.speech_assistant_text = None;
        g.speech_action_text = None;
    }
    refresh_panel(hwnd);
}

fn handle_dpi_changed(hwnd: HWND, ctx: &PanelCtx, l_param: LPARAM) {
    let dragging = ctx.ui.try_borrow().is_ok_and(|ui| ui.dragging);
    let suggested = l_param.0 as *const RECT;
    // A DPI change in the middle of a user drag must not re-anchor the window under the pointer.
    if !suggested.is_null() && !dragging {
        // SAFETY: For `WM_DPICHANGED`, `l_param` points to a valid suggested `RECT` for the
        // duration of the message; the window belongs to this thread.
        unsafe {
            let r = *suggested;
            let _ = SetWindowPos(
                hwnd,
                HWND::default(),
                r.left,
                r.top,
                (r.right - r.left).max(1),
                (r.bottom - r.top).max(1),
                SWP_NOZORDER | SWP_NOACTIVATE,
            );
        }
    }
    refresh_panel(hwnd);
}

impl PanelUi {
    fn begin_drag(&mut self) {
        self.dragging = true;
        self.user_moved = true;
    }
}

fn handle_command(ctx: &PanelCtx, w_param: WPARAM, l_param: LPARAM) {
    let child = HWND(l_param.0 as *mut _);
    if child.is_invalid() || PHYSICAL_RELEASE.get() != child {
        return;
    }
    let id = w_param.0 & 0xFFFF;
    let code = (w_param.0 >> 16) & 0xFFFF;
    if code != BN_CLICKED as usize {
        return;
    }
    match id {
        ID_STOP => ctx.shared.emit(SafetyInterrupt::PanelStop),
        ID_CLEAR => ctx.shared.emit(SafetyInterrupt::PanelClearMarks),
        _ => {}
    }
}

fn handle_ctl_color_edit(ctx: &PanelCtx, w_param: WPARAM) -> Option<LRESULT> {
    let ui = ctx.ui.try_borrow().ok()?;
    let brushes = ui.brushes.as_ref()?;
    let hdc = HDC(w_param.0 as *mut _);
    // SAFETY: `w_param` is the edit control's live DC for this `WM_CTLCOLOREDIT` message.
    unsafe {
        let _ = SetTextColor(hdc, rgb_to_colorref(ui.style.text_rgb));
        let _ = SetBkColor(hdc, rgb_to_colorref(brushes.field_rgb));
    }
    Some(LRESULT(brushes.field.0 .0 as isize))
}

unsafe extern "system" fn panel_wnd_proc(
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
    // SAFETY: On the owning GUI thread; `GWLP_USERDATA` is 0 or the live `PanelCtx`.
    let Some(ctx) = (unsafe { window_ctx::<PanelCtx>(hwnd) }) else {
        // SAFETY: Default Win32 processing.
        return unsafe { DefWindowProcW(hwnd, msg, w_param, l_param) };
    };
    match msg {
        windows::Win32::UI::WindowsAndMessaging::WM_ACTIVATE
            if w_param.0.trailing_zeros() >= 16 =>
        {
            // Losing activation (the user clicked elsewhere) dismisses the typed-input panel.
            close_panel(hwnd, ctx, false);
            // SAFETY: Default activation handling for the live HWND and original message on its GUI thread.
            unsafe { DefWindowProcW(hwnd, msg, w_param, l_param) }
        }
        WM_APP_PANEL_TOGGLE => {
            let open = ctx.ui.try_borrow().is_ok_and(|ui| ui.open);
            if open {
                close_panel(hwnd, ctx, true);
            } else {
                open_panel(hwnd, ctx);
            }
            LRESULT(0)
        }
        crate::capsule::WM_APP_BUSY => {
            crate::capsule::set_click_through(hwnd, ctx.shared.busy.load(Ordering::Acquire));
            LRESULT(0)
        }
        WM_APP_PANEL_REFRESH | WM_DISPLAYCHANGE | WM_SETTINGCHANGE => {
            refresh_panel(hwnd);
            LRESULT(0)
        }

        WM_TIMER if w_param.0 == TIMER_SPEECH_TTL_ID => {
            handle_speech_timer(hwnd, ctx);
            LRESULT(0)
        }
        WM_DPICHANGED => {
            handle_dpi_changed(hwnd, ctx, l_param);
            LRESULT(0)
        }
        WM_NCHITTEST => handle_hit_test(hwnd, ctx, w_param, l_param),
        WM_MOUSEACTIVATE => handle_mouse_activate(hwnd, ctx),
        WM_ENTERSIZEMOVE => {
            if let Ok(mut ui) = ctx.ui.try_borrow_mut() {
                ui.begin_drag();
            }
            LRESULT(0)
        }
        WM_EXITSIZEMOVE => {
            if let Ok(mut ui) = ctx.ui.try_borrow_mut() {
                ui.dragging = false;
            }
            refresh_panel(hwnd);
            LRESULT(0)
        }
        WM_COMMAND => {
            handle_command(ctx, w_param, l_param);
            LRESULT(0)
        }
        WM_DRAWITEM => {
            // SAFETY: For `WM_DRAWITEM`, `l_param` points to a valid `DRAWITEMSTRUCT`.
            let dis = unsafe { &*(l_param.0 as *const DRAWITEMSTRUCT) };
            if draw_button(ctx, dis) {
                LRESULT(1)
            } else {
                // SAFETY: Default Win32 processing.
                unsafe { DefWindowProcW(hwnd, msg, w_param, l_param) }
            }
        }
        WM_CTLCOLOREDIT => handle_ctl_color_edit(ctx, w_param).unwrap_or_else(|| {
            // SAFETY: Default Win32 processing.
            unsafe { DefWindowProcW(hwnd, msg, w_param, l_param) }
        }),
        WM_ERASEBKGND => LRESULT(1),
        WM_PAINT => {
            paint_panel(hwnd);
            LRESULT(0)
        }
        // The panel is only destroyed by the overlay shutdown (RAII guard); ignore Alt+F4.
        WM_CLOSE => LRESULT(0),
        // SAFETY: Default Win32 processing.
        _ => unsafe { DefWindowProcW(hwnd, msg, w_param, l_param) },
    }
}

/// Read provenance in the original child input message. The parent receives a
/// nested `WM_COMMAND` from the button with no input metadata of its own.
unsafe extern "system" fn control_subclass_proc(
    hwnd: HWND,
    msg: u32,
    w_param: WPARAM,
    l_param: LPARAM,
) -> LRESULT {
    let is_enter = w_param.0 == usize::from(VK_RETURN.0);
    let input = matches!(
        msg,
        WM_KEYDOWN | WM_KEYUP | WM_CHAR | WM_LBUTTONDOWN | WM_LBUTTONUP
    );
    let source = input.then(input_origin).map(|s| s.originId);
    let physical = source == Some(IMO_HARDWARE);
    if input && !physical && (msg != WM_CHAR || source == Some(IMO_INJECTED)) {
        return LRESULT(0);
    }
    // SAFETY: This is the GUI thread processing a live child control's own message.
    let edit = is_enter
        && usize::try_from(unsafe { windows::Win32::UI::WindowsAndMessaging::GetDlgCtrlID(hwnd) })
            .ok()
            == Some(ID_EDIT);
    if msg == WM_KEYDOWN && edit {
        if physical && (l_param.0 & (1 << 30)) == 0 {
            // SAFETY: The live edit child belongs to the panel on this GUI thread.
            // The stack-owned context remains attached until the parent is destroyed.
            unsafe {
                if let Ok(parent) = GetParent(hwnd) {
                    if let Some(ctx) = window_ctx::<PanelCtx>(parent) {
                        submit_text(parent, ctx);
                    }
                }
            }
        }
        return LRESULT(0);
    }
    if msg == WM_KEYDOWN && w_param.0 == usize::from(VK_ESCAPE.0) {
        if physical {
            // SAFETY: The live control belongs to the panel on this GUI thread.
            unsafe {
                if let Ok(parent) = GetParent(hwnd) {
                    if let Some(ctx) = window_ctx::<PanelCtx>(parent) {
                        close_panel(parent, ctx, true);
                    }
                }
            }
        }
        return LRESULT(0);
    }
    if msg == WM_CHAR && (w_param.0 == 0x0D || w_param.0 == 0x0A) {
        return LRESULT(0);
    }
    // SAFETY: `GWLP_USERDATA` of the child holds its original window procedure, stored
    // before this subclass was installed (0 only if storing failed).
    let orig = unsafe { GetWindowLongPtrW(hwnd, GWLP_USERDATA) };
    if orig == 0 {
        // SAFETY: Default Win32 processing.
        return unsafe { DefWindowProcW(hwnd, msg, w_param, l_param) };
    }
    let release = physical && matches!(msg, WM_LBUTTONUP | WM_KEYUP);
    let old = release.then(|| PHYSICAL_RELEASE.replace(hwnd));
    // SAFETY: This live control belongs to the current thread. Its non-null original
    // WNDPROC was saved from GWLP_WNDPROC before subclassing and outlives this call.
    let result = unsafe {
        let proc = std::mem::transmute::<isize, WNDPROC>(orig);
        CallWindowProcW(proc, hwnd, msg, w_param, l_param)
    };
    if let Some(previous) = old {
        PHYSICAL_RELEASE.set(previous);
    }
    result
}

fn create_child(
    parent: HWND,
    hinstance: HINSTANCE,
    class: PCWSTR,
    style: WINDOW_STYLE,
    id: usize,
) -> Result<HWND, OverlayError> {
    // SAFETY: Creates a child control of `parent` (a live window on this thread); the control is
    // destroyed automatically together with its parent.
    let hwnd = unsafe {
        CreateWindowExW(
            WINDOW_EX_STYLE(0),
            class,
            w!(""),
            WS_CHILD | WS_VISIBLE | style,
            0,
            0,
            1,
            1,
            parent,
            HMENU(id as *mut core::ffi::c_void),
            hinstance,
            None,
        )?
    };
    Ok(hwnd)
}

fn create_controls(hwnd: HWND, hinstance: HINSTANCE) -> Result<(HWND, HWND, HWND), OverlayError> {
    let edit = create_child(
        hwnd,
        hinstance,
        w!("EDIT"),
        WS_TABSTOP | WINDOW_STYLE(ES_AUTOHSCROLL as u32),
        ID_EDIT,
    )?;
    let stop = create_child(
        hwnd,
        hinstance,
        w!("BUTTON"),
        WINDOW_STYLE(BS_OWNERDRAW as u32),
        ID_STOP,
    )?;
    let clear = create_child(
        hwnd,
        hinstance,
        w!("BUTTON"),
        WINDOW_STYLE(BS_OWNERDRAW as u32),
        ID_CLEAR,
    )?;
    let mut stop_z = wide(STOP_LABEL);
    stop_z.push(0);
    let mut clear_z = wide(CLEAR_LABEL);
    clear_z.push(0);
    let subclass = control_subclass_proc as usize;
    // SAFETY: All three controls are live children on this thread. Each original procedure
    // is stored in GWLP_USERDATA before installing the subclass, so control_subclass_proc
    // always finds it. The button captions (accessible names; the buttons
    // are owner-drawn) are NUL-terminated buffers that `SetWindowTextW` copies.
    unsafe {
        let _ = SendMessageW(edit, EM_LIMITTEXT, WPARAM(MAX_INPUT_CHARS), LPARAM(0));
        // SAFETY: EM_SETCUEBANNER reads the static, NUL-terminated UTF-16 string synchronously
        // on this edit control's owner thread. No pointer to mutable state escapes.
        let _ = SendMessageW(
            edit,
            windows::Win32::UI::Controls::EM_SETCUEBANNER,
            WPARAM(0),
            LPARAM(w!("Ask SkyFall").as_ptr() as isize),
        );
        for child in [edit, stop, clear] {
            let orig = GetWindowLongPtrW(child, GWLP_WNDPROC);
            SetWindowLongPtrW(child, GWLP_USERDATA, orig);
            SetWindowLongPtrW(
                child,
                GWLP_WNDPROC,
                isize::from_ne_bytes(subclass.to_ne_bytes()),
            );
        }
        let _ = SetWindowTextW(stop, PCWSTR(stop_z.as_ptr()));
        let _ = SetWindowTextW(clear, PCWSTR(clear_z.as_ptr()));
    }
    Ok((edit, stop, clear))
}

#[test]
fn synthetic_panel_control_events_never_reach_the_sink() {
    let (tx, rx) = std::sync::mpsc::channel();
    let shared = OverlayShared::new(crate::tests::fresh_state());
    if let Ok(mut sink) = shared.event_sink.lock() {
        *sink = Some(tx);
    }
    let ctx = PanelCtx::new(Arc::new(shared));
    let button = HWND(std::ptr::dangling_mut());
    let notification = LPARAM(button.0 as isize);
    handle_command(&ctx, WPARAM(ID_STOP), notification);
    handle_command(&ctx, WPARAM(ID_CLEAR), notification);
    assert!(rx.try_recv().is_err());
    PHYSICAL_RELEASE.set(button);
    handle_command(&ctx, WPARAM(ID_STOP), notification);
    PHYSICAL_RELEASE.set(HWND::default());
    assert_eq!(rx.try_recv().ok(), Some(SafetyInterrupt::PanelStop));
}

#[test]
fn dragging_marks_panel_as_user_positioned_before_dpi_refresh() {
    let mut ui = PanelUi::default();
    ui.begin_drag();
    assert!(ui.user_moved && ui.dragging);
}

/// Create the (initially hidden) panel window and its child controls on the current thread.
///
/// The window starts as a 1×1 window at the cursor so that the first [`refresh_panel`] anchors
/// it inside the work area of the monitor containing the cursor.
pub(crate) fn create_panel_window(
    hinstance: HINSTANCE,
    ctx: &PanelCtx,
) -> Result<OwnedHwnd, OverlayError> {
    // SAFETY: Loads the shared system arrow cursor (not owned, never destroyed).
    let cursor = unsafe { LoadCursorW(None, IDC_ARROW) }.unwrap_or_default();
    let wc = WNDCLASSW {
        lpfnWndProc: Some(panel_wnd_proc),
        hInstance: hinstance,
        lpszClassName: PANEL_CLASS,
        hCursor: cursor,
        ..Default::default()
    };
    // SAFETY: `wc` references a static class name and a valid window procedure; re-registering an
    // existing class fails harmlessly.
    unsafe {
        let _ = RegisterClassW(&wc);
    }
    let mut cursor_pt = POINT::default();
    // SAFETY: `cursor_pt` is a valid out-pointer; failure leaves (0, 0) = primary monitor.
    let _ = unsafe { GetCursorPos(&mut cursor_pt) };
    let ctx_ptr: *const PanelCtx = ctx;
    // SAFETY: Creates the panel on this GUI thread; `ctx_ptr` points to a `PanelCtx` that outlives
    // the window (dropped after the returned `OwnedHwnd`).
    let hwnd = unsafe {
        CreateWindowExW(
            WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE | WS_EX_LAYERED,
            PANEL_CLASS,
            w!("SkyFall"),
            WS_POPUP | WS_CLIPCHILDREN,
            cursor_pt.x,
            cursor_pt.y,
            1,
            1,
            None,
            None,
            hinstance,
            Some(ctx_ptr.cast()),
        )?
    };
    let owned = OwnedHwnd(hwnd);
    let initial_opacity = PanelStyle::default().opacity;
    // SAFETY: `hwnd` is a live top-level window owned by this thread; the corner preference value
    // is a 4-byte enum living on the stack for the duration of the call.
    unsafe {
        SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)?;
        SetLayeredWindowAttributes(
            hwnd,
            COLORREF(0x00FF_01FE),
            initial_opacity,
            LWA_ALPHA | LWA_COLORKEY,
        )?;
        let pref = DWMWCP_ROUND;
        let _ = DwmSetWindowAttribute(
            hwnd,
            DWMWA_WINDOW_CORNER_PREFERENCE,
            (&raw const pref).cast(),
            u32::try_from(std::mem::size_of_val(&pref)).unwrap_or(4),
        );
    }
    let (edit, stop, clear) = create_controls(hwnd, hinstance)?;
    if let Ok(mut ui) = ctx.ui.try_borrow_mut() {
        ui.edit = edit;
        ui.stop = stop;
        ui.clear = clear;
        ui.applied_opacity = Some(initial_opacity);
    }
    Ok(owned)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn answer_replaces_prompt_without_stacking_cards() {
        let mut texts = [
            Some("question".to_string()),
            None,
            Some("searching".to_string()),
        ];
        assert_eq!(active_message(&texts).map(|m| m.1), Some("searching"));
        texts[1] = Some("answer".to_string());
        assert_eq!(active_message(&texts).map(|m| m.1), Some("answer"));
    }

    #[test]
    fn signed_word_sign_extends() {
        assert_eq!(signed_word(0x0000_FFFF), -1);
        assert_eq!(signed_word(0x1234_0010), 16);
        assert_eq!(signed_word(0xFFFF_8000 >> 16), -1);
        assert_eq!(signed_word(0x0000_8000), -32768);
    }

    #[test]
    fn content_headline_and_badge() {
        let snap = PanelSnapshot {
            hud_state: AgentRunState::Acting,
            headline: "Clicking Save".into(),
            latency_ms: Some(42),
            badge: Some("Claude Fallback".into()),
            texts: [None, None, None],
            speech_ttl: None,
            style: PanelStyle::default(),
            reanchor: false,
        };
        let c = build_content(&snap);
        assert_eq!(c.headline, "SkyFall \u{b7} Clicking Save (42 ms)");
        assert_eq!(c.badge_rgb, 0x00C0_84FC);
        assert_eq!(c.accent, accent_for_state(AgentRunState::Acting));
        let c2 = build_content(&PanelSnapshot {
            latency_ms: None,
            badge: None,
            ..snap
        });
        assert_eq!(c2.headline, "SkyFall \u{b7} Clicking Save");
        assert_eq!(c2.badge, "Free Tier");
    }
}
