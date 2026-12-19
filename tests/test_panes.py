"""Opening things on the left or right half in one step, and confirming pages quickly."""

from __future__ import annotations

from typing import Any

import pytest
from tests.test_phase7_live_orchestrator import Harness

from skyfall_brain.orchestrator import TargetError, _brief_args, page_confirmed, window_shows_site
from skyfall_brain.proto import RectPx, UiaNode, WindowInfo, WindowOperation
from skyfall_brain.task_control import WindowRegistry


def _node(name: str, kind: str, *, selected: bool | None = None) -> UiaNode:
    return UiaNode(
        id=1,
        name=name,
        automation_id="",
        control_type=kind,
        bounds=RectPx(x=0, y=0, width=10, height=10),
        is_enabled=True,
        has_keyboard_focus=False,
        is_selected=selected,
        window_hwnd=1,
    )


def _win(hwnd: int, title: str, *, z: int = 0) -> WindowInfo:
    return WindowInfo(
        hwnd=hwnd,
        process_id=hwnd * 10,
        process_name="zen.exe",
        title=title,
        class_name="MozillaWindowClass",
        bounds=RectPx(x=0, y=0, width=960, height=1140),
        is_foreground=z == 0,
        is_minimized=False,
        is_maximized=False,
        z_order=z,
    )


def test_a_page_is_confirmed_by_itself_when_the_tab_strip_is_hidden() -> None:
    page = _node("Inbox (3) - me@example.com - Gmail", "Document")
    assert page_confirmed("gmail", [], [page])
    assert not page_confirmed("youtube", [], [page])
    # With a visible tab strip the selected tab must agree too.
    other_tab = _node("YouTube", "TabItem", selected=True)
    assert not page_confirmed("gmail", [other_tab], [page])
    assert page_confirmed("gmail", [_node("Gmail", "TabItem", selected=True)], [page])


def test_window_ids_survive_a_moment_off_the_list() -> None:
    clock = [0.0]
    reg = WindowRegistry(clock=lambda: clock[0])
    gmail, tube = _win(1, "Gmail"), _win(2, "YouTube", z=1)
    reg.observe([gmail, tube])
    ref = reg.reference(tube)
    clock[0] = 1.0
    reg.observe([gmail])  # hidden while it moves or loads
    with pytest.raises(TargetError, match=r"not on screen right now.*Current windows: win-1"):
        reg.resolve(ref)
    clock[0] = 2.0
    reg.observe([gmail, tube.model_copy(update={"title": "Home - YouTube"})])
    assert reg.resolve(ref) == tube.model_copy(update={"title": "Home - YouTube"})


def test_a_closed_window_id_names_the_current_windows() -> None:
    clock = [0.0]
    reg = WindowRegistry(clock=lambda: clock[0])
    reg.observe([_win(1, "Gmail"), _win(2, "YouTube", z=1)])
    clock[0] = 60.0
    reg.observe([_win(1, "Gmail")])
    clock[0] = 120.0
    reg.observe([_win(1, "Gmail")])
    with pytest.raises(TargetError, match=r"win-2 is closed\. Current windows: win-1 = zen\.exe 'Gmail'"):
        reg.resolve("win-2")


@pytest.mark.asyncio
async def test_the_live_model_can_open_a_site_on_a_side_in_one_step(monkeypatch: pytest.MonkeyPatch) -> None:
    async with Harness() as h:
        seen: list[tuple[str, str | None, str | None]] = []

        async def open_site(site: str, scope: str | None, side: str | None) -> dict[str, Any]:
            seen.append((site, scope, side))
            return {"ok": True, "verified": True}

        monkeypatch.setattr(h.orch, "_open_site", open_site)
        await h.call_and_wait("g", "manage_app", operation="open", name="gmail", side="Left")
        await h.call_and_wait("y", "manage_app", operation="open", name="youtube", side="up")
        assert seen == [("gmail", None, "left"), ("youtube", None, None)]


@pytest.mark.asyncio
async def test_an_app_opened_on_a_side_is_snapped_there(monkeypatch: pytest.MonkeyPatch) -> None:
    async with Harness() as h:
        await h.orch._refresh_windows()
        target = h.ipc.windows[1]
        ref = h.orch.control.windows.reference(target)
        effects: list[tuple[WindowOperation, int]] = []

        async def open_app(name: str, *, new_window: bool = False) -> dict[str, Any]:
            return {"ok": True, "verified": True, "window_id": ref}

        async def effect(op: WindowOperation, win: WindowInfo) -> dict[str, Any]:
            effects.append((op, win.hwnd))
            return {"ok": True, "verified": True}

        monkeypatch.setattr(h.orch, "_open_app", open_app)
        monkeypatch.setattr(h.orch, "_window_effect", effect)
        res = await h.call_and_wait("n", "manage_app", operation="open", name="notepad", side="right")
        assert res["placed"] == "right half"
        assert effects == [(WindowOperation.SNAP_RIGHT, target.hwnd)]


def test_the_run_log_shows_targets_but_not_typed_text() -> None:
    brief = _brief_args({"operation": "open", "name": "gmail", "side": "left", "text": "secret words"})
    assert "side=left" in brief and "name=gmail" in brief
    assert "secret" not in brief and "text=12 chars" in brief


@pytest.mark.asyncio
async def test_opening_on_a_side_starts_a_new_window_and_never_types_into_another(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import skyfall_brain.orchestrator as orch_mod

    h = Harness()
    right = _win(77, "YouTube - Zen Browser").model_copy(
        update={"bounds": RectPx(x=960, y=0, width=960, height=1140)}
    )
    h.ipc.windows = [right]
    launched: list[list[str]] = []

    def launch(cmd: list[str]) -> None:
        launched.append(cmd)
        # The browser shows its new window a moment later, already on the page.
        h.ipc.windows = [
            right.model_copy(update={"is_foreground": False, "z_order": 1}),
            _win(88, "Inbox (2) - Gmail - Zen Browser"),
        ]

    monkeypatch.setattr(orch_mod, "process_image_path", lambda pid: "D:/Zen Browser/zen.exe")
    monkeypatch.setattr(orch_mod, "launch_detached", launch)
    out = await h.orch._open_on_side("https://mail.google.com", "left", "gmail")
    assert out is not None and out["ok"] and out.get("verified")
    assert launched == [["D:/Zen Browser/zen.exe", "-new-window", "https://mail.google.com"]]
    ops = [(op, hwnd) for op, hwnd, _ in h.ipc.window_ops]
    assert (WindowOperation.SNAP_LEFT, 88) in ops
    assert all(hwnd != 77 for op, hwnd in ops if op != WindowOperation.FOCUS)  # YouTube untouched
    assert not h.ipc.executed_actions  # nothing typed or clicked


@pytest.mark.asyncio
async def test_a_page_already_on_that_side_is_reused(monkeypatch: pytest.MonkeyPatch) -> None:
    import skyfall_brain.orchestrator as orch_mod

    h = Harness()
    h.ipc.windows = [_win(88, "Inbox - Gmail - Zen Browser")]
    monkeypatch.setattr(orch_mod, "window_placement", lambda w: "left half")
    monkeypatch.setattr(orch_mod, "launch_detached", lambda cmd: pytest.fail("no new window"))
    out = await h.orch._open_on_side("https://mail.google.com", "left", "gmail")
    assert out is not None and out["verified"] and "already open" in out["message"]


@pytest.mark.asyncio
async def test_a_background_result_reaches_the_live_conversation_at_once() -> None:
    h = Harness()
    notes: list[str] = []

    class _Live:
        async def send_context_note(self, text: str) -> None:
            notes.append(text)

    h.orch._open_live = _Live()  # type: ignore[assignment]
    h.orch._background_report = {"goal": "house", "state": "done", "detail": "6 steps"}
    await h.orch._tell_live_background("build a house", True, "6 steps in Blender")
    assert notes == ["Background task finished: build a house. 6 steps in Blender"]
    assert h.orch._background_report is None  # not repeated in the next tool result


def test_browser_window_titles_are_matched_without_the_browser_name() -> None:
    assert window_shows_site("gmail", "Inbox (2) - me@example.com - Gmail - Zen Browser")
    assert window_shows_site("youtube", "YouTube \u2014 Mozilla Firefox")
    assert window_shows_site("youtube", "YouTube")
    assert not window_shows_site("gmail", "YouTube - Zen Browser")
