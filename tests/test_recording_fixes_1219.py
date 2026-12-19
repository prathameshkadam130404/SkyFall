"""Fixes for the defects seen in the 2026-12-19 test recording.

Pure logic only: no real input reaches the user's desktop."""

from __future__ import annotations

import json
import time
from typing import Any

import pytest

from skyfall_brain import freefall_instant
from skyfall_brain.orchestrator import (
    _instant_reversible,
    _takes_over_from_task,
    open_popup_menu,
    single_click_goal,
)
from skyfall_brain.proto import WindowInfo
from skyfall_brain.task_control import WindowRegistry
from skyfall_brain.task_pilot import Observation, TaskPilot


def _win(
    hwnd: int,
    process: str,
    title: str,
    *,
    front: bool = False,
    z: int | None = None,
    overlay: bool = False,
    owner: int = 0,
    pid: int | None = None,
    class_name: str = "Window",
) -> WindowInfo:
    return WindowInfo.model_validate(
        {
            "hwnd": hwnd,
            "title": title,
            "process_name": f"{process}.exe",
            "process_id": pid if pid is not None else hwnd,
            "bounds": {"x": 0, "y": 0, "width": 800, "height": 600},
            "is_foreground": front,
            "is_minimized": False,
            "is_maximized": False,
            "class_name": class_name,
            "z_order": z if z is not None else (0 if front else hwnd),
            "is_overlay": overlay,
            "owner_hwnd": owner,
        }
    )


# --------------------------------------------------------------------------- one-click goals


@pytest.mark.parametrize(
    ("goal", "expected"),
    [
        ("Click Stop Recording in OBS Studio", ("Stop Recording", "OBS Studio")),
        (
            "Click on General in the Blender splash screen to open a new general file.",
            ("General", "Blender splash screen"),
        ),
        ("Click Start Recording", ("Start Recording", None)),
        ("Click the Send button", ("Send", None)),
    ],
)
def test_a_one_click_goal_is_recognised(goal: str, expected: tuple[str, str | None]) -> None:
    assert single_click_goal(goal) == expected


@pytest.mark.parametrize(
    "goal",
    [
        "Open the sidebar and find the chat",
        "Right click on the YouTube tab in Microsoft Edge and move it to a new window.",
        "Press Ctrl+S",
        "Press Enter",
        "Click Save, then close the window",
        "Double click the file",
    ],
)
def test_goals_that_are_not_one_click_go_to_the_task_agent(goal: str) -> None:
    assert single_click_goal(goal) is None


# --------------------------------------------------------------------------- window commands


def _heard(words: str) -> Any:
    return freefall_instant.match(words, now=time.monotonic())


@pytest.mark.parametrize(
    ("words", "op", "name"),
    [
        ("minimize YouTube", "minimize", "youtube"),
        ("Minimise Edge itself", "minimize", "edge"),
        ("switch to OBS", "focus", "obs"),
        ("bring up Blender", "focus", "blender"),
        ("maximize it", "maximize", "it"),
    ],
)
def test_named_window_commands_run_on_device(words: str, op: str, name: str) -> None:
    call = _heard(words)
    assert call is not None and call.name == "manage_app"
    assert call.args == {"operation": op, "name": name}
    assert _instant_reversible(call)


@pytest.mark.parametrize("words", ["switch to the tab Inbox", "focus on the search box and type hi"])
def test_tab_and_compound_phrases_are_not_window_commands(words: str) -> None:
    call = _heard(words)
    assert call is None or call.args.get("operation") != "focus"


def test_close_is_not_run_from_the_on_device_recognizer() -> None:
    assert _heard("close Chrome") is None or not _instant_reversible(_heard("close Chrome"))


def test_a_spoken_app_name_matches_its_window_by_first_word() -> None:
    registry = WindowRegistry()
    registry.observe([_win(10, "obs64", "OBS 33.0.3 - Profile: Untitled - Scenes: Untitled", front=True)])
    found = registry.resolve("OBS Studio")
    assert found is not None and found.hwnd == 10


@pytest.mark.parametrize(
    ("name", "op", "takes_over"),
    [
        ("manage_app", "minimize", True),
        ("manage_app", "snap_left", True),
        ("manage_app", "list", False),
        ("manage_app", "close_tab", False),
        ("click", "", False),
    ],
)
def test_whole_window_commands_take_over_from_a_running_task(name: str, op: str, takes_over: bool) -> None:
    assert _takes_over_from_task(name, {"operation": op}) is takes_over


# --------------------------------------------------------------------------- menus before drags


def test_an_open_popup_menu_of_the_front_app_is_found() -> None:
    edge = _win(1, "msedge", "YouTube - Edge", front=True, z=2, pid=7)
    menu = _win(2, "msedge", "[Overlay: Chrome_WidgetWin_2]", z=1, overlay=True, pid=7, owner=1)
    assert open_popup_menu([menu, edge]) == menu


def test_a_win32_menu_is_found_even_when_it_has_focus() -> None:
    menu = _win(3, "explorer", "[Popup Menu]", front=True, overlay=True, class_name="#32768")
    assert open_popup_menu([menu]) == menu


def test_no_menu_and_dialogs_do_not_count() -> None:
    edge = _win(1, "msedge", "YouTube - Edge", front=True, z=2, pid=7)
    dialog = _win(4, "msedge", "[Modal Dialog]", z=1, overlay=True, pid=7, class_name="#32770")
    other = _win(5, "notepad", "[Overlay: x]", z=0, overlay=True)
    assert open_popup_menu([edge]) is None
    assert open_popup_menu([dialog, other, edge]) is None


# --------------------------------------------------------------------------- repeated failures


class _Script:
    def __init__(self, answers: list[str]) -> None:
        self.answers = list(answers)
        self.prompts: list[str] = []
        self.available = True
        self.last_model = "scripted"

    async def __call__(self, prompt: str, image: bytes | None) -> str:
        if prompt.startswith("You check another agent's work"):
            return json.dumps({"complete": True, "missing": ""})
        self.prompts.append(prompt)
        if not self.answers:
            return json.dumps({"thought": "", "status": "done", "say": "ok", "actions": []})
        return self.answers.pop(0)


def _click(target: str) -> str:
    return json.dumps(
        {
            "thought": "",
            "status": "continue",
            "say": "",
            "actions": [{"tool": "click", "args": {"target": target}}],
        }
    )


@pytest.mark.asyncio
async def test_a_step_that_failed_twice_is_not_run_a_third_time() -> None:
    acts: list[str] = []

    async def act(tool: str, args: dict[str, Any]) -> dict[str, Any]:
        acts.append(str(args.get("target")))
        return {"ok": False, "reason": "Cannot verify the control under the pointer."}

    async def observe() -> Observation:
        return Observation(image_jpeg=b"jpg", layout="win-1", front="win-1", text="")

    async def tell(kind: str, text: str) -> None:
        return None

    script = _Script([_click("Move tab to")] * 4)
    pilot = TaskPilot("Move the tab", think=script, observe=observe, act=act, tell=tell, settle_s=0.0)
    await pilot.run()
    assert acts == ["Move tab to", "Move tab to"]
    assert any("is not tried again" in p for p in script.prompts)
