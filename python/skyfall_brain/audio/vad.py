"""Zero-PyTorch voice activity detector (Silero ONNX + NumPy fallback)."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import numpy as np
import numpy.typing as npt

from skyfall_brain import paths

INPUT_SAMPLE_RATE: int = 16_000
OUTPUT_SAMPLE_RATE: int = 24_000
FRAME_SAMPLES: int = 512  # 32 ms @ 16 kHz
FRAME_BYTES: int = FRAME_SAMPLES * 2  # int16 mono
DEFAULT_SILERO_ONNX_PATH = paths.MODELS / "silero_vad.onnx"


class VadBackend(Protocol):
    """Protocol for frame-level speech probability estimators."""

    @property
    def name(self) -> str:
        """Return the backend identifier used in diagnostics."""

    def reset(self) -> None:
        """Clear any state retained across audio frames."""

    def score_frame(self, pcm_float32: npt.NDArray[np.float32]) -> float:
        """Estimate speech probability for a normalized mono PCM frame."""


class SileroOnnxBackend:
    """CPU-only Silero VAD v5 ONNX backend without PyTorch dependency."""

    def __init__(self, model_path: Path = DEFAULT_SILERO_ONNX_PATH) -> None:
        if not model_path.exists():
            raise FileNotFoundError(f"Silero ONNX model not found at {model_path}")
        import onnxruntime as ort

        opts = ort.SessionOptions()
        opts.inter_op_num_threads = 1
        opts.intra_op_num_threads = 1
        self._session = ort.InferenceSession(
            str(model_path),
            providers=["CPUExecutionProvider"],
            sess_options=opts,
        )
        self._input_names = [inp.name for inp in self._session.get_inputs()]
        self._state = np.zeros((2, 1, 128), dtype=np.float32)
        self._context = np.zeros((1, 64), dtype=np.float32)

    @property
    def name(self) -> str:
        return "silero_onnx"

    def reset(self) -> None:
        """Reset recurrent hidden state and 64-sample context window."""
        self._state = np.zeros((2, 1, 128), dtype=np.float32)
        self._context = np.zeros((1, 64), dtype=np.float32)

    def score_frame(self, pcm_float32: npt.NDArray[np.float32]) -> float:
        """Score a 512-sample float32 frame in [-1.0, 1.0] and return speech probability."""
        frame = pcm_float32.reshape(1, -1).astype(np.float32, copy=False)
        if frame.shape[1] != FRAME_SAMPLES:
            raise ValueError(f"Expected {FRAME_SAMPLES} samples, got {frame.shape[1]}")

        # Silero v5 expects 64-sample left context prepended (total 576 samples).
        x_with_ctx = np.concatenate([self._context, frame], axis=1)
        self._context = frame[:, -64:].copy()

        ort_inputs: dict[str, object] = {}
        for inp_name in self._input_names:
            lower = inp_name.lower()
            if "sr" in lower:
                ort_inputs[inp_name] = np.array(INPUT_SAMPLE_RATE, dtype=np.int64)
            elif "state" in lower:
                ort_inputs[inp_name] = self._state
            else:
                ort_inputs[inp_name] = x_with_ctx

        outputs = self._session.run(None, ort_inputs)
        prob_arr = np.asarray(outputs[0], dtype=np.float32)
        if len(outputs) > 1:
            self._state = np.asarray(outputs[1], dtype=np.float32)
        prob = float(prob_arr.reshape(-1)[0])
        return max(0.0, min(1.0, prob))


class AdaptiveEnergyVadBackend:
    """Fast NumPy adaptive-noise-floor + voice-band ZCR VAD (< 0.05 ms/frame)."""

    def __init__(self, initial_noise_floor: float = 0.004) -> None:
        self._initial_floor = max(1e-4, initial_noise_floor)
        self._noise_floor = self._initial_floor
        self._ema_prob = 0.0

    @property
    def name(self) -> str:
        return "adaptive_energy_numpy"

    def reset(self) -> None:
        """Reset adaptive noise floor and smoothed probability."""
        self._noise_floor = self._initial_floor
        self._ema_prob = 0.0

    def score_frame(self, pcm_float32: npt.NDArray[np.float32]) -> float:
        """Estimate speech probability [0.0, 1.0] from RMS SNR and zero-crossing rate."""
        if pcm_float32.size == 0:
            return 0.0
        rms = float(np.sqrt(np.mean(np.square(pcm_float32, dtype=np.float32))))
        signs = np.signbit(pcm_float32)
        zcr = float(np.mean(signs[1:] != signs[:-1])) if pcm_float32.size > 1 else 0.0

        # Track background noise slowly when signal is close to noise floor.
        if rms < self._noise_floor * 2.2:
            self._noise_floor = 0.96 * self._noise_floor + 0.04 * max(rms, 1e-4)

        snr = rms / max(self._noise_floor, 1e-4)
        # Human voiced speech typically has ZCR between 0.015 and 0.35 at 16 kHz.
        voice_band_factor = 1.0 if 0.01 <= zcr <= 0.42 else 0.45
        raw = max(0.0, min(1.0, ((snr - 1.8) / 4.2) * voice_band_factor))
        self._ema_prob = 0.55 * raw + 0.45 * self._ema_prob
        return self._ema_prob


@dataclass(frozen=True, slots=True)
class VadDecision:
    """Result emitted for each 32 ms microphone audio frame."""

    is_speech: bool
    speech_started: bool
    speech_ended: bool
    probability: float
    emit_chunks: tuple[bytes, ...]


class VoiceActivityDetector:
    """Stateful pre-roll and hangover VAD with an elevated threshold during playback.

    The detector only classifies frames; it never interrupts playback itself.
    """

    def __init__(
        self,
        *,
        backend: VadBackend | None = None,
        silero_model_path: Path = DEFAULT_SILERO_ONNX_PATH,
        base_threshold: float = 0.45,
        barge_in_threshold: float = 0.68,
        pre_roll_frames: int = 6,
        hangover_frames: int = 10,
    ) -> None:
        if backend is not None:
            self._backend = backend
        elif silero_model_path.exists():
            self._backend = SileroOnnxBackend(silero_model_path)
        else:
            self._backend = AdaptiveEnergyVadBackend()

        self._base_threshold = base_threshold
        self._barge_in_threshold = max(base_threshold, barge_in_threshold)
        self._pre_roll: deque[bytes] = deque(maxlen=max(1, pre_roll_frames))
        self._hangover_max = max(1, hangover_frames)
        self._hangover_left = 0
        self._in_speech = False

    @property
    def backend_name(self) -> str:
        """Return active VAD backend identifier."""
        return self._backend.name

    @property
    def in_speech(self) -> bool:
        """Return True while an utterance segment is currently open."""
        return self._in_speech

    def reset(self) -> None:
        """Clear pre-roll ring buffer and close any active speech segment."""
        self._backend.reset()
        self._pre_roll.clear()
        self._hangover_left = 0
        self._in_speech = False

    def process_pcm16(self, pcm16_bytes: bytes, *, playback_active: bool = False) -> VadDecision:
        """Process one 32 ms `int16` mono PCM frame (1024 bytes) and decide whether to stream."""
        if len(pcm16_bytes) != FRAME_BYTES:
            raise ValueError(f"Expected {FRAME_BYTES} PCM16 bytes, got {len(pcm16_bytes)}")

        samples = np.frombuffer(pcm16_bytes, dtype=np.int16).astype(np.float32) / 32768.0
        prob = self._backend.score_frame(samples)
        threshold = self._barge_in_threshold if playback_active else self._base_threshold
        active = prob >= threshold

        if active:
            if not self._in_speech:
                self._in_speech = True
                self._hangover_left = self._hangover_max
                chunks = (*tuple(self._pre_roll), pcm16_bytes)
                self._pre_roll.clear()
                return VadDecision(
                    is_speech=True,
                    speech_started=True,
                    speech_ended=False,
                    probability=prob,
                    emit_chunks=chunks,
                )
            self._hangover_left = self._hangover_max
            return VadDecision(
                is_speech=True,
                speech_started=False,
                speech_ended=False,
                probability=prob,
                emit_chunks=(pcm16_bytes,),
            )

        if self._in_speech:
            if self._hangover_left > 1:
                self._hangover_left -= 1
                return VadDecision(
                    is_speech=True,
                    speech_started=False,
                    speech_ended=False,
                    probability=prob,
                    emit_chunks=(pcm16_bytes,),
                )
            self._in_speech = False
            self._hangover_left = 0
            return VadDecision(
                is_speech=False,
                speech_started=False,
                speech_ended=True,
                probability=prob,
                emit_chunks=(pcm16_bytes,),
            )

        self._pre_roll.append(pcm16_bytes)
        return VadDecision(
            is_speech=False,
            speech_started=False,
            speech_ended=False,
            probability=prob,
            emit_chunks=(),
        )
