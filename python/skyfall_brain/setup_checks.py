"""First-run checks the SkyFall app runs: Gemini key, Claude sign-in, microphone.

Each check prints one JSON line `{"check": ..., "ok": bool, "detail": str}` so the native app
can show a plain-language result. Secrets never appear in the output: a candidate Gemini key
arrives on stdin, is tested, and is written to `.env` only when the caller asks to save it.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

from skyfall_brain.audio.duplex import list_audio_devices
from skyfall_brain.providers.gemini_live import DEFAULT_ENV_PATH
from skyfall_brain.providers.model_router import claude_command, describe_cli_failure, run_cli

GEMINI_CHECK_TIMEOUT_S = 20.0
CLAUDE_CHECK_TIMEOUT_S = 60.0
KEY_NAME = "GEMINI_API_KEY"


def _result(check: str, ok: bool, detail: str) -> dict[str, Any]:
    return {"check": check, "ok": ok, "detail": detail}


def read_env_key(env_path: Path = DEFAULT_ENV_PATH) -> str:
    """The saved Gemini key, or "" (never printed)."""
    if not env_path.exists():
        return ""
    for line in env_path.read_text(encoding="utf-8").splitlines():
        name, sep, value = line.partition("=")
        if sep and name.strip() == KEY_NAME:
            return value.strip().strip('"').strip("'")
    return ""


def save_env_key(key: str, env_path: Path = DEFAULT_ENV_PATH) -> None:
    """Write or replace the key line in `.env`, keeping every other line."""
    lines = env_path.read_text(encoding="utf-8").splitlines() if env_path.exists() else []
    kept = [ln for ln in lines if ln.partition("=")[0].strip() != KEY_NAME]
    kept.append(f"{KEY_NAME}={key}")
    env_path.write_text("\n".join(kept) + "\n", encoding="utf-8")


def describe_gemini_error(text: str) -> str:
    """Plain-language reason for a failed key check."""
    low = text.casefold()
    if "api key not valid" in low or "api_key_invalid" in low or "invalid api key" in low:
        return "Google says this key is not valid. Copy it again from AI Studio."
    if "permission" in low or "403" in low:
        return "This key is not allowed to use Gemini. Enable the Gemini API for its project."
    if "429" in low or "resource_exhausted" in low or "quota" in low:
        return "The key works, but its free quota is used up for now."
    if "timeout" in low or "timed out" in low:
        return "Google did not answer in time. Check the internet connection."
    return "Could not reach Gemini with this key."


async def check_gemini(key: str) -> dict[str, Any]:
    """List models with `key`; a quota error still proves the key is valid."""
    if not key:
        return _result("gemini", False, "No key yet. Paste the key from aistudio.google.com.")
    from google import genai

    client = genai.Client(api_key=key)
    try:
        async with asyncio.timeout(GEMINI_CHECK_TIMEOUT_S):
            pager = await client.aio.models.list()
            async for _model in pager:
                break
    except TimeoutError:
        return _result("gemini", False, describe_gemini_error("timeout"))
    except Exception as exc:
        detail = describe_gemini_error(f"{type(exc).__name__}: {exc}")
        return _result("gemini", detail.startswith("The key works"), detail)
    return _result("gemini", True, "Key works.")


async def check_claude() -> dict[str, Any]:
    """Ask the Claude CLI for a one-word answer; reports login problems plainly."""
    claude = shutil.which("claude")
    if claude is None:
        return _result(
            "claude",
            False,
            "Claude Code is not installed. It is optional; hard tasks then use Gemini.",
        )
    res = await run_cli(
        claude_command(claude, tools="", add_dir=None),
        stdin_text="Reply with the single word OK.",
        timeout_s=CLAUDE_CHECK_TIMEOUT_S,
    )
    if res.ok and res.text.strip():
        return _result("claude", True, "Signed in. Hard tasks use Claude.")
    return _result("claude", False, res.error or describe_cli_failure(res.text, None))


def check_microphone() -> dict[str, Any]:
    info = list_audio_devices()
    if not info.get("ok"):
        return _result("mic", False, "No audio system found. Typed commands still work.")
    default_in = info.get("default_input")
    if not isinstance(default_in, int) or default_in < 0:
        return _result("mic", False, "No microphone found. Plug one in or use typed commands.")
    import sounddevice as sd

    try:
        name = str(sd.query_devices(default_in)["name"]).strip()
    except Exception:
        name = "Default microphone"
    return _result("mic", True, name)


async def run_check(name: str, *, save: bool = False) -> dict[str, Any]:
    """Run one check by name. `gemini` reads a candidate key from stdin when one is piped."""
    if name == "gemini":
        piped = "" if sys.stdin is None or sys.stdin.isatty() else sys.stdin.readline().strip()
        key = piped or read_env_key() or os.environ.get(KEY_NAME, "").strip()
        res = await check_gemini(key)
        if save and piped and res["ok"]:
            save_env_key(piped)
            res["detail"] += " Saved."
        return res
    if name == "claude":
        return await check_claude()
    if name == "mic":
        return check_microphone()
    return _result(name, False, f"Unknown check '{name}'")


def main_check(name: str, *, save: bool) -> int:
    res = asyncio.run(run_check(name, save=save))
    print(json.dumps(res), flush=True)
    return 0
