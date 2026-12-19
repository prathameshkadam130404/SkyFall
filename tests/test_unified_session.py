"""One-session regressions, using fake input and synthetic desktop data exclusively."""

from __future__ import annotations

from typing import Any

import pytest

from skyfall_brain.orchestrator import ResolvedPoint
from skyfall_brain.os_control.browser import address_field, uncertain_spelling
from skyfall_brain.os_control.fast_locator import normalize_target_query
from skyfall_brain.proto import (
    ActivateControlAction,
    AssistantPointerItem,
    CircleTargetItem,
    ClearAnnotationsCmd,
    HotkeyToggleEvent,
    KeyChordAction,
    PanelStopEvent,
    PanelTextSubmittedEvent,
    SetAnnotationsCmd,
    ShowNoteCmd,
    TypeTextAction,
    UiaTreeSnapshot,
    WindowOperation,
)
from skyfall_brain.providers.gemini_live import (
    LiveInputTranscriptEvent,
    LiveOutputTranscriptEvent,
    LiveTurnCompleteEvent,
)
from test_freefall_guide import PausedGuide
from test_freefall_windows import submit
from test_phase7_live_orchestrator import Harness, _window, wait_until
from test_phase8_controller import browser_node


def layer(h: Harness) -> SetAnnotationsCmd:
    return next(c for c in reversed(h.ipc.overlays) if isinstance(c, SetAnnotationsCmd))


async def test_instant_guide_live_in_one_session() -> None:
    guide = PausedGuide()
    guide.resume.set()
    async with Harness(start_armed=False, guide=guide) as h:
        await submit(h, "move your pointer to Compose")
        assert layer(h).items == [AssistantPointerItem(x_norm=300, y_norm=400)]
        assert not h.audio.capture_enabled and not h.ipc.frame_requests
        await submit(h, "Where is Search?")
        assert h.orch.control.trace[-1].outcome == "displayed"
        assert isinstance(layer(h).items[-1], AssistantPointerItem)
        assert not h.audio.capture_enabled and h.live.frames_sent == 0
        await h.ipc.interrupts.put(PanelTextSubmittedEvent(text="Compare these rows"))
        await wait_until(lambda: bool(h.live.user_texts))
        assert h.live.frames_sent == 1 and not h.audio.capture_enabled
        await h.ipc.interrupts.put(HotkeyToggleEvent())
        await wait_until(lambda: h.audio.capture_enabled)
        await h.live.incoming.put(LiveInputTranscriptEvent(text="Circle Compose"))
        r = await h.call_and_wait("circle", "point_at", target="Compose", kind="circle", move_cursor=True)
        assert r["assistant_pointer"] and not r["moved_cursor"]
        assert isinstance(layer(h).items[0], CircleTargetItem)
        await h.live.incoming.put(LiveTurnCompleteEvent())
        await h.live.incoming.put(LiveInputTranscriptEvent(text="Show text Start here"))
        r = await h.call_and_wait("caption", "point_at", kind="note", target="screen", label="Start here")
        assert r["ok"] and any(isinstance(c, ShowNoteCmd) and c.text == "Start here" for c in h.ipc.overlays)
        before = len(h.ipc.overlays)
        await h.ipc.interrupts.put(PanelStopEvent())
        await wait_until(lambda: any(isinstance(c, ClearAnnotationsCmd) for c in h.ipc.overlays[before:]))
        assert not h.ipc.executed_actions


@pytest.mark.parametrize("replace_role", [False, True])
async def test_verified_button_uses_accessibility(
    monkeypatch: pytest.MonkeyPatch, replace_role: bool
) -> None:
    async with Harness() as h:
        node = h.ipc.nodes[0]
        if replace_role:
            h.ipc.nodes[0] = node.model_copy(update={"control_type": "Edit"})

        async def resolved(*args: Any, **kwargs: Any) -> tuple[ResolvedPoint, str]:
            return ResolvedPoint(
                72.96,
                101.95,
                42,
                "local_uia",
                1,
                42,
                node.bounds,
                node.name,
                node.control_type,
                node.automation_id,
            ), ""

        monkeypatch.setattr(h.orch, "_resolve_target", resolved)
        result = await h.call_and_wait("button", "click", target=node.name)
        if replace_role:
            assert not result["ok"] and not h.ipc.executed_actions
            return
        assert result["ok"] and result["method"] == "activate_control"
        assert len(h.ipc.executed_actions) == 1
        action = h.ipc.executed_actions[0]
        assert (
            isinstance(action, ActivateControlAction)
            and action.process_id == 420
            and action.node.name == node.name
        )


def test_zen_address_popup_must_precede_document() -> None:
    win = _window(77, "zen.exe", "Zen Browser", fg=True, z=0)
    toolbar = browser_node("ToolBar", "nav-bar")
    group = browser_node("Group", "urlbar")
    combo = browser_node("ComboBox", "urlbar-input")
    combo.has_keyboard_focus = True
    page = browser_node("Document", "Web page")
    assert address_field([toolbar, group, combo, page], win) is combo
    assert address_field([page, toolbar, group, combo], win) is None
    assert address_field([toolbar, combo, page], win) is None


@pytest.mark.parametrize("empty", [True, False])
async def test_little_zen_and_deferred_tab(monkeypatch: pytest.MonkeyPatch, empty: bool) -> None:
    async with Harness() as h:
        little = _window(5, "zen.exe", "YouTube — Little Zen", fg=True, z=0)
        h.ipc.windows.append(little)
        h.ipc.focus(5)
        if empty:
            h.ipc.windows[1].title = "Zen Browser"

        async def snapshot(**kwargs: Any) -> UiaTreeSnapshot:
            assert kwargs["target_hwnd"] == 77
            keys = [a.keys for a in h.ipc.executed_actions if isinstance(a, KeyChordAction)]
            opened = ["ENTER"] in keys
            nodes = [
                browser_node("TabItem", "Maps", selected=not opened),
                browser_node("Group", "zen-tabs-wrapper"),
            ]
            if empty:
                nodes.pop(0)
            if opened:
                h.ipc.windows[1].title = "Varun Mayya - YouTube - Zen Browser"
                nodes.append(browser_node("TabItem", "Varun Mayya", selected=True))
            if empty or ["CTRL", "T"] in keys:
                field = browser_node("ComboBox", "urlbar-input")
                field.has_keyboard_focus = True
                nodes.extend([browser_node("ToolBar", "nav-bar"), browser_node("Group", "urlbar"), field])
            if opened:
                nodes.append(browser_node("Hyperlink", "Varun Mayya - Official"))
            return UiaTreeSnapshot(timestamp_ms=1, process_id=770, window_title="Zen", nodes=nodes)

        monkeypatch.setattr(h.ipc, "request_uia_snapshot", snapshot)
        await submit(h, "Open Zen Browser and open my YouTube and search for Varun Mayya")
        assert h.orch.control.trace[-1].outcome == "verified"
        assert h.ipc.window_ops == [(WindowOperation.FOCUS, 77, None)]
        assert [a.keys for a in h.ipc.executed_actions if isinstance(a, KeyChordAction)] == [
            ["CTRL", "L" if empty else "T"],
            ["ENTER"],
        ]
        assert [a.text for a in h.ipc.executed_actions if isinstance(a, TypeTextAction)] == [
            "https://www.youtube.com/results?search_query=Varun+Mayya"
        ]


async def test_failed_panel_capture_never_sends_text(monkeypatch: pytest.MonkeyPatch) -> None:
    async with Harness(start_armed=False) as h:

        async def no_frame() -> None:
            return None

        monkeypatch.setattr(h.orch, "_capture_live_frame", no_frame)
        await h.ipc.interrupts.put(PanelTextSubmittedEvent(text="Compare these rows"))
        await wait_until(lambda: "No current screen" in h.orch._bubble_assistant_text)
        assert not h.live.user_texts and not h.audio.capture_enabled


async def test_voice_choice_before_open_then_ordinal(monkeypatch: pytest.MonkeyPatch) -> None:
    from test_phase7_live_orchestrator import make_config
    from test_phase8_controller import simulate_browser

    cfg = make_config()
    cfg.voice.search_names = ["Varun Mayya", "Varun Dhawan"]
    async with Harness(config=cfg) as h:
        simulate_browser(h, monkeypatch)
        await h.live.incoming.put(
            LiveInputTranscriptEvent("Open Zen Browser and search YouTube for Varun Dhawan.")
        )
        result = await h.call_and_wait("before", "manage_app", operation="open", name="Zen Browser")
        assert result["cancelled"] and not h.ipc.window_ops and not h.ipc.executed_actions
        assert "1 Varun Mayya" in h.orch._bubble_assistant_text
        await h.live.incoming.put(LiveInputTranscriptEvent("Option one."))
        await h.live.incoming.put(LiveTurnCompleteEvent())
        await wait_until(lambda: bool(h.orch.control.trace))
        assert h.orch.control.trace[-1].outcome == "verified"
        assert [a.text for a in h.ipc.executed_actions if isinstance(a, TypeTextAction)] == [
            "https://www.youtube.com/results?search_query=Varun+Mayya"
        ]


def test_voice_variants() -> None:
    assert normalize_target_query("the 'Sign in' button") == "sign in"
    assert normalize_target_query("the magnifying glass search icon") == "search"
    assert uncertain_spelling("Varon Media", ["Varun Mayya", "Varun Dhawan"]) == [
        "Varun Mayya",
        "Varun Dhawan",
    ]
    assert uncertain_spelling("Varon Mayea", ["Varun Mayya", "Varun Dhawan"]) == ["Varun Mayya"]


async def test_visual_success_survives_delayed_contradiction() -> None:
    async with Harness() as h:
        await h.live.incoming.put(LiveInputTranscriptEvent("Move your pointer to Compose."))
        r = await h.call_and_wait("mark", "point_at", target="the dark circle", kind="pointer")
        assert r["ok"]
        await h.live.incoming.put(LiveOutputTranscriptEvent("Cannot see it"))
        await h.live.incoming.put(LiveTurnCompleteEvent())
        await wait_until(lambda: h.orch._reset_bubbles_on_next_turn)
        assert h.orch._bubble_assistant_text == "Compose"


@pytest.mark.parametrize(
    ("until", "heard"),
    [
        (0.0, "Option one"),
        (1e20, "Option three"),
        (1e20, "Option five"),
        (1e20, "five"),
        (1e20, "5"),
        (1e20, "zero"),
    ],
)
async def test_bad_voice_choice_stops_model_action(until: float, heard: str) -> None:
    async with Harness() as h:
        h.orch._name_choice = (until, ("Varun Mayya", "Varun Dhawan"), "Zen")
        await h.live.incoming.put(LiveInputTranscriptEvent(heard))
        result = await h.call_and_wait("bad", "manage_app", operation="open", name="Zen Browser")
        assert result["cancelled"] and not h.ipc.window_ops and not h.ipc.executed_actions


async def test_spoken_corner_must_match_window() -> None:
    async with Harness() as h:
        h.locator.table["the sign-in button"] = (830, 90)
        for side in ("right", "left"):
            r = await h.call_and_wait(
                side, "point_at", kind="pointer", target="the sign-in button in the top " + side
            )
            assert r["ok"] == (side == "right")
        assert not h.ipc.executed_actions


async def test_voice_edit_uses_existing_note_id() -> None:
    async with Harness() as h:
        r = await h.call_and_wait("a", "point_at", kind="note", target="screen", label="Use Search")
        assert r["note_id"] == "note-1"
        await h.live.incoming.put(LiveInputTranscriptEvent("Enlarge note-1."))
        r = await h.call_and_wait("b", "point_at", target="note-2", font_scale=0.7)
        assert r["ok"] and r["note_id"] == "note-1"
        assert any(
            isinstance(c, ShowNoteCmd) and c.text == "Use Search" and c.font_scale == 1.5
            for c in h.ipc.overlays
        )


def test_10ms_capture_echo_and_pause() -> None:
    from skyfall_brain.audio.duplex import AudioConfig, DuplexAudioEngine
    from skyfall_brain.audio.fast_speech import SpeechGate

    engine = DuplexAudioEngine(
        config=AudioConfig(enable_hardware=False, live_stream=True, local_previews=True)
    )
    frame = b"\x00\x06" * 160
    engine._raw_in_callback(frame, 160, None, None)
    assert engine.preview_queue.get_nowait()[1] == frame
    gate = SpeechGate()
    assert gate.feed(frame) == (frame, False)
    for i in range(18):
        assert gate.feed(bytes(320))[1] == (i == 17)
    engine.set_capture_enabled(False)
    engine._raw_in_callback(frame, 160, None, None)
    assert engine.preview_queue.empty() and engine._raw_queue.empty()


async def test_transcript_preview_cannot_execute_input() -> None:
    async with Harness() as h:
        h.orch._preview_transcript("click Compose")
        assert h.orch._preview_task is None
        h.orch._preview_transcript("circle Compose")
        await wait_until(lambda: any(isinstance(c, SetAnnotationsCmd) for c in h.ipc.overlays))
        assert layer(h).ttl_ms == 2200
        assert h.orch._last_mark is None and not h.ipc.executed_actions


async def test_ink_is_visual_and_bounded() -> None:
    from skyfall_brain.proto import InkPathItem

    async with Harness(start_armed=False) as h:
        await submit(h, "Draw a blue star")
        path = layer(h).items[0]
        assert isinstance(path, InkPathItem) and path.color_rgb == 0x0000FF
        assert len(path.strokes[0]) == 11
        assert all(0 <= v <= 1000 for line in path.strokes for pt in line for v in pt)
        assert not h.ipc.executed_actions
