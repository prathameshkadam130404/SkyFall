"""The quick-check model skips models that are out of quota, at startup and on every call."""

from __future__ import annotations

from typing import Any

import pytest

from skyfall_brain.proto import ClickAction, MouseButton
from skyfall_brain.providers.gemini_live import create_tier2_safety_verifier, resolve_models
from skyfall_brain.providers.quota_ledger import QuotaLedger
from skyfall_brain.safety.policy_guard import PolicyVerdict


class _Model:
    def __init__(self, name: str, actions: list[str]) -> None:
        self.name = f"models/{name}"
        self.supported_actions = actions


class _Resp:
    def __init__(self, text: str) -> None:
        self.text = text


class _Models:
    def __init__(self, listed: list[_Model], failing: dict[str, str], reply: str = "OK") -> None:
        self.listed = listed
        self.failing = failing
        self.reply = reply
        self.calls: list[str] = []

    async def list(self) -> Any:
        async def gen() -> Any:
            for m in self.listed:
                yield m

        return gen()

    async def generate_content(self, *, model: str, contents: Any, config: Any) -> _Resp:
        self.calls.append(model)
        if model in self.failing:
            raise RuntimeError(self.failing[model])
        return _Resp(self.reply)


class _Client:
    def __init__(self, models: _Models) -> None:
        class _Aio:
            pass

        self.aio = _Aio()
        self.aio.models = models  # type: ignore[attr-defined]


def _catalog(failing: dict[str, str], reply: str = "OK") -> _Models:
    gen = ["generateContent"]
    return _Models(
        [
            _Model("gemini-4-live", ["bidiGenerateContent"]),
            _Model("gemini-4-hydrogen", gen),
            _Model("gemini-3.8-flash", gen),
            _Model("gemini-3.1-flash-lite", gen),
        ],
        failing,
        reply,
    )


QUOTA = "429 RESOURCE_EXHAUSTED. Quota exceeded. retryDelay: '3000s'"


@pytest.mark.asyncio
async def test_startup_skips_a_gate_model_whose_quota_ran_out() -> None:
    ledger = QuotaLedger(path=None)
    models = _catalog({"gemini-4-hydrogen": QUOTA, "gemini-3.8-flash": QUOTA})
    resolved = await resolve_models(_Client(models), ledger=ledger, probe=True)  # type: ignore[arg-type]
    assert resolved.fast_gate_model == "gemini-3.1-flash-lite"
    assert not ledger.available("gemini-4-hydrogen") and ledger.wait_s("gemini-4-hydrogen") > 2900
    # Next start: the record already knows, so the exhausted models are not even asked.
    models.calls.clear()
    again = await resolve_models(_Client(models), ledger=ledger, probe=True)  # type: ignore[arg-type]
    assert again.fast_gate_model == "gemini-3.1-flash-lite" and models.calls == ["gemini-3.1-flash-lite"]


@pytest.mark.asyncio
async def test_without_a_probe_the_record_alone_decides() -> None:
    ledger = QuotaLedger(path=None)
    ledger.record_exhausted("gemini-4-hydrogen")
    models = _catalog({})
    resolved = await resolve_models(_Client(models), ledger=ledger)  # type: ignore[arg-type]
    assert resolved.fast_gate_model == "gemini-3.8-flash" and models.calls == []


@pytest.mark.asyncio
async def test_safety_check_skips_exhausted_models_after_one_failure() -> None:
    ledger = QuotaLedger(path=None)
    models = _catalog({"gemini-4-hydrogen": QUOTA}, reply='{"verdict": "allow", "reason": "fine"}')
    verify = create_tier2_safety_verifier(
        _Client(models),  # type: ignore[arg-type]
        model_id="gemini-4-hydrogen",
        fallback_models=("gemini-3.1-flash-lite",),
        ledger=ledger,
    )
    action = ClickAction(x_norm=0.5, y_norm=0.5, button=MouseButton.LEFT, count=1)
    first = await verify("rules", action, None)
    second = await verify("rules", action, None)
    assert first.verdict == second.verdict == PolicyVerdict.ALLOW
    assert models.calls == ["gemini-4-hydrogen", "gemini-3.1-flash-lite", "gemini-3.1-flash-lite"]
