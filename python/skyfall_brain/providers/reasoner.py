"""One reasoning call (thinking on) with model fallback, for SkyFall's task agent.

The quick-check and creative paths ask for as little thinking as possible, for speed. The task
agent needs the opposite: it must understand a screen and plan, so its model thinks. Models that
are cooling down in the quota ledger are skipped; a model that errors or is too slow is recorded
and the next one is tried.
"""

from __future__ import annotations

import asyncio
import statistics
import time
from collections import deque
from collections.abc import Sequence

from google import genai
from google.genai import types

from skyfall_brain.providers.quota_ledger import QuotaLedger, shared_ledger

DEFAULT_TIMEOUT_S = 30.0
DEFAULT_HEDGE_S = 5.0
MIN_HEDGE_S = 1.5
HEDGE_FACTOR = 1.8
"""The backup request starts at HEDGE_FACTOR x the median of recent answer times (never sooner
than MIN_HEDGE_S, never later than `hedge_s`): a stuck request is raced in about two normal
answer times instead of waiting out a fixed delay."""
RECENT_KEPT = 12
"""A good decision takes the best model about 2-4 s; past this the next model races it."""
DEMOTE_S = 300.0
"""A model that lost a race to a later one (slow or queueing) goes to the back for this long, so
every following step does not wait the hedge time for it again."""


def thinking_variants(level: str) -> list[types.ThinkingConfig | None]:
    """Ways to ask for `level` thinking; model families accept different fields."""
    budget = {"minimal": 0, "low": 1024, "medium": 4096, "high": 12288}.get(level, 1024)
    return [
        types.ThinkingConfig(thinking_level=level),  # type: ignore[arg-type]
        types.ThinkingConfig(thinking_budget=budget),
        None,
    ]


class Reasoner:
    """`await reasoner(prompt, image_jpeg)` -> the first model's text answer."""

    def __init__(
        self,
        client: genai.Client | None,
        models: Sequence[str],
        *,
        level: str = "low",
        ledger: QuotaLedger | None = None,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        hedge_s: float = DEFAULT_HEDGE_S,
    ) -> None:
        self._client = client
        self._models = [m for m in dict.fromkeys(models) if m]
        self._level = level
        self._ledger = ledger if ledger is not None else shared_ledger()
        self._timeout_s = timeout_s
        self._hedge_s = max(0.5, hedge_s)
        self._recent_ms: deque[int] = deque(maxlen=RECENT_KEPT)
        self._variant: dict[str, int] = {}
        self._demoted_until: dict[str, float] = {}
        self._usage: dict[str, dict[str, int]] = {}
        self.last_model = ""
        self.last_ms = 0
        """Wall time of the last successful call, from the first request to the answer."""
        self.last_usage: dict[str, int] = {}
        """Token counts of the last answer: prompt, output, thoughts."""

    @property
    def available(self) -> bool:
        return self._client is not None and bool(self._ledger.filter(self._models))

    @property
    def level(self) -> str:
        return self._level

    @level.setter
    def level(self, value: str) -> None:
        self._level = value

    @property
    def hedge_after_s(self) -> float:
        """When the backup request starts, from how fast recent answers came."""
        if len(self._recent_ms) < 3:
            return self._hedge_s
        typical = statistics.median(self._recent_ms) / 1000
        return min(self._hedge_s, max(MIN_HEDGE_S, typical * HEDGE_FACTOR))

    async def __call__(self, prompt: str, image_jpeg: bytes | None) -> str:
        """The first usable answer. The best model starts first; if it has not answered after
        `hedge_s`, the next one starts too and whichever answers first wins. A model that fails
        hands over to the next at once."""
        if self._client is None:
            raise RuntimeError("No model client for reasoning")
        parts: list[types.Part] = []
        if image_jpeg:
            parts.append(types.Part.from_bytes(data=image_jpeg, mime_type="image/jpeg"))
        parts.append(types.Part.from_text(text=prompt))
        contents = types.Content(role="user", parts=parts)
        now = time.monotonic()
        allowed = list(self._ledger.filter(self._models))
        queue = [m for m in allowed if self._demoted_until.get(m, 0.0) <= now]
        queue += [m for m in allowed if m not in queue]
        errors: list[str] = []
        running: dict[asyncio.Task[str], str] = {}
        started_order: list[str] = []

        def start_next() -> None:
            if queue:
                model = queue.pop(0)
                started_order.append(model)
                running[asyncio.create_task(self._timed(model, contents))] = model

        started = time.monotonic()
        start_next()
        # With one model left, a stuck request is raced once by the same request sent again:
        # most slow answers are one slow server, not a slow model.
        resent = False
        try:
            while running:
                can_race = bool(queue) or not resent
                done, _ = await asyncio.wait(
                    running,
                    timeout=self.hedge_after_s if can_race else None,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if not done:
                    if queue:
                        start_next()  # the leader is slow: let the next model race it
                    else:
                        resent = True
                        leader = started_order[0]
                        started_order.append(leader)
                        running[asyncio.create_task(self._timed(leader, contents))] = leader
                    continue
                for task in done:
                    model = running.pop(task)
                    exc = task.exception()
                    text = "" if exc is not None else task.result()
                    if exc is None and text.strip():
                        for slower in running.values():
                            if started_order.index(slower) < started_order.index(model):
                                # Started earlier and still thinking: it lost the race.
                                self._demoted_until[slower] = time.monotonic() + DEMOTE_S
                        self._demoted_until.pop(model, None)
                        self._ledger.record_ok(model)
                        self.last_model = model
                        self.last_ms = round((time.monotonic() - started) * 1000)
                        self._recent_ms.append(self.last_ms)
                        self.last_usage = self._usage.pop(model, {})
                        return text
                    if isinstance(exc, TimeoutError):
                        errors.append(f"{model}: slower than {self._timeout_s:.0f} s")
                    elif exc is not None:
                        self._ledger.record_error(model, str(exc))
                        errors.append(f"{model}: {type(exc).__name__}")
                    else:
                        errors.append(f"{model}: empty answer")
                    if not running:
                        start_next()
        finally:
            for task in running:
                task.cancel()
            await asyncio.gather(*running, return_exceptions=True)
        raise RuntimeError("; ".join(errors) or "No reasoning model is available")

    async def _timed(self, model: str, contents: types.Content) -> str:
        return await asyncio.wait_for(self._one(model, contents), timeout=self._timeout_s)

    async def _one(self, model: str, contents: types.Content) -> str:
        assert self._client is not None
        variants = thinking_variants(self._level)
        last: Exception | None = None
        for index in range(self._variant.get(model, 0), len(variants)):
            config = types.GenerateContentConfig(temperature=0.2, thinking_config=variants[index])
            try:
                response = await self._client.aio.models.generate_content(
                    model=model, contents=contents, config=config
                )
            except Exception as exc:
                text = str(exc)
                if "400" in text[:40] and "INVALID_ARGUMENT" in text and index + 1 < len(variants):
                    last = exc
                    continue
                raise
            self._variant[model] = index
            meta = response.usage_metadata
            self._usage[model] = {
                "prompt": int(getattr(meta, "prompt_token_count", 0) or 0),
                "output": int(getattr(meta, "candidates_token_count", 0) or 0),
                "thoughts": int(getattr(meta, "thoughts_token_count", 0) or 0),
            }
            return response.text or ""
        raise last if last is not None else RuntimeError("no thinking setting accepted")
