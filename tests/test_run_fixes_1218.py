"""Fixes from the 18 Dec 2026 run: what went wrong there must not happen again.

Fake desktop and scripted models only: no real input reaches the user's PC."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

import skyfall_brain.orchestrator as orch_mod
from skyfall_brain.freefall_instant import match, point_subject
from skyfall_brain.orchestrator import _PILOT, _user_named_window
from skyfall_brain.os_control.image_shelf import ImageShelf, folder_key, save_to_folder
from skyfall_brain.proto import WindowOperation
from skyfall_brain.providers.gemini_live import LiveToolCall, LiveToolCallEvent
from skyfall_brain.task_pilot import Observation, PilotStep, TaskPilot, commits
from test_phase7_live_orchestrator import FakeLocator, Harness, _window, make_config, wait_until
from test_task_pilot import Desk, Script, _answer, _pilot


async def _noop_observe() -> Observation:
    return Observation(image_jpeg=None, layout="", front="", text="")


async def _noop_act(tool: str, args: dict[str, Any]) -> dict[str, Any]:
    return {"ok": True}


async def _noop_tell(kind: str, text: str) -> None:
    return None


async def _never(prompt: str, image: bytes | None) -> str:
    await asyncio.Event().wait()
    return ""


def _idle_pilot(goal: str) -> TaskPilot:
    return TaskPilot(goal, think=_never, observe=_noop_observe, act=_noop_act, tell=_noop_tell)


# --------------------------------------------------------------------------- closing windows


def test_a_window_counts_as_named_by_its_app_or_a_distinctive_title_word() -> None:
    explorer = _window(1, "explorer.exe", "Downloads - File Explorer", fg=True, z=0)
    terminal = _window(2, "WindowsTerminal.exe", "PowerShell", fg=False, z=1)
    zen = _window(3, "zen.exe", "Arcane Human Concept - Google Gemini", fg=False, z=2)
    assert _user_named_window(explorer, "close File Explorer")
    assert _user_named_window(explorer, "close that folder")
    assert _user_named_window(zen, "close the browser")
    assert _user_named_window(zen, "close the Gemini tab")
    assert not _user_named_window(terminal, "Close all the windows")
    assert not _user_named_window(zen, "close all the windows")


@pytest.mark.asyncio
async def test_skyfall_never_closes_itself() -> None:
    async with Harness() as h:
        h.ipc.windows.append(_window(90, "SkyFall.exe", "SkyFall", fg=False, z=2))
        res = await h.call_and_wait("c1", "manage_app", operation="close", name="SkyFall")
        assert res["ok"] is False and "SkyFall itself" in res["reason"]
        assert not any(op == WindowOperation.CLOSE for op, *_ in h.ipc.window_ops)


@pytest.mark.asyncio
async def test_a_task_closes_only_windows_it_opened_or_the_user_named() -> None:
    async with Harness() as h:
        h.ipc.windows.append(_window(91, "WindowsTerminal.exe", "PowerShell", fg=False, z=2))
        await h.orch._refresh_windows()
        h.orch._pilot = _idle_pilot("Move the picture from Downloads to the Desktop")
        h.orch._pilot.steer("User said: Close all the windows.")
        h.orch._pilot_start_hwnds = frozenset({42, 77, 91})
        _PILOT.set(True)
        try:
            refused = await h.orch._pilot_act("manage_app", {"operation": "close", "name": "WindowsTerminal"})
            assert refused["ok"] is False and "Not closed" in refused["reason"]
            assert not any(op == WindowOperation.CLOSE for op, *_ in h.ipc.window_ops)
            # A window the task opened itself may be closed.
            h.orch._pilot_start_hwnds = frozenset({77, 91})
            await h.orch._pilot_act("manage_app", {"operation": "close", "name": "Explorer"})
            assert any(op == WindowOperation.CLOSE and hwnd == 42 for op, hwnd, _ in h.ipc.window_ops)
            # So may one the user named.
            h.orch._pilot.steer("User said: and close the browser")
            await h.orch._pilot_act("manage_app", {"operation": "close", "name": "zen"})
            assert any(op == WindowOperation.CLOSE and hwnd == 77 for op, hwnd, _ in h.ipc.window_ops)
        finally:
            _PILOT.set(False)
            h.orch._pilot = None


# --------------------------------------------------------------------------- task agent


@pytest.mark.asyncio
async def test_a_new_goal_while_a_task_runs_updates_it_instead_of_starting_over() -> None:
    async with Harness() as h:
        h.orch._reasoner = Script([])  # type: ignore[assignment]

        class Slow(Script):
            async def __call__(self, prompt: str, image: bytes | None) -> str:
                self.prompts.append(prompt)
                await asyncio.Event().wait()
                return ""

        h.orch._reasoner = Slow([])  # type: ignore[assignment]
        await h.call_and_wait("t1", "do_task", goal="Email kadam.sakshi@gmail.com asking how she is")
        first = h.orch._pilot
        res = await h.call_and_wait(
            "t2", "do_task", goal="Email kadam.sakshi21507@gmail.com asking how she is"
        )
        assert res["ok"] is True and res["passed_to_task"] is True
        assert h.orch._pilot is first and h.orch._pilot_running()
        assert first is not None and "21507" in first.goal and any("21507" in n for n in first.notes)
        await h.call_and_wait("t3", "do_task", cancel=True)
        await wait_until(lambda: not h.orch._pilot_running())


@pytest.mark.asyncio
async def test_after_opening_an_app_the_round_ends_before_steps_aimed_at_the_old_screen() -> None:
    desk = Desk()
    opened = ("manage_app", {"operation": "open", "destination": "app", "name": "explorer.exe"})
    typed = ("type_text", {"text": "Downloads", "target": "address bar", "box_2d": [10, 10, 40, 400]})
    script = Script([_answer("continue", "Opening File Explorer", opened, typed), _answer("done", "ok")])
    await _pilot(script, desk).run()
    assert desk.acts == [opened]
    assert "stopped the round" in script.prompts[1]


@pytest.mark.asyncio
async def test_send_waits_for_a_fresh_look_at_the_edited_fields() -> None:
    desk = Desk()
    fix = ("type_text", {"text": "kadam.sakshi21507@gmail.com", "target": "To"})
    send = ("click", {"target": "Send"})
    script = Script(
        [
            _answer("continue", "Fixing the address", fix, send),
            _answer("continue", "Sending", send),
            _answer("done", "ok"),
        ]
    )
    await _pilot(script, desk).run()
    assert desk.acts == [fix, send]
    assert "held 'click 'Send''" in script.prompts[1]
    assert commits(PilotStep("click", {"target": "Send"}))
    assert not commits(PilotStep("click", {"target": "To"}))


def test_progress_must_describe_the_step_not_claim_the_result() -> None:
    from skyfall_brain.task_pilot import RULES

    assert "present tense" in RULES and "say only what they show" in RULES


# --------------------------------------------------------------------------- voice side


@pytest.mark.asyncio
async def test_speaking_during_a_send_countdown_holds_it_for_a_yes() -> None:
    async with Harness(config=make_config(countdown_s=1.0)) as h:
        event = asyncio.Event()
        h.orch._approval_event = event
        h.orch._approval_granted = False
        task = asyncio.create_task(h.orch._run_countdown(event, "Sending"))
        await asyncio.sleep(0.4)
        h.orch._onset_at = time.monotonic()
        await asyncio.sleep(1.0)
        assert not task.done()  # the countdown would have ended by now; it is held instead
        h.orch._resolve_confirmation(True)
        assert await asyncio.wait_for(task, 1.0) is True


@pytest.mark.asyncio
async def test_a_step_sent_alongside_a_failed_one_is_not_run() -> None:
    locator = FakeLocator({"compose": (500.0, 500.0)})
    async with Harness(locator=locator) as h:
        await h.live.incoming.put(
            LiveToolCallEvent(calls=(LiveToolCall(call_id="a1", name="click", args={"target": "Nowhere"}),))
        )
        await h.live.incoming.put(
            LiveToolCallEvent(calls=(LiveToolCall(call_id="a2", name="click", args={"target": "Compose"}),))
        )
        await wait_until(lambda: h.live.has_response("a2"))
        assert h.live.response("a1")["ok"] is False
        second = h.live.response("a2")
        assert second["ok"] is False and "Not run" in second["reason"]
        assert h.clicks() == []


@pytest.mark.asyncio
async def test_a_click_result_says_its_effect_is_not_confirmed() -> None:
    locator = FakeLocator({"compose": (500.0, 500.0)})
    async with Harness(locator=locator) as h:
        res = await h.call_and_wait("c1", "click", target="Compose")
        assert res["ok"] is True
        assert res.get("verified") or str(res.get("effect", "")).startswith("unconfirmed")


def test_the_spoken_thing_to_circle_is_cleaned_up() -> None:
    assert point_subject("me where my YouTube icon is?") == "my YouTube icon"
    assert point_subject("the Send button") == "the Send button"
    call = match("circle me where my YouTube icon is?", now=0.0)
    assert call is not None and call.args["target"] == "my YouTube icon"


# --------------------------------------------------------------------------- saving pictures


def test_a_picture_is_saved_under_a_free_clean_name(tmp_path: Path) -> None:
    src = tmp_path / "shelf.png"
    Image.new("RGB", (20, 20), "red").save(src)
    out = tmp_path / "Desktop"
    first = save_to_folder(src, out, "Arcane: human?.png")
    second = save_to_folder(src, out, "Arcane: human?")
    assert first.name == "Arcane human.png" and second.name == "Arcane human (2).png"
    assert folder_key("my desktop") == "desktop" and folder_key("Pictures folder") == "pictures"
    assert folder_key("somewhere") is None


@pytest.mark.asyncio
async def test_the_task_agent_saves_a_picture_to_the_desktop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    desktop = tmp_path / "Desktop"
    monkeypatch.setattr(orch_mod, "known_folder", lambda key: desktop)
    async with Harness() as h:
        h.orch._image_shelf = ImageShelf(tmp_path / "shelf")
        h.orch._image_shelf.add_image(Image.new("RGB", (40, 30), "blue"), "download")
        _PILOT.set(True)
        try:
            res = await h.orch._pilot_act(
                "image", {"operation": "put", "to": "folder", "folder": "desktop", "name": "arcane human"}
            )
        finally:
            _PILOT.set(False)
        assert res["ok"] is True and Path(res["saved_path"]).parent == desktop
        assert (desktop / "arcane human.png").is_file()


# --------------------------------------------------------------------------- 19:33 run


@pytest.mark.asyncio
async def test_keys_after_a_click_on_a_desktop_icon_reach_the_desktop() -> None:
    from skyfall_brain.proto import KeyChordAction

    async with Harness() as h:
        no_front = [_window(5, "zen.exe", "Zen", fg=False, z=0)]
        delete = KeyChordAction(keys=["DELETE"])
        blocked = await h.orch._policy_gate(delete, hint="", windows=no_front)
        assert blocked is not None and blocked["reason"] == "Cannot verify keyboard destination"
        h.orch._desktop_icon_at = time.monotonic()
        allowed = await h.orch._policy_gate(delete, hint="", windows=no_front)
        assert allowed is None or allowed.get("reason") != "Cannot verify keyboard destination"
        h.orch._desktop_icon_at = time.monotonic() - orch_mod.DESKTOP_KEYS_S - 1
        stale = await h.orch._policy_gate(delete, hint="", windows=no_front)
        assert stale is not None and stale["reason"] == "Cannot verify keyboard destination"


def test_windows_can_be_placed_in_corners_not_only_halves() -> None:
    from skyfall_brain.providers import gemini_live
    from skyfall_brain.task_pilot import TOOLS_HELP

    assert orch_mod.SIDES["top_left"] == "top-left quarter"
    assert set(orch_mod.SIDES) >= {"left", "right", "top_right", "bottom_left", "bottom_right"}
    for side in orch_mod.SIDES:
        assert WindowOperation("snap_" + side)
    source = Path(gemini_live.__file__).read_text(encoding="utf-8")
    assert '"bottom_right"]' in source
    assert "top_left" in TOOLS_HELP and "new_window" in TOOLS_HELP
