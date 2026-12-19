"""Speed pass from the 17:54 run: quick thinking unless a step failed, scroll without grounding."""

from __future__ import annotations

from typing import Any

import pytest

from skyfall_brain.providers.reasoner import Reasoner
from skyfall_brain.task_pilot import TaskPilot
from test_executor_redesign import _look, _quiet


@pytest.mark.asyncio
async def test_rounds_think_quickly_until_a_step_fails() -> None:
    answers = [
        '{"status": "working", "actions": [{"tool": "click", "args": {"ref": 1}}]}',
        '{"status": "working", "actions": [{"tool": "click", "args": {"ref": 1}}]}',
        '{"status": "done", "say": "Done."}',
    ]
    careful_seen: list[bool] = []
    pilot: TaskPilot

    async def think(prompt: str, image: bytes | None) -> str:
        careful_seen.append(pilot.careful)
        return answers.pop(0) if answers else '{"status": "done", "say": "Done."}'

    results = [{"ok": False, "error": "missed"}, {"ok": True, "changed": True, "effect": "ok"}]

    async def act(tool: str, args: dict[str, Any]) -> dict[str, Any]:
        return results.pop(0) if results else {"ok": True, "changed": True}

    pilot = TaskPilot("press go", think=think, observe=_look, act=act, tell=_quiet, settle_s=0)
    await pilot.run()
    # Round 1 quick; after its failed step round 2 thinks carefully; then quick again.
    assert careful_seen[:3] == [False, True, False]


def test_the_reasoner_level_can_change_between_calls() -> None:
    reasoner = Reasoner(None, ["m"], level="low")
    reasoner.level = "minimal"
    assert reasoner.level == "minimal"
