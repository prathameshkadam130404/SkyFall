"""Short, individually addressable answers on the click-through annotation surface."""

from __future__ import annotations

import math
import time
from dataclasses import dataclass

from skyfall_brain.proto import FloatingLabelItem, RectPx
from skyfall_brain.task_control import TargetError

# Overlay note IDs for model-created notes start here; reply notes use IDs below it.
MODEL_NOTE_ID_BASE = 0x4000_0000


@dataclass(frozen=True, slots=True)
class _Note:
    anchor: tuple[float, float]
    text: str
    scale: float
    expiry: float
    below: bool


class NoteBoard:
    """Keep at most four notes in memory. Never return an expired answer to the renderer."""

    def __init__(self) -> None:
        self._notes: dict[str, _Note] = {}
        self._serial = 0

    def clear(self) -> None:
        """Discard all source-independent overlay state."""
        self._notes.clear()

    def prune(self) -> None:
        """Drop expired notes without extending the lifetime of their neighbors."""
        now = time.monotonic()
        self._notes = {key: n for key, n in self._notes.items() if n.expiry > now}

    def next_delay(self) -> float | None:
        """Return time until the next visible note expires."""
        if not self._notes:
            return None
        return max(0.0, min(n.expiry for n in self._notes.values()) - time.monotonic())

    def put(
        self,
        *,
        ref: str | None,
        anchor: tuple[float, float] | None,
        text: str | None,
        scale: float | None,
        dismiss: bool = False,
        below: bool = False,
    ) -> str:
        """Create a new answer or change a specific existing one without moving the pointer."""
        self.prune()
        if scale is not None and (not math.isfinite(scale) or not 0.6 <= scale <= 2.5):
            raise TargetError("Note scale must be between 0.6 and 2.5")
        if ref is not None:
            if ref not in self._notes:
                raise TargetError("Note expired. Locate its source again.")
            old = self._notes[ref]
            if dismiss:
                del self._notes[ref]
                return ref
            text = text or old.text
            anchor = old.anchor
            below = old.below
            scale = scale or old.scale
        elif dismiss:
            raise TargetError("Choose the note ID to dismiss.")
        if not text or anchor is None:
            raise TargetError("A new note needs an anchor and caption.")
        if ref is None:
            self._serial += 1
            ref = f"note-{self._serial}"
            if len(self._notes) >= 4:
                del self._notes[next(iter(self._notes))]
        self._notes[ref] = _Note(anchor, text[:240], scale or 1.0, time.monotonic() + 20, below)
        return ref

    def entries(self) -> list[tuple[int, tuple[float, float], str, float, float]]:
        """Live notes as `(overlay_id, anchor_norm, text, scale, seconds_left)` for `ShowNote`.

        Overlay IDs live above `MODEL_NOTE_ID_BASE` so they never collide with reply notes.
        """
        self.prune()
        now = time.monotonic()
        return [
            (MODEL_NOTE_ID_BASE + int(ref.removeprefix("note-")), n.anchor, n.text, n.scale, n.expiry - now)
            for ref, n in self._notes.items()
        ]

    def labels(self, screen: RectPx) -> list[FloatingLabelItem]:
        """Choose a nearby free rectangle with a preference for the right of each source."""
        self.prune()
        occupied: list[tuple[int, int]] = []
        labels: list[FloatingLabelItem] = []
        for n in self._notes.values():
            ax, ay = screen.norm_to_px(*n.anchor)
            x, y = ax - screen.x, ay - screen.y
            candidates = [
                (x + 42, y - 30),
                (x - 390, y - 30),
                (x + 42, y - 248),
                (x - 390, y - 248),
                (x - 160, y + 52),
                (x - 160, y - 260),
            ]

            if n.below:
                candidates = candidates[-2:]

            def score(pos: tuple[int, int], x: int = x, y: int = y) -> int:
                px, py = pos
                collisions = sum(abs(px - ox) < 360 and abs(py - oy) < 230 for ox, oy in occupied)
                return collisions * 10000 + abs(px - x) + abs(py - y)

            options = [
                (max(12, min(px, screen.width - 360)), max(12, min(py, screen.height - 236)))
                for px, py in candidates
            ]
            clear = [
                p for p in options if not (p[0] - 10 <= x <= p[0] + 355 and p[1] - 10 <= y <= p[1] + 230)
            ]
            px, py = min(clear or options, key=score)
            occupied.append((px, py))
            labels.append(
                FloatingLabelItem(
                    x_norm=1000 * px / max(1, screen.width - 1),
                    y_norm=1000 * py / max(1, screen.height - 1),
                    text=n.text,
                    font_scale=n.scale,
                    color_rgb=0x455263,
                )
            )
        return labels
