"""Transient ink in the target's local coordinate space. No desktop input."""

from __future__ import annotations

import math
from itertools import pairwise

from skyfall_brain.proto import InkPathItem, RectPx

Point = tuple[float, float]
Strokes = list[list[Point]]

SHAPES = (
    "star",
    "heart",
    "triangle",
    "diamond",
    "rectangle",
    "square",
    "pentagon",
    "hexagon",
    "circle",
    "oval",
    "check mark",
    "checkmark",
    "cross",
    "underline",
    "line",
    "wave",
    "zigzag",
    "brackets",
    "arrow",
)


def _shape(name: str) -> Strokes:
    if name == "heart":
        return [
            [
                (
                    16 * math.sin(t) ** 3 / 18,
                    -(13 * math.cos(t) - 5 * math.cos(2 * t) - 2 * math.cos(3 * t) - math.cos(4 * t)) / 18,
                )
                for t in (i * math.tau / 80 for i in range(81))
            ]
        ]
    if name in {"checkmark", "check mark"}:
        return [[(-0.92, 0.02), (-0.32, 0.72), (0.94, -0.82)]]
    if name == "cross":
        return [[(-1, -1), (1, 1)], [(1, -1), (-1, 1)]]
    if name == "brackets":
        return [[(-0.72, -1), (-1, -1), (-1, 1), (-0.72, 1)], [(0.72, -1), (1, -1), (1, 1), (0.72, 1)]]
    if name in {"rectangle", "square"}:
        return [[(-1, -1), (1, -1), (1, 1), (-1, 1), (-1, -1)]]
    if name == "underline":
        return [[(-1, 1), (-0.4, 0.96), (0.32, 0.94), (1, 1)]]
    if name == "line":
        return [[(-1, 0), (1, 0)]]
    if name == "arrow":
        return [[(-1, 0), (1, 0), (0.58, -0.36)], [(1, 0), (0.58, 0.36)]]
    if name == "wave":
        return [[(i / 40 - 1, 0.24 * math.sin(i * math.tau / 20)) for i in range(81)]]
    if name == "zigzag":
        return [[(i / 4 - 1, 0.35 * (-1) ** i) for i in range(9)]]
    counts = {"star": 10, "triangle": 3, "diamond": 4, "pentagon": 5, "hexagon": 6, "circle": 80, "oval": 80}
    if name not in counts:
        raise ValueError("Provide a supported shape or a path.")
    count = counts[name]
    points = []
    for i in range(count + 1):
        angle = i * math.tau / count
        radius = 0.45 if name == "star" and i % 2 else 1.0
        points.append((radius * math.sin(angle), -radius * math.cos(angle)))
    return [points]


def _custom(raw: object) -> Strokes:
    if not isinstance(raw, list) or not 1 <= len(raw) <= 12:
        raise ValueError("Use one to twelve strokes.")
    result: Strokes = []
    total = 0
    for stroke in raw:
        if not isinstance(stroke, list) or len(stroke) < 2 or total + len(stroke) > 256:
            raise ValueError("Use at least two points per stroke and up to 256 total.")
        total += len(stroke)
        line = []
        for pair in stroke:
            if (
                not isinstance(pair, list)
                or len(pair) != 2
                or not all(type(v) in (int, float) and 0 <= v <= 1000 for v in pair)
            ):
                raise ValueError("Each point must contain two coordinates from 0 to 1000.")
            line.append((pair[0] / 500 - 1, pair[1] / 500 - 1))
        if len(set(line)) < 2:
            raise ValueError("A stroke needs two distinct points.")
        result.append(line)
    return result


def trace_item(
    name: str, raw: object, area: RectPx, desktop: RectPx, color: int, *, whole: bool
) -> InkPathItem:
    """Fit ink to the window or grounded element, preserving physical proportions."""
    paths = _custom(raw) if raw is not None else _shape(name)
    cx = area.x + area.width / 2
    cy = area.y + area.height / 2
    rx, ry = area.width / 2 + 9, area.height / 2 + 8
    if whole:
        rx = area.width * 0.46
        ry = area.height * 0.43
        if raw is None:
            rx = min(170.0, rx)
            ry = min(104.0, ry)
    if raw is None and name not in {
        "rectangle",
        "underline",
        "line",
        "wave",
        "zigzag",
        "brackets",
        "oval",
        "arrow",
    }:
        rx = ry = min(rx, ry) if whole else max(rx, ry)

    def project(point: Point) -> Point:
        x = 1000 * (cx + point[0] * rx - desktop.x) / max(1, desktop.width - 1)
        y = 1000 * (cy + point[1] * ry - desktop.y) / max(1, desktop.height - 1)
        return (max(0.0, min(1000.0, x)), max(0.0, min(1000.0, y)))

    strokes = [[project(p) for p in line] for line in paths]
    positions = [desktop.norm_to_px(x, y) for line in strokes for x, y in line]
    length = sum(math.dist(a, b) for a, b in pairwise(positions))
    if not 1 <= length <= 30000:
        raise ValueError("Drawing falls outside the screen or is too long.")
    return InkPathItem(strokes=strokes, color_rgb=color)
