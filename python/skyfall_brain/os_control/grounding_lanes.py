"""Target grounding lanes shared by the orchestrator (Phase 8).

The Live model sees the screen and names a target, optionally with its own `box_2d` guess.
This module turns that into a verified point:

* fast lane: local UIA + OCR scoped to the box hint (no model call);
* slow lane: a grounding model on a full-resolution crop around the hint, then Set-of-Mark.

A box hint is never clicked blindly. It narrows the search; a UIA/OCR match or the slow lane
must confirm it.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import math
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Protocol, runtime_checkable

from PIL import Image

from skyfall_brain.config import GroundingConfig
from skyfall_brain.os_control.fast_locator import (
    INTERACTIVE_CONTROL_TYPES,
    GroundingCandidate,
    LocatorIpcProtocol,
    Region,
    RegionElements,
    ResolvedTarget,
    bounds_center_norm,
    ocr_click_norm,
    same_element_bounds,
    score_region_elements,
    select_accepted_in_hint,
)
from skyfall_brain.os_control.text_anchor import anchor_point
from skyfall_brain.proto import FramePacket, ImageFormat, NormRect, RectPx, UiaNode
from skyfall_brain.providers.visual_grounder import ImageWindow, VisualTargetResult

# A hint covering more than this fraction of the virtual desktop is too vague to scope a search.
MAX_HINT_AREA_FRACTION = 0.6


# After a cloud hit, local OCR checks that the named target is printed at the chosen spot.
TEXT_CHECK_BUDGET_S = 1.5
TEXT_CHECK_HINT_RATIO = 1.5
TEXT_CHECK_HINT_MARGIN = 60.0
ON_DEVICE_BACKEND = "ondevice:"
AGREE_NORM = 25.0
"""Two answers closer than this (0..1000 of the screen, about one icon) point at the same thing."""
ARBITER_MARGIN_NORM = 40.0
SUPPORT_RATIO = 0.5
SUPPORT_MARGIN_NORM = 25.0
"""A crop answer inside the Live model's box grown by this much is where the model looked; one
outside it usually means the crop did not show the target and the model pointed at something."""
ARBITER_TIMEOUT_S = 3.0
FAR_HINT_RATIO = 1.5
FAR_HINT_MARGIN = 60.0
"""A name match outside the model's box grown by this much is another element with the same
name (a button behind a dialog, a second toolbar): the visual lane decides instead."""


POSITIONAL_CONTROLS = frozenset({"slider", "progressbar", "progress bar", "scrollbar", "scroll bar"})
"""Controls where the clicked spot matters, not just the control (a seek bar, a volume slider)."""


def positional_spot(control_type: str, bounds: RectPx, hint: BoxHint, vscreen: RectPx) -> bool:
    """True when the model's box marks one spot on a long positional control: click there,
    not at the control's middle. The box must lie inside the control and be much narrower."""
    if control_type.casefold() not in POSITIONAL_CONTROLS or vscreen.width <= 0 or vscreen.height <= 0:
        return False
    x0 = (bounds.x - vscreen.x) * 1000.0 / vscreen.width
    x1 = (bounds.x + bounds.width - vscreen.x) * 1000.0 / vscreen.width
    y0 = (bounds.y - vscreen.y) * 1000.0 / vscreen.height
    y1 = (bounds.y + bounds.height - vscreen.y) * 1000.0 / vscreen.height
    cx, cy = hint.center
    if not (x0 - 2 <= cx <= x1 + 2 and y0 - 2 <= cy <= y1 + 2):
        return False
    narrow_x = (hint.xmax - hint.xmin) * 3 <= (x1 - x0)
    narrow_y = (hint.ymax - hint.ymin) * 3 <= (y1 - y0)
    return narrow_x or narrow_y


@dataclass(frozen=True, slots=True)
class BoxHint:
    """The Live model's own `box_2d` guess: `[ymin, xmin, ymax, xmax]` in 0..1000 of the frame.

    Live frames cover the whole virtual desktop, so these are virtual-desktop norm coordinates.
    """

    ymin: float
    xmin: float
    ymax: float
    xmax: float

    @classmethod
    def parse(cls, raw: Any) -> BoxHint | None:
        """Validate a model-supplied box. Returns None for anything malformed or too vague."""
        if not isinstance(raw, (list, tuple)) or len(raw) != 4:
            return None
        vals: list[float] = []
        for v in raw:
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(float(v)):
                return None
            vals.append(min(1000.0, max(0.0, float(v))))
        y0, x0, y1, x1 = vals
        ymin, ymax = sorted((y0, y1))
        xmin, xmax = sorted((x0, x1))
        if ymax - ymin < 1.0 and xmax - xmin < 1.0:
            # A point: give it a small extent so it can still scope a search.
            ymin, ymax, xmin, xmax = ymin - 4.0, ymax + 4.0, xmin - 4.0, xmax + 4.0
        hint = cls(max(0.0, ymin), max(0.0, xmin), min(1000.0, ymax), min(1000.0, xmax))
        if hint.width * hint.height > MAX_HINT_AREA_FRACTION * 1_000_000:
            return None
        return hint

    @property
    def width(self) -> float:
        return self.xmax - self.xmin

    @property
    def height(self) -> float:
        return self.ymax - self.ymin

    @property
    def center(self) -> tuple[float, float]:
        """(x_norm, y_norm)."""
        return ((self.xmin + self.xmax) / 2.0, (self.ymin + self.ymax) / 2.0)

    def to_norm_rect(self) -> NormRect:
        return NormRect(x_norm=self.xmin, y_norm=self.ymin, w_norm=self.width, h_norm=self.height)

    def expanded(self, ratio: float, min_margin: float) -> BoxHint:
        """Grow each side by `max(ratio * size, min_margin)`, clamped to 0..1000."""
        mx = max(self.width * ratio, min_margin)
        my = max(self.height * ratio, min_margin)
        return BoxHint(
            max(0.0, self.ymin - my),
            max(0.0, self.xmin - mx),
            min(1000.0, self.ymax + my),
            min(1000.0, self.xmax + mx),
        )

    def contains(self, x_norm: float, y_norm: float) -> bool:
        return self.xmin <= x_norm <= self.xmax and self.ymin <= y_norm <= self.ymax


class LocatorProtocol(Protocol):
    """Subset of `FastVisualLocator` used for target resolution (spec §5)."""

    def invalidate(self) -> None: ...

    async def prewarm(self, ipc: LocatorIpcProtocol, /) -> None: ...

    async def resolve_fast(
        self,
        target: str | None,
        /,
        *,
        hint_x_norm: float | None,
        hint_y_norm: float | None,
        ipc: LocatorIpcProtocol,
        virtual_screen: RectPx,
        latest_frame: FramePacket | None,
        window_query: str | None = None,
    ) -> ResolvedTarget | None: ...

    async def candidates(
        self,
        target: str | None,
        /,
        *,
        ipc: LocatorIpcProtocol,
        virtual_screen: RectPx,
        window_query: str | None = None,
        limit: int = 40,
    ) -> Sequence[GroundingCandidate]: ...


class GrounderProtocol(Protocol):
    """Subset of `VisualGrounder` used for target resolution (spec §5.6-5.7)."""

    async def locate(self, jpeg_bytes: bytes, target_description: str, /) -> VisualTargetResult: ...

    async def locate_with_som(
        self,
        frame_jpeg: bytes,
        target: str,
        candidates: Sequence[GroundingCandidate],
        /,
        *,
        virtual_screen: RectPx,
    ) -> VisualTargetResult: ...


@runtime_checkable
class CrossCheckProtocol(Protocol):
    """Optional `VisualGrounder` capability: ask only the on-device model, or only the cloud.

    The on-device model always answers with a point, even when the crop it was given does not
    show the target, so its crop answers are checked against the whole screen."""

    async def on_device_only(self, image: bytes, target: str, /) -> VisualTargetResult | None: ...

    async def cloud_only(
        self, image: bytes, target: str, /, *, refine: bool = True
    ) -> VisualTargetResult: ...


@dataclass(frozen=True, slots=True)
class ResolvedPoint:
    """A grounded on-screen target in normalized virtual-desktop coordinates."""

    x_norm: float
    y_norm: float
    radius_px: int
    source: str
    elapsed_ms: float
    window_hwnd: int = 0
    bounds: RectPx | None = None
    label: str = ""
    control_type: str = ""
    automation_id: str = ""
    far_from_hint: bool = False
    """A name match well away from the model's box: possibly another element with that name."""


def _dist(a: tuple[float, float], b: tuple[float, float]) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def radius_for_bounds(bounds: RectPx) -> int:
    return max(36, min(320, max(bounds.width, bounds.height) // 2 + 16))


def nearest_candidate(
    candidates: Sequence[GroundingCandidate],
    x_norm: float,
    y_norm: float,
    vscreen: RectPx,
) -> GroundingCandidate | None:
    best: tuple[float, GroundingCandidate] | None = None
    for cand in candidates:
        cx, cy = bounds_center_norm(cand.bounds, vscreen)
        dist = math.hypot(cx - x_norm, cy - y_norm)
        if best is None or dist < best[0]:
            best = (dist, cand)
    if best is None or best[0] > 25.0:
        return None
    return best[1]


# --------------------------------------------------------------------------------------------
# Two-lane resolver
# --------------------------------------------------------------------------------------------

MIN_CROP_PX = 480
HINT_SIZE_MULTIPLE = 3.0
MAX_MULTIPLE_CROP_PX = 1280
"""A wider crop is downscaled for the model, so the 3x-hint rule is capped at this width."""
MAX_CROP_JPEG_SIDE_PX = 1280
MISS_TTL_S = 30.0
MISS_CACHE_MAX = 64
MISS_HINT_TOLERANCE_NORM = 15.0
PLAUSIBLE_CANDIDATE_SCORE = 40.0
MAX_OUTCOME_CANDIDATES = 3
SOM_MIN_CANDIDATES = 2
SOM_MAX_CANDIDATES = 40
_CANDIDATE_WAIT_S = 0.3
_ELEMENT_PROBE_S = 0.35
_HARD_FAILURE_BACKENDS = frozenset({"fallback_exhausted", "frame_decode"})


class LanesIpcProtocol(LocatorIpcProtocol, Protocol):
    """UIA snapshots (via `LocatorIpcProtocol`) plus the native hit test at a point."""

    async def element_at_point(
        self, x_norm: float, y_norm: float, *, timeout_s: float = 1.5
    ) -> tuple[UiaNode | None, int]: ...


@runtime_checkable
class RegionLocatorProtocol(Protocol):
    """Optional `FastVisualLocator` capability: raw UIA/OCR elements inside a normalized region."""

    async def region_elements(
        self,
        *,
        ipc: LocatorIpcProtocol,
        virtual_screen: RectPx,
        region: Region,
        window_query: str | None = None,
    ) -> RegionElements: ...


@runtime_checkable
class CropGrounderProtocol(Protocol):
    """Optional `VisualGrounder` capability: one model call on a tight crop, no zoom cascade."""

    async def locate_crop(self, crop_jpeg: bytes, target_description: str, /) -> VisualTargetResult: ...


@dataclass(frozen=True, slots=True)
class SlowOutcome:
    """Result of the cloud lane. `candidates` is only filled on a miss that has real ambiguity."""

    point: ResolvedPoint | None
    candidates: tuple[GroundingCandidate, ...]
    detail: str


@dataclass(slots=True)
class _SlowState:
    """What the slow lane has learnt so far; survives a budget timeout."""

    candidates: list[GroundingCandidate] = field(default_factory=list)
    hard_failures: int = 0
    clean_misses: int = 0
    stages: dict[str, float] = field(default_factory=dict)


def crop_window(hint: BoxHint, frame_w: int, frame_h: int, cfg: GroundingConfig) -> ImageWindow:
    """Pixel window for the slow-lane crop around `hint`, in frame pixel space.

    At least the expanded hint, at least ~3x the hint (capped at 1280 px so the model does not get
    a downscaled crop) and at least 480x480 px; centred on the hint and shifted to stay inside the
    frame. Because Live frames cover the whole virtual desktop, a negative virtual-screen origin
    only matters when pixels are mapped back to desktop coordinates (see `GroundingLanes`).
    """
    exp = hint.expanded(cfg.hint_margin_ratio, cfg.hint_min_margin_norm)
    hint_w = hint.width / 1000.0 * frame_w
    hint_h = hint.height / 1000.0 * frame_h
    want_w = max(
        exp.width / 1000.0 * frame_w, min(HINT_SIZE_MULTIPLE * hint_w, MAX_MULTIPLE_CROP_PX), MIN_CROP_PX
    )
    want_h = max(
        exp.height / 1000.0 * frame_h, min(HINT_SIZE_MULTIPLE * hint_h, MAX_MULTIPLE_CROP_PX), MIN_CROP_PX
    )
    # Stay within what the model sees at full detail (one call, no zoom cascade) whenever the hint fits.
    want_w = min(want_w, max(float(MAX_MULTIPLE_CROP_PX), hint_w * 1.1))
    want_h = min(want_h, max(float(MAX_MULTIPLE_CROP_PX), hint_h * 1.1))
    width = max(1, min(frame_w, round(want_w)))
    height = max(1, min(frame_h, round(want_h)))
    cx_n, cy_n = hint.center
    cx = cx_n / 1000.0 * max(1, frame_w - 1)
    cy = cy_n / 1000.0 * max(1, frame_h - 1)
    left = max(0, min(frame_w - width, round(cx - width / 2.0)))
    top = max(0, min(frame_h - height, round(cy - height / 2.0)))
    return ImageWindow(left, top, width, height, frame_w, frame_h)


def _open_frame(frame: FramePacket) -> Image.Image:
    if frame.format is ImageFormat.RAW_BGRA:
        raw = Image.frombuffer("RGBA", (frame.width, frame.height), frame.data, "raw", "BGRA", 0, 1)
        return raw.convert("RGB")
    with Image.open(io.BytesIO(frame.data)) as img:
        return img.convert("RGB")


def build_crop(frame: FramePacket, hint: BoxHint, cfg: GroundingConfig) -> tuple[bytes, ImageWindow]:
    """Decode `frame`, crop the hint window and return `(jpeg, window)`. Blocking: use a thread."""
    rgb = _open_frame(frame)
    window = crop_window(hint, rgb.width, rgb.height, cfg)
    crop = rgb.crop(window.box())
    if crop.width > MAX_CROP_JPEG_SIDE_PX * 2:
        ratio = MAX_CROP_JPEG_SIDE_PX * 2 / crop.width
        crop = crop.resize(
            (MAX_CROP_JPEG_SIDE_PX * 2, max(1, round(crop.height * ratio))), Image.Resampling.LANCZOS
        )
    out = io.BytesIO()
    crop.save(out, format="JPEG", quality=90)
    return out.getvalue(), window


def _contains_px(bounds: RectPx, px: int, py: int) -> bool:
    return bounds.x <= px < bounds.x + bounds.width and bounds.y <= py < bounds.y + bounds.height


def _region(hint: BoxHint, cfg: GroundingConfig) -> Region:
    exp = hint.expanded(cfg.hint_margin_ratio, cfg.hint_min_margin_norm)
    return (exp.xmin, exp.ymin, exp.xmax, exp.ymax)


def _norm_source(source: str) -> str:
    return {"local_uia": "uia", "local_winrt_ocr": "ocr"}.get(source, source)


def _dedupe_candidates(ranked: Sequence[GroundingCandidate]) -> list[GroundingCandidate]:
    kept: list[GroundingCandidate] = []
    for cand in sorted(ranked, key=lambda c: c.score, reverse=True):
        if any(same_element_bounds(cand.bounds, k.bounds) for k in kept):
            continue
        kept.append(cand)
    return kept


class GroundingLanes:
    """Fast (local) and slow (cloud) target resolution with a screen-state miss cache."""

    def __init__(
        self,
        *,
        locator: LocatorProtocol,
        grounder: GrounderProtocol | None,
        ipc: LanesIpcProtocol,
        config: GroundingConfig,
        virtual_screen: Callable[[], RectPx],
        fetch_frame: Callable[[], Awaitable[FramePacket | None]],
        latest_frame: Callable[[], FramePacket | None],
    ) -> None:
        self._locator = locator
        self._grounder = grounder
        self._ipc = ipc
        self._cfg = config
        self._virtual_screen = virtual_screen
        self._fetch_frame = fetch_frame
        self._latest_frame = latest_frame
        self._screen_token = 0
        self._misses: dict[
            tuple[str, str | None, int], tuple[tuple[float, float] | None, float, SlowOutcome]
        ] = {}
        self.last_trace: dict[str, Any] = {}

    # ------------------------------------------------------------------ public

    def note_screen_changed(self) -> None:
        """Mark the screen as changed: earlier misses no longer block a retry."""
        self._screen_token += 1
        self._misses.clear()

    async def fast(
        self, target: str, *, hint: BoxHint | None, window_query: str | None
    ) -> ResolvedPoint | None:
        """Local lane: UIA/OCR scoped to the hint, then the strict global matcher. Never raises."""
        t0 = time.monotonic()
        trace = self._new_trace("fast", target, hint, window_query)
        point: ResolvedPoint | None = None
        try:
            async with asyncio.timeout(self._cfg.fast_budget_ms / 1000.0):
                point = await self._fast_inner(target, hint, window_query, t0, trace)
            trace["outcome"] = "hit" if point is not None else "miss"
        except TimeoutError:
            trace["outcome"] = "timeout"
        except Exception as exc:
            trace["outcome"] = "error"
            trace["detail"] = f"{type(exc).__name__}: {exc}"
        self._finish_trace(trace, t0, point)
        return point

    async def slow(self, target: str, *, hint: BoxHint | None, window_query: str | None) -> SlowOutcome:
        """Cloud lane: model on a hint crop, then Set-of-Mark, then full frame. Never raises."""
        t0 = time.monotonic()
        trace = self._new_trace("slow", target, hint, window_query)
        key = self._miss_key(target, window_query)
        cached = self._cached_miss(key, hint)
        if cached is not None:
            trace["outcome"] = "cached_miss"
            self._finish_trace(trace, t0, None)
            return cached
        if self._grounder is None:
            trace["outcome"] = "unavailable"
            self._finish_trace(trace, t0, None)
            return SlowOutcome(None, (), "No visual grounder is configured")

        state = _SlowState()
        outcome: SlowOutcome
        try:
            async with asyncio.timeout(self._cfg.slow_budget_ms / 1000.0):
                outcome = await self._slow_inner(target, hint, window_query, t0, state)
            trace["outcome"] = "hit" if outcome.point is not None else "miss"
        except TimeoutError:
            trace["outcome"] = "timeout"
            outcome = SlowOutcome(
                None,
                self._ambiguous(state.candidates),
                f"Visual lookup timed out after {self._cfg.slow_budget_ms} ms",
            )
        except Exception as exc:
            trace["outcome"] = "error"
            trace["detail"] = f"{type(exc).__name__}: {exc}"
            outcome = SlowOutcome(None, self._ambiguous(state.candidates), f"Visual lookup failed: {exc}")
        if outcome.point is not None:
            checked = await self._check_text(target, outcome.point, hint)
            if checked is not outcome.point:
                trace["text_anchor"] = "moved"
                outcome = SlowOutcome(checked, outcome.candidates, outcome.detail)
        trace["stages_ms"] = dict(state.stages)
        if (
            outcome.point is None
            and trace["outcome"] == "miss"
            and state.hard_failures == 0
            and state.clean_misses
        ):
            self._remember_miss(key, hint, outcome)
        self._finish_trace(trace, t0, outcome.point)
        return outcome

    async def _check_text(self, target: str, point: ResolvedPoint, hint: BoxHint | None) -> ResolvedPoint:
        """Confirm a cloud hit against on-screen text; move it to the printed name if off-row."""
        read = getattr(self._locator, "ocr_words", None)
        if read is None or point.source.startswith(("uia", "local", "ocr")):
            return point
        vscreen = self._virtual_screen()
        px, py = vscreen.norm_to_px(point.x_norm, point.y_norm)
        region: RectPx | None = None
        if hint is not None:
            wide = hint.expanded(TEXT_CHECK_HINT_RATIO, TEXT_CHECK_HINT_MARGIN)
            x0, y0 = vscreen.norm_to_px(wide.xmin, wide.ymin)
            x1, y1 = vscreen.norm_to_px(wide.xmax, wide.ymax)
            region = RectPx(x=x0, y=y0, width=max(1, x1 - x0), height=max(1, y1 - y0))
        try:
            async with asyncio.timeout(TEXT_CHECK_BUDGET_S):
                words = await read(self._ipc, region) if region is not None else await read(self._ipc)
        except Exception:
            return point
        decision = anchor_point(target, px, py, words, region=region)
        if decision.verdict != "moved":
            return point
        xn = (decision.x_px - vscreen.x) * 1000.0 / max(1, vscreen.width - 1)
        yn = (decision.y_px - vscreen.y) * 1000.0 / max(1, vscreen.height - 1)
        return replace(point, x_norm=xn, y_norm=yn, source=f"{point.source}+text", bounds=None)

    # ------------------------------------------------------------------ trace / cache

    def _new_trace(
        self, lane: str, target: str, hint: BoxHint | None, window_query: str | None
    ) -> dict[str, Any]:
        return {
            "lane": lane,
            "target": target[:80],
            "hint": hint is not None,
            "window_query": window_query,
            "outcome": "pending",
        }

    def _finish_trace(self, trace: dict[str, Any], t0: float, point: ResolvedPoint | None) -> None:
        trace["elapsed_ms"] = round((time.monotonic() - t0) * 1000.0, 1)
        trace["source"] = point.source if point is not None else ""
        self.last_trace = trace

    def _miss_key(self, target: str, window_query: str | None) -> tuple[str, str | None, int]:
        return (target.strip().casefold(), window_query, self._screen_token)

    def _cached_miss(self, key: tuple[str, str | None, int], hint: BoxHint | None) -> SlowOutcome | None:
        entry = self._misses.get(key)
        if entry is None:
            return None
        old_center, ts, outcome = entry
        if time.monotonic() - ts > MISS_TTL_S:
            del self._misses[key]
            return None
        if hint is not None:
            # A new box in a new place is new evidence; only the same (or no) hint repeats a miss.
            if old_center is None:
                return None
            hx, hy = hint.center
            if math.hypot(hx - old_center[0], hy - old_center[1]) > MISS_HINT_TOLERANCE_NORM:
                return None
        return SlowOutcome(None, outcome.candidates, f"{outcome.detail} (same screen, not retried)")

    def _remember_miss(
        self, key: tuple[str, str | None, int], hint: BoxHint | None, outcome: SlowOutcome
    ) -> None:
        if len(self._misses) >= MISS_CACHE_MAX:
            del self._misses[min(self._misses, key=lambda k: self._misses[k][1])]
        self._misses[key] = (hint.center if hint is not None else None, time.monotonic(), outcome)

    # ------------------------------------------------------------------ fast lane

    async def _fast_inner(
        self, target: str, hint: BoxHint | None, window_query: str | None, t0: float, trace: dict[str, Any]
    ) -> ResolvedPoint | None:
        vscreen = self._virtual_screen()
        if hint is not None:
            point = await self._fast_in_hint(target, hint, window_query, vscreen, t0)
            if point is not None:
                return point
            trace["hint_miss"] = True
        hx, hy = hint.center if hint is not None else (None, None)
        res = await self._locator.resolve_fast(
            target,
            hint_x_norm=hx,
            hint_y_norm=hy,
            ipc=self._ipc,
            virtual_screen=vscreen,
            latest_frame=self._latest_frame(),
            window_query=window_query,
        )
        if res is None or not res.found:
            return None
        far = hint is not None and not hint.expanded(FAR_HINT_RATIO, FAR_HINT_MARGIN).contains(
            res.x_norm, res.y_norm
        )
        if far:
            trace["far_from_hint"] = [round(res.x_norm), round(res.y_norm)]
        return ResolvedPoint(
            x_norm=res.x_norm,
            y_norm=res.y_norm,
            radius_px=res.radius_px,
            source=_norm_source(res.source),
            elapsed_ms=self._elapsed(t0),
            window_hwnd=res.window_hwnd,
            bounds=res.bounds,
            label=res.matched_label,
            control_type=res.control_type,
            automation_id=res.automation_id,
            far_from_hint=far,
        )

    async def _probe_element(self, hint: BoxHint) -> UiaNode | None:
        cx, cy = hint.center
        try:
            node, _ = await self._ipc.element_at_point(cx, cy, timeout_s=_ELEMENT_PROBE_S)
        except Exception:
            return None
        return node

    async def _fast_in_hint(
        self, target: str, hint: BoxHint, window_query: str | None, vscreen: RectPx, t0: float
    ) -> ResolvedPoint | None:
        region = _region(hint, self._cfg)
        center = hint.center
        locator = self._locator
        if isinstance(locator, RegionLocatorProtocol):
            probe, elements = await asyncio.gather(
                self._probe_element(hint),
                locator.region_elements(
                    ipc=self._ipc, virtual_screen=vscreen, region=region, window_query=window_query
                ),
            )
            nodes = list(elements.nodes)
            if probe is not None and not any(
                n.bounds == probe.bounds and n.name == probe.name and n.control_type == probe.control_type
                for n in nodes
            ):
                nodes.append(probe)
            ranked = score_region_elements(
                RegionElements(nodes=tuple(nodes), texts=elements.texts),
                target,
                virtual_screen=vscreen,
                hint_center=center,
            )
        else:
            ranked = await self._ranked_from_candidates(target, region, window_query, vscreen)
        accepted = select_accepted_in_hint(ranked, hint_center=center, virtual_screen=vscreen)
        if accepted is None:
            return None
        point = self._point_from_candidate(accepted, target, vscreen, f"{accepted.source}+hint", t0)
        spot = positional_spot(accepted.control_type, accepted.bounds, hint, vscreen)
        if accepted.source == "uia" and spot:
            # On a seek bar, slider or canvas the spot is the meaning: clicking the middle of the
            # whole bar ("go to 1:00") always landed on the same time.
            point = replace(point, x_norm=round(center[0], 2), y_norm=round(center[1], 2))
        return point

    async def _ranked_from_candidates(
        self, target: str, region: Region, window_query: str | None, vscreen: RectPx
    ) -> list[GroundingCandidate]:
        """Fallback for locators without `region_elements`: filter their candidates to the region."""
        cands = await self._locator.candidates(
            target, ipc=self._ipc, virtual_screen=vscreen, window_query=window_query, limit=SOM_MAX_CANDIDATES
        )
        x0, y0, x1, y1 = region
        kept: list[GroundingCandidate] = []
        for cand in cands:
            nx, ny = bounds_center_norm(cand.bounds, vscreen)
            if x0 <= nx <= x1 and y0 <= ny <= y1:
                kept.append(cand)
        return sorted(kept, key=lambda c: c.score, reverse=True)

    def _point_from_candidate(
        self, cand: GroundingCandidate, target: str, vscreen: RectPx, source: str, t0: float
    ) -> ResolvedPoint:
        if cand.source == "uia":
            nx, ny = bounds_center_norm(cand.bounds, vscreen)
            radius = max(42, min(140, max(cand.bounds.width, cand.bounds.height) // 2 + 16))
        else:
            nx, ny = ocr_click_norm(cand.bounds, target, vscreen)
            radius = max(42, min(120, cand.bounds.width // 2 + 22))
        return ResolvedPoint(
            x_norm=round(nx, 2),
            y_norm=round(ny, 2),
            radius_px=radius,
            source=source,
            elapsed_ms=self._elapsed(t0),
            window_hwnd=cand.window_hwnd,
            bounds=cand.bounds,
            label=cand.label,
            control_type=cand.control_type,
            automation_id=cand.automation_id,
        )

    # ------------------------------------------------------------------ slow lane

    async def _slow_inner(
        self, target: str, hint: BoxHint | None, window_query: str | None, t0: float, state: _SlowState
    ) -> SlowOutcome:
        grounder = self._grounder
        if grounder is None:
            return SlowOutcome(None, (), "No visual grounder is configured")
        vscreen = self._virtual_screen()
        cand_task = asyncio.create_task(self._gather_candidates(target, hint, window_query, vscreen, state))
        try:
            frame = await self._get_frame()
            state.stages["frame_ms"] = self._elapsed(t0)
            if frame is None:
                state.hard_failures += 1
                return SlowOutcome(None, (), "No screen frame was available for visual lookup")
            notes: list[str] = []

            if hint is not None:
                point = await self._slow_crop(
                    grounder, target, hint, frame, cand_task, vscreen, t0, state, notes
                )
                if point is not None:
                    return SlowOutcome(point, (), "")

            candidates = await self._candidates_for_som(cand_task, hint, state)
            if SOM_MIN_CANDIDATES <= len(candidates) <= SOM_MAX_CANDIDATES:
                point = await self._slow_som(grounder, target, frame, candidates, vscreen, t0, state, notes)
                if point is not None:
                    return SlowOutcome(point, (), "")

            point = await self._slow_full_frame(
                grounder, target, frame, state.candidates, vscreen, t0, state, notes
            )
            if point is not None:
                return SlowOutcome(point, (), "")
            detail = "; ".join(notes) or "Target not found on screen"
            return SlowOutcome(None, self._ambiguous(state.candidates), detail)
        finally:
            if not cand_task.done():
                cand_task.cancel()
            await asyncio.gather(cand_task, return_exceptions=True)

    async def _get_frame(self) -> FramePacket | None:
        try:
            frame = await self._fetch_frame()
        except Exception:
            frame = None
        return frame if frame is not None else self._latest_frame()

    async def _gather_candidates(
        self,
        target: str,
        hint: BoxHint | None,
        window_query: str | None,
        vscreen: RectPx,
        state: _SlowState,
    ) -> None:
        found: list[GroundingCandidate] = []
        with contextlib.suppress(Exception):
            found.extend(
                await self._locator.candidates(
                    target,
                    ipc=self._ipc,
                    virtual_screen=vscreen,
                    window_query=window_query,
                    limit=SOM_MAX_CANDIDATES,
                )
            )
        locator = self._locator
        if hint is not None and isinstance(locator, RegionLocatorProtocol):
            try:
                elements = await locator.region_elements(
                    ipc=self._ipc,
                    virtual_screen=vscreen,
                    region=_region(hint, self._cfg),
                    window_query=window_query,
                )
                found.extend(
                    score_region_elements(elements, target, virtual_screen=vscreen, hint_center=hint.center)
                )
            except Exception:
                pass
        state.candidates = _dedupe_candidates(found)[:SOM_MAX_CANDIDATES]

    async def _candidates_for_som(
        self, cand_task: asyncio.Task[None], hint: BoxHint | None, state: _SlowState
    ) -> list[GroundingCandidate]:
        await asyncio.wait({cand_task})
        if hint is not None:
            x0, y0, x1, y1 = _region(hint, self._cfg)
            vscreen = self._virtual_screen()
            local = [
                c
                for c in state.candidates
                if x0 <= bounds_center_norm(c.bounds, vscreen)[0] <= x1
                and y0 <= bounds_center_norm(c.bounds, vscreen)[1] <= y1
            ]
            if SOM_MIN_CANDIDATES <= len(local) <= SOM_MAX_CANDIDATES:
                return local
        return list(state.candidates)

    async def _slow_crop(
        self,
        grounder: GrounderProtocol,
        target: str,
        hint: BoxHint,
        frame: FramePacket,
        cand_task: asyncio.Task[None],
        vscreen: RectPx,
        t0: float,
        state: _SlowState,
        notes: list[str],
    ) -> ResolvedPoint | None:
        try:
            crop_jpeg, window = await asyncio.to_thread(build_crop, frame, hint, self._cfg)
        except Exception as exc:
            state.hard_failures += 1
            notes.append(f"crop: {exc}")
            return None
        state.stages["crop_ms"] = self._elapsed(t0)
        try:
            if isinstance(grounder, CropGrounderProtocol):
                res = await grounder.locate_crop(crop_jpeg, target)
            else:
                res = await grounder.locate(crop_jpeg, target)
        except Exception as exc:
            state.hard_failures += 1
            notes.append(f"crop grounder: {exc}")
            return None
        state.stages["crop_model_ms"] = self._elapsed(t0)
        if not res.found or res.x_norm is None or res.y_norm is None:
            self._note_negative(res, state, notes, "crop")
            return None
        gx, gy = window.to_global(res.x_norm, res.y_norm)
        source = f"{res.backend}+crop"
        if res.backend.startswith(ON_DEVICE_BACKEND) and isinstance(grounder, CrossCheckProtocol):
            (ax0, ay0), (ax1, ay1) = window.to_global(0.0, 0.0), window.to_global(1000.0, 1000.0)
            area = BoxHint(ymin=ay0, xmin=ax0, ymax=ay1, xmax=ax1)
            checked = await self._cross_check(grounder, target, frame, (gx, gy), hint, area, state, t0)
            (gx, gy), how = checked
            source += how
        await asyncio.wait({cand_task}, timeout=_CANDIDATE_WAIT_S)
        return self._snap(gx, gy, state.candidates, target, vscreen, source, t0)

    async def _cross_check(
        self,
        grounder: CrossCheckProtocol,
        target: str,
        frame: FramePacket,
        crop_point: tuple[float, float],
        hint: BoxHint,
        crop_area: BoxHint,
        state: _SlowState,
        t0: float,
    ) -> tuple[tuple[float, float], str]:
        """Check an on-device crop answer against the whole screen.

        The crop comes from the Live model's box guess; when that guess is off, the crop does
        not show the target and the on-device model still points at something in it. A second
        look at the whole screen catches that:
        - both agree: the crop answer (sharper) stands;
        - the crop answer is not where the Live model looked: the whole-screen answer wins;
        - the whole-screen answer is inside the crop: the crop saw it sharper, its answer stands;
        - otherwise both are plausible: the cloud model, which reads and reasons more carefully,
          picks on a crop holding both, within `ARBITER_TIMEOUT_S`; else the crop answer."""
        whole = await grounder.on_device_only(frame.data, target)
        state.stages["check_ms"] = self._elapsed(t0)
        if whole is None or not whole.found or whole.x_norm is None or whole.y_norm is None:
            return crop_point, ""
        other = (whole.x_norm, whole.y_norm)
        if _dist(crop_point, other) <= AGREE_NORM:
            return crop_point, "+checked"
        if not hint.expanded(SUPPORT_RATIO, SUPPORT_MARGIN_NORM).contains(*crop_point):
            return other, "+whole"
        if crop_area.contains(*other):
            return crop_point, "+inside"
        both = BoxHint(
            ymin=max(0.0, min(crop_point[1], other[1]) - ARBITER_MARGIN_NORM),
            xmin=max(0.0, min(crop_point[0], other[0]) - ARBITER_MARGIN_NORM),
            ymax=min(1000.0, max(crop_point[1], other[1]) + ARBITER_MARGIN_NORM),
            xmax=min(1000.0, max(crop_point[0], other[0]) + ARBITER_MARGIN_NORM),
        )
        try:
            jpeg, window = await asyncio.to_thread(build_crop, frame, both, self._cfg)
            third = await asyncio.wait_for(grounder.cloud_only(jpeg, target, refine=False), ARBITER_TIMEOUT_S)
        except Exception:
            return crop_point, "+hint"
        state.stages["arbiter_ms"] = self._elapsed(t0)
        if not third.found or third.x_norm is None or third.y_norm is None:
            return crop_point, "+hint"
        pick = window.to_global(third.x_norm, third.y_norm)
        if _dist(pick, other) <= AGREE_NORM:
            return pick, "+whole"
        if _dist(pick, crop_point) <= AGREE_NORM:
            return pick, "+crop"
        return pick, "+cloud"

    async def _slow_som(
        self,
        grounder: GrounderProtocol,
        target: str,
        frame: FramePacket,
        candidates: list[GroundingCandidate],
        vscreen: RectPx,
        t0: float,
        state: _SlowState,
        notes: list[str],
    ) -> ResolvedPoint | None:
        try:
            som = await grounder.locate_with_som(frame.data, target, candidates, virtual_screen=vscreen)
        except Exception as exc:
            state.hard_failures += 1
            notes.append(f"set-of-mark: {exc}")
            return None
        state.stages["som_ms"] = self._elapsed(t0)
        if not som.found or som.x_norm is None or som.y_norm is None:
            self._note_negative(som, state, notes, "set-of-mark")
            return None
        px, py = vscreen.norm_to_px(som.x_norm, som.y_norm)
        chosen = [c for c in candidates if _contains_px(c.bounds, px, py)]
        cand = min(chosen, key=lambda c: c.bounds.width * c.bounds.height) if chosen else None
        if cand is None:
            return ResolvedPoint(
                x_norm=som.x_norm,
                y_norm=som.y_norm,
                radius_px=52,
                source=f"som:{som.backend}",
                elapsed_ms=self._elapsed(t0),
                label=target,
            )
        return ResolvedPoint(
            x_norm=som.x_norm,
            y_norm=som.y_norm,
            radius_px=radius_for_bounds(cand.bounds),
            source=f"som:{som.backend}",
            elapsed_ms=self._elapsed(t0),
            window_hwnd=cand.window_hwnd,
            bounds=cand.bounds,
            label=cand.label,
            control_type=cand.control_type,
            automation_id=cand.automation_id,
        )

    async def _slow_full_frame(
        self,
        grounder: GrounderProtocol,
        target: str,
        frame: FramePacket,
        candidates: list[GroundingCandidate],
        vscreen: RectPx,
        t0: float,
        state: _SlowState,
        notes: list[str],
    ) -> ResolvedPoint | None:
        try:
            loc = await grounder.locate(frame.data, target)
        except Exception as exc:
            state.hard_failures += 1
            notes.append(f"visual grounder: {exc}")
            return None
        state.stages["full_frame_ms"] = self._elapsed(t0)
        if not loc.found or loc.x_norm is None or loc.y_norm is None:
            self._note_negative(loc, state, notes, "full frame")
            return None
        return self._snap(loc.x_norm, loc.y_norm, candidates, target, vscreen, loc.backend, t0)

    @staticmethod
    def _note_negative(res: VisualTargetResult, state: _SlowState, notes: list[str], stage: str) -> None:
        if res.backend in _HARD_FAILURE_BACKENDS:
            state.hard_failures += 1
        else:
            state.clean_misses += 1
        notes.append(f"{stage}: {res.reason or 'not found'}")

    def _snap(
        self,
        x_norm: float,
        y_norm: float,
        candidates: Sequence[GroundingCandidate],
        target: str,
        vscreen: RectPx,
        source: str,
        t0: float,
    ) -> ResolvedPoint:
        """Use the smallest matched element that contains the model's point; else the raw point."""
        px, py = vscreen.norm_to_px(x_norm, y_norm)
        inside = [c for c in candidates if _contains_px(c.bounds, px, py)]
        if not inside:
            return ResolvedPoint(
                x_norm=round(x_norm, 2),
                y_norm=round(y_norm, 2),
                radius_px=52,
                source=source,
                elapsed_ms=self._elapsed(t0),
                label=target,
            )
        cand = min(
            inside,
            key=lambda c: (
                0 if c.control_type in INTERACTIVE_CONTROL_TYPES else 1,
                c.bounds.width * c.bounds.height,
            ),
        )
        return self._point_from_candidate(cand, target, vscreen, f"{source}+snap", t0)

    def _ambiguous(self, candidates: Sequence[GroundingCandidate]) -> tuple[GroundingCandidate, ...]:
        """Up to three distinct plausible matches, best first; empty unless at least two exist."""
        plausible = [c for c in _dedupe_candidates(candidates) if c.score >= PLAUSIBLE_CANDIDATE_SCORE]
        if len(plausible) < 2:
            return ()
        return tuple(plausible[:MAX_OUTCOME_CANDIDATES])

    @staticmethod
    def _elapsed(t0: float) -> float:
        return round((time.monotonic() - t0) * 1000.0, 1)
