"""Zero-PyTorch voice activity detection and full-duplex audio I/O for SkyFall."""

from skyfall_brain.audio.duplex import (
    AudioConfig,
    DuplexAudioEngine,
    MonotonicClock,
    list_audio_devices,
)
from skyfall_brain.audio.vad import (
    FRAME_BYTES,
    FRAME_SAMPLES,
    INPUT_SAMPLE_RATE,
    OUTPUT_SAMPLE_RATE,
    AdaptiveEnergyVadBackend,
    SileroOnnxBackend,
    VadDecision,
    VoiceActivityDetector,
)

__all__ = [
    "FRAME_BYTES",
    "FRAME_SAMPLES",
    "INPUT_SAMPLE_RATE",
    "OUTPUT_SAMPLE_RATE",
    "AdaptiveEnergyVadBackend",
    "AudioConfig",
    "DuplexAudioEngine",
    "MonotonicClock",
    "SileroOnnxBackend",
    "VadDecision",
    "VoiceActivityDetector",
    "list_audio_devices",
]
