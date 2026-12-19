"""On-device fast path: simple reversible commands run as soon as the user stops speaking, and the
cloud model's copy of the same words does not run them a second time."""

from __future__ import annotations

import asyncio
import time
from typing import Any

import numpy as np
import pytest

from skyfall_brain import freefall_instant
from skyfall_brain.audio.fast_speech import QUIET_FRAMES, SpeechGate
from skyfall_brain.orchestrator import _instant_reversible
from skyfall_brain.providers.gemini_live import LiveToolCall
from test_phase7_live_orchestrator import Harness


def _heard(words: str) -> LiveToolCall:
    call = freefall_instant.match(words, now=time.monotonic())
    assert call is not None, words
    return call


@pytest.mark.parametrize(
    "words", ["scroll down", "scroll up a lot", "page down", "next tab", "previous tab", "zoom in"]
)
def test_view_only_commands_count_as_reversible(words: str) -> None:
    assert _instant_reversible(_heard(words))


@pytest.mark.parametrize(
    "words", ["open zen", "list windows", "switch to tab inbox", "highlight the save button"]
)
def test_commands_that_open_or_change_things_do_not(words: str) -> None:
    assert not _instant_reversible(_heard(words))


def test_the_speech_gate_tells_a_pause_from_the_length_cap() -> None:
    gate = SpeechGate()
    loud, quiet = (b"\xff\x3f" * 160), (b"\x00\x00" * 160)
    gate.feed(loud)
    ends = [gate.feed(quiet)[1] for _ in range(QUIET_FRAMES)]
    assert ends[-1] and gate.silent_end


async def test_cloud_copy_of_a_command_run_on_device_is_ignored() -> None:
    async with Harness() as h:
        orch = h.orch
        command = _heard("scroll down")
        orch._local_claim = (time.monotonic() + 4, "scroll down", command)
        assert orch._claim_holds("Scroll", False)
        assert orch._claim_holds(" down.", False)
        assert orch._claim_holds("", True)
        assert orch._local_claim is None


async def test_a_longer_request_releases_the_claim() -> None:
    async with Harness() as h:
        orch = h.orch
        orch._local_claim = (time.monotonic() + 4, "scroll down", _heard("scroll down"))
        assert orch._claim_holds("Scroll down", False)
        assert not orch._claim_holds(" and open the first video", False)
        assert orch._local_claim is None


async def test_on_device_command_runs_after_the_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    async with Harness() as h:
        orch = h.orch
        ran: list[LiveToolCall] = []

        async def run(call: LiveToolCall, revision: int) -> None:
            ran.append(call)

        monkeypatch.setattr(orch, "_run_instant", run)
        orch._config.voice.endpoint_ms = 200
        orch._speech_end_at = time.monotonic()
        orch._schedule_local_command(_heard("scroll down"), "scroll down", orch.control.revision)
        await asyncio.sleep(0.15)
        assert ran and ran[0].name == "scroll"
        assert orch._local_turn and orch._local_claim is not None


async def test_speaking_again_during_the_pause_cancels_it(monkeypatch: pytest.MonkeyPatch) -> None:
    async with Harness() as h:
        orch = h.orch
        ran: list[Any] = []

        async def run(call: LiveToolCall, revision: int) -> None:
            ran.append(call)

        monkeypatch.setattr(orch, "_run_instant", run)
        orch._config.voice.endpoint_ms = 300
        orch._schedule_local_command(_heard("scroll down"), "scroll down", orch.control.revision)
        orch._onset_at = time.monotonic() + 0.01  # the user started speaking again
        await asyncio.sleep(0.3)
        assert not ran and not orch._local_turn


# --------------------------------------------------------------------------- Smart Turn


def test_whisper_features_have_the_shape_and_range_the_model_expects() -> None:
    from skyfall_brain.audio import smart_turn

    tone = (np.sin(np.arange(16_000) * 2 * np.pi * 440 / 16_000) * 8000).astype("<i2").tobytes()
    feats = smart_turn.features(smart_turn.last_window(tone))
    assert feats.shape == (1, 80, 800) and feats.dtype == np.float32
    assert feats.max() <= 2.5 and feats.max() - feats.min() <= 2.0 + 1e-6  # 8 dB-decades floor, /4
    bank = smart_turn.mel_filters()
    assert bank.shape == (201, 80) and (bank >= 0).all() and (bank.sum(axis=0) > 0).all()


def test_smart_turn_only_runs_when_the_model_and_decoder_are_there(monkeypatch: pytest.MonkeyPatch) -> None:
    from pathlib import Path

    from skyfall_brain.audio import smart_turn
    from skyfall_brain.config import VoiceConfig

    voice = VoiceConfig(local_previews=True, endpoint_ms=400, smart_turn_fallback_ms=700)
    monkeypatch.setattr(smart_turn, "MODEL", Path("missing.onnx"))
    assert not smart_turn.active(voice) and smart_turn.turn_silence_ms(voice) == 400
    assert smart_turn.SmartTurn.load(Path("missing.onnx")) is None


@pytest.mark.skipif(
    not __import__("skyfall_brain.audio.smart_turn", fromlist=["MODEL"]).MODEL.is_file(),
    reason="Smart Turn model not downloaded",
)
def test_the_downloaded_model_answers_quickly() -> None:
    from skyfall_brain.audio.smart_turn import SmartTurn

    model = SmartTurn.load()
    assert model is not None
    quiet = b"\x00\x00" * 16_000
    started = time.monotonic()
    chance = model.probability(quiet)
    assert 0.0 <= chance <= 1.0 and time.monotonic() - started < 2.0


class _Verdict:
    def __init__(self, chance: float) -> None:
        self.chance = chance

    def probability(self, pcm16: bytes) -> float:
        return self.chance


async def test_a_finished_sentence_holds_the_uplink_and_a_pause_does_not() -> None:
    async with Harness() as h:
        orch = h.orch
        orch._speech_end_at = time.monotonic()
        assert not await orch._judge_turn(_Verdict(0.4), b"")  # type: ignore[arg-type]
        assert not orch._uplink_hold
        assert await orch._judge_turn(_Verdict(0.95), b"")  # type: ignore[arg-type]
        assert orch._uplink_hold


async def test_held_uplink_ends_the_cloud_turn_once_and_keeps_the_next_words() -> None:
    async with Harness() as h:
        quiet, loud = b"\x00\x00" * 160, b"\xff\x3f" * 160

        async def feed(frame: bytes, n: int) -> None:
            for _ in range(n):
                h.audio.frames.put_nowait(frame)
            await asyncio.sleep(0.05)

        await feed(quiet, 4)
        sent, ends = h.live.audio_sent, h.live.stream_ends
        assert sent > 0
        h.orch._uplink_hold = True
        await feed(quiet, 10)
        assert h.live.stream_ends == ends + 1 and h.live.audio_sent == sent
        await feed(loud, 3)
        assert not h.orch._uplink_hold and h.live.audio_sent > sent
