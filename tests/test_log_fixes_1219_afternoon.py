"""Fixes for problems in the 2026-12-19 09:40, 11:12 and 12:10 session logs.

Pure logic only: no real input reaches the user's desktop."""

from __future__ import annotations

import time

import pytest

from skyfall_brain import freefall_instant
from skyfall_brain.orchestrator import single_click_goal
from skyfall_brain.os_control.grounding_lanes import BoxHint, positional_spot
from skyfall_brain.os_control.spoken import confirmation_reply
from skyfall_brain.proto import RectPx, UiaNode
from skyfall_brain.safety import effects

SCREEN = RectPx(x=0, y=0, width=1000, height=1000)


@pytest.mark.parametrize(
    ("words", "answer"),
    [
        ("Yes, start creating it.", True),
        ("Yes, delete it.", True),
        ("Yes.", True),
        ("yes but the other one", None),
        ("Yes, wait", None),
        ("Yes, instead make it blue", None),
        ("No, not that", False),
    ],
)
def test_a_yes_that_repeats_the_request_approves(words: str, answer: bool | None) -> None:
    assert confirmation_reply(words) is answer


@pytest.mark.parametrize(
    ("words", "args"),
    [
        ("minimize the windows", {"operation": "show_desktop"}),
        ("minimize everything", {"operation": "show_desktop"}),
        ("minimize the window", {"operation": "minimize", "name": "current window"}),
        ("minimize YouTube", {"operation": "minimize", "name": "youtube"}),
    ],
)
def test_generic_window_words_are_not_app_names(words: str, args: dict[str, str]) -> None:
    call = freefall_instant.match(words, now=time.monotonic())
    assert call is not None and call.args == args


def test_switch_to_windows_is_left_to_the_cloud_model() -> None:
    assert freefall_instant.match("switch to windows", now=time.monotonic()) is None


@pytest.mark.parametrize(
    ("goal", "expected"),
    [
        (
            "Start recording in OBS Studio by clicking the Start Recording button.",
            ("Start Recording", "OBS Studio"),
        ),
        ("Restart the video by clicking the replay button", ("replay", None)),
    ],
)
def test_by_clicking_goals_are_one_click(goal: str, expected: tuple[str, str | None]) -> None:
    assert single_click_goal(goal) == expected


def test_by_clicking_after_other_work_is_not_one_click() -> None:
    assert single_click_goal("Open the file and save it by clicking Save") is None


def _box(xmin: float, xmax: float, ymin: float = 660.0, ymax: float = 672.0) -> BoxHint:
    hint = BoxHint.parse([ymin, xmin, ymax, xmax])
    assert hint is not None
    return hint


def test_a_narrow_box_on_a_seek_bar_is_the_spot_to_click() -> None:
    bar = RectPx(x=100, y=660, width=800, height=12)
    assert positional_spot("Slider", bar, _box(300, 310), SCREEN)


def test_buttons_and_wide_boxes_keep_the_control_middle() -> None:
    bar = RectPx(x=100, y=660, width=800, height=12)
    assert not positional_spot("Button", bar, _box(300, 310), SCREEN)
    assert not positional_spot("Slider", bar, _box(100, 900, 600, 700), SCREEN)
    assert not positional_spot("Slider", bar, _box(950, 960), SCREEN)


def _field(name: str, role: str = "Edit") -> UiaNode:
    return UiaNode(
        id=1,
        name=name,
        automation_id="",
        control_type=role,
        bounds=RectPx(x=0, y=0, width=300, height=30),
        is_enabled=True,
    )


@pytest.mark.parametrize("name", ["Search with Google or enter address", "Address and search bar", "Search"])
def test_search_and_address_fields_are_recognised(name: str) -> None:
    assert effects.search_field(_field(name))


@pytest.mark.parametrize("node", [_field("Type a message"), _field("Search", role="Button"), None])
def test_message_boxes_are_not_search_fields(node: UiaNode | None) -> None:
    assert not effects.search_field(node)
