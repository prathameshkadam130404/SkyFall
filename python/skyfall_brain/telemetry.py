"""One JSON line per desktop action: which route it took (UIA pattern, borrowed pointer, real
pointer, window message, keyboard), whether it visibly worked, and how long it took. Nothing
here is sent anywhere; it is for measuring which routes work in which apps."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from skyfall_brain import paths

TELEMETRY_DIR = paths.OPS / "telemetry"


def record_action(entry: dict[str, Any]) -> None:
    """Append one action record to today's file. Never raises: telemetry must not break input."""
    try:
        TELEMETRY_DIR.mkdir(parents=True, exist_ok=True)
        day = time.strftime("%Y%m%d")
        line = json.dumps({"at": round(time.time(), 3), **entry}, ensure_ascii=False, default=str)
        with Path(TELEMETRY_DIR / f"actions-{day}.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        return
