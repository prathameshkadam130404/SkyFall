"""One-shot, display-only Freefall planning. No model SDKs shared across the two environments."""

from __future__ import annotations

import asyncio
import json
import math
import os
import subprocess
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from skyfall_brain import paths
from skyfall_brain.notes import NoteBoard
from skyfall_brain.proto import (
    AnnotationItem,
    ArrowGuideItem,
    AssistantPointerItem,
    CircleTargetItem,
    FloatingLabelItem,
    FramePacket,
    HighlightBoxItem,
    RectPx,
)

ROOT = paths.ROOT
REPO = ROOT / ".toolchain/freefall-0.2.0"
PYTHON = ROOT / ".toolchain/freefall-env/Scripts/python.exe"
COMMIT = "e92774592e0f7502c630040acdf3fe2df6da1872"
COLOR = 0xFF4D6D


class Mark(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: str
    args: dict[str, Any]


class GuideResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    answer: str = Field(max_length=440)
    marks: list[Mark] = Field(max_length=12)
    turns: int = Field(ge=1, le=2)
    last_turn_usage: dict[str, int]

    def render(self, frame: FramePacket, screen: RectPx) -> list[AnnotationItem]:
        """Convert screenshot pixels to the full virtual desktop, including negative origins."""
        items: list[AnnotationItem] = []
        sx, sy = 1000 / max(1, frame.width - 1), 1000 / max(1, frame.height - 1)

        def coord(value: object, scale: float) -> float:
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise ValueError("Invalid annotation coordinate")
            return max(0.0, min(1000.0, value * scale))

        for m in self.marks:
            a = m.args
            label = str(a.get("label") or a.get("text") or "")[:180]
            if m.kind in {"arrow", "line"}:
                items.append(
                    ArrowGuideItem(
                        from_x_norm=coord(a["x1"], sx),
                        from_y_norm=coord(a["y1"], sy),
                        to_x_norm=coord(a["x2"], sx),
                        to_y_norm=coord(a["y2"], sy),
                        color_rgb=COLOR,
                    )
                )
                continue
            if "x" not in a or "y" not in a:
                continue
            x, y = coord(a["x"], sx), coord(a["y"], sy)
            if m.kind in {"point_at", "circle", "step"}:
                radius = round(coord(a["r"], sx) * screen.width / 1000) if "r" in a else 38
                items.append(
                    CircleTargetItem(
                        x_norm=x,
                        y_norm=y,
                        radius_px=max(12, min(400, radius)),
                        color_rgb=COLOR,
                        label=label or None,
                    )
                )
            elif m.kind in {"box", "highlight", "ellipse"}:
                w, h = min(1000 - x, coord(a["w"], sx)), min(1000 - y, coord(a["h"], sy))
                if w > 0 and h > 0:
                    items.append(
                        HighlightBoxItem(
                            x_norm=x, y_norm=y, w_norm=w, h_norm=h, color_rgb=COLOR, label=label or None
                        )
                    )
            elif label and m.kind in {"label", "card", "text", "answer"}:
                items.append(FloatingLabelItem(x_norm=x, y_norm=y, text=label, color_rgb=0x455263))
        # Use the first visual reference for both the answer and the independent tip.
        for item in items:
            if isinstance(item, CircleTargetItem):
                anchor = (item.x_norm, item.y_norm)
            elif isinstance(item, HighlightBoxItem):
                anchor = (item.x_norm + item.w_norm / 2, item.y_norm + item.h_norm / 2)
            elif isinstance(item, ArrowGuideItem):
                anchor = (item.to_x_norm, item.to_y_norm)
            else:
                continue
            if self.answer and any(m.kind == "answer" and "x" not in m.args for m in self.marks):
                board = NoteBoard()
                board.put(ref=None, anchor=anchor, text=self.answer, scale=1.0)
                items.extend(board.labels(screen))
            items.append(AssistantPointerItem(x_norm=anchor[0], y_norm=anchor[1]))
            break
        return items


class FreefallGuide:
    """Start a bounded helper per request. Keep the provider key off the command line and disk."""

    def __init__(self, model: str, key: str, *, fixture: bool = False) -> None:
        if not PYTHON.is_file() or not REPO.is_dir():
            raise RuntimeError("Run scripts/freefall_windows.ps1 -Build to install Freefall Guide.")
        for args, expected in [(["rev-parse", "HEAD"], COMMIT), (["status", "--porcelain"], "")]:
            out = subprocess.check_output(["git", "-C", str(REPO), *args], text=True, timeout=8)
            if out.strip() != expected:
                raise RuntimeError("Freefall Guide requires a clean pinned v0.2.0 checkout")
        if not fixture and not key.strip():
            raise ValueError("A Gemini key is required for Freefall Guide.")
        self._fixture = fixture
        self._key = "" if fixture else key
        self.model = model

    async def ask(self, question: str, frame: FramePacket, previous: str = "") -> GuideResult:
        env = {
            k: v
            for k, v in os.environ.items()
            if k.upper() in {"SYSTEMROOT", "WINDIR", "TEMP", "TMP", "PATH", "COMSPEC", "SYSTEMDRIVE"}
        }
        env["USERPROFILE"] = str(ROOT / ".toolchain/freefall-env")
        header = json.dumps(
            dict(
                question=question[:2000],
                width=frame.width,
                height=frame.height,
                model=self.model,
                key=self._key,
                previous=previous[:640],
            )
        ).encode()
        proc = await asyncio.create_subprocess_exec(
            str(PYTHON),
            "-I",
            str(ROOT / "scripts/freefall_guide.py"),
            *(["--fixture"] if self._fixture else []),
            env=env,
            cwd=REPO,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            output, _ = await asyncio.wait_for(proc.communicate(header + b"\n" + frame.data), timeout=30)
            if proc.returncode or len(output) > 65536:
                raise RuntimeError("Guide failed. Check model access, connection and Freefall installation.")
            return GuideResult.model_validate_json(output)
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
