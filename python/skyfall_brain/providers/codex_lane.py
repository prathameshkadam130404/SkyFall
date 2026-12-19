"""The task agent's thinking on the user's own ChatGPT plan, through their own Codex CLI.

OpenAI's Codex CLI signs in with a ChatGPT account and is meant for exactly this kind of
personal, local use. SkyFall only starts the user's installed `codex` program and hands it the
prompt and the screenshot; it never reads, copies or sends Codex's sign-in files. When `codex` is
not installed, not signed in, slow or fails, the step falls back to the Gemini reasoner, so the
lane can never stop a task.

Off by default (`models.task_lane = "gemini"`). Each think call starts one `codex exec` process,
which costs a second or two of start-up on top of the model's own time.
"""

from __future__ import annotations

import contextlib
import itertools
import shutil
import time
from pathlib import Path
from typing import Protocol

from skyfall_brain.providers.model_router import D_DRIVE_TMP, run_cli

CODEX_TIMEOUT_S = 90.0
EFFORTS = ("minimal", "low", "medium", "high")


class ThinkCall(Protocol):
    last_model: str
    last_ms: int
    last_usage: dict[str, int]

    @property
    def available(self) -> bool: ...

    async def __call__(self, prompt: str, image_jpeg: bytes | None) -> str: ...


def codex_binary() -> str | None:
    """The user's installed Codex CLI, or None."""
    return shutil.which("codex")


def exec_command(binary: str, *, image: Path | None, answer: Path, model: str, effort: str) -> list[str]:
    """`codex exec` reading the prompt from stdin, read-only, writing its final answer to a file."""
    cmd = [binary, "exec", "-", "--skip-git-repo-check", "--sandbox", "read-only", "-o", str(answer)]
    if effort in EFFORTS:
        cmd += ["-c", f"model_reasoning_effort={effort}"]
    if model:
        cmd += ["-m", model]
    if image is not None:
        cmd += ["-i", str(image)]
    return cmd


class CodexReasoner:
    """`await codex(prompt, image_jpeg)` -> Codex's final answer text."""

    def __init__(
        self,
        binary: str,
        *,
        model: str = "",
        effort: str = "low",
        timeout_s: float = CODEX_TIMEOUT_S,
        workdir: Path | None = None,
    ) -> None:
        self._binary = binary
        self._model = model
        self._effort = effort
        self._timeout_s = timeout_s
        self._dir = workdir or (D_DRIVE_TMP / "codex_lane")
        self._serial = itertools.count(1)
        self.last_model = ""
        self.last_ms = 0
        self.last_usage: dict[str, int] = {}

    @property
    def available(self) -> bool:
        return shutil.which(self._binary) is not None

    async def __call__(self, prompt: str, image_jpeg: bytes | None) -> str:
        self._dir.mkdir(parents=True, exist_ok=True)
        n = next(self._serial)
        image = self._dir / f"look-{n}.jpg" if image_jpeg else None
        answer = self._dir / f"answer-{n}.txt"
        started = time.monotonic()
        try:
            if image is not None and image_jpeg:
                image.write_bytes(image_jpeg)
            result = await run_cli(
                exec_command(
                    self._binary, image=image, answer=answer, model=self._model, effort=self._effort
                ),
                stdin_text=prompt,
                timeout_s=self._timeout_s,
            )
            text = answer.read_text(encoding="utf-8").strip() if answer.exists() else ""
            if not text and result.ok:
                text = result.text.strip()
            if not text:
                raise RuntimeError(f"Codex gave no answer: {result.error or 'empty output'}")
        finally:
            for leftover in (image, answer):
                if leftover is not None:
                    with contextlib.suppress(OSError):
                        leftover.unlink()
        self.last_ms = round((time.monotonic() - started) * 1000)
        self.last_model = f"codex{':' + self._model if self._model else ''}"
        self.last_usage = {}
        return text


class LaneReasoner:
    """The task agent's thinker: Codex first when that lane is chosen and installed, Gemini
    otherwise and whenever Codex fails. Exposes the same timing fields as `Reasoner`."""

    def __init__(self, gemini: ThinkCall, codex: ThinkCall | None) -> None:
        self._gemini = gemini
        self._codex = codex
        self.last_model = ""
        self.last_ms = 0
        self.last_usage: dict[str, int] = {}
        self.codex_failure = ""
        """Why the last Codex attempt fell back to Gemini (empty when it did not)."""

    @property
    def available(self) -> bool:
        return self._gemini.available or (self._codex is not None and self._codex.available)

    @property
    def lane(self) -> str:
        return "codex" if self._codex is not None and self._codex.available else "gemini"

    async def __call__(self, prompt: str, image_jpeg: bytes | None) -> str:
        self.codex_failure = ""
        if self._codex is not None and self._codex.available:
            try:
                text = await self._codex(prompt, image_jpeg)
                self._copy(self._codex)
                return text
            except (RuntimeError, OSError) as exc:
                self.codex_failure = str(exc)[:200] or type(exc).__name__
        text = await self._gemini(prompt, image_jpeg)
        self._copy(self._gemini)
        if self.codex_failure:
            self.last_model = f"{self.last_model} (Codex failed: {self.codex_failure[:80]})"
        return text

    def _copy(self, source: ThinkCall) -> None:
        self.last_model = source.last_model
        self.last_ms = source.last_ms
        self.last_usage = dict(source.last_usage)
