"""Window layout the model sees, and which browser window "open <site> on the <side>" uses."""

from __future__ import annotations

from typing import Any

import pytest

from skyfall_brain import orchestrator as orch_mod
from skyfall_brain.os_control.window_layout import describe_layout, placement, window_placement
from skyfall_brain.proto import InputAction, KeyChordAction, RectPx, WindowInfo
from test_phase7_live_orchestrator import Harness

WORK = RectPx(x=0, y=0, width=1920, height=1140)
# A second monitor left of the primary one (negative virtual-desktop coordinates).
LEFT_MONITOR = RectPx(x=-1600, y=0, width=1600, height=860)


def _at(x: int, y: int, w: int, h: int) -> RectPx:
    return RectPx(x=x, y=y, width=w, height=h)


def _browser(hwnd: int, title: str, bounds: RectPx, *, z: int, fg: bool = False) -> WindowInfo:
    return WindowInfo(
        hwnd=hwnd,
        process_id=4000,
        process_name="zen.exe",
        title=title,
        class_name="MozillaWindowClass",
        bounds=bounds,
        is_foreground=fg,
        is_minimized=False,
        is_maximized=False,
        z_order=z,
    )


def _work(bounds: RectPx) -> RectPx:
    return LEFT_MONITOR if bounds.x < 0 else WORK


@pytest.mark.parametrize(
    ("bounds", "expected"),
    [
        (_at(0, 0, 960, 1140), "left half"),
        (_at(960, 0, 960, 1140), "right half"),
        (_at(-7, 0, 974, 1147), "left half"),  # Windows 11 invisible resize borders
        (_at(0, 0, 1920, 1140), "full screen"),
        (_at(960, 570, 960, 570), "bottom-right quarter"),
        (_at(0, 0, 960, 570), "top-left quarter"),
        (_at(300, 200, 800, 600), "floating"),
    ],
)
def test_placement_names_where_a_window_sits(bounds: RectPx, expected: str) -> None:
    assert placement(bounds, WORK, minimized=False, maximized=False) == expected


def test_placement_prefers_minimized_and_maximized_flags() -> None:
    assert placement(_at(0, 0, 960, 1140), WORK, minimized=True, maximized=False) == "minimized"
    assert placement(_at(0, 0, 960, 1140), WORK, minimized=False, maximized=True) == "maximized"
    assert placement(_at(0, 0, 960, 1140), None, minimized=False, maximized=False) == "floating"


def test_placement_uses_the_windows_own_monitor() -> None:
    win = _browser(1, "Gmail", _at(-800, 0, 800, 860), z=0)
    assert window_placement(win, _work) == "right half"


def test_layout_lists_main_windows_front_to_back() -> None:
    back = _browser(1, "YouTube", _at(0, 0, 960, 1140), z=2)
    front = _browser(2, "Gmail", _at(960, 0, 960, 1140), z=0, fg=True)
    owned = front.model_copy(update={"hwnd": 3, "owner_hwnd": 2, "title": "Save as", "z_order": 1})
    layout = describe_layout([back, owned, front], lambda w: f"w{w.hwnd}", work_area=_work)
    assert [(row["window_id"], row["where"]) for row in layout] == [("w2", "right half"), ("w1", "left half")]
    assert layout[0]["front"] is True
    assert "front" not in layout[1]


def _fixed_placement(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(orch_mod, "window_placement", lambda w: window_placement(w, _work))


@pytest.mark.asyncio
async def test_side_reuses_the_browser_already_on_that_side(monkeypatch: pytest.MonkeyPatch) -> None:
    _fixed_placement(monkeypatch)
    async with Harness() as h:
        left = _browser(70, "YouTube - Zen Browser", _at(0, 0, 960, 1140), z=0, fg=True)
        right = _browser(71, "New Tab - Zen Browser", _at(960, 0, 960, 1140), z=1)
        h.ipc.windows = [left, right]
        wins = await h.orch._refresh_windows()
        ref = await h.orch._browser_for_side(wins, "right")
        assert ref == h.orch.control.windows.reference(right)
        assert not any(isinstance(a, KeyChordAction) for a in h.ipc.executed_actions)


@pytest.mark.asyncio
async def test_side_opens_a_new_window_instead_of_moving_the_other_pane(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fixed_placement(monkeypatch)
    async with Harness() as h:
        left = _browser(70, "YouTube - Zen Browser", _at(0, 0, 960, 1140), z=0, fg=True)
        h.ipc.windows = [left]
        original = h.ipc.execute_input

        async def execute_input(action: InputAction, **kwargs: Any) -> tuple[bool, str | None]:
            result = await original(action, **kwargs)
            if isinstance(action, KeyChordAction) and action.keys == ["CTRL", "N"]:
                fresh = _browser(72, "New Tab - Zen Browser", _at(200, 100, 1200, 800), z=0, fg=True)
                h.ipc.windows = [fresh, left.model_copy(update={"is_foreground": False, "z_order": 1})]
            return result

        h.ipc.execute_input = execute_input  # type: ignore[method-assign]
        wins = await h.orch._refresh_windows()
        ref = await h.orch._browser_for_side(wins, "right")
        new_window = next(w for w in h.ipc.windows if w.hwnd == 72)
        assert ref == h.orch.control.windows.reference(new_window)
        chords = [a.keys for a in h.ipc.executed_actions if isinstance(a, KeyChordAction)]
        assert chords == [["CTRL", "N"]]


@pytest.mark.asyncio
async def test_side_keeps_the_usual_choice_for_a_single_unsnapped_browser(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fixed_placement(monkeypatch)
    async with Harness() as h:
        h.ipc.windows = [_browser(70, "Zen Browser", _at(100, 100, 1400, 900), z=0, fg=True)]
        wins = await h.orch._refresh_windows()
        assert await h.orch._browser_for_side(wins, "left") is None
        assert not h.ipc.executed_actions
