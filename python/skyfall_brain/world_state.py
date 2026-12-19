"""A small rolling picture of what the user and SkyFall were just doing.

Vague commands ("close it", "go back to the other one", "click that again") refer to things
that are not on the screen in words: the window SkyFall just acted in, the one the user was in
before, the control it last pressed. This keeps those few facts, updated from every window
list and every finished action, and answers two questions:

* `refers_to(name, windows)`: which window "it" / "that" / "the other one" means.
* `block()`: a compact text (a few hundred tokens at most) for a model prompt: recent windows
  in focus order, what SkyFall last opened, and its last few actions.

No model is asked; everything here is read from window lists and action results.
"""

from __future__ import annotations

import re
import time
from collections import deque
from dataclasses import dataclass

from skyfall_brain.proto import WindowInfo

RECENT_WINDOWS = 6
"""Windows remembered in focus order (most recent first)."""
RECENT_ACTIONS = 4
"""Finished actions remembered."""
ACT_FRESH_S = 120.0
"""An action older than this no longer decides what "it" means."""

_THIS = frozenset(
    {
        "it",
        "this",
        "that",
        "this one",
        "that one",
        "the same",
        "same one",
        "same window",
        "that window",
        "that app",
        "the one you opened",
        "the one you just opened",
        "the last one",
        "the new one",
    }
)
_OTHER = frozenset(
    {
        "the other one",
        "other one",
        "the other",
        "the other window",
        "other window",
        "the previous one",
        "previous one",
        "the previous window",
        "previous window",
        "the one before",
        "the last window",
        "where i was",
        "back",
    }
)


@dataclass(frozen=True, slots=True)
class SeenWindow:
    hwnd: int
    process: str
    title: str


@dataclass(frozen=True, slots=True)
class ActedOn:
    tool: str
    target: str
    window: SeenWindow | None
    ok: bool
    at: float


def _seen(win: WindowInfo) -> SeenWindow:
    return SeenWindow(win.hwnd, win.process_name.removesuffix(".exe"), win.title.strip())


def _plain(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9']+", text.casefold()))


class WorldState:
    """Focus history, recent actions and what SkyFall opened, newest first."""

    def __init__(self) -> None:
        self._focus: deque[SeenWindow] = deque(maxlen=RECENT_WINDOWS)
        self._actions: deque[ActedOn] = deque(maxlen=RECENT_ACTIONS)
        self._opened: deque[tuple[SeenWindow, float]] = deque(maxlen=3)
        self._front_since = 0.0
        """When the window in front last changed."""

    # ------------------------------------------------------------------ updates

    def observe_windows(self, windows: list[WindowInfo]) -> None:
        """Record which window is in front (only real app windows count)."""
        front = next((w for w in windows if w.is_foreground and not w.is_overlay and not w.owner_hwnd), None)
        alive = {w.hwnd for w in windows}
        kept = [s for s in self._focus if s.hwnd in alive]
        if front is not None:
            if not self._focus or self._focus[0].hwnd != front.hwnd:
                self._front_since = time.monotonic()
            seen = _seen(front)
            kept = [seen, *(s for s in kept if s.hwnd != front.hwnd)]
        self._focus = deque(kept[:RECENT_WINDOWS], maxlen=RECENT_WINDOWS)
        self._opened = deque((o for o in self._opened if o[0].hwnd in alive), maxlen=3)

    def note_action(self, tool: str, target: str, window: WindowInfo | None, *, ok: bool) -> None:
        self._actions.appendleft(
            ActedOn(tool, target.strip()[:80], _seen(window) if window else None, ok, time.monotonic())
        )

    def note_opened(self, window: WindowInfo) -> None:
        self._opened.appendleft((_seen(window), time.monotonic()))

    # ------------------------------------------------------------------ questions

    def refers_to(self, name: str, windows: list[WindowInfo]) -> WindowInfo | None:
        """The window a vague name means, or None when the name is not vague (or nothing fits).

        "it" / "that": the window SkyFall last opened or acted in, when that happened after the
        window in front last changed (so a window the user switched to since wins), else the
        one in front. "the other one" / "the previous one": the window in front before
        the current one.
        """
        said = _plain(name)
        by_hwnd = {w.hwnd: w for w in windows if not w.is_overlay and not w.owner_hwnd}
        if said in _THIS:
            latest = self._latest_handled()
            if latest is not None and latest[0].hwnd in by_hwnd and latest[1] >= self._front_since:
                return by_hwnd[latest[0].hwnd]
            return next((w for w in by_hwnd.values() if w.is_foreground), None)
        if said in _OTHER:
            front = next((w.hwnd for w in by_hwnd.values() if w.is_foreground), None)
            for seen in self._focus:
                if seen.hwnd != front and seen.hwnd in by_hwnd:
                    return by_hwnd[seen.hwnd]
        return None

    def _latest_handled(self) -> tuple[SeenWindow, float] | None:
        """The window SkyFall most recently opened or acted in successfully, with when."""
        now = time.monotonic()
        found: list[tuple[SeenWindow, float]] = [
            (a.window, a.at) for a in self._actions if a.ok and a.window is not None
        ][:1]
        found.extend(list(self._opened)[:1])
        fresh = [item for item in found if now - item[1] <= ACT_FRESH_S]
        return max(fresh, key=lambda item: item[1]) if fresh else None

    def last_target(self) -> str:
        """What SkyFall last pressed or typed into (for "click that again")."""
        for action in self._actions:
            if action.ok and action.target:
                return action.target
        return ""

    def block(self, *, max_chars: int = 1400) -> str:
        """Compact context for a model prompt: recent windows and recent actions."""
        lines: list[str] = []
        if self._focus:
            lines.append(
                "Recent windows (front first): "
                + "; ".join(f"{s.process} '{s.title[:48]}'" for s in self._focus)
            )
        if self._opened:
            s = self._opened[0][0]
            lines.append(f"SkyFall last opened: {s.process} '{s.title[:48]}'")
        now = time.monotonic()
        acted = [
            f"{a.tool} {a.target!r}"
            + (f" in {a.window.process}" if a.window else "")
            + ("" if a.ok else " (failed)")
            + f", {round(now - a.at)} s ago"
            for a in self._actions
        ]
        if acted:
            lines.append("Last actions (newest first): " + "; ".join(acted))
        lines.append(
            "'it', 'this' and 'that' mean the window or thing acted on last; 'the other one' means "
            "the window that was in front before this one."
        )
        text = "\n".join(lines)
        return text if len(text) <= max_chars else text[: max_chars - 4] + " ..."

    def brief(self) -> dict[str, str]:
        """A few fields for tool results (kept short: they go into every reply)."""
        out: dict[str, str] = {}
        if len(self._focus) > 1:
            s = self._focus[1]
            out["previous_window"] = f"{s.process} '{s.title[:48]}'"
        target = self.last_target()
        if target:
            out["last_target"] = target
        return out
