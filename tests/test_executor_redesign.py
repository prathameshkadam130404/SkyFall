"""The executor redesign: numbered controls, measured effects, batches that stop on a miss,
one-call finishes, and the voice model handing all screen work to the executor.

Fake desktop and scripted models only: no real input reaches the user's PC."""

from __future__ import annotations

from typing import Any

import numpy as np
import pytest

from skyfall_brain.orchestrator import _PILOT
from skyfall_brain.os_control.screen_model import (
    Control,
    ScreenProbe,
    controls_from_nodes,
    describe_effect,
    render_controls,
)
from skyfall_brain.proto import ClickAction, RectPx, UiaNode
from skyfall_brain.providers.gemini_live import (
    SCREEN_INPUT_TOOLS,
    SYSTEM_INSTRUCTION_LIVE,
    build_desktop_tools,
    live_instruction,
)
from skyfall_brain.task_pilot import Observation, TaskPilot, parse_decision
from test_phase7_live_orchestrator import VSCREEN, FakeLocator, Harness

SCREEN = RectPx(x=0, y=0, width=1920, height=1080)


def _uia(nid: int, name: str, role: str, x: int, y: int, *, enabled: bool = True) -> UiaNode:
    return UiaNode(
        id=nid,
        name=name,
        automation_id=f"a{nid}",
        control_type=role,
        bounds=RectPx(x=x, y=y, width=80, height=30),
        is_enabled=enabled,
        window_hwnd=42,
    )


# --------------------------------------------------------------------------- numbered controls


def test_controls_are_the_usable_ones_numbered_in_reading_order() -> None:
    nodes = [
        _uia(1, "Send", "Button", 900, 600),
        _uia(2, "", "Edit", 100, 300),
        _uia(3, "Inbox", "Hyperlink", 20, 100),
        _uia(4, "Just a label", "Text", 20, 140),
        _uia(5, "Disabled", "Button", 300, 100, enabled=False),
        _uia(6, "", "Button", 400, 100),
        _uia(7, "Send", "Button", 900, 600),
        _uia(8, "Off screen", "Button", 5000, 100),
    ]
    controls = controls_from_nodes(nodes, SCREEN)
    assert [(c.ref, c.name, c.role) for c in controls] == [
        (1, "Inbox", "Hyperlink"),
        (2, "", "Edit"),
        (3, "Send", "Button"),
    ]
    text = render_controls(controls, SCREEN)
    assert '[3] Button "Send" box=[' in text and "[2] Edit (empty)" in text


# --------------------------------------------------------------------------- effects


def _probe(
    grey: np.ndarray | None, *, windows: tuple[tuple[int, str, str], ...] = (), front: int = 0
) -> ScreenProbe:
    title = next((t for h, _p, t in windows if h == front), "")
    return ScreenProbe(windows=windows, front_hwnd=front, front_title=title, grey=grey)


def test_effects_name_what_visibly_changed() -> None:
    flat = np.full((180, 320), 100.0, dtype=np.float32)
    menu = flat.copy()
    menu[40:100, 150:220] = 230.0
    near = describe_effect(_probe(flat), _probe(menu), point=(560.0, 330.0))
    assert near.changed is True and "area at the action changed" in near.text

    still = describe_effect(_probe(flat), _probe(flat.copy()), point=(500.0, 500.0))
    assert still.changed is False and still.text == "nothing visible changed"

    before = _probe(flat, windows=((1, "explorer.exe", "Downloads"),), front=1)
    after = _probe(flat, windows=((1, "explorer.exe", "Downloads"), (2, "msedge.exe", "YouTube")), front=2)
    opened = describe_effect(before, after)
    assert opened.changed is True and "opened msedge.exe 'YouTube'" in opened.text

    unknown = describe_effect(_probe(None), _probe(None))
    assert unknown.changed is None


# --------------------------------------------------------------------------- acting by ref


@pytest.mark.asyncio
async def test_a_ref_click_lands_on_the_control_without_grounding() -> None:
    async with Harness(locator=FakeLocator({})) as h:
        await h.orch._refresh_windows()
        h.orch._pilot_controls = [
            Control(
                ref=1,
                name="Refresh",
                role="Button",
                bounds=RectPx(x=90, y=90, width=100, height=40),
                window_hwnd=42,
                automation_id="auto1",
                label="Refresh",
            )
        ]
        h.orch._pilot_controls_hwnd = 42
        _PILOT.set(True)
        try:
            res = await h.orch._pilot_act("click", {"ref": 1})
            assert res["ok"] is True, res
            assert "effect" in res
            stale = await h.orch._pilot_act("click", {"ref": 7})
            assert stale["ok"] is False and "no control [7]" in stale["error"]
            h.orch._pilot_controls_hwnd = 77
            moved = await h.orch._pilot_act("click", {"ref": 1})
            assert moved["ok"] is False and "no longer in front" in moved["error"]
        finally:
            _PILOT.set(False)
        clicks = h.clicks()
        if clicks:
            x = (90 + 50) * 1000 / (VSCREEN.width - 1)
            assert abs(clicks[0].x_norm - x) < 2
        assert all(isinstance(a, ClickAction) or a.action != "click" for a in h.ipc.executed_actions)


# --------------------------------------------------------------------------- batches


class _Scripted:
    def __init__(self, answers: list[str]) -> None:
        self.answers = list(answers)
        self.prompts: list[str] = []

    async def __call__(self, prompt: str, image: bytes | None) -> str:
        self.prompts.append(prompt)
        return self.answers.pop(0) if self.answers else '{"status": "done", "say": "Done."}'


async def _look() -> Observation:
    return Observation(
        image_jpeg=None, layout="", front="", text="", controls='[1] Button "Go" box=[1,1,2,2]'
    )


async def _quiet(kind: str, text: str) -> None:
    return None


def test_done_with_steps_is_a_finish_request() -> None:
    d = parse_decision(
        '{"status": "done", "say": "YouTube is open", "actions": [{"tool": "click", "args": {"ref": 3}}]}'
    )
    assert d is not None and d.finish and d.status == "continue"


@pytest.mark.asyncio
async def test_a_round_whose_steps_all_visibly_worked_finishes_in_one_call() -> None:
    think = _Scripted(
        ['{"status": "done", "say": "Opened it", "actions": [{"tool": "click", "args": {"ref": 1}}]}']
    )

    async def act(tool: str, args: dict[str, Any]) -> dict[str, Any]:
        return {"ok": True, "changed": True, "effect": "opened msedge.exe 'YouTube'"}

    outcome = await TaskPilot("open it", think=think, observe=_look, act=act, tell=_quiet, settle_s=0).run()
    assert outcome.status == "done" and outcome.answer == "Opened it"
    assert len(think.prompts) == 1
    assert "CONTROLS of the front window" in think.prompts[0]


@pytest.mark.asyncio
async def test_a_step_that_changed_nothing_stops_the_round_and_blocks_the_finish() -> None:
    think = _Scripted(
        [
            '{"status": "done", "say": "Sent", "actions": [{"tool": "click", "args": {"ref": 1}}, '
            '{"tool": "type_text", "args": {"ref": 1, "text": "hi"}}]}',
            '{"status": "ask", "say": "Which one?"}',
        ]
    )
    ran: list[str] = []

    async def act(tool: str, args: dict[str, Any]) -> dict[str, Any]:
        ran.append(tool)
        return {"ok": True, "changed": False, "effect": "nothing visible changed within 0.7 s"}

    pilot = TaskPilot("send hi", think=think, observe=_look, act=act, tell=_quiet, settle_s=0, ask_wait_s=0)
    outcome = await pilot.run()
    assert ran == ["click"]
    assert outcome.status == "needs_user"
    assert any("nothing visible changed, so the steps after it were not run" in h for h in pilot.history)
    assert "effect: nothing visible changed" in think.prompts[1]


# --------------------------------------------------------------------------- voice vs executor


def test_in_executor_mode_the_voice_model_has_no_screen_input_tools() -> None:
    def names(executor: bool) -> set[str]:
        return {
            d.name or ""
            for tool in build_desktop_tools(executor=executor)
            for d in (tool.function_declarations or [])
        }

    assert names(False) >= SCREEN_INPUT_TOOLS
    assert not SCREEN_INPUT_TOOLS & names(True)
    assert {"do_task", "manage_app", "point_at", "reply"} <= names(True)
    text = live_instruction(executor=True)
    assert "You never click, type or press keys yourself" in text
    assert "`click`, `type_text`" not in text and "You do single, visible actions" not in text
    assert len(text) < 4000
    assert live_instruction(executor=False) == SYSTEM_INSTRUCTION_LIVE
