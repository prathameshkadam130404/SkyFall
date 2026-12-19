"""Finding list rows (chats, mails, files) by their title, quickly and without guessing."""

from __future__ import annotations

import pytest
from tests.test_phase7_live_orchestrator import VSCREEN, Harness, wait_until

from skyfall_brain.action_guard import ALREADY_EXECUTED_INSTRUCTION, ActionLoopGuard
from skyfall_brain.orchestrator import TargetError, repeats_request
from skyfall_brain.os_control.fast_locator import (
    normalize_target_query,
    row_title_query,
    score_uia_nodes,
    select_accepted,
    text_match_score,
)
from skyfall_brain.os_control.grounding_lanes import ResolvedPoint
from skyfall_brain.proto import ClickAction, MouseButton, RectPx, UiaNode
from skyfall_brain.providers.gemini_live import LiveInputTranscriptEvent


def _n(name: str, kind: str, x: int, y: int, w: int, h: int, hwnd: int = 42) -> UiaNode:
    return UiaNode(
        id=1,
        name=name,
        automation_id="",
        control_type=kind,
        bounds=RectPx(x=x, y=y, width=w, height=h),
        is_enabled=True,
        has_keyboard_focus=False,
        is_selected=None,
        window_hwnd=hwnd,
    )


# A chat list as a WebView2 messenger exposes it: each row's name is its title, a time and a
# preview; the title is also a nested row of its own.
CHATS = [
    _n("Family 9:12 am ~Sakshi: see you at 6", "DataItem", 81, 462, 461, 96),
    _n("Sakshi 8:03 am see you there", "DataItem", 81, 557, 461, 96),
    _n("Sakshi 8:03 am", "DataItem", 188, 574, 323, 31),
    _n("Rohan Yesterday photo", "DataItem", 81, 652, 461, 96),
    _n("Search or start a new chat", "Edit", 166, 142, 364, 26),
]


def _pick(target: str, nodes: list[UiaNode]) -> UiaNode | None:
    ranked = score_uia_nodes(nodes, normalize_target_query(target), virtual_screen=VSCREEN)
    accepted = select_accepted(ranked)
    if accepted is None:
        title = row_title_query(normalize_target_query(target))
        rows = [n for n in nodes if n.control_type in {"ListItem", "DataItem", "TreeItem"}]
        accepted = select_accepted(score_uia_nodes(rows, title, virtual_screen=VSCREEN))
    if accepted is None:
        return None
    return next(n for n in nodes if n.bounds == accepted.bounds)


@pytest.mark.parametrize("target", ["Sakshi", "sakshi chat", "Sakshi's chat", "chat with Sakshi"])
def test_a_row_is_found_by_its_title(target: str) -> None:
    hit = _pick(target, CHATS)
    assert hit is not None and hit.bounds.y in (557, 574)


def test_a_title_inside_another_row_does_not_count() -> None:
    # 'Family' mentions Sakshi in its preview; only the row titled Sakshi matches.
    ranked = score_uia_nodes(CHATS, "sakshi", virtual_screen=VSCREEN)
    assert ranked[0].bounds.y in (557, 574)
    family = next(c for c in ranked if c.bounds.y == 462)
    assert family.score < 60


def test_two_rows_with_the_same_title_are_ambiguous() -> None:
    twins = [*CHATS, _n("Sakshi Kadam 7:00 am hi", "DataItem", 81, 747, 461, 96)]
    assert _pick("Sakshi", [*twins, _n("Sakshi 6:00 am ok", "DataItem", 81, 842, 461, 96)]) is None


def test_a_longer_first_word_is_not_a_title_match() -> None:
    assert _pick("Sak", CHATS) is None


def test_row_kind_words_are_dropped_only_around_a_title() -> None:
    assert row_title_query("sakshi s chat") == "sakshi"
    assert row_title_query("chat with sakshi") == "sakshi"
    assert row_title_query("new chat") == "new"
    assert row_title_query("chat") == "chat"
    assert row_title_query("save button") == "save button"


def test_labels_compare_without_filler_words() -> None:
    assert text_match_score("Type a message", normalize_target_query("Type a message")) == 100.0
    assert text_match_score("Save as", normalize_target_query("Save")) < 82


def test_repeated_words_are_recognised() -> None:
    assert repeats_request("Sakshi", "Message Sakshi, have you reached it?")
    assert repeats_request("Sakshi.", "message sakshi")
    assert not repeats_request("No, Rohan", "Message Sakshi")
    assert not repeats_request("", "Message Sakshi")
    assert not repeats_request("message sakshi have you reached it", "Message Sakshi, have you reached it?")


def _row_point() -> ResolvedPoint:
    row = RectPx(x=81, y=557, width=461, height=96)
    x, y = (81 + 230) * 1000.0 / 1919, (557 + 48) * 1000.0 / 1079
    return ResolvedPoint(x, y, 36, "local_uia", 0, 42, row, "Sakshi 8:03 am see you there", "DataItem", "")


@pytest.mark.asyncio
async def test_click_goes_ahead_when_the_hit_test_only_sees_the_page() -> None:
    async with Harness() as h:
        h.ipc.nodes = [_n("WhatsApp", "Document", 0, 0, 1920, 1080)]
        point = _row_point()
        click = ClickAction(button=MouseButton.LEFT, count=1, x_norm=point.x_norm, y_norm=point.y_norm)
        assert await h.orch._control_action(point, list(h.ipc.windows), click) == click


@pytest.mark.asyncio
async def test_click_goes_ahead_on_a_part_of_the_row() -> None:
    async with Harness() as h:
        h.ipc.nodes = [_n("Sakshi 8:03 am", "DataItem", 188, 574, 323, 31)]
        row = _row_point()
        # The pointer sits on the row's title line, a nested row of its own.
        on_title = ResolvedPoint(
            row.x_norm, 589 * 1000.0 / 1079, 36, "local_uia", 0, 42, row.bounds, row.label, "DataItem", ""
        )
        click = ClickAction(button=MouseButton.LEFT, count=1, x_norm=on_title.x_norm, y_norm=on_title.y_norm)
        assert await h.orch._control_action(on_title, list(h.ipc.windows), click) == click


@pytest.mark.asyncio
async def test_something_else_over_the_row_still_stops_the_click() -> None:
    async with Harness() as h:
        point = _row_point()
        click = ClickAction(button=MouseButton.LEFT, count=1, x_norm=point.x_norm, y_norm=point.y_norm)
        # A dialog's button over the row, reaching outside it, is something else.
        h.ipc.nodes = [_n("Delete chat", "Button", 300, 590, 300, 30)]
        with pytest.raises(TargetError):
            await h.orch._control_action(point, list(h.ipc.windows), click)


@pytest.mark.asyncio
async def test_repeating_part_of_the_request_does_not_cancel_the_running_action() -> None:
    async with Harness() as h:
        await h.live.incoming.put(LiveInputTranscriptEvent(text="Open Sakshi's chat"))
        await wait_until(lambda: "Sakshi" in h.orch._bubble_user_text)
        h.orch._guard.note_turn_complete()
        revision = h.orch.control.revision
        h.orch._begin_action()
        await h.live.incoming.put(LiveInputTranscriptEvent(text="Sakshi"))
        await wait_until(lambda: h.orch._bubble_user_text.endswith("Sakshi"))
        assert h.orch.control.revision == revision
        await h.orch._end_action(None)
        h.orch._guard.note_turn_complete()
        h.orch._begin_action()
        await h.live.incoming.put(LiveInputTranscriptEvent(text="No, Rohan"))
        await wait_until(lambda: "Rohan" in h.orch._bubble_user_text)
        assert h.orch.control.revision != revision  # a new request still takes over
        await h.orch._end_action(None)


# --------------------------------------------------------------------------- repeated actions


def test_submitting_the_same_text_twice_in_one_request_is_refused() -> None:
    clock = [0.0]
    guard = ActionLoopGuard(clock=lambda: clock[0])
    guard.new_utterance()
    first = {"text": "Have you reached yet?", "press_enter": True, "box_2d": [900, 400, 950, 980]}
    again = {"text": "have you  reached yet?", "press_enter": True, "box_2d": [905, 410, 955, 990]}
    assert guard.check("type_text", first) is None
    guard.record_success("type_text", first)
    clock[0] = 30.0  # long after the short repeat window
    assert guard.check("type_text", again) == {
        "ok": True,
        "already_executed": True,
        "instruction": ALREADY_EXECUTED_INSTRUCTION,
    }
    # Different text, or typing without sending, is a different action.
    assert guard.check("type_text", {**first, "text": "On my way"}) is None
    assert guard.check("type_text", {**first, "press_enter": False}) is None
    # The user asking again is a new request.
    guard.new_utterance()
    assert guard.check("type_text", again) is None


def test_the_guessed_box_does_not_make_a_click_new() -> None:
    clock = [0.0]
    guard = ActionLoopGuard(clock=lambda: clock[0])
    guard.new_utterance()
    guard.record_success("click", {"target": "Sakshi", "box_2d": [500, 40, 560, 300]})
    clock[0] = 2.0
    assert guard.check("click", {"target": "Sakshi", "box_2d": [510, 45, 565, 310]}) is not None
    clock[0] = 9.0  # clicking the same thing again later in the request is allowed
    assert guard.check("click", {"target": "Sakshi", "box_2d": [510, 45, 565, 310]}) is None


@pytest.mark.asyncio
async def test_the_front_window_is_searched_on_its_own_first() -> None:
    async with Harness() as h:
        await h.orch._refresh_windows()
        scopes: list[str | None] = []
        front_hit = ResolvedPoint(100.0, 100.0, 36, "local_uia", 1, 42)

        async def fast(target: str, *, hint: object, window_query: str | None) -> ResolvedPoint | None:
            scopes.append(window_query)
            return front_hit if window_query == "hwnd:42" else None

        h.orch._lanes.fast = fast  # type: ignore[method-assign]
        point, _ = await h.orch._resolve_target("Sakshi", window_query=None, local_only=True)
        assert point is front_hit and scopes[0] == "hwnd:42"
