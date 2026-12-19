"""Session-local task revisions, operation ledger and opaque desktop references."""

from __future__ import annotations

import re
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field

from skyfall_brain.proto import WindowInfo

MISSING_GRACE_S = 20.0
"""How long a window missing from the list keeps its ID for when it shows up again."""

BROWSER_PROCESSES = frozenset({"zen", "chrome", "msedge", "firefox", "brave", "vivaldi", "opera"})


def is_little_zen(window: WindowInfo) -> bool:
    """Little Zen uses the same unowned Win32 class as the full browser."""
    return window.process_name.casefold().removesuffix(
        ".exe"
    ) == "zen" and window.title.casefold().strip().endswith("little zen")


def is_browser(window: WindowInfo) -> bool:
    """Limit browser-specific gestures to normal browser windows."""
    return (
        window.process_name.casefold().removesuffix(".exe") in BROWSER_PROCESSES
        and not is_little_zen(window)
        and not window.is_overlay
        and not window.owner_hwnd
    )


def same_window(expected: WindowInfo, actual: WindowInfo | None) -> bool:
    """Reject process and class changes even when Windows recycles a handle."""
    return actual is not None and (
        expected.hwnd,
        expected.process_id,
        expected.process_name,
        expected.class_name,
    ) == (actual.hwnd, actual.process_id, actual.process_name, actual.class_name)


def _leading_word_matches(needle: str, stem: str, title: str) -> bool:
    """A spoken app name ("OBS Studio") whose first word is the program ("obs64") or the
    title's first word ("OBS 33.0.3 - Profile...")."""
    words = re.findall(r"[a-z0-9]+", needle)
    if not words or len(words[0]) < 3:
        return False
    first = words[0]
    title_words = re.findall(r"[a-z0-9]+", title)
    return first == stem.rstrip("0123456789") or (bool(title_words) and first == title_words[0])


def window_candidates(windows: list[WindowInfo], query: str) -> list[WindowInfo]:
    """Return only equally strong matches. An explicit popup title remains addressable."""
    needle = query.strip().casefold()
    if not needle:
        return []
    ranks: dict[tuple[int, bool], list[WindowInfo]] = {}
    for w in windows:
        if is_little_zen(w) and needle in {"zen", "zen.exe", "zen browser"}:
            continue
        proc = w.process_name.casefold()
        stem = proc.removesuffix(".exe")
        title = w.title.casefold()
        if needle in {proc, stem, title} or (stem in BROWSER_PROCESSES and needle == f"{stem} browser"):
            score = 4
        elif title.startswith(needle) or stem.startswith(needle):
            score = 3
        elif needle in stem:
            score = 2
        elif needle in title or _leading_word_matches(needle, stem, title):
            score = 1
        else:
            continue
        ranks.setdefault((score, not w.is_overlay and not w.owner_hwnd), []).append(w)
    return sorted(ranks[max(ranks)], key=lambda item: item.z_order) if ranks else []


class TargetError(ValueError):
    """The target disappeared or the user needs to identify one of several objects."""


class WindowRegistry:
    """Never reassign a retired reference, even when another title matches."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._windows: dict[str, WindowInfo] = {}
        self._serial = 0
        self.bound: str | None = None
        self._clock = clock
        # Windows missing from the latest list (hidden for a moment while they open, move or
        # change pages): they get their ID back if they show up again soon.
        self._missing: dict[int, tuple[str, WindowInfo, float]] = {}

    def observe(self, windows: list[WindowInfo]) -> None:
        """Reconcile a successful enumeration while preserving IDs through title changes."""
        now = self._clock()
        previous = {win.hwnd: (key, win) for key, win in self._windows.items()}
        for hwnd, (key, win, since) in list(self._missing.items()):
            if now - since > MISSING_GRACE_S:
                del self._missing[hwnd]
            elif hwnd not in previous:
                previous[hwnd] = (key, win)
        current: dict[str, WindowInfo] = {}
        for win in windows:
            old = previous.get(win.hwnd)
            if old and same_window(old[1], win):
                ref = old[0]
                self._missing.pop(win.hwnd, None)
            else:
                self._serial += 1
                ref = f"win-{self._serial}"
            current[ref] = win
        seen = {win.hwnd for win in windows}
        for key, win in self._windows.items():
            if win.hwnd not in seen:
                self._missing.setdefault(win.hwnd, (key, win, now))
        self._windows = current

    def listing(self, limit: int = 8) -> str:
        """The current windows as 'win-N = process 'title'', front first."""
        rows = sorted(
            ((ref, w) for ref, w in self._windows.items() if not w.is_overlay and not w.owner_hwnd),
            key=lambda item: item[1].z_order,
        )
        return "; ".join(f"{ref} = {w.process_name} '{w.title[:40]}'" for ref, w in rows[:limit])

    def reference(self, window: WindowInfo) -> str:
        """Return the current opaque reference, failing on stale state."""
        for ref, current in self._windows.items():
            if same_window(window, current):
                return ref
        raise TargetError("The selected window disappeared. List windows again.")

    def resolve(self, query: str) -> WindowInfo | None:
        """Use an explicit reference, previously bound target or unambiguous match."""
        key = query.strip().casefold()
        if key.startswith("win-") and key[4:].isdigit():
            if key not in self._windows:
                if any(ref == key for ref, _, _ in self._missing.values()):
                    raise TargetError(
                        f"Window {key} is not on screen right now (it may be opening or closing). "
                        f"Current windows: {self.listing()}."
                    )
                raise TargetError(f"Window {key} is closed. Current windows: {self.listing()}.")
            return self._windows[key]
        choices = window_candidates(list(self._windows.values()), query)
        if len(choices) < 2:
            return choices[0] if choices else None
        if self.bound and self._windows.get(self.bound) in choices:
            return self._windows[self.bound]
        # One app with several top-level windows (WhatsApp, Teams): the one in front, else its
        # main window. Different apps with the same name stay ambiguous.
        # A window whose program is the name asked for beats one that only shows it in its title.
        stem = key.removesuffix(".exe")
        by_process = [w for w in choices if w.process_name.casefold().removesuffix(".exe") == stem]
        if by_process and len(by_process) < len(choices):
            choices = by_process
        if len({w.process_id for w in choices}) == 1:
            front = [w for w in choices if w.is_foreground]
            if front:
                return front[0]
            mains = [w for w in choices if not w.owner_hwnd and not w.is_overlay and w.title.strip()]
            if mains:
                return max(mains, key=lambda w: (not w.is_minimized, w.bounds.width * w.bounds.height))
        # Name the candidates, so the next call can pick one by ID without listing windows again.
        names = "; ".join(
            f"{ref} = {w.process_name} '{w.title[:50]}'" for ref, w in self._windows.items() if w in choices
        )
        raise TargetError(f"Multiple matching windows: {names}. Pass the intended window ID.")


@dataclass(frozen=True, slots=True)
class ActionTrace:
    """Bounded local diagnostic event without prompts, titles, model IDs or user content."""

    revision: int
    operation: str
    outcome: str
    elapsed_ms: int


@dataclass(slots=True)
class TaskController:
    """Own session revisions, replay protection and bounded observation history."""

    revision: int = 0
    windows: WindowRegistry = field(default_factory=WindowRegistry)
    trace: deque[ActionTrace] = field(default_factory=lambda: deque(maxlen=256))
    _calls: dict[str, str] = field(default_factory=dict)

    def advance(self) -> None:
        """Invalidate work submitted before a correction, interruption or Stop."""
        self.revision += 1

    def claim(self, call_id: str) -> bool:
        """Reserve a provider ID before the first await. Missing IDs use the argument guard."""
        if not call_id:
            return True
        if call_id in self._calls:
            return False
        self._remember(call_id, "received")
        return True

    def _remember(self, call_id: str, state: str) -> None:
        self._calls[call_id] = state
        while len(self._calls) > 2048:
            del self._calls[next(iter(self._calls))]

    def cancel(self, ids: tuple[str, ...]) -> None:
        """Suppress cancelled IDs including cancellations received ahead of delivery."""
        for call_id in ids:
            if call_id:
                self._remember(call_id, "cancelled")

    def cancelled(self, call_id: str) -> bool:
        """Check an ID before dispatch and again before publishing a result."""
        return self._calls.get(call_id) == "cancelled"

    def record(self, revision: int, operation: str, outcome: str, started: float) -> None:
        """Store only allowlisted categorical information and elapsed time."""
        self.trace.append(
            ActionTrace(revision, operation, outcome, round(1000 * (time.monotonic() - started)))
        )
