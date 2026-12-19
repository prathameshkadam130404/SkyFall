"""Marks that follow the text itself: "highlight this paragraph", "circle the second sentence".

A box around a paragraph covers half the neighbouring text; a ragged last line leaves a big
empty corner. This works from the words the screen actually shows (Windows OCR word boxes):

1. find the words: the phrase the user named (a contiguous run of words, fuzzy per word), or the
   whole paragraph around a point;
2. group them into lines and take each line's exact extent;
3. trace one outline around the lines (a staircase where lines differ in length), pad it,
   round it with Chaikin smoothing and give it a slight hand-drawn wobble, ending with a
   small overshoot past the start like a pen loop.

The overlay replays the stroke like a pen, so the outline draws itself in a few hundred ms.
No model and no download: OCR is local and the geometry is plain arithmetic.
"""

from __future__ import annotations

import difflib
import itertools
import math
import re
import zlib
from collections.abc import Sequence
from dataclasses import dataclass

from skyfall_brain.proto import OcrWordBox, RectPx

Point = tuple[float, float]

PAD_X = 7
PAD_Y = 4
MIN_PHRASE_WORDS = 2
"""A one-word target is better served by the existing control marks."""
PARAGRAPH_WORDS = re.compile(r"\b(?:paragraph|passage|section|block of text|this text|these lines)\b", re.I)
_QUOTED = re.compile("[\"\u201c\u201d](.+?)[\"\u201c\u201d]|\u2018(.+?)\u2019|(?<!\\w)'(.+?)'(?!\\w)")
"""A quoted phrase; a straight single quote counts only outside words, so "don't" is not one."""
_NOISE = frozenset(
    {
        "highlight",
        "circle",
        "mark",
        "box",
        "underline",
        "the",
        "text",
        "line",
        "lines",
        "sentence",
        "words",
        "word",
        "that",
        "says",
        "saying",
        "reads",
        "starting",
        "with",
        "phrase",
        "paragraph",
        "passage",
        "section",
        "block",
        "begins",
        "beginning",
        "starts",
        "this",
        "these",
        "here",
        "about",
    }
)


@dataclass(frozen=True, slots=True)
class Line:
    left: int
    top: int
    right: int
    bottom: int

    @property
    def height(self) -> int:
        return self.bottom - self.top


def _norm(word: str) -> str:
    return re.sub(r"[^\w]", "", word.casefold())


def _same(a: str, b: str) -> bool:
    if not a or not b:
        return False
    if a == b:
        return True
    return len(a) >= 4 and difflib.SequenceMatcher(None, a, b).ratio() >= 0.8


def phrase_words(description: str) -> list[str]:
    """The words to look for: a quoted part if there is one, else the description minus
    words that only say what kind of mark to draw."""
    quoted = _QUOTED.search(description)
    source = next((g for g in quoted.groups() if g), description) if quoted else description
    words = [_norm(w) for w in source.split()]
    if quoted:
        return [w for w in words if w]
    return [w for w in words if w and w not in _NOISE]


def reading_order(words: Sequence[OcrWordBox]) -> list[OcrWordBox]:
    """Words top to bottom, left to right within a line."""
    rows = group_lines(words)
    return [w for row in rows for w in sorted(row, key=lambda w: w.bounds.x)]


def group_lines(words: Sequence[OcrWordBox]) -> list[list[OcrWordBox]]:
    """Words sharing most of their height belong to one line."""
    rows: list[list[OcrWordBox]] = []
    for word in sorted(words, key=lambda w: (w.bounds.y + w.bounds.height / 2, w.bounds.x)):
        mid = word.bounds.y + word.bounds.height / 2
        for row in rows:
            ref = row[0].bounds
            if abs(mid - (ref.y + ref.height / 2)) <= max(ref.height, word.bounds.height) * 0.5:
                row.append(word)
                break
        else:
            rows.append([word])
    return rows


def find_phrase(words: Sequence[OcrWordBox], wanted: Sequence[str]) -> list[OcrWordBox]:
    """The contiguous run of on-screen words that best matches `wanted` (most words matched,
    then the earliest); empty when fewer than two thirds of the words match."""
    if len(wanted) < MIN_PHRASE_WORDS:
        return []
    ordered = reading_order(words)
    texts = [_norm(w.text) for w in ordered]
    best: tuple[int, int] = (0, -1)
    span = len(wanted)
    for start in range(len(ordered)):
        if not _same(texts[start], wanted[0]) and not _same(texts[start], wanted[min(1, span - 1)]):
            continue
        hits = sum(1 for i, w in enumerate(wanted) if start + i < len(texts) and _same(texts[start + i], w))
        if hits > best[0]:
            best = (hits, start)
    hits, start = best
    if start < 0 or hits * 3 < span * 2:
        return []
    return ordered[start : start + span]


def paragraph_at(words: Sequence[OcrWordBox], x: int, y: int) -> list[OcrWordBox]:
    """The block of lines around a point: lines are added above and below while the gap stays
    under one line height and the left edges stay aligned (a new indent or a heading ends it)."""
    rows = sorted(group_lines(words), key=lambda r: min(w.bounds.y for w in r))
    if not rows:
        return []
    lines = [_line_of(r) for r in rows]

    def distance(line: Line) -> float:
        dx = max(line.left - x, 0, x - line.right)
        dy = max(line.top - y, 0, y - line.bottom)
        return math.hypot(dx, dy)

    home = min(range(len(lines)), key=lambda i: distance(lines[i]))
    if distance(lines[home]) > max(40, lines[home].height * 2):
        return []

    def joins(upper: Line, lower: Line) -> bool:
        gap = lower.top - upper.bottom
        size = max(upper.height, lower.height)
        return gap <= size * 1.0 and abs(lower.left - upper.left) <= size * 1.5

    first = last = home
    while first > 0 and joins(lines[first - 1], lines[first]):
        first -= 1
    while last + 1 < len(lines) and joins(lines[last], lines[last + 1]):
        last += 1
    return [w for row in rows[first : last + 1] for w in row]


def _line_of(row: Sequence[OcrWordBox]) -> Line:
    return Line(
        left=min(w.bounds.x for w in row),
        top=min(w.bounds.y for w in row),
        right=max(w.bounds.x + w.bounds.width for w in row),
        bottom=max(w.bounds.y + w.bounds.height for w in row),
    )


def line_extents(words: Sequence[OcrWordBox]) -> list[Line]:
    """One exact rectangle per text line, top to bottom."""
    return sorted((_line_of(r) for r in group_lines(words)), key=lambda line: line.top)


def outline(lines: Sequence[Line]) -> list[Point]:
    """A closed staircase outline around stacked lines, padded, with gaps between lines closed."""
    if not lines:
        return []
    padded = [Line(ln.left - PAD_X, ln.top - PAD_Y, ln.right + PAD_X, ln.bottom + PAD_Y) for ln in lines]
    # Meet halfway across the gap between consecutive lines.
    tops = [padded[0].top]
    bottoms: list[int] = []
    for upper, lower in itertools.pairwise(padded):
        mid = (upper.bottom + lower.top) // 2
        bottoms.append(mid)
        tops.append(mid)
    bottoms.append(padded[-1].bottom)
    right: list[Point] = []
    left: list[Point] = []
    for ln, top, bottom in zip(padded, tops, bottoms, strict=True):
        right += [(ln.right, top), (ln.right, bottom)]
        left += [(ln.left, top), (ln.left, bottom)]
    return [*right, *reversed(left)]


def chaikin(points: Sequence[Point], rounds: int = 3) -> list[Point]:
    """Corner-cutting on a closed polygon: rounds the staircase into a soft hand-drawn shape."""
    pts = list(points)
    for _ in range(rounds):
        if len(pts) < 3:
            break
        nxt: list[Point] = []
        for (ax, ay), (bx, by) in zip(pts, pts[1:] + pts[:1], strict=True):
            nxt.append((0.75 * ax + 0.25 * bx, 0.75 * ay + 0.25 * by))
            nxt.append((0.25 * ax + 0.75 * bx, 0.25 * ay + 0.75 * by))
        pts = nxt
    return pts


def simplify(points: Sequence[Point], tolerance: float = 0.6) -> list[Point]:
    """Drop points that sit (almost) on the straight line from the last kept point to the next
    one, so straight runs shrink to their ends while rounded corners keep their points."""
    if len(points) < 4:
        return list(points)
    kept = [points[0]]
    for cur, nxt in itertools.pairwise(points[1:]):
        base = kept[-1]
        cross = (cur[0] - base[0]) * (nxt[1] - base[1]) - (cur[1] - base[1]) * (nxt[0] - base[0])
        if abs(cross) / max(1e-6, math.dist(base, nxt)) > tolerance:
            kept.append(cur)
    kept.append(points[-1])
    return kept


def hand_drawn(points: Sequence[Point], seed: int, wobble: float = 1.6) -> list[Point]:
    """Low-frequency wobble (same input, same drawing) and a short overshoot past the start."""
    if len(points) < 3:
        return list(points)
    phase = (seed % 997) / 997 * math.tau
    out: list[Point] = []
    n = len(points)
    cx = sum(p[0] for p in points) / n
    cy = sum(p[1] for p in points) / n
    for i, (x, y) in enumerate(points):
        t = i / n * math.tau
        r = wobble * (math.sin(2 * t + phase) + 0.5 * math.sin(5 * t + 2 * phase))
        dx, dy = x - cx, y - cy
        length = math.hypot(dx, dy) or 1.0
        out.append((x + dx / length * r, y + dy / length * r))
    overshoot = max(2, n // 12)
    out += out[1 : overshoot + 1]
    return out


def text_outline(lines: Sequence[Line], key: str) -> list[Point]:
    """The finished pen path (screen pixels) around these lines."""
    seed = zlib.crc32(key.encode("utf-8"))
    return hand_drawn(simplify(chaikin(outline(lines))), seed)


def to_norm(path: Sequence[Point], desktop: RectPx) -> list[Point]:
    """Screen pixels to SkyFall's 0..1000 virtual-desktop coordinates, clamped."""
    w = max(1, desktop.width - 1)
    h = max(1, desktop.height - 1)
    return [
        (
            max(0.0, min(1000.0, (x - desktop.x) / w * 1000.0)),
            max(0.0, min(1000.0, (y - desktop.y) / h * 1000.0)),
        )
        for x, y in path
    ]


def text_target(description: str) -> bool:
    """Does this mark name text (a quoted phrase, several words, or a paragraph)?"""
    return bool(
        _QUOTED.search(description)
        or PARAGRAPH_WORDS.search(description)
        or len(phrase_words(description)) >= 3
    )


def lines_for(words: Sequence[OcrWordBox], description: str, near: tuple[int, int] | None) -> list[Line]:
    """The text lines a mark should follow, or [] when the words are not on screen."""
    wanted = phrase_words(description)
    found = find_phrase(words, wanted)
    if not found and near is not None and PARAGRAPH_WORDS.search(description):
        found = paragraph_at(words, near[0], near[1])
    elif found and PARAGRAPH_WORDS.search(description):
        # "The paragraph starting with ...": the named words pick the paragraph.
        first = found[0].bounds
        found = paragraph_at(words, first.x + first.width // 2, first.y + first.height // 2) or found
    return line_extents(found)
