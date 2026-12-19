"""The task agent finishes a multi-step goal by itself, reasoning over each screen.

Reasoning answers are scripted and the desktop is a fake: no real input reaches the user's PC."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from skyfall_brain.orchestrator import normalize_key_name
from skyfall_brain.providers.gemini_live import LiveInputTranscriptEvent, LiveTurnCompleteEvent
from skyfall_brain.task_pilot import Observation, PilotStep, TaskPilot, parse_decision, step_is_complete
from test_phase7_live_orchestrator import FakeLocator, Harness, wait_until


def _answer(status: str = "continue", say: str = "", *actions: tuple[str, dict[str, Any]]) -> str:
    return json.dumps(
        {
            "thought": "looking",
            "status": status,
            "say": say,
            "actions": [{"tool": t, "args": a} for t, a in actions],
        }
    )


class Script:
    """Scripted reasoning model; records every prompt it was given."""

    def __init__(self, answers: list[str]) -> None:
        self.answers = list(answers)
        self.prompts: list[str] = []
        self.checks: list[str] = []
        self.verdicts: list[tuple[bool, str]] = []
        self.available = True
        self.last_model = "scripted"

    async def __call__(self, prompt: str, image: bytes | None) -> str:
        if prompt.startswith("You check another agent's work"):
            self.checks.append(prompt)
            verdict = self.verdicts.pop(0) if self.verdicts else (True, "")
            return json.dumps({"complete": verdict[0], "missing": verdict[1]})
        self.prompts.append(prompt)
        if not self.answers:
            return _answer("done", "Nothing left.")
        return self.answers.pop(0)


class Desk:
    def __init__(self, fail: set[str] | None = None) -> None:
        self.acts: list[tuple[str, dict[str, Any]]] = []
        self.told: list[tuple[str, str]] = []
        self.fail = fail or set()

    async def observe(self) -> Observation:
        return Observation(
            image_jpeg=b"jpg", layout="win-1 chrome", front="win-1 chrome: Gmail", text="Inbox"
        )

    async def act(self, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        self.acts.append((tool, args))
        if str(args.get("target")) in self.fail:
            return {"ok": False, "reason": "Target not found"}
        return {"ok": True, "verified": True}

    async def tell(self, kind: str, text: str) -> None:
        self.told.append((kind, text))


def _pilot(script: Script, desk: Desk, **kw: Any) -> TaskPilot:
    return TaskPilot(
        "Open Gmail and find the latest Infosys admit card email",
        think=script,
        observe=desk.observe,
        act=desk.act,
        tell=desk.tell,
        settle_s=0.0,
        **kw,
    )


@pytest.mark.asyncio
async def test_a_multi_step_goal_runs_to_the_end_without_the_user() -> None:
    script = Script(
        [
            _answer(
                "continue",
                "Opening Gmail",
                (
                    "manage_app",
                    {"operation": "open", "destination": "website", "name": "https://mail.google.com"},
                ),
            ),
            _answer(
                "continue",
                "Searching",
                ("type_text", {"text": "Infosys admit card", "target": "Search mail", "press_enter": True}),
            ),
            _answer(
                "continue",
                "Opening the newest one",
                ("click", {"target": "Infosys admit card", "box_2d": [300, 200, 320, 600]}),
            ),
            _answer("done", "Infosys sent your admit card: the test is on 22 Dec at 10:00."),
        ]
    )
    desk = Desk()
    outcome = await _pilot(script, desk).run()
    assert outcome.ok and outcome.status == "done" and outcome.steps == 3
    assert [t for t, _ in desk.acts] == ["manage_app", "type_text", "click"]
    assert desk.told[-1] == ("done", "Infosys sent your admit card: the test is on 22 Dec at 10:00.")
    # Every round sees what happened before it.
    assert "Open Gmail and find" in script.prompts[-1] and "type 'Infosys admit card'" in script.prompts[-1]


@pytest.mark.asyncio
async def test_a_correction_from_the_user_is_read_in_the_next_round() -> None:
    desk = Desk()
    script = Script([])
    pilot = _pilot(script, desk)

    async def first(prompt: str, image: bytes | None) -> str:
        script.prompts.append(prompt)
        if len(script.prompts) == 1:
            pilot.steer("No, it's the first email in Updates")
            return _answer(
                "continue", "", ("click", {"target": "Promotions"}), ("click", {"target": "Updates"})
            )
        return _answer("done", "Found it.")

    pilot._think = first
    await pilot.run()
    assert desk.acts == []  # the note arrived before the actions: it looks again first
    assert "No, it's the first email in Updates" in script.prompts[1]


@pytest.mark.asyncio
async def test_asking_the_user_waits_for_the_answer_then_goes_on() -> None:
    desk = Desk()
    script = Script(
        [
            _answer("ask", "Which account: work or personal?"),
            _answer("continue", "", ("click", {"target": "Work account"})),
            _answer("done", "Opened."),
        ]
    )
    pilot = _pilot(script, desk, ask_wait_s=2.0)
    run = asyncio.create_task(pilot.run())
    await wait_until(lambda: ("ask", "Which account: work or personal?") in desk.told)
    pilot.steer("work")
    outcome = await run
    assert outcome.ok and desk.acts == [("click", {"target": "Work account"})]
    assert "- work" in script.prompts[1]


@pytest.mark.asyncio
async def test_no_answer_to_a_question_ends_the_task_as_needing_the_user() -> None:
    desk = Desk()
    outcome = await _pilot(Script([_answer("ask", "Which one?")]), desk, ask_wait_s=0.05).run()
    assert outcome.status == "needs_user" and not outcome.ok


@pytest.mark.asyncio
async def test_a_step_that_keeps_failing_is_flagged_so_the_model_changes_approach() -> None:
    desk = Desk(fail={"Admit card"})
    click = ("click", {"target": "Admit card"})
    script = Script([_answer("continue", "", click), _answer("continue", "", click), _answer("done", "ok")])
    await _pilot(script, desk).run()
    assert "use another way" in script.prompts[2]


@pytest.mark.asyncio
async def test_unusable_answers_are_retried_then_the_task_stops() -> None:
    desk = Desk()
    bad = _answer("continue", "", ("manage_app", {}))  # an action without its arguments
    outcome = await _pilot(Script([bad, "not json", bad]), desk).run()
    assert outcome.status == "failed" and desk.acts == []
    assert desk.told[-1][0] == "failed"


@pytest.mark.asyncio
async def test_unknown_tools_never_run() -> None:
    desk = Desk()
    script = Script(
        [
            _answer("continue", "", ("run_shell", {"cmd": "del *"}), ("click", {"target": "OK"})),
            _answer("done", "ok"),
        ]
    )
    await _pilot(script, desk).run()
    assert desk.acts == [("click", {"target": "OK"})]
    assert "REJECTED" in script.prompts[1]


@pytest.mark.asyncio
async def test_a_done_claim_the_screen_does_not_show_is_sent_back() -> None:
    desk = Desk()
    script = Script(
        [
            _answer("done", "Downloaded."),
            _answer("continue", "", ("click", {"target": "download icon"})),
            _answer("done", "Downloaded."),
        ]
    )
    script.verdicts = [(False, "the download icon was never clicked"), (True, "")]
    outcome = await _pilot(script, desk).run()
    assert outcome.ok and desk.acts == [("click", {"target": "download icon"})]
    assert "the download icon was never clicked" in script.prompts[1]
    assert len(script.checks) == 2


def test_steps_with_arguments_beside_the_tool_name_are_understood() -> None:
    flat = json.dumps(
        {
            "status": "continue",
            "actions": [{"tool": "click", "target": "download icon", "box_2d": [1, 2, 3, 4]}],
        }
    )
    decision = parse_decision(flat)
    assert decision is not None
    assert decision.actions[0].args == {"target": "download icon", "box_2d": [1, 2, 3, 4]}
    early = parse_decision(_answer("done", "x", ("click", {"target": "OK"})))
    assert early is not None and early.status == "continue"  # done with steps left: run them first


def test_decisions_parse_from_fenced_json_and_reject_incomplete_steps() -> None:
    fenced = "```json\n" + _answer("continue", "x", ("press_keys", {"keys": ["PAGEDOWN"]})) + "\n```"
    decision = parse_decision(fenced)
    assert decision is not None and decision.actions[0].tool == "press_keys"
    assert parse_decision(_answer("continue", "x")) is None
    assert parse_decision(_answer("done", "the answer")) is not None
    assert not step_is_complete(PilotStep("type_text", {"target": "box"}))
    assert step_is_complete(PilotStep("click", {"box_2d": [1, 2, 3, 4]}))


def test_key_names_are_normalised() -> None:
    assert normalize_key_name("PAGE_DOWN") == "PAGEDOWN"
    assert normalize_key_name("Page Down") == "PAGEDOWN"
    assert normalize_key_name("ArrowDown") == "DOWN"
    assert normalize_key_name("-") == "-"
    assert normalize_key_name("ctrl") == "CTRL"


# --------------------------------------------------------------------------- through the orchestrator


@pytest.mark.asyncio
async def test_do_task_runs_the_goal_and_voice_actions_meanwhile_become_notes() -> None:
    locator = FakeLocator({"infosys admit card": (300.0, 300.0), "compose": (500.0, 500.0)})
    async with Harness(locator=locator) as h:
        gate = asyncio.Event()

        class Gated(Script):
            async def __call__(self, prompt: str, image: bytes | None) -> str:
                if len(self.prompts) == 1:
                    await gate.wait()
                return await super().__call__(prompt, image)

        script = Gated(
            [
                _answer("continue", "Opening the email", ("click", {"target": "Infosys admit card"})),
                _answer("done", "Your Infosys test is on 22 Dec."),
            ]
        )
        h.orch._reasoner = script  # type: ignore[assignment]
        await h.live.incoming.put(LiveInputTranscriptEvent(text="find my Infosys admit card email"))
        started = await h.call_and_wait("t1", "do_task", goal="Find my latest Infosys admit card email")
        assert started["ok"] is True and started["started"] is True
        await wait_until(lambda: len(h.clicks()) == 1)

        # The voice model tries to click by itself while the task runs: passed on, not clicked.
        await h.live.incoming.put(LiveTurnCompleteEvent())
        await h.live.incoming.put(LiveInputTranscriptEvent(text="no, the first email"))
        own = await h.call_and_wait("c1", "click", target="Compose")
        assert own["ok"] is False and own["task_running"] is True
        assert len(h.clicks()) == 1
        assert h.orch._pilot is not None and any("no, the first email" in n for n in h.orch._pilot.notes)

        gate.set()
        await wait_until(lambda: h.orch._pilot is None)
        assert any("no, the first email" in p for p in script.prompts[1:])
        done = await h.call_and_wait("c2", "click", target="Compose")
        assert done["ok"] is True  # the task is over: the voice model acts again


@pytest.mark.asyncio
async def test_do_task_cancel_stops_the_agent() -> None:
    async with Harness() as h:
        blocker = asyncio.Event()

        class Slow(Script):
            async def __call__(self, prompt: str, image: bytes | None) -> str:
                self.prompts.append(prompt)
                await blocker.wait()
                return _answer("done", "x")

        h.orch._reasoner = Slow([])  # type: ignore[assignment]
        await h.call_and_wait("t1", "do_task", goal="Set up my calendar")
        assert h.orch._pilot_running()
        stopped = await h.call_and_wait("t2", "do_task", cancel=True)
        assert stopped["ok"] is True and "Stopped the task" in stopped["message"]
        await wait_until(lambda: not h.orch._pilot_running())


@pytest.mark.asyncio
async def test_a_message_already_sent_is_not_sent_again() -> None:
    desk = Desk()
    send = ("type_text", {"text": "make a tea house image", "target": "Ask anything", "press_enter": True})
    script = Script([_answer("continue", "", send), _answer("continue", "", send), _answer("done", "ok")])
    await _pilot(script, desk).run()
    assert desk.acts == [send]
    assert "already sent in round 1" in script.prompts[2]


@pytest.mark.asyncio
async def test_the_user_can_ask_for_a_message_to_be_sent_again() -> None:
    desk = Desk()
    send = ("type_text", {"text": "hello", "press_enter": True})
    script = Script([])
    pilot = _pilot(script, desk)
    # Round 2's note makes the agent look again before acting; round 3 resends on request.
    answers = [_answer("continue", "", send), _answer("continue", "", send), _answer("continue", "", send)]

    async def think(prompt: str, image: bytes | None) -> str:
        script.prompts.append(prompt)
        if len(script.prompts) == 2:
            pilot.steer("send it again please")
        return answers.pop(0) if answers else _answer("done", "ok")

    pilot._think = think
    await pilot.run()
    assert desk.acts.count(send) == 2
