"""Which models and AI services still have quota, so no request goes to an exhausted one.

Every lane (creative steps, reviews, image generation, chat apps on screen) records what it sees
here: a successful call, an HTTP 429 with its retry delay, a model that no longer exists, or a
"limit reached" message in a chat app. Decisions then skip anything that is cooling down, in
microseconds and without a network call. The ledger is saved in the SkyFall ops folder so it
survives a restart (a quota that ran out an hour ago is still out).
"""

from __future__ import annotations

import json
import re
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

from skyfall_brain import paths

LEDGER_PATH = paths.OPS / "usage_ledger.json"
DEFAULT_COOLDOWN_S = 600.0
"""Cooldown after a 429 that names no retry delay."""
GONE_COOLDOWN_S = 7 * 24 * 3600.0
"""A model the API no longer serves (404) is not tried again for a week."""
CHAT_LIMIT_COOLDOWN_S = 3 * 3600.0
"""A chat app that showed a usage-limit message, when it names no time."""
OVERLOADED_COOLDOWN_S = 90.0
"""A model answering 503 (high demand) is skipped this long."""

_RETRY_RE = re.compile(r"retry(?:Delay)?['\"]?\s*[:=]\s*['\"]?(\d+(?:\.\d+)?)s", re.IGNORECASE)
_RETRY_IN_RE = re.compile(r"retry in (\d+(?:\.\d+)?)\s*s", re.IGNORECASE)
_HOURS_RE = re.compile(r"(?:in|after)\s+(\d{1,2})\s*(?:hours?|hrs?|h)\b", re.IGNORECASE)
_MINUTES_RE = re.compile(r"(?:in|after)\s+(\d{1,3})\s*(?:minutes?|mins?|m)\b", re.IGNORECASE)
_LIMIT_PHRASES = (
    "usage limit",
    "you've reached",
    "you have reached",
    "reached your limit",
    "limit reached",
    "out of messages",
    "message limit",
    "image generation limit",
    "rate limit",
    "too many requests",
    "upgrade to continue",
    "try again later",
    "quota exceeded",
)


@dataclass(slots=True)
class _Entry:
    until: float = 0.0
    reason: str = ""
    ok_calls: int = 0
    failed_calls: int = 0
    last_ok: float = 0.0
    extra: dict[str, float] = field(default_factory=dict)


def retry_after_s(error_text: str) -> float | None:
    """Retry delay named in an API error (`retryDelay: '37s'`, 'retry in 12.5s')."""
    for pattern in (_RETRY_RE, _RETRY_IN_RE):
        match = pattern.search(error_text)
        if match:
            return float(match.group(1))
    return None


def limit_message_wait_s(text: str) -> float | None:
    """If `text` (what a chat app shows) says its usage limit is reached, how long to wait.

    Returns None when the text shows no limit message.
    """
    low = text.casefold()
    if not any(phrase in low for phrase in _LIMIT_PHRASES):
        return None
    hours = _HOURS_RE.search(low)
    if hours:
        return float(hours.group(1)) * 3600.0
    minutes = _MINUTES_RE.search(low)
    if minutes:
        return float(minutes.group(1)) * 60.0
    return CHAT_LIMIT_COOLDOWN_S


class QuotaLedger:
    """Thread-safe record of exhausted models and services, persisted on D:."""

    def __init__(self, path: Path | None = LEDGER_PATH, *, clock: Callable[[], float] = time.time) -> None:
        self._path = path
        self._clock = clock
        self._lock = threading.Lock()
        self._entries: dict[str, _Entry] = {}
        self._load()

    def _load(self) -> None:
        if self._path is None or not self._path.exists():
            return
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(raw, dict):
            return
        for key, value in raw.items():
            if isinstance(value, dict):
                self._entries[str(key)] = _Entry(
                    until=float(value.get("until", 0.0)),
                    reason=str(value.get("reason", "")),
                    ok_calls=int(value.get("ok_calls", 0)),
                    failed_calls=int(value.get("failed_calls", 0)),
                    last_ok=float(value.get("last_ok", 0.0)),
                )

    def _save(self) -> None:
        if self._path is None:
            return
        data = {
            key: {
                "until": e.until,
                "reason": e.reason,
                "ok_calls": e.ok_calls,
                "failed_calls": e.failed_calls,
                "last_ok": e.last_ok,
            }
            for key, e in self._entries.items()
        }
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
            tmp.replace(self._path)
        except OSError:
            return

    def available(self, key: str) -> bool:
        """True unless `key` is cooling down."""
        with self._lock:
            entry = self._entries.get(key)
            return entry is None or entry.until <= self._clock()

    def filter(self, keys: Iterable[str]) -> list[str]:
        """`keys` in order, without the ones cooling down."""
        return [k for k in keys if self.available(k)]

    def wait_s(self, key: str) -> float:
        """Seconds until `key` can be used again (0 when it can now)."""
        with self._lock:
            entry = self._entries.get(key)
            return max(0.0, entry.until - self._clock()) if entry else 0.0

    def record_ok(self, key: str) -> None:
        with self._lock:
            entry = self._entries.setdefault(key, _Entry())
            entry.ok_calls += 1
            entry.last_ok = self._clock()
            entry.until = 0.0
            entry.reason = ""
            self._save()

    def record_exhausted(self, key: str, *, wait_s: float | None = None, reason: str = "quota") -> None:
        with self._lock:
            entry = self._entries.setdefault(key, _Entry())
            entry.failed_calls += 1
            entry.until = self._clock() + (DEFAULT_COOLDOWN_S if wait_s is None else max(1.0, wait_s))
            entry.reason = reason[:80]
            self._save()

    def record_error(self, key: str, error_text: str) -> bool:
        """Classify an API error. Returns True when it means 'do not use this for a while'."""
        head = error_text[:200]
        if "429" in head or "RESOURCE_EXHAUSTED" in error_text:
            self.record_exhausted(key, wait_s=retry_after_s(error_text), reason="quota exhausted (429)")
            return True
        if "503" in head or "UNAVAILABLE" in head or "overloaded" in head.casefold():
            # Busy right now (high demand): skip it briefly, it usually recovers within minutes.
            self.record_exhausted(key, wait_s=OVERLOADED_COOLDOWN_S, reason="overloaded (503)")
            return True
        if "404" in head and ("NOT_FOUND" in error_text or "no longer" in error_text):
            self.record_exhausted(key, wait_s=GONE_COOLDOWN_S, reason="model no longer served")
            return True
        return False

    def note_screen_text(self, key: str, text: str) -> bool:
        """Record a chat app's on-screen limit message. Returns True when one was found."""
        wait = limit_message_wait_s(text)
        if wait is None:
            return False
        self.record_exhausted(key, wait_s=wait, reason="usage limit shown in the app")
        return True

    def summary(self) -> dict[str, str]:
        """Services cooling down now, with when they come back (for the model and the log)."""
        now = self._clock()
        with self._lock:
            return {
                key: f"{e.reason}; usable again in {int((e.until - now) // 60)} min"
                for key, e in self._entries.items()
                if e.until > now
            }


_SHARED: QuotaLedger | None = None


def shared_ledger() -> QuotaLedger:
    """The process-wide ledger (one file, one lock)."""
    global _SHARED
    if _SHARED is None:
        _SHARED = QuotaLedger()
    return _SHARED
