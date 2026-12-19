"""Smart Turn v3: has the speaker finished their sentence? Judged from the sound of the last
8 seconds (intonation, pacing, trailing words), not from a transcript, in a few milliseconds on CPU.

The model (pipecat-ai/smart-turn-v3, BSD-2) is a Whisper-tiny encoder with a one-number head. Its
input is Whisper's 80-band log-mel spectrogram of exactly 8 s of 16 kHz audio. The features are
computed here with numpy, following the Whisper feature extractor step by step, so no speech
library has to be installed. Never downloads anything at runtime.
"""

from __future__ import annotations

import importlib
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt

from skyfall_brain.config import VoiceConfig

MODEL = Path(__file__).resolve().parents[3] / ".toolchain/models/smart-turn-v3/smart-turn-v3.2-cpu.onnx"

SAMPLE_RATE = 16_000
WINDOW_S = 8
N_FFT = 400
HOP = 160
N_MELS = 80
COMPLETE_AT = 0.5
"""Probability above which the turn counts as finished (the model's published threshold)."""

FloatArray = npt.NDArray[np.float64]


def _hz_to_mel(freq: FloatArray) -> FloatArray:
    """Slaney mel scale: linear below 1 kHz, logarithmic above."""
    mel = 3.0 * freq / 200.0
    high = freq >= 1000.0
    mel[high] = 15.0 + np.log(freq[high] / 1000.0) * 27.0 / np.log(6.4)
    return mel


def _mel_to_hz(mel: FloatArray) -> FloatArray:
    freq = 200.0 * mel / 3.0
    high = mel >= 15.0
    freq[high] = 1000.0 * np.exp(np.log(6.4) / 27.0 * (mel[high] - 15.0))
    return freq


def mel_filters() -> FloatArray:
    """(201, 80) Slaney-normalised triangular filters from 0 to 8 kHz, as Whisper uses."""
    fft_freqs = np.linspace(0.0, SAMPLE_RATE / 2, N_FFT // 2 + 1)
    edges = _hz_to_mel(np.array([0.0, SAMPLE_RATE / 2]))
    filter_freqs = _mel_to_hz(np.linspace(edges[0], edges[1], N_MELS + 2))
    diff = np.diff(filter_freqs)
    slopes = filter_freqs[None, :] - fft_freqs[:, None]
    down = -slopes[:, :-2] / diff[:-1]
    up = slopes[:, 2:] / diff[1:]
    bank = np.maximum(0.0, np.minimum(down, up))
    bank *= (2.0 / (filter_freqs[2 : N_MELS + 2] - filter_freqs[:N_MELS]))[None, :]
    return bank


_FILTERS = mel_filters()
_WINDOW = np.hanning(N_FFT + 1)[:-1]  # periodic Hann


def last_window(pcm16: bytes) -> FloatArray:
    """The last 8 s of 16-bit PCM as floats in [-1, 1], zero-padded at the front."""
    samples = np.frombuffer(pcm16[len(pcm16) - len(pcm16) // 2 * 2 :], dtype="<i2")
    audio = samples[-SAMPLE_RATE * WINDOW_S :].astype(np.float64) / 32768.0
    if len(audio) < SAMPLE_RATE * WINDOW_S:
        audio = np.pad(audio, (SAMPLE_RATE * WINDOW_S - len(audio), 0))
    return audio


def features(audio: FloatArray) -> npt.NDArray[np.float32]:
    """Whisper log-mel input (1, 80, 800) for 8 s of audio."""
    audio = (audio - audio.mean()) / np.sqrt(audio.var() + 1e-7)
    padded = np.pad(audio, N_FFT // 2, mode="reflect")
    frames = np.lib.stride_tricks.sliding_window_view(padded, N_FFT)[::HOP]
    power = np.abs(np.fft.rfft(frames * _WINDOW, n=N_FFT)) ** 2
    mel = np.log10(np.maximum(power @ _FILTERS, 1e-10)).T[:, :-1]
    mel = np.maximum(mel, mel.max() - 8.0)
    scaled: npt.NDArray[np.float32] = ((mel + 4.0) / 4.0)[None].astype(np.float32)
    return scaled


class SmartTurn:
    """`probability(pcm16)` -> chance the speaker has finished. Load with `SmartTurn.load()`."""

    def __init__(self, session: Any) -> None:
        self._session = session

    @classmethod
    def load(cls, path: Path = MODEL) -> SmartTurn | None:
        """None when the model file or onnxruntime is missing (the feature then stays off)."""
        if not path.is_file():
            return None
        try:
            ort: Any = importlib.import_module("onnxruntime")
        except ImportError:
            return None
        options = ort.SessionOptions()
        options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        options.inter_op_num_threads = 1
        options.intra_op_num_threads = 2
        options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        session = ort.InferenceSession(str(path), sess_options=options, providers=["CPUExecutionProvider"])
        return cls(session)

    def probability(self, pcm16: bytes) -> float:
        out = self._session.run(None, {"input_features": features(last_window(pcm16))})
        return float(np.asarray(out[0]).reshape(-1)[0])


def active(voice: VoiceConfig) -> bool:
    """Smart Turn runs inside the local speech decoder, so it needs local previews too."""
    return voice.smart_turn and voice.local_previews and MODEL.is_file()


def turn_silence_ms(voice: VoiceConfig) -> int:
    """The cloud's silence timeout: a backstop for sentences Smart Turn judged unfinished."""
    if active(voice):
        return max(voice.endpoint_ms, voice.smart_turn_fallback_ms)
    return voice.endpoint_ms
