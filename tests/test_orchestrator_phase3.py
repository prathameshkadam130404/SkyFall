"""Deterministic end-to-end tests for `SkyFallOrchestrator` using mock IPC & Gemini Live."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import cast

import pytest
from google import genai

from skyfall_brain.orchestrator import SkyFallOrchestrator
from skyfall_brain.proto import (
    AgentRunState,
    AuthAck,
    ClickAction,
    DoubleEscapeKillEvent,
    FramePacket,
    HotkeyToggleEvent,
    HumanMouseTakeoverEvent,
    ImageFormat,
    InputAction,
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
    GeminiLiveSession,
    LiveAudioEvent,
    LiveInterruptedEvent,
    LiveServerEvent,
    LiveTextEvent,
    LiveToolCall,
    LiveToolCallEvent,
    LiveTurnCompleteEvent,
)
from skyfall_brain.safety.policy_guard import PolicyGuard
from test_phase7_live_orchestrator import FakeAudio, FakeLive, FakeLocator, make_config, wait_until


class FakeIpc:
    """In-memory mock of `SkyFallIpcClient` recording overlay/input commands."""

    def __init__(self) -> None:
        self.auth_ack = AuthAck(
            accepted=True,
            session_id="mock-sess",
            virtual_screen=RectPx(x=0, y=0, width=1920, height=1080),
            dpi_scale=1.25,
            error=None,
        )
        self.interrupts: asyncio.Queue[SafetyInterrupt] = asyncio.Queue()
        self.executed_actions: list[InputAction] = []
        self.overlays: list[OverlayCommand] = []
        self.action_speeds: list[float] = []
        self.windows: list[WindowInfo] = [
            WindowInfo(
                hwnd=42,
                process_id=42,
                process_name="explorer.exe",
                title="Explorer",
                class_name="CabinetWClass",
                bounds=RectPx(x=0, y=0, width=1920, height=1080),
                is_foreground=True,
                is_minimized=False,
                is_maximized=True,
                z_order=0,
            )
        ]
        self.nodes: list[UiaNode] = [
            UiaNode(
                id=1,
                name="Refresh",
                automation_id="btnRefresh",
                control_type="Button",
                bounds=RectPx(x=90, y=90, width=100, height=40),
                is_enabled=True,
                window_hwnd=42,
            ),
            UiaNode(
                id=2,
                name="Delete File",
                automation_id="btnDelete",
                control_type="Button",
                bounds=RectPx(x=500, y=100, width=120, height=40),
                is_enabled=True,
                window_hwnd=42,
            ),
        ]
        self._seq = 0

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
        matched: WindowInfo | None = None
        for w in self.windows:
            if (target_hwnd is not None and w.hwnd == target_hwnd) or (
                query is not None
                and (query.lower() in w.process_name.lower() or query.lower() in w.title.lower())
            ):
                matched = w
                break
        if matched is None:
            return (False, None, "No matching window")
        return (True, matched, None)

    async def request_frame(self, timeout_s: float = 3.0) -> FramePacket:
        return await self.request_frame_ex(max_width=0, include_cursor=True, timeout_s=timeout_s)

    async def request_frame_ex(
        self,
        *,
        max_width: int,
        include_cursor: bool,
        timeout_s: float = 3.0,
    ) -> FramePacket:
        self._seq += 1
        return FramePacket(
            seq=self._seq,
            timestamp_ms=1000 + self._seq,
            width=max_width or 1920,
            height=1080,
            dirty_ratio=0.1,
            dirty_bbox=None,
            format=ImageFormat.JPEG,
            data=b"\xff\xd8\xff\xd9",
        )

    async def element_at_point(
        self,
        x_norm: float,
        y_norm: float,
        *,
        timeout_s: float = 1.5,
    ) -> tuple[UiaNode | None, int]:
        px, py = self.auth_ack.virtual_screen.norm_to_px(x_norm, y_norm)
        for n in self.nodes:
            b = n.bounds
            if b.x <= px <= b.x + b.width and b.y <= py <= b.y + b.height:
                return (n.model_copy(update={"id": 0}), n.window_hwnd)
        return (None, 42)

    async def request_uia_snapshot(
        self,
        *,
        foreground_only: bool = True,
        target_hwnd: int | None = None,
        window_query: str | None = None,
        timeout_s: float = 3.0,
    ) -> UiaTreeSnapshot:
        return UiaTreeSnapshot(timestamp_ms=1, window_title="Explorer", process_id=42, nodes=list(self.nodes))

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


@pytest.mark.asyncio
async def test_orchestrator_arming_policy_approval_and_kill_switch() -> None:
    cfg = make_config(confirm_mode="explicit", voice_replies=True)
    ipc = FakeIpc()
    audio = FakeAudio()
    policy = PolicyGuard(cfg.safety)
    live = FakeLive()

    @asynccontextmanager
    async def _factory() -> AsyncIterator[FakeLive]:
        yield live

    orch = SkyFallOrchestrator(
        config=cfg,
        ipc=ipc,
        audio=audio,
        policy=policy,
        live_factory=_factory,
        locator=FakeLocator(),
        start_armed=False,
    )

    run_task = asyncio.create_task(orch.run())
    await asyncio.sleep(0.05)
    assert orch.run_state == AgentRunState.IDLE

    # 1. Ctrl+Space arms the session.
    await ipc.interrupts.put(HotkeyToggleEvent())
    await asyncio.sleep(0.05)
    assert orch.is_armed

    # 2. Gemini lists windows (read-only) and executes a benign target-described click.
    await live.incoming.put(
        LiveToolCallEvent(calls=(LiveToolCall(call_id="c1", name="manage_app", args={"operation": "list"}),))
    )
    await wait_until(lambda: live.has_response("c1"))
    assert live.response("c1")["ok"] is True
    assert live.response("c1")["windows"][0]["process"] == "explorer.exe"

    await live.incoming.put(
        LiveToolCallEvent(calls=(LiveToolCall(call_id="c2", name="click", args={"target": "Refresh"}),))
    )
    await wait_until(lambda: live.has_response("c2"))
    assert len(ipc.executed_actions) == 1
    assert isinstance(ipc.executed_actions[0], ClickAction)

    # 3. Destructive click on "Delete File" pauses for explicit Ctrl+Space approval.
    await live.incoming.put(
        LiveToolCallEvent(calls=(LiveToolCall(call_id="c3", name="click", args={"target": "Delete File"}),))
    )
    await wait_until(lambda: orch.run_state == AgentRunState.PAUSED_BY_HUMAN)
    assert len(ipc.executed_actions) == 1  # Still blocked awaiting user confirmation!

    await ipc.interrupts.put(HotkeyToggleEvent())
    await wait_until(lambda: live.has_response("c3"))
    assert len(ipc.executed_actions) == 2

    # 4. Malformed / null LLM tool args return structured results without crashing the downlink.
    await live.incoming.put(
        LiveToolCallEvent(
            calls=(
                LiveToolCall(call_id="c4", name="click", args={"button": None}),
                LiveToolCall(call_id="c5", name="scroll", args={"direction": None, "amount": None}),
            )
        )
    )
    await wait_until(lambda: live.has_response("c5"))
    assert live.response("c4")["ok"] is False
    # A failed step invalidates the rest of that ordered batch. A fresh call remains usable.
    assert live.response("c5")["blocked"] is True
    assert len(ipc.executed_actions) == 2
    await live.incoming.put(
        LiveToolCallEvent(
            calls=(LiveToolCall(call_id="c6", name="scroll", args={"direction": None, "amount": None}),)
        )
    )
    await wait_until(lambda: live.has_response("c6"))
    assert live.response("c6")["ok"] is True
    assert isinstance(ipc.executed_actions[-1], ScrollAction)
    assert ipc.executed_actions[-1].delta_y == -600

    # 5. With voice replies on, audio plays and is flushed on barge-in and mouse takeover.
    await live.incoming.put(LiveAudioEvent(pcm24k=b"\x01\x02" * 1000))
    await asyncio.sleep(0.03)
    assert audio.is_playing
    await live.incoming.put(LiveInterruptedEvent())
    await asyncio.sleep(0.03)
    assert not audio.is_playing

    await live.incoming.put(LiveAudioEvent(pcm24k=b"\x01\x02" * 1000))
    await asyncio.sleep(0.03)
    await ipc.interrupts.put(HumanMouseTakeoverEvent(delta_px=22))
    await asyncio.sleep(0.05)
    assert not audio.is_playing
    assert not orch.is_armed
    takeover_state: AgentRunState = orch.run_state
    assert takeover_state == AgentRunState.PAUSED_BY_HUMAN

    # 6. Double-Escape kills session cleanly.
    await ipc.interrupts.put(DoubleEscapeKillEvent())
    final_state = await asyncio.wait_for(run_task, timeout=2.0)
    assert final_state == AgentRunState.EMERGENCY_KILLED


@pytest.mark.asyncio
async def test_gemini_live_session_iter_events_spans_multiple_turns() -> None:
    """Verify `GeminiLiveSession.iter_events` continues after `turn_complete=True`."""

    class _FakePart:
        def __init__(self, text: str) -> None:
            self.text = text
            self.inline_data = None

    class _FakeTurn:
        def __init__(self, text: str) -> None:
            self.parts = [_FakePart(text)]

    class _FakeServerContent:
        def __init__(self, text: str, *, turn_complete: bool) -> None:
            self.interrupted = False
            self.model_turn = _FakeTurn(text)
            self.turn_complete = turn_complete

    class _FakeMsg:
        def __init__(self, text: str, *, turn_complete: bool) -> None:
            self.server_content = _FakeServerContent(text, turn_complete=turn_complete)
            self.tool_call = None

    class _FakeSdkSession:
        def __init__(self) -> None:
            self._turns = [
                [_FakeMsg("turn1", turn_complete=True)],
                [_FakeMsg("turn2", turn_complete=True)],
            ]

        async def receive(self) -> AsyncIterator[_FakeMsg]:
            if not self._turns:
                return
            for item in self._turns.pop(0):
                yield item

    live_sess = GeminiLiveSession(cast(genai.Client, object()), model_id="gemini-4-live")
    live_sess._session = _FakeSdkSession()

    events: list[LiveServerEvent] = []
    async for ev in live_sess.iter_events():
        events.append(ev)

    texts = [e.text for e in events if isinstance(e, LiveTextEvent)]
    completes = [e for e in events if isinstance(e, LiveTurnCompleteEvent)]
    assert texts == ["turn1", "turn2"]
    assert len(completes) == 2
