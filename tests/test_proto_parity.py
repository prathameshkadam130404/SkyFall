"""Parity and schema validation tests for `skyfall_brain.proto` and `skyfall_brain.config`."""

from __future__ import annotations

import asyncio
import contextlib
import math
import struct
from collections.abc import Awaitable, Callable
from pathlib import Path

import msgpack
import pytest

from skyfall_brain.config import load_config
from skyfall_brain.ipc_client import DaemonClientError, SkyFallIpcClient
from skyfall_brain.proto import (
    PROTOCOL_VERSION,
    AgentRunState,
    ArrowGuideItem,
    AssistantPointerItem,
    AuthAck,
    AuthAckMsg,
    AuthHello,
    AuthHelloMsg,
    CircleTargetItem,
    ClearAnnotationsCmd,
    ClearNotesCmd,
    ClearSpeechBubblesCmd,
    ClickAction,
    DismissNoteCmd,
    DoubleEscapeKillEvent,
    DragAction,
    ElementAtPointMsg,
    ElementAtPointPayload,
    ExecuteInputMsg,
    ExecuteInputPayload,
    FloatingLabelItem,
    FramePacket,
    FramePacketMsg,
    HighlightBoxItem,
    HotkeyToggleEvent,
    HoverAction,
    HumanMouseTakeoverEvent,
    ImageFormat,
    InputResultMsg,
    InputResultPayload,
    KeyChordAction,
    ManageWindowMsg,
    ManageWindowPayload,
    MouseButton,
    MouseButtonStateAction,
    MoveNormalizedAction,
    NormRect,
    OcrRegionSnapshotMsg,
    OcrRegionSnapshotPayload,
    OcrSnapshotMsg,
    OcrSnapshotPayload,
    OcrWordBox,
    OverlayCommandMsg,
    PanelAnchor,
    PanelClearMarksEvent,
    PanelStopEvent,
    PanelTextSubmittedEvent,
    PausedByPolicyEvent,
    PingMsg,
    PingPayload,
    PongMsg,
    ProtocolError,
    RectPx,
    RequestElementAtPointMsg,
    RequestElementAtPointPayload,
    RequestFrameExMsg,
    RequestFrameExPayload,
    RequestFrameMsg,
    RequestOcrRegionMsg,
    RequestOcrRegionPayload,
    RequestOcrSnapshotMsg,
    RequestUiaSnapshotMsg,
    RequestUiaSnapshotPayload,
    RequestWindowListMsg,
    ResumeSessionEvent,
    SafetyInterrupt,
    SafetyInterruptMsg,
    ScrollAction,
    SetActionSpeedMsg,
    SetActionSpeedPayload,
    SetAnnotationsCmd,
    SetCaptureVisibleCmd,
    SetCursorRippleCmd,
    SetPanelStyleCmd,
    SetSpeechBubblesCmd,
    SetStatusCapsuleCmd,
    SetTakeoverWatchMsg,
    SetTakeoverWatchPayload,
    ShowNoteCmd,
    StatusPhase,
    StrokePathAction,
    TypeTextAction,
    UiaNode,
    UiaTreeSnapshot,
    UiaTreeSnapshotMsg,
    UpdateHudStatusCmd,
    WindowActionResultMsg,
    WindowActionResultPayload,
    WindowInfo,
    WindowListSnapshotMsg,
    WindowListSnapshotPayload,
    WindowOperation,
    WireMessage,
    clamp_panel_font_scale,
    clamp_panel_max_lines,
    clamp_panel_opacity,
    decode_body,
    decode_framed,
    encode_body,
    encode_framed,
)


def test_load_default_config() -> None:
    cfg = load_config()
    assert cfg.ipc.host == "127.0.0.1"
    assert cfg.ipc.port == 9477
    assert cfg.models.local_vram_budget_mb <= 3500
    assert cfg.models.live_stream_model == "gemini-4-live"


def test_negative_virtual_screen_norm_mapping() -> None:
    rect = RectPx(x=-1920, y=0, width=3840, height=1080)
    assert rect.norm_to_px(0.0, 0.0) == (-1920, 0)
    assert rect.norm_to_px(1000.0, 1000.0) == (1919, 1079)


def test_wire_roundtrip_all_variants() -> None:
    samples: list[WireMessage] = [
        AuthHelloMsg(payload=AuthHello(protocol_version=PROTOCOL_VERSION, token="secret")),
        AuthAckMsg(
            payload=AuthAck(
                accepted=True,
                session_id="s-1",
                virtual_screen=RectPx(x=-1920, y=0, width=3840, height=1080),
                dpi_scale=1.25,
                error=None,
            )
        ),
        RequestFrameMsg(),
        FramePacketMsg(
            payload=FramePacket(
                seq=7,
                timestamp_ms=1734267000001,
                width=1920,
                height=1080,
                dirty_ratio=0.04,
                dirty_bbox=RectPx(x=10, y=20, width=300, height=200),
                format=ImageFormat.JPEG,
                data=b"\xff\xd8\xff\xd9",
            )
        ),
        RequestUiaSnapshotMsg(payload=RequestUiaSnapshotPayload(foreground_only=True)),
        UiaTreeSnapshotMsg(
            payload=UiaTreeSnapshot(
                timestamp_ms=10,
                window_title="Terminal",
                process_id=999,
                nodes=[
                    UiaNode(
                        id=1,
                        name="OK",
                        automation_id="okBtn",
                        control_type="Button",
                        bounds=RectPx(x=50, y=60, width=90, height=32),
                        is_enabled=True,
                        window_hwnd=999,
                    )
                ],
            )
        ),
        RequestWindowListMsg(),
        WindowListSnapshotMsg(
            payload=WindowListSnapshotPayload(
                timestamp_ms=11,
                windows=[
                    WindowInfo(
                        hwnd=999,
                        process_id=2608,
                        process_name="zen.exe",
                        title="Zen Browser",
                        class_name="MozillaWindowClass",
                        bounds=RectPx(x=0, y=0, width=1920, height=1160),
                        is_foreground=False,
                        is_minimized=False,
                        is_maximized=True,
                        z_order=1,
                    )
                ],
            )
        ),
        ManageWindowMsg(
            payload=ManageWindowPayload(
                request_id=12,
                target_hwnd=None,
                query="zen",
                operation=WindowOperation.FOCUS,
            )
        ),
        WindowActionResultMsg(
            payload=WindowActionResultPayload(
                request_id=12,
                ok=True,
                matched_window=None,
                error=None,
            )
        ),
        ExecuteInputMsg(
            payload=ExecuteInputPayload(
                request_id=41,
                action=MoveNormalizedAction(x_norm=123.5, y_norm=456.5),
            )
        ),
        ExecuteInputMsg(
            payload=ExecuteInputPayload(
                request_id=42,
                action=ClickAction(
                    button=MouseButton.LEFT,
                    count=1,
                    x_norm=500.0,
                    y_norm=250.0,
                    modifiers=["SHIFT", "CTRL"],
                ),
            )
        ),
        ExecuteInputMsg(
            payload=ExecuteInputPayload(
                request_id=43,
                action=DragAction(
                    start_x_norm=100.0,
                    start_y_norm=100.0,
                    end_x_norm=400.0,
                    end_y_norm=400.0,
                    duration_ms=250,
                    button=MouseButton.MIDDLE,
                    modifiers=["SHIFT"],
                ),
            )
        ),
        ExecuteInputMsg(
            payload=ExecuteInputPayload(
                request_id=44,
                action=ScrollAction(delta_x=0, delta_y=-120, x_norm=500.0, y_norm=500.0),
            )
        ),
        ExecuteInputMsg(
            payload=ExecuteInputPayload(
                request_id=45,
                action=TypeTextAction(text="SkyFall hello"),
            )
        ),
        ExecuteInputMsg(
            payload=ExecuteInputPayload(
                request_id=46,
                action=KeyChordAction(keys=["CTRL", "L"]),
            )
        ),
        ExecuteInputMsg(
            payload=ExecuteInputPayload(
                request_id=47,
                action=StrokePathAction(
                    points=[(100.0, 200.0), (220.0, 260.0), (350.0, 180.0)],
                    duration_ms=300,
                    button=MouseButton.LEFT,
                    modifiers=["SHIFT"],
                ),
            )
        ),
        InputResultMsg(payload=InputResultPayload(request_id=46, ok=True, error=None)),
        OverlayCommandMsg(
            payload=SetAnnotationsCmd(
                items=[
                    HighlightBoxItem(
                        x_norm=100.0,
                        y_norm=100.0,
                        w_norm=200.0,
                        h_norm=50.0,
                        color_rgb=0x38BDF8,
                        label="Click Here",
                    ),
                    AssistantPointerItem(x_norm=0, y_norm=999),
                    CircleTargetItem(
                        x_norm=500.0,
                        y_norm=500.0,
                        radius_px=24,
                        color_rgb=0x22C55E,
                        label="Target",
                    ),
                    ArrowGuideItem(
                        from_x_norm=100.0,
                        from_y_norm=100.0,
                        to_x_norm=500.0,
                        to_y_norm=500.0,
                        color_rgb=0xF59E0B,
                    ),
                    FloatingLabelItem(
                        x_norm=250.0,
                        y_norm=80.0,
                        text="SkyFall Ready",
                        color_rgb=0xE6EDF7,
                    ),
                ],
                ttl_ms=2500,
            )
        ),
        OverlayCommandMsg(payload=ClearAnnotationsCmd()),
        OverlayCommandMsg(
            payload=UpdateHudStatusCmd(
                state=AgentRunState.ACTING,
                headline="Inspecting UI",
                latency_ms=42,
                tier_badge="Claude Pro · Tier 3",
            )
        ),
        OverlayCommandMsg(
            payload=SetSpeechBubblesCmd(
                user_text="What is this?",
                assistant_text="This is the Zen Browser tab strip.",
                action_text="Clicking Close Tab",
                ttl_ms=8000,
            )
        ),
        OverlayCommandMsg(payload=ClearSpeechBubblesCmd()),
        OverlayCommandMsg(
            payload=SetCursorRippleCmd(
                x_norm=420.0,
                y_norm=310.0,
                color_rgb=0xFF4D6D,
                ttl_ms=650,
            )
        ),
        SafetyInterruptMsg(payload=HumanMouseTakeoverEvent(delta_px=24)),
        SafetyInterruptMsg(payload=DoubleEscapeKillEvent()),
        SafetyInterruptMsg(payload=HotkeyToggleEvent()),
        SafetyInterruptMsg(payload=PausedByPolicyEvent(reason="Confirm delete")),
        SafetyInterruptMsg(payload=ResumeSessionEvent()),
        PingMsg(payload=PingPayload(timestamp_ms=12345)),
        PongMsg(payload=PingPayload(timestamp_ms=12345)),
        RequestOcrSnapshotMsg(),
        OcrSnapshotMsg(
            payload=OcrSnapshotPayload(
                timestamp_ms=555123,
                elapsed_ms=19,
                words=[OcrWordBox(text="YouTube", bounds=RectPx(x=40, y=210, width=84, height=22))],
            )
        ),
        RequestOcrRegionMsg(
            payload=RequestOcrRegionPayload(
                request_id=7, region=RectPx(x=-1280, y=120, width=420, height=160)
            )
        ),
        OcrRegionSnapshotMsg(
            payload=OcrRegionSnapshotPayload(
                request_id=7,
                elapsed_ms=21,
                words=[OcrWordBox(text="Don't Save", bounds=RectPx(x=-1200, y=150, width=90, height=20))],
            )
        ),
        ExecuteInputMsg(
            payload=ExecuteInputPayload(
                request_id=48,
                action=HoverAction(x_norm=320.0, y_norm=180.0, dwell_ms=240),
            )
        ),
        ExecuteInputMsg(
            payload=ExecuteInputPayload(
                request_id=49,
                action=MouseButtonStateAction(
                    button=MouseButton.LEFT, pressed=True, x_norm=512.0, y_norm=420.0
                ),
            )
        ),
        ManageWindowMsg(payload=ManageWindowPayload(request_id=50, operation=WindowOperation.SHOW_DESKTOP)),
        ManageWindowMsg(
            payload=ManageWindowPayload(request_id=51, operation=WindowOperation.DISMISS_OVERLAY)
        ),
    ]

    for msg in samples:
        framed = encode_framed(msg)
        decoded, consumed = decode_framed(framed)
        assert consumed == len(framed)
        assert decoded == msg


def test_rust_rmp_serde_wire_layout_assertions() -> None:
    req_raw = msgpack.unpackb(encode_body(RequestFrameMsg()), raw=False)
    assert req_raw == {"type": "request_frame"}

    clear_raw = msgpack.unpackb(
        encode_body(OverlayCommandMsg(payload=ClearAnnotationsCmd())),
        raw=False,
    )
    assert clear_raw == {"type": "overlay_command", "payload": {"cmd": "clear_annotations"}}

    kill_raw = msgpack.unpackb(
        encode_body(SafetyInterruptMsg(payload=DoubleEscapeKillEvent())),
        raw=False,
    )
    assert kill_raw == {"type": "safety_interrupt", "payload": {"event": "double_escape_kill"}}

    frame_raw = msgpack.unpackb(
        encode_body(
            FramePacketMsg(
                payload=FramePacket(
                    seq=1,
                    timestamp_ms=100,
                    width=10,
                    height=10,
                    dirty_ratio=1.0,
                    dirty_bbox=None,
                    format=ImageFormat.JPEG,
                    data=b"\xff\xd8",
                )
            )
        ),
        raw=False,
    )
    assert frame_raw["type"] == "frame_packet"
    assert isinstance(frame_raw["payload"]["data"], bytes)


def test_decode_rejects_malformed_and_truncated_frames() -> None:
    with pytest.raises(ProtocolError):
        decode_framed(b"\x00\x00")
    with pytest.raises(ProtocolError):
        decode_framed(b"\x00\x00\x00\x00")
    with pytest.raises(ProtocolError):
        decode_framed(b"\x00\x00\x00\x10abc")
    with pytest.raises(ProtocolError):
        decode_body(b"\xc1")  # invalid msgpack byte
    with pytest.raises(ProtocolError):
        decode_body(msgpack.packb({"type": "execute_input", "payload": {"action": "bad"}}))
    with pytest.raises(ProtocolError):
        decode_body(msgpack.packb({"type": "overlay_command", "payload": {"cmd": "set_annotations"}}))


# --------------------------------------------------------------------------------------------
# Phase 7 contract: golden MessagePack bodies shared with `crates/skyfall-proto` unit tests
# (`phase7_wire_bytes_match_python_golden_layout`). Identical hex on both sides proves the
# Rust serde layout and the Python encoder agree byte-for-byte.
# --------------------------------------------------------------------------------------------

GOLDEN_FRAME_EX = (
    "82a474797065b0726571756573745f6672616d655f6578a77061796c6f616482a96d61785f7769647468cd03c0"
    "ae696e636c7564655f637572736f72c2"
)
GOLDEN_ELEMENT_REQ = (
    "82a474797065b8726571756573745f656c656d656e745f61745f706f696e74a77061796c6f616483aa72657175"
    "6573745f69644da6785f6e6f726dcb4080040000000000a6795f6e6f726dcb406f480000000000"
)
GOLDEN_ELEMENT_NONE = (
    "82a474797065b0656c656d656e745f61745f706f696e74a77061796c6f616483aa726571756573745f69644da4"
    "6e6f6465c0af746f705f77696e646f775f68776e6400"
)
GOLDEN_ELEMENT_NODE = (
    "82a474797065b0656c656d656e745f61745f706f696e74a77061796c6f616483aa726571756573745f69644e"
    "a46e6f64658aa2696400a46e616d65a453656e64ad6175746f6d6174696f6e5f6964a773656e6442746eac63"
    "6f6e74726f6c5f74797065a6427574746f6ea6626f756e647384a178d1f8f8a17928a5776964746860a66865"
    "6967687420aa69735f656e61626c6564c3b26861735f6b6579626f6172645f666f637573c2ab69735f73656c"
    "6563746564c0ab77696e646f775f68776e64cd051fa576616c7565c0af746f705f77696e646f775f68776e64"
    "cd051f"
)
GOLDEN_PANEL_STOP = (
    "82a474797065b07361666574795f696e74657272757074a77061796c6f616481a56576656e74aa70616e656c5f73746f70"
)
GOLDEN_PANEL_TEXT = (
    "82a474797065b07361666574795f696e74657272757074a77061796c6f616482a56576656e74b470616e656c5f"
    "746578745f7375626d6974746564a664657461696c81a474657874ac6f70656e206e6f7465706164"
)
GOLDEN_PANEL_CLEAR = (
    "82a474797065b07361666574795f696e74657272757074a77061796c6f616481a56576656e74b170616e656c5f"
    "636c6561725f6d61726b73"
)
# Rust encodes `font_scale: f32` as MessagePack float32 (0xca); Python always emits float64.
GOLDEN_PANEL_STYLE_RUST = (
    "82a474797065af6f7665726c61795f636f6d6d616e64a77061796c6f616482a3636d64af7365745f70616e656c"
    "5f7374796c65a46172677386aa666f6e745f7363616c65ca3fa00000a8746578745f726762ce00e6edf7a66267"
    "5f726762ce000b1220a76f706163697479cce6a6616e63686f72ac626f74746f6d5f7269676874a96d61785f6c"
    "696e657306"
)
GOLDEN_PANEL_STYLE_PY = (
    "82a474797065af6f7665726c61795f636f6d6d616e64a77061796c6f616482a3636d64af7365745f70616e656c"
    "5f7374796c65a46172677386aa666f6e745f7363616c65cb3ff4000000000000a8746578745f726762ce00e6ed"
    "f7a662675f726762ce000b1220a76f706163697479cce6a6616e63686f72ac626f74746f6d5f7269676874a96d"
    "61785f6c696e657306"
)
GOLDEN_ACTION_SPEED = (
    "82a474797065b07365745f616374696f6e5f7370656564a77061796c6f616481aa6d756c7469706c696572cb3ff999999999999a"
)


def _sample_node() -> UiaNode:
    return UiaNode(
        id=0,
        name="Send",
        automation_id="sendBtn",
        control_type="Button",
        bounds=RectPx(x=-1800, y=40, width=96, height=32),
        is_enabled=True,
        window_hwnd=1311,
    )


def _sample_panel_style() -> SetPanelStyleCmd:
    return SetPanelStyleCmd(
        font_scale=1.25,
        text_rgb=0xE6EDF7,
        bg_rgb=0x0B1220,
        opacity=230,
        anchor=PanelAnchor.BOTTOM_RIGHT,
        max_lines=6,
    )


def _phase7_golden_samples() -> list[tuple[str, WireMessage]]:
    return [
        (
            GOLDEN_FRAME_EX,
            RequestFrameExMsg(payload=RequestFrameExPayload(max_width=960, include_cursor=False)),
        ),
        (
            GOLDEN_ELEMENT_REQ,
            RequestElementAtPointMsg(
                payload=RequestElementAtPointPayload(request_id=77, x_norm=512.5, y_norm=250.25)
            ),
        ),
        (
            GOLDEN_ELEMENT_NONE,
            ElementAtPointMsg(payload=ElementAtPointPayload(request_id=77, node=None, top_window_hwnd=0)),
        ),
        (
            GOLDEN_ELEMENT_NODE,
            ElementAtPointMsg(
                payload=ElementAtPointPayload(request_id=78, node=_sample_node(), top_window_hwnd=1311)
            ),
        ),
        (GOLDEN_PANEL_STOP, SafetyInterruptMsg(payload=PanelStopEvent())),
        (GOLDEN_PANEL_TEXT, SafetyInterruptMsg(payload=PanelTextSubmittedEvent(text="open notepad"))),
        (GOLDEN_PANEL_CLEAR, SafetyInterruptMsg(payload=PanelClearMarksEvent())),
        (GOLDEN_PANEL_STYLE_PY, OverlayCommandMsg(payload=_sample_panel_style())),
        (
            "82a474797065b27365745f74616b656f7665725f7761746368a77061796c6f616481a6616374697665c3",
            SetTakeoverWatchMsg(payload=SetTakeoverWatchPayload(active=True)),
        ),
        (GOLDEN_ACTION_SPEED, SetActionSpeedMsg(payload=SetActionSpeedPayload(multiplier=1.6))),
    ]


def test_phase7_roundtrip_all_new_variants() -> None:
    samples: list[WireMessage] = [msg for _, msg in _phase7_golden_samples()]
    samples.extend(
        OverlayCommandMsg(
            payload=SetPanelStyleCmd(
                font_scale=0.75,
                text_rgb=0xFFFFFF,
                bg_rgb=0,
                opacity=255,
                anchor=anchor,
                max_lines=12,
            )
        )
        for anchor in PanelAnchor
    )
    samples.append(RequestFrameExMsg(payload=RequestFrameExPayload(max_width=0, include_cursor=True)))
    for msg in samples:
        framed = encode_framed(msg)
        decoded, consumed = decode_framed(framed)
        assert consumed == len(framed)
        assert decoded == msg


@pytest.mark.parametrize(("golden_hex", "msg"), _phase7_golden_samples())
def test_phase7_python_bytes_match_rust_golden(golden_hex: str, msg: WireMessage) -> None:
    assert encode_body(msg).hex() == golden_hex
    assert decode_body(bytes.fromhex(golden_hex)) == msg


def test_phase7_rust_layouts_explicit() -> None:
    assert msgpack.unpackb(bytes.fromhex(GOLDEN_FRAME_EX), raw=False) == {
        "type": "request_frame_ex",
        "payload": {"max_width": 960, "include_cursor": False},
    }
    assert msgpack.unpackb(bytes.fromhex(GOLDEN_ELEMENT_REQ), raw=False) == {
        "type": "request_element_at_point",
        "payload": {"request_id": 77, "x_norm": 512.5, "y_norm": 250.25},
    }
    assert msgpack.unpackb(bytes.fromhex(GOLDEN_ELEMENT_NONE), raw=False) == {
        "type": "element_at_point",
        "payload": {"request_id": 77, "node": None, "top_window_hwnd": 0},
    }
    # Unit interrupt variants carry no `detail`; struct variants nest fields under `detail`.
    assert msgpack.unpackb(bytes.fromhex(GOLDEN_PANEL_STOP), raw=False) == {
        "type": "safety_interrupt",
        "payload": {"event": "panel_stop"},
    }
    assert msgpack.unpackb(bytes.fromhex(GOLDEN_PANEL_CLEAR), raw=False) == {
        "type": "safety_interrupt",
        "payload": {"event": "panel_clear_marks"},
    }
    assert msgpack.unpackb(bytes.fromhex(GOLDEN_PANEL_TEXT), raw=False) == {
        "type": "safety_interrupt",
        "payload": {"event": "panel_text_submitted", "detail": {"text": "open notepad"}},
    }
    assert msgpack.unpackb(bytes.fromhex(GOLDEN_PANEL_STYLE_RUST), raw=False) == {
        "type": "overlay_command",
        "payload": {
            "cmd": "set_panel_style",
            "args": {
                "font_scale": 1.25,
                "text_rgb": 0xE6EDF7,
                "bg_rgb": 0x0B1220,
                "opacity": 230,
                "anchor": "bottom_right",
                "max_lines": 6,
            },
        },
    }


def test_phase7_rust_f32_panel_style_decodes() -> None:
    decoded = decode_body(bytes.fromhex(GOLDEN_PANEL_STYLE_RUST))
    assert decoded == OverlayCommandMsg(payload=_sample_panel_style())


def test_phase7_rejects_invalid_new_payloads() -> None:
    bad_anchor = {
        "type": "overlay_command",
        "payload": {
            "cmd": "set_panel_style",
            "args": {
                "font_scale": 1.0,
                "text_rgb": 0,
                "bg_rgb": 0,
                "opacity": 200,
                "anchor": "middle",
                "max_lines": 3,
            },
        },
    }
    with pytest.raises(ProtocolError):
        decode_body(msgpack.packb(bad_anchor))
    with pytest.raises(ProtocolError):
        decode_body(
            msgpack.packb(
                {"type": "safety_interrupt", "payload": {"event": "panel_text_submitted", "detail": {}}}
            )
        )
    with pytest.raises(ProtocolError):
        decode_body(
            msgpack.packb({"type": "request_frame_ex", "payload": {"max_width": -1, "include_cursor": True}})
        )
    with pytest.raises(ProtocolError):
        decode_body(
            msgpack.packb(
                {"type": "element_at_point", "payload": {"request_id": 1, "node": None, "extra": 1}}
            )
        )
    with pytest.raises(ProtocolError):
        decode_body(msgpack.packb({"type": "set_action_speed", "payload": {"multiplier": 9.0}}))


def test_phase7_panel_clamps_mirror_rust() -> None:
    assert clamp_panel_font_scale(0.1) == pytest.approx(0.6)
    assert clamp_panel_font_scale(9.0) == pytest.approx(2.5)
    assert clamp_panel_font_scale(1.3) == pytest.approx(1.3)
    assert clamp_panel_font_scale(math.nan) == 1.0
    assert clamp_panel_font_scale(math.inf) == 1.0
    assert clamp_panel_opacity(0) == 40
    assert clamp_panel_opacity(200) == 200
    assert clamp_panel_opacity(999) == 255
    assert clamp_panel_max_lines(0) == 1
    assert clamp_panel_max_lines(5) == 5
    assert clamp_panel_max_lines(200) == 12


# --------------------------------------------------------------------------------------------
# Phase 7 IPC client: request/response correlation against an in-process fake daemon on
# 127.0.0.1 (no real daemon, no desktop input, no windows).
# --------------------------------------------------------------------------------------------

FakeHandler = Callable[[WireMessage, asyncio.StreamWriter], Awaitable[None]]


async def _read_msg(reader: asyncio.StreamReader) -> WireMessage:
    hdr = await reader.readexactly(4)
    (length,) = struct.unpack(">I", hdr)
    return decode_body(await reader.readexactly(length))


async def _write_msg(writer: asyncio.StreamWriter, msg: WireMessage) -> None:
    writer.write(encode_framed(msg))
    await writer.drain()


class FakeDaemon:
    """Minimal authenticated fake daemon that hands each post-auth message to `handler`."""

    def __init__(self, handler: FakeHandler) -> None:
        self._handler = handler
        self._server: asyncio.Server | None = None
        self.writer: asyncio.StreamWriter | None = None
        self.received: list[WireMessage] = []
        self.connected = asyncio.Event()

    async def start(self) -> int:
        self._server = await asyncio.start_server(self._on_client, "127.0.0.1", 0)
        sock = self._server.sockets[0]
        port: int = sock.getsockname()[1]
        return port

    async def stop(self) -> None:
        if self.writer is not None:
            self.writer.close()
            with contextlib.suppress(Exception):
                await self.writer.wait_closed()
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()

    async def _on_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.writer = writer
        hello = await _read_msg(reader)
        assert isinstance(hello, AuthHelloMsg)
        await _write_msg(
            writer,
            AuthAckMsg(
                payload=AuthAck(
                    accepted=True,
                    session_id="fake",
                    virtual_screen=RectPx(x=-1920, y=0, width=3840, height=1080),
                    dpi_scale=1.0,
                )
            ),
        )
        self.connected.set()
        with contextlib.suppress(asyncio.IncompleteReadError, ConnectionError):
            while True:
                msg = await _read_msg(reader)
                self.received.append(msg)
                await self._handler(msg, writer)


async def _connect(tmp_path: Path, daemon: FakeDaemon) -> SkyFallIpcClient:
    port = await daemon.start()
    token = tmp_path / "token"
    token.write_text("fake-token", encoding="utf-8")
    client = SkyFallIpcClient()
    await client.connect(host="127.0.0.1", port=port, token_path=token)
    await asyncio.wait_for(daemon.connected.wait(), timeout=2.0)
    return client


def _frame(seq: int, width: int) -> FramePacket:
    return FramePacket(
        seq=seq,
        timestamp_ms=1000 + seq,
        width=width,
        height=width // 2,
        dirty_ratio=0.5,
        dirty_bbox=None,
        format=ImageFormat.JPEG,
        data=b"\xff\xd8\xff\xd9",
    )


async def test_ipc_request_frame_ex_sends_params_and_returns_frame(tmp_path: Path) -> None:
    async def handler(msg: WireMessage, writer: asyncio.StreamWriter) -> None:
        if isinstance(msg, RequestFrameExMsg):
            width = msg.payload.max_width or 3840
            await _write_msg(writer, FramePacketMsg(payload=_frame(9, width)))

    daemon = FakeDaemon(handler)
    client = await _connect(tmp_path, daemon)
    try:
        small = await client.request_frame_ex(max_width=960, include_cursor=True, timeout_s=2.0)
        assert small.width == 960
        native = await client.request_frame_ex(max_width=0, include_cursor=False, timeout_s=2.0)
        assert native.width == 3840
        sent = [m for m in daemon.received if isinstance(m, RequestFrameExMsg)]
        assert [(m.payload.max_width, m.payload.include_cursor) for m in sent] == [
            (960, True),
            (0, False),
        ]
        with pytest.raises(ValueError):
            await client.request_frame_ex(max_width=-5, include_cursor=True)
    finally:
        await client.close()
        await daemon.stop()


async def test_ipc_set_action_speed_clamps_and_sends(tmp_path: Path) -> None:
    async def handler(msg: WireMessage, writer: asyncio.StreamWriter) -> None:
        return None

    daemon = FakeDaemon(handler)
    client = await _connect(tmp_path, daemon)
    try:
        for value in (0.6, 9.0, 0.01, math.nan):
            await client.set_action_speed(value)
        for _ in range(100):
            if len([m for m in daemon.received if isinstance(m, SetActionSpeedMsg)]) >= 4:
                break
            await asyncio.sleep(0.01)
        sent = [m.payload.multiplier for m in daemon.received if isinstance(m, SetActionSpeedMsg)]
        assert sent == [pytest.approx(0.6), 2.0, 0.4, 1.0]
    finally:
        await client.close()
        await daemon.stop()


async def test_ipc_request_frame_ex_drops_stale_frames(tmp_path: Path) -> None:
    async def handler(msg: WireMessage, writer: asyncio.StreamWriter) -> None:
        if isinstance(msg, RequestFrameExMsg):
            await _write_msg(writer, FramePacketMsg(payload=_frame(42, msg.payload.max_width)))

    daemon = FakeDaemon(handler)
    client = await _connect(tmp_path, daemon)
    try:
        assert daemon.writer is not None
        # An unsolicited stale frame queued before the request must not answer it.
        await _write_msg(daemon.writer, FramePacketMsg(payload=_frame(1, 100)))
        await asyncio.sleep(0.05)
        frame = await client.request_frame_ex(max_width=640, include_cursor=False, timeout_s=2.0)
        assert frame.seq == 42
        assert frame.width == 640
    finally:
        await client.close()
        await daemon.stop()


async def test_ipc_element_at_point_correlates_out_of_order_replies(tmp_path: Path) -> None:
    pending: list[RequestElementAtPointMsg] = []

    async def handler(msg: WireMessage, writer: asyncio.StreamWriter) -> None:
        if not isinstance(msg, RequestElementAtPointMsg):
            return
        pending.append(msg)
        if len(pending) < 2:
            return
        # Answer in reverse order; each reply echoes its own request_id.
        for req in reversed(pending):
            node = None
            if req.payload.x_norm > 500.0:
                node = _sample_node()
            await _write_msg(
                writer,
                ElementAtPointMsg(
                    payload=ElementAtPointPayload(
                        request_id=req.payload.request_id,
                        node=node,
                        top_window_hwnd=int(req.payload.x_norm),
                    )
                ),
            )

    daemon = FakeDaemon(handler)
    client = await _connect(tmp_path, daemon)
    try:
        left, right = await asyncio.gather(
            client.element_at_point(100.0, 200.0, timeout_s=2.0),
            client.element_at_point(900.0, 300.0, timeout_s=2.0),
        )
        assert left == (None, 100)
        assert right == (_sample_node(), 900)
        ids = [m.payload.request_id for m in pending]
        assert len(set(ids)) == 2
    finally:
        await client.close()
        await daemon.stop()


async def test_ipc_element_at_point_clamps_coordinates_and_times_out(tmp_path: Path) -> None:
    async def handler(msg: WireMessage, writer: asyncio.StreamWriter) -> None:
        return None

    daemon = FakeDaemon(handler)
    client = await _connect(tmp_path, daemon)
    try:
        with pytest.raises(TimeoutError):
            await client.element_at_point(-50.0, 1500.0, timeout_s=0.2)
        sent = [m for m in daemon.received if isinstance(m, RequestElementAtPointMsg)]
        assert len(sent) == 1
        assert (sent[0].payload.x_norm, sent[0].payload.y_norm) == (0.0, 1000.0)
    finally:
        await client.close()
        await daemon.stop()


async def test_ipc_element_at_point_fails_fast_on_disconnect(tmp_path: Path) -> None:
    async def handler(msg: WireMessage, writer: asyncio.StreamWriter) -> None:
        if isinstance(msg, RequestElementAtPointMsg):
            writer.close()

    daemon = FakeDaemon(handler)
    client = await _connect(tmp_path, daemon)
    try:
        with pytest.raises(DaemonClientError):
            await client.element_at_point(500.0, 500.0, timeout_s=2.0)
    finally:
        await client.close()
        await daemon.stop()


async def test_ipc_panel_events_flow_through_interrupt_queue(tmp_path: Path) -> None:
    async def handler(msg: WireMessage, writer: asyncio.StreamWriter) -> None:
        return None

    daemon = FakeDaemon(handler)
    client = await _connect(tmp_path, daemon)
    try:
        assert daemon.writer is not None
        events: list[SafetyInterrupt] = [
            PanelStopEvent(),
            PanelTextSubmittedEvent(text="make the text bigger"),
            PanelClearMarksEvent(),
            HumanMouseTakeoverEvent(delta_px=30),
        ]
        for ev in events:
            await _write_msg(daemon.writer, SafetyInterruptMsg(payload=ev))

        received: list[SafetyInterrupt] = []
        stream = client.iter_interrupts()
        for _ in events:
            received.append(await asyncio.wait_for(anext(stream), timeout=2.0))
        assert received == events
    finally:
        await client.close()
        await daemon.stop()


@pytest.mark.asyncio
async def test_late_uia_reply_does_not_satisfy_next_request(tmp_path: Path) -> None:
    ids: list[int] = []

    async def handler(msg: WireMessage, writer: asyncio.StreamWriter) -> None:
        assert isinstance(msg, RequestUiaSnapshotMsg)
        ids.append(msg.payload.request_id)
        if len(ids) == 2:
            for req_id in ids:
                snapshot = UiaTreeSnapshot(
                    request_id=req_id, timestamp_ms=1, window_title=str(req_id), process_id=1, nodes=[]
                )
                await _write_msg(writer, UiaTreeSnapshotMsg(payload=snapshot))

    daemon = FakeDaemon(handler)
    client = await _connect(tmp_path, daemon)
    try:
        with pytest.raises(TimeoutError):
            await client.request_uia_snapshot(timeout_s=0.04)
        reply = await client.request_uia_snapshot(timeout_s=1)
        assert ids[0] != ids[1] and reply.request_id == ids[1]
    finally:
        await client.close()
        await daemon.stop()


async def test_watch_waits_for_matching_pong_and_disconnect_stops_interrupts(tmp_path: Path) -> None:
    sent_stale = asyncio.Event()
    allow_ack = asyncio.Event()

    async def handler(msg: WireMessage, writer: asyncio.StreamWriter) -> None:
        if isinstance(msg, PingMsg):
            await _write_msg(writer, PongMsg(payload=PingPayload(timestamp_ms=0)))
            sent_stale.set()
            await allow_ack.wait()
            await _write_msg(writer, PongMsg(payload=msg.payload))

    daemon = FakeDaemon(handler)
    client = await _connect(tmp_path, daemon)
    try:
        watch = asyncio.create_task(client.set_takeover_watch(True))
        await asyncio.wait_for(sent_stale.wait(), timeout=1)
        await asyncio.sleep(0.02)
        assert isinstance(daemon.received[0], SetTakeoverWatchMsg) and not watch.done()
        allow_ack.set()
        await asyncio.wait_for(watch, timeout=1)
        await daemon.stop()
        with pytest.raises(DaemonClientError, match="disconnected"):
            await asyncio.wait_for(anext(client.iter_interrupts()), timeout=1)
    finally:
        allow_ack.set()
        await client.close()
        await daemon.stop()


async def test_ipc_rejects_non_loopback_before_reading_token(tmp_path: Path) -> None:
    with pytest.raises(DaemonClientError, match=r"127\.0\.0\.1"):
        await SkyFallIpcClient().connect(host="example.com", token_path=tmp_path / "missing")


_PHASE8_GOLDEN: list[tuple[str, WireMessage]] = [
    (
        "82a474797065af6f7665726c61795f636f6d6d616e64a77061796c6f616482a3636d64ac6469736d6973735f6e6f7465a46172677381a76e6f74655f696403",
        OverlayCommandMsg(payload=DismissNoteCmd(note_id=3)),
    ),
    (
        "82a474797065af6f7665726c61795f636f6d6d616e64a77061796c6f616481a3636d64ab636c6561725f6e6f746573",
        OverlayCommandMsg(payload=ClearNotesCmd()),
    ),
    (
        "82a474797065af6f7665726c61795f636f6d6d616e64a77061796c6f616482a3636d64b27365745f7374617475735f63617073756c65a46172677382a57068617365a96e656564735f796f75a56c6162656ca84e65656420796f75",
        OverlayCommandMsg(payload=SetStatusCapsuleCmd(phase=StatusPhase.NEEDS_YOU, label="Need you")),
    ),
    (
        "82a474797065af6f7665726c61795f636f6d6d616e64a77061796c6f616482a3636d64b37365745f636170747572655f76697369626c65a46172677381a776697369626c65c3",
        OverlayCommandMsg(payload=SetCaptureVisibleCmd(visible=True)),
    ),
]


def _phase8_samples() -> list[WireMessage]:
    samples: list[WireMessage] = [
        OverlayCommandMsg(
            payload=ShowNoteCmd(
                note_id=7,
                text="Click Save",
                target=NormRect(x_norm=120.5, y_norm=640.0, w_norm=80.25, h_norm=30.0),
                font_scale=1.25,
                streaming=True,
                ttl_ms=0,
            )
        ),
        OverlayCommandMsg(payload=ShowNoteCmd(note_id=0xFFFFFFFF, text="", ttl_ms=0)),
        OverlayCommandMsg(payload=SetCaptureVisibleCmd(visible=False)),
    ]
    samples.extend(
        OverlayCommandMsg(payload=SetStatusCapsuleCmd(phase=phase, label=f"{phase.value} label"))
        for phase in StatusPhase
    )
    samples.extend(msg for _, msg in _PHASE8_GOLDEN)
    return samples


def test_phase8_roundtrip_note_capsule_capture_variants() -> None:
    for msg in _phase8_samples():
        framed = encode_framed(msg)
        decoded, consumed = decode_framed(framed)
        assert consumed == len(framed)
        assert decoded == msg


@pytest.mark.parametrize(("golden_hex", "msg"), _PHASE8_GOLDEN)
def test_phase8_python_bytes_match_rust_golden(golden_hex: str, msg: WireMessage) -> None:
    assert encode_body(msg).hex() == golden_hex
    assert decode_body(bytes.fromhex(golden_hex)) == msg


def test_phase8_rejects_invalid_payloads() -> None:
    with pytest.raises(ValueError):
        ShowNoteCmd(note_id=1, text="x" * 2001)
    with pytest.raises(ValueError):
        SetStatusCapsuleCmd(phase=StatusPhase.LISTENING, label="x" * 81)
    with pytest.raises(ValueError):
        ShowNoteCmd(note_id=-1, text="x")
