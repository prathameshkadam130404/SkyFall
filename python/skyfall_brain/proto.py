"""1-to-1 MessagePack wire protocol parity with Rust `skyfall-proto`."""

from __future__ import annotations

import math
import struct
from enum import StrEnum
from typing import Annotated, Any, Literal

import msgpack
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

PROTOCOL_VERSION: int = 6
MAX_WIRE_FRAME_BYTES: int = 16 * 1024 * 1024


class ProtocolError(ValueError):
    """Raised when a wire frame is malformed or exceeds bounds."""


class StrictModel(BaseModel):
    """Base Pydantic model enforcing strict field validation."""

    model_config = ConfigDict(extra="forbid", frozen=False)


class RectPx(StrictModel):
    """Physical virtual-desktop rectangle (supports negative secondary-display coordinates)."""

    x: int
    y: int
    width: int = Field(ge=0)
    height: int = Field(ge=0)

    def norm_to_px(self, x_norm: float, y_norm: float) -> tuple[int, int]:
        """Map normalized [0.0, 1000.0] coordinates into virtual-desktop pixels."""
        nx = max(0.0, min(1000.0, x_norm)) / 1000.0
        ny = max(0.0, min(1000.0, y_norm)) / 1000.0
        span_x = max(1, self.width) - 1
        span_y = max(1, self.height) - 1
        return (self.x + round(nx * span_x), self.y + round(ny * span_y))


class ImageFormat(StrEnum):
    JPEG = "jpeg"
    PNG = "png"
    RAW_BGRA = "raw_bgra"


class MouseButton(StrEnum):
    LEFT = "left"
    RIGHT = "right"
    MIDDLE = "middle"


class AgentRunState(StrEnum):
    IDLE = "idle"
    LISTENING = "listening"
    ACTING = "acting"
    PAUSED_BY_HUMAN = "paused_by_human"
    EMERGENCY_KILLED = "emergency_killed"


class PanelAnchor(StrEnum):
    TOP_CENTER = "top_center"
    TOP_LEFT = "top_left"
    TOP_RIGHT = "top_right"
    BOTTOM_CENTER = "bottom_center"
    BOTTOM_LEFT = "bottom_left"
    BOTTOM_RIGHT = "bottom_right"


PANEL_FONT_SCALE_MIN: float = 0.6
PANEL_FONT_SCALE_MAX: float = 2.5
PANEL_OPACITY_MIN: int = 40
PANEL_MAX_LINES_MIN: int = 1
PANEL_MAX_LINES_MAX: int = 12


def clamp_panel_font_scale(font_scale: float) -> float:
    """Mirror Rust `clamp_panel_font_scale`: clamp to 0.6..=2.5, non-finite maps to 1.0."""
    if not math.isfinite(font_scale):
        return 1.0
    return max(PANEL_FONT_SCALE_MIN, min(PANEL_FONT_SCALE_MAX, font_scale))


def clamp_panel_opacity(opacity: int) -> int:
    """Mirror Rust `clamp_panel_opacity`: clamp to 40..=255."""
    return max(PANEL_OPACITY_MIN, min(255, opacity))


def clamp_panel_max_lines(max_lines: int) -> int:
    """Mirror Rust `clamp_panel_max_lines`: clamp to 1..=12."""
    return max(PANEL_MAX_LINES_MIN, min(PANEL_MAX_LINES_MAX, max_lines))


class FramePacket(StrictModel):
    seq: int = Field(ge=0)
    timestamp_ms: int = Field(ge=0)
    width: int = Field(ge=0)
    height: int = Field(ge=0)
    dirty_ratio: float
    dirty_bbox: RectPx | None = None
    format: ImageFormat
    data: bytes


class WindowOperation(StrEnum):
    FOCUS = "focus"
    RESTORE = "restore"
    MINIMIZE = "minimize"
    MAXIMIZE = "maximize"
    CLOSE = "close"
    SNAP_LEFT = "snap_left"
    SNAP_RIGHT = "snap_right"
    SNAP_TOP_LEFT = "snap_top_left"
    SNAP_TOP_RIGHT = "snap_top_right"
    SNAP_BOTTOM_LEFT = "snap_bottom_left"
    SNAP_BOTTOM_RIGHT = "snap_bottom_right"
    SHOW_DESKTOP = "show_desktop"
    DISMISS_OVERLAY = "dismiss_overlay"


class WindowInfo(StrictModel):
    hwnd: int = Field(ge=0)
    process_id: int = Field(ge=0)
    process_name: str
    title: str
    class_name: str
    bounds: RectPx
    is_foreground: bool
    is_minimized: bool
    is_maximized: bool
    z_order: int = Field(ge=0)
    is_topmost: bool = False
    is_overlay: bool = False
    owner_hwnd: int = Field(default=0, ge=0)


class UiaNode(StrictModel):
    id: int = Field(ge=0)
    name: str
    automation_id: str
    control_type: str
    bounds: RectPx
    is_enabled: bool
    has_keyboard_focus: bool = False
    is_selected: bool | None = None
    window_hwnd: int = Field(default=0, ge=0)
    value: str | None = None
    """Current text of an editable field or combo box (never a password field's)."""


class UiaTreeSnapshot(StrictModel):
    request_id: int = Field(default=0, ge=0, le=2**64 - 1)
    timestamp_ms: int = Field(ge=0)
    window_title: str
    process_id: int = Field(ge=0)
    nodes: list[UiaNode]


class ActivateControlAction(StrictModel):
    """Revalidate a foreground UIA control before invoking it without pointer input."""

    action: Literal["activate_control"] = "activate_control"
    process_id: int = Field(gt=0)
    node: UiaNode
    x_norm: float = Field(ge=0, le=1000)
    y_norm: float = Field(ge=0, le=1000)


class ControlOperation(StrEnum):
    """What a `WindowControlAction` does to its control."""

    ACTIVATE = "activate"
    SET_TEXT = "set_text"


class WindowControlAction(StrictModel):
    """Act on a named control in its own window through UI Automation (no mouse, no keys).

    Works on a window behind others: the control is found again by identity inside
    `node.window_hwnd`. `activate` presses, toggles, selects or expands it; `set_text` replaces
    an editable field's text and is confirmed by reading it back.
    """

    action: Literal["window_control"] = "window_control"
    node: UiaNode
    process_id: int = Field(gt=0)
    operation: ControlOperation
    text: str = ""


class MoveNormalizedAction(StrictModel):
    action: Literal["move_normalized"] = "move_normalized"
    x_norm: float
    y_norm: float


class ClickAction(StrictModel):
    action: Literal["click"] = "click"
    button: MouseButton
    count: int = Field(ge=1, le=3)
    x_norm: float
    y_norm: float
    modifiers: list[str] = Field(default_factory=list)
    borrow: bool = False
    """Jump to the target, click, and put the user's pointer straight back."""


class DragAction(StrictModel):
    action: Literal["drag"] = "drag"
    start_x_norm: float
    start_y_norm: float
    end_x_norm: float
    end_y_norm: float
    duration_ms: int = Field(ge=0)
    button: MouseButton = MouseButton.LEFT
    modifiers: list[str] = Field(default_factory=list)


class ScrollAction(StrictModel):
    target_hwnd: int = 0
    process_id: int = 0
    action: Literal["scroll"] = "scroll"
    delta_x: int
    delta_y: int
    x_norm: float
    y_norm: float


class TypeTextAction(StrictModel):
    action: Literal["type_text"] = "type_text"
    text: str


class KeyChordAction(StrictModel):
    action: Literal["key_chord"] = "key_chord"
    keys: list[str]


class StrokePathAction(StrictModel):
    action: Literal["stroke_path"] = "stroke_path"
    points: list[tuple[float, float]] = Field(min_length=2)
    duration_ms: int = Field(default=350, ge=0)
    button: MouseButton = MouseButton.LEFT
    modifiers: list[str] = Field(default_factory=list)


class HoverAction(StrictModel):
    action: Literal["hover"] = "hover"
    x_norm: float
    y_norm: float
    dwell_ms: int = Field(default=180, ge=0, le=5000)


class MouseButtonStateAction(StrictModel):
    action: Literal["mouse_button_state"] = "mouse_button_state"
    button: MouseButton = MouseButton.LEFT
    pressed: bool
    x_norm: float
    y_norm: float


InputAction = (
    ActivateControlAction
    | WindowControlAction
    | MoveNormalizedAction
    | ClickAction
    | DragAction
    | ScrollAction
    | TypeTextAction
    | KeyChordAction
    | StrokePathAction
    | HoverAction
    | MouseButtonStateAction
)


class HighlightBoxItem(StrictModel):
    kind: Literal["highlight_box"] = "highlight_box"
    x_norm: float
    y_norm: float
    w_norm: float
    h_norm: float
    color_rgb: int = Field(ge=0, le=0xFFFFFF)
    label: str | None = None


class CircleTargetItem(StrictModel):
    kind: Literal["circle_target"] = "circle_target"
    x_norm: float
    y_norm: float
    radius_px: int = Field(ge=1, le=65535)
    radius_x_px: int | None = Field(default=None, ge=1, le=65535)
    color_rgb: int = Field(ge=0, le=0xFFFFFF)
    label: str | None = None


class ArrowGuideItem(StrictModel):
    kind: Literal["arrow_guide"] = "arrow_guide"
    from_x_norm: float
    from_y_norm: float
    to_x_norm: float
    to_y_norm: float
    color_rgb: int = Field(ge=0, le=0xFFFFFF)


class FloatingLabelItem(StrictModel):
    kind: Literal["floating_label"] = "floating_label"
    font_scale: float = Field(default=1.0, ge=0.6, le=2.5)
    x_norm: float
    y_norm: float
    text: str
    color_rgb: int = Field(ge=0, le=0xFFFFFF)


class InkPathItem(StrictModel):
    kind: Literal["ink_path"] = "ink_path"
    strokes: list[list[tuple[float, float]]] = Field(min_length=1, max_length=12)
    color_rgb: int = Field(ge=0, le=0xFFFFFF)


class AssistantPointerItem(StrictModel):
    kind: Literal["assistant_pointer"] = "assistant_pointer"
    x_norm: float = Field(ge=0, le=1000)
    y_norm: float = Field(ge=0, le=1000)


AnnotationItem = (
    InkPathItem
    | AssistantPointerItem
    | HighlightBoxItem
    | CircleTargetItem
    | ArrowGuideItem
    | FloatingLabelItem
)


class SetAnnotationsCmd(StrictModel):
    cmd: Literal["set_annotations"] = "set_annotations"
    items: list[AnnotationItem]
    ttl_ms: int = Field(ge=0)


class ClearAnnotationsCmd(StrictModel):
    cmd: Literal["clear_annotations"] = "clear_annotations"


class UpdateHudStatusCmd(StrictModel):
    cmd: Literal["update_hud_status"] = "update_hud_status"
    state: AgentRunState
    headline: str
    latency_ms: int | None = None
    tier_badge: str | None = None


class SetSpeechBubblesCmd(StrictModel):
    cmd: Literal["set_speech_bubbles"] = "set_speech_bubbles"
    user_text: str | None = None
    assistant_text: str | None = None
    action_text: str | None = None
    ttl_ms: int = Field(default=8000, ge=0)


class ClearSpeechBubblesCmd(StrictModel):
    cmd: Literal["clear_speech_bubbles"] = "clear_speech_bubbles"


class SetCursorRippleCmd(StrictModel):
    cmd: Literal["set_cursor_ripple"] = "set_cursor_ripple"
    x_norm: float
    y_norm: float
    color_rgb: int = Field(default=0x38BDF8, ge=0, le=0xFFFFFF)
    ttl_ms: int = Field(default=650, ge=0)


class SetPanelStyleCmd(StrictModel):
    """Restyle the conversation panel (the overlay clamps values into their documented ranges)."""

    cmd: Literal["set_panel_style"] = "set_panel_style"
    font_scale: float
    text_rgb: int = Field(ge=0, le=0xFFFFFF)
    bg_rgb: int = Field(ge=0, le=0xFFFFFF)
    opacity: int = Field(ge=0, le=255)
    anchor: PanelAnchor
    max_lines: int = Field(ge=0, le=255)


NOTE_TEXT_MAX_CHARS = 2_000
CAPSULE_LABEL_MAX_CHARS = 80


class NormRect(StrictModel):
    """Normalized [0..1000] virtual-desktop rectangle (mirrors Rust `NormRect`)."""

    x_norm: float
    y_norm: float
    w_norm: float = Field(ge=0)
    h_norm: float = Field(ge=0)


class StatusPhase(StrEnum):
    HIDDEN = "hidden"
    LISTENING = "listening"
    THINKING = "thinking"
    LOOKING = "looking"
    ACTING = "acting"
    NEEDS_YOU = "needs_you"


class ShowNoteCmd(StrictModel):
    """Skydive-style note beside `target` (or the cursor). Same `note_id` updates in place."""

    cmd: Literal["show_note"] = "show_note"
    note_id: int = Field(ge=0, le=0xFFFFFFFF)
    text: str = Field(max_length=NOTE_TEXT_MAX_CHARS)
    target: NormRect | None = None
    font_scale: float = 1.0
    streaming: bool = False
    ttl_ms: int = Field(default=4_000, ge=0, le=0xFFFFFFFF)


class DismissNoteCmd(StrictModel):
    cmd: Literal["dismiss_note"] = "dismiss_note"
    note_id: int = Field(ge=0, le=0xFFFFFFFF)


class ClearNotesCmd(StrictModel):
    cmd: Literal["clear_notes"] = "clear_notes"


class SetStatusCapsuleCmd(StrictModel):
    cmd: Literal["set_status_capsule"] = "set_status_capsule"
    phase: StatusPhase
    label: str = Field(default="", max_length=CAPSULE_LABEL_MAX_CHARS)


class SetCaptureVisibleCmd(StrictModel):
    cmd: Literal["set_capture_visible"] = "set_capture_visible"
    visible: bool


OverlayCommand = (
    SetAnnotationsCmd
    | ClearAnnotationsCmd
    | UpdateHudStatusCmd
    | SetSpeechBubblesCmd
    | ClearSpeechBubblesCmd
    | SetCursorRippleCmd
    | SetPanelStyleCmd
    | ShowNoteCmd
    | DismissNoteCmd
    | ClearNotesCmd
    | SetStatusCapsuleCmd
    | SetCaptureVisibleCmd
)


class HumanMouseTakeoverEvent(StrictModel):
    event: Literal["human_mouse_takeover"] = "human_mouse_takeover"
    delta_px: int = Field(ge=0)


class DoubleEscapeKillEvent(StrictModel):
    event: Literal["double_escape_kill"] = "double_escape_kill"


class HotkeyToggleEvent(StrictModel):
    event: Literal["hotkey_toggle"] = "hotkey_toggle"


class PausedByPolicyEvent(StrictModel):
    event: Literal["paused_by_policy"] = "paused_by_policy"
    reason: str


class ResumeSessionEvent(StrictModel):
    event: Literal["resume_session"] = "resume_session"


class PanelStopEvent(StrictModel):
    """The user clicked the panel's Stop button."""

    event: Literal["panel_stop"] = "panel_stop"


class PanelTextSubmittedEvent(StrictModel):
    """The user typed text into the panel and pressed Enter."""

    event: Literal["panel_text_submitted"] = "panel_text_submitted"
    text: str


class PanelClearMarksEvent(StrictModel):
    """The user clicked the panel's "Clear marks" button."""

    event: Literal["panel_clear_marks"] = "panel_clear_marks"


SafetyInterrupt = (
    HumanMouseTakeoverEvent
    | DoubleEscapeKillEvent
    | HotkeyToggleEvent
    | PausedByPolicyEvent
    | ResumeSessionEvent
    | PanelStopEvent
    | PanelTextSubmittedEvent
    | PanelClearMarksEvent
)

_UNIT_SAFETY_EVENTS: frozenset[str] = frozenset(
    {"double_escape_kill", "hotkey_toggle", "resume_session", "panel_stop", "panel_clear_marks"}
)
_UNIT_OVERLAY_COMMANDS: frozenset[str] = frozenset(
    {"clear_annotations", "clear_speech_bubbles", "clear_notes"}
)


class AuthHello(StrictModel):
    protocol_version: int = Field(ge=1)
    token: str


class AuthAck(StrictModel):
    accepted: bool
    session_id: str
    virtual_screen: RectPx
    dpi_scale: float
    error: str | None = None


class RequestFrameMsg(StrictModel):
    type: Literal["request_frame"] = "request_frame"


class AuthHelloMsg(StrictModel):
    type: Literal["auth_hello"] = "auth_hello"
    payload: AuthHello


class AuthAckMsg(StrictModel):
    type: Literal["auth_ack"] = "auth_ack"
    payload: AuthAck


class FramePacketMsg(StrictModel):
    type: Literal["frame_packet"] = "frame_packet"
    payload: FramePacket


class RequestUiaSnapshotPayload(StrictModel):
    request_id: int = Field(default=0, ge=0, le=2**64 - 1)
    foreground_only: bool = True
    target_hwnd: int | None = None
    window_query: str | None = None


class RequestUiaSnapshotMsg(StrictModel):
    type: Literal["request_uia_snapshot"] = "request_uia_snapshot"
    payload: RequestUiaSnapshotPayload


class UiaTreeSnapshotMsg(StrictModel):
    type: Literal["uia_tree_snapshot"] = "uia_tree_snapshot"
    payload: UiaTreeSnapshot


class OcrWordBox(StrictModel):
    text: str
    bounds: RectPx


class RequestOcrSnapshotMsg(StrictModel):
    type: Literal["request_ocr_snapshot"] = "request_ocr_snapshot"


class OcrSnapshotPayload(StrictModel):
    timestamp_ms: int = Field(ge=0)
    elapsed_ms: int = Field(ge=0)
    words: list[OcrWordBox]


class OcrSnapshotMsg(StrictModel):
    type: Literal["ocr_snapshot"] = "ocr_snapshot"
    payload: OcrSnapshotPayload


class RequestOcrRegionPayload(StrictModel):
    request_id: int = Field(ge=0)
    region: RectPx


class RequestOcrRegionMsg(StrictModel):
    """OCR of one virtual-desktop rectangle only (fast: tens of milliseconds)."""

    type: Literal["request_ocr_region"] = "request_ocr_region"
    payload: RequestOcrRegionPayload


class OcrRegionSnapshotPayload(StrictModel):
    request_id: int = Field(ge=0)
    elapsed_ms: int = Field(ge=0)
    words: list[OcrWordBox]


class OcrRegionSnapshotMsg(StrictModel):
    type: Literal["ocr_region_snapshot"] = "ocr_region_snapshot"
    payload: OcrRegionSnapshotPayload


class RequestWindowListMsg(StrictModel):
    type: Literal["request_window_list"] = "request_window_list"


class WindowListSnapshotPayload(StrictModel):
    timestamp_ms: int = Field(ge=0)
    windows: list[WindowInfo]


class WindowListSnapshotMsg(StrictModel):
    type: Literal["window_list_snapshot"] = "window_list_snapshot"
    payload: WindowListSnapshotPayload


class ManageWindowPayload(StrictModel):
    request_id: int = Field(ge=0)
    target_hwnd: int | None = None
    query: str | None = None
    operation: WindowOperation


class ManageWindowMsg(StrictModel):
    type: Literal["manage_window"] = "manage_window"
    payload: ManageWindowPayload


class WindowActionResultPayload(StrictModel):
    request_id: int = Field(ge=0)
    ok: bool
    matched_window: WindowInfo | None = None
    error: str | None = None


class WindowActionResultMsg(StrictModel):
    type: Literal["window_action_result"] = "window_action_result"
    payload: WindowActionResultPayload


class ExecuteInputPayload(StrictModel):
    request_id: int = Field(ge=0)
    action: Annotated[InputAction, Field(discriminator="action")]


class ExecuteInputMsg(StrictModel):
    type: Literal["execute_input"] = "execute_input"
    payload: ExecuteInputPayload


class InputResultPayload(StrictModel):
    request_id: int = Field(ge=0)
    ok: bool
    error: str | None = None


class InputResultMsg(StrictModel):
    type: Literal["input_result"] = "input_result"
    payload: InputResultPayload


class OverlayCommandMsg(StrictModel):
    type: Literal["overlay_command"] = "overlay_command"
    payload: Annotated[OverlayCommand, Field(discriminator="cmd")]


class SafetyInterruptMsg(StrictModel):
    type: Literal["safety_interrupt"] = "safety_interrupt"
    payload: Annotated[SafetyInterrupt, Field(discriminator="event")]


class PingPayload(StrictModel):
    timestamp_ms: int = Field(ge=0)


class PingMsg(StrictModel):
    type: Literal["ping"] = "ping"
    payload: PingPayload


class PongMsg(StrictModel):
    type: Literal["pong"] = "pong"
    payload: PingPayload


class RequestFrameExPayload(StrictModel):
    """`max_width = 0` requests native resolution; `include_cursor=False` skips the cursor composite."""

    max_width: int = Field(ge=0, le=0xFFFFFFFF)
    include_cursor: bool
    # Draw this window's own content over the frame, as if it were in front.
    front_hwnd: int | None = Field(default=None, ge=0)


class RequestFrameExMsg(StrictModel):
    type: Literal["request_frame_ex"] = "request_frame_ex"
    payload: RequestFrameExPayload


class RequestElementAtPointPayload(StrictModel):
    """Normalized `[0..1000]` virtual-desktop hit-test coordinates."""

    request_id: int = Field(ge=0)
    x_norm: float
    y_norm: float


class RequestElementAtPointMsg(StrictModel):
    type: Literal["request_element_at_point"] = "request_element_at_point"
    payload: RequestElementAtPointPayload


class ElementAtPointPayload(StrictModel):
    """UIA element under a point (`node.id == 0`) and the root-owner top-level window HWND."""

    request_id: int = Field(ge=0)
    node: UiaNode | None = None
    top_window_hwnd: int = Field(default=0, ge=0)


class ElementAtPointMsg(StrictModel):
    type: Literal["element_at_point"] = "element_at_point"
    payload: ElementAtPointPayload


ACTION_SPEED_MULTIPLIER_MIN = 0.4
ACTION_SPEED_MULTIPLIER_MAX = 2.0


class SetTakeoverWatchPayload(StrictModel):
    active: bool


class SetTakeoverWatchMsg(StrictModel):
    type: Literal["set_takeover_watch"] = "set_takeover_watch"
    payload: SetTakeoverWatchPayload


class SetActionSpeedPayload(StrictModel):
    """Global cursor-glide duration multiplier (daemon clamps to 0.4..=2.0; 1.0 = default)."""

    multiplier: float = Field(ge=ACTION_SPEED_MULTIPLIER_MIN, le=ACTION_SPEED_MULTIPLIER_MAX)


class SetActionSpeedMsg(StrictModel):
    type: Literal["set_action_speed"] = "set_action_speed"
    payload: SetActionSpeedPayload


WireMessage = Annotated[
    AuthHelloMsg
    | AuthAckMsg
    | RequestFrameMsg
    | FramePacketMsg
    | RequestUiaSnapshotMsg
    | UiaTreeSnapshotMsg
    | RequestWindowListMsg
    | WindowListSnapshotMsg
    | RequestOcrSnapshotMsg
    | OcrSnapshotMsg
    | RequestOcrRegionMsg
    | OcrRegionSnapshotMsg
    | ManageWindowMsg
    | WindowActionResultMsg
    | ExecuteInputMsg
    | InputResultMsg
    | OverlayCommandMsg
    | SafetyInterruptMsg
    | PingMsg
    | PongMsg
    | RequestFrameExMsg
    | RequestElementAtPointMsg
    | ElementAtPointMsg
    | SetTakeoverWatchMsg
    | SetActionSpeedMsg,
    Field(discriminator="type"),
]

_WIRE_ADAPTER: TypeAdapter[WireMessage] = TypeAdapter(WireMessage)


def _as_dict(value: object, context: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ProtocolError(f"Expected mapping for {context}, got {type(value).__name__}")
    return dict(value)


def _to_rust_wire_dict(msg: WireMessage) -> dict[str, Any]:
    """Convert Pydantic WireMessage into Rust `#[serde(tag='type', content='payload')]` map layout."""
    raw = msg.model_dump(mode="python")
    mtype = raw["type"]
    if mtype in ("request_frame", "request_window_list", "request_ocr_snapshot"):
        return {"type": mtype}

    payload = raw["payload"]
    if mtype == "request_frame_ex" and payload.get("front_hwnd") is None:
        payload = {k: v for k, v in payload.items() if k != "front_hwnd"}
    if mtype == "execute_input":
        act = dict(payload["action"])
        act_tag = act.pop("action")
        payload = {"request_id": payload["request_id"], "action": {"action": act_tag, "params": act}}
    elif mtype == "overlay_command":
        cmd_dict = dict(payload)
        cmd_tag = cmd_dict.pop("cmd")
        if cmd_tag in _UNIT_OVERLAY_COMMANDS:
            payload = {"cmd": cmd_tag}
        elif cmd_tag == "set_annotations":
            items = []
            for item in cmd_dict["items"]:
                item_copy = dict(item)
                kind = item_copy.pop("kind")
                items.append({"kind": kind, "props": item_copy})
            payload = {"cmd": "set_annotations", "args": {"items": items, "ttl_ms": cmd_dict["ttl_ms"]}}
        else:
            payload = {"cmd": cmd_tag, "args": cmd_dict}
    elif mtype == "safety_interrupt":
        ev_dict = dict(payload)
        ev_tag = ev_dict.pop("event")
        payload = {"event": ev_tag} if ev_tag in _UNIT_SAFETY_EVENTS else {"event": ev_tag, "detail": ev_dict}

    return {"type": mtype, "payload": payload}


def _from_rust_wire_dict(raw: dict[str, Any]) -> WireMessage:
    """Normalize Rust `#[serde(tag, content)]` adjacently tagged enums into flat Pydantic dicts."""
    if "type" not in raw:
        raise ProtocolError("Wire message must be a map containing 'type'")

    mtype = raw["type"]
    if mtype == "request_frame":
        return RequestFrameMsg()
    if mtype == "request_window_list":
        return RequestWindowListMsg()
    if mtype == "request_ocr_snapshot":
        return RequestOcrSnapshotMsg()

    raw_payload = raw.get("payload")
    payload = _as_dict({} if raw_payload is None else raw_payload, "payload")

    try:
        if mtype == "execute_input":
            act_raw = _as_dict(payload.get("action"), "execute_input.action")
            act_tag = act_raw.get("action")
            if not isinstance(act_tag, str):
                raise ProtocolError("Missing string 'action' tag in execute_input")
            raw_params = act_raw.get("params")
            params = _as_dict({} if raw_params is None else raw_params, "execute_input.params")
            params["action"] = act_tag
            payload["action"] = params
        elif mtype == "overlay_command":
            cmd_raw = _as_dict(payload, "overlay_command")
            cmd_tag = cmd_raw.get("cmd")
            if not isinstance(cmd_tag, str):
                raise ProtocolError("Missing string 'cmd' tag in overlay_command")
            raw_args = cmd_raw.get("args")
            args = _as_dict({} if raw_args is None else raw_args, "overlay_command.args")
            args["cmd"] = cmd_tag
            if cmd_tag == "set_annotations":
                raw_items = args.get("items", [])
                if not isinstance(raw_items, list):
                    raise ProtocolError("Expected list for set_annotations.items")
                flat_items: list[dict[str, Any]] = []
                for item in raw_items:
                    item_map = _as_dict(item, "annotation item")
                    kind_tag = item_map.get("kind")
                    if not isinstance(kind_tag, str):
                        raise ProtocolError("Missing string 'kind' tag in annotation item")
                    raw_props = item_map.get("props")
                    props = _as_dict({} if raw_props is None else raw_props, "annotation props")
                    props["kind"] = kind_tag
                    flat_items.append(props)
                args["items"] = flat_items
            payload = args
        elif mtype == "safety_interrupt":
            ev_raw = _as_dict(payload, "safety_interrupt")
            ev_tag = ev_raw.get("event")
            if not isinstance(ev_tag, str):
                raise ProtocolError("Missing string 'event' tag in safety_interrupt")
            raw_detail = ev_raw.get("detail")
            detail = _as_dict({} if raw_detail is None else raw_detail, "safety_interrupt.detail")
            detail["event"] = ev_tag
            payload = detail

        normalized = {"type": mtype, "payload": payload}
        return _WIRE_ADAPTER.validate_python(normalized)
    except ValidationError as exc:
        raise ProtocolError(f"Wire message validation failed: {exc}") from exc


def encode_body(msg: WireMessage) -> bytes:
    """Encode a WireMessage to raw MessagePack bytes (without 4-byte length header)."""
    wire_dict = _to_rust_wire_dict(msg)
    body: bytes = msgpack.packb(wire_dict, use_bin_type=True)
    if not body:
        raise ProtocolError("Encoded wire body cannot be empty")
    if len(body) > MAX_WIRE_FRAME_BYTES:
        raise ProtocolError(f"Wire frame size {len(body)} exceeds max {MAX_WIRE_FRAME_BYTES}")
    return body


def encode_framed(msg: WireMessage) -> bytes:
    """Encode a WireMessage with a 4-byte big-endian length prefix."""
    body = encode_body(msg)
    return struct.pack(">I", len(body)) + body


def decode_body(body: bytes) -> WireMessage:
    """Decode a raw MessagePack body into a typed WireMessage."""
    if not body:
        raise ProtocolError("Wire frame body cannot be empty")
    if len(body) > MAX_WIRE_FRAME_BYTES:
        raise ProtocolError(f"Wire frame size {len(body)} exceeds max {MAX_WIRE_FRAME_BYTES}")
    try:
        unpacked = msgpack.unpackb(body, raw=False)
    except Exception as exc:
        raise ProtocolError(f"Malformed MessagePack payload: {exc}") from exc
    if not isinstance(unpacked, dict):
        raise ProtocolError("Top-level MessagePack frame must be a map")
    return _from_rust_wire_dict(unpacked)


def decode_framed(buf: bytes) -> tuple[WireMessage, int]:
    """Decode a 4-byte length-prefixed wire frame, returning (WireMessage, bytes_consumed)."""
    if len(buf) < 4:
        raise ProtocolError("Missing 4-byte length header")
    (length,) = struct.unpack(">I", buf[:4])
    if length == 0:
        raise ProtocolError("Wire frame cannot have zero length")
    if length > MAX_WIRE_FRAME_BYTES:
        raise ProtocolError(f"Wire frame size {length} exceeds max {MAX_WIRE_FRAME_BYTES}")
    if len(buf) < 4 + length:
        raise ProtocolError("Truncated frame body")
    msg = decode_body(buf[4 : 4 + length])
    return msg, 4 + length
