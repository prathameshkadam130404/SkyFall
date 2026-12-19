"""Probe whether the configured Gemini Live model accepts TEXT response modality.

Opens a TEXT-modality session, sends one text turn, then repeats with AUDIO for comparison.
Uses no microphone, screen capture or input devices, and never prints the API key.
Exit code 0 when at least one modality completes a turn.
"""

from __future__ import annotations

import asyncio
import sys
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

from google import genai

from skyfall_brain.__main__ import build_live_session
from skyfall_brain.config import SkyFallConfig, load_config
from skyfall_brain.providers.gemini_live import (
    LiveOutputTranscriptEvent,
    LiveResumptionState,
    LiveServerEvent,
    LiveTextEvent,
    LiveTurnCompleteEvent,
    LiveUsageEvent,
    ResolvedModels,
    create_genai_client,
    resolve_models,
)

PROMPT = "Reply with the single word OK."
TURN_TIMEOUT_S = 30.0


@dataclass(slots=True)
class ProbeResult:
    """Outcome of one probe run."""

    requested: str
    ok: bool = False
    model: str = ""
    text_mode: bool = False
    first_chunk_ms: float | None = None
    complete_ms: float | None = None
    reply: str = ""
    usage: dict[str, int] = field(default_factory=dict)
    error: str = ""


async def _run_turn(events: AsyncIterator[LiveServerEvent], started: float, result: ProbeResult) -> None:
    async for event in events:
        now = (time.perf_counter() - started) * 1000.0
        if isinstance(event, LiveTextEvent | LiveOutputTranscriptEvent):
            if result.first_chunk_ms is None:
                result.first_chunk_ms = now
            result.reply += event.text
        elif isinstance(event, LiveUsageEvent):
            result.usage.update(event.counters)
        elif isinstance(event, LiveTurnCompleteEvent):
            result.complete_ms = now
            return


async def probe(
    cfg: SkyFallConfig,
    client: genai.Client,
    resolved: ResolvedModels,
    *,
    text_replies: bool,
    label: str,
) -> ProbeResult:
    """Run one probe turn in the requested modality (the session may fall back to AUDIO)."""
    result = ProbeResult(requested=label)
    session = build_live_session(
        cfg, client, resolved, resumption=LiveResumptionState(), text_replies=text_replies
    )
    try:
        async with session:
            result.model = session.model_id
            result.text_mode = session.text_mode
            started = time.perf_counter()
            await session.send_user_text(PROMPT)
            await asyncio.wait_for(_run_turn(session.iter_events(), started, result), TURN_TIMEOUT_S)
    except Exception as exc:
        result.error = f"{type(exc).__name__}: {exc}"
    result.ok = result.complete_ms is not None
    return result


def _fmt(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.0f} ms"


def _print(result: ProbeResult) -> None:
    print(f"[{result.requested}] ok={result.ok}")
    print(f"  chosen model     : {result.model or 'n/a'}")
    print(f"  text_mode        : {result.text_mode}")
    print(f"  first text chunk : {_fmt(result.first_chunk_ms)}")
    print(f"  turn complete    : {_fmt(result.complete_ms)}")
    print(f"  reply            : {result.reply.strip()!r}")
    print(f"  usage            : {result.usage}")
    if result.error:
        print(f"  error            : {result.error[:300]}")


async def main() -> int:
    cfg = load_config()
    client = create_genai_client()
    resolved = await resolve_models(
        client,
        preferred_live=cfg.models.live_stream_model,
        preferred_gate=cfg.models.fast_gate_model,
        fallback_gate=cfg.models.fast_gate_fallback,
    )
    print(f"configured live model: {resolved.live_model}")
    text = await probe(cfg, client, resolved, text_replies=True, label="TEXT requested")
    _print(text)
    audio = await probe(cfg, client, resolved, text_replies=False, label="AUDIO fallback")
    _print(audio)
    return 0 if (text.ok or audio.ok) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
