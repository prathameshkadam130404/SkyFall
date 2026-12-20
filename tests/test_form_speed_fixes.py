"""Speed and form fixes from the 2026-12-19 DaVinci form session.

- A slow or queueing model loses the race once and then goes to the back, so later steps do not
  wait the hedge time for it again.
- The task agent sees what each field holds, and `fill` replaces field text.
- Plain typing and clicks into fields skip the visual-change wait.
- A task that only opens an app that just failed as "not installed" is refused.

Pure logic only: no real input reaches the desktop.
"""

from __future__ import annotations

import asyncio
from typing import Any

from skyfall_brain.orchestrator import _needs_visual_check, missing_app_in
from skyfall_brain.os_control.grounding_lanes import ResolvedPoint
from skyfall_brain.os_control.screen_model import controls_from_nodes, render_controls
from skyfall_brain.proto import RectPx, UiaNode
from skyfall_brain.providers.quota_ledger import QuotaLedger
from skyfall_brain.providers.reasoner import Reasoner
from skyfall_brain.task_pilot import describe_step, parse_decision, step_is_complete

SCREEN = RectPx(x=0, y=0, width=1920, height=1080)


class _Resp:
    def __init__(self, text: str) -> None:
        self.text = text
        self.usage_metadata = None


class _Models:
    def __init__(self, delays: dict[str, float]) -> None:
        self.delays = delays
        self.calls: list[str] = []

    async def generate_content(self, *, model: str, contents: Any, config: Any) -> _Resp:
        self.calls.append(model)
        await asyncio.sleep(self.delays[model])
        return _Resp(f"answer from {model}")


class _Client:
    def __init__(self, models: _Models) -> None:
        class _Aio:
            pass

        self.aio = _Aio()
        self.aio.models = models  # type: ignore[attr-defined]


def test_a_model_that_loses_the_race_goes_to_the_back() -> None:
    models = _Models({"slow": 5.0, "fast": 0.01})
    reasoner = Reasoner(
        _Client(models),  # type: ignore[arg-type]
        ["slow", "fast"],
        ledger=QuotaLedger(path=None),
        hedge_s=0.05,
    )

    async def run() -> tuple[str, str]:
        first = await reasoner("look", None)
        second = await reasoner("look again", None)
        return first, second

    first, second = asyncio.run(run())
    assert first == "answer from fast"
    assert second == "answer from fast"
    # The second call started with the fast model: the slow one was not waited for again.
    assert models.calls == ["slow", "fast", "fast"]


def _field(name: str, value: str | None, *, role: str = "Edit", y: int = 100) -> UiaNode:
    return UiaNode(
        id=y,
        name=name,
        automation_id="",
        control_type=role,
        bounds=RectPx(x=100, y=y, width=300, height=30),
        is_enabled=True,
        value=value,
    )


def test_the_control_list_shows_what_each_field_holds() -> None:
    controls = controls_from_nodes(
        [_field("First Name*", "Ada", y=100), _field("Last Name*", "", y=200)], SCREEN
    )
    text = render_controls(controls, SCREEN)
    assert 'Edit "First Name*"' in text and 'value="Ada"' in text
    assert 'value=""' in text
    assert controls[0].node is not None


def test_a_field_without_a_reported_value_shows_none() -> None:
    controls = controls_from_nodes([_field("Search", None)], SCREEN)
    assert "value=" not in render_controls(controls, SCREEN)


def test_fill_steps_parse_and_describe() -> None:
    decision = parse_decision(
        '{"thought": "form", "status": "continue", "actions": [{"tool": "fill", "args": '
        '{"fields": [{"ref": 3, "value": "Ada"}, {"ref": 4, "value": "Lovelace"}]}}]}'
    )
    assert decision is not None and decision.actions[0].tool == "fill"
    assert describe_step(decision.actions[0]) == "fill [3]='Ada', [4]='Lovelace'"


def test_a_fill_without_refs_is_incomplete() -> None:
    from skyfall_brain.task_pilot import PilotStep

    assert not step_is_complete(PilotStep("fill", {"fields": [{"value": "Ada"}]}))
    assert not step_is_complete(PilotStep("fill", {"fields": []}))


def _point(role: str) -> ResolvedPoint:
    return ResolvedPoint(
        x_norm=500.0,
        y_norm=500.0,
        radius_px=10,
        source="local_uia",
        elapsed_ms=0.0,
        control_type=role,
    )


def test_quiet_steps_skip_the_visual_wait() -> None:
    assert not _needs_visual_check("type_text", {"text": "Ada"})
    assert _needs_visual_check("type_text", {"text": "Ada", "press_enter": True})
    assert not _needs_visual_check("click", {"_point": _point("Edit")})
    assert _needs_visual_check("click", {"_point": _point("Button")})
    assert _needs_visual_check("click", {"_point": _point("Edit"), "count": 2})
    assert _needs_visual_check("click", {"target": "Send"})
    assert _needs_visual_check("press_keys", {"keys": ["ENTER"]})


def test_opening_an_app_that_is_not_installed_is_not_retried_as_a_task() -> None:
    missing = {"davinci resolve": 100.0}
    assert missing_app_in("Open DaVinci Resolve", missing, 110.0) == "davinci resolve"
    assert missing_app_in("Download DaVinci Resolve from the website", missing, 110.0) is None
    assert missing_app_in("Open Blender", missing, 110.0) is None


def test_the_not_installed_memory_expires() -> None:
    missing = {"davinci resolve": 100.0}
    assert missing_app_in("Open DaVinci Resolve", missing, 100.0 + 10_000) is None
    assert missing == {}


class _FirstSlow(_Models):
    """The first request to the only model hangs; a resend answers at once."""

    async def generate_content(self, *, model: str, **_: object) -> object:
        self.calls.append(model)
        if len(self.calls) == 1:
            await asyncio.sleep(5.0)
        return _Resp(f"answer from {model}")


def test_a_stuck_request_to_the_only_model_is_resent() -> None:
    models = _FirstSlow({"only": 0.0})
    reasoner = Reasoner(
        _Client(models),  # type: ignore[arg-type]
        ["only"],
        ledger=QuotaLedger(path=None),
        hedge_s=0.05,
    )
    assert asyncio.run(reasoner("look", None)) == "answer from only"
    assert models.calls == ["only", "only"]


def test_backup_timing_follows_recent_answer_times() -> None:
    reasoner = Reasoner(None, ["m"], ledger=QuotaLedger(path=None), hedge_s=5.0)
    assert reasoner.hedge_after_s == 5.0
    reasoner._recent_ms.extend([1000, 1100, 900])
    assert abs(reasoner.hedge_after_s - 1.8) < 1e-9
    reasoner._recent_ms.extend([100, 100, 100, 100])
    assert reasoner.hedge_after_s == 1.5
