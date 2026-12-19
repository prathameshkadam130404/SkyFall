"""Smart Free-Tier vs. Claude Pro / Tier-3 cognitive router with 503/429 cascade."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import shutil
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from google import genai
from google.genai import types

from skyfall_brain import paths
from skyfall_brain.providers.quota_ledger import QuotaLedger, shared_ledger

D_DRIVE_TMP = paths.TMP
CLAUDE_FALLBACK_BIN = Path.home() / ".local" / "bin" / "claude.exe"


class CognitiveTier(StrEnum):
    """Display badges rendered on the Skydive HUD pill."""

    FREE_TIER = "Free Tier"
    CLAUDE_PRO = "Claude Pro · Tier 3"
    CODEX_PLUS = "ChatGPT Plus · Tier 3"
    GEMINI_CARBON = "Gemini Carbon · Tier 3"


_COMPLEX_KEYWORDS: tuple[str, ...] = (
    "blender",
    "photoshop",
    "illustrator",
    "davinci",
    "resolve",
    "premiere",
    "figma",
    "krita",
    "gimp",
    "paint",
    "3d",
    "mesh",
    "house",
    "model",
    "sculpt",
    "render",
    "shader",
    "extrude",
    "draw",
    "sketch",
    "design",
    "edit video",
    "timeline",
    "layer",
    "workflow",
    "build",
    "script",
    "automate",
    "spreadsheet",
    "create ",
)


def _find_claude_binary() -> str | None:
    found = shutil.which("claude")
    if found:
        return found
    if CLAUDE_FALLBACK_BIN.exists():
        return str(CLAUDE_FALLBACK_BIN)
    return None


def extract_json_object(raw_text: str) -> dict[str, object] | None:
    """Extract the first JSON object from plain JSON or fenced Markdown output."""
    text = raw_text.strip()
    if not text:
        return None
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.DOTALL)
    candidates = [fenced.group(1)] if fenced else []
    candidates.append(text)
    brace_start = text.find("{")
    brace_end = text.rfind("}")
    if brace_start != -1 and brace_end > brace_start:
        candidates.append(text[brace_start : brace_end + 1])

    for cand in candidates:
        try:
            parsed = json.loads(cand)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            return {str(k): v for k, v in parsed.items()}
    return None


class CognitiveRouter:
    """Routes simple desktop requests to Free Tier & complex creative tasks to Claude Pro."""

    def __init__(
        self,
        *,
        client: genai.Client | None = None,
        gemini_models: tuple[str, ...] = (
            "gemini-4-carbon",
            "gemini-4-hydrogen",
            "gemini-3.8-flash",
            "gemini-3.5-flash-lite",
        ),
        claude_bin: str | None = None,
        codex_bin: str | None = None,
        ledger: QuotaLedger | None = None,
    ) -> None:
        self._client = client
        self._gemini_models = gemini_models
        self._claude_bin = claude_bin if claude_bin is not None else _find_claude_binary()
        self._codex_bin = codex_bin if codex_bin is not None else shutil.which("codex")
        # Why the last Claude call failed ("" when it worked or never ran).
        self.claude_error = ""
        # Models out of quota (HTTP 429) or retired (404) are skipped until they are back.
        self._ledger = ledger

    @property
    def ledger(self) -> QuotaLedger:
        if self._ledger is None:
            self._ledger = shared_ledger()
        return self._ledger

    @property
    def client(self) -> genai.Client | None:
        """The Gemini API client (None in local-only mode)."""
        return self._client

    @property
    def has_claude(self) -> bool:
        return bool(self._claude_bin)

    @property
    def available_backends(self) -> list[str]:
        backends: list[str] = []
        if self._claude_bin:
            backends.append("claude_code_oauth")
        if self._codex_bin:
            backends.append("codex_oauth")
        if self._client is not None:
            backends.extend(self._gemini_models[:2])
        return backends

    @staticmethod
    def classify_complexity(goal: str, app_name: str | None = None) -> CognitiveTier:
        """Keep simple desktop tasks on Free Tier; escalate creative/complex goals to Tier 3."""
        combined = f"{app_name or ''} {goal}".lower()
        if any(kw in combined for kw in _COMPLEX_KEYWORDS):
            return CognitiveTier.CLAUDE_PRO
        return CognitiveTier.FREE_TIER

    async def generate_specialist(
        self,
        prompt: str,
        *,
        image_path: Path | None = None,
        timeout_s: float = 45.0,
        prefer_free_first: bool = False,
    ) -> tuple[str | None, str]:
        """Run specialist reasoning across Claude Pro OAuth, Codex OAuth, & Gemini models."""
        D_DRIVE_TMP.mkdir(parents=True, exist_ok=True)

        if prefer_free_first and self._client is not None:
            gem_text, gem_badge = await self._try_gemini_models(prompt, image_path=image_path)
            if gem_text is not None:
                return gem_text, gem_badge

        if self._claude_bin:
            out = await self._run_claude(prompt, image_path=image_path, timeout_s=timeout_s)
            if out is not None:
                return out, CognitiveTier.CLAUDE_PRO.value

        if self._codex_bin and image_path is None:
            result = await run_cli([self._codex_bin, "exec", "-"], stdin_text=prompt, timeout_s=timeout_s)
            if result.ok:
                return result.text, CognitiveTier.CODEX_PLUS.value

        if not prefer_free_first and self._client is not None:
            gem_text, gem_badge = await self._try_gemini_models(prompt, image_path=image_path)
            if gem_text is not None:
                return gem_text, gem_badge

        return None, "Unavailable"

    async def _run_claude(
        self,
        prompt: str,
        *,
        image_path: Path | None,
        timeout_s: float,
    ) -> str | None:
        if not self._claude_bin:
            return None
        # The prompt goes through stdin: `--tools` and `--add-dir` take a variable number of
        # values, so a trailing prompt argument would be swallowed as one of them.
        if image_path is not None and image_path.exists():
            full_prompt = (
                f"First inspect the image file at `{image_path.as_posix()}` using the Read tool, "
                f"then complete this instruction accurately:\n\n{prompt}"
            )
            cmd = claude_command(self._claude_bin, tools="Read", add_dir=D_DRIVE_TMP)
        else:
            full_prompt = prompt
            cmd = claude_command(self._claude_bin, tools="", add_dir=None)
        result = await run_cli(cmd, stdin_text=full_prompt, timeout_s=timeout_s)
        self.claude_error = "" if result.ok else result.error
        return result.text if result.ok else None

    async def _try_gemini_models(
        self,
        prompt: str,
        *,
        image_path: Path | None,
    ) -> tuple[str | None, str]:
        if self._client is None:
            return None, "Unavailable"
        parts: list[types.Part] = []
        if image_path is not None and image_path.exists():
            img_bytes = image_path.read_bytes()
            parts.append(types.Part.from_bytes(data=img_bytes, mime_type="image/jpeg"))
        parts.append(types.Part.from_text(text=prompt))
        content = types.Content(role="user", parts=parts)

        for model_id in self.ledger.filter(self._gemini_models):
            try:
                resp = await asyncio.wait_for(
                    self._client.aio.models.generate_content(
                        model=model_id,
                        contents=content,
                        config=types.GenerateContentConfig(temperature=0.1),
                    ),
                    timeout=GEMINI_SPECIALIST_TIMEOUT_S,
                )
                txt = (resp.text or "").strip()
                if txt:
                    self.ledger.record_ok(model_id)
                    return txt, f"Gemini · {model_id}"
            except Exception as exc:
                # Quota used up (or model retired): skipped until it is back, not tried every call.
                self.ledger.record_error(model_id, str(exc))
                continue
        return None, "Unavailable"


GEMINI_SPECIALIST_TIMEOUT_S = 40.0

_AUTH_MARKERS = ("failed to authenticate", "oauth", "not logged in", "please run /login", "login")


@dataclass(frozen=True)
class CliResult:
    """Outcome of one subscription CLI call (Claude Code / Codex)."""

    ok: bool
    text: str = ""
    error: str = ""


def claude_command(claude_bin: str, *, tools: str, add_dir: Path | None) -> list[str]:
    """`claude -p` reading its prompt from stdin, without saving a session."""
    cmd = [claude_bin, "-p", "--no-session-persistence", "--output-format", "text", "--tools", tools]
    if tools:
        cmd += ["--permission-mode", "dontAsk"]
    if add_dir is not None:
        cmd += ["--add-dir", str(add_dir)]
    return cmd


def describe_cli_failure(output: str, returncode: int | None) -> str:
    """Short, user-facing reason for a failed CLI call."""
    low = output.casefold()
    if any(marker in low for marker in _AUTH_MARKERS):
        return "Claude login expired. Run `claude` in a terminal and use /login."
    first = output.strip().splitlines()[0][:160] if output.strip() else ""
    return first or f"CLI exited with code {returncode}"


async def run_cli(cmd: list[str], *, stdin_text: str, timeout_s: float) -> CliResult:
    """Run a CLI with `stdin_text` as its prompt; temp files stay on D:."""
    D_DRIVE_TMP.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env["TEMP"] = str(D_DRIVE_TMP)
    env["TMP"] = str(D_DRIVE_TMP)
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=str(paths.ROOT),
            env=env,
        )
    except OSError as exc:
        return CliResult(False, error=f"Cannot start {Path(cmd[0]).name}: {exc}")
    try:
        stdout_b, stderr_b = await asyncio.wait_for(
            proc.communicate(stdin_text.encode("utf-8")), timeout=timeout_s
        )
    except TimeoutError:
        with contextlib.suppress(Exception):
            proc.kill()
            await proc.wait()
        return CliResult(False, error=f"{Path(cmd[0]).name} timed out after {timeout_s:.0f} s")
    out = stdout_b.decode("utf-8", errors="replace").strip()
    err = stderr_b.decode("utf-8", errors="replace").strip()
    if proc.returncode != 0 or not out:
        return CliResult(False, error=describe_cli_failure(f"{out}\n{err}", proc.returncode))
    return CliResult(True, text=out)
