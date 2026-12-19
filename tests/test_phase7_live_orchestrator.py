"""Phase 7 live-orchestrator tests (spec §2-§3): loops, sync, resumption, panel, confirmation.

Every collaborator is an in-memory fake: no daemon, no real input, no windows, no network.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, cast

import pytest
from google import genai
from google.genai import types

from skyfall_brain.action_guard import ALREADY_EXECUTED_INSTRUCTION, ActionLoopGuard, canonical_json
from skyfall_brain.config import SkyFallConfig, load_config
from skyfall_brain.orchestrator import SkyFallOrchestrator, parse_color
from skyfall_brain.os_control.app_launcher import AppCatalog, AppEntry
from skyfall_brain.os_control.fast_locator import (
    GroundingCandidate,
    LocatorIpcProtocol,
    ResolvedTarget,
)
from skyfall_brain.proto import (
    AgentRunState,
    AnnotationItem,
    AuthAck,
    CircleTargetItem,
    ClickAction,
    DoubleEscapeKillEvent,
    FramePacket,
    HotkeyToggleEvent,
    HumanMouseTakeoverEvent,
    ImageFormat,
    InputAction,
    MoveNormalizedAction,
    OverlayCommand,
    PanelAnchor,
    PanelClearMarksEvent,
    PanelStopEvent,
    PanelTextSubmittedEvent,
    RectPx,
    SafetyInterrupt,
    ScrollAction,
    SetAnnotationsCmd,
    SetPanelStyleCmd,
    UiaNode,
    UiaTreeSnapshot,
    UpdateHudStatusCmd,
    WindowInfo,
    WindowOperation,
)
from skyfall_brain.providers.freefall_guide import FreefallGuide
from skyfall_brain.providers.gemini_live import (
    DESKTOP_TOOL_NAMES,
    GeminiLiveSession,
    LiveAudioEvent,
    LiveGoAwayEvent,
    LiveInputTranscriptEvent,
    LiveResumptionState,
    LiveServerEvent,
    LiveToolCall,
    LiveToolCallEvent,
    LiveTurnCompleteEvent,
    ToolScheduling,
    build_desktop_tools,
    parse_duration_ms,
)
from skyfall_brain.providers.visual_grounder import VisualTargetResult
from skyfall_brain.safety.policy_guard import PolicyGuard

VSCREEN = RectPx(x=0, y=0, width=1920, height=1080)


async def wait_until(predicate: Callable[[], bool], *, timeout_s: float = 2.5) -> None:
    deadline = time.monotonic() + timeout_s
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError("Timed out waiting for orchestrator state")
        await asyncio.sleep(0.01)


def make_config(
    *,
    live_fps: float = 2.0,
    settle_ms: int = 5,
    confirm_mode: str = "countdown",
    countdown_s: float = 0.1,
    voice_replies: bool = False,
) -> SkyFallConfig:
    base = load_config()
    return base.model_copy(
        update={
            "capture": base.capture.model_copy(
                update={"live_fps": live_fps, "post_action_settle_ms": settle_ms}
            ),
            "safety": base.safety.model_copy(
                update={"confirm_mode": confirm_mode, "confirm_countdown_s": countdown_s}
            ),
            "voice": base.voice.model_copy(update={"voice_replies": voice_replies}),
        }
    )


def _window(hwnd: int, process: str, title: str, *, fg: bool, z: int) -> WindowInfo:
    return WindowInfo(
        hwnd=hwnd,
        process_id=hwnd * 10,
        process_name=process,
        title=title,
        class_name="TestWindow",
        bounds=RectPx(x=0, y=0, width=1920, height=1080),
        is_foreground=fg,
        is_minimized=False,
        is_maximized=True,
        z_order=z,
    )


def _node(node_id: int, name: str, x: int, y: int, w: int, h: int, hwnd: int = 42) -> UiaNode:
    return UiaNode(
        id=node_id,
        name=name,
        automation_id=f"auto{node_id}",
        control_type="Button",
        bounds=RectPx(x=x, y=y, width=w, height=h),
        is_enabled=True,
        window_hwnd=hwnd,
    )


class Timeline:
    def __init__(self) -> None:
        self.events: list[tuple[str, str]] = []

    def add(self, kind: str, detail: str = "") -> None:
        self.events.append((kind, detail))

    def index(self, kind: str, detail: str = "", *, after: int = -1) -> int:
        for i, (k, d) in enumerate(self.events):
            if i > after and k == kind and (not detail or d == detail):
                return i
        return -1


class FakeIpc:
    """In-memory `IpcProtocol` double. Records everything; never touches the real desktop."""

    def __init__(self, timeline: Timeline | None = None) -> None:
        self.timeline = timeline or Timeline()
        self.auth_ack = AuthAck(
            accepted=True, session_id="p7", virtual_screen=VSCREEN, dpi_scale=1.0, error=None
        )
        self.interrupts: asyncio.Queue[SafetyInterrupt] = asyncio.Queue()
        self.executed_actions: list[InputAction] = []
        self.overlays: list[OverlayCommand] = []
        self.action_speeds: list[float] = []
        self.window_ops: list[tuple[WindowOperation, int | None, str | None]] = []
        self.frame_requests: list[tuple[int, bool]] = []
        self.front_hwnds: list[int | None] = []
        self.legacy_frame_requests = 0
        self.list_windows_calls = 0
        self.uia_snapshot_calls = 0
        self.input_delay_s = 0.0
        self.frame_ex_raises: BaseException | None = None
        self.frame_width = 960
        self.nodes: list[UiaNode] = [
            _node(1, "Refresh", 90, 90, 100, 40),
            _node(2, "Delete File", 500, 100, 120, 40),
        ]
        self.windows: list[WindowInfo] = [
            _window(42, "explorer.exe", "Explorer", fg=True, z=0),
            _window(77, "zen.exe", "YouTube - Zen Browser", fg=False, z=1),
        ]
        self._seq = 0

    def _frame(self, width: int) -> FramePacket:
        self._seq += 1
        self.timeline.add("capture", str(self._seq))
        return FramePacket(
            seq=self._seq,
            timestamp_ms=1000 + self._seq,
            width=width,
            height=round(width * 9 / 16),
            dirty_ratio=0.1,
            dirty_bbox=None,
            format=ImageFormat.JPEG,
            data=b"\xff\xd8\xff\xd9",
        )

    async def request_frame(self, timeout_s: float = 3.0) -> FramePacket:
        self.legacy_frame_requests += 1
        return self._frame(1920)

    async def request_frame_ex(
        self,
        *,
        max_width: int,
        include_cursor: bool,
        front_hwnd: int | None = None,
        timeout_s: float = 3.0,
    ) -> FramePacket:
        if self.frame_ex_raises is not None:
            raise self.frame_ex_raises
        self.frame_requests.append((max_width, include_cursor))
        self.front_hwnds.append(front_hwnd)
        return self._frame(max_width if max_width > 0 else 1920)

    async def element_at_point(
        self,
        x_norm: float,
        y_norm: float,
        *,
        timeout_s: float = 1.5,
    ) -> tuple[UiaNode | None, int]:
        px, py = VSCREEN.norm_to_px(x_norm, y_norm)
        hits = [
            n
            for n in self.nodes
            if n.bounds.x <= px <= n.bounds.x + n.bounds.width
            and n.bounds.y <= py <= n.bounds.y + n.bounds.height
        ]
        if not hits:
            # Win32 reports a top-level owner even where there is no child control.
            return (
                None,
                next(
                    (
                        w.hwnd
                        for w in self.windows
                        if w.is_foreground
                        and w.bounds.x <= px < w.bounds.x + w.bounds.width
                        and w.bounds.y <= py < w.bounds.y + w.bounds.height
                    ),
                    0,
                ),
            )
        best = min(hits, key=lambda n: n.bounds.width * n.bounds.height)
        return (best.model_copy(update={"id": 0}), best.window_hwnd)

    async def request_uia_snapshot(
        self,
        *,
        foreground_only: bool = True,
        target_hwnd: int | None = None,
        window_query: str | None = None,
        timeout_s: float = 3.0,
    ) -> UiaTreeSnapshot:
        self.uia_snapshot_calls += 1
        return UiaTreeSnapshot(
            timestamp_ms=1, window_title="Explorer", process_id=420, nodes=list(self.nodes)
        )

    async def list_windows(self, timeout_s: float = 3.0) -> list[WindowInfo]:
        self.list_windows_calls += 1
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
        matched = next(
            (
                w
                for w in self.windows
                if (target_hwnd is not None and w.hwnd == target_hwnd)
                or (query is not None and query.lower() in f"{w.process_name} {w.title}".lower())
            ),
            None,
        )
        if matched is None:
            return (False, None, "No matching window")
        if operation == WindowOperation.FOCUS:
            self.focus(matched.hwnd)
            matched = next(w for w in self.windows if w.hwnd == matched.hwnd)
        return (True, matched, None)

    def focus(self, hwnd: int) -> None:
        self.windows = [
            w.model_copy(update={"is_foreground": w.hwnd == hwnd, "z_order": 0 if w.hwnd == hwnd else 1})
            for w in self.windows
        ]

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
        if self.input_delay_s > 0:
            await asyncio.sleep(self.input_delay_s)
        self.executed_actions.append(action)
        self.timeline.add("input", action.action)
        return (True, None)

    def inject_interrupt(self, event: SafetyInterrupt) -> None:
        self.interrupts.put_nowait(event)

    async def iter_interrupts(self) -> AsyncIterator[SafetyInterrupt]:
        while True:
            yield await self.interrupts.get()

    def hud_headlines(self) -> list[str]:
        return [c.headline for c in self.overlays if isinstance(c, UpdateHudStatusCmd)]


class FakeAudio:
    """In-memory `AudioEngineProtocol` double (no PortAudio)."""

    def __init__(self) -> None:
        self.playback_enabled = True
        self.enqueued: list[bytes] = []
        self.flushes = 0
        self.mic_open = True
        self.frames: asyncio.Queue[bytes] = asyncio.Queue()
        self.enabled_calls: list[bool] = []

    @property
    def is_playing(self) -> bool:
        return bool(self.enqueued)

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    def mic_uplink_open(self) -> bool:
        return self.mic_open

    def set_capture_enabled(self, enabled: bool) -> None:
        self.capture_enabled = enabled

    def set_playback_enabled(self, enabled: bool, /) -> int:
        self.enabled_calls.append(enabled)
        self.playback_enabled = enabled
        return self.flush_playback() if not enabled else 0

    def enqueue_playback(self, pcm24k_bytes: bytes, /) -> None:
        if self.playback_enabled:
            self.enqueued.append(pcm24k_bytes)

    def flush_playback(self) -> int:
        dropped = sum(len(b) for b in self.enqueued)
        self.enqueued.clear()
        self.flushes += 1
        return dropped

    async def iter_raw_frames(self) -> AsyncIterator[bytes]:
        while True:
            yield await self.frames.get()


class FakeLocator:
    """`LocatorProtocol` double resolving targets from a fixed table of node centres."""

    def __init__(self, table: dict[str, tuple[float, float]] | None = None) -> None:
        self.table = (
            table
            if table is not None
            else {
                "refresh": (72.96, 101.95),
                "delete file": (291.82, 111.21),
                "compose": (300.0, 400.0),
            }
        )
        self.hwnds: dict[str, int] = {}
        self.resolve_calls: list[str] = []
        self.invalidations = 0
        self.candidate_list: list[GroundingCandidate] = []

    def invalidate(self) -> None:
        self.invalidations += 1

    async def prewarm(self, ipc: LocatorIpcProtocol, /) -> None:
        return None

    async def resolve_fast(
        self,
        target: str | None,
        /,
        *,
        hint_x_norm: float | None,
        hint_y_norm: float | None,
        ipc: LocatorIpcProtocol,
        virtual_screen: RectPx,
        latest_frame: FramePacket | None,
        window_query: str | None = None,
    ) -> ResolvedTarget | None:
        key = (target or "").strip().lower()
        self.resolve_calls.append(key)
        pt = self.table.get(key)
        if pt is None:
            return None
        return ResolvedTarget(
            found=True,
            x_norm=pt[0],
            y_norm=pt[1],
            radius_px=48,
            matched_label=target or "",
            source="local_uia",
            elapsed_ms=0.4,
            window_hwnd=self.hwnds.get(key, 0),
        )

    async def candidates(
        self,
        target: str | None,
        /,
        *,
        ipc: LocatorIpcProtocol,
        virtual_screen: RectPx,
        window_query: str | None = None,
        limit: int = 40,
    ) -> Sequence[GroundingCandidate]:
        return list(self.candidate_list[:limit])


class FakeGrounder:
    """`GrounderProtocol` double: never finds anything unless configured."""

    def __init__(self, som_result: VisualTargetResult | None = None) -> None:
        self.locate_calls = 0
        self.som_calls = 0
        self.som_result = som_result

    async def locate(self, jpeg_bytes: bytes, target_description: str, /) -> VisualTargetResult:
        self.locate_calls += 1
        return VisualTargetResult(
            found=False, x_norm=None, y_norm=None, confidence=0.0, reason="not visible", backend="fake"
        )

    async def locate_with_som(
        self,
        frame_jpeg: bytes,
        target: str,
        candidates: Sequence[GroundingCandidate],
        /,
        *,
        virtual_screen: RectPx,
    ) -> VisualTargetResult:
        self.som_calls += 1
        if self.som_result is not None:
            return self.som_result
        return VisualTargetResult(
            found=False, x_norm=None, y_norm=None, confidence=0.0, reason="none", backend="fake-som"
        )


class FakeLive:
    """`LiveSessionProtocol` double."""

    def __init__(self, timeline: Timeline | None = None) -> None:
        self.timeline = timeline or Timeline()
        self.incoming: asyncio.Queue[LiveServerEvent] = asyncio.Queue()
        self.tool_responses: list[tuple[str, str, dict[str, Any]]] = []
        self.schedulings: dict[str, ToolScheduling | None] = {}
        self.user_texts: list[str] = []
        self.frames_sent = 0
        self.audio_sent = 0
        self.stream_ends = 0

    async def send_audio_pcm16(self, pcm16_bytes: bytes) -> None:
        self.audio_sent += 1

    async def send_audio_stream_end(self) -> None:
        self.stream_ends += 1

    async def send_jpeg_frame(self, jpeg_bytes: bytes) -> None:
        self.frames_sent += 1
        self.timeline.add("frame")

    async def send_user_text(self, text: str) -> None:
        self.user_texts.append(text)

    async def send_tool_responses(
        self,
        responses: list[tuple[str, str, dict[str, Any]]],
        *,
        scheduling: ToolScheduling | None = None,
    ) -> None:
        for call_id, name, payload in responses:
            self.tool_responses.append((call_id, name, payload))
            self.schedulings[call_id] = scheduling
            self.timeline.add("response", call_id)

    async def iter_events(self) -> AsyncIterator[LiveServerEvent]:
        while True:
            yield await self.incoming.get()

    def response(self, call_id: str) -> dict[str, Any]:
        return next(r[2] for r in self.tool_responses if r[0] == call_id)

    def has_response(self, call_id: str) -> bool:
        return any(r[0] == call_id for r in self.tool_responses)


class Harness:
    def __init__(
        self,
        *,
        config: SkyFallConfig | None = None,
        start_armed: bool = True,
        locator: FakeLocator | None = None,
        grounder: FakeGrounder | None = None,
        app_catalog: AppCatalog | None = None,
        guide: FreefallGuide | None = None,
    ) -> None:
        self.timeline = Timeline()
        self.ipc = FakeIpc(self.timeline)
        self.audio = FakeAudio()
        self.live = FakeLive(self.timeline)
        self.locator = locator or FakeLocator()
        cfg = config or make_config()

        @asynccontextmanager
        async def _factory() -> AsyncIterator[FakeLive]:
            yield self.live

        self.orch = SkyFallOrchestrator(
            config=cfg,
            ipc=self.ipc,
            audio=self.audio,
            policy=PolicyGuard(cfg.safety),
            live_factory=_factory,
            locator=self.locator,
            visual_grounder=grounder,
            app_catalog=app_catalog,
            guide=guide,
            start_armed=start_armed,
        )
        self.task: asyncio.Task[AgentRunState] | None = None

    async def __aenter__(self) -> Harness:
        self.task = asyncio.create_task(self.orch.run())
        await asyncio.sleep(0.03)
        return self

    async def __aexit__(self, *exc: object) -> None:
        self.orch.stop()
        if self.task is not None:
            await asyncio.wait_for(self.task, timeout=3.0)

    async def call(self, call_id: str, tool: str, /, **args: Any) -> None:
        await self.live.incoming.put(
            LiveToolCallEvent(calls=(LiveToolCall(call_id=call_id, name=tool, args=args),))
        )

    async def call_and_wait(self, call_id: str, tool: str, /, **args: Any) -> dict[str, Any]:
        await self.call(call_id, tool, **args)
        await wait_until(lambda: self.live.has_response(call_id))
        return self.live.response(call_id)

    def clicks(self) -> list[ClickAction]:
        return [a for a in self.ipc.executed_actions if isinstance(a, ClickAction)]


# --------------------------------------------------------------------------- (a)


@pytest.mark.asyncio
async def test_window_changes_never_send_text_turns() -> None:
    assert not hasattr(GeminiLiveSession, "send_text_turn")
    async with Harness() as h:
        for i in range(4):
            h.ipc.focus(77 if i % 2 == 0 else 42)
            await asyncio.sleep(0.35)
        resp = await h.call_and_wait("m1", "manage_app", operation="focus", name="zen")
        assert resp["ok"] is True
        await asyncio.sleep(0.3)
        await h.ipc.interrupts.put(HotkeyToggleEvent())
        await h.ipc.interrupts.put(HotkeyToggleEvent())
        await asyncio.sleep(0.2)
        assert h.live.user_texts == []
        assert h.live.frames_sent >= 1


# --------------------------------------------------------------------------- (b)


@pytest.mark.asyncio
async def test_duplicate_click_in_same_utterance_is_blocked_until_new_utterance() -> None:
    async with Harness() as h:
        await h.live.incoming.put(LiveInputTranscriptEvent(text="click refresh"))
        await wait_until(lambda: h.orch.utterance_id == 1)
        first = await h.call_and_wait("c1", "click", target="Refresh")
        assert first["ok"] is True
        assert len(h.clicks()) == 1

        dup = await h.call_and_wait("c2", "click", target="Refresh")
        assert dup == {"ok": True, "already_executed": True, "instruction": ALREADY_EXECUTED_INSTRUCTION}
        assert len(h.clicks()) == 1

        # Read-only tools are exempt even when repeated.
        await h.call_and_wait("l1", "manage_app", operation="list")
        listed = await h.call_and_wait("l2", "manage_app", operation="list")
        assert "already_executed" not in listed

        await h.live.incoming.put(LiveTurnCompleteEvent())
        await h.live.incoming.put(LiveInputTranscriptEvent(text="click it again"))
        await wait_until(lambda: h.orch.utterance_id == 2)
        again = await h.call_and_wait("c3", "click", target="Refresh")
        assert again["ok"] is True
        assert "already_executed" not in again
        assert len(h.clicks()) == 2


def test_action_loop_guard_window_and_canonical_keys() -> None:
    now = [100.0]
    guard = ActionLoopGuard(window_s=4.0, clock=lambda: now[0])
    assert guard.note_input_transcript() is True
    assert guard.note_input_transcript() is False
    guard.record_success("click", {"target": "OK", "count": 1})
    assert guard.check("click", {"count": 1, "target": "OK"}) is not None
    assert canonical_json({"b": 1, "a": 2}) == '{"a":2,"b":1}'
    now[0] += 4.5
    assert guard.check("click", {"target": "OK", "count": 1}) is None
    guard.record_success("set_panel_style", {"font_scale": 2})
    assert guard.check("set_panel_style", {"font_scale": 2}) is None


# --------------------------------------------------------------------------- (c)


@pytest.mark.asyncio
async def test_post_action_respects_shared_video_budget_and_reports_missing_evidence() -> None:
    async with Harness(config=make_config(live_fps=0.2, settle_ms=20)) as h:
        await wait_until(lambda: h.live.frames_sent >= 1)
        resp = await h.call_and_wait("c1", "click", target="Refresh")
        tl = h.timeline
        i_input = tl.index("input", "click")
        i_frame = tl.index("frame", after=i_input)
        i_resp = tl.index("response", "c1")
        assert 0 <= i_input < i_resp
        assert i_frame == -1
        assert resp["screen_changed"] is None
        assert resp["frame_sent"] is False
        assert resp["verified"] is False and resp["outcome"] == "dispatched"
        assert resp["foreground_window"] == {"process": "explorer.exe", "title": "Explorer"}
        # Live frames are Rust-downscaled to live_max_width with the cursor composited.
        assert (960, True) in h.ipc.frame_requests
        assert h.ipc.legacy_frame_requests == 0
        # No per-click full UIA snapshot.
        assert h.ipc.uia_snapshot_calls == 0


@pytest.mark.asyncio
async def test_live_frame_falls_back_to_request_frame_and_python_downscale() -> None:
    async with Harness() as h:
        h.ipc.frame_ex_raises = TimeoutError()
        h.orch._frame_ex_supported = None
        await wait_until(lambda: h.ipc.legacy_frame_requests >= 2)
        assert h.live.frames_sent >= 1


@pytest.mark.asyncio
async def test_read_only_calls_run_concurrently_and_answer_first() -> None:
    async with Harness() as h:
        h.ipc.input_delay_s = 0.25
        await h.live.incoming.put(
            LiveToolCallEvent(
                calls=(
                    LiveToolCall(call_id="slow-click", name="click", args={"target": "Refresh"}),
                    LiveToolCall(call_id="style", name="set_panel_style", args={"font_scale": 1.6}),
                )
            )
        )
        await wait_until(lambda: h.live.has_response("slow-click"))
        order = [r[0] for r in h.live.tool_responses]
        assert order.index("style") < order.index("slow-click")


# --------------------------------------------------------------------------- (d)


@pytest.mark.asyncio
async def test_go_away_reconnects_with_saved_handle_without_repeating_action() -> None:
    cfg = make_config()
    ipc = FakeIpc()
    audio = FakeAudio()
    resumption = LiveResumptionState()
    sessions: list[FakeLive] = []
    handles_at_connect: list[str | None] = []

    @asynccontextmanager
    async def _factory() -> AsyncIterator[FakeLive]:
        handles_at_connect.append(resumption.handle)
        live = FakeLive()
        sessions.append(live)
        yield live

    orch = SkyFallOrchestrator(
        config=cfg,
        ipc=ipc,
        audio=audio,
        policy=PolicyGuard(cfg.safety),
        live_factory=_factory,
        locator=FakeLocator(),
        start_armed=True,
    )
    task = asyncio.create_task(orch.run())
    try:
        await wait_until(lambda: len(sessions) == 1)
        s1 = sessions[0]
        await s1.incoming.put(LiveInputTranscriptEvent(text="click refresh"))
        await s1.incoming.put(
            LiveToolCallEvent(calls=(LiveToolCall(call_id="a1", name="click", args={"target": "Refresh"}),))
        )
        await wait_until(lambda: s1.has_response("a1"))
        resumption.handle = "resume-handle-1"
        await s1.incoming.put(LiveGoAwayEvent(time_left_ms=800))

        await wait_until(lambda: len(sessions) == 2)
        assert handles_at_connect == [None, "resume-handle-1"]
        s2 = sessions[1]
        # The resumed model re-issues the same call: it must not run again.
        await s2.incoming.put(
            LiveToolCallEvent(calls=(LiveToolCall(call_id="a2", name="click", args={"target": "Refresh"}),))
        )
        await wait_until(lambda: s2.has_response("a2"))
        assert s2.response("a2")["already_executed"] is True
        assert sum(isinstance(a, ClickAction) for a in ipc.executed_actions) == 1
        assert s1.user_texts == [] and s2.user_texts == []
    finally:
        orch.stop()
        await asyncio.wait_for(task, timeout=3.0)


class _Upd:
    def __init__(self, handle: str) -> None:
        self.new_handle = handle
        self.resumable = True


class _GoAway:
    time_left = "1.5s"


class _SdkMsg:
    def __init__(self, *, upd: _Upd | None = None, go_away: _GoAway | None = None) -> None:
        self.server_content = None
        self.tool_call = None
        self.session_resumption_update = upd
        self.go_away = go_away


class _FakeSdkSession:
    def __init__(self, msgs: list[_SdkMsg]) -> None:
        self._msgs = msgs
        self.sent_tool_responses: list[list[types.FunctionResponse]] = []
        self.realtime_inputs: list[dict[str, Any]] = []

    async def receive(self) -> AsyncIterator[_SdkMsg]:
        msgs, self._msgs = self._msgs, []
        for m in msgs:
            yield m

    async def send_tool_response(self, *, function_responses: list[types.FunctionResponse]) -> None:
        self.sent_tool_responses.append(function_responses)

    async def send_realtime_input(self, **kwargs: Any) -> None:
        self.realtime_inputs.append(kwargs)


def _session(**kwargs: Any) -> GeminiLiveSession:
    return GeminiLiveSession(cast(genai.Client, object()), model_id="gemini-4-live", **kwargs)


@pytest.mark.asyncio
async def test_gemini_session_stores_resumption_handle_and_yields_go_away() -> None:
    state = LiveResumptionState()
    sess = _session(resumption=state)
    sess._session = _FakeSdkSession([_SdkMsg(upd=_Upd("h-42")), _SdkMsg(go_away=_GoAway())])
    events = [ev async for ev in sess.iter_events()]
    assert state.handle == "h-42"
    assert LiveGoAwayEvent(time_left_ms=1500) in events

    cfg = _session(resumption=state).build_connect_config()
    assert cfg.session_resumption is not None and cfg.session_resumption.handle == "h-42"
    assert cfg.context_window_compression is not None
    assert cfg.context_window_compression.sliding_window is not None
    assert parse_duration_ms("750ms") == 750
    assert parse_duration_ms(None) == 0


# --------------------------------------------------------------------------- (e)


@pytest.mark.asyncio
async def test_point_at_unresolved_reports_not_found_and_never_draws_center() -> None:
    grounder = FakeGrounder()
    async with Harness(locator=FakeLocator(table={}), grounder=grounder) as h:
        resp = await h.call_and_wait("p1", "point_at", target="Nonexistent widget")
        assert resp["ok"] is False
        assert resp["found"] is False
        assert resp["error"] == "Could not locate 'Nonexistent widget' on screen"
        assert grounder.locate_calls == 1
        assert not any(isinstance(c, SetAnnotationsCmd) for c in h.ipc.overlays)
        assert not any(isinstance(a, MoveNormalizedAction) for a in h.ipc.executed_actions)


@pytest.mark.asyncio
async def test_point_at_resolved_draws_circle_and_independent_pointer() -> None:
    async with Harness() as h:
        resp = await h.call_and_wait("p2", "point_at", target="Compose", label="Here")
        assert resp["ok"] is True and resp["found"] is True
        items: list[AnnotationItem] = [
            item for c in h.ipc.overlays if isinstance(c, SetAnnotationsCmd) for item in c.items
        ]
        circles = [i for i in items if isinstance(i, CircleTargetItem)]
        assert len(circles) == 1 and (circles[0].x_norm, circles[0].y_norm) == (300.0, 400.0)
        assert not any(
            getattr(i, "x_norm", None) == 500.0 and getattr(i, "y_norm", None) == 500.0 for i in items
        )
        assert items[-1].kind == "assistant_pointer" and items[-1].x_norm == 300.0
        assert not any(isinstance(a, MoveNormalizedAction) for a in h.ipc.executed_actions)


@pytest.mark.asyncio
async def test_set_of_mark_used_when_locator_is_ambiguous() -> None:
    som = VisualTargetResult(found=True, x_norm=250.0, y_norm=250.0, confidence=0.9, reason="#2", backend="g")
    grounder = FakeGrounder(som_result=som)
    locator = FakeLocator(table={})
    locator.candidate_list = [
        GroundingCandidate(
            label="Play",
            control_type="Button",
            bounds=RectPx(x=100, y=100, width=40, height=40),
            source="uia",
            score=80.0,
        ),
        GroundingCandidate(
            label="Play all",
            control_type="Button",
            bounds=RectPx(x=460, y=250, width=40, height=40),
            source="uia",
            score=78.0,
        ),
    ]
    async with Harness(locator=locator, grounder=grounder) as h:
        resp = await h.call_and_wait("s1", "click", target="Play")
        assert resp["ok"] is True
        assert resp["grounding_source"] == "som:g"
        assert grounder.som_calls == 1 and grounder.locate_calls == 0
        assert (0, False) in h.ipc.frame_requests  # clean, full-resolution grounding frame


# --------------------------------------------------------------------------- (f)


@pytest.mark.asyncio
async def test_voice_replies_false_never_enqueues_playback() -> None:
    async with Harness(config=make_config(voice_replies=False)) as h:
        await h.live.incoming.put(LiveAudioEvent(pcm24k=b"\x01\x02" * 500))
        await asyncio.sleep(0.05)
        assert h.audio.enqueued == []
        assert h.audio.enabled_calls[0] is False

        resp = await h.call_and_wait("v1", "set_panel_style", voice_replies=True)
        assert resp["applied"]["voice_replies"] is True
        await h.live.incoming.put(LiveAudioEvent(pcm24k=b"\x01\x02" * 500))
        await wait_until(lambda: bool(h.audio.enqueued))


@pytest.mark.asyncio
async def test_closed_echo_gate_drops_mic_and_ends_stream_once() -> None:
    async with Harness() as h:
        for _ in range(3):
            await h.audio.frames.put(b"\x00" * 1920)
        await wait_until(lambda: h.live.audio_sent >= 1)
        h.audio.mic_open = False
        sent_before = h.live.audio_sent
        for _ in range(4):
            await h.audio.frames.put(b"\x00" * 1920)
        await wait_until(lambda: h.live.stream_ends == 1)
        await asyncio.sleep(0.05)
        assert h.live.audio_sent == sent_before
        assert h.live.stream_ends == 1


# --------------------------------------------------------------------------- (g)


@pytest.mark.asyncio
async def test_panel_text_submitted_sends_user_text_and_new_utterance() -> None:
    async with Harness(start_armed=False) as h:
        assert not h.orch.is_armed
        before = h.orch.utterance_id
        # A question the instant grammar cannot answer goes to Live as typed text.
        # ("open my downloads" is now an instant local command and never reaches the model.)
        await h.ipc.interrupts.put(PanelTextSubmittedEvent(text="  summarize this page  "))
        await wait_until(lambda: h.live.user_texts == ["summarize this page"])
        assert h.orch.is_armed
        assert h.orch.utterance_id == before + 1

        await h.ipc.interrupts.put(PanelClearMarksEvent())
        await wait_until(lambda: any(c.cmd == "clear_annotations" for c in h.ipc.overlays))


# --------------------------------------------------------------------------- (h)


@pytest.mark.asyncio
async def test_countdown_confirmation_proceeds_after_countdown() -> None:
    async with Harness(config=make_config(countdown_s=0.3)) as h:
        resp = await h.call_and_wait("d1", "click", target="Delete File")
        assert resp["ok"] is True
        assert len(h.clicks()) == 1
        assert any(hl.startswith("Deleting in") and "cancel" in hl for hl in h.ipc.hud_headlines())


@pytest.mark.asyncio
async def test_countdown_confirmation_cancelled_by_panel_stop() -> None:
    async with Harness(config=make_config(countdown_s=3.0)) as h:
        await h.call("d2", "click", target="Delete File")
        await wait_until(lambda: h.orch.run_state == AgentRunState.PAUSED_BY_HUMAN)
        await h.ipc.interrupts.put(PanelStopEvent())
        await wait_until(lambda: h.live.has_response("d2"))
        assert h.live.response("d2")["ok"] is False
        await asyncio.sleep(0.1)
        assert h.clicks() == []
        assert h.orch.is_armed
        assert "Stopped" in h.ipc.hud_headlines()


@pytest.mark.asyncio
async def test_countdown_confirmation_cancelled_by_mouse_takeover() -> None:
    async with Harness(config=make_config(countdown_s=3.0)) as h:
        await h.call("d3", "click", target="Delete File")
        await wait_until(lambda: h.orch.run_state == AgentRunState.PAUSED_BY_HUMAN)
        await h.ipc.interrupts.put(HumanMouseTakeoverEvent(delta_px=30))
        await wait_until(lambda: h.live.has_response("d3"))
        assert h.live.response("d3")["blocked"] is True
        assert h.clicks() == []
        assert not h.orch.is_armed


@pytest.mark.asyncio
async def test_explicit_mode_requires_hotkey() -> None:
    async with Harness(config=make_config(confirm_mode="explicit", countdown_s=0.05)) as h:
        await h.call("d4", "click", target="Delete File")
        await asyncio.sleep(0.4)
        assert h.clicks() == []
        assert not h.live.has_response("d4")
        await h.ipc.interrupts.put(HotkeyToggleEvent())
        await wait_until(lambda: h.live.has_response("d4"))
        assert h.live.response("d4")["ok"] is True
        assert len(h.clicks()) == 1


@pytest.mark.asyncio
async def test_script_paths_always_need_explicit_approval(monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[str] = []
    monkeypatch.setattr("skyfall_brain.orchestrator.open_url_or_path", opened.append)
    async with Harness(config=make_config(countdown_s=0.05)) as h:
        await h.call("s1", "manage_app", operation="open", name="D:\\tools\\setup.ps1")
        await asyncio.sleep(0.3)
        assert opened == []
        await h.ipc.interrupts.put(HotkeyToggleEvent())
        await wait_until(lambda: h.live.has_response("s1"))
        assert opened == ["D:\\tools\\setup.ps1"]


# --------------------------------------------------------------------------- (i)


class _RecordingCatalog(AppCatalog):
    def __init__(self, cache_path: Path) -> None:
        super().__init__(cache_path=cache_path)
        self.launched: list[str] = []

    def launch(self, app_query: str, *, args: list[str] | None = None) -> AppEntry:
        self.launched.append(app_query)
        return AppEntry(name=app_query, launch_kind="exe", target=f"D:\\Apps\\{app_query}.exe", source="test")


@pytest.mark.asyncio
async def test_manage_app_open_focuses_running_app_without_launching(tmp_path: Path) -> None:
    catalog = _RecordingCatalog(tmp_path / "apps.json")
    async with Harness(app_catalog=catalog) as h:
        resp = await h.call_and_wait("o1", "manage_app", operation="open", name="zen")
        assert resp["ok"] is True
        assert resp["already_running"] is True and resp["launched"] is False
        assert catalog.launched == []
        assert (WindowOperation.FOCUS, 77, None) in h.ipc.window_ops

        launched = await h.call_and_wait("o2", "manage_app", operation="open", name="blender")
        assert launched["launched"] is True
        assert catalog.launched == ["blender"]


# --------------------------------------------------------------------------- (j)


@pytest.mark.asyncio
async def test_send_tool_responses_omits_scheduling_without_async_tools() -> None:
    plain = _session(async_tools=False)
    plain_sdk = _FakeSdkSession([])
    plain._session = plain_sdk
    await plain.send_tool_responses([("id1", "run_complex_task", {"ok": True})], scheduling="WHEN_IDLE")
    assert plain_sdk.sent_tool_responses[0][0].scheduling is None
    assert not plain.supports_async_tools

    asyn = _session(async_tools=True)
    asyn_sdk = _FakeSdkSession([])
    asyn._session = asyn_sdk
    await asyn.send_tool_responses([("id2", "run_complex_task", {"ok": True})], scheduling="WHEN_IDLE")
    assert asyn_sdk.sent_tool_responses[0][0].scheduling == types.FunctionResponseScheduling.WHEN_IDLE

    await asyn.send_user_text("  hello  ")
    assert asyn_sdk.realtime_inputs == [{"text": "hello"}]


def test_tool_set_is_exactly_the_phase8_tools() -> None:
    expected = (
        "reply",
        "click",
        "type_text",
        "press_keys",
        "scroll",
        "drag",
        "point_at",
        "manage_app",
        "set_panel_style",
        "run_complex_task",
        "do_task",
        "generate_image",
        "app_script",
    )
    assert expected == DESKTOP_TOOL_NAMES
    for async_tools in (False, True):
        decls = build_desktop_tools(async_tools=async_tools)[0].function_declarations or []
        assert tuple(d.name for d in decls) == expected
        by_name = {d.name: d for d in decls}
        for name, decl in by_name.items():
            params = decl.parameters
            assert params is not None and params.properties is not None
            for prop in params.properties:
                assert "x_norm" not in prop and "y_norm" not in prop, name
        assert by_name["point_at"].parameters is not None
        assert by_name["point_at"].parameters.required == ["target"]
        behavior = by_name["run_complex_task"].behavior
        assert behavior == (types.Behavior.NON_BLOCKING if async_tools else None)


@pytest.mark.asyncio
async def test_run_complex_task_answers_with_when_idle_scheduling() -> None:
    async with Harness() as h:

        class _Engine:
            async def execute(self, **kwargs: Any) -> dict[str, Any]:
                return {"ok": True, "tier": "test", "goal": kwargs["goal"]}

        h.orch._creative_engine = cast(Any, _Engine())
        resp = await h.call_and_wait("rc1", "run_complex_task", goal="Draw a sun", app_name="Paint")
        assert resp["ok"] is True
        assert h.live.schedulings["rc1"] == "WHEN_IDLE"


# --------------------------------------------------------------------------- panel style / speed


@pytest.mark.asyncio
async def test_set_panel_style_parses_colours_opacity_position_and_speed() -> None:
    async with Harness() as h:
        resp = await h.call_and_wait(
            "ps1",
            "set_panel_style",
            font_scale=9.0,
            text_color="yellow",
            bg_color="#102030",
            opacity=50,
            position="bottom-right",
            max_lines=2,
            action_speed="fast",
        )
        assert resp["ok"] is True
        style = next(c for c in h.ipc.overlays if isinstance(c, SetPanelStyleCmd))
        assert style.font_scale == 2.5
        assert style.text_rgb == 0xFFFF00 and style.bg_rgb == 0x102030
        assert style.opacity == 128
        assert style.anchor == PanelAnchor.BOTTOM_RIGHT
        assert style.max_lines == 2
        assert h.orch.action_speed == "fast"
        # The daemon-side glide multiplier is pushed over IPC (fast = 0.6x duration).
        assert h.ipc.action_speeds == [0.6]

        bad = await h.call_and_wait("ps2", "set_panel_style", text_color="notacolour")
        assert bad["ok"] is False and bad["errors"]
        assert parse_color("#abc") == 0xAABBCC


@pytest.mark.asyncio
async def test_continuous_scroll_runs_and_panel_stop_halts_it() -> None:
    async with Harness() as h:
        resp = await h.call_and_wait("sc1", "scroll", direction="down", continuous=True)
        assert resp["ok"] is True
        await wait_until(lambda: sum(isinstance(a, ScrollAction) for a in h.ipc.executed_actions) >= 2)
        await h.ipc.interrupts.put(PanelStopEvent())
        await asyncio.sleep(0.1)
        count = sum(isinstance(a, ScrollAction) for a in h.ipc.executed_actions)
        await asyncio.sleep(0.4)
        assert sum(isinstance(a, ScrollAction) for a in h.ipc.executed_actions) == count
        assert h.orch.is_armed


@pytest.mark.asyncio
async def test_double_escape_kills_pending_countdown() -> None:
    async with Harness(config=make_config(countdown_s=3.0)) as h:
        await h.call("kill", "click", target="Delete File")
        await wait_until(lambda: h.orch.run_state == AgentRunState.PAUSED_BY_HUMAN)
        assert h.ipc.watching
        await h.ipc.interrupts.put(DoubleEscapeKillEvent())
        assert h.task is not None
        assert await asyncio.wait_for(h.task, 1) == AgentRunState.EMERGENCY_KILLED
        assert not h.ipc.watching and not h.audio.capture_enabled
        assert h.clicks() == []


@pytest.mark.asyncio
async def test_concurrent_batches_cannot_duplicate_an_inflight_click() -> None:
    async with Harness() as h:
        h.ipc.input_delay_s = 0.1
        await h.call("first", "click", target="Refresh")
        await h.call("repeat", "click", target="Refresh")
        await wait_until(lambda: h.live.has_response("repeat"))
        assert h.live.response("repeat")["already_executed"] is True
        assert len(h.clicks()) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("type_text", {"text": "Stop-Process example", "press_enter": True}),
        ("type_text", {"text": "echo hello", "press_enter": True}),
        ("type_text", {"text": "echo hello\n"}),
        ("press_keys", {"keys": ["ENTER"]}),
    ],
)
async def test_terminal_requires_explicit_approval(tool: str, args: dict[str, Any]) -> None:
    async with Harness(config=make_config(countdown_s=0.05)) as h:
        h.ipc.windows[0] = _window(42, "WindowsTerminal.exe", "Terminal", fg=True, z=0)
        await h.call("shell", tool, **args)
        await wait_until(lambda: h.orch.run_state == AgentRunState.PAUSED_BY_HUMAN)
        await asyncio.sleep(0.15)
        assert not h.ipc.executed_actions
        await h.ipc.interrupts.put(HotkeyToggleEvent())
        await wait_until(lambda: h.live.has_response("shell"))
        assert h.live.response("shell")["ok"] is True


@pytest.mark.asyncio
async def test_terminal_approval_invalidated_when_foreground_changes() -> None:
    async with Harness() as h:
        h.ipc.windows[0] = _window(42, "pwsh.exe", "Terminal", fg=True, z=0)
        await h.call("shell", "type_text", text="Clear-Content example")
        await wait_until(lambda: h.orch.run_state == AgentRunState.PAUSED_BY_HUMAN)
        h.ipc.focus(77)
        await h.ipc.interrupts.put(HotkeyToggleEvent())
        await wait_until(lambda: h.live.has_response("shell"))
        assert h.live.response("shell")["blocked"] and not h.ipc.executed_actions


@pytest.mark.asyncio
async def test_stop_blocks_late_mutations_until_new_user_request() -> None:
    async with Harness() as h:
        await h.ipc.interrupts.put(PanelStopEvent())
        await wait_until(lambda: "Stopped" in h.ipc.hud_headlines())
        result = await h.call_and_wait("stale", "click", target="Refresh")
        assert result["blocked"] and not h.clicks()
        await h.ipc.interrupts.put(PanelTextSubmittedEvent(text="Refresh"))
        await wait_until(lambda: bool(h.live.user_texts))
        assert (await h.call_and_wait("new", "click", target="Refresh"))["ok"]


@pytest.mark.asyncio
async def test_takeover_rearm_releases_native_pause_and_microphone() -> None:
    async with Harness() as h:
        await h.ipc.interrupts.put(HumanMouseTakeoverEvent(delta_px=30))
        await wait_until(lambda: not h.orch.is_armed)
        assert not h.audio.capture_enabled
        await h.ipc.interrupts.put(HotkeyToggleEvent())
        await wait_until(lambda: h.orch.is_armed)
        assert h.ipc.resumed and h.audio.capture_enabled


@pytest.mark.asyncio
async def test_failed_window_focus_never_types_into_previous_window() -> None:
    async with Harness() as h:
        result = await h.call_and_wait("wrong", "type_text", text="hello", window_query="missing")
        assert not result["ok"] and not h.ipc.executed_actions


@pytest.mark.asyncio
async def test_resumption_handle_tied_to_model_and_rejected_handle_dropped() -> None:
    seen: list[tuple[str, str | None]] = []

    class Provider:
        @asynccontextmanager
        async def connect(self, *, model: str, config: types.LiveConnectConfig) -> AsyncIterator[object]:
            assert config.session_resumption is not None
            seen.append((model, config.session_resumption.handle))
            if config.session_resumption.handle:
                raise RuntimeError("handle expired")
            yield object()

    from types import SimpleNamespace

    client = cast(genai.Client, SimpleNamespace(aio=SimpleNamespace(live=Provider())))
    state = LiveResumptionState(handle="stale", model_id="backup")
    async with GeminiLiveSession(client, model_id="primary", fallback_models=("backup",), resumption=state):
        assert seen == [("backup", "stale"), ("primary", None)]
        assert state.handle is None


@pytest.mark.asyncio
async def test_no_click_when_takeover_watch_times_out(monkeypatch: pytest.MonkeyPatch) -> None:
    async with Harness(config=make_config(countdown_s=0.05)) as h:

        async def watch(active: bool) -> None:
            if active:
                raise TimeoutError("watch timeout")
            h.ipc.watching = False

        monkeypatch.setattr(h.ipc, "set_takeover_watch", watch)
        result = await h.call_and_wait("timeout", "click", target="Delete File")
        assert not result["ok"] and not h.ipc.watching and not h.clicks()


@pytest.mark.asyncio
async def test_a_batch_is_answered_once_and_a_failed_answer_surfaces(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with Harness() as h:
        sent: list[list[str]] = []
        real = h.live.send_tool_responses

        async def record(rows: list[tuple[str, str, dict[str, Any]]], **kwargs: Any) -> None:
            sent.append([r[0] for r in rows])
            await real(rows, **kwargs)

        monkeypatch.setattr(h.live, "send_tool_responses", record)
        await h.orch._execute_tool_batch(
            h.live,
            (
                LiveToolCall(call_id="mut", name="click", args={"target": "Refresh"}),
                LiveToolCall(call_id="read", name="manage_app", args={"operation": "list"}),
            ),
        )
        # One answer for the whole message: separate answers each start a new model turn.
        assert len(sent) == 1 and sorted(sent[0]) == ["mut", "read"]

        async def fail_response(*args: object, **kwargs: object) -> None:
            raise RuntimeError("response failed")

        monkeypatch.setattr(h.live, "send_tool_responses", fail_response)
        with pytest.raises(RuntimeError, match="response failed"):
            await h.orch._execute_tool_batch(
                h.live, (LiveToolCall(call_id="read2", name="manage_app", args={"operation": "list"}),)
            )


@pytest.mark.asyncio
async def test_close_tab_does_not_close_an_unrelated_tab() -> None:
    async with Harness() as h:
        result = await h.call_and_wait("missing", "manage_app", operation="close_tab", name="missing tab")
        assert result["found"] is False and not h.ipc.executed_actions


@pytest.mark.asyncio
async def test_window_scoped_click_cannot_land_outside_requested_app() -> None:
    async with Harness() as h:
        h.ipc.windows[1].bounds = RectPx(x=1500, y=0, width=300, height=900)
        result = await h.call_and_wait("outside", "click", target="Refresh", window_query="zen")
        assert result["found"] is False and not h.clicks()
