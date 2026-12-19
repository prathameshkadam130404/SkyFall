"""Phase 8 orchestrator behaviour: streaming reply notes, status capsule, box hints, desktop marks.

In-memory fakes only (shared with the Phase 7 harness): no daemon, no input, no network.
"""

from __future__ import annotations

import pytest

from skyfall_brain.proto import (
    CircleTargetItem,
    SetAnnotationsCmd,
    SetStatusCapsuleCmd,
    ShowNoteCmd,
    StatusPhase,
)
from skyfall_brain.providers.gemini_live import (
    LiveInputTranscriptEvent,
    LiveInterruptedEvent,
    LiveTextEvent,
    LiveTurnCompleteEvent,
)
from test_phase7_live_orchestrator import FakeGrounder, FakeLocator, Harness, wait_until


def _notes(h: Harness) -> list[ShowNoteCmd]:
    return [c for c in h.ipc.overlays if isinstance(c, ShowNoteCmd)]


def _capsules(h: Harness) -> list[SetStatusCapsuleCmd]:
    return [c for c in h.ipc.overlays if isinstance(c, SetStatusCapsuleCmd)]


@pytest.mark.asyncio
async def test_reply_text_streams_into_one_note_then_finishes() -> None:
    async with Harness() as h:
        await h.live.incoming.put(LiveTextEvent(text="The video by"))
        await h.live.incoming.put(LiveTextEvent(text=" KDCloudy has 744 views."))
        await wait_until(lambda: len(_notes(h)) >= 2)
        await h.live.incoming.put(LiveTurnCompleteEvent())
        await wait_until(lambda: any(not n.streaming for n in _notes(h)))
        notes = _notes(h)
        assert len({n.note_id for n in notes}) == 1
        assert [n.streaming for n in notes] == [True, True, False]
        assert notes[-1].text == "The video by KDCloudy has 744 views."
        assert notes[-1].target is None  # nothing grounded this turn: beside the cursor
        assert notes[-1].ttl_ms == h.orch._config.overlay.note_ttl_ms


@pytest.mark.asyncio
async def test_each_turn_gets_a_new_note() -> None:
    async with Harness() as h:
        await h.live.incoming.put(LiveTextEvent(text="First."))
        await h.live.incoming.put(LiveTurnCompleteEvent())
        await wait_until(lambda: any(not n.streaming for n in _notes(h)))
        await h.live.incoming.put(LiveInputTranscriptEvent(text="And another?", finished=True))
        await h.live.incoming.put(LiveTextEvent(text="Second."))
        await wait_until(lambda: any(n.text == "Second." for n in _notes(h)))
        ids = {n.text: n.note_id for n in _notes(h)}
        assert ids["First."] != ids["Second."]


@pytest.mark.asyncio
async def test_capsule_thinks_on_speech_and_returns_to_listening() -> None:
    async with Harness() as h:
        await h.live.incoming.put(LiveInputTranscriptEvent(text="Open YouTube", finished=True))
        await wait_until(lambda: any(c.phase == StatusPhase.THINKING for c in _capsules(h)))
        thinking = next(c for c in _capsules(h) if c.phase == StatusPhase.THINKING)
        assert thinking.label == "Open YouTube"
        await h.live.incoming.put(LiveTurnCompleteEvent())
        await wait_until(lambda: _capsules(h)[-1].phase == StatusPhase.LISTENING)


@pytest.mark.asyncio
async def test_point_at_uses_model_box_when_locator_misses_without_cloud_call() -> None:
    grounder = FakeGrounder()
    async with Harness(locator=FakeLocator(table={}), grounder=grounder) as h:
        resp = await h.call_and_wait(
            "p8", "point_at", target="DUNE 3 IN IMAX WITH LASER!", box_2d=[400, 300, 500, 500]
        )
        assert resp["ok"] is True and resp["grounding_source"] == "model_box"
        assert grounder.locate_calls == 0  # display-only: no slow cloud lane
        circles = [
            i
            for c in h.ipc.overlays
            if isinstance(c, SetAnnotationsCmd)
            for i in c.items
            if isinstance(i, CircleTargetItem)
        ]
        assert circles and (circles[0].x_norm, circles[0].y_norm) == (400.0, 450.0)


@pytest.mark.asyncio
async def test_note_on_desktop_works_without_a_focused_window() -> None:
    async with Harness() as h:
        h.ipc.windows = [w.model_copy(update={"is_foreground": False}) for w in h.ipc.windows]
        resp = await h.call_and_wait(
            "n1", "point_at", target="screen", kind="note", label="Prathamesh", box_2d=[450, 450, 550, 550]
        )
        assert resp["ok"] is True and resp["kind"] == "note"
        await wait_until(lambda: any(n.text == "Prathamesh" for n in _notes(h)))
        note = next(n for n in _notes(h) if n.text == "Prathamesh")
        assert note.target is not None
        assert abs(note.target.x_norm + note.target.w_norm / 2 - 500.0) < 1.0


@pytest.mark.asyncio
async def test_click_miss_returns_needs_user_and_never_clicks() -> None:
    async with Harness(locator=FakeLocator(table={}), grounder=FakeGrounder()) as h:
        resp = await h.call_and_wait("c9", "click", target="Close mini player", box_2d=[900, 900, 950, 950])
        assert resp["ok"] is False and resp["needs_user"] is True
        assert h.clicks() == []


@pytest.mark.asyncio
async def test_reply_tool_shows_note_beside_evidence_and_mutes_spoken_copy() -> None:
    async with Harness() as h:
        resp = await h.call_and_wait("r1", "reply", text="It has 744 views.", box_2d=[400, 300, 500, 500])
        assert resp["ok"] is True and resp["shown"] is True
        notes = _notes(h)
        assert notes[-1].text == "It has 744 views." and notes[-1].streaming is False
        assert notes[-1].target is not None and notes[-1].target.x_norm == 300.0
        # The native-audio model may still speak; its transcript must not create a second note.
        await h.live.incoming.put(LiveTextEvent(text="It has 744 views."))
        await h.live.incoming.put(LiveTurnCompleteEvent())
        await wait_until(lambda: _capsules(h)[-1].phase == StatusPhase.LISTENING)
        assert len({n.note_id for n in _notes(h)}) == 1
        assert h.clicks() == []


@pytest.mark.asyncio
async def test_interrupt_after_reply_tool_resets_capsule_and_reply_state() -> None:
    async with Harness() as h:
        await h.live.incoming.put(LiveInputTranscriptEvent(text="what is this"))
        await wait_until(lambda: _capsules(h)[-1].phase == StatusPhase.THINKING)
        await h.call_and_wait("r1", "reply", text="A chart.", box_2d=[100, 100, 200, 200])
        await h.live.incoming.put(LiveInterruptedEvent())
        await wait_until(lambda: _capsules(h)[-1].phase == StatusPhase.LISTENING)
        assert h.orch._reply_by_tool is False and h.orch._turn_target is None
        # The next turn's transcript is shown again (not muted by the earlier reply tool).
        await h.live.incoming.put(LiveTextEvent(text="Next answer"))
        await wait_until(lambda: _notes(h)[-1].text == "Next answer")


@pytest.mark.asyncio
async def test_talking_over_skyfall_to_answer_a_question_does_not_cancel_it() -> None:
    import asyncio

    async with Harness() as h:
        asking = asyncio.create_task(
            h.orch._await_human_confirmation("goal", "Allow SkyFall to edit Blender live by script?")
        )
        await wait_until(lambda: h.orch._pending_confirmation is not None)
        await asyncio.sleep(0.45)  # spoken answers count after a short moment
        # The user starts "yes" while SkyFall is still talking: Live reports a barge-in first.
        await h.live.incoming.put(LiveInterruptedEvent())
        await asyncio.sleep(0.05)
        assert not asking.done()
        await h.live.incoming.put(LiveInputTranscriptEvent(text="Yes."))
        assert await asyncio.wait_for(asking, timeout=2) is True
