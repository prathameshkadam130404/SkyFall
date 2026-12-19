"""CPU-only speech previews. Recognition results have no input authority."""

from __future__ import annotations

import json
from array import array
from collections import deque
from pathlib import Path

MODEL = Path(__file__).resolve().parents[3] / ".toolchain/models/vosk-model-small-en-us-0.15"


QUIET_FRAMES = 18
"""10 ms frames of quiet that end an utterance (180 ms)."""


class SpeechGate:
    """Adaptive onset on 10 ms, 16 kHz mono PCM. Retain the first consonant."""

    def __init__(self) -> None:
        self.silent_end = False
        """The last end came from quiet (the speaker stopped), not from the length cap."""
        self.floor = 55.0
        self.active = False
        self.quiet = 0
        self.tail: deque[bytes] = deque(maxlen=12)
        self.frames = 0

    def feed(self, pcm: bytes) -> tuple[bytes, bool]:
        samples = array("h", pcm)
        level = (sum(v * v for v in samples) / max(1, len(samples))) ** 0.5
        loud = level >= max(135, self.floor * (2 if self.active else 3))
        if not self.active:
            self.tail.append(pcm)
            if not loud:
                self.floor += (level - self.floor) * 0.05
                return b"", False
            self.active = True
            pcm = b"".join(self.tail)
            self.tail.clear()
        self.frames += 1
        self.quiet = 0 if loud else self.quiet + 1
        self.silent_end = self.quiet >= QUIET_FRAMES
        end = self.silent_end or self.frames >= 1200
        if end:
            self.active = False
            self.quiet = self.frames = 0
        return pcm, end


class PreviewDecoder:
    """Used serially off the event loop. Never downloads a model at runtime."""

    def __init__(self) -> None:
        from vosk import KaldiRecognizer, Model, SetLogLevel

        SetLogLevel(-1)
        self._model = Model(str(MODEL))
        self._recognizer = KaldiRecognizer(self._model, 16000)

    def reset(self) -> None:
        self._recognizer.Reset()

    def decode(self, pcm: bytes, end: bool) -> str:
        decoder = self._recognizer
        complete = decoder.AcceptWaveform(pcm)
        if end:
            result = decoder.FinalResult()
            decoder.Reset()
            return str(json.loads(result).get("text", ""))
        if complete:
            return str(json.loads(decoder.Result()).get("text", ""))
        return str(json.loads(decoder.PartialResult()).get("partial", ""))
