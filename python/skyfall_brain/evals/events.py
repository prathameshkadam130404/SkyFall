"""The eval inbox (typed commands from the eval runner) and the eval event log.

Both live in `ops/eval/` and exist only while `[eval] inbox = true` in the config. SkyFall reads
one JSON file per command from `ops/eval/inbox/`, deletes it and handles the text exactly like a
command typed into its panel. While the inbox is on, SkyFall also appends what happened (command
received, first action, confirmations, replies, task end) to `ops/eval/events.jsonl` so the
runner can time and score the run. Nothing here is sent anywhere.
"""

from __future__ import annotations

import contextlib
import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from skyfall_brain import paths

EVAL_DIR = paths.OPS / "eval"
INBOX_DIR = EVAL_DIR / "inbox"
EVENTS_FILE = EVAL_DIR / "events.jsonl"
READY_FILE = EVAL_DIR / "inbox_ready"
"""Touched every poll while the inbox is on, so the runner knows SkyFall is listening."""
MAX_COMMAND_CHARS = 2000

_enabled = False


def enable(on: bool = True) -> None:
    """Start (or stop) writing eval events. Off unless the eval inbox is configured on."""
    global _enabled
    _enabled = on


def enabled() -> bool:
    return _enabled


def note(kind: str, **fields: Any) -> None:
    """Append one event. Never raises and does nothing unless the eval inbox is on."""
    if not _enabled:
        return
    try:
        EVAL_DIR.mkdir(parents=True, exist_ok=True)
        line = json.dumps(
            {"at": round(time.time(), 3), "kind": kind, **fields}, ensure_ascii=False, default=str
        )
        with EVENTS_FILE.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        return


@dataclass(frozen=True, slots=True)
class InboxCommand:
    run_id: str
    text: str


def take_commands(inbox: Path = INBOX_DIR) -> list[InboxCommand]:
    """Commands waiting in the inbox, oldest first; each file is removed once read."""
    if not inbox.is_dir():
        return []
    out: list[InboxCommand] = []
    for path in sorted(inbox.glob("*.json"), key=lambda p: p.stat().st_mtime):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = None
        with contextlib.suppress(OSError):
            path.unlink()
        if not isinstance(data, dict):
            continue
        text = str(data.get("text") or "").strip()[:MAX_COMMAND_CHARS]
        if text:
            out.append(InboxCommand(run_id=str(data.get("run_id") or path.stem)[:80], text=text))
    return out


def put_command(run_id: str, text: str, inbox: Path = INBOX_DIR) -> Path:
    """Write one command for SkyFall (used by the runner). Written whole, then renamed in."""
    inbox.mkdir(parents=True, exist_ok=True)
    final = inbox / f"{time.time_ns()}-{run_id}.json"
    partial = final.with_suffix(".part")
    partial.write_text(json.dumps({"run_id": run_id, "text": text}, ensure_ascii=False), encoding="utf-8")
    partial.replace(final)
    return final


def mark_ready(ready: Path = READY_FILE) -> None:
    with contextlib.suppress(OSError):
        ready.parent.mkdir(parents=True, exist_ok=True)
        ready.write_text(str(time.time()), encoding="utf-8")


def read_events(since: float, events_file: Path = EVENTS_FILE) -> list[dict[str, Any]]:
    """Events logged at or after `since` (seconds since the epoch)."""
    if not events_file.is_file():
        return []
    out: list[dict[str, Any]] = []
    with events_file.open(encoding="utf-8") as fh:
        for line in fh:
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if isinstance(item, dict) and float(item.get("at") or 0.0) >= since:
                out.append(item)
    return out
