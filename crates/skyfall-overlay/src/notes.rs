//! Skydive-style notes: one click-through, per-pixel-alpha layered window per note.
//!
//! A hidden message-only *controller* window owns every note. It receives `WM_APP_NOTES` when
//! `ShowNote` / `DismissNote` / `ClearNotes` commands were queued in the shared state, and it
//! drives a 60 Hz `WM_TIMER` **only while some note is animating** (appearing, resizing,
//! streaming, fading). When everything is at rest it kills the tick timer and, if a note has a
//! pending time-to-live, arms a single one-shot timer for that deadline, so an idle overlay
//! costs no CPU.
//!
//! Each frame is rendered with Direct2D / `DirectWrite` into a premultiplied BGRA DIB (see
//! `gfx`) and presented with `UpdateLayeredWindow`. Notes are placed once (see `note_layout`)
//! and never follow the cursor afterwards.

use std::cell::{Cell, RefCell};
use std::rc::Rc;
use std::sync::Arc;
use std::time::Instant;

use skyfall_proto::{NormRect, RectPx};
use windows::core::{w, PCWSTR};
use windows::Win32::Foundation::{HINSTANCE, HWND, LPARAM, LRESULT, POINT, WPARAM};
use windows::Win32::Graphics::Gdi::{
    GetDC, GetMonitorInfoW, MonitorFromPoint, MONITORINFO, MONITOR_DEFAULTTONEAREST,
};
use windows::Win32::UI::HiDpi::{GetDpiForMonitor, MDT_EFFECTIVE_DPI};
use windows::Win32::UI::WindowsAndMessaging::{
    CreateWindowExW, DefWindowProcW, GetCursorPos, KillTimer, RegisterClassW, SetTimer,
    SetWindowDisplayAffinity, SetWindowLongPtrW, ShowWindow, GWLP_USERDATA, HTTRANSPARENT,
    HWND_MESSAGE, MA_NOACTIVATEANDEAT, SW_SHOWNOACTIVATE, WDA_EXCLUDEFROMCAPTURE, WDA_NONE,
    WINDOW_EX_STYLE, WINDOW_STYLE, WM_APP, WM_ERASEBKGND, WM_MOUSEACTIVATE, WM_NCCREATE,
    WM_NCDESTROY, WM_NCHITTEST, WM_TIMER, WNDCLASSW, WS_EX_LAYERED, WS_EX_NOACTIVATE,
    WS_EX_TOOLWINDOW, WS_EX_TOPMOST, WS_EX_TRANSPARENT, WS_POPUP,
};

use crate::anim::NoteAnim;
use crate::gdi::{DibSurface, OwnedHwnd, WindowDcGuard};
use crate::gfx::{Gfx, WEIGHT_REGULAR};
use crate::note_layout::{
    clamp_note_text, effective_font_scale, layout_note, layout_text, line_height_px, note_font_px,
    place_at_cursor, place_beside_target, target_to_px, Anchor, FRect, NoteBox, PlaceCtx,
    DOT_DIAMETER_FACTOR, DOT_RESERVE_CHARS, MAX_LIVE_NOTES,
};
use crate::{
    occupied, present_layered, store_create_param, window_ctx, OverlayError, OverlayShared,
};

/// Posted to the controller when note commands were queued in the shared state.
pub(crate) const WM_APP_NOTES: u32 = WM_APP + 10;
/// Posted to the controller when `SetCaptureVisible` changed.
pub(crate) const WM_APP_CAPTURE: u32 = WM_APP + 12;

const CONTROLLER_CLASS: PCWSTR = w!("SkyFallOverlayControllerClass");
const NOTE_CLASS: PCWSTR = w!("SkyFallNoteWindowClass");
const TIMER_TICK: usize = 1;
const TIMER_DEADLINE: usize = 2;
/// 60 Hz frame interval.
const FRAME_MS: u32 = 16;
/// Transparent margin around the box inside the layered window (anti-aliasing slack).
const WINDOW_MARGIN_PX: f32 = 3.0;
/// Box fill opacity.
const NOTE_FILL_ALPHA: f32 = 0.92;
/// Opacity of the first visible line when the text is scrolled to its tail.
const FADED_LINE_ALPHA: f32 = 0.38;
/// Longest queue of unprocessed note commands kept before the oldest is dropped.
const MAX_PENDING_OPS: usize = 256;

/// A queued note command.
#[derive(Debug, Clone, PartialEq)]
pub(crate) enum NoteOp {
    Show {
        note_id: u32,
        text: String,
        target: Option<NormRect>,
        font_scale: f32,
        streaming: bool,
        ttl_ms: u32,
    },
    Dismiss(u32),
    Clear,
}

/// Append `op`, coalescing consecutive updates of the same note and bounding the queue.
pub(crate) fn push_note_op(queue: &mut Vec<NoteOp>, op: NoteOp) {
    if let NoteOp::Show { note_id, .. } = &op {
        if let Some(NoteOp::Show { note_id: last, .. }) = queue.last() {
            if last == note_id {
                // A newer update of the same note supersedes the previous one in the queue.
                queue.pop();
            }
        }
    }
    if matches!(op, NoteOp::Clear) {
        queue.clear();
    }
    if queue.len() >= MAX_PENDING_OPS {
        queue.remove(0);
    }
    queue.push(op);
}

struct Note {
    id: u32,
    seq: u64,
    window: OwnedHwnd,
    /// Text without trailing whitespace.
    text: String,
    base_px: f32,
    font_px: f32,
    work: FRect,
    monitor_w: f32,
    boxed: NoteBox,
    /// `true` while the layout includes the reserved streaming-dot characters.
    laid_dot: bool,
    anchor: Anchor,
    anim: NoteAnim,
    shown: bool,
    dirty: bool,
    was_animating: bool,
    /// Union of the animated and target box in screen px (what the registry reports).
    presented: Option<RectPx>,
}

#[derive(Default)]
struct NoteSet {
    notes: Vec<Note>,
    next_seq: u64,
    tick_on: bool,
    deadline_on: bool,
}

/// Controller context owned by the GUI thread's stack frame.
pub(crate) struct NotesCtx {
    shared: Arc<OverlayShared>,
    gfx: Rc<Gfx>,
    hinstance: HINSTANCE,
    epoch: Instant,
    hwnd: Cell<HWND>,
    set: RefCell<NoteSet>,
    /// Annotation, panel and capsule windows whose display affinity follows `SetCaptureVisible`.
    peers: Cell<[HWND; 3]>,
}

struct MonInfo {
    work: FRect,
    width: f32,
    height: f32,
    dpi: u32,
}

fn monitor_info_at(x: i32, y: i32) -> MonInfo {
    let mut mi = MONITORINFO {
        cbSize: u32::try_from(std::mem::size_of::<MONITORINFO>()).unwrap_or(40),
        ..Default::default()
    };
    let (mut dpi_x, mut dpi_y) = (96u32, 96u32);
    // SAFETY: `MonitorFromPoint` takes plain values; `mi` is a correctly sized out-struct and
    // `dpi_x`/`dpi_y` are valid out-pointers for the duration of the calls.
    let ok = unsafe {
        let monitor = MonitorFromPoint(POINT { x, y }, MONITOR_DEFAULTTONEAREST);
        let _ = GetDpiForMonitor(monitor, MDT_EFFECTIVE_DPI, &mut dpi_x, &mut dpi_y);
        GetMonitorInfoW(monitor, &mut mi).as_bool()
    };
    if ok {
        MonInfo {
            work: FRect::new(
                mi.rcWork.left as f32,
                mi.rcWork.top as f32,
                mi.rcWork.right as f32,
                mi.rcWork.bottom as f32,
            ),
            width: (mi.rcMonitor.right - mi.rcMonitor.left).max(1) as f32,
            height: (mi.rcMonitor.bottom - mi.rcMonitor.top).max(1) as f32,
            dpi: dpi_x.max(48),
        }
    } else {
        MonInfo {
            work: FRect::new(0.0, 0.0, 1920.0, 1040.0),
            width: 1920.0,
            height: 1080.0,
            dpi: 96,
        }
    }
}

fn affinity(visible: bool) -> windows::Win32::UI::WindowsAndMessaging::WINDOW_DISPLAY_AFFINITY {
    if visible {
        WDA_NONE
    } else {
        WDA_EXCLUDEFROMCAPTURE
    }
}

impl NotesCtx {
    pub(crate) fn new(shared: Arc<OverlayShared>, gfx: Rc<Gfx>, hinstance: HINSTANCE) -> Self {
        Self {
            shared,
            gfx,
            hinstance,
            epoch: Instant::now(),
            hwnd: Cell::new(HWND::default()),
            set: RefCell::new(NoteSet::default()),
            peers: Cell::new([HWND::default(); 3]),
        }
    }

    /// Register the windows whose capture affinity the controller keeps in sync.
    pub(crate) fn set_peers(&self, peers: [HWND; 3]) {
        self.peers.set(peers);
    }

    fn capture_visible(&self) -> bool {
        self.shared.state.lock().is_ok_and(|g| g.capture_visible)
    }

    fn now_ms(&self) -> u64 {
        u64::try_from(self.epoch.elapsed().as_millis()).unwrap_or(u64::MAX)
    }

    fn create_note_window(&self) -> Result<OwnedHwnd, OverlayError> {
        let wc = WNDCLASSW {
            lpfnWndProc: Some(note_wnd_proc),
            hInstance: self.hinstance,
            lpszClassName: NOTE_CLASS,
            ..Default::default()
        };
        // SAFETY: `wc` references a static class name and a valid window procedure; registering
        // an already registered class fails harmlessly.
        unsafe {
            let _ = RegisterClassW(&wc);
        }
        // SAFETY: Creates a hidden click-through layered popup on this GUI thread; no user data.
        let hwnd = unsafe {
            CreateWindowExW(
                WS_EX_LAYERED
                    | WS_EX_TRANSPARENT
                    | WS_EX_TOPMOST
                    | WS_EX_TOOLWINDOW
                    | WS_EX_NOACTIVATE,
                NOTE_CLASS,
                w!("SkyFall Note"),
                WS_POPUP,
                0,
                0,
                1,
                1,
                None,
                None,
                self.hinstance,
                None,
            )?
        };
        let owned = OwnedHwnd(hwnd);
        // SAFETY: `hwnd` is a live window owned by this thread.
        unsafe {
            SetWindowDisplayAffinity(hwnd, affinity(self.capture_visible()))?;
        }
        Ok(owned)
    }

    /// Drain queued commands and bring every note up to date.
    pub(crate) fn handle_ops(&self) {
        let ops = self
            .shared
            .state
            .lock()
            .map(|mut g| std::mem::take(&mut g.pending_note_ops))
            .unwrap_or_default();
        let panel_scale = self
            .shared
            .state
            .lock()
            .map_or(1.0, |g| g.panel_style.font_scale);
        let Ok(mut set) = self.set.try_borrow_mut() else {
            return;
        };
        let now = self.now_ms();
        for op in ops {
            match op {
                NoteOp::Show {
                    note_id,
                    text,
                    target,
                    font_scale,
                    streaming,
                    ttl_ms,
                } => self.apply_show(
                    &mut set,
                    now,
                    note_id,
                    &text,
                    target.as_ref(),
                    effective_font_scale(font_scale, panel_scale),
                    streaming,
                    ttl_ms,
                ),
                NoteOp::Dismiss(id) => {
                    if let Some(n) = set.notes.iter_mut().find(|n| n.id == id) {
                        n.anim.dismiss(now);
                    }
                }
                NoteOp::Clear => {
                    for n in &mut set.notes {
                        n.anim.dismiss(now);
                    }
                }
            }
        }
        self.step(&mut set, now);
    }

    /// 60 Hz tick / deadline timer.
    pub(crate) fn on_timer(&self) {
        let Ok(mut set) = self.set.try_borrow_mut() else {
            return;
        };
        let now = self.now_ms();
        self.step(&mut set, now);
    }

    /// Re-apply the capture affinity to every overlay window after `SetCaptureVisible`.
    pub(crate) fn reapply_capture(&self) {
        let visible = self.capture_visible();
        let mut targets: Vec<HWND> = self.peers.get().to_vec();
        if let Ok(set) = self.set.try_borrow() {
            targets.extend(set.notes.iter().map(|n| n.window.0));
        }
        for hwnd in targets {
            if hwnd.is_invalid() {
                continue;
            }
            // SAFETY: Each HWND is a live overlay window created on this GUI thread (notes are
            // owned by `NoteSet`, peers outlive the controller by construction).
            unsafe {
                let _ = SetWindowDisplayAffinity(hwnd, affinity(visible));
            }
        }
    }

    #[allow(clippy::too_many_arguments)]
    fn apply_show(
        &self,
        set: &mut NoteSet,
        now: u64,
        note_id: u32,
        raw_text: &str,
        target: Option<&NormRect>,
        scale: f32,
        streaming: bool,
        ttl_ms: u32,
    ) {
        let text = clamp_note_text(raw_text).trim_end().to_owned();
        if text.is_empty() && !streaming {
            if let Some(n) = set.notes.iter_mut().find(|n| n.id == note_id) {
                n.anim.dismiss(now);
            }
            return;
        }
        let chars = text.chars().count();
        if let Some(idx) = set.notes.iter().position(|n| n.id == note_id) {
            let note = &mut set.notes[idx];
            note.text = text;
            note.font_px = note.base_px * scale;
            let reserve = streaming || note.anim.dot_reserved(now);
            let boxed = self.layout(note.font_px, note.monitor_w, &note.text, reserve);
            note.anim
                .update(now, (boxed.width, boxed.height), streaming, ttl_ms, chars);
            note.boxed = boxed;
            note.laid_dot = reserve;
            note.dirty = true;
            return;
        }

        // New note: enforce the live cap, then choose the monitor, size and placement once.
        loop {
            let live: Vec<(usize, u64)> = set
                .notes
                .iter()
                .enumerate()
                .filter(|(_, n)| !n.anim.is_fading())
                .map(|(i, n)| (i, n.seq))
                .collect();
            if live.len() < MAX_LIVE_NOTES {
                break;
            }
            if let Some((i, _)) = live.iter().min_by_key(|(_, seq)| *seq) {
                set.notes[*i].anim.dismiss(now);
            } else {
                break;
            }
        }
        let vs = self
            .shared
            .state
            .lock()
            .map_or_else(|_| RectPx::new(0, 0, 1920, 1080), |g| g.virtual_screen);
        let target_px = target.map(|t| target_to_px(t, vs));
        let mut cursor = POINT::default();
        // SAFETY: `cursor` is a valid out-pointer; failure leaves (0, 0).
        let _ = unsafe { GetCursorPos(&mut cursor) };
        let (probe_x, probe_y) = target_px.map_or((cursor.x, cursor.y), |r| {
            let (cx, cy) = r.center();
            (cx.round() as i32, cy.round() as i32)
        });
        let mon = monitor_info_at(probe_x, probe_y);
        let base_px = note_font_px(mon.height, mon.dpi, 1.0);
        let font_px = note_font_px(mon.height, mon.dpi, scale);
        let boxed = self.layout(font_px, mon.width, &text, streaming);
        let others: Vec<FRect> = set
            .notes
            .iter()
            .filter(|n| !n.anim.is_fading())
            .map(|n| n.anchor.rect(n.boxed.width, n.boxed.height, &n.work))
            .collect();
        let ctx = PlaceCtx {
            work: mon.work,
            others: &others,
            line_height: boxed.line_height,
            dpi: mon.dpi,
        };
        let size = (boxed.width, boxed.height);
        let anchor = if let Some(t) = target_px {
            let p = place_beside_target(size, &t, &ctx);
            Anchor::from_placement(&p.rect, p.side)
        } else {
            let c = (cursor.x as f32, cursor.y as f32);
            let p = place_at_cursor(size, c, &ctx);
            Anchor::from_cursor_placement(&p.rect, c)
        };
        let window = match self.create_note_window() {
            Ok(w) => w,
            Err(err) => {
                tracing::warn!(?err, "failed to create a note window");
                return;
            }
        };
        let seq = set.next_seq;
        set.next_seq += 1;
        set.notes.push(Note {
            id: note_id,
            seq,
            window,
            text,
            base_px,
            font_px,
            work: mon.work,
            monitor_w: mon.width,
            boxed,
            laid_dot: streaming,
            anchor,
            anim: NoteAnim::new(now, size, streaming, ttl_ms, chars),
            shown: false,
            dirty: true,
            was_animating: false,
            presented: None,
        });
    }

    fn layout(&self, font_px: f32, monitor_w: f32, text: &str, reserve_dot: bool) -> NoteBox {
        let lh = line_height_px(font_px);
        let mut measure = self.gfx.measurer(font_px, lh, WEIGHT_REGULAR);
        layout_note(&mut measure, text, font_px, monitor_w, reserve_dot)
    }

    /// One processing step: deadlines, relayout, removal, rendering, timers, registry.
    fn step(&self, set: &mut NoteSet, now: u64) {
        for n in &mut set.notes {
            n.anim.tick(now);
        }
        for i in 0..set.notes.len() {
            let n = &mut set.notes[i];
            if n.laid_dot && !n.anim.dot_reserved(now) {
                let boxed = self.layout(n.font_px, n.monitor_w, &n.text, false);
                n.anim.resize(now, (boxed.width, boxed.height));
                n.boxed = boxed;
                n.laid_dot = false;
                n.dirty = true;
            }
        }
        set.notes.retain(|n| !n.anim.is_dead(now));

        // SAFETY: `GetDC(None)` returns the screen DC, released by `WindowDcGuard`.
        let dc = WindowDcGuard::new(None, unsafe { GetDC(None) });
        for n in &mut set.notes {
            let animating = n.anim.needs_frames(now);
            if dc.is_valid() && (animating || n.dirty || n.was_animating) {
                self.render(n, now, &dc);
            }
            n.was_animating = animating;
            n.dirty = false;
        }
        drop(dc);

        let hwnd = self.hwnd.get();
        let any_frames = set.notes.iter().any(|n| n.anim.needs_frames(now));
        if !hwnd.is_invalid() {
            if any_frames && !set.tick_on {
                // SAFETY: Timer on the controller window owned by this GUI thread.
                unsafe {
                    let _ = SetTimer(hwnd, TIMER_TICK, FRAME_MS, None);
                }
                set.tick_on = true;
            } else if !any_frames && set.tick_on {
                // SAFETY: Timer on the controller window owned by this GUI thread.
                unsafe {
                    let _ = KillTimer(hwnd, TIMER_TICK);
                }
                set.tick_on = false;
            }
            let deadline = if any_frames {
                None
            } else {
                set.notes
                    .iter()
                    .filter_map(|n| n.anim.next_deadline())
                    .min()
            };
            // SAFETY: One-shot timer on the controller window owned by this GUI thread.
            unsafe {
                if let Some(at) = deadline {
                    let wait = at.saturating_sub(now).clamp(1, u64::from(u32::MAX));
                    let _ = SetTimer(
                        hwnd,
                        TIMER_DEADLINE,
                        u32::try_from(wait).unwrap_or(u32::MAX),
                        None,
                    );
                    set.deadline_on = true;
                } else if set.deadline_on {
                    let _ = KillTimer(hwnd, TIMER_DEADLINE);
                    set.deadline_on = false;
                }
            }
        }
        occupied::set_notes(
            set.notes
                .iter()
                .filter_map(|n| n.presented)
                .collect::<Vec<_>>(),
        );
    }

    fn render(&self, note: &mut Note, now: u64, dc: &WindowDcGuard) {
        let frame = note.anim.frame(now);
        let lh = note.boxed.line_height;
        let target = note
            .anchor
            .rect(note.boxed.width, note.boxed.height, &note.work);
        let animated = note
            .anchor
            .rect(frame.width.max(1.0), frame.height.max(1.0), &note.work);
        let union = FRect::new(
            target.left.min(animated.left),
            target.top.min(animated.top),
            target.right.max(animated.right),
            target.bottom.max(animated.bottom),
        );
        let win = FRect::new(
            union.left - WINDOW_MARGIN_PX,
            union.top - WINDOW_MARGIN_PX,
            union.right + WINDOW_MARGIN_PX,
            union.bottom + WINDOW_MARGIN_PX,
        )
        .to_px();
        let Some(surface) = DibSurface::new(dc.hdc(), win.width, win.height) else {
            return;
        };
        let (ox, oy) = (win.x as f32, win.y as f32);
        let local = |r: &FRect| (r.left - ox, r.top - oy, r.right - ox, r.bottom - oy);
        {
            let Some(canvas) = self.gfx.begin(&surface) else {
                return;
            };
            let a = local(&animated);
            canvas.set_scale((a.0 + a.2) / 2.0, (a.1 + a.3) / 2.0, frame.scale);
            let radius = if note.boxed.total_lines == 1 {
                animated.height() / 2.0
            } else {
                (animated.height() / 2.0).min(0.9 * lh)
            };
            canvas.fill_round_rect(a, radius, 0x0000_0000, NOTE_FILL_ALPHA);

            let laid = layout_text(&note.text, note.laid_dot);
            if let Some(layout) = self.gfx.text_layout(
                &laid,
                note.font_px,
                lh,
                WEIGHT_REGULAR,
                note.boxed.text_max_width,
            ) {
                let scrolled = note.boxed.total_lines > note.boxed.visible_lines;
                let origin = (
                    target.left - ox + note.boxed.pad_x,
                    target.top - oy + note.boxed.pad_y - note.boxed.scroll_y(),
                );
                if scrolled {
                    let lens = Gfx::line_lengths(&layout);
                    let skip = (note.boxed.total_lines - note.boxed.visible_lines) as usize;
                    if let Some(len) = lens.get(skip) {
                        let start: u32 = lens[..skip].iter().sum();
                        canvas.tint_range(&layout, start, *len, 0x00FF_FFFF, FADED_LINE_ALPHA);
                    }
                    let t = local(&target);
                    canvas.push_clip((t.0, t.1 + note.boxed.pad_y * 0.95, t.2, t.3));
                }
                canvas.text(&layout, origin, 0x00FF_FFFF, 1.0);
                if scrolled {
                    canvas.pop_clip();
                }
                if note.laid_dot && frame.dot_alpha > 0.01 {
                    let first = u32::try_from(note.text.encode_utf16().count()).unwrap_or(0);
                    let last = first + u32::try_from(DOT_RESERVE_CHARS).unwrap_or(3) - 1;
                    if let (Some(a0), Some(a1)) =
                        (Gfx::hit_test(&layout, first), Gfx::hit_test(&layout, last))
                    {
                        let cx = origin.0 + (a0.0 + a1.0 + a1.2) / 2.0;
                        let cy = origin.1 + a0.1 + a0.3 / 2.0;
                        let r = 0.5 * DOT_DIAMETER_FACTOR * lh;
                        canvas.fill_circle((cx, cy), r, 0x00FF_FFFF, frame.dot_alpha);
                    }
                }
            }
            canvas.reset_transform();
        }
        let alpha = (frame.alpha.clamp(0.0, 1.0) * 255.0).round() as u8;
        if present_layered(note.window.0, dc.hdc(), &surface, (win.x, win.y), alpha) && !note.shown
        {
            // SAFETY: Shows this thread's own window without activating it (first frame only,
            // after its first successful `UpdateLayeredWindow`).
            unsafe {
                let _ = ShowWindow(note.window.0, SW_SHOWNOACTIVATE);
            }
            note.shown = true;
        }
        note.presented = Some(union.to_px());
    }
}

/// Create the hidden message-only controller window.
pub(crate) fn create_controller(
    hinstance: HINSTANCE,
    ctx: &NotesCtx,
) -> Result<OwnedHwnd, OverlayError> {
    let wc = WNDCLASSW {
        lpfnWndProc: Some(controller_wnd_proc),
        hInstance: hinstance,
        lpszClassName: CONTROLLER_CLASS,
        ..Default::default()
    };
    // SAFETY: `wc` references a static class name and a valid window procedure; re-registering
    // an existing class fails harmlessly.
    unsafe {
        let _ = RegisterClassW(&wc);
    }
    let ctx_ptr: *const NotesCtx = ctx;
    // SAFETY: Creates a message-only window on this GUI thread. `ctx_ptr` points to a
    // `NotesCtx` that outlives the window (the context is dropped after the `OwnedHwnd`).
    let hwnd = unsafe {
        CreateWindowExW(
            WINDOW_EX_STYLE::default(),
            CONTROLLER_CLASS,
            w!("SkyFall Overlay Controller"),
            WINDOW_STYLE::default(),
            0,
            0,
            0,
            0,
            HWND_MESSAGE,
            None,
            hinstance,
            Some(ctx_ptr.cast()),
        )?
    };
    ctx.hwnd.set(hwnd);
    Ok(OwnedHwnd(hwnd))
}

unsafe extern "system" fn controller_wnd_proc(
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
    // SAFETY: On the owning GUI thread; `GWLP_USERDATA` is 0 or the live `NotesCtx`.
    let Some(ctx) = (unsafe { window_ctx::<NotesCtx>(hwnd) }) else {
        // SAFETY: Default Win32 processing.
        return unsafe { DefWindowProcW(hwnd, msg, w_param, l_param) };
    };
    match msg {
        WM_APP_NOTES => {
            ctx.handle_ops();
            LRESULT(0)
        }
        WM_APP_CAPTURE => {
            ctx.reapply_capture();
            LRESULT(0)
        }
        WM_TIMER if w_param.0 == TIMER_TICK || w_param.0 == TIMER_DEADLINE => {
            ctx.on_timer();
            LRESULT(0)
        }
        // SAFETY: Default Win32 processing.
        _ => unsafe { DefWindowProcW(hwnd, msg, w_param, l_param) },
    }
}

unsafe extern "system" fn note_wnd_proc(
    hwnd: HWND,
    msg: u32,
    w_param: WPARAM,
    l_param: LPARAM,
) -> LRESULT {
    match msg {
        WM_NCHITTEST => LRESULT(HTTRANSPARENT as isize),
        WM_MOUSEACTIVATE => LRESULT(MA_NOACTIVATEANDEAT as isize),
        WM_ERASEBKGND => LRESULT(1),
        // SAFETY: Default Win32 processing.
        _ => unsafe { DefWindowProcW(hwnd, msg, w_param, l_param) },
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn show(id: u32, text: &str) -> NoteOp {
        NoteOp::Show {
            note_id: id,
            text: text.to_owned(),
            target: None,
            font_scale: 1.0,
            streaming: true,
            ttl_ms: 0,
        }
    }

    #[test]
    fn consecutive_updates_of_one_note_coalesce() {
        let mut q = Vec::new();
        push_note_op(&mut q, show(1, "a"));
        push_note_op(&mut q, show(1, "ab"));
        push_note_op(&mut q, show(2, "x"));
        push_note_op(&mut q, show(1, "abc"));
        assert_eq!(q.len(), 3);
        assert_eq!(q[0], show(1, "ab"));
    }

    #[test]
    fn clear_drops_everything_before_it() {
        let mut q = Vec::new();
        push_note_op(&mut q, show(1, "a"));
        push_note_op(&mut q, NoteOp::Dismiss(1));
        push_note_op(&mut q, NoteOp::Clear);
        assert_eq!(q, vec![NoteOp::Clear]);
    }

    #[test]
    fn queue_is_bounded() {
        let mut q = Vec::new();
        for i in 0..(MAX_PENDING_OPS as u32 + 50) {
            push_note_op(&mut q, show(i, "x"));
        }
        assert_eq!(q.len(), MAX_PENDING_OPS);
        assert_eq!(q.last(), Some(&show(MAX_PENDING_OPS as u32 + 49, "x")));
    }

    #[test]
    fn affinity_follows_capture_visibility() {
        assert_eq!(affinity(false), WDA_EXCLUDEFROMCAPTURE);
        assert_eq!(affinity(true), WDA_NONE);
    }
}
