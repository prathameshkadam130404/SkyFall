"""Cross-app replay tests. All I/O is mocked, including application launches and keystrokes."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, cast

import pytest

from skyfall_brain.os_control.browser import address_field, location, visible_tabs
from skyfall_brain.proto import (
    KeyChordAction,
    PanelTextSubmittedEvent,
    RectPx,
    TypeTextAction,
    UiaNode,
    UiaTreeSnapshot,
    WindowOperation,
)
from skyfall_brain.providers.gemini_live import (
    LiveCancelledEvent,
    LiveInputTranscriptEvent,
    LiveToolCall,
    LiveToolCallEvent,
    LiveTurnCompleteEvent,
    LiveUsageEvent,
)
from skyfall_brain.task_control import TargetError, WindowRegistry
from test_phase7_live_orchestrator import (
    Harness,
    _FakeSdkSession,
    _node,
    _session,
    _window,
    make_config,
    wait_until,
)


def test_reference_lifetime_and_ambiguity() -> None:
    reg = WindowRegistry()
    a = _window(4, "editor.exe", "Project", fg=True, z=0)
    b = _window(5, "editor.exe", "Project", fg=False, z=1)
    reg.observe([a, b])
    ref = reg.reference(a)
    with pytest.raises(TargetError):
        reg.resolve("Project")
    reg.bound = ref
    assert reg.resolve("editor") == a
    a.title = "Project - saved"
    reg.observe([b, a])
    assert reg.resolve(ref) == a
    reg.observe([a.model_copy(update={"process_id": 566})])
    with pytest.raises(TargetError):
        reg.resolve(ref)


async def test_popup_never_wins_and_window_ids_survive_reordering() -> None:
    async with Harness() as h:
        small = _window(1, "zen.exe", "YouTube - Zen Browser", fg=True, z=0)
        small.owner_hwnd = 77
        small.is_overlay = True
        small.bounds = RectPx(x=1, y=1, width=530, height=390)
        h.ipc.windows[1].title = "Maps - Zen Browser"
        h.ipc.windows.insert(0, small)
        h.ipc.focus(1)
        result = await h.call_and_wait("open", "manage_app", operation="open", name="Zen Browser")
        assert result["verified"] and h.ipc.window_ops == [(WindowOperation.FOCUS, 77, None)]
        h.ipc.windows.reverse()
        h.ipc.windows[0].title = "Notes"
        h.ipc.focus(1)
        result = await h.call_and_wait("focus", "manage_app", operation="focus", name=result["window_id"])
        assert result["verified"] and h.ipc.window_ops[-1][1] == 77


async def test_dismiss_is_never_a_close_main_window() -> None:
    async with Harness() as h:
        result = await h.call_and_wait("d", "manage_app", operation="dismiss_overlay", name="Explorer")
        assert result["blocked"] and not h.ipc.window_ops


async def test_unchanged_window_rejects_minimize_and_skips_typing() -> None:
    async with Harness() as h:
        await h.live.incoming.put(
            LiveToolCallEvent(
                (
                    LiveToolCall("a", "manage_app", {"operation": "minimize", "name": "Explorer"}),
                    LiveToolCall("b", "type_text", {"text": "stale"}),
                )
            )
        )
        await wait_until(lambda: h.live.has_response("b"))
        assert not h.live.response("a")["ok"] and h.live.response("b")["blocked"]
        assert not h.ipc.executed_actions


@pytest.mark.parametrize("typed", [True, False])
async def test_new_instruction_cancels_prior_revision(typed: bool) -> None:
    async with Harness() as h:
        await h.live.incoming.put(LiveInputTranscriptEvent("first"))
        await wait_until(lambda: h.orch.utterance_id == 1)
        h.ipc.input_delay_s = 0.24
        await h.call("a", "click", target="Refresh")
        await wait_until(lambda: "Clicking Refresh" in h.ipc.hud_headlines())
        if typed:
            await h.ipc.interrupts.put(PanelTextSubmittedEvent(text="change direction"))
        else:
            await h.live.incoming.put(LiveTurnCompleteEvent())
            await h.live.incoming.put(LiveInputTranscriptEvent("change direction"))
        await wait_until(lambda: h.orch.utterance_id == 2)
        await asyncio.sleep(0.26)
        assert not h.ipc.executed_actions
        assert h.live.response("a")["cancelled"]


async def test_provider_cancellation_and_late_replay() -> None:
    async with Harness() as h:
        h.ipc.input_delay_s = 0.2
        await h.call("old", "click", target="Refresh")
        await wait_until(lambda: "Clicking Refresh" in h.ipc.hud_headlines())
        await h.live.incoming.put(LiveCancelledEvent(("old", "never")))
        await h.call("never", "click", target="Refresh")
        await h.call("old", "click", target="Refresh")
        await asyncio.sleep(0.25)
        assert not h.ipc.executed_actions and not h.live.tool_responses


async def test_cancel_scroll_after_original_call_returns() -> None:
    async with Harness() as h:
        await h.call_and_wait("scroll", "scroll", direction="down", continuous=True)
        await wait_until(lambda: len(h.ipc.executed_actions) > 0)
        await h.live.incoming.put(LiveCancelledEvent(("scroll",)))
        await wait_until(lambda: h.orch._continuous_task is None)
        before = len(h.ipc.executed_actions)
        await asyncio.sleep(0.32)
        assert len(h.ipc.executed_actions) == before


async def test_typed_guidance_only_never_actuates_or_uploads_mic() -> None:
    cfg = make_config()
    cfg.voice.typed_only = True
    cfg.safety.guidance_only = True
    async with Harness(config=cfg, start_armed=False) as h:
        await h.ipc.interrupts.put(PanelTextSubmittedEvent(text="show refresh"))
        await wait_until(lambda: bool(h.live.user_texts))
        await h.audio.frames.put(b"pcm" * 1000)
        await h.live.incoming.put(LiveInputTranscriptEvent("unexpected"))
        point = await h.call_and_wait("p", "point_at", target="Refresh", move_cursor=True)
        assert point["found"] and not point["moved_cursor"]
        for op in ("click", "press_keys", "type_text", "manage_app", "run_complex_task"):
            assert (await h.call_and_wait(op, op, operation="open", target="Refresh"))["blocked"]
        assert not h.ipc.executed_actions and not h.ipc.window_ops
        assert not h.audio.capture_enabled and not h.live.audio_sent


@pytest.mark.parametrize("tool", ["type_text", "press_keys"])
async def test_keyboard_target_lost_after_focus(tool: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async with Harness() as h:
        original = h.orch._focus_if_requested

        async def changed(scope: str | None) -> Any:
            intended = await original(scope)
            h.ipc.focus(42)
            return intended

        monkeypatch.setattr(h.orch, "_focus_if_requested", changed)
        result = await h.call_and_wait("a", tool, text="private", keys=["A"], window_query="zen")
        assert result["blocked"] and not h.ipc.executed_actions


def browser_node(kind: str, name: str, *, selected: bool = False) -> UiaNode:
    return _node(1, name, 20, 10, 130, 40, 77).model_copy(
        update={
            "control_type": kind,
            "is_selected": selected,
            "has_keyboard_focus": kind == "Edit",
            "automation_id": "urlbar-input" if kind == "Edit" else name,
        }
    )


def test_content_controls_cannot_impersonate_browser_chrome() -> None:
    nodes = [
        browser_node("Document", "Web page"),
        browser_node("TabItem", "Fake tab", selected=True),
        browser_node("Edit", "Address and search bar"),
    ]
    assert not visible_tabs(nodes)
    assert address_field(nodes, _window(77, "zen.exe", "Zen", fg=True, z=0)) is None
    for invalid in ("file:///secret", "javascript:alert(1)", "https://foo\nbad", "https://user@host"):
        with pytest.raises(TargetError):
            location(invalid)


def simulate_browser(h: Harness, monkeypatch: pytest.MonkeyPatch, *, new_tab: bool = True) -> None:
    async def snapshot(**kwargs: Any) -> UiaTreeSnapshot:
        assert kwargs["target_hwnd"] == 77
        keys = [a.keys for a in h.ipc.executed_actions if isinstance(a, KeyChordAction)]
        created = new_tab and ["CTRL", "T"] in keys
        nodes = [browser_node("TabItem", "Maps", selected=not created)]
        if created:
            nodes.append(browser_node("TabItem", "New Tab", selected=True))
        if ["CTRL", "L"] in keys:
            nodes.append(browser_node("Edit", "Address and search bar"))
        if ["ENTER"] in keys:
            h.ipc.windows[1].title = "Varun Mayya - YouTube - Zen Browser"
            nodes.append(browser_node("Hyperlink", "Varun Mayya - Official"))
        return UiaTreeSnapshot(timestamp_ms=1, process_id=770, window_title="Zen", nodes=nodes)

    monkeypatch.setattr(h.ipc, "request_uia_snapshot", snapshot)


async def test_youtube_search_preserves_maps_and_matches_evidence(monkeypatch: pytest.MonkeyPatch) -> None:
    async with Harness() as h:
        simulate_browser(h, monkeypatch)
        tabs = await h.call_and_wait("list", "manage_app", operation="list_tabs", window_query="Zen")
        assert tabs["tabs"] == [{"title": "Maps", "selected": True}]
        result = await h.call_and_wait(
            "search",
            "manage_app",
            operation="youtube_search",
            name="Varun Mayya",
            window_query=tabs["window_id"],
        )
        assert result["verified"] and result["results"] == ["Varun Mayya - Official"]
        assert [a.text for a in h.ipc.executed_actions if isinstance(a, TypeTextAction)] == [
            "https://www.youtube.com/results?search_query=Varun+Mayya"
        ]
        assert all("Varun" not in str(event) for event in h.orch.control.trace)


async def test_failed_new_tab_prevents_typing_and_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    async with Harness() as h:
        simulate_browser(h, monkeypatch, new_tab=False)
        for i in range(2):
            r = await h.call_and_wait(
                str(i), "manage_app", operation="youtube_search", name="test", window_query="Zen"
            )
            assert not r["ok"]
        assert h.ipc.executed_actions == [KeyChordAction(keys=["CTRL", "T"])]


async def test_provider_emits_usage_and_cancellations() -> None:
    session = _session()
    msg = SimpleNamespace(
        tool_call_cancellation=SimpleNamespace(ids=["a"]),
        usage_metadata=SimpleNamespace(
            total_token_count=300, prompt_tokens_details=[SimpleNamespace(modality="AUDIO", token_count=90)]
        ),
    )
    session._session = _FakeSdkSession([cast(Any, msg)])
    events = [event async for event in session.iter_events()]
    assert events == [
        LiveCancelledEvent(("a",)),
        LiveUsageEvent({"total_token_count": 300, "prompt_AUDIO": 90}),
    ]
