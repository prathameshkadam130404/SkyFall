//! Shared bidirectional IPC wire protocol between `skyfall-daemon` (Rust)
//! and `skyfall_brain` (Python).
//!
//! Messages are framed on the wire as:
//! `[4-byte big-endian payload length][MessagePack map payload]`.

use serde::{Deserialize, Serialize};
use serde_bytes::ByteBuf;
use thiserror::Error;

/// Current wire protocol version.
pub const PROTOCOL_VERSION: u32 = 6;

/// Maximum permitted single-frame payload size (16 MiB).
pub const MAX_WIRE_FRAME_BYTES: usize = 16 * 1024 * 1024;

/// Errors raised while encoding or decoding `SkyFall` IPC messages.
#[derive(Debug, Error)]
pub enum ProtoError {
    /// Payload exceeds the maximum allowed frame size.
    #[error("wire frame size {size} exceeds max {max}")]
    FrameTooLarge { size: usize, max: usize },
    /// Frame header declared zero length.
    #[error("wire frame cannot have zero length")]
    EmptyFrame,
    /// `MessagePack` serialization failed.
    #[error("msgpack encode failed: {0}")]
    Encode(#[from] rmp_serde::encode::Error),
    /// `MessagePack` deserialization failed.
    #[error("msgpack decode failed: {0}")]
    Decode(#[from] rmp_serde::decode::Error),
    /// Underlying I/O error when reading/writing framed messages.
    #[error("wire i/o failed: {0}")]
    Io(#[from] std::io::Error),
}

/// Physical pixel rectangle in virtual desktop coordinates.
/// Note that `x` and `y` can be negative on multi-monitor layouts where
/// secondary displays sit to the left of or above the primary monitor.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub struct RectPx {
    pub x: i32,
    pub y: i32,
    pub width: i32,
    pub height: i32,
}

impl RectPx {
    /// Construct a validated rectangle clamping dimensions to non-negative values.
    #[must_use]
    pub const fn new(x: i32, y: i32, width: i32, height: i32) -> Self {
        Self {
            x,
            y,
            width: if width < 0 { 0 } else { width },
            height: if height < 0 { 0 } else { height },
        }
    }

    /// Map normalized `[0.0, 1000.0]` coordinates into physical virtual-screen pixels.
    #[must_use]
    pub fn norm_to_px(&self, x_norm: f64, y_norm: f64) -> (i32, i32) {
        let nx = x_norm.clamp(0.0, 1000.0) / 1000.0;
        let ny = y_norm.clamp(0.0, 1000.0) / 1000.0;
        let span_x = i64::from(self.width.max(1) - 1);
        let span_y = i64::from(self.height.max(1) - 1);
        let px = i64::from(self.x) + (nx * span_x as f64).round() as i64;
        let py = i64::from(self.y) + (ny * span_y as f64).round() as i64;
        (
            px.clamp(i64::from(i32::MIN), i64::from(i32::MAX)) as i32,
            py.clamp(i64::from(i32::MIN), i64::from(i32::MAX)) as i32,
        )
    }

    /// Map physical virtual-screen pixel coordinates into normalized `[0.0, 1000.0]` space.
    #[must_use]
    pub fn px_to_norm(&self, px: i32, py: i32) -> (f64, f64) {
        let span_x = f64::from(self.width.max(2) - 1);
        let span_y = f64::from(self.height.max(2) - 1);
        let rel_x = (f64::from(px) - f64::from(self.x)) / span_x * 1000.0;
        let rel_y = (f64::from(py) - f64::from(self.y)) / span_y * 1000.0;
        (rel_x.clamp(0.0, 1000.0), rel_y.clamp(0.0, 1000.0))
    }
}

/// Convert normalized `[0.0, 1000.0]` coordinates to Win32 `SendInput`
/// `MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK` coordinates `[0, 65535]`.
#[must_use]
pub fn norm_to_sendinput_abs(x_norm: f64, y_norm: f64) -> (i32, i32) {
    let ax = (x_norm.clamp(0.0, 1000.0) / 1000.0 * 65535.0).round() as i32;
    let ay = (y_norm.clamp(0.0, 1000.0) / 1000.0 * 65535.0).round() as i32;
    (ax.clamp(0, 65535), ay.clamp(0, 65535))
}

/// Image encoding format for captured frames.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ImageFormat {
    Jpeg,
    Png,
    RawBgra,
}

/// Captured screen frame packet gated by the dirty-block detector.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct FramePacket {
    pub seq: u64,
    pub timestamp_ms: u64,
    pub width: u32,
    pub height: u32,
    pub dirty_ratio: f32,
    pub dirty_bbox: Option<RectPx>,
    pub format: ImageFormat,
    pub data: ByteBuf,
}

/// Visible top-level desktop window metadata returned by `EnumWindows`.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[allow(clippy::struct_excessive_bools)]
pub struct WindowInfo {
    pub hwnd: u64,
    pub process_id: u32,
    pub process_name: String,
    pub title: String,
    pub class_name: String,
    pub bounds: RectPx,
    pub is_foreground: bool,
    pub is_minimized: bool,
    pub is_maximized: bool,
    pub z_order: u32,
    #[serde(default)]
    pub is_topmost: bool,
    #[serde(default)]
    pub is_overlay: bool,
    #[serde(default)]
    pub owner_hwnd: u64,
}

/// Window management operation executed via Win32.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum WindowOperation {
    Focus,
    Restore,
    Minimize,
    Maximize,
    Close,
    SnapLeft,
    SnapRight,
    SnapTopLeft,
    SnapTopRight,
    SnapBottomLeft,
    SnapBottomRight,
    ShowDesktop,
    DismissOverlay,
}

/// Single UI Automation accessibility element node.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct UiaNode {
    pub id: u32,
    pub name: String,
    pub automation_id: String,
    pub control_type: String,
    pub bounds: RectPx,
    pub is_enabled: bool,
    pub has_keyboard_focus: bool,
    pub is_selected: Option<bool>,
    #[serde(default)]
    pub window_hwnd: u64,
    /// Current text of an editable field or combo box (truncated; `None` for other controls and
    /// for password fields, whose content is never read).
    #[serde(default)]
    pub value: Option<String>,
}

/// Snapshot of visible interactable UIA nodes for the active or desktop window.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct UiaTreeSnapshot {
    pub request_id: u64,
    pub timestamp_ms: u64,
    pub window_title: String,
    pub process_id: u32,
    pub nodes: Vec<UiaNode>,
}

/// Recognized on-screen text/caption bounding box from local `WinRT` hardware OCR.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct OcrWordBox {
    pub text: String,
    pub bounds: RectPx,
}

/// Mouse button identifier for actuation commands.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum MouseButton {
    Left,
    Right,
    Middle,
}

const fn default_mouse_left() -> MouseButton {
    MouseButton::Left
}

/// What a [`InputAction::WindowControl`] does to its control.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ControlOperation {
    /// Press a button or link, toggle a check box, select an item, or expand a menu or list.
    Activate,
    /// Replace the text of an editable field, then read it back to confirm.
    SetText,
}

/// Actuation command targeting the local Windows desktop.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(tag = "action", content = "params", rename_all = "snake_case")]
pub enum InputAction {
    ActivateControl {
        node: UiaNode,
        process_id: u32,
        x_norm: f64,
        y_norm: f64,
    },
    /// Act on a named control inside `node.window_hwnd` through its UI Automation pattern
    /// (invoke, toggle, select, expand, or set text). It never moves the mouse, types keys or
    /// brings the window to the front, so it works on a window behind others.
    WindowControl {
        node: UiaNode,
        process_id: u32,
        operation: ControlOperation,
        #[serde(default)]
        text: String,
    },
    MoveNormalized {
        x_norm: f64,
        y_norm: f64,
    },
    Click {
        button: MouseButton,
        count: u8,
        x_norm: f64,
        y_norm: f64,
        #[serde(default)]
        modifiers: Vec<String>,
        /// Borrow the user's pointer: jump to the target, click, and put the pointer straight
        /// back where the user left it (the overlay's agent pointer shows the motion instead).
        #[serde(default)]
        borrow: bool,
    },
    Drag {
        start_x_norm: f64,
        start_y_norm: f64,
        end_x_norm: f64,
        end_y_norm: f64,
        duration_ms: u32,
        #[serde(default = "default_mouse_left")]
        button: MouseButton,
        #[serde(default)]
        modifiers: Vec<String>,
    },
    Scroll {
        target_hwnd: u64,
        process_id: u32,
        delta_x: i32,
        delta_y: i32,
        x_norm: f64,
        y_norm: f64,
    },
    TypeText {
        text: String,
    },
    KeyChord {
        keys: Vec<String>,
    },
    StrokePath {
        points: Vec<(f64, f64)>,
        duration_ms: u32,
        #[serde(default = "default_mouse_left")]
        button: MouseButton,
        #[serde(default)]
        modifiers: Vec<String>,
    },
    Hover {
        x_norm: f64,
        y_norm: f64,
        #[serde(default)]
        dwell_ms: u32,
    },
    MouseButtonState {
        #[serde(default = "default_mouse_left")]
        button: MouseButton,
        pressed: bool,
        x_norm: f64,
        y_norm: f64,
    },
}

/// Overall agent run state rendered inside the capture-excluded HUD pill.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum AgentRunState {
    Idle,
    Listening,
    Acting,
    PausedByHuman,
    EmergencyKilled,
}

/// Visual primitive rendered on the transparent click-through overlay.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(tag = "kind", content = "props", rename_all = "snake_case")]
pub enum AnnotationItem {
    /// Transient click-through drawing. Every stroke is a separate pen-down run.
    InkPath {
        strokes: Vec<Vec<(f64, f64)>>,
        color_rgb: u32,
    },
    /// Click-through visual only. Coordinates refer to the arrow tip.
    AssistantPointer { x_norm: f64, y_norm: f64 },
    HighlightBox {
        x_norm: f64,
        y_norm: f64,
        w_norm: f64,
        h_norm: f64,
        color_rgb: u32,
        label: Option<String>,
    },
    CircleTarget {
        x_norm: f64,
        y_norm: f64,
        radius_px: u16,
        #[serde(default)]
        radius_x_px: Option<u16>,
        color_rgb: u32,
        label: Option<String>,
    },
    ArrowGuide {
        from_x_norm: f64,
        from_y_norm: f64,
        to_x_norm: f64,
        to_y_norm: f64,
        color_rgb: u32,
    },
    FloatingLabel {
        font_scale: f32,
        x_norm: f64,
        y_norm: f64,
        text: String,
        color_rgb: u32,
    },
}

/// Screen anchor for the floating conversation panel.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum PanelAnchor {
    #[default]
    TopCenter,
    TopLeft,
    TopRight,
    BottomCenter,
    BottomLeft,
    BottomRight,
}

/// Minimum accepted panel font scale (`SetPanelStyle.font_scale`).
pub const PANEL_FONT_SCALE_MIN: f32 = 0.6;
/// Maximum accepted panel font scale (`SetPanelStyle.font_scale`).
pub const PANEL_FONT_SCALE_MAX: f32 = 2.5;
/// Minimum accepted panel opacity (`SetPanelStyle.opacity`).
pub const PANEL_OPACITY_MIN: u8 = 40;
/// Minimum accepted transcript lines per bubble (`SetPanelStyle.max_lines`).
pub const PANEL_MAX_LINES_MIN: u8 = 1;
/// Maximum accepted transcript lines per bubble (`SetPanelStyle.max_lines`).
pub const PANEL_MAX_LINES_MAX: u8 = 12;

/// Clamp a requested panel font scale into `0.6..=2.5` (non-finite input maps to `1.0`).
#[must_use]
pub fn clamp_panel_font_scale(font_scale: f32) -> f32 {
    if font_scale.is_finite() {
        font_scale.clamp(PANEL_FONT_SCALE_MIN, PANEL_FONT_SCALE_MAX)
    } else {
        1.0
    }
}

/// Clamp a requested panel opacity into `40..=255`.
#[must_use]
pub const fn clamp_panel_opacity(opacity: u8) -> u8 {
    if opacity < PANEL_OPACITY_MIN {
        PANEL_OPACITY_MIN
    } else {
        opacity
    }
}

/// Clamp a requested transcript line count into `1..=12`.
#[must_use]
pub const fn clamp_panel_max_lines(max_lines: u8) -> u8 {
    if max_lines < PANEL_MAX_LINES_MIN {
        PANEL_MAX_LINES_MIN
    } else if max_lines > PANEL_MAX_LINES_MAX {
        PANEL_MAX_LINES_MAX
    } else {
        max_lines
    }
}

/// Normalized `[0..1000]` virtual-desktop rectangle (origin top-left).
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
pub struct NormRect {
    pub x_norm: f64,
    pub y_norm: f64,
    pub w_norm: f64,
    pub h_norm: f64,
}

/// Phase shown by the top-centre status capsule.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum StatusPhase {
    /// Capsule hidden (disarmed).
    #[default]
    Hidden,
    /// Armed, waiting for speech.
    Listening,
    /// The model is producing a reply or plan.
    Thinking,
    /// Locating an on-screen target (slow grounding lane).
    Looking,
    /// Driving mouse or keyboard.
    Acting,
    /// Waiting on the human (confirmation, ambiguity, blocked action).
    NeedsYou,
}

/// Maximum characters accepted in one note (`OverlayCommand::ShowNote.text`).
pub const NOTE_TEXT_MAX_CHARS: usize = 2_000;
/// Maximum characters accepted in a capsule label (`OverlayCommand::SetStatusCapsule.label`).
pub const CAPSULE_LABEL_MAX_CHARS: usize = 80;

/// Command sent to the Windows transparent overlay.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(tag = "cmd", content = "args", rename_all = "snake_case")]
pub enum OverlayCommand {
    SetAnnotations {
        items: Vec<AnnotationItem>,
        ttl_ms: u32,
    },
    ClearAnnotations,
    UpdateHudStatus {
        state: AgentRunState,
        headline: String,
        latency_ms: Option<u32>,
        #[serde(default)]
        tier_badge: Option<String>,
    },
    SetSpeechBubbles {
        user_text: Option<String>,
        assistant_text: Option<String>,
        action_text: Option<String>,
        ttl_ms: u32,
    },
    ClearSpeechBubbles,
    SetCursorRipple {
        x_norm: f64,
        y_norm: f64,
        color_rgb: u32,
        ttl_ms: u32,
    },
    /// Restyle the conversation panel. Receivers clamp `font_scale` to `0.6..=2.5`,
    /// `opacity` to `40..=255`, and `max_lines` to `1..=12`.
    SetPanelStyle {
        font_scale: f32,
        text_rgb: u32,
        bg_rgb: u32,
        opacity: u8,
        anchor: PanelAnchor,
        max_lines: u8,
    },
    /// Create or replace a Skydive-style note: black rounded box, white text, placed in free
    /// space beside `target` (right, then left, then below, clamped to the target's monitor),
    /// or beside the cursor when `target` is `None`. Re-sending the same `note_id` updates the
    /// text in place with an eased resize. While `streaming` is true a trailing dot is drawn
    /// and the note never fades; once false it fades `ttl_ms` later (`0` = until dismissed).
    ShowNote {
        note_id: u32,
        text: String,
        #[serde(default)]
        target: Option<NormRect>,
        font_scale: f32,
        streaming: bool,
        ttl_ms: u32,
    },
    /// Fade out one note.
    DismissNote {
        note_id: u32,
    },
    /// Fade out every note.
    ClearNotes,
    /// Top-centre status capsule: orb + label + Stop button. `Hidden` hides it.
    SetStatusCapsule {
        phase: StatusPhase,
        label: String,
    },
    /// `true` lets screen recorders and screen sharing see overlay windows. Frames `SkyFall`
    /// captures for itself must still exclude overlay pixels.
    SetCaptureVisible {
        visible: bool,
    },
}

/// Real-time hardware safety and human-priority takeover events.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "event", content = "detail", rename_all = "snake_case")]
pub enum SafetyInterrupt {
    HumanMouseTakeover {
        delta_px: u32,
    },
    DoubleEscapeKill,
    HotkeyToggle,
    PausedByPolicy {
        reason: String,
    },
    ResumeSession,
    /// The user clicked the panel's Stop button.
    PanelStop,
    /// The user typed text into the panel and pressed Enter.
    PanelTextSubmitted {
        text: String,
    },
    /// The user clicked the panel's "Clear marks" button.
    PanelClearMarks,
}

/// Client handshake authentication packet.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct AuthHello {
    pub protocol_version: u32,
    pub token: String,
}

/// Daemon handshake response packet.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct AuthAck {
    pub accepted: bool,
    pub session_id: String,
    pub virtual_screen: RectPx,
    pub dpi_scale: f32,
    pub error: Option<String>,
}

/// Top-level bidirectional IPC envelope exchanged between daemon and sidecar.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(tag = "type", content = "payload", rename_all = "snake_case")]
pub enum WireMessage {
    AuthHello(AuthHello),
    AuthAck(AuthAck),
    RequestFrame,
    FramePacket(FramePacket),
    RequestUiaSnapshot {
        request_id: u64,
        foreground_only: bool,
        #[serde(default)]
        target_hwnd: Option<u64>,
        #[serde(default)]
        window_query: Option<String>,
    },
    UiaTreeSnapshot(UiaTreeSnapshot),
    RequestWindowList,
    WindowListSnapshot {
        timestamp_ms: u64,
        windows: Vec<WindowInfo>,
    },
    RequestOcrSnapshot,
    OcrSnapshot {
        timestamp_ms: u64,
        elapsed_ms: u32,
        words: Vec<OcrWordBox>,
    },
    /// OCR of one virtual-desktop rectangle only (tens of milliseconds instead of a whole
    /// desktop). Answered by `OcrRegionSnapshot` with the same `request_id`.
    RequestOcrRegion {
        request_id: u64,
        region: RectPx,
    },
    OcrRegionSnapshot {
        request_id: u64,
        elapsed_ms: u32,
        words: Vec<OcrWordBox>,
    },
    ManageWindow {
        request_id: u64,
        #[serde(default)]
        target_hwnd: Option<u64>,
        #[serde(default)]
        query: Option<String>,
        operation: WindowOperation,
    },
    WindowActionResult {
        request_id: u64,
        ok: bool,
        matched_window: Option<WindowInfo>,
        error: Option<String>,
    },
    ExecuteInput {
        request_id: u64,
        action: InputAction,
    },
    InputResult {
        request_id: u64,
        ok: bool,
        error: Option<String>,
    },
    OverlayCommand(OverlayCommand),
    SafetyInterrupt(SafetyInterrupt),
    Ping {
        timestamp_ms: u64,
    },
    Pong {
        timestamp_ms: u64,
    },
    /// Request a frame downscaled in Rust to `max_width` (0 = native resolution), optionally
    /// without the synthetic cursor composite. Answered with a regular [`WireMessage::FramePacket`].
    RequestFrameEx {
        max_width: u32,
        include_cursor: bool,
        /// Draw this window's own content on top of the frame, as if it were in front, so a
        /// background task can see its window while another one covers it.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        front_hwnd: Option<u64>,
    },
    /// Hit-test the UIA element at normalized `[0..1000]` virtual-desktop coordinates.
    RequestElementAtPoint {
        request_id: u64,
        x_norm: f64,
        y_norm: f64,
    },
    /// Reply to [`WireMessage::RequestElementAtPoint`]. `node.id` is always `0`;
    /// `top_window_hwnd` is the root owner of the top-level window at the point (0 if none).
    ElementAtPoint {
        request_id: u64,
        node: Option<UiaNode>,
        top_window_hwnd: u64,
    },
    /// Watch for physical mouse takeover while a confirmation is pending.
    SetTakeoverWatch {
        active: bool,
    },
    /// Fire-and-forget: set the global cursor-glide duration multiplier used by the input
    /// actuator (`1.0` = default; the daemon clamps to `0.4..=2.0`, non-finite resets to `1.0`).
    SetActionSpeed {
        multiplier: f64,
    },
}

/// Serialize a [`WireMessage`] as named `MessagePack` bytes with a 4-byte BE length prefix.
///
/// # Errors
/// Returns [`ProtoError::FrameTooLarge`] or [`ProtoError::Encode`] if serialization fails.
pub fn encode_framed(msg: &WireMessage) -> Result<Vec<u8>, ProtoError> {
    let body = rmp_serde::to_vec_named(msg)?;
    if body.is_empty() {
        return Err(ProtoError::EmptyFrame);
    }
    if body.len() > MAX_WIRE_FRAME_BYTES {
        return Err(ProtoError::FrameTooLarge {
            size: body.len(),
            max: MAX_WIRE_FRAME_BYTES,
        });
    }
    let len_u32 = u32::try_from(body.len()).map_err(|_| ProtoError::FrameTooLarge {
        size: body.len(),
        max: MAX_WIRE_FRAME_BYTES,
    })?;
    let mut out = Vec::with_capacity(4 + body.len());
    out.extend_from_slice(&len_u32.to_be_bytes());
    out.extend_from_slice(&body);
    Ok(out)
}

/// Decode a single `MessagePack` body (without the 4-byte length prefix) into a [`WireMessage`].
///
/// # Errors
/// Returns [`ProtoError::EmptyFrame`], [`ProtoError::FrameTooLarge`], or [`ProtoError::Decode`].
pub fn decode_body(body: &[u8]) -> Result<WireMessage, ProtoError> {
    if body.is_empty() {
        return Err(ProtoError::EmptyFrame);
    }
    if body.len() > MAX_WIRE_FRAME_BYTES {
        return Err(ProtoError::FrameTooLarge {
            size: body.len(),
            max: MAX_WIRE_FRAME_BYTES,
        });
    }
    Ok(rmp_serde::from_slice(body)?)
}

/// Decode a length-prefixed wire buffer, returning `(WireMessage, bytes_consumed)`.
///
/// # Errors
/// Returns [`ProtoError`] when the buffer is malformed or truncated.
pub fn decode_framed(buf: &[u8]) -> Result<(WireMessage, usize), ProtoError> {
    if buf.len() < 4 {
        return Err(ProtoError::Io(std::io::Error::new(
            std::io::ErrorKind::UnexpectedEof,
            "missing 4-byte length header",
        )));
    }
    let len = u32::from_be_bytes([buf[0], buf[1], buf[2], buf[3]]) as usize;
    if len == 0 {
        return Err(ProtoError::EmptyFrame);
    }
    if len > MAX_WIRE_FRAME_BYTES {
        return Err(ProtoError::FrameTooLarge {
            size: len,
            max: MAX_WIRE_FRAME_BYTES,
        });
    }
    if buf.len() < 4 + len {
        return Err(ProtoError::Io(std::io::Error::new(
            std::io::ErrorKind::UnexpectedEof,
            "truncated frame body",
        )));
    }
    let msg = decode_body(&buf[4..4 + len])?;
    Ok((msg, 4 + len))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn negative_virtual_screen_coordinate_mapping() {
        // Secondary display on the left (-1920..0) + primary (0..1920), height 1080.
        let vscreen = RectPx::new(-1920, 0, 3840, 1080);
        let (x0, y0) = vscreen.norm_to_px(0.0, 0.0);
        assert_eq!((x0, y0), (-1920, 0));

        let (x_end, y_end) = vscreen.norm_to_px(1000.0, 1000.0);
        assert_eq!((x_end, y_end), (1919, 1079));

        let (nx, ny) = vscreen.px_to_norm(0, 540);
        assert!((nx - 500.13).abs() < 0.2);
        assert!((ny - 500.46).abs() < 0.2);
    }

    #[test]
    fn sendinput_abs_clamps_to_virtualdesk_range() {
        assert_eq!(norm_to_sendinput_abs(-50.0, 1200.0), (0, 65535));
        assert_eq!(norm_to_sendinput_abs(500.0, 500.0), (32768, 32768));
    }

    #[test]
    fn roundtrip_window_and_drag_variants() {
        let samples = vec![
            WireMessage::RequestWindowList,
            WireMessage::WindowListSnapshot {
                timestamp_ms: 100,
                windows: vec![WindowInfo {
                    hwnd: 12345,
                    process_id: 2608,
                    process_name: "zen.exe".into(),
                    title: "Zen Browser".into(),
                    class_name: "MozillaWindowClass".into(),
                    bounds: RectPx::new(0, 0, 1920, 1160),
                    is_foreground: false,
                    is_minimized: false,
                    is_maximized: true,
                    z_order: 1,
                    is_topmost: false,
                    is_overlay: false,
                    owner_hwnd: 0,
                }],
            },
            WireMessage::ManageWindow {
                request_id: 9,
                target_hwnd: None,
                query: Some("zen".into()),
                operation: WindowOperation::Focus,
            },
            WireMessage::WindowActionResult {
                request_id: 9,
                ok: true,
                matched_window: None,
                error: None,
            },
            WireMessage::ExecuteInput {
                request_id: 8,
                action: InputAction::Drag {
                    start_x_norm: 400.0,
                    start_y_norm: 400.0,
                    end_x_norm: 600.0,
                    end_y_norm: 500.0,
                    duration_ms: 180,
                    button: MouseButton::Middle,
                    modifiers: vec!["SHIFT".into()],
                },
            },
        ];

        for msg in samples {
            let framed = encode_framed(&msg).expect("encode_framed must succeed");
            let (decoded, consumed) = decode_framed(&framed).expect("decode_framed must succeed");
            assert_eq!(consumed, framed.len());
            assert_eq!(decoded, msg);
        }
    }

    #[test]
    fn roundtrip_all_wire_variants() {
        let samples = vec![
            WireMessage::AuthHello(AuthHello {
                protocol_version: PROTOCOL_VERSION,
                token: "tok-123".into(),
            }),
            WireMessage::AuthAck(AuthAck {
                accepted: true,
                session_id: "sess-1".into(),
                virtual_screen: RectPx::new(-1920, 0, 3840, 1080),
                dpi_scale: 1.25,
                error: None,
            }),
            WireMessage::RequestFrame,
            WireMessage::FramePacket(FramePacket {
                seq: 42,
                timestamp_ms: 1_734_267_000_123,
                width: 1920,
                height: 1080,
                dirty_ratio: 0.125,
                dirty_bbox: Some(RectPx::new(100, 200, 300, 150)),
                format: ImageFormat::Jpeg,
                data: ByteBuf::from(vec![0xff, 0xd8, 0xff, 0xd9]),
            }),
            WireMessage::RequestUiaSnapshot {
                request_id: 71,
                foreground_only: false,
                target_hwnd: None,
                window_query: Some("zen".into()),
            },
            WireMessage::UiaTreeSnapshot(UiaTreeSnapshot {
                request_id: 71,
                timestamp_ms: 99,
                window_title: "Visual Studio Code".into(),
                process_id: 4120,
                nodes: vec![UiaNode {
                    id: 1,
                    name: "Run".into(),
                    automation_id: "btnRun".into(),
                    control_type: "Button".into(),
                    bounds: RectPx::new(10, 20, 80, 30),
                    is_enabled: true,
                    has_keyboard_focus: false,
                    is_selected: None,
                    window_hwnd: 12345,
                    value: None,
                }],
            }),
            WireMessage::ExecuteInput {
                request_id: 7,
                action: InputAction::Click {
                    button: MouseButton::Left,
                    count: 1,
                    x_norm: 500.0,
                    y_norm: 250.0,
                    modifiers: vec!["SHIFT".into()],
                    borrow: true,
                },
            },
            WireMessage::OverlayCommand(OverlayCommand::SetAnnotations {
                items: vec![AnnotationItem::HighlightBox {
                    x_norm: 100.0,
                    y_norm: 100.0,
                    w_norm: 200.0,
                    h_norm: 50.0,
                    color_rgb: 0x0038_BDF8,
                    label: Some("Target".into()),
                }],
                ttl_ms: 2500,
            }),
            WireMessage::OverlayCommand(OverlayCommand::ClearAnnotations),
            WireMessage::SafetyInterrupt(SafetyInterrupt::HumanMouseTakeover { delta_px: 28 }),
            WireMessage::SafetyInterrupt(SafetyInterrupt::DoubleEscapeKill),
            WireMessage::Ping { timestamp_ms: 1234 },
        ];

        for msg in samples {
            let framed = encode_framed(&msg).expect("encode_framed must succeed");
            let (decoded, consumed) = decode_framed(&framed).expect("decode_framed must succeed");
            assert_eq!(consumed, framed.len());
            assert_eq!(decoded, msg);
        }
    }

    #[test]
    fn roundtrip_phase5_variants() {
        let samples = vec![
            WireMessage::ExecuteInput {
                request_id: 9,
                action: InputAction::StrokePath {
                    points: vec![(120.0, 120.0), (220.0, 200.0), (320.0, 140.0)],
                    duration_ms: 280,
                    button: MouseButton::Left,
                    modifiers: vec!["SHIFT".into()],
                },
            },
            WireMessage::OverlayCommand(OverlayCommand::SetSpeechBubbles {
                user_text: Some("What is on my screen?".into()),
                assistant_text: Some("Zen Browser and Blender are open.".into()),
                action_text: Some("Focusing zen.exe".into()),
                ttl_ms: 8000,
            }),
            WireMessage::OverlayCommand(OverlayCommand::ClearSpeechBubbles),
            WireMessage::OverlayCommand(OverlayCommand::SetCursorRipple {
                x_norm: 420.0,
                y_norm: 310.0,
                color_rgb: 0x00FF_4D6D,
                ttl_ms: 650,
            }),
            WireMessage::OverlayCommand(OverlayCommand::UpdateHudStatus {
                state: AgentRunState::Acting,
                headline: "Drawing house in Blender".into(),
                latency_ms: Some(38),
                tier_badge: Some("Claude Pro · Tier 3".into()),
            }),
            WireMessage::RequestOcrRegion {
                request_id: 41,
                region: RectPx::new(-1280, 120, 420, 160),
            },
            WireMessage::OcrRegionSnapshot {
                request_id: 41,
                elapsed_ms: 23,
                words: vec![OcrWordBox {
                    text: "Don't Save".into(),
                    bounds: RectPx::new(-1100, 180, 90, 22),
                }],
            },
            WireMessage::RequestOcrSnapshot,
            WireMessage::OcrSnapshot {
                timestamp_ms: 555_123,
                elapsed_ms: 19,
                words: vec![OcrWordBox {
                    text: "YouTube".into(),
                    bounds: RectPx::new(40, 210, 84, 22),
                }],
            },
            WireMessage::ExecuteInput {
                request_id: 10,
                action: InputAction::Hover {
                    x_norm: 320.0,
                    y_norm: 180.0,
                    dwell_ms: 240,
                },
            },
            WireMessage::ExecuteInput {
                request_id: 11,
                action: InputAction::MouseButtonState {
                    button: MouseButton::Left,
                    pressed: true,
                    x_norm: 512.0,
                    y_norm: 420.0,
                },
            },
            WireMessage::ManageWindow {
                request_id: 12,
                target_hwnd: None,
                query: None,
                operation: WindowOperation::ShowDesktop,
            },
            WireMessage::ManageWindow {
                request_id: 13,
                target_hwnd: None,
                query: None,
                operation: WindowOperation::DismissOverlay,
            },
        ];

        for msg in samples {
            let framed = encode_framed(&msg).expect("encode_framed must succeed");
            let (decoded, consumed) = decode_framed(&framed).expect("decode_framed must succeed");
            assert_eq!(consumed, framed.len());
            assert_eq!(decoded, msg);
        }
    }

    /// Golden `MessagePack` bodies produced by `skyfall_brain.proto.encode_body` (Python).
    /// Byte-for-byte equality proves Rust and Python emit the identical wire layout.
    const GOLDEN_FRAME_EX: &str = "82a474797065b0726571756573745f6672616d655f6578a77061796c6f616482a96d61785f7769647468cd03c0ae696e636c7564655f637572736f72c2";
    const GOLDEN_ELEMENT_REQ: &str = "82a474797065b8726571756573745f656c656d656e745f61745f706f696e74a77061796c6f616483aa726571756573745f69644da6785f6e6f726dcb4080040000000000a6795f6e6f726dcb406f480000000000";
    const GOLDEN_ELEMENT_NONE: &str = "82a474797065b0656c656d656e745f61745f706f696e74a77061796c6f616483aa726571756573745f69644da46e6f6465c0af746f705f77696e646f775f68776e6400";
    const GOLDEN_ELEMENT_NODE: &str = "82a474797065b0656c656d656e745f61745f706f696e74a77061796c6f616483aa726571756573745f69644ea46e6f64658aa2696400a46e616d65a453656e64ad6175746f6d6174696f6e5f6964a773656e6442746eac636f6e74726f6c5f74797065a6427574746f6ea6626f756e647384a178d1f8f8a17928a5776964746860a668656967687420aa69735f656e61626c6564c3b26861735f6b6579626f6172645f666f637573c2ab69735f73656c6563746564c0ab77696e646f775f68776e64cd051fa576616c7565c0af746f705f77696e646f775f68776e64cd051f";
    const GOLDEN_PANEL_STOP: &str = "82a474797065b07361666574795f696e74657272757074a77061796c6f616481a56576656e74aa70616e656c5f73746f70";
    const GOLDEN_PANEL_TEXT: &str = "82a474797065b07361666574795f696e74657272757074a77061796c6f616482a56576656e74b470616e656c5f746578745f7375626d6974746564a664657461696c81a474657874ac6f70656e206e6f7465706164";
    const GOLDEN_PANEL_CLEAR: &str = "82a474797065b07361666574795f696e74657272757074a77061796c6f616481a56576656e74b170616e656c5f636c6561725f6d61726b73";
    /// Rust layout of `SetPanelStyle` (`font_scale` is an `f32` => `MessagePack` float32 `0xca`).
    const GOLDEN_PANEL_STYLE_RUST: &str = "82a474797065af6f7665726c61795f636f6d6d616e64a77061796c6f616482a3636d64af7365745f70616e656c5f7374796c65a46172677386aa666f6e745f7363616c65ca3fa00000a8746578745f726762ce00e6edf7a662675f726762ce000b1220a76f706163697479cce6a6616e63686f72ac626f74746f6d5f7269676874a96d61785f6c696e657306";
    /// Python layout of the same command (Python floats are always float64 `0xcb`).
    const GOLDEN_PANEL_STYLE_PY: &str = "82a474797065af6f7665726c61795f636f6d6d616e64a77061796c6f616482a3636d64af7365745f70616e656c5f7374796c65a46172677386aa666f6e745f7363616c65cb3ff4000000000000a8746578745f726762ce00e6edf7a662675f726762ce000b1220a76f706163697479cce6a6616e63686f72ac626f74746f6d5f7269676874a96d61785f6c696e657306";

    /// `SetActionSpeed { multiplier: 1.6 }` (f64 on both sides => float64 `0xcb`).
    const GOLDEN_ACTION_SPEED: &str = "82a474797065b07365745f616374696f6e5f7370656564a77061796c6f616481aa6d756c7469706c696572cb3ff999999999999a";

    fn hex_to_bytes(hex: &str) -> Vec<u8> {
        assert!(hex.len() % 2 == 0, "hex string must have even length");
        (0..hex.len())
            .step_by(2)
            .map(|i| u8::from_str_radix(&hex[i..i + 2], 16).expect("valid hex digit pair"))
            .collect()
    }

    fn sample_panel_style() -> WireMessage {
        WireMessage::OverlayCommand(OverlayCommand::SetPanelStyle {
            font_scale: 1.25,
            text_rgb: 0x00E6_EDF7,
            bg_rgb: 0x000B_1220,
            opacity: 230,
            anchor: PanelAnchor::BottomRight,
            max_lines: 6,
        })
    }

    fn phase7_golden_samples() -> Vec<(&'static str, WireMessage)> {
        vec![
            (
                GOLDEN_FRAME_EX,
                WireMessage::RequestFrameEx {
                    max_width: 960,
                    include_cursor: false,
                    front_hwnd: None,
                },
            ),
            (
                GOLDEN_ELEMENT_REQ,
                WireMessage::RequestElementAtPoint {
                    request_id: 77,
                    x_norm: 512.5,
                    y_norm: 250.25,
                },
            ),
            (
                GOLDEN_ELEMENT_NONE,
                WireMessage::ElementAtPoint {
                    request_id: 77,
                    node: None,
                    top_window_hwnd: 0,
                },
            ),
            (
                GOLDEN_ELEMENT_NODE,
                WireMessage::ElementAtPoint {
                    request_id: 78,
                    node: Some(UiaNode {
                        id: 0,
                        name: "Send".into(),
                        automation_id: "sendBtn".into(),
                        control_type: "Button".into(),
                        bounds: RectPx::new(-1800, 40, 96, 32),
                        is_enabled: true,
                    has_keyboard_focus: false,
                    is_selected: None,
                        window_hwnd: 1311,
                        value: None,
                    }),
                    top_window_hwnd: 1311,
                },
            ),
            (
                GOLDEN_PANEL_STOP,
                WireMessage::SafetyInterrupt(SafetyInterrupt::PanelStop),
            ),
            (
                GOLDEN_PANEL_TEXT,
                WireMessage::SafetyInterrupt(SafetyInterrupt::PanelTextSubmitted {
                    text: "open notepad".into(),
                }),
            ),
            (
                GOLDEN_PANEL_CLEAR,
                WireMessage::SafetyInterrupt(SafetyInterrupt::PanelClearMarks),
            ),
            ("82a474797065b27365745f74616b656f7665725f7761746368a77061796c6f616481a6616374697665c3", WireMessage::SetTakeoverWatch { active: true }),
            (GOLDEN_PANEL_STYLE_RUST, sample_panel_style()),
            (
                GOLDEN_ACTION_SPEED,
                WireMessage::SetActionSpeed { multiplier: 1.6 },
            ),
        ]
    }

    #[test]
    fn roundtrip_phase7_variants() {
        let mut samples: Vec<WireMessage> = phase7_golden_samples()
            .into_iter()
            .map(|(_, msg)| msg)
            .collect();
        for anchor in [
            PanelAnchor::TopCenter,
            PanelAnchor::TopLeft,
            PanelAnchor::TopRight,
            PanelAnchor::BottomCenter,
            PanelAnchor::BottomLeft,
            PanelAnchor::BottomRight,
        ] {
            samples.push(WireMessage::OverlayCommand(OverlayCommand::SetPanelStyle {
                font_scale: 0.75,
                text_rgb: 0x00FF_FFFF,
                bg_rgb: 0,
                opacity: 255,
                anchor,
                max_lines: 12,
            }));
        }
        samples.push(WireMessage::RequestFrameEx {
            max_width: 0,
            include_cursor: true,
            front_hwnd: None,
        });
        samples.push(WireMessage::RequestFrameEx {
            max_width: 0,
            include_cursor: false,
            front_hwnd: Some(0x0012_0456),
        });
        for multiplier in [0.6, 1.0, 1.6] {
            samples.push(WireMessage::SetActionSpeed { multiplier });
        }
        for (operation, text) in [
            (ControlOperation::Activate, String::new()),
            (ControlOperation::SetText, "Quarterly report".to_owned()),
        ] {
            samples.push(WireMessage::ExecuteInput {
                request_id: 9,
                action: InputAction::WindowControl {
                    node: UiaNode {
                        id: 0,
                        name: "Save".to_owned(),
                        automation_id: "save".to_owned(),
                        control_type: "Button".to_owned(),
                        bounds: RectPx::new(-1900, 10, 80, 30),
                        is_enabled: true,
                        has_keyboard_focus: false,
                        is_selected: None,
                        window_hwnd: 0x0012_0456,
                        value: None,
                    },
                    process_id: 4242,
                    operation,
                    text,
                },
            });
        }

        for msg in samples {
            let framed = encode_framed(&msg).expect("encode_framed must succeed");
            let (decoded, consumed) = decode_framed(&framed).expect("decode_framed must succeed");
            assert_eq!(consumed, framed.len());
            assert_eq!(decoded, msg);
        }
    }

    #[test]
    fn roundtrip_phase8_note_capsule_and_capture_commands() {
        let mut samples = vec![
            OverlayCommand::ShowNote {
                note_id: 7,
                text: "Click \"Save\" here - na\u{ef}ve \u{2713}".to_owned(),
                target: Some(NormRect {
                    x_norm: 120.5,
                    y_norm: 640.0,
                    w_norm: 80.25,
                    h_norm: 30.0,
                }),
                font_scale: 1.25,
                streaming: true,
                ttl_ms: 0,
            },
            OverlayCommand::ShowNote {
                note_id: u32::MAX,
                text: String::new(),
                target: None,
                font_scale: 0.6,
                streaming: false,
                ttl_ms: 8_000,
            },
            OverlayCommand::DismissNote { note_id: 3 },
            OverlayCommand::ClearNotes,
            OverlayCommand::SetCaptureVisible { visible: true },
            OverlayCommand::SetCaptureVisible { visible: false },
        ];
        for phase in [
            StatusPhase::Hidden,
            StatusPhase::Listening,
            StatusPhase::Thinking,
            StatusPhase::Looking,
            StatusPhase::Acting,
            StatusPhase::NeedsYou,
        ] {
            samples.push(OverlayCommand::SetStatusCapsule {
                phase,
                label: format!("{phase:?} label"),
            });
        }
        for cmd in samples {
            let msg = WireMessage::OverlayCommand(cmd);
            let framed = encode_framed(&msg).expect("encode_framed must succeed");
            let (decoded, consumed) = decode_framed(&framed).expect("decode_framed must succeed");
            assert_eq!(consumed, framed.len());
            assert_eq!(decoded, msg);
        }
    }

    #[test]
    fn phase8_commands_use_snake_case_tags_and_default_target() {
        #[derive(serde::Serialize)]
        struct NoteArgs {
            note_id: u32,
            text: &'static str,
            font_scale: f32,
            streaming: bool,
            ttl_ms: u32,
        }
        #[derive(serde::Serialize)]
        struct NoteWire {
            cmd: &'static str,
            args: NoteArgs,
        }
        let body = rmp_serde::to_vec_named(&OverlayCommand::SetStatusCapsule {
            phase: StatusPhase::NeedsYou,
            label: "x".to_owned(),
        })
        .expect("serialize");
        let text = String::from_utf8_lossy(&body);
        assert!(text.contains("set_status_capsule") && text.contains("needs_you"));
        let legacy = rmp_serde::to_vec_named(&NoteWire {
            cmd: "show_note",
            args: NoteArgs {
                note_id: 1,
                text: "hi",
                font_scale: 1.0,
                streaming: false,
                ttl_ms: 0,
            },
        })
        .expect("serialize");
        let note: OverlayCommand = rmp_serde::from_slice(&legacy).expect("target defaults");
        assert!(matches!(
            note,
            OverlayCommand::ShowNote { target: None, .. }
        ));
    }

    #[test]
    fn phase8_python_golden_bytes_decode_and_float_free_ones_match() {
        let note_full = "82a474797065af6f7665726c61795f636f6d6d616e64a77061796c6f616482a3636d64a973686f775f6e6f7465a46172677386a76e6f74655f696407a474657874aa436c69636b2053617665a674617267657484a6785f6e6f726dcb405e200000000000a6795f6e6f726dcb4084000000000000a6775f6e6f726dcb4054100000000000a6685f6e6f726dcb403e000000000000aa666f6e745f7363616c65cb3ff4000000000000a973747265616d696e67c3a674746c5f6d7300";
        let note_min = "82a474797065af6f7665726c61795f636f6d6d616e64a77061796c6f616482a3636d64a973686f775f6e6f7465a46172677386a76e6f74655f696402a474657874a26869a6746172676574c0aa666f6e745f7363616c65cb3ff0000000000000a973747265616d696e67c2a674746c5f6d73cd0fa0";
        let exact: [(&str, OverlayCommand); 4] = [
            ("82a474797065af6f7665726c61795f636f6d6d616e64a77061796c6f616482a3636d64ac6469736d6973735f6e6f7465a46172677381a76e6f74655f696403", OverlayCommand::DismissNote { note_id: 3 }),
            ("82a474797065af6f7665726c61795f636f6d6d616e64a77061796c6f616481a3636d64ab636c6561725f6e6f746573", OverlayCommand::ClearNotes),
            (
                "82a474797065af6f7665726c61795f636f6d6d616e64a77061796c6f616482a3636d64b27365745f7374617475735f63617073756c65a46172677382a57068617365a96e656564735f796f75a56c6162656ca84e65656420796f75",
                OverlayCommand::SetStatusCapsule {
                    phase: StatusPhase::NeedsYou,
                    label: "Need you".to_owned(),
                },
            ),
            ("82a474797065af6f7665726c61795f636f6d6d616e64a77061796c6f616482a3636d64b37365745f636170747572655f76697369626c65a46172677381a776697369626c65c3", OverlayCommand::SetCaptureVisible { visible: true }),
        ];
        for (hex, cmd) in exact {
            let msg = WireMessage::OverlayCommand(cmd);
            assert_eq!(
                rmp_serde::to_vec_named(&msg).expect("encode"),
                hex_to_bytes(hex),
                "Rust bytes must equal the Python bytes"
            );
            assert_eq!(decode_body(&hex_to_bytes(hex)).expect("decode"), msg);
        }
        // `font_scale` is f64 on the Python side and f32 in Rust, so those two only decode.
        assert_eq!(
            decode_body(&hex_to_bytes(note_full)).expect("decode"),
            WireMessage::OverlayCommand(OverlayCommand::ShowNote {
                note_id: 7,
                text: "Click Save".to_owned(),
                target: Some(NormRect {
                    x_norm: 120.5,
                    y_norm: 640.0,
                    w_norm: 80.25,
                    h_norm: 30.0,
                }),
                font_scale: 1.25,
                streaming: true,
                ttl_ms: 0,
            })
        );
        assert_eq!(
            decode_body(&hex_to_bytes(note_min)).expect("decode"),
            WireMessage::OverlayCommand(OverlayCommand::ShowNote {
                note_id: 2,
                text: "hi".to_owned(),
                target: None,
                font_scale: 1.0,
                streaming: false,
                ttl_ms: 4_000,
            })
        );
    }

    #[test]
    fn phase7_wire_bytes_match_python_golden_layout() {
        for (hex, msg) in phase7_golden_samples() {
            let body = rmp_serde::to_vec_named(&msg).expect("encode must succeed");
            assert_eq!(
                body,
                hex_to_bytes(hex),
                "Rust layout diverged from Python for {msg:?}"
            );
            let decoded = decode_body(&hex_to_bytes(hex)).expect("golden body must decode");
            assert_eq!(decoded, msg);
        }
    }

    #[test]
    fn python_float64_panel_style_decodes_into_f32() {
        let decoded =
            decode_body(&hex_to_bytes(GOLDEN_PANEL_STYLE_PY)).expect("python body must decode");
        assert_eq!(decoded, sample_panel_style());
    }

    #[test]
    fn panel_anchor_serializes_snake_case() {
        let cases = [
            (PanelAnchor::TopCenter, "top_center"),
            (PanelAnchor::TopLeft, "top_left"),
            (PanelAnchor::TopRight, "top_right"),
            (PanelAnchor::BottomCenter, "bottom_center"),
            (PanelAnchor::BottomLeft, "bottom_left"),
            (PanelAnchor::BottomRight, "bottom_right"),
        ];
        for (anchor, name) in cases {
            let body = rmp_serde::to_vec_named(&anchor).expect("encode anchor");
            let as_str: String = rmp_serde::from_slice(&body).expect("anchor is a msgpack string");
            assert_eq!(as_str, name);
        }
        assert_eq!(PanelAnchor::default(), PanelAnchor::TopCenter);
    }

    #[test]
    fn unknown_panel_anchor_is_rejected() {
        let mut bad = hex_to_bytes(GOLDEN_PANEL_STYLE_RUST);
        // Replace "bottom_right" (12 bytes) with "bottom_xxxxx" in place.
        let needle = b"bottom_right";
        let pos = bad
            .windows(needle.len())
            .position(|w| w == needle)
            .expect("anchor string present");
        bad[pos + 7..pos + 12].copy_from_slice(b"xxxxx");
        assert!(matches!(decode_body(&bad), Err(ProtoError::Decode(_))));
    }

    #[test]
    fn panel_style_clamps_match_spec() {
        assert!((clamp_panel_font_scale(0.1) - 0.6).abs() < f32::EPSILON);
        assert!((clamp_panel_font_scale(9.0) - 2.5).abs() < f32::EPSILON);
        assert!((clamp_panel_font_scale(1.3) - 1.3).abs() < f32::EPSILON);
        assert!((clamp_panel_font_scale(f32::NAN) - 1.0).abs() < f32::EPSILON);
        assert!((clamp_panel_font_scale(f32::INFINITY) - 1.0).abs() < f32::EPSILON);
        assert_eq!(clamp_panel_opacity(0), 40);
        assert_eq!(clamp_panel_opacity(39), 40);
        assert_eq!(clamp_panel_opacity(200), 200);
        assert_eq!(clamp_panel_opacity(255), 255);
        assert_eq!(clamp_panel_max_lines(0), 1);
        assert_eq!(clamp_panel_max_lines(5), 5);
        assert_eq!(clamp_panel_max_lines(200), 12);
    }
}
