"""Phase 4 + 4.5 tests: floating speech bubbles, whole-OS window/tab control, grounding, & guard."""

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
from skyfall_brain.os_control.app_launcher import AppCatalog, AppEntry, _scan_dir_exes
from skyfall_brain.proto import (
    ArrowGuideItem,
    AuthAck,
    ClickAction,
    DragAction,
    FloatingLabelItem,
    FramePacket,
    ImageFormat,
    InputAction,
    KeyChordAction,
    MouseButton,
    OverlayCommand,
    RectPx,
    SafetyInterrupt,
    SetAnnotationsCmd,
    SetSpeechBubblesCmd,
    UiaNode,
    UiaTreeSnapshot,
    WindowInfo,
    WindowOperation,
)
from skyfall_brain.providers.gemini_live import (
    LiveInputTranscriptEvent,
    LiveInterruptedEvent,
    LiveOutputTranscriptEvent,
    LiveServerEvent,
    LiveToolCall,
    LiveToolCallEvent,
    LiveTurnCompleteEvent,
)
from skyfall_brain.providers.visual_grounder import VisualGrounder, annotate_grid_crop
from skyfall_brain.safety.policy_guard import PolicyGuard, PolicyVerdict
from test_phase7_live_orchestrator import FakeAudio, FakeLocator, make_config


async def _wait_until(predicate: Callable[[], bool], *, timeout_s: float = 2.0) -> None:
    deadline = time.monotonic() + timeout_s
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError("Timed out waiting for async condition")
        await asyncio.sleep(0.015)


class MultiWindowFakeIpc:
    """Deterministic IPC mock simulating Terminal foreground + Zen Browser background."""

    def __init__(self) -> None:
        self.auth_ack = AuthAck(
            accepted=True,
            session_id="whole-os-sess",
            virtual_screen=RectPx(x=0, y=0, width=1920, height=1080),
            dpi_scale=1.0,
            error=None,
        )
        self.interrupts: asyncio.Queue[SafetyInterrupt] = asyncio.Queue()
        self.executed_actions: list[InputAction] = []
        self.overlays: list[OverlayCommand] = []
        self.action_speeds: list[float] = []
        self.managed_ops: list[tuple[WindowOperation, int | None, str | None]] = []
        self.windows: list[WindowInfo] = [
            WindowInfo(
                hwnd=101,
                process_id=1001,
                process_name="WindowsTerminal.exe",
                title="Windows PowerShell",
                class_name="CASCADIA_HOSTING_WINDOW_CLASS",
                bounds=RectPx(x=0, y=0, width=960, height=1080),
                is_foreground=True,
                is_minimized=False,
                is_maximized=False,
                z_order=0,
            ),
            WindowInfo(
                hwnd=202,
                process_id=2002,
                process_name="zen.exe",
                title="GitHub - Zen Browser",
                class_name="MozillaWindowClass",
                bounds=RectPx(x=960, y=0, width=960, height=1080),
                is_foreground=False,
                is_minimized=False,
                is_maximized=False,
                z_order=1,
            ),
        ]
        self._tab_open = True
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
        px, _py = self.auth_ack.virtual_screen.norm_to_px(x_norm, y_norm)
        hit = next((w for w in self.windows if w.bounds.x <= px <= w.bounds.x + w.bounds.width), None)
        if hit and hit.hwnd == 202 and self._tab_open and 1080 <= px <= 1220 and 16 <= _py <= 50:
            snap = await self.request_uia_snapshot(target_hwnd=202)
            return snap.nodes[0], 202
        return (None, hit.hwnd if hit is not None else 0)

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
        self.managed_ops.append((operation, target_hwnd, query))
        matched: WindowInfo | None = None
        for w in self.windows:
            if (target_hwnd is not None and w.hwnd == target_hwnd) or (
                query is not None
                and (query.lower() in w.process_name.lower() or query.lower() in w.title.lower())
            ):
                matched = w
                break
        if matched is None:
            return (False, None, "not found")
        if operation == WindowOperation.FOCUS:
            self.windows = [
                w.model_copy(
                    update={
                        "is_foreground": w.hwnd == matched.hwnd,
                        "z_order": 0 if w.hwnd == matched.hwnd else 1,
                    }
                )
                for w in self.windows
            ]
            matched = next(w for w in self.windows if w.hwnd == matched.hwnd)
        return (True, matched, None)

    async def request_uia_snapshot(
        self,
        *,
        foreground_only: bool = True,
        target_hwnd: int | None = None,
        window_query: str | None = None,
        timeout_s: float = 3.0,
    ) -> UiaTreeSnapshot:
        nodes: list[UiaNode] = []
        if target_hwnd == 202 or (window_query and "zen" in window_query.lower()):
            if self._tab_open:
                nodes.append(
                    UiaNode(
                        id=10,
                        name="GitHub Tab",
                        automation_id="tab-1",
                        control_type="TabItem",
                        bounds=RectPx(x=1080, y=16, width=140, height=34),
                        is_enabled=True,
                        window_hwnd=202,
                    )
                )
            return UiaTreeSnapshot(
                timestamp_ms=2,
                window_title="GitHub - Zen Browser",
                process_id=2002,
                nodes=nodes,
            )
        fg = next((w for w in self.windows if w.is_foreground), self.windows[0])
        return UiaTreeSnapshot(
            timestamp_ms=2,
            window_title=fg.title,
            process_id=fg.process_id,
            nodes=nodes,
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
        if isinstance(action, ClickAction) and action.button == MouseButton.MIDDLE:
            self._tab_open = False
        if isinstance(action, KeyChordAction) and action.keys == ["CTRL", "W"]:
            self._tab_open = False
        return (True, None)

    async def iter_interrupts(self) -> AsyncIterator[SafetyInterrupt]:
        while True:
            yield await self.interrupts.get()


class ScriptedLiveSession:
    """In-memory mock recording all Gemini Live tool responses."""

    def __init__(self) -> None:
        self.incoming: asyncio.Queue[LiveServerEvent] = asyncio.Queue()
        self.tool_responses: list[tuple[str, str, dict[str, Any]]] = []

    async def send_audio_pcm16(self, pcm16_bytes: bytes) -> None:
        return None

    async def send_audio_stream_end(self) -> None:
        return None

    async def send_jpeg_frame(self, jpeg_bytes: bytes) -> None:
        return None

    async def send_user_text(self, text: str) -> None:
        return None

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


@pytest.mark.asyncio
async def test_speech_bubbles_arrows_and_modifier_clicks() -> None:
    """Verify streaming user/answer/action bubbles, arrow callouts, and modifier clicks."""
    cfg = make_config()
    ipc = MultiWindowFakeIpc()
    policy = PolicyGuard(cfg.safety)
    live = ScriptedLiveSession()

    @asynccontextmanager
    async def fake_live_factory() -> AsyncIterator[ScriptedLiveSession]:
        yield live

    orch = SkyFallOrchestrator(
        config=cfg,
        ipc=ipc,
        audio=FakeAudio(),
        policy=policy,
        live_factory=fake_live_factory,
        locator=FakeLocator(table={"add mesh": (710.0, 180.0)}),
        start_armed=True,
    )
    run_task = asyncio.create_task(orch.run())
    try:
        await asyncio.sleep(0.05)
        await live.incoming.put(LiveInputTranscriptEvent(text="What is that menu and shift-click it?"))
        await live.incoming.put(LiveOutputTranscriptEvent(text="That is the Blender Add Mesh menu."))
        await live.incoming.put(LiveOutputTranscriptEvent(text="Double shift-clicking it now."))
        await live.incoming.put(
            LiveToolCallEvent(
                calls=(
                    LiveToolCall("focus-1", "manage_app", {"operation": "focus", "name": "zen"}),
                    LiveToolCall(
                        call_id="ann-1",
                        name="point_at",
                        args={"kind": "arrow", "target": "Add Mesh", "label": "Add Mesh Menu"},
                    ),
                    LiveToolCall(
                        call_id="clk-1",
                        name="click",
                        args={
                            "target": "Add Mesh",
                            "button": "left",
                            "count": 2,
                            "modifiers": ["SHIFT"],
                            "window_query": "zen",
                        },
                    ),
                )
            )
        )
        await live.incoming.put(LiveTurnCompleteEvent())
        await _wait_until(lambda: any(r[0] == "clk-1" for r in live.tool_responses))
        await asyncio.sleep(0.04)

        speech_cmds = [cmd for cmd in ipc.overlays if isinstance(cmd, SetSpeechBubblesCmd)]
        assert any(
            c.user_text == "What is that menu and shift-click it?"
            and c.assistant_text is not None
            and "Blender Add Mesh menu" in c.assistant_text
            and "Double shift-clicking it now." in c.assistant_text
            for c in speech_cmds
        )
        assert any(c.action_text and "SHIFT+Clicking Add Mesh" in c.action_text for c in speech_cmds)

        ann_cmds = [cmd for cmd in ipc.overlays if isinstance(cmd, SetAnnotationsCmd)]
        assert any(
            isinstance(item, ArrowGuideItem) and (item.to_x_norm, item.to_y_norm) == (710.0, 180.0)
            for cmd in ann_cmds
            for item in cmd.items
        )
        assert any(
            isinstance(item, FloatingLabelItem) and item.text == "Add Mesh Menu"
            for cmd in ann_cmds
            for item in cmd.items
        )

        clicks = [a for a in ipc.executed_actions if isinstance(a, ClickAction)]
        assert len(clicks) == 1
        assert clicks[0].count == 2
        assert clicks[0].modifiers == ["SHIFT"]
        assert (WindowOperation.FOCUS, 202, None) in ipc.managed_ops

        # Barge-in clears active assistant/action speech bubbles cleanly.
        await live.incoming.put(LiveInterruptedEvent())
        await asyncio.sleep(0.08)
        last_speech = [cmd for cmd in ipc.overlays if isinstance(cmd, SetSpeechBubblesCmd)][-1]
        assert last_speech.assistant_text is None
        assert last_speech.action_text is None
    finally:
        orch.stop()
        await run_task


@pytest.mark.asyncio
async def test_close_tab_focuses_background_zen_and_modifier_drag() -> None:
    """Verify closing background Zen tab while Terminal was foreground + Shift+Middle drag."""
    cfg = make_config()
    ipc = MultiWindowFakeIpc()
    tier2_calls = 0

    async def fail_if_tier2_called(*_args: object) -> Any:
        nonlocal tier2_calls
        tier2_calls += 1
        raise AssertionError("Zen click/close_tab must not be treated as Terminal Tier-2!")

    policy = PolicyGuard(cfg.safety, tier2_verifier=fail_if_tier2_called)
    live = ScriptedLiveSession()

    @asynccontextmanager
    async def fake_live_factory() -> AsyncIterator[ScriptedLiveSession]:
        yield live

    orch = SkyFallOrchestrator(
        config=cfg,
        ipc=ipc,
        audio=FakeAudio(),
        policy=policy,
        live_factory=fake_live_factory,
        locator=FakeLocator(table={"cube": (650.0, 400.0), "viewport corner": (750.0, 500.0)}),
        start_armed=True,
    )
    run_task = asyncio.create_task(orch.run())
    try:
        await asyncio.sleep(0.05)
        await live.incoming.put(
            LiveToolCallEvent(
                calls=(
                    LiveToolCall(
                        call_id="tab-1",
                        name="manage_app",
                        args={"operation": "close_tab", "name": "GitHub Tab"},
                    ),
                    LiveToolCall(
                        call_id="drag-1",
                        name="drag",
                        args={
                            "from_target": "Cube",
                            "to_target": "Viewport corner",
                            "button": "middle",
                            "modifiers": ["SHIFT"],
                        },
                    ),
                )
            )
        )
        await _wait_until(lambda: any(r[0] == "drag-1" for r in live.tool_responses))

        assert tier2_calls == 0
        assert (WindowOperation.FOCUS, 202, None) in ipc.managed_ops
        tab_resp = next(r[2] for r in live.tool_responses if r[0] == "tab-1")
        assert tab_resp["ok"] is True
        assert tab_resp["method"] == "middle_click_tab"
        assert tab_resp["tabs_before"] == 1
        assert tab_resp["tabs_after"] == 0

        drags = [a for a in ipc.executed_actions if isinstance(a, DragAction)]
        assert len(drags) == 1
        assert drags[0].button == MouseButton.MIDDLE
        assert drags[0].modifiers == ["SHIFT"]
    finally:
        orch.stop()
        await run_task


@pytest.mark.asyncio
async def test_target_aware_policy_guard_handles_multi_window_and_shell() -> None:
    """Clicks inside Zen skip Tier-2 while clicks inside Terminal & destructive PS trigger it."""
    cfg = load_config()
    vscreen = RectPx(x=0, y=0, width=1920, height=1080)
    wins = MultiWindowFakeIpc().windows
    tier2_reasons: list[str] = []

    async def mock_tier2(ctx: str, _act: InputAction, _uia: object) -> Any:
        tier2_reasons.append(ctx)
        from skyfall_brain.safety.policy_guard import PolicyDecision

        return PolicyDecision(verdict=PolicyVerdict.REQUIRE_CONFIRMATION, tier=2, reason=ctx)

    guard = PolicyGuard(cfg.safety, tier2_verifier=mock_tier2)

    # Zen occupies right half (x=[960..1920] -> x_norm=750.0); Terminal is foreground on left half.
    zen_click = ClickAction(button=MouseButton.LEFT, count=1, x_norm=750.0, y_norm=200.0)
    zen_dec = await guard.evaluate_async(zen_click, uia_snapshot=None, virtual_screen=vscreen, windows=wins)
    assert zen_dec.verdict == PolicyVerdict.ALLOW
    assert tier2_reasons == []

    # Click inside Terminal left half (x_norm=200.0) escalates to Tier-2 with safety rubric prefix.
    term_click = ClickAction(button=MouseButton.LEFT, count=1, x_norm=200.0, y_norm=200.0)
    term_dec = await guard.evaluate_async(term_click, uia_snapshot=None, virtual_screen=vscreen, windows=wins)
    assert term_dec.verdict == PolicyVerdict.REQUIRE_CONFIRMATION
    assert len(tier2_reasons) == 1
    assert "SKYFALL WINDOWS 11 DESKTOP SAFETY POLICY" in tier2_reasons[0]

    # Destructive PowerShell commands ALWAYS require human confirmation.
    ps_bad = guard.evaluate_shell_command("Remove-Item -Recurse -Force D:\\some_folder")
    assert ps_bad.verdict == PolicyVerdict.REQUIRE_CONFIRMATION
    ps_ok = guard.evaluate_shell_command("Get-Date")
    assert ps_ok.verdict == PolicyVerdict.ALLOW


def test_app_catalog_resolution_and_visual_grid_crop(tmp_path: Path) -> None:
    """Verify synthetic app scanning skips installers, prioritizes D:, & creates valid grids."""
    app_dir = tmp_path / "Blender"
    app_dir.mkdir(parents=True)
    (app_dir / "blender.exe").write_bytes(b"MZ")
    (app_dir / "uninstall.exe").write_bytes(b"MZ")
    scanned = _scan_dir_exes(tmp_path, max_depth=2)
    assert [e.name for e in scanned] == ["blender"]

    cache_file = tmp_path / "catalog.json"
    entries = [
        AppEntry(
            name="Blender 4.2",
            launch_kind="exe",
            target=r"C:\Program Files\Blender\blender.exe",
            source="test",
        ),
        AppEntry(
            name="blender",
            launch_kind="exe",
            target=r"D:\Blender\blender-5.3.0-windows-x64\blender.exe",
            source="test",
        ),
        AppEntry(
            name="zen",
            launch_kind="exe",
            target=r"D:\Zen Browser\zen.exe",
            source="test",
        ),
    ]
    cache_file.write_text(json.dumps([e.model_dump() for e in entries]), encoding="utf-8")
    catalog = AppCatalog(cache_path=cache_file)
    resolved_blender = catalog.resolve("Blender")
    assert resolved_blender is not None
    assert resolved_blender.target.startswith("D:\\")
    resolved_zen = catalog.resolve("Zen Browser")
    assert resolved_zen is not None
    assert resolved_zen.target.endswith("zen.exe")

    img = Image.new("RGB", (640, 360), color=(24, 30, 48))
    buf = io.BytesIO()
    img.save(buf, format="JPEG")
    grid_jpeg, (x0, y0, x1, y1) = annotate_grid_crop(buf.getvalue(), region=(250.0, 250.0, 500.0, 500.0))
    from skyfall_brain.providers.visual_grounder import _parse_grounder_json

    assert len(grid_jpeg) > 200
    assert (x0, y0, x1, y1) == (250.0, 250.0, 750.0, 750.0)
    parsed = _parse_grounder_json(
        '{"found": true, "x_norm": 412.5, "y_norm": 620.0, "confidence": 0.96, "reason": "Add Menu"}',
        backend="gemini-4-hydrogen",
    )
    assert parsed.found is True
    assert parsed.x_norm == 412.5
    assert parsed.y_norm == 620.0
    assert VisualGrounder(client=None) is not None
