"""Freefall command replays with a synthetic Windows desktop and no model or physical input."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
import sounddevice as sd

from skyfall_brain.audio.duplex import AudioConfig, DuplexAudioEngine
from skyfall_brain.freefall_instant import ScrollMemory, match
from skyfall_brain.os_control.browser import check_search_name
from skyfall_brain.proto import (
    DismissNoteCmd,
    KeyChordAction,
    PanelTextSubmittedEvent,
    ScrollAction,
    ShowNoteCmd,
    TypeTextAction,
)
from skyfall_brain.task_control import TargetError
from test_phase7_echo_gate import FakeStream
from test_phase7_live_orchestrator import Harness, _window, make_config, wait_until
from test_phase8_controller import simulate_browser


@pytest.mark.parametrize(
    "text",
    [
        "open my downloads",
        "open Zen and click refresh",
        "press CTRL+W",
        "click here",
        "scroll down 31",
        "search YouTube for music then play it",
        "scroll up\nzoom in",
    ],
)
def test_no_prefix_or_raw_input(text: str) -> None:
    assert match(text, now=1) is None


def test_upstream_scroll_rules() -> None:
    for text, n in (("please scroll down", 3), ("scroll up by 7 steps", 7), ("scroll down a lot", 8)):
        call = match(text, now=1)
        assert call and call.args["amount"] == n
    prev = ScrollMemory(1, "win-2", -4)
    assert match("again", now=16.01, previous=prev) is None
    more = match("a little more", now=16, previous=prev)
    assert more and more.args["amount"] == 2 and more.args["direction"] == "up"
    assert more.args["window_query"] == "win-2"
    page = match("scroll down half a page", now=1)
    assert page and page.args["_pages"] == 0.5


async def submit(h: Harness, text: str) -> None:
    count = len(h.orch.control.trace)
    await h.ipc.interrupts.put(PanelTextSubmittedEvent(text=text))
    await wait_until(lambda: len(h.orch.control.trace) > count)


async def test_instant_takes_one_path_and_ignores_late_cloud_call() -> None:
    async with Harness() as h:
        await submit(h, "zoom out")
        assert h.ipc.executed_actions == [KeyChordAction(keys=["CTRL", "-"])]
        assert not h.live.user_texts
        rejected = await h.call_and_wait("old", "press_keys", keys=["A"])
        assert rejected["cancelled"] and len(h.ipc.executed_actions) == 1
        await h.ipc.interrupts.put(PanelTextSubmittedEvent(text="explain this page"))
        await wait_until(lambda: bool(h.live.user_texts))
        assert h.live.user_texts == ["explain this page"]


async def test_offline_no_uplinks_or_model_and_fallback_help() -> None:
    h = Harness(start_armed=False)
    h.orch._live_factory = None
    h.orch._config.voice.typed_only = True
    async with h:
        await submit(h, "list windows")
        assert "Explorer" in h.orch._bubble_assistant_text
        await h.ipc.interrupts.put(PanelTextSubmittedEvent(text="write a report"))
        await wait_until(lambda: "Use Live" in h.orch._bubble_assistant_text)
        assert not h.audio.capture_enabled and not h.live.user_texts
        assert not h.ipc.frame_requests and not h.ipc.executed_actions


async def test_guidance_blocks_instant_input() -> None:
    cfg = make_config()
    cfg.safety.guidance_only = True
    async with Harness(config=cfg) as h:
        await submit(h, "open Zen")
        assert h.orch.control.trace[-1].outcome == "blocked"
        assert not h.ipc.window_ops and not h.ipc.executed_actions


async def test_repeat_cannot_refocus_or_scroll_another_window(monkeypatch: pytest.MonkeyPatch) -> None:
    async def owner(*args: Any, **kwargs: Any) -> tuple[None, int]:
        return None, 42

    async with Harness() as h:
        monkeypatch.setattr(h.ipc, "element_at_point", owner)
        await submit(h, "scroll down 4")
        await submit(h, "a little more")
        assert [a.delta_y for a in h.ipc.executed_actions if isinstance(a, ScrollAction)] == [-480, -240]
        h.ipc.focus(77)
        await submit(h, "again")
        assert len(h.ipc.executed_actions) == 2 and not h.ipc.window_ops
        assert h.orch.control.trace[-1].outcome == "blocked"


async def test_compound_search_small_owned_window_stays_untouched(monkeypatch: pytest.MonkeyPatch) -> None:
    async with Harness() as h:
        simulate_browser(h, monkeypatch)
        h.ipc.windows.append(
            _window(55, "zen.exe", "Zen", fg=False, z=0).model_copy(update={"owner_hwnd": 77})
        )
        await submit(h, "Open Zen Browser and open my YouTube and search for Varun Mayya")
        assert not h.live.user_texts
        assert h.orch.control.trace[-1].outcome == "verified"
        assert all(handle == 77 for _, handle, _ in h.ipc.window_ops)
        assert [a.text for a in h.ipc.executed_actions if isinstance(a, TypeTextAction)] == [
            "https://www.youtube.com/results?search_query=Varun+Mayya"
        ]


def test_names_require_disambiguation() -> None:
    names = ["Varun Mayya", "Varun Dhawan"]
    check_search_name("search Varun Mayya", "Varun Mayya live", names)
    check_search_name("nature clips", "nature", names)
    for heard in ["Varun Maya", "Varun Dhawan"]:
        with pytest.raises(TargetError):
            check_search_name(heard, "Varun Mayya", names)


async def test_annotation_ids_and_independent_resizing() -> None:
    async with Harness() as h:
        for i in [1, 2]:
            result = await h.call_and_wait(
                str(i), "point_at", target="Refresh", kind="note", label=f"Help {i}"
            )
            assert result["note_id"] == f"note-{i}"
        await submit(h, "enlarge note-1")
        labels = h.orch._notes.labels(h.orch._virtual_screen())
        assert [label.font_scale for label in labels] == [1.5, 1.0]
        await submit(h, "dismiss note-1")
        assert [label.text for label in h.orch._notes.labels(h.orch._virtual_screen())] == ["Help 2"]
        assert not h.ipc.executed_actions


async def test_typed_only_opens_no_input_stream(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(**kwargs: Any) -> None:
        pytest.fail("Typed mode opened a microphone")

    monkeypatch.setattr(sd, "RawInputStream", forbidden)
    monkeypatch.setattr(sd, "RawOutputStream", lambda **kwargs: FakeStream(0.01, **kwargs))
    engine = DuplexAudioEngine(config=AudioConfig(input_enabled=False))
    await engine.start()
    await engine.stop()


async def test_late_cloud_call_while_bubbles_blocked(monkeypatch: pytest.MonkeyPatch) -> None:
    async with Harness() as h:
        started = asyncio.Event()
        release = asyncio.Event()

        async def delay(*, ttl_ms: int = 10000) -> None:
            started.set()
            await release.wait()

        monkeypatch.setattr(h.orch, "_push_speech_bubbles", delay)
        await h.ipc.interrupts.put(PanelTextSubmittedEvent(text="list windows"))
        await asyncio.wait_for(started.wait(), 1)
        try:
            stale = await h.call_and_wait("stale", "press_keys", keys=["A"])
            assert stale["cancelled"] and not h.ipc.executed_actions
        finally:
            release.set()
        await wait_until(lambda: bool(h.orch.control.trace))
        assert not h.ipc.executed_actions


@pytest.mark.parametrize("changed", ["focus", "covered"])
async def test_continuous_scroll_requires_owner_each_tick(
    changed: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with Harness() as h:

        async def blocked(*args: Any, **kwargs: Any) -> tuple[None, int]:
            return None, 42

        result = await h.call_and_wait(
            "start", "scroll", direction="down", continuous=True, window_query="Zen"
        )
        assert result["ok"] and len(h.ipc.executed_actions) == 1
        if changed == "focus":
            h.ipc.focus(42)
        else:
            monkeypatch.setattr(h.ipc, "element_at_point", blocked)
        await wait_until(lambda: h.orch._continuous_task is None)
        assert len(h.ipc.executed_actions) == 1


async def test_confirmation_keeps_priority_over_note_updates() -> None:
    async with Harness() as h:
        await h.call_and_wait("label", "point_at", target="Refresh", kind="note", label="Still visible")
        pending = asyncio.create_task(h.orch._await_human_confirmation("local", "Approval", explicit=True))
        await wait_until(lambda: h.orch._pending_confirmation is not None)
        before = len(h.ipc.overlays)
        await h.orch._render_notes()
        assert len(h.ipc.overlays) == before
        h.orch._resolve_confirmation(False)
        assert not await pending
        # Notes live on their own overlay layer (Phase 8), so the confirmation mark never replaced it.
        notes = [cmd for cmd in h.ipc.overlays if isinstance(cmd, ShowNoteCmd)]
        assert notes and notes[-1].text == "Still visible"
        assert not any(isinstance(cmd, DismissNoteCmd) for cmd in h.ipc.overlays)


async def test_clarify_name_in_scoped_window(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = make_config()
    cfg.voice.search_names = ["Varun Mayya", "Varun Dhawan"]
    async with Harness(config=cfg) as h:
        simulate_browser(h, monkeypatch)
        h.ipc.windows.append(_window(85, "zen.exe", "Other", fg=False, z=2))
        await submit(h, "list windows")
        ref = h.orch.control.windows.reference(h.ipc.windows[1])
        await submit(h, f"In {ref}, search YouTube for Varun Maya")
        assert "Varun Mayya or Varun Dhawan" in h.orch._bubble_assistant_text
        assert not h.ipc.executed_actions and not h.ipc.window_ops
        await submit(h, "Varun Mayya")
        assert not h.live.user_texts
        assert h.orch.control.trace[-1].outcome == "verified"
        assert all(handle == 77 for _, handle, _ in h.ipc.window_ops)


async def test_stop_clears_pending_name() -> None:
    cfg = make_config()
    cfg.voice.search_names = ["Varun Mayya", "Varun Dhawan"]
    async with Harness(config=cfg) as h:
        await submit(h, "search YouTube for Varun Maya")
        assert h.orch._name_choice
        await h.orch._handle_panel_stop()
        assert not h.orch._name_choice
        assert not h.ipc.executed_actions
