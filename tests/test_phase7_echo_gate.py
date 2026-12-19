"""Phase 7 echo-gate tests for `DuplexAudioEngine` (no audio hardware is opened)."""

from __future__ import annotations

import asyncio

import numpy as np
import pytest
import sounddevice as sd

import skyfall_brain.audio.duplex as duplex_mod
from skyfall_brain.audio.duplex import (
    OUTPUT_BYTES_PER_SECOND,
    AudioConfig,
    DuplexAudioEngine,
)
from skyfall_brain.audio.vad import (
    FRAME_BYTES,
    FRAME_SAMPLES,
    AdaptiveEnergyVadBackend,
    VoiceActivityDetector,
)


class FakeClock:
    """Deterministic monotonic clock controlled by the test."""

    def __init__(self, start: float = 100.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class FakeStream:
    """Stand-in for `sounddevice.Raw*Stream` that never touches PortAudio."""

    def __init__(self, latency: object, **kwargs: object) -> None:
        self.latency = latency
        self.kwargs = kwargs
        self.started = False
        self.closed = False

    def start(self) -> None:
        self.started = True

    def stop(self) -> None:
        self.started = False

    def close(self) -> None:
        self.closed = True


def _engine(
    clock: FakeClock,
    *,
    echo_gate: bool = True,
    echo_tail_ms: int = 320,
    playback_enabled: bool = True,
) -> DuplexAudioEngine:
    config = AudioConfig(
        enable_hardware=False,
        echo_gate=echo_gate,
        echo_tail_ms=echo_tail_ms,
        playback_enabled=playback_enabled,
    )
    return DuplexAudioEngine(
        config=config,
        vad=VoiceActivityDetector(backend=AdaptiveEnergyVadBackend(), pre_roll_frames=2, hangover_frames=2),
        clock=clock,
    )


def _tone_pcm16(amplitude: float = 0.6, freq_hz: float = 440.0) -> bytes:
    t = np.arange(FRAME_SAMPLES, dtype=np.float32) / 16_000.0
    wave = amplitude * np.sin(2.0 * np.pi * freq_hz * t)
    return np.clip(wave * 32767.0, -32768, 32767).astype(np.int16).tobytes()


def test_audio_config_phase7_defaults() -> None:
    cfg = AudioConfig()
    assert cfg.echo_gate is True
    assert cfg.echo_tail_ms == 320
    assert cfg.playback_enabled is True


def test_gate_open_before_any_playback() -> None:
    engine = _engine(FakeClock())
    assert engine.mic_uplink_open()


def test_gate_closed_while_buffered_then_tail_then_reopens() -> None:
    clock = FakeClock()
    engine = _engine(clock, echo_tail_ms=320)

    engine.enqueue_playback(b"\x01\x02" * 2400)  # 4800 bytes = 100 ms
    assert not engine.mic_uplink_open()

    # Partial pull leaves audio buffered: still closed regardless of elapsed time.
    engine.pull_playback_bytes(1920)
    clock.advance(5.0)
    assert engine.is_playing
    assert not engine.mic_uplink_open()

    # Final pull drains 2880 bytes (60 ms) which still has to play out.
    engine.pull_playback_bytes(4000)
    assert not engine.is_playing
    final_block_s = 2880 / OUTPUT_BYTES_PER_SECOND
    assert not engine.mic_uplink_open()

    clock.advance(final_block_s + 0.320 - 0.005)
    assert not engine.mic_uplink_open()

    clock.advance(0.010)
    assert engine.mic_uplink_open()


def test_gate_tail_includes_output_stream_latency(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = FakeClock()
    created: list[FakeStream] = []

    def _fake_input(**kwargs: object) -> FakeStream:
        stream = FakeStream(0.010, **kwargs)
        created.append(stream)
        return stream

    def _fake_output(**kwargs: object) -> FakeStream:
        stream = FakeStream(0.150, **kwargs)
        created.append(stream)
        return stream

    monkeypatch.setattr(sd, "RawInputStream", _fake_input)
    monkeypatch.setattr(sd, "RawOutputStream", _fake_output)

    engine = DuplexAudioEngine(
        config=AudioConfig(enable_hardware=True, echo_tail_ms=200),
        vad=VoiceActivityDetector(pre_roll_frames=2, hangover_frames=2),
        clock=clock,
    )

    async def _run() -> None:
        await engine.start()
        try:
            assert all(s.started for s in created)
            assert engine.output_latency_s == pytest.approx(0.150)

            engine.enqueue_playback(b"\x00\x01" * 960)  # exactly one 40 ms block
            engine.pull_playback_bytes(1920)
            assert not engine.is_playing

            # tail (0.2) + final block (0.04) + latency (0.15) = 0.39 s
            clock.advance(0.385)
            assert not engine.mic_uplink_open()
            clock.advance(0.010)
            assert engine.mic_uplink_open()
        finally:
            await engine.stop()

    asyncio.run(_run())
    assert all(s.closed for s in created)
    assert engine.output_latency_s == 0.0


def test_tuple_and_invalid_latency_are_normalized(monkeypatch: pytest.MonkeyPatch) -> None:
    latencies: list[object] = [(0.01, 0.08), float("nan"), -1.0, "bogus", 99.0]
    seen: list[float] = []

    for latency in latencies:
        monkeypatch.setattr(sd, "RawInputStream", lambda **kw: FakeStream(0.0, **kw))
        monkeypatch.setattr(
            sd,
            "RawOutputStream",
            lambda _lat=latency, **kw: FakeStream(_lat, **kw),
        )
        engine = DuplexAudioEngine(
            config=AudioConfig(enable_hardware=True),
            vad=VoiceActivityDetector(),
            clock=FakeClock(),
        )

        async def _run(eng: DuplexAudioEngine = engine) -> None:
            await eng.start()
            seen.append(eng.output_latency_s)
            await eng.stop()

        asyncio.run(_run())

    assert seen == [
        pytest.approx(0.08),
        0.0,
        0.0,
        0.0,
        pytest.approx(duplex_mod.MAX_OUTPUT_LATENCY_S),
    ]


def test_flush_keeps_gate_closed_for_tail() -> None:
    clock = FakeClock()
    engine = _engine(clock, echo_tail_ms=320)
    engine.enqueue_playback(b"\x01\x02" * 4800)
    assert engine.flush_playback() == 9600
    assert not engine.mic_uplink_open()
    clock.advance(0.319)
    assert not engine.mic_uplink_open()
    clock.advance(0.002)
    assert engine.mic_uplink_open()


def test_echo_gate_disabled_is_always_open() -> None:
    clock = FakeClock()
    engine = _engine(clock, echo_gate=False)
    assert engine.mic_uplink_open()
    engine.enqueue_playback(b"\x01\x02" * 4800)
    assert engine.is_playing
    assert engine.mic_uplink_open()
    engine.pull_playback_bytes(9600)
    assert engine.mic_uplink_open()


def test_playback_disabled_flushes_and_ignores_enqueue() -> None:
    clock = FakeClock()
    engine = _engine(clock)
    engine.enqueue_playback(b"\x01\x02" * 4800)
    assert engine.playback_enabled

    assert engine.set_playback_enabled(False) == 9600
    assert not engine.playback_enabled
    assert not engine.is_playing

    engine.enqueue_playback(b"\x01\x02" * 4800)
    assert engine.playback_buffered_bytes == 0
    assert engine.pull_playback_bytes(8) == b"\x00" * 8

    clock.advance(1.0)
    assert engine.mic_uplink_open()

    assert engine.set_playback_enabled(True) == 0
    engine.enqueue_playback(b"\x01\x02" * 10)
    assert engine.playback_buffered_bytes == 20


def test_config_playback_disabled_from_start() -> None:
    engine = _engine(FakeClock(), playback_enabled=False)
    engine.enqueue_playback(b"\x01\x02" * 100)
    assert engine.playback_buffered_bytes == 0
    assert engine.mic_uplink_open()


def test_speech_like_audio_during_playback_does_not_flush() -> None:
    clock = FakeClock()
    calls: list[int] = []
    engine = DuplexAudioEngine(
        config=AudioConfig(enable_hardware=False),
        vad=VoiceActivityDetector(pre_roll_frames=2, hangover_frames=2),
        on_barge_in=lambda: calls.append(1),
        clock=clock,
    )
    engine.enqueue_playback(b"\x01\x02" * 4800)
    for _ in range(3):
        engine.feed_input_frame(b"\x00" * FRAME_BYTES)
    for _ in range(8):
        engine.feed_input_frame(_tone_pcm16())
    assert engine.playback_buffered_bytes == 9600
    assert calls == []
    assert not engine.mic_uplink_open()


def test_flush_after_partial_pull_keeps_device_block_in_echo_tail() -> None:
    clock = FakeClock()
    engine = _engine(clock, echo_tail_ms=100)
    engine.enqueue_playback(bytes(3840))
    engine.pull_playback_bytes(1920)
    assert engine.flush_playback() == 1920
    clock.advance(0.125)
    assert not engine.mic_uplink_open()
    clock.advance(0.016)
    assert engine.mic_uplink_open()


@pytest.mark.asyncio
async def test_delayed_consumer_cannot_replay_buffered_echo() -> None:
    clock = FakeClock()
    engine = _engine(clock)
    engine.enqueue_playback(bytes(1920))
    engine.feed_input_frame(_tone_pcm16())
    engine.pull_playback_bytes(1920)
    engine.feed_input_frame(_tone_pcm16())
    clock.advance(0.4)
    assert engine.mic_uplink_open()
    new_frame = _tone_pcm16(freq_hz=300)
    engine.feed_input_frame(new_frame)
    stream = engine.iter_raw_frames()
    async with asyncio.timeout(1):
        assert await anext(stream) == b""
        assert await anext(stream) == b""
        assert await anext(stream) == new_frame
        assert (await engine.next_speech_decision()).emit_chunks == (new_frame,)


@pytest.mark.asyncio
async def test_disarm_discards_pending_and_in_flight_microphone_frames() -> None:
    engine = _engine(FakeClock())
    await engine.start()
    try:
        engine.feed_input_frame(bytes(FRAME_BYTES))
        await asyncio.sleep(0)
        engine.feed_input_frame(_tone_pcm16())
        engine.set_capture_enabled(False)
        assert not engine.mic_uplink_open()
        assert not engine.feed_input_frame(_tone_pcm16()).emit_chunks
        engine.set_capture_enabled(True)
        new_frame = _tone_pcm16(freq_hz=300)
        engine.feed_input_frame(new_frame)
        async with asyncio.timeout(1):
            assert await anext(engine.iter_raw_frames()) == new_frame
            assert (await engine.next_speech_decision()).emit_chunks == (new_frame,)
    finally:
        await engine.stop()


@pytest.mark.asyncio
async def test_failed_output_start_closes_both_streams(monkeypatch: pytest.MonkeyPatch) -> None:
    class FailingStream(FakeStream):
        def start(self) -> None:
            raise RuntimeError("no audio output")

    mic = FakeStream(0.01)
    speaker = FailingStream(0.01)
    monkeypatch.setattr(sd, "RawInputStream", lambda **kw: mic)
    monkeypatch.setattr(sd, "RawOutputStream", lambda **kw: speaker)
    engine = DuplexAudioEngine()
    with pytest.raises(RuntimeError, match="no audio output"):
        await engine.start()
    assert mic.closed and speaker.closed
    assert not mic.started
