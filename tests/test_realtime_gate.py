"""Real-time pipeline: outcome gate, shared desktop, background tasks, window choice, lanes.

Everything runs against in-memory doubles; nothing touches the real desktop.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, cast

import pytest
from tests.test_phase7_live_orchestrator import (
    VSCREEN,
    FakeIpc,
    Harness,
    _node,
    _window,
    make_config,
    wait_until,
)

from skyfall_brain.os_control.creative_engine import _bound_ok
from skyfall_brain.os_control.desktop_share import WINDOW_GONE, SharedDesktopIpc, control_at
from skyfall_brain.os_control.grounding_lanes import BoxHint, ResolvedPoint, SlowOutcome
from skyfall_brain.proto import (
    ClickAction,
    ControlOperation,
    ExecuteInputMsg,
    ExecuteInputPayload,
    KeyChordAction,
    MouseButton,
    RequestFrameExMsg,
    RequestFrameExPayload,
    TypeTextAction,
    UiaNode,
    WindowControlAction,
    WindowOperation,
    _to_rust_wire_dict,
    decode_body,
    encode_body,
)
from skyfall_brain.providers.gemini_live import LiveTextEvent
from skyfall_brain.safety.policy_guard import PolicyGuard, PolicyVerdict
from skyfall_brain.task_control import TargetError, WindowRegistry

# --------------------------------------------------------------------------- outcome gate


@pytest.mark.asyncio
async def test_reply_written_before_a_failed_action_is_not_shown() -> None:
    async with Harness() as h:
        h.orch._begin_action()
        reply = asyncio.create_task(h.orch._tool_reply({"text": "I've sent the message."}))
        await asyncio.sleep(0.05)
        assert not reply.done()  # waits for the running action's real result
        await h.orch._end_action("type_text: Could not locate the message field")
        res = await reply
        assert res["ok"] is False and res["shown"] is False
        assert "Could not locate" in res["reason"]
        assert "sent" not in h.orch._bubble_assistant_text


@pytest.mark.asyncio
async def test_reply_after_a_successful_action_is_shown() -> None:
    async with Harness() as h:
        h.orch._begin_action()
        reply = asyncio.create_task(h.orch._tool_reply({"text": "Sent."}))
        await asyncio.sleep(0.05)
        await h.orch._end_action(None)
        res = await reply
        assert res["shown"] is True
        assert h.orch._bubble_assistant_text == "Sent."


@pytest.mark.asyncio
async def test_reply_with_nothing_running_is_shown_at_once() -> None:
    async with Harness() as h:
        res = await asyncio.wait_for(h.orch._tool_reply({"text": "Hello"}), timeout=0.5)
        assert res["shown"] is True


@pytest.mark.asyncio
async def test_streamed_text_is_held_while_acting_and_dropped_on_failure() -> None:
    async with Harness() as h:
        h.orch._begin_action()
        await h.live.incoming.put(LiveTextEvent(text="Message sent to Sakshi."))
        await wait_until(lambda: bool(h.orch._held_text))
        assert "Message sent" not in h.orch._bubble_assistant_text
        await h.orch._end_action("type_text: failed")
        assert not h.orch._held_text
        assert "Message sent" not in h.orch._bubble_assistant_text


@pytest.mark.asyncio
async def test_streamed_text_is_released_when_the_action_succeeds() -> None:
    async with Harness() as h:
        h.orch._begin_action()
        await h.live.incoming.put(LiveTextEvent(text="Opening the chat."))
        await wait_until(lambda: bool(h.orch._held_text))
        await h.orch._end_action(None)
        assert "Opening the chat." in h.orch._bubble_assistant_text


# --------------------------------------------------------------------------- shared desktop


@pytest.mark.asyncio
async def test_background_input_waits_for_a_live_command() -> None:
    ipc = FakeIpc()
    lock = asyncio.Lock()
    shared = SharedDesktopIpc(
        ipc, input_lock=lock, foreground_epoch=lambda: 0, virtual_screen=lambda: VSCREEN
    )
    await lock.acquire()
    task = asyncio.create_task(shared.execute_input(KeyChordAction(keys=["ctrl", "s"])))
    await asyncio.sleep(0.05)
    assert ipc.executed_actions == []  # the live command holds the desktop
    lock.release()
    assert await task == (True, None)
    assert len(ipc.executed_actions) == 1


@pytest.mark.asyncio
async def test_background_task_takes_its_window_back_after_a_live_command() -> None:
    ipc = FakeIpc()
    epoch = [0]
    shared = SharedDesktopIpc(
        ipc, input_lock=asyncio.Lock(), foreground_epoch=lambda: epoch[0], virtual_screen=lambda: VSCREEN
    )
    ipc.focus(77)
    await shared.execute_input(KeyChordAction(keys=["ctrl", "s"]))  # works in window 77
    ipc.focus(42)  # a live command moved focus
    epoch[0] += 1
    await shared.execute_input(KeyChordAction(keys=["ctrl", "s"]))
    assert (WindowOperation.FOCUS, 77, None) in ipc.window_ops
    assert next(w for w in ipc.windows if w.is_foreground).hwnd == 77


@pytest.mark.asyncio
async def test_background_task_stops_when_its_window_is_gone() -> None:
    ipc = FakeIpc()
    epoch = [0]
    shared = SharedDesktopIpc(
        ipc, input_lock=asyncio.Lock(), foreground_epoch=lambda: epoch[0], virtual_screen=lambda: VSCREEN
    )
    ipc.focus(77)
    await shared.execute_input(KeyChordAction(keys=["ctrl", "s"]))
    ipc.windows = [w for w in ipc.windows if w.hwnd != 77]
    epoch[0] += 1
    assert await shared.execute_input(KeyChordAction(keys=["ctrl", "s"])) == (False, WINDOW_GONE)
    assert len(ipc.executed_actions) == 1


# --------------------------------------------------------------------------- background tasks


class _SlowEngine:
    def __init__(self) -> None:
        self.release = asyncio.Event()
        self.started = asyncio.Event()

    async def execute(self, **kwargs: Any) -> dict[str, Any]:
        self.started.set()
        await self.release.wait()
        ok, _ = await kwargs["ipc"].execute_input(KeyChordAction(keys=["ctrl", "s"]))
        return {"ok": ok, "message": "Saved"}


@pytest.mark.asyncio
async def test_complex_task_runs_in_background_and_survives_new_commands() -> None:
    async with Harness() as h:
        engine = _SlowEngine()
        h.orch._creative_engine = cast(Any, engine)
        resp = await asyncio.wait_for(h.call_and_wait("bg1", "run_complex_task", goal="Draw a sun"), 1.0)
        assert resp["ok"] is True and resp["background"] is True
        await asyncio.wait_for(engine.started.wait(), 1.0)
        h.orch._supersede()  # the user speaks again: live work restarts, the background task stays
        await asyncio.sleep(0.05)
        assert h.orch._background_task is not None and not h.orch._background_task.done()
        # A live command runs while the background task is busy.
        live_resp = await h.call_and_wait("m1", "manage_app", operation="list")
        assert live_resp["ok"] is True
        engine.release.set()
        await asyncio.wait_for(asyncio.shield(h.orch._background_task), 1.0)
        assert h.orch._background_status() == {"goal": "Draw a sun", "state": "done", "detail": "Saved"}


@pytest.mark.asyncio
async def test_background_task_reports_progress_in_action_results() -> None:
    async with Harness() as h:
        engine = _SlowEngine()
        h.orch._creative_engine = cast(Any, engine)
        await h.call_and_wait("bg1", "run_complex_task", goal="Draw a sun")
        await asyncio.wait_for(engine.started.wait(), 1.0)
        resp = await h.call_and_wait("f1", "manage_app", operation="focus", name="zen")
        assert resp["background_task"]["state"] == "running"
        engine.release.set()


@pytest.mark.asyncio
async def test_stop_and_cancel_end_the_background_task() -> None:
    async with Harness() as h:
        engine = _SlowEngine()
        h.orch._creative_engine = cast(Any, engine)
        await h.call_and_wait("bg1", "run_complex_task", goal="Draw a sun")
        await asyncio.wait_for(engine.started.wait(), 1.0)
        resp = await h.call_and_wait("bg2", "run_complex_task", goal="stop", cancel=True)
        assert resp["ok"] is True
        task = h.orch._background_task
        assert task is not None
        await asyncio.gather(task, return_exceptions=True)
        assert task.cancelled()
        assert h.ipc.executed_actions == []

        engine2 = _SlowEngine()
        h.orch._creative_engine = cast(Any, engine2)
        await h.call_and_wait("bg3", "run_complex_task", goal="Draw a moon")
        await asyncio.wait_for(engine2.started.wait(), 1.0)
        h.orch._pause_input()  # Esc Esc / disarm
        task = h.orch._background_task
        assert task is not None
        await asyncio.gather(task, return_exceptions=True)
        assert task.cancelled()


# --------------------------------------------------------------------------- windows


def test_program_name_beats_a_title_that_mentions_it() -> None:
    reg = WindowRegistry()
    app = _window(5, "WhatsApp.exe", "WhatsApp", fg=False, z=2)
    web = _window(6, "zen.exe", "WhatsApp", fg=True, z=0)
    reg.observe([app, web])
    assert reg.resolve("whatsapp") == app


def test_ambiguous_windows_are_named_in_the_error() -> None:
    reg = WindowRegistry()
    reg.observe(
        [_window(5, "notes.exe", "Notes", fg=False, z=1), _window(6, "notes.exe", "Notes", fg=False, z=2)]
    )
    with pytest.raises(TargetError) as err:
        reg.resolve("notes")
    assert "win-1" in str(err.value) and "win-2" in str(err.value)


@pytest.mark.asyncio
async def test_a_slow_window_list_uses_the_list_from_just_now() -> None:
    async with Harness() as h:
        first = await h.orch._refresh_windows()

        async def _timeout(timeout_s: float = 3.0) -> list[Any]:
            raise TimeoutError

        h.ipc.list_windows = _timeout  # type: ignore[method-assign]
        assert await h.orch._refresh_windows() == first


# --------------------------------------------------------------------------- lanes


@pytest.mark.asyncio
async def test_visual_lane_starts_with_the_local_lane_when_a_box_is_given() -> None:
    async with Harness() as h:
        times: dict[str, float] = {}

        async def fast(target: str, **_: Any) -> ResolvedPoint | None:
            times["fast_start"] = time.monotonic()
            await asyncio.sleep(0.2)
            return None

        async def slow(target: str, **_: Any) -> SlowOutcome:
            times["slow_start"] = time.monotonic()
            await asyncio.sleep(0.05)
            return SlowOutcome(ResolvedPoint(500.0, 500.0, 40, "cloud", 1, 0, None), (), "")

        h.orch._lanes.fast = fast  # type: ignore[method-assign]
        h.orch._lanes.slow = slow  # type: ignore[method-assign]
        hint = BoxHint.parse([450, 450, 550, 550])
        start = time.monotonic()
        point, _ = await h.orch._resolve_target("Send", window_query=None, hint=hint)
        assert point is not None and point.source == "cloud"
        assert times["slow_start"] - times["fast_start"] < 0.1  # started together, not after
        assert time.monotonic() - start < 0.4


@pytest.mark.asyncio
async def test_a_local_hit_cancels_the_visual_lane() -> None:
    async with Harness() as h:
        cancelled = asyncio.Event()

        async def fast(target: str, **_: Any) -> ResolvedPoint | None:
            await asyncio.sleep(0.02)
            return ResolvedPoint(100.0, 100.0, 40, "uia", 1, 0, None)

        async def slow(target: str, **_: Any) -> SlowOutcome:
            try:
                await asyncio.sleep(5)
            except asyncio.CancelledError:
                cancelled.set()
                raise
            return SlowOutcome(None, (), "")

        h.orch._lanes.fast = fast  # type: ignore[method-assign]
        h.orch._lanes.slow = slow  # type: ignore[method-assign]
        point, _ = await h.orch._resolve_target(
            "Send", window_query=None, hint=BoxHint.parse([50, 50, 150, 150])
        )
        assert point is not None and point.source == "uia"
        assert cancelled.is_set()


# --------------------------------------------------------------------------- no-pointer actions


def _field(node_id: int, name: str, kind: str, x: int, y: int, w: int, h: int, hwnd: int = 77) -> UiaNode:
    return _node(node_id, name, x, y, w, h, hwnd=hwnd).model_copy(update={"control_type": kind})


def _covered_task() -> tuple[FakeIpc, SharedDesktopIpc, list[int]]:
    """A background task bound to window 77 while the user works in window 42 (in front)."""
    ipc = FakeIpc()
    ipc.focus(42)
    epoch = [0]
    shared = SharedDesktopIpc(
        ipc, input_lock=asyncio.Lock(), foreground_epoch=lambda: epoch[0], virtual_screen=lambda: VSCREEN
    )
    shared.bind_window(next(w for w in ipc.windows if w.hwnd == 77))
    ipc.nodes = [
        _field(10, "Save", "Button", 100, 100, 80, 30),
        _field(11, "Name", "Edit", 100, 200, 300, 30),
        _field(12, "Save", "Button", 100, 100, 80, 30, hwnd=42),  # the user's window
    ]
    return ipc, shared, epoch


def _norm(px: int, py: int) -> tuple[float, float]:
    return px * 1000.0 / (VSCREEN.width - 1), py * 1000.0 / (VSCREEN.height - 1)


@pytest.mark.asyncio
async def test_background_click_on_a_button_uses_no_mouse_and_no_focus() -> None:
    ipc, shared, _ = _covered_task()
    x, y = _norm(140, 115)
    assert await shared.execute_input(ClickAction(button=MouseButton.LEFT, count=1, x_norm=x, y_norm=y)) == (
        True,
        None,
    )
    assert len(ipc.executed_actions) == 1
    act = ipc.executed_actions[0]
    assert isinstance(act, WindowControlAction)
    assert act.operation == ControlOperation.ACTIVATE and act.node.window_hwnd == 77
    assert ipc.window_ops == []  # the user's window stayed in front
    assert next(w for w in ipc.windows if w.is_foreground).hwnd == 42


@pytest.mark.asyncio
async def test_background_typing_into_a_field_sets_its_text_directly() -> None:
    ipc, shared, _ = _covered_task()
    x, y = _norm(200, 215)
    for action in (
        ClickAction(button=MouseButton.LEFT, count=1, x_norm=x, y_norm=y),
        KeyChordAction(keys=["CTRL", "A"]),
        KeyChordAction(keys=["BACKSPACE"]),
        TypeTextAction(text="Quarterly report"),
    ):
        assert await shared.execute_input(action) == (True, None)
    assert len(ipc.executed_actions) == 1
    act = ipc.executed_actions[0]
    assert isinstance(act, WindowControlAction)
    assert act.operation == ControlOperation.SET_TEXT and act.text == "Quarterly report"
    assert ipc.window_ops == []
    assert shared.quiet_actions == 1


@pytest.mark.asyncio
async def test_a_key_after_set_text_focuses_the_field_for_real_first() -> None:
    ipc, shared, epoch = _covered_task()
    x, y = _norm(200, 215)
    click = ClickAction(button=MouseButton.LEFT, count=1, x_norm=x, y_norm=y)
    for action in (click, KeyChordAction(keys=["CTRL", "A"]), TypeTextAction(text="Hi")):
        await shared.execute_input(action)
    epoch[0] += 1  # the user acted meanwhile
    assert await shared.execute_input(KeyChordAction(keys=["ENTER"])) == (True, None)
    assert (WindowOperation.FOCUS, 77, None) in ipc.window_ops
    assert ipc.executed_actions[-2:] == [click, KeyChordAction(keys=["ENTER"])]


@pytest.mark.asyncio
async def test_typing_without_clearing_falls_back_to_real_input() -> None:
    ipc, shared, _ = _covered_task()
    x, y = _norm(200, 215)
    click = ClickAction(button=MouseButton.LEFT, count=1, x_norm=x, y_norm=y)
    await shared.execute_input(click)
    await shared.execute_input(TypeTextAction(text=" more"))
    assert ipc.executed_actions == [click, TypeTextAction(text=" more")]


@pytest.mark.asyncio
async def test_a_click_on_no_control_takes_turns_with_real_input() -> None:
    ipc, shared, epoch = _covered_task()
    epoch[0] += 1
    x, y = _norm(900, 900)
    click = ClickAction(button=MouseButton.LEFT, count=1, x_norm=x, y_norm=y)
    assert await shared.execute_input(click) == (True, None)
    assert ipc.executed_actions == [click]
    assert (WindowOperation.FOCUS, 77, None) in ipc.window_ops


@pytest.mark.asyncio
async def test_a_refused_control_action_falls_back_to_a_real_click() -> None:
    ipc, shared, _ = _covered_task()

    async def refuse(action: Any, *, timeout_s: float = 5.0) -> tuple[bool, str | None]:
        if isinstance(action, WindowControlAction):
            return False, "control changed"
        ipc.executed_actions.append(action)
        return True, None

    ipc.execute_input = refuse  # type: ignore[method-assign]
    x, y = _norm(140, 115)
    click = ClickAction(button=MouseButton.LEFT, count=1, x_norm=x, y_norm=y)
    assert await shared.execute_input(click) == (True, None)
    assert ipc.executed_actions == [click]


@pytest.mark.asyncio
async def test_background_frames_draw_the_task_window_on_top() -> None:
    ipc, shared, _ = _covered_task()
    await shared.request_frame()
    assert ipc.front_hwnds == [77]


def test_control_at_picks_the_smallest_control_of_the_task_window() -> None:
    outer = _field(1, "Toolbar item", "ListItem", 0, 0, 400, 100)
    inner = _field(2, "Bold", "Button", 10, 10, 40, 40)
    other = _field(3, "Bold", "Button", 10, 10, 20, 20, hwnd=42)
    label = _field(4, "Bold", "Text", 12, 12, 10, 10)
    assert control_at([outer, inner, other, label], 77, 20, 20) == inner
    assert control_at([outer, inner], 77, 300, 50) == outer
    assert control_at([outer, inner], 77, 900, 900) is None


def test_policy_still_guards_no_pointer_actions() -> None:
    policy = PolicyGuard(make_config().safety)
    send = WindowControlAction(
        node=_field(1, "Send", "Button", 0, 0, 10, 10), process_id=770, operation=ControlOperation.ACTIVATE
    )
    open_btn = send.model_copy(update={"node": _field(2, "Open", "Button", 0, 0, 10, 10)})
    assert policy.evaluate_tier1(send, uia_snapshot=None, virtual_screen=VSCREEN).verdict == (
        PolicyVerdict.REQUIRE_CONFIRMATION
    )
    assert policy.evaluate_tier1(open_btn, uia_snapshot=None, virtual_screen=VSCREEN).verdict == (
        PolicyVerdict.ALLOW
    )


def test_engine_keeps_a_background_task_on_its_window_behind_others() -> None:
    ipc, shared, _ = _covered_task()
    bound = next(w for w in ipc.windows if w.hwnd == 77)
    assert _bound_ok(shared, bound, ipc.windows) is True  # covered, still its window
    assert _bound_ok(ipc, bound, ipc.windows) is False  # a live task needs it in front
    gone = [w for w in ipc.windows if w.hwnd != 77]
    assert _bound_ok(shared, bound, gone) is False


def test_wire_layout_of_new_messages() -> None:
    plain = _to_rust_wire_dict(
        RequestFrameExMsg(payload=RequestFrameExPayload(max_width=0, include_cursor=False))
    )
    assert plain["payload"] == {"max_width": 0, "include_cursor": False}
    front = _to_rust_wire_dict(
        RequestFrameExMsg(payload=RequestFrameExPayload(max_width=0, include_cursor=False, front_hwnd=77))
    )
    assert front["payload"]["front_hwnd"] == 77
    act = WindowControlAction(
        node=_field(1, "Save", "Button", 0, 0, 10, 10),
        process_id=770,
        operation=ControlOperation.SET_TEXT,
        text="x",
    )
    wire = _to_rust_wire_dict(ExecuteInputMsg(payload=ExecuteInputPayload(request_id=5, action=act)))
    assert wire["payload"]["action"]["action"] == "window_control"
    assert wire["payload"]["action"]["params"]["operation"] == "set_text"
    assert decode_body(
        encode_body(ExecuteInputMsg(payload=ExecuteInputPayload(request_id=5, action=act)))
    ) == (ExecuteInputMsg(payload=ExecuteInputPayload(request_id=5, action=act)))
