"""Tests for `VoiceActivityDetector` and `DuplexAudioEngine` barge-in behavior."""

from __future__ import annotations

import numpy as np

from skyfall_brain.audio.duplex import AudioConfig, DuplexAudioEngine
from skyfall_brain.audio.vad import FRAME_BYTES, FRAME_SAMPLES, VoiceActivityDetector


def _silence_pcm16() -> bytes:
    return b"\x00" * FRAME_BYTES


def _tone_pcm16(amplitude: float = 0.35, freq_hz: float = 440.0) -> bytes:
    t = np.arange(FRAME_SAMPLES, dtype=np.float32) / 16_000.0
    wave = amplitude * np.sin(2.0 * np.pi * freq_hz * t)
    pcm = np.clip(wave * 32767.0, -32768, 32767).astype(np.int16)
    return pcm.tobytes()


def test_vad_preroll_and_hangover_lifecycle() -> None:
    vad = VoiceActivityDetector(pre_roll_frames=3, hangover_frames=3)
    for _ in range(5):
        d = vad.process_pcm16(_silence_pcm16())
        assert not d.is_speech
        assert d.emit_chunks == ()

    started = False
    for _ in range(4):
        d = vad.process_pcm16(_tone_pcm16())
        if d.speech_started:
            started = True
            # Pre-roll (3 frames) + current frame = 4 frames emitted on speech start.
            assert len(d.emit_chunks) == 4
            break
    assert started

    ended = False
    for _ in range(8):
        d = vad.process_pcm16(_silence_pcm16())
        if d.speech_ended:
            ended = True
            break
    assert ended
    assert not vad.in_speech


def test_duplex_vad_speech_during_playback_does_not_flush() -> None:
    barge_in_calls = 0

    def _on_barge_in() -> None:
        nonlocal barge_in_calls
        barge_in_calls += 1

    engine = DuplexAudioEngine(
        config=AudioConfig(enable_hardware=False),
        vad=VoiceActivityDetector(pre_roll_frames=2, hangover_frames=2),
        on_barge_in=_on_barge_in,
    )

    # Queue 24 kHz model speech audio and confirm playback buffer holds it.
    engine.enqueue_playback(b"\x01\x02" * 4800)
    assert engine.is_playing
    assert engine.playback_buffered_bytes == 9600

    # Prime noise floor with silence.
    for _ in range(3):
        engine.feed_input_frame(_silence_pcm16())

    # Loud speech-like input (e.g. speaker echo) is detected by the VAD but must no
    # longer flush playback or fire the barge-in callback.
    started = False
    for _ in range(5):
        decision = engine.feed_input_frame(_tone_pcm16(amplitude=0.6))
        started = started or decision.speech_started

    assert started
    assert engine.is_playing
    assert engine.playback_buffered_bytes == 9600
    assert barge_in_calls == 0
    assert not engine.mic_uplink_open()


def test_duplex_explicit_barge_in_flushes_and_notifies() -> None:
    barge_in_calls = 0

    def _on_barge_in() -> None:
        nonlocal barge_in_calls
        barge_in_calls += 1

    engine = DuplexAudioEngine(
        config=AudioConfig(enable_hardware=False),
        vad=VoiceActivityDetector(pre_roll_frames=2, hangover_frames=2),
        on_barge_in=_on_barge_in,
    )
    engine.enqueue_playback(b"\x01\x02" * 4800)

    assert engine.barge_in() == 9600
    assert not engine.is_playing
    assert engine.playback_buffered_bytes == 0
    assert barge_in_calls == 1
