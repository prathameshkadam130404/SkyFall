"""Phase 5 tests: 503 resilience, sketch circling, click-to-type, strokes, & creative engine."""

from __future__ import annotations

import asyncio
import io
import json
import time
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from skyfall_brain.orchestrator import SkyFallOrchestrator
from skyfall_brain.os_control.app_launcher import AppCatalog
from skyfall_brain.os_control.blender_live_server import SkyFallBlenderRpcServer
from skyfall_brain.os_control.creative_engine import CreativeTaskEngine
from skyfall_brain.os_control.fast_locator import GroundingCandidate
from skyfall_brain.proto import (
    AuthAck,
    CircleTargetItem,
    ClickAction,
    FramePacket,
    HotkeyToggleEvent,
    ImageFormat,
    InputAction,
    KeyChordAction,
    MoveNormalizedAction,
    OverlayCommand,
    RectPx,
    SafetyInterrupt,
    SetAnnotationsCmd,
    SetCursorRippleCmd,
    StrokePathAction,
    TypeTextAction,
    UiaNode,
    UiaTreeSnapshot,
    UpdateHudStatusCmd,
    WindowInfo,
    WindowOperation,
)
from skyfall_brain.providers.gemini_live import (
    LiveServerEvent,
    LiveToolCall,
    LiveToolCallEvent,
)
from skyfall_brain.providers.model_router import CognitiveRouter, CognitiveTier
from skyfall_brain.providers.visual_grounder import VisualGrounder, VisualTargetResult
from skyfall_brain.safety.policy_guard import PolicyGuard
from test_phase7_live_orchestrator import FakeAudio, FakeLocator, make_config


async def _wait_until(predicate: Callable[[], bool], *, timeout_s: float = 2.0) -> None:
    deadline = time.monotonic() + timeout_s
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError("Timed out waiting for async Phase 5 state")
        await asyncio.sleep(0.015)


class Phase5FakeIpc:
    """In-memory mock recording overlay layers, cursor actions, and windows."""

    def __init__(self) -> None:
        self.auth_ack = AuthAck(
            accepted=True,
            session_id="p5-sess",
            virtual_screen=RectPx(x=0, y=0, width=1920, height=1080),
            dpi_scale=1.0,
            error=None,
        )
        self.interrupts: asyncio.Queue[SafetyInterrupt] = asyncio.Queue()
        self.executed_actions: list[InputAction] = []
        self.overlays: list[OverlayCommand] = []
        self.action_speeds: list[float] = []
        self.windows: list[WindowInfo] = [
            WindowInfo(
                hwnd=501,
                process_id=5001,
                process_name="mspaint.exe",
                title="Untitled - Paint",
                class_name="MSPaintApp",
                bounds=RectPx(x=0, y=0, width=1920, height=1080),
                is_foreground=True,
                is_minimized=False,
                is_maximized=True,
                z_order=0,
            )
        ]

    async def request_frame(self, timeout_s: float = 3.0) -> FramePacket:
        return await self.request_frame_ex(max_width=0, include_cursor=True, timeout_s=timeout_s)

    async def element_at_point(
        self,
        x_norm: float,
        y_norm: float,
        *,
        timeout_s: float = 1.5,
    ) -> tuple[UiaNode | None, int]:
        return (None, self.windows[0].hwnd)

    async def request_frame_ex(
        self,
        *,
        max_width: int,
        include_cursor: bool,
        front_hwnd: int | None = None,
        timeout_s: float = 3.0,
    ) -> FramePacket:
        img = Image.new("RGB", (320, 180), color=(30, 41, 59))
        buf = io.BytesIO()
        img.save(buf, format="JPEG")
        return FramePacket(
            seq=1,
            timestamp_ms=100,
            width=320,
            height=180,
            dirty_ratio=0.2,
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
        return (True, self.windows[0], None)

    async def request_uia_snapshot(
        self,
        *,
        foreground_only: bool = True,
        target_hwnd: int | None = None,
        window_query: str | None = None,
        timeout_s: float = 3.0,
    ) -> UiaTreeSnapshot:
        return UiaTreeSnapshot(timestamp_ms=1, window_title="Untitled - Paint", process_id=5001, nodes=[])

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
        self.schedulings: dict[str, str | None] = {}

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
        for call_id, name, payload in responses:
            self.tool_responses.append((call_id, name, payload))
            self.schedulings[call_id] = scheduling

    async def iter_events(self) -> AsyncIterator[LiveServerEvent]:
        while True:
            yield await self.incoming.get()


class _ExplodingGrounder:
    """`GrounderProtocol` double whose cloud backends always crash with 503."""

    async def locate(self, jpeg_bytes: bytes, target_description: str, /) -> VisualTargetResult:
        raise RuntimeError("503 UNAVAILABLE simulated backend crash")

    async def locate_with_som(
        self,
        frame_jpeg: bytes,
        target: str,
        candidates: Sequence[GroundingCandidate],
        /,
        *,
        virtual_screen: RectPx,
    ) -> VisualTargetResult:
        raise RuntimeError("503 UNAVAILABLE simulated backend crash")


@pytest.mark.asyncio
async def test_503_grounder_cascade_and_orchestrator_crash_immunity(tmp_path: Path) -> None:
    """VisualGrounder cascades across Gemini models cleanly on 503; orchestrator never crashes."""
    calls: list[str] = []

    class _FakeResp:
        def __init__(self, text: str) -> None:
            self.text = text

    class _FakeAsyncModels:
        async def generate_content(self, *, model: str, **_kwargs: Any) -> _FakeResp:
            calls.append(model)
            if model == "gemini-4-hydrogen":
                raise RuntimeError("503 UNAVAILABLE")
            return _FakeResp('{"point": [110, 845], "label": "Close", "confidence": 0.94}')

    class _FakeAio:
        models = _FakeAsyncModels()

    class _FakeClient:
        aio = _FakeAio()

    img = Image.new("RGB", (200, 120), color=(15, 23, 42))
    buf = io.BytesIO()
    img.save(buf, format="JPEG")

    from skyfall_brain.os_control.creative_engine import query_blender_rpc
    from skyfall_brain.providers.visual_grounder import _parse_grounder_json

    nan_parsed = _parse_grounder_json('{"found": true, "x_norm": NaN, "y_norm": 50}', backend="test")
    assert nan_parsed.found is False

    # Fail-closed auth check on SkyFallBlenderRpcServer when token is missing or wrong.
    empty_tok_path = tmp_path / "missing_tok"
    srv_closed = SkyFallBlenderRpcServer(port=0, token_path=empty_tok_path)
    srv_closed.start()
    try:
        denied = query_blender_rpc({"op": "inspect_scene"}, port=srv_closed.port, token_path=empty_tok_path)
        assert denied["ok"] is False
        assert "Unauthorized" in str(denied["error"])
    finally:
        srv_closed.stop()

    grounder = VisualGrounder(client=_FakeClient(), gemini_model="gemini-4-hydrogen")  # type: ignore[arg-type]
    res = await grounder.locate(buf.getvalue(), "close panel button")
    assert res.found is True
    assert res.backend == "gemini-3.8-flash"
    # Each grounding pass (coarse point, then ROI refine) cascades hydrogen -> 3.8-flash on 503.
    assert calls[:2] == ["gemini-4-hydrogen", "gemini-3.8-flash"]
    assert calls.count("gemini-4-hydrogen") == calls.count("gemini-3.8-flash")

    # The orchestrator recovers gracefully when every grounding backend raises.
    cfg = make_config()
    ipc = Phase5FakeIpc()
    policy = PolicyGuard(cfg.safety)
    live = ScriptedLive()

    @asynccontextmanager
    async def _factory() -> AsyncIterator[ScriptedLive]:
        yield live

    orch = SkyFallOrchestrator(
        config=cfg,
        ipc=ipc,
        audio=FakeAudio(),
        policy=policy,
        live_factory=_factory,
        locator=FakeLocator(table={}),
        visual_grounder=_ExplodingGrounder(),
        start_armed=True,
    )
    run_task = asyncio.create_task(orch.run())
    try:
        await live.incoming.put(
            LiveToolCallEvent(
                calls=(LiveToolCall(call_id="v-503", name="point_at", args={"target": "button"}),)
            )
        )
        await _wait_until(lambda: any(r[0] == "v-503" for r in live.tool_responses))
        resp = next(r[2] for r in live.tool_responses if r[0] == "v-503")
        assert resp["ok"] is False
        assert resp["found"] is False
        assert "503 UNAVAILABLE" in resp["grounding_error"]
        assert not any(isinstance(c, SetAnnotationsCmd) for c in ipc.overlays)
    finally:
        orch.stop()
        await run_task


@pytest.mark.asyncio
async def test_circle_stays_visible_with_cursor_point_and_click_to_focus_type() -> None:
    """point_at defaults to sketch circle + assistant pointer; clicks emit SetCursorRipple only."""
    cfg = make_config()
    ipc = Phase5FakeIpc()
    policy = PolicyGuard(cfg.safety)
    live = ScriptedLive()

    @asynccontextmanager
    async def _factory() -> AsyncIterator[ScriptedLive]:
        yield live

    orch = SkyFallOrchestrator(
        config=cfg,
        ipc=ipc,
        audio=FakeAudio(),
        policy=policy,
        live_factory=_factory,
        locator=FakeLocator(table={"brush preview": (620.0, 240.0), "name field": (300.0, 400.0)}),
        start_armed=True,
    )
    run_task = asyncio.create_task(orch.run())
    try:
        await live.incoming.put(
            LiveToolCallEvent(
                calls=(
                    LiveToolCall(
                        call_id="ann-1",
                        name="point_at",
                        args={"target": "Brush preview", "label": "Look here"},
                    ),
                    LiveToolCall(
                        call_id="type-1",
                        name="type_text",
                        args={
                            "text": "SkyFall rocks",
                            "target": "Name field",
                            "clear_first": True,
                            "press_enter": True,
                        },
                    ),
                    LiveToolCall(
                        call_id="stroke-1",
                        name="drag",
                        args={"path_norm": [[100.0, 100.0], [200.0, 180.0], [280.0, 120.0]]},
                    ),
                )
            )
        )
        await _wait_until(lambda: any(r[0] == "stroke-1" for r in live.tool_responses))

        # 1. Exactly one SetAnnotationsCmd containing a bold CircleTargetItem (NOT wiped by clicks).
        ann_cmds = [c for c in ipc.overlays if isinstance(c, SetAnnotationsCmd)]
        assert len(ann_cmds) == 1
        assert isinstance(ann_cmds[0].items[0], CircleTargetItem)
        assert ann_cmds[0].items[0].radius_px >= 48

        # 2. Pre-action cursor markers used SetCursorRippleCmd instead of overwriting annotations.
        ripples = [c for c in ipc.overlays if isinstance(c, SetCursorRippleCmd)]
        assert len(ripples) >= 2

        # 3. Annotation must leave physical input to the separate typing and stroke actions.
        assert ann_cmds[0].items[-1].kind == "assistant_pointer"
        assert not any(
            isinstance(a, MoveNormalizedAction) and a.x_norm == 620.0 for a in ipc.executed_actions
        )
        assert any(isinstance(a, ClickAction) and a.x_norm == 300.0 for a in ipc.executed_actions)
        assert any(isinstance(a, KeyChordAction) and a.keys == ["CTRL", "A"] for a in ipc.executed_actions)
        assert any(isinstance(a, TypeTextAction) and a.text == "SkyFall rocks" for a in ipc.executed_actions)
        assert any(isinstance(a, KeyChordAction) and a.keys == ["ENTER"] for a in ipc.executed_actions)
        assert any(isinstance(a, StrokePathAction) and len(a.points) == 3 for a in ipc.executed_actions)
    finally:
        orch.stop()
        await run_task


@pytest.mark.asyncio
async def test_tier_router_blender_rpc_and_universal_creative_engine(tmp_path: Path) -> None:
    """Verify Free-Tier vs Tier-3 classification, live Blender RPC, & universal canvas steps."""
    assert CognitiveRouter.classify_complexity("close the Zen tab") == CognitiveTier.FREE_TIER
    assert (
        CognitiveRouter.classify_complexity("make a simple house out of the cube in Blender")
        == CognitiveTier.CLAUDE_PRO
    )
    assert (
        CognitiveRouter.classify_complexity("draw a sun in Paint", app_name="Paint")
        == CognitiveTier.CLAUDE_PRO
    )

    # 1. Start an isolated loopback SkyFallBlenderRpcServer mimicking Blender 5.3 scene + bpy exec.
    tok_path = tmp_path / "tok"
    tok_path.write_text("secret-token-test", encoding="utf-8")

    def _fake_blender_handler(req: dict[str, Any]) -> dict[str, Any]:
        scene = {
            "blender_version": [5, 3, 0],
            "viewport_rect_px": {"x": 100, "y": 100, "w": 1000, "h": 700},
            "objects": [{"name": "House", "type": "MESH", "location": [0, 0, 1], "dimensions": [2, 2, 3]}],
        }
        if req.get("op") == "inspect_scene":
            return {"ok": True, "scene": scene}
        return {"ok": True, "result": {"created": ["House"]}, "scene": scene}

    rpc_srv = SkyFallBlenderRpcServer(port=0, token_path=tok_path, inline_executor=_fake_blender_handler)
    rpc_srv.start()
    try:

        class _FakeBlenderRouter(CognitiveRouter):
            async def generate_specialist(
                self,
                prompt: str,
                *,
                image_path: Path | None = None,
                timeout_s: float = 45.0,
                prefer_free_first: bool = False,
            ) -> tuple[str | None, str]:
                if "You check work done live" in prompt:
                    return "DONE", CognitiveTier.CLAUDE_PRO.value
                if "by script" in prompt:
                    return (
                        "# STEP: Walls\nresult = {'created': ['House']}\n# STEP: Roof\nresult = 1",
                        CognitiveTier.CLAUDE_PRO.value,
                    )
                return (
                    json.dumps(
                        {
                            "summary": "Sketched sun stroke in Paint",
                            "steps": [
                                {
                                    "op": "stroke_path",
                                    "points": [[400, 300], [500, 300], [500, 400], [400, 400], [400, 300]],
                                    "duration_ms": 200,
                                    "label": "Draw sun square",
                                }
                            ],
                        }
                    ),
                    CognitiveTier.CLAUDE_PRO.value,
                )

        cfg = make_config()
        ipc = Phase5FakeIpc()
        policy = PolicyGuard(cfg.safety)
        router = _FakeBlenderRouter(claude_bin="mock-claude")
        engine = CreativeTaskEngine(
            router=router,
            app_catalog=AppCatalog(cache_path=tmp_path / "apps.json"),
            policy=policy,
            blender_port=rpc_srv.port,
            token_path=tok_path,
        )
        live = ScriptedLive()

        @asynccontextmanager
        async def _factory() -> AsyncIterator[ScriptedLive]:
            yield live

        orch = SkyFallOrchestrator(
            config=cfg,
            ipc=ipc,
            audio=FakeAudio(),
            policy=policy,
            live_factory=_factory,
            locator=FakeLocator(),
            creative_engine=engine,
            tier_router=router,
            start_armed=True,
        )
        run_task = asyncio.create_task(orch.run())
        try:

            def _call(call_id: str, goal: str, app: str) -> LiveToolCallEvent:
                return LiveToolCallEvent(
                    calls=(
                        LiveToolCall(
                            call_id=call_id, name="run_complex_task", args={"goal": goal, "app_name": app}
                        ),
                    )
                )

            async def approve(reason: str) -> None:
                await _wait_until(
                    lambda: orch._pending_confirmation is not None and reason in orch._pending_confirmation[1]
                )
                await ipc.interrupts.put(HotkeyToggleEvent())

            async def background_result() -> dict[str, object]:
                task = orch._background_task
                assert task is not None
                await asyncio.wait_for(asyncio.shield(task), timeout=10)
                report = orch._background_status()
                assert report is not None
                return report

            await live.incoming.put(_call("bld-1", "Make a simple house out of the cube", "Blender"))
            await _wait_until(lambda: any(r[0] == "bld-1" for r in live.tool_responses))
            bld_res = next(r[2] for r in live.tool_responses if r[0] == "bld-1")
            # The tool answers at once; the task keeps running in the background.
            assert bld_res["ok"] is True and bld_res["background"] is True
            # Only one background task at a time.
            await live.incoming.put(_call("pnt-0", "Draw a geometric shape on canvas", "Paint"))
            await _wait_until(lambda: any(r[0] == "pnt-0" for r in live.tool_responses))
            busy = next(r[2] for r in live.tool_responses if r[0] == "pnt-0")
            assert busy["ok"] is False and "already running" in str(busy["reason"])

            # One OK per app per session; the bridge already answers, so no setup is needed.
            await approve("Allow SkyFall to edit Blender live by script")
            report = await background_result()
            assert report["state"] == "done", report
            assert "2 steps in Blender" in str(report["detail"])

            await live.incoming.put(_call("pnt-1", "Draw a geometric shape on canvas", "Paint"))
            await _wait_until(lambda: any(r[0] == "pnt-1" for r in live.tool_responses))
            assert next(r[2] for r in live.tool_responses if r[0] == "pnt-1")["ok"] is True
            assert (await background_result())["state"] == "done"
            # Long-running complex tasks report back without interrupting the live conversation.
            assert live.schedulings["bld-1"] == "WHEN_IDLE"
            assert live.schedulings["pnt-1"] == "WHEN_IDLE"
            assert any(isinstance(a, StrokePathAction) for a in ipc.executed_actions)
            assert any(
                isinstance(o, UpdateHudStatusCmd) and o.tier_badge == CognitiveTier.CLAUDE_PRO.value
                for o in ipc.overlays
            )
        finally:
            orch.stop()
            await run_task
    finally:
        rpc_srv.stop()
