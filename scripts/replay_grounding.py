"""Offline replay of the Phase 8 slow grounding lane against real failed-run frames.

Run: `. D:\\SKYFALL\\scripts\\env_d_drive.ps1; uv run python scripts/replay_grounding.py`

Each fixture is a real 1920x1080 desktop frame kept outside the repository (it holds private
data). For every case the script simulates what the Live model sends, a `box_2d` guess made from
the true box (each edge jittered by up to +-30 norm units, then inflated 1.3x), and runs
`GroundingLanes.slow` with a fake IPC (no UIA is available offline, so the lane uses the crop
path) against the configured Gemini grounder model. It then runs the same case with no hint. A
case is a hit when the resolved point lies inside the true box. The only network traffic is the
grounder's Gemini API calls. The API key is never printed.
"""

from __future__ import annotations

import asyncio
import gc
import random
import statistics
import sys
from dataclasses import dataclass
from pathlib import Path

from skyfall_brain.config import GroundingConfig, load_config
from skyfall_brain.os_control.fast_locator import FastVisualLocator
from skyfall_brain.os_control.grounding_lanes import BoxHint, GroundingLanes
from skyfall_brain.proto import (
    FramePacket,
    ImageFormat,
    OcrSnapshotPayload,
    RectPx,
    UiaNode,
    UiaTreeSnapshot,
)
from skyfall_brain.providers.gemini_live import (
    create_fast_grounder_client,
    create_genai_client,
    resolve_models,
)
from skyfall_brain.providers.visual_grounder import VisualGrounder

FIXTURE_DIR = Path("D:/SKYFALL/.toolchain/tmp/video_analysis/fixtures")
JITTER_NORM = 30.0
INFLATE = 1.3
SEED = 8


@dataclass(frozen=True, slots=True)
class Case:
    name: str
    fixture: str
    target: str
    box: tuple[int, int, int, int]  # true box in pixels: x0, y0, x1, y1


CASES: tuple[Case, ...] = (
    Case(
        "dune_tile",
        "dune_tile.png",
        "the YouTube video tile titled 'DUNE 3 IN IMAX WITH LASER!'",
        (840, 240, 1352, 596),
    ),
    Case(
        "miniplayer_close",
        "miniplayer_close.png",
        "the X close button in the top-right corner of the YouTube mini player",
        (1855, 779, 1887, 809),
    ),
    Case(
        "whatsapp_search",
        "whatsapp_search.png",
        "the 'Search or start a new chat' box in WhatsApp",
        (107, 130, 530, 180),
    ),
    Case(
        "zen_gmail_tab",
        "zen_gmail_tab.png",
        "the browser tab titled 'Inbox (23) ...' (Gmail)",
        (724, 55, 914, 82),
    ),
    Case(
        "desktop_recycle_bin",
        "desktop_folders.png",
        "the Recycle Bin desktop icon",
        (3, 820, 92, 890),
    ),
)


class OfflineIpc:
    """No daemon: empty UIA and OCR, and nothing under any point."""

    async def request_uia_snapshot(
        self,
        *,
        foreground_only: bool = True,
        target_hwnd: int | None = None,
        window_query: str | None = None,
        timeout_s: float = 3.0,
    ) -> UiaTreeSnapshot:
        return UiaTreeSnapshot(timestamp_ms=0, window_title="", process_id=0, nodes=[])

    async def request_ocr_snapshot(self, timeout_s: float = 3.0) -> OcrSnapshotPayload:
        return OcrSnapshotPayload(timestamp_ms=0, elapsed_ms=0, words=[])

    async def element_at_point(
        self, x_norm: float, y_norm: float, *, timeout_s: float = 1.5
    ) -> tuple[UiaNode | None, int]:
        return None, 0


def simulated_hint(box: tuple[int, int, int, int], vscreen: RectPx, rng: random.Random) -> BoxHint:
    """The Live model's guess: true box, each edge jittered by +-30 norm units, inflated 1.3x."""
    x0, y0, x1, y1 = box
    xn0 = x0 / (vscreen.width - 1) * 1000.0
    xn1 = x1 / (vscreen.width - 1) * 1000.0
    yn0 = y0 / (vscreen.height - 1) * 1000.0
    yn1 = y1 / (vscreen.height - 1) * 1000.0
    cx, cy = (xn0 + xn1) / 2.0, (yn0 + yn1) / 2.0
    hw, hh = (xn1 - xn0) / 2.0 * INFLATE, (yn1 - yn0) / 2.0 * INFLATE
    edges = [
        cy - hh + rng.uniform(-JITTER_NORM, JITTER_NORM),
        cx - hw + rng.uniform(-JITTER_NORM, JITTER_NORM),
        cy + hh + rng.uniform(-JITTER_NORM, JITTER_NORM),
        cx + hw + rng.uniform(-JITTER_NORM, JITTER_NORM),
    ]
    hint = BoxHint.parse(edges)
    if hint is None:
        raise RuntimeError("simulated hint was rejected")
    return hint


@dataclass(frozen=True, slots=True)
class Row:
    case: str
    mode: str
    hit: bool
    ms: float
    source: str
    detail: str


async def run_case(
    case: Case, grounder: VisualGrounder, cfg: GroundingConfig, *, hinted: bool, rng: random.Random
) -> Row:
    frame_path = FIXTURE_DIR / case.fixture
    data = frame_path.read_bytes()
    vscreen = RectPx(x=0, y=0, width=1920, height=1080)
    frame = FramePacket(
        seq=1,
        timestamp_ms=0,
        width=vscreen.width,
        height=vscreen.height,
        dirty_ratio=0.0,
        format=ImageFormat.PNG,
        data=data,
    )

    async def fetch() -> FramePacket | None:
        return frame

    lanes = GroundingLanes(
        locator=FastVisualLocator(),
        grounder=grounder,
        ipc=OfflineIpc(),
        config=cfg,
        virtual_screen=lambda: vscreen,
        fetch_frame=fetch,
        latest_frame=lambda: frame,
    )
    hint = simulated_hint(case.box, vscreen, rng) if hinted else None
    try:
        outcome = await lanes.slow(case.target, hint=hint, window_query=None)
        trace = dict(lanes.last_trace)
    finally:
        # One fixture at a time: drop the frame bytes before the next case starts.
        del lanes
        gc.collect()
    elapsed = float(trace.get("elapsed_ms", 0.0))
    stages = trace.get("stages_ms", {})
    mode = "hint" if hinted else "no hint"
    if outcome.point is None:
        return Row(case.name, mode, False, elapsed, "", f"{outcome.detail[:90]} {stages}")
    px, py = vscreen.norm_to_px(outcome.point.x_norm, outcome.point.y_norm)
    x0, y0, x1, y1 = case.box
    hit = x0 <= px <= x1 and y0 <= py <= y1
    return Row(case.name, mode, hit, elapsed, outcome.point.source, f"({px},{py})")


async def main() -> int:
    missing = [c.fixture for c in CASES if not (FIXTURE_DIR / c.fixture).is_file()]
    if missing:
        print(f"Missing fixtures in {FIXTURE_DIR}: {', '.join(missing)}", file=sys.stderr)
        return 2
    cfg = load_config()
    resolved = await resolve_models(
        create_genai_client(),
        preferred_live=cfg.models.live_stream_model,
        preferred_gate=cfg.models.fast_gate_model,
        fallback_gate=cfg.models.fast_gate_fallback,
    )
    grounder = VisualGrounder(client=create_fast_grounder_client(), gemini_model=resolved.fast_gate_model)
    print(f"grounder model: {resolved.fast_gate_model}  slow budget: {cfg.grounding.slow_budget_ms} ms\n")
    rng = random.Random(SEED)
    rows: list[Row] = []
    for case in CASES:
        for hinted in (True, False):
            rows.append(await run_case(case, grounder, cfg.grounding, hinted=hinted, rng=rng))
    print(f"{'case':<22}{'mode':<9}{'result':<7}{'ms':>8}  {'source':<34}detail")
    for row in rows:
        verdict = "HIT" if row.hit else "MISS"
        print(f"{row.case:<22}{row.mode:<9}{verdict:<7}{row.ms:>8.0f}  {row.source:<34}{row.detail}")
    for mode in ("hint", "no hint"):
        subset = [r for r in rows if r.mode == mode]
        hits = sum(r.hit for r in subset)
        print(
            f"\n{mode}: {hits}/{len(subset)} hit, median {statistics.median(r.ms for r in subset):.0f} ms, "
            f"max {max(r.ms for r in subset):.0f} ms"
        )
    return 0 if all(r.hit for r in rows if r.mode == "hint") else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
