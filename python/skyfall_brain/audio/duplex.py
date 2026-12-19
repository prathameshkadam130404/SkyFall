"""Full-duplex 16 kHz input / 24 kHz output audio engine with a playback echo gate.

Barge-in during spoken replies is driven only by explicit signals (hotkey, overlay
PanelStop, or the Live server's ``interrupted`` event) via `DuplexAudioEngine.barge_in`
or `flush_playback`. The local VAD no longer flushes playback on its own, because
speaker echo picked up by the microphone made it self-trigger.

Instead, `mic_uplink_open` reports whether microphone audio may be uplinked: it stays
closed while model audio is buffered and for ``echo_tail_ms`` plus the output stream's
reported latency after the speaker ring drains (the real end of audible playback).
"""

from __future__ import annotations

import asyncio
import contextlib
import math
import threading
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Any

import sounddevice as sd

from skyfall_brain.audio.vad import (
    FRAME_BYTES,
    FRAME_SAMPLES,
    INPUT_SAMPLE_RATE,
    OUTPUT_SAMPLE_RATE,
    VadDecision,
    VoiceActivityDetector,
)

OUTPUT_BLOCK_SAMPLES: int = 960  # 40 ms @ 24 kHz
OUTPUT_BYTES_PER_SECOND: int = OUTPUT_SAMPLE_RATE * 2  # int16 mono
MAX_PLAYBACK_BUFFER_BYTES: int = OUTPUT_BYTES_PER_SECOND * 10  # 10 s cap
MAX_OUTPUT_LATENCY_S: float = 2.0  # Sanity clamp for driver-reported latency
MAX_ECHO_TAIL_MS: int = 5_000

MonotonicClock = Callable[[], float]


@dataclass(frozen=True, slots=True)
class AudioConfig:
    """Configuration for `DuplexAudioEngine`.

    Attributes:
        enable_hardware: Open real PortAudio streams in `start()` when True.
        input_device: PortAudio input device index or name (None = default).
        output_device: PortAudio output device index or name (None = default).
        echo_gate: Keep the mic uplink closed during and shortly after playback.
        echo_tail_ms: Extra time the gate stays closed after audible playback ends.
        playback_enabled: Initial speaker-output state (see `set_playback_enabled`).
    """

    enable_hardware: bool = True
    live_stream: bool = False
    local_previews: bool = False
    input_enabled: bool = True
    input_device: int | str | None = None
    output_device: int | str | None = None
    echo_gate: bool = True
    echo_tail_ms: int = 320
    playback_enabled: bool = True


def list_audio_devices() -> dict[str, object]:
    """Query default and available PortAudio devices safely."""
    try:
        devices = sd.query_devices()
        default_in, default_out = sd.default.device
        return {
            "ok": True,
            "count": len(devices),
            "default_input": default_in,
            "default_output": default_out,
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def _coerce_latency_seconds(raw: object) -> float:
    """Normalize a sounddevice ``latency`` attribute (float or tuple) to clamped seconds."""
    value: object = raw
    if isinstance(raw, tuple | list):
        # Duplex streams report (input, output); the output side is last.
        value = raw[-1] if raw else 0.0
    if not isinstance(value, int | float):
        return 0.0
    latency = float(value)
    if not math.isfinite(latency) or latency < 0.0:
        return 0.0
    return min(latency, MAX_OUTPUT_LATENCY_S)


class DuplexAudioEngine:
    """Manages simultaneous VAD-gated mic capture and interruptible speaker playback.

    Thread model: `pull_playback_bytes` runs on the PortAudio output callback thread and
    `feed_input_frame` on the input callback thread; all playback-ring and drain-time
    state is guarded by `self._lock`. The injected ``clock`` must be a cheap, monotonic,
    thread-safe callable returning seconds (default `time.monotonic`).
    """

    def __init__(
        self,
        *,
        config: AudioConfig | None = None,
        vad: VoiceActivityDetector | None = None,
        on_barge_in: Callable[[], None] | None = None,
        clock: MonotonicClock | None = None,
    ) -> None:
        self._config = config or AudioConfig()
        self._vad = vad if self._config.live_stream else vad or VoiceActivityDetector()
        self._on_barge_in = on_barge_in
        self._clock: MonotonicClock = clock or time.monotonic
        self._echo_tail_s = max(0, min(self._config.echo_tail_ms, MAX_ECHO_TAIL_MS)) / 1000.0
        self._lock = threading.Lock()
        self._play_buf = bytearray()
        self._playback_enabled = self._config.playback_enabled
        self._capture_enabled = True
        self._capture_generation = 0
        self._vad_generation = 0
        self._vad_gated = False
        # Monotonic time at which the last audible speaker sample is expected to have
        # left the device: ring-drain time + duration of the final partial block +
        # the output stream's reported latency. None = nothing played yet.
        self._playback_drained_at: float | None = None
        self._output_latency_s = 0.0
        self._loop: asyncio.AbstractEventLoop | None = None
        self._mic_queue: asyncio.Queue[VadDecision] = asyncio.Queue(maxsize=128)
        self._raw_queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=40 if self._config.live_stream else 256)
        self.preview_queue: asyncio.Queue[tuple[int, bytes]] = asyncio.Queue(maxsize=160)
        self._sequence = 0
        self._in_stream: Any = None
        self._out_stream: Any = None
        self._running = False

    @property
    def vad(self) -> VoiceActivityDetector:
        """Access underlying voice activity detector."""
        if self._vad is None:
            self._vad = VoiceActivityDetector()
        return self._vad

    @property
    def config(self) -> AudioConfig:
        """Return the immutable engine configuration."""
        return self._config

    @property
    def output_latency_s(self) -> float:
        """Return the output stream latency (seconds) captured at `start()`; 0 without hardware."""
        with self._lock:
            return self._output_latency_s

    @property
    def playback_enabled(self) -> bool:
        """Return True when `enqueue_playback` accepts audio."""
        with self._lock:
            return self._playback_enabled

    @property
    def playback_buffered_bytes(self) -> int:
        """Return number of queued 24 kHz PCM bytes awaiting playback."""
        with self._lock:
            return len(self._play_buf)

    @property
    def is_playing(self) -> bool:
        """Return True while buffered model audio remains in the speaker ring."""
        with self._lock:
            return len(self._play_buf) > 0

    def mic_uplink_open(self) -> bool:
        """Return whether microphone audio may be sent upstream right now.

        With ``echo_gate`` on, returns False while model audio is buffered, and until
        ``echo_tail_ms`` has elapsed after the real end of playback (ring drain plus
        output latency). Disarming also closes the uplink.
        """
        with self._lock:
            return self._capture_enabled and self._echo_open_locked()

    def _echo_open_locked(self) -> bool:
        if not self._config.echo_gate:
            return True
        drained_at = self._playback_drained_at
        return not self._play_buf and (drained_at is None or self._clock() >= drained_at + self._echo_tail_s)

    def set_capture_enabled(self, enabled: bool) -> None:
        """Start a fresh microphone segment on each arm/disarm transition on the event loop.

        The input callback can already be processing an old frame when this runs. Fence
        its queued delivery as well as clearing frames already waiting for the uploader.
        """
        with self._lock:
            if self._capture_enabled == enabled:
                return
            self._capture_enabled = enabled
            self._capture_generation += 1
        self._sequence += 1
        while not self.preview_queue.empty():
            self.preview_queue.get_nowait()
        while not self._raw_queue.empty():
            self._raw_queue.get_nowait()
        while not self._mic_queue.empty():
            self._mic_queue.get_nowait()

    def set_playback_enabled(self, enabled: bool) -> int:
        """Enable or disable speaker output.

        Disabling flushes any buffered audio (returning the dropped byte count) and
        makes `enqueue_playback` a no-op until re-enabled. Enabling returns 0.
        """
        with self._lock:
            self._playback_enabled = enabled
            if enabled:
                return 0
            return self._flush_locked()

    def enqueue_playback(self, pcm24k_bytes: bytes) -> None:
        """Append 24 kHz little-endian `int16` mono audio bytes for speaker output."""
        if not pcm24k_bytes:
            return
        with self._lock:
            if not self._playback_enabled:
                return
            self._play_buf.extend(pcm24k_bytes)
            if len(self._play_buf) > MAX_PLAYBACK_BUFFER_BYTES:
                overflow = len(self._play_buf) - MAX_PLAYBACK_BUFFER_BYTES
                overflow += overflow % 2  # Preserve 16-bit PCM sample alignment
                del self._play_buf[:overflow]

    def flush_playback(self) -> int:
        """Atomically drop all pending speaker output bytes (for barge-in or safety stop)."""
        with self._lock:
            return self._flush_locked()

    def barge_in(self) -> int:
        """Handle an explicit user interruption (hotkey / PanelStop / server interrupt).

        Flushes pending playback and fires the ``on_barge_in`` callback, if any.
        Returns the number of dropped playback bytes.
        """
        dropped = self.flush_playback()
        if self._on_barge_in is not None:
            self._on_barge_in()
        return dropped

    def _flush_locked(self) -> int:
        """Clear the ring; caller must hold `self._lock`."""
        dropped = len(self._play_buf)
        if dropped > 0:
            self._play_buf.clear()
            # Flushing the ring cannot retract a block already handed to the device.
            self._playback_drained_at = max(
                self._playback_drained_at or 0.0, self._clock() + self._output_latency_s
            )
        return dropped

    def pull_playback_bytes(self, byte_count: int) -> bytes:
        """Pop up to `byte_count` bytes from the playback ring, zero-padding remainder.

        Called from the PortAudio output callback thread. When this pull empties the
        ring, the expected end of audible playback is recorded for the echo gate.
        """
        if byte_count <= 0:
            return b""
        with self._lock:
            avail = min(byte_count, len(self._play_buf))
            chunk = bytes(self._play_buf[:avail])
            if avail > 0:
                del self._play_buf[:avail]
                tail_block_s = avail / OUTPUT_BYTES_PER_SECOND
                self._playback_drained_at = self._clock() + tail_block_s + self._output_latency_s
        if avail < byte_count:
            return chunk + (b"\x00" * (byte_count - avail))
        return chunk

    def feed_input_frame(self, pcm16_bytes: bytes) -> VadDecision:
        """Process a 32 ms `16 kHz` `int16` frame through VAD and enqueue if open.

        The VAD uses its elevated barge-in threshold while playback is active, but no
        longer flushes playback itself; interruption is explicit (see `barge_in`).
        """
        with self._lock:
            if not self._capture_enabled:
                return VadDecision(False, False, False, 0.0, ())
            generation = self._capture_generation
            playback_active = bool(self._play_buf)
            gated = not self._echo_open_locked()
        # Only the input callback accesses the VAD. Never carry an echo or disarmed
        # segment into the next utterance through its pre-roll or recurrent state.
        if self._vad_generation != generation or self._vad_gated != gated:
            self.vad.reset()
            self._vad_generation = generation
            self._vad_gated = gated
        decision = self.vad.process_pcm16(pcm16_bytes, playback_active=playback_active)
        if not gated and (decision.emit_chunks or decision.speech_ended):
            self._enqueue_threadsafe(self._mic_queue, decision, generation)
        # Signal a stream boundary even if consumption is delayed until after the
        # echo tail. A blocked uploader must never get the captured speaker audio.
        self._enqueue_threadsafe(self._raw_queue, b"" if gated else pcm16_bytes, generation)
        return decision

    def _enqueue_threadsafe[T](self, queue: asyncio.Queue[T], item: T, generation: int) -> None:
        def _put() -> None:
            if generation != self._capture_generation:
                return
            if queue.full():
                queue.get_nowait()
            queue.put_nowait(item)
            if queue is self._raw_queue and self._config.local_previews and isinstance(item, bytes):
                self._sequence += 1
                if self.preview_queue.full():
                    self.preview_queue.get_nowait()
                self.preview_queue.put_nowait((self._sequence, item))

        loop = self._loop
        if loop is not None:
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(_put)
        else:
            _put()

    def _raw_in_callback(
        self,
        indata: bytes,
        _frames: int,
        _time_info: object,
        _status: object,
    ) -> None:
        raw = bytes(indata)
        if self._config.live_stream:
            with self._lock:
                if not self._capture_enabled:
                    return
                generation = self._capture_generation
                muted = not self._echo_open_locked()
            self._enqueue_threadsafe(self._raw_queue, b"" if muted else raw, generation)
        elif len(raw) == FRAME_BYTES:
            self.feed_input_frame(raw)

    def _raw_out_callback(
        self,
        outdata: bytearray,
        frames: int,
        _time_info: object,
        _status: object,
    ) -> None:
        needed = frames * 2
        outdata[:needed] = self.pull_playback_bytes(needed)

    async def start(self) -> None:
        """Start PortAudio duplex streams (or enter mock-ready state when hardware disabled)."""
        if self._running:
            return
        self._loop = asyncio.get_running_loop()
        if self._config.enable_hardware:
            try:
                self._start_streams()
            except Exception:
                await self.stop()
                raise
        self._running = True

    def _start_streams(self) -> None:
        """Open and start both devices, leaving cleanup on startup failure to start()."""
        if self._config.input_enabled:
            self._in_stream = sd.RawInputStream(
                samplerate=INPUT_SAMPLE_RATE,
                blocksize=160 if self._config.live_stream else FRAME_SAMPLES,
                device=self._config.input_device,
                channels=1,
                dtype="int16",
                callback=self._raw_in_callback,
            )
        self._out_stream = sd.RawOutputStream(
            samplerate=OUTPUT_SAMPLE_RATE,
            blocksize=OUTPUT_BLOCK_SAMPLES,
            device=self._config.output_device,
            channels=1,
            dtype="int16",
            callback=self._raw_out_callback,
        )
        latency = _coerce_latency_seconds(getattr(self._out_stream, "latency", 0.0))
        with self._lock:
            self._output_latency_s = latency
        if self._in_stream is not None:
            self._in_stream.start()
        self._out_stream.start()

    async def stop(self) -> None:
        """Close PortAudio streams first, then flush buffered audio and detach loop."""
        self._running = False
        capture_was_enabled = self._capture_enabled
        self.set_capture_enabled(False)
        for stream in (self._in_stream, self._out_stream):
            if stream is not None:
                with contextlib.suppress(Exception):
                    stream.stop()
                with contextlib.suppress(Exception):
                    stream.close()
        self._in_stream = None
        self._out_stream = None
        self.flush_playback()
        with self._lock:
            self._output_latency_s = 0.0
        self._loop = None
        self.set_capture_enabled(capture_was_enabled)

    async def next_speech_decision(self) -> VadDecision:
        """Await the next VAD-gated utterance decision."""
        return await self._mic_queue.get()

    async def iter_speech_decisions(self) -> AsyncIterator[VadDecision]:
        """Yield VAD-gated decisions until cancelled."""
        while True:
            yield await self._mic_queue.get()

    async def iter_raw_frames(self) -> AsyncIterator[bytes]:
        """Yield 32 ms PCM16 frames or empty stream-boundary markers during playback."""
        while True:
            yield await self._raw_queue.get()
