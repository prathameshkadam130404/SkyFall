"""Check a model-chosen click point against the text actually on screen (any app).

Cloud vision models often pick the right *kind* of thing in the wrong row: the third chat
instead of "Sakshi", a neighbouring file, the wrong menu entry. When the target names
something ("Sakshi chat", "Invoice.pdf", "Display settings"), the distinctive words of that
name are usually printed on screen. Local Windows OCR is free and fast, so after a cloud
hit we look for those words: if they are printed near the chosen point the point stands,
and if they are printed somewhere else the click moves to the nearest printed match.
"""

from __future__ import annotations

import difflib
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass

from skyfall_brain.proto import OcrWordBox, RectPx

# Words that describe the kind of control rather than name it.
_GENERIC = frozenset(
    {
        "a",
        "an",
        "the",
        "of",
        "in",
        "on",
        "at",
        "to",
        "for",
        "and",
        "my",
        "your",
        "this",
        "that",
        "chat",
        "chats",
        "contact",
        "conversation",
        "message",
        "messages",
        "icon",
        "button",
        "btn",
        "tab",
        "link",
        "menu",
        "item",
        "entry",
        "row",
        "field",
        "box",
        "input",
        "search",
        "bar",
        "option",
        "window",
        "app",
        "application",
        "file",
        "folder",
        "list",
        "label",
        "text",
        "title",
        "name",
        "page",
        "panel",
        "pane",
        "card",
        "tile",
        "thumbnail",
        "image",
        "video",
        "left",
        "right",
        "top",
        "bottom",
        "first",
        "second",
        "third",
        "last",
        "new",
        "open",
        "click",
        "select",
        "taskbar",
        "desktop",
        "shortcut",
        "toolbar",
        "dialog",
        "section",
    }
)
_TOKEN_RE = re.compile(r"[\w'.+-]+", re.UNICODE)
# Similarity needed for an OCR word to count as the same word (OCR drops or swaps letters).
MATCH_RATIO = 0.8
# A click this close to a printed match (horizontally along its row) is on that item.
ROW_REACH_PX = 420
MIN_ROW_HALF_HEIGHT_PX = 14


@dataclass(frozen=True, slots=True)
class AnchorDecision:
    """Outcome of the text check. `moved` means the click should go to (x_px, y_px)."""

    verdict: str  # "confirmed" | "moved" | "unverifiable"
    x_px: int
    y_px: int
    matched_text: str = ""


def distinctive_tokens(target: str) -> list[str]:
    """The words of a target description that name a specific thing (not its kind)."""
    out: list[str] = []
    for raw in _TOKEN_RE.findall(target.casefold()):
        word = raw.strip("'.+-")
        if len(word) < 3 or word in _GENERIC:
            continue
        if word not in out:
            out.append(word)
    return out


def _clean(word: str) -> str:
    return word.casefold().strip(" \t'\".,:;!?()[]{}<>|")


def _similar(a: str, b: str) -> bool:
    if a == b or (len(a) >= 4 and (b.startswith(a) or a.startswith(b))):
        return True
    return difflib.SequenceMatcher(None, a, b).ratio() >= MATCH_RATIO


def _center(bounds: RectPx) -> tuple[float, float]:
    return (bounds.x + bounds.width / 2.0, bounds.y + bounds.height / 2.0)


def _is_near(bounds: RectPx, px: int, py: int) -> bool:
    """Same row as the word (within its height) and within reach along that row."""
    cx, cy = _center(bounds)
    half_h = max(MIN_ROW_HALF_HEIGHT_PX, bounds.height * 1.2)
    return abs(py - cy) <= half_h and abs(px - cx) <= ROW_REACH_PX + bounds.width / 2.0


def anchor_point(
    target: str,
    px: int,
    py: int,
    words: Sequence[OcrWordBox],
    *,
    region: RectPx | None = None,
) -> AnchorDecision:
    """Confirm or correct a click point using OCR words.

    `region`, when given, limits corrections to matches inside it (the target window or the
    model's hint area), so a name printed in another app never steals the click.
    """
    tokens = distinctive_tokens(target)
    if not tokens or not words:
        return AnchorDecision("unverifiable", px, py)
    # Score every word by which tokens it matches; the rarest-looking (longest) token leads.
    key = max(tokens, key=len)
    matches: list[OcrWordBox] = []
    for word in words:
        text = _clean(word.text)
        if len(text) >= 3 and _similar(key, text):
            matches.append(word)
    if not matches:
        return AnchorDecision("unverifiable", px, py)
    if any(_is_near(m.bounds, px, py) for m in matches):
        return AnchorDecision("confirmed", px, py, key)
    if region is not None:
        inside = [m for m in matches if _contains(region, *_center(m.bounds))]
        if not inside:
            return AnchorDecision("unverifiable", px, py)
        matches = inside
    best = min(matches, key=lambda m: math.dist(_center(m.bounds), (px, py)))
    bx, by = _center(best.bounds)
    return AnchorDecision("moved", round(bx), round(by), _clean(best.text))


def _contains(rect: RectPx, x: float, y: float) -> bool:
    return rect.x <= x < rect.x + rect.width and rect.y <= y < rect.y + rect.height
