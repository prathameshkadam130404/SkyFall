"""Learned routines, the app guidebook, opening another window of a running app, and speech
language hints. Fake desktop only: nothing reaches the user's PC or the real learned store."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

import skyfall_brain.orchestrator as orch_mod
from skyfall_brain.learned import (
    MAX_FAILURES,
    AppGuidebook,
    RoutineBook,
    RoutineStep,
    clean_args,
    goal_key,
    parse_lines,
)
from skyfall_brain.orchestrator import _PILOT
from skyfall_brain.os_control.user_languages import merge_languages
from skyfall_brain.task_pilot import TaskPilot, build_prompt
from test_phase7_live_orchestrator import Harness, _window
from test_run_fixes_1218 import _idle_pilot

# --------------------------------------------------------------------------- routines


def test_the_same_goal_said_differently_politely_finds_the_routine(tmp_path: Path) -> None:
    assert goal_key("Please open my YouTube for me!") == goal_key("open my youtube")
    book = RoutineBook(tmp_path / "r.json")
    steps = [RoutineStep("manage_app", {"operation": "open", "name": "zen", "new_window": True})]
    assert book.record("Open my YouTube", "YouTube is open", steps) is not None
    again = RoutineBook(tmp_path / "r.json")
    found = again.find("please open my youtube")
    assert found is not None and found.steps[0].args["new_window"] is True
    for _ in range(MAX_FAILURES):
        again.replayed(found, ok=False)
    assert again.find("open my youtube") is None


def test_replayed_arguments_drop_screen_specific_internals() -> None:
    args = {"target": "Send", "box_2d": [1, 2, 3, 4], "ref": 7, "_point": object(), "count": 2}
    assert clean_args(args) == {"target": "Send", "count": 2}


@pytest.mark.asyncio
async def test_a_routine_replays_by_control_identity_and_hands_over_when_a_step_misses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with Harness() as h:
        await h.orch._refresh_windows()
        book = h.orch._routines
        routine = book.record(
            "refresh the folder",
            "Refreshed",
            [
                RoutineStep(
                    "click",
                    {"target": "Refresh"},
                    {"role": "Button", "label": "Refresh", "automation_id": "auto1"},
                )
            ],
        )
        assert routine is not None
        acted: list[dict[str, Any]] = []

        async def act(tool: str, args: dict[str, Any]) -> dict[str, Any]:
            acted.append(args)
            return {"ok": True, "changed": True}

        pilot = _idle_pilot("refresh the folder")
        h.orch._pilot = pilot
        _PILOT.set(True)
        try:
            monkeypatch.setattr(h.orch, "_pilot_act", act)
            assert await h.orch._replay(routine, pilot) is True
            assert acted and isinstance(acted[0]["ref"], int)

            async def miss(tool: str, args: dict[str, Any]) -> dict[str, Any]:
                return {"ok": True, "changed": False, "effect": "nothing visible changed within 0.7 s"}

            monkeypatch.setattr(h.orch, "_pilot_act", miss)
            assert await h.orch._replay(routine, pilot) is False
            assert any("learned routine for this goal stopped at step 1" in line for line in pilot.history)
        finally:
            _PILOT.set(False)
            h.orch._pilot = None


# --------------------------------------------------------------------------- app guidebook


def test_the_guidebook_gives_the_app_in_front_what_was_learned(tmp_path: Path) -> None:
    book = AppGuidebook(tmp_path / "apps.json")
    book.add_guide(
        "blender.exe", "set render engine to Cycles", "Properties > Render > Render Engine: Cycles"
    )
    book.add_lessons(
        "Blender.exe", ["Use the Properties editor, not the top menu, for render settings", "none"]
    )
    fresh = AppGuidebook(tmp_path / "apps.json")
    notes = fresh.notes_for("blender.exe", "Set the render engine to Cycles")
    assert "Render Engine: Cycles" in notes and "Properties editor" in notes
    assert fresh.notes_for("zen.exe", "anything") == ""
    assert parse_lines("- one\n2) two\nnone", limit=5) == ["one", "two"]


def test_known_app_notes_reach_the_task_agent_prompt() -> None:
    from skyfall_brain.task_pilot import Observation

    obs = Observation(image_jpeg=None, layout="", front="", text="")
    prompt = build_prompt(
        goal="g",
        notes=[],
        history=[],
        observation=obs,
        round_no=1,
        max_rounds=3,
        elapsed_s=0,
        knowledge="Use F12 to render",
    )
    assert "KNOWN ABOUT THIS APP" in prompt and "Use F12 to render" in prompt
    assert "KNOWN ABOUT THIS APP" not in build_prompt(
        goal="g", notes=[], history=[], observation=obs, round_no=1, max_rounds=3, elapsed_s=0
    )
    assert TaskPilot  # the agent passes `knowledge` each round (see test_executor_redesign)


# --------------------------------------------------------------------------- windows


@pytest.mark.asyncio
async def test_opening_a_running_app_says_no_new_window_and_new_window_adds_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with Harness() as h:
        launched: list[list[str]] = []

        def launch(cmd: list[str]) -> None:
            launched.append(cmd)
            h.ipc.windows.append(_window(78, "zen.exe", "New Tab - Zen Browser", fg=False, z=2))

        monkeypatch.setattr(orch_mod, "launch_detached", launch)
        monkeypatch.setattr(orch_mod, "process_image_path", lambda pid: "C:/Apps/Zen/zen.exe")

        same = await h.call_and_wait("o1", "manage_app", operation="open", name="zen")
        assert same["ok"] is True and same["new_window"] is False
        assert "no new window was opened" in same["message"] and same["app_windows"] == 1

        more = await h.call_and_wait("o2", "manage_app", operation="open", name="zen", new_window=True)
        assert more["ok"] is True and more["new_window"] is True and more["app_windows"] == 2
        assert launched == [["C:/Apps/Zen/zen.exe", "-new-window"]]


# --------------------------------------------------------------------------- speech languages


def test_speech_language_hints_are_unique_and_few() -> None:
    assert merge_languages(["en-US", "en-IN"], ["en-us", "mr-IN", "ja-JP", "hi-IN"]) == [
        "en-US",
        "en-IN",
        "mr-IN",
        "ja-JP",
    ]
