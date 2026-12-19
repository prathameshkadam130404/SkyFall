"""Phase 6/7 tests: Edge catalog fix, zero-stall PolicyGuard, occlusion, continuous loop, WS reconnect."""

from __future__ import annotations

import asyncio
import io
import json
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from skyfall_brain.config import load_config
from skyfall_brain.orchestrator import SkyFallOrchestrator
from skyfall_brain.os_control.app_launcher import AppCatalog, AppEntry
from skyfall_brain.proto import (
    AuthAck,
    ClickAction,
    FramePacket,
    HoverAction,
    ImageFormat,
    InputAction,
    KeyChordAction,
    MouseButton,
    OverlayCommand,
    RectPx,
    SafetyInterrupt,
    ScrollAction,
    UiaNode,
    UiaTreeSnapshot,
    WindowInfo,
    WindowOperation,
)
from skyfall_brain.providers.gemini_live import (
    LiveInputTranscriptEvent,
    LiveServerEvent,
    LiveToolCall,
    LiveToolCallEvent,
)
from skyfall_brain.safety.policy_guard import PolicyDecision, PolicyGuard, PolicyVerdict
from test_phase7_live_orchestrator import FakeAudio, FakeLocator, make_config


async def _wait_until(predicate: Callable[[], bool], *, timeout_s: float = 2.5) -> None:
    deadline = time.monotonic() + timeout_s
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError("Timed out waiting for async Phase 6 state")
        await asyncio.sleep(0.015)


class OcclusionFakeIpc:
    """In-memory mock modeling an overlay/terminal occluding a background browser window."""

    def __init__(self) -> None:
        self.auth_ack = AuthAck(
            accepted=True,
            session_id="p6-sess",
            virtual_screen=RectPx(x=0, y=0, width=1920, height=1080),
            dpi_scale=1.0,
            error=None,
        )
        self.interrupts: asyncio.Queue[SafetyInterrupt] = asyncio.Queue()
        self.executed_actions: list[InputAction] = []
        self.window_ops: list[tuple[WindowOperation, int | None, str | None]] = []
        self.overlays: list[OverlayCommand] = []
        self.action_speeds: list[float] = []
        self.windows: list[WindowInfo] = [
            WindowInfo(
                hwnd=901,
                process_id=9100,
                process_name="explorer.exe",
                title="[Popup Menu]",
                class_name="#32768",
                bounds=RectPx(x=0, y=0, width=500, height=500),
                is_foreground=True,
                is_minimized=False,
                is_maximized=False,
                z_order=0,
                is_topmost=True,
                is_overlay=True,
                owner_hwnd=0,
            ),
            WindowInfo(
                hwnd=202,
                process_id=2002,
                process_name="zen.exe",
                title="Inbox - Gmail - Zen Browser",
                class_name="MozillaWindowClass",
                bounds=RectPx(x=0, y=0, width=1920, height=1080),
                is_foreground=False,
                is_minimized=False,
                is_maximized=True,
                z_order=1,
                is_topmost=False,
                is_overlay=False,
                owner_hwnd=0,
            ),
        ]
        self._seq = 0

    async def request_frame(self, timeout_s: float = 3.0) -> FramePacket:
        return await self.request_frame_ex(max_width=0, include_cursor=True, timeout_s=timeout_s)

    async def element_at_point(
        self,
        x_norm: float,
        y_norm: float,
        *,
        timeout_s: float = 1.5,
    ) -> tuple[UiaNode | None, int]:
        top = next((w for w in sorted(self.windows, key=lambda w: w.z_order)), None)
        return (None, top.hwnd if top is not None else 0)

    async def request_frame_ex(
        self,
        *,
        max_width: int,
        include_cursor: bool,
        timeout_s: float = 3.0,
    ) -> FramePacket:
        self._seq += 1
        img = Image.new("RGB", (320, 180), color=(20, 28, 44))
        buf = io.BytesIO()
        img.save(buf, format="JPEG")
        return FramePacket(
            seq=self._seq,
            timestamp_ms=100 + self._seq,
            width=320,
            height=180,
            dirty_ratio=0.1,
            dirty_bbox=None,
            format=ImageFormat.JPEG,
            data=buf.getvalue(),
        )

    async def list_windows(self, timeout_s: float = 3.0) -> list[WindowInfo]:
        return list(self.windows)

    async def manage_window(
        self,
        operation: WindowOperation,
        *,
        target_hwnd: int | None = None,
        query: str | None = None,
        timeout_s: float = 4.0,
    ) -> tuple[bool, WindowInfo | None, str | None]:
        self.window_ops.append((operation, target_hwnd, query))
        if operation == WindowOperation.DISMISS_OVERLAY:
            self.windows = [w for w in self.windows if not w.is_overlay]
            return (True, None, None)
        if operation == WindowOperation.FOCUS and target_hwnd is not None:
            self.windows = [
                w.model_copy(
                    update={
                        "is_foreground": w.hwnd == target_hwnd,
                        "z_order": 0 if w.hwnd == target_hwnd else 1,
                    }
                )
                for w in self.windows
            ]
            matched = next((w for w in self.windows if w.hwnd == target_hwnd), None)
            return (matched is not None, matched, None)
        return (True, self.windows[0] if self.windows else None, None)

    async def request_uia_snapshot(
        self,
        *,
        foreground_only: bool = True,
        target_hwnd: int | None = None,
        window_query: str | None = None,
        timeout_s: float = 3.0,
    ) -> UiaTreeSnapshot:
        return UiaTreeSnapshot(
            timestamp_ms=1,
            window_title="Inbox - Gmail - Zen Browser",
            process_id=2002,
            nodes=[
                UiaNode(
                    id=11,
                    name="Compose",
                    automation_id="btnCompose",
                    control_type="Button",
                    bounds=RectPx(x=60, y=140, width=140, height=48),
                    is_enabled=True,
                    window_hwnd=202,
                )
            ],
        )

    async def send_overlay(self, command: OverlayCommand) -> None:
        self.overlays.append(command)

    async def set_takeover_watch(self, active: bool) -> None:
        self.watching = active

    async def resume_session(self) -> None:
        self.resumed = True

    async def set_action_speed(self, multiplier: float) -> None:
        self.action_speeds.append(multiplier)

    async def execute_input(
        self,
        action: InputAction,
        *,
        timeout_s: float = 5.0,
    ) -> tuple[bool, str | None]:
        self.executed_actions.append(action)
        return (True, None)

    async def iter_interrupts(self) -> AsyncIterator[SafetyInterrupt]:
        while True:
            yield await self.interrupts.get()


class ScriptedLive:
    def __init__(self) -> None:
        self.incoming: asyncio.Queue[LiveServerEvent] = asyncio.Queue()
        self.tool_responses: list[tuple[str, str, dict[str, Any]]] = []
        self.sent_texts: list[str] = []

    async def send_audio_pcm16(self, pcm16_bytes: bytes) -> None:
        return None

    async def send_audio_stream_end(self) -> None:
        return None

    async def send_jpeg_frame(self, jpeg_bytes: bytes) -> None:
        return None

    async def send_user_text(self, text: str) -> None:
        self.sent_texts.append(text)

    async def send_tool_responses(
        self,
        responses: list[tuple[str, str, dict[str, Any]]],
        *,
        scheduling: str | None = None,
    ) -> None:
        self.tool_responses.extend(responses)

    async def iter_events(self) -> AsyncIterator[LiveServerEvent]:
        while True:
            yield await self.incoming.get()


def test_app_catalog_edge_rejects_webview2setup_and_resolves_msedge(tmp_path: Path) -> None:
    cache_file = tmp_path / "app_catalog.json"
    entries = [
        AppEntry(
            name="microsoftedgewebview2setup",
            launch_kind="exe",
            target=r"C:\Program Files\McAfee\WebAdvisor\microsoftedgewebview2setup.exe",
            source="test",
        ),
        AppEntry(
            name="Microsoft Edge",
            launch_kind="exe",
            target=r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            source="well_known",
        ),
    ]
    cache_file.write_text(json.dumps([e.model_dump() for e in entries]), encoding="utf-8")
    catalog = AppCatalog(cache_path=cache_file)

    resolved_edge = catalog.resolve("Edge")
    assert resolved_edge is not None
    assert resolved_edge.target.lower().endswith("msedge.exe")
    assert "webview2setup" not in resolved_edge.target.lower()


@pytest.mark.asyncio
async def test_policy_guard_allows_win_d_hover_and_gmail_compose_blocks_send() -> None:
    cfg = load_config()
    vscreen = RectPx(x=0, y=0, width=1920, height=1080)
    tier2_calls = 0

    async def mock_tier2(prefix: str, act: object, snap: object) -> PolicyDecision:
        nonlocal tier2_calls
        tier2_calls += 1
        return PolicyDecision(verdict=PolicyVerdict.REQUIRE_CONFIRMATION, tier=2, reason="flagged")

    guard = PolicyGuard(cfg.safety, tier2_verifier=mock_tier2)
    gmail_win = [
        WindowInfo(
            hwnd=202,
            process_id=2002,
            process_name="zen.exe",
            title="Inbox - Gmail - Zen Browser",
            class_name="MozillaWindowClass",
            bounds=RectPx(x=0, y=0, width=1920, height=1080),
            is_foreground=True,
            is_minimized=False,
            is_maximized=True,
            z_order=0,
        )
    ]
    gmail_uia = UiaTreeSnapshot(
        timestamp_ms=1,
        window_title="Inbox - Gmail - Zen Browser",
        process_id=2002,
        nodes=[
            UiaNode(
                id=1,
                name="Compose",
                automation_id="compose",
                control_type="Button",
                bounds=RectPx(x=40, y=140, width=140, height=50),
                is_enabled=True,
                window_hwnd=202,
            ),
            UiaNode(
                id=2,
                name="Send",
                automation_id="send",
                control_type="Button",
                bounds=RectPx(x=500, y=500, width=100, height=40),
                is_enabled=True,
                window_hwnd=202,
            ),
        ],
    )

    win_d = await guard.evaluate_async(
        KeyChordAction(keys=["WIN", "D"]), uia_snapshot=gmail_uia, virtual_screen=vscreen, windows=gmail_win
    )
    hover = await guard.evaluate_async(
        HoverAction(x_norm=200.0, y_norm=200.0, dwell_ms=200),
        uia_snapshot=gmail_uia,
        virtual_screen=vscreen,
        windows=gmail_win,
    )
    compose = await guard.evaluate_async(
        ClickAction(button=MouseButton.LEFT, count=1, x_norm=57.0, y_norm=152.0),
        uia_snapshot=gmail_uia,
        virtual_screen=vscreen,
        windows=gmail_win,
    )
    assert win_d.verdict == PolicyVerdict.ALLOW
    assert hover.verdict == PolicyVerdict.ALLOW
    assert compose.verdict == PolicyVerdict.ALLOW
    assert tier2_calls == 0

    send_btn = await guard.evaluate_async(
        ClickAction(button=MouseButton.LEFT, count=1, x_norm=286.0, y_norm=481.0),
        uia_snapshot=gmail_uia,
        virtual_screen=vscreen,
        windows=gmail_win,
    )
    assert send_btn.verdict == PolicyVerdict.REQUIRE_CONFIRMATION
    assert send_btn.tier == 1


@pytest.mark.asyncio
async def test_target_click_and_cross_window_occlusion_autofocus() -> None:
    cfg = make_config()
    ipc = OcclusionFakeIpc()
    live = ScriptedLive()
    locator = FakeLocator(table={"compose": (67.74, 151.99)})
    locator.hwnds["compose"] = 202

    @asynccontextmanager
    async def _factory() -> AsyncIterator[ScriptedLive]:
        yield live

    orch = SkyFallOrchestrator(
        config=cfg,
        ipc=ipc,
        audio=FakeAudio(),
        policy=PolicyGuard(cfg.safety),
        live_factory=_factory,
        locator=locator,
        start_armed=True,
    )
    runner = asyncio.create_task(orch.run())
    try:
        await live.incoming.put(
            LiveToolCallEvent(
                calls=(LiveToolCall(call_id="clk-1", name="click", args={"target": "Compose"}),)
            )
        )
        await _wait_until(lambda: any(r[0] == "clk-1" for r in live.tool_responses))
        resp = next(r[2] for r in live.tool_responses if r[0] == "clk-1")
        assert resp["ok"] is True
        assert resp["occluded_by"] == "[Popup Menu]"
        assert any(op == WindowOperation.DISMISS_OVERLAY for op, _, _ in ipc.window_ops)
        assert any(op == WindowOperation.FOCUS and hwnd == 202 for op, hwnd, _ in ipc.window_ops)

        clicks = [a for a in ipc.executed_actions if isinstance(a, ClickAction)]
        assert len(clicks) == 1
        assert abs(clicks[0].x_norm - 67.74) < 0.2
        # Post-action sync reports the newly focused browser as the foreground window.
        assert resp["foreground_window"] == {"process": "zen.exe", "title": "Inbox - Gmail - Zen Browser"}
        assert resp["screen_changed"] is True
    finally:
        orch.stop()
        await runner


@pytest.mark.asyncio
async def test_continuous_scroll_runs_and_stops_on_voice_stop_transcript() -> None:
    cfg = make_config()
    ipc = OcclusionFakeIpc()
    live = ScriptedLive()

    @asynccontextmanager
    async def _factory() -> AsyncIterator[ScriptedLive]:
        yield live

    orch = SkyFallOrchestrator(
        config=cfg,
        ipc=ipc,
        audio=FakeAudio(),
        policy=PolicyGuard(cfg.safety),
        live_factory=_factory,
        locator=FakeLocator(),
        start_armed=True,
    )
    # A popup must block the first attempt. Only continue the voice-stop
    # scenario once a normal simulated application has regained focus.
    rejected = await orch._handle_tool_call(LiveToolCall("covered", "scroll", {"continuous": True}))
    assert rejected["blocked"] and not ipc.executed_actions
    ipc.windows = [ipc.windows[1].model_copy(update={"is_foreground": True, "z_order": 0})]
    runner = asyncio.create_task(orch.run())
    try:
        await live.incoming.put(
            LiveToolCallEvent(
                calls=(
                    LiveToolCall(
                        call_id="cont-1",
                        name="scroll",
                        args={"direction": "down", "amount": 3, "continuous": True},
                    ),
                )
            )
        )
        await _wait_until(lambda: sum(isinstance(a, ScrollAction) for a in ipc.executed_actions) >= 2)
        await live.incoming.put(LiveInputTranscriptEvent(text="okay stop scrolling now"))
        await asyncio.sleep(0.08)
        count_after_stop = sum(isinstance(a, ScrollAction) for a in ipc.executed_actions)
        await asyncio.sleep(0.28)
        count_later = sum(isinstance(a, ScrollAction) for a in ipc.executed_actions)
        assert count_later == count_after_stop
    finally:
        orch.stop()
        await runner


@pytest.mark.asyncio
async def test_live_websocket_reconnects_on_1011_keepalive_timeout_without_error() -> None:
    cfg = make_config()
    ipc = OcclusionFakeIpc()
    audio = FakeAudio()
    sessions_opened = 0

    class ConnectionClosedError(Exception):
        pass

    class FlakyAudioVideoLive(ScriptedLive):
        def __init__(self, fail_now: bool) -> None:
            super().__init__()
            self._fail_now = fail_now

        async def send_jpeg_frame(self, jpeg_bytes: bytes) -> None:
            if self._fail_now:
                raise ConnectionClosedError("sent 1011 keepalive ping timeout")

    @asynccontextmanager
    async def _reconnecting_factory() -> AsyncIterator[FlakyAudioVideoLive]:
        nonlocal sessions_opened
        sessions_opened += 1
        yield FlakyAudioVideoLive(fail_now=(sessions_opened == 1))

    orch = SkyFallOrchestrator(
        config=cfg,
        ipc=ipc,
        audio=audio,
        policy=PolicyGuard(cfg.safety),
        live_factory=_reconnecting_factory,
        locator=FakeLocator(),
        start_armed=True,
    )
    runner = asyncio.create_task(orch.run())
    try:
        await _wait_until(lambda: sessions_opened >= 2, timeout_s=3.5)
        assert sessions_opened >= 2
    finally:
        orch.stop()
        await runner
