"""Phase 8 grounding lanes: hint-scoped fast lane, crop-based slow lane, miss cache (fakes only)."""

from __future__ import annotations

import asyncio
import io
import time
from collections.abc import Sequence
from typing import Any

import pytest
from PIL import Image, ImageDraw

from skyfall_brain.config import GroundingConfig
from skyfall_brain.os_control.fast_locator import (
    FastVisualLocator,
    GroundingCandidate,
    LocatorIpcProtocol,
    ResolvedTarget,
    bounds_center_norm,
    fuzzy_text_score,
    group_ocr_lines,
)
from skyfall_brain.os_control.grounding_lanes import (
    BoxHint,
    GroundingLanes,
    SlowOutcome,
    build_crop,
    crop_window,
)
from skyfall_brain.proto import (
    FramePacket,
    ImageFormat,
    OcrSnapshotPayload,
    OcrWordBox,
    RectPx,
    UiaNode,
    UiaTreeSnapshot,
)
from skyfall_brain.providers.visual_grounder import (
    COARSE_MAX_WIDTH_PX,
    ImageWindow,
    VisualGrounder,
    VisualTargetResult,
    parse_point_json,
)

VSCREEN = RectPx(x=0, y=0, width=1920, height=1080)
LEFT_MONITOR_VSCREEN = RectPx(x=-1920, y=0, width=3840, height=1080)


def _node(
    name: str,
    ctype: str,
    x: int,
    y: int,
    w: int,
    h: int,
    *,
    node_id: int = 1,
    hwnd: int = 77,
    automation_id: str = "",
) -> UiaNode:
    return UiaNode(
        id=node_id,
        name=name,
        automation_id=automation_id,
        control_type=ctype,
        bounds=RectPx(x=x, y=y, width=w, height=h),
        is_enabled=True,
        window_hwnd=hwnd,
    )


def _hint_px(vscreen: RectPx, x: int, y: int, w: int, h: int, *, grow: float = 0.0) -> BoxHint:
    """A BoxHint around a pixel box in desktop coordinates (negative origins allowed)."""
    gx, gy = w * grow, h * grow
    x0 = (x - gx - vscreen.x) / (vscreen.width - 1) * 1000.0
    x1 = (x + w + gx - vscreen.x) / (vscreen.width - 1) * 1000.0
    y0 = (y - gy - vscreen.y) / (vscreen.height - 1) * 1000.0
    y1 = (y + h + gy - vscreen.y) / (vscreen.height - 1) * 1000.0
    hint = BoxHint.parse([y0, x0, y1, x1])
    assert hint is not None
    return hint


class FakeIpc:
    """UIA/OCR/hit-test fake. No daemon, no desktop, no input."""

    def __init__(
        self,
        nodes: Sequence[UiaNode] = (),
        words: Sequence[OcrWordBox] = (),
        *,
        vscreen: RectPx = VSCREEN,
        uia_delay_s: float = 0.0,
        fail: bool = False,
    ) -> None:
        self.nodes = list(nodes)
        self.words = list(words)
        self.vscreen = vscreen
        self.uia_delay_s = uia_delay_s
        self.fail = fail
        self.uia_calls = 0
        self.ocr_calls = 0
        self.point_calls = 0

    async def request_uia_snapshot(
        self,
        *,
        foreground_only: bool = True,
        target_hwnd: int | None = None,
        window_query: str | None = None,
        timeout_s: float = 3.0,
    ) -> UiaTreeSnapshot:
        self.uia_calls += 1
        if self.uia_delay_s:
            await asyncio.sleep(self.uia_delay_s)
        if self.fail:
            raise RuntimeError("uia down")
        return UiaTreeSnapshot(timestamp_ms=0, window_title="", process_id=1, nodes=list(self.nodes))

    async def request_ocr_snapshot(self, timeout_s: float = 3.0) -> OcrSnapshotPayload:
        self.ocr_calls += 1
        return OcrSnapshotPayload(timestamp_ms=0, elapsed_ms=1, words=list(self.words))

    async def element_at_point(
        self, x_norm: float, y_norm: float, *, timeout_s: float = 1.5
    ) -> tuple[UiaNode | None, int]:
        self.point_calls += 1
        px, py = self.vscreen.norm_to_px(x_norm, y_norm)
        hits = [
            n
            for n in self.nodes
            if n.bounds.x <= px < n.bounds.x + n.bounds.width
            and n.bounds.y <= py < n.bounds.y + n.bounds.height
        ]
        if not hits:
            return None, 0
        best = min(hits, key=lambda n: n.bounds.width * n.bounds.height)
        return best, best.window_hwnd


class FakeLocator:
    """A locator without `region_elements` (exercises the candidates fallback path)."""

    def __init__(self, candidates: Sequence[GroundingCandidate] = ()) -> None:
        self._candidates = list(candidates)
        self.candidate_calls = 0

    def invalidate(self) -> None:
        return None

    async def prewarm(self, ipc: LocatorIpcProtocol, /) -> None:
        return None

    async def resolve_fast(self, target: str | None, /, **kwargs: Any) -> ResolvedTarget | None:
        return None

    async def candidates(self, target: str | None, /, **kwargs: Any) -> list[GroundingCandidate]:
        self.candidate_calls += 1
        return list(self._candidates)


class FakeGrounder:
    def __init__(
        self,
        *,
        crop: VisualTargetResult | None = None,
        som: VisualTargetResult | None = None,
        full: VisualTargetResult | None = None,
        delay_s: float = 0.0,
        with_crop_method: bool = True,
    ) -> None:
        self.crop = crop or _absent()
        self.som = som or _absent()
        self.full = full or _absent()
        self.delay_s = delay_s
        self.crop_calls: list[bytes] = []
        self.som_calls = 0
        self.full_calls: list[bytes] = []
        if with_crop_method:
            self.locate_crop = self._locate_crop

    async def _locate_crop(self, crop_jpeg: bytes, target: str, /) -> VisualTargetResult:
        self.crop_calls.append(crop_jpeg)
        await asyncio.sleep(self.delay_s)
        return self.crop

    async def locate(self, jpeg_bytes: bytes, target_description: str, /) -> VisualTargetResult:
        await asyncio.sleep(self.delay_s)
        if not hasattr(self, "locate_crop"):
            self.crop_calls.append(jpeg_bytes)
            return self.crop
        self.full_calls.append(jpeg_bytes)
        return self.full

    async def locate_with_som(
        self,
        frame_jpeg: bytes,
        target: str,
        candidates: Sequence[GroundingCandidate],
        /,
        *,
        virtual_screen: RectPx,
    ) -> VisualTargetResult:
        self.som_calls += 1
        await asyncio.sleep(self.delay_s)
        return self.som


def _absent() -> VisualTargetResult:
    return VisualTargetResult(
        found=False, x_norm=None, y_norm=None, confidence=0.0, reason="not visible", backend="fake"
    )


def _found(x: float, y: float, backend: str = "fake") -> VisualTargetResult:
    return VisualTargetResult(found=True, x_norm=x, y_norm=y, confidence=0.9, reason="ok", backend=backend)


def _frame(width: int, height: int, *, square: tuple[int, int, int] | None = None) -> FramePacket:
    img = Image.new("RGB", (width, height), (40, 44, 52))
    if square is not None:
        sx, sy, size = square
        ImageDraw.Draw(img).rectangle([sx, sy, sx + size - 1, sy + size - 1], fill=(255, 0, 0))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return FramePacket(
        seq=1,
        timestamp_ms=0,
        width=width,
        height=height,
        dirty_ratio=0.0,
        format=ImageFormat.PNG,
        data=buf.getvalue(),
    )


def _lanes(
    *,
    ipc: Any = None,
    locator: Any = None,
    grounder: Any = None,
    frame: FramePacket | None = None,
    vscreen: RectPx = VSCREEN,
    cfg: GroundingConfig | None = None,
) -> GroundingLanes:
    the_frame = frame if frame is not None else _frame(vscreen.width, vscreen.height)

    async def _fetch() -> FramePacket | None:
        return the_frame

    return GroundingLanes(
        locator=locator if locator is not None else FastVisualLocator(),
        grounder=grounder,
        ipc=ipc if ipc is not None else FakeIpc(vscreen=vscreen),
        config=cfg or GroundingConfig(),
        virtual_screen=lambda: vscreen,
        fetch_frame=_fetch,
        latest_frame=lambda: the_frame,
    )


def _cand(label: str, x: int, y: int, score: float, ctype: str = "Button") -> GroundingCandidate:
    return GroundingCandidate(
        label=label,
        control_type=ctype,
        bounds=RectPx(x=x, y=y, width=120, height=40),
        source="uia",
        score=score,
        window_hwnd=5,
    )


# ------------------------------------------------------------------------------------------
# text scoring
# ------------------------------------------------------------------------------------------


def test_fuzzy_scoring_handles_metadata_truncation_and_filler() -> None:
    title = "DUNE 3 IN IMAX WITH LASER! by KDCloudy 18 minutes 744 views 1 hour ago"
    assert fuzzy_text_score(title, "DUNE 3 IN IMAX WITH LASER!") >= 80
    assert fuzzy_text_score("(23) Inbox | prathame...", "Inbox (23) tab") >= 80
    assert fuzzy_text_score("Inbox (225) - prathame...", "Inbox (23) tab") < 70
    assert fuzzy_text_score("Search or start a new chat", "Search or start a new chat") == 100.0
    assert fuzzy_text_score("Shorts", "Search or start a new chat") < 50


def test_group_ocr_lines_merges_a_phrase_but_not_neighbouring_labels() -> None:
    def w(text: str, x: int) -> OcrWordBox:
        return OcrWordBox(text=text, bounds=RectPx(x=x, y=100, width=len(text) * 9, height=16))

    words = [w("Search", 100), w("or", 160), w("start", 180), w("ChatGPT", 300)]
    texts = {t.text for t in group_ocr_lines(words)}
    assert "Search or start" in texts
    assert "ChatGPT" in texts
    assert not any("start ChatGPT" in t for t in texts)


# ------------------------------------------------------------------------------------------
# fast lane
# ------------------------------------------------------------------------------------------


async def test_fast_accepts_matching_uia_node_inside_hint() -> None:
    title = _node(
        "DUNE 3 IN IMAX WITH LASER! by KDCloudy 18 minutes 744 views",
        "Hyperlink",
        889,
        540,
        250,
        28,
        node_id=1,
    )
    other = _node(
        "xQc's Preparing His AI Coded Games for STEAM RELEASE", "Hyperlink", 359, 540, 390, 28, node_id=2
    )
    ipc = FakeIpc([title, other])
    lanes = _lanes(ipc=ipc)
    hint = _hint_px(VSCREEN, 840, 240, 512, 400, grow=0.1)
    point = await lanes.fast("DUNE 3 IN IMAX WITH LASER!", hint=hint, window_query=None)
    assert point is not None
    assert point.source == "uia+hint"
    assert point.bounds == title.bounds
    assert point.window_hwnd == 77
    assert point.control_type == "Hyperlink"
    cx, cy = bounds_center_norm(title.bounds, VSCREEN)
    assert point.x_norm == pytest.approx(cx, abs=0.01)
    assert point.y_norm == pytest.approx(cy, abs=0.01)
    assert lanes.last_trace["lane"] == "fast"
    assert lanes.last_trace["outcome"] == "hit"
    assert lanes.last_trace["source"] == "uia+hint"


async def test_fast_accepts_short_control_label_for_longer_description() -> None:
    close = _node("Close", "Button", 1856, 779, 30, 29)
    sidebar = _node("Home", "Button", 30, 170, 220, 40, node_id=2)
    lanes = _lanes(ipc=FakeIpc([close, sidebar]))
    hint = _hint_px(VSCREEN, 1856, 779, 30, 29, grow=0.4)
    point = await lanes.fast("close button of the mini player", hint=hint, window_query=None)
    assert point is not None
    assert point.label == "Close"


async def test_fast_never_accepts_a_hint_alone() -> None:
    nodes = [
        _node("Sidebar toggle", "Button", 840, 300, 100, 40),
        _node("Settings", "Button", 900, 400, 100, 40, node_id=2),
    ]
    lanes = _lanes(ipc=FakeIpc(nodes))
    hint = _hint_px(VSCREEN, 840, 240, 512, 288)
    assert await lanes.fast("Checkout now", hint=hint, window_query=None) is None
    assert lanes.last_trace["outcome"] == "miss"
    # No hint and nothing to match either.
    assert await lanes.fast("Checkout now", hint=None, window_query=None) is None


async def test_fast_prefers_the_match_inside_the_hint_over_a_far_duplicate() -> None:
    near = _node("Compose", "Button", 1500, 800, 120, 40, node_id=1)
    far = _node("Compose", "Button", 100, 100, 120, 40, node_id=2)
    lanes = _lanes(ipc=FakeIpc([far, near]))
    point = await lanes.fast("Compose", hint=_hint_px(VSCREEN, 1490, 790, 140, 60), window_query=None)
    assert point is not None
    assert point.bounds == near.bounds
    assert point.source == "uia+hint"


async def test_fast_far_unique_match_still_resolves_through_the_strict_global_matcher() -> None:
    only = _node("Compose", "Button", 100, 100, 120, 40)
    lanes = _lanes(ipc=FakeIpc([only]))
    point = await lanes.fast("Compose", hint=_hint_px(VSCREEN, 1490, 790, 140, 60), window_query=None)
    assert point is not None
    assert point.source == "uia"
    assert point.bounds == only.bounds


async def test_fast_rejects_ambiguous_duplicates_inside_the_hint() -> None:
    a = _node("Reply", "Button", 1000, 500, 80, 30, node_id=1)
    b = _node("Reply", "Button", 1100, 500, 80, 30, node_id=2)
    lanes = _lanes(ipc=FakeIpc([a, b]))
    hint = _hint_px(VSCREEN, 1000, 480, 180, 70)
    point = await lanes.fast("Reply", hint=hint, window_query=None)
    assert point is None


async def test_fast_uses_ocr_phrase_inside_hint() -> None:
    y = 148
    words = [
        OcrWordBox(text=t, bounds=RectPx(x=x, y=y, width=w, height=18))
        for t, x, w in [
            ("Search", 166, 60),
            ("or", 232, 20),
            ("start", 258, 40),
            ("a", 304, 10),
            ("new", 320, 30),
            ("chat", 356, 36),
        ]
    ]
    # An unrelated filter chip right below must not confuse the match.
    words.append(OcrWordBox(text="Unread", bounds=RectPx(x=185, y=205, width=60, height=18)))
    lanes = _lanes(ipc=FakeIpc(words=words))
    hint = _hint_px(VSCREEN, 107, 130, 423, 50, grow=0.3)
    point = await lanes.fast("Search or start a new chat", hint=hint, window_query=None)
    assert point is not None
    assert point.source == "ocr+hint"
    assert point.bounds is not None
    assert point.bounds.x == 166
    assert point.bounds.width >= 220


async def test_fast_prefers_interactive_control_over_nested_text() -> None:
    item = _node("Inbox (23)", "TabItem", 725, 55, 190, 28, node_id=1)
    text = OcrWordBox(text="Inbox (23)", bounds=RectPx(x=760, y=60, width=80, height=16))
    lanes = _lanes(ipc=FakeIpc([item], words=[text]))
    hint = _hint_px(VSCREEN, 725, 55, 190, 28, grow=0.2)
    point = await lanes.fast("Inbox (23) tab", hint=hint, window_query=None)
    assert point is not None
    assert point.control_type == "TabItem"
    assert point.bounds == item.bounds


async def test_fast_respects_budget_and_the_snapshot_finishes_in_background() -> None:
    node = _node("Compose", "Button", 1500, 800, 120, 40)
    ipc = FakeIpc([node], uia_delay_s=0.35)
    lanes = _lanes(ipc=ipc, cfg=GroundingConfig(fast_budget_ms=100))
    hint = _hint_px(VSCREEN, 1490, 790, 140, 60)
    started = time.monotonic()
    assert await lanes.fast("Compose", hint=hint, window_query=None) is None
    assert time.monotonic() - started < 0.3
    assert lanes.last_trace["outcome"] == "timeout"
    assert lanes.last_trace["elapsed_ms"] < 300
    await asyncio.sleep(0.5)  # the shared snapshot completes and is cached
    point = await lanes.fast("Compose", hint=hint, window_query=None)
    assert point is not None
    assert ipc.uia_calls == 1


async def test_fast_never_raises() -> None:
    lanes = _lanes(ipc=FakeIpc([_node("Compose", "Button", 1, 1, 50, 20)], fail=True))
    hint = _hint_px(VSCREEN, 0, 0, 100, 60)
    assert await lanes.fast("Compose", hint=hint, window_query=None) is None
    assert await lanes.fast("Compose", hint=None, window_query=None) is None


# ------------------------------------------------------------------------------------------
# crop maths
# ------------------------------------------------------------------------------------------


def test_crop_window_minimum_size_and_clamping() -> None:
    cfg = GroundingConfig()
    tiny = _hint_px(VSCREEN, 1856, 779, 30, 29)
    win = crop_window(tiny, 1920, 1080, cfg)
    assert win.width >= 480 and win.height >= 480
    assert win.left >= 0 and win.left + win.width <= 1920
    assert win.top >= 0 and win.top + win.height <= 1080
    cx_px = tiny.center[0] / 1000 * 1919
    assert win.left <= cx_px <= win.left + win.width  # the hint stays inside the crop

    corner = BoxHint.parse([0, 0, 20, 20])
    assert corner is not None
    cwin = crop_window(corner, 1920, 1080, cfg)
    assert (cwin.left, cwin.top) == (0, 0)

    wide = _hint_px(VSCREEN, 700, 300, 400, 300)
    wwin = crop_window(wide, 1920, 1080, cfg)
    assert wwin.width >= 3 * 400 or wwin.width >= 1200  # ~3x the hint, capped for the model
    assert wwin.width <= 1920


def test_crop_window_never_exceeds_a_small_frame() -> None:
    hint = BoxHint.parse([400, 400, 500, 500])
    assert hint is not None
    win = crop_window(hint, 320, 240, GroundingConfig())
    assert (win.left, win.top, win.width, win.height) == (0, 0, 320, 240)


def test_build_crop_returns_exactly_the_window_pixels() -> None:
    frame = _frame(1920, 1080, square=(1000, 500, 20))
    hint = _hint_px(VSCREEN, 990, 490, 40, 40)
    jpeg, window = build_crop(frame, hint, GroundingConfig())
    with Image.open(io.BytesIO(jpeg)) as img:
        assert img.size == (window.width, window.height)
        red = [
            (x, y)
            for x in range(0, img.width, 2)
            for y in range(0, img.height, 2)
            if img.getpixel((x, y))[0] > 200 and img.getpixel((x, y))[1] < 90  # type: ignore[index]
        ]
    assert red
    mean_x = sum(p[0] for p in red) / len(red) + window.left
    mean_y = sum(p[1] for p in red) / len(red) + window.top
    assert mean_x == pytest.approx(1009.5, abs=3)
    assert mean_y == pytest.approx(509.5, abs=3)


# ------------------------------------------------------------------------------------------
# slow lane
# ------------------------------------------------------------------------------------------


class SquareFinder(FakeGrounder):
    """Finds the red square in the crop and answers in crop-normalized coordinates."""

    def __init__(self) -> None:
        super().__init__()
        self.crop_sizes: list[tuple[int, int]] = []

    async def _locate_crop(self, crop_jpeg: bytes, target: str, /) -> VisualTargetResult:
        self.crop_calls.append(crop_jpeg)
        with Image.open(io.BytesIO(crop_jpeg)) as img:
            rgb = img.convert("RGB")
            self.crop_sizes.append(rgb.size)
            red = [
                (x, y)
                for x in range(rgb.width)
                for y in range(rgb.height)
                if rgb.getpixel((x, y))[0] > 200 and rgb.getpixel((x, y))[1] < 90  # type: ignore[index]
            ]
        if not red:
            return _absent()
        cx = sum(p[0] for p in red) / len(red)
        cy = sum(p[1] for p in red) / len(red)
        return _found(cx / (rgb.width - 1) * 1000.0, cy / (rgb.height - 1) * 1000.0)


@pytest.mark.parametrize("vscreen", [VSCREEN, LEFT_MONITOR_VSCREEN], ids=["primary", "negative-origin"])
async def test_slow_crop_maps_back_to_desktop_coordinates(vscreen: RectPx) -> None:
    # The target square sits at frame pixel (1000, 500) of a frame that covers the virtual desktop.
    frame = _frame(vscreen.width, vscreen.height, square=(1000, 500, 24))
    grounder = SquareFinder()
    lanes = _lanes(
        frame=frame, grounder=grounder, locator=FakeLocator(), vscreen=vscreen, ipc=FakeIpc(vscreen=vscreen)
    )
    # Live hint (jittered, inflated) in virtual-desktop pixels.
    hint = _hint_px(vscreen, vscreen.x + 1000 - 20, 500 - 25, 70, 70)
    outcome = await lanes.slow("red button", hint=hint, window_query=None)
    assert outcome.point is not None
    assert outcome.point.source == "fake+crop"
    px, py = vscreen.norm_to_px(outcome.point.x_norm, outcome.point.y_norm)
    assert px == pytest.approx(vscreen.x + 1011.5, abs=3)
    assert py == pytest.approx(511.5, abs=3)
    # One model call on a tight crop, not the whole desktop.
    assert len(grounder.crop_calls) == 1
    assert grounder.full_calls == []
    w, h = grounder.crop_sizes[0]
    assert 480 <= w < vscreen.width and 480 <= h <= vscreen.height
    assert lanes.last_trace["lane"] == "slow" and lanes.last_trace["outcome"] == "hit"


async def test_slow_crop_snaps_to_candidate_containing_the_point_with_negative_origin() -> None:
    vscreen = LEFT_MONITOR_VSCREEN
    frame = _frame(vscreen.width, vscreen.height, square=(300, 400, 24))  # desktop x = -1620 + ...
    candidate = GroundingCandidate(
        label="Play",
        control_type="Button",
        bounds=RectPx(x=-1650, y=380, width=120, height=60),
        source="uia",
        score=95.0,
        window_hwnd=9,
    )
    grounder = SquareFinder()
    lanes = _lanes(
        frame=frame,
        grounder=grounder,
        locator=FakeLocator([candidate]),
        vscreen=vscreen,
        ipc=FakeIpc(vscreen=vscreen),
    )
    hint = _hint_px(vscreen, -1630, 380, 80, 70)
    outcome = await lanes.slow("play", hint=hint, window_query=None)
    assert outcome.point is not None
    assert outcome.point.bounds == candidate.bounds
    assert outcome.point.window_hwnd == 9
    cx, cy = bounds_center_norm(candidate.bounds, vscreen)
    assert outcome.point.x_norm == pytest.approx(cx, abs=0.01)
    assert outcome.point.y_norm == pytest.approx(cy, abs=0.01)


async def test_slow_without_crop_method_falls_back_to_locate() -> None:
    grounder = FakeGrounder(crop=_found(500, 500), with_crop_method=False)
    lanes = _lanes(grounder=grounder, locator=FakeLocator())
    hint = _hint_px(VSCREEN, 900, 500, 100, 60)
    outcome = await lanes.slow("thing", hint=hint, window_query=None)
    assert outcome.point is not None
    assert len(grounder.crop_calls) == 1  # the crop went through `locate`


async def test_slow_crop_failure_falls_through_to_set_of_mark() -> None:
    cands = [_cand("OK", 100, 100, 90.0), _cand("Cancel", 300, 100, 80.0)]
    # SoM answers with the exact centre of the first candidate.
    som_x, som_y = bounds_center_norm(cands[0].bounds, VSCREEN)
    grounder = FakeGrounder(som=_found(som_x, som_y, "gemini"))
    lanes = _lanes(grounder=grounder, locator=FakeLocator(cands))
    hint = _hint_px(VSCREEN, 900, 500, 100, 60)
    outcome = await lanes.slow("ok", hint=hint, window_query=None)
    assert outcome.point is not None
    assert outcome.point.source == "som:gemini"
    assert outcome.point.bounds == cands[0].bounds
    assert grounder.som_calls == 1
    assert len(grounder.crop_calls) == 1


async def test_slow_without_hint_runs_som_then_full_frame() -> None:
    frame = _frame(1920, 1080)
    # Fewer than two candidates: straight to the full frame (not a crop).
    grounder = FakeGrounder(full=_found(250.0, 750.0, "gemini"))
    lanes = _lanes(grounder=grounder, locator=FakeLocator([_cand("OK", 10, 10, 90.0)]), frame=frame)
    outcome = await lanes.slow("somewhere", hint=None, window_query=None)
    assert outcome.point is not None
    assert (outcome.point.x_norm, outcome.point.y_norm) == (250.0, 750.0)
    assert grounder.crop_calls == [] and grounder.som_calls == 0
    assert grounder.full_calls == [frame.data]


async def test_slow_timeout_returns_a_miss_outcome_with_the_candidates_gathered() -> None:
    cands = [
        _cand("Save", 100, 100, 90.0),
        _cand("Save as", 300, 100, 70.0),
        _cand("Saved", 500, 100, 55.0),
        _cand("Sav", 700, 100, 41.0),
    ]
    grounder = FakeGrounder(crop=_found(500, 500), delay_s=10.0)
    lanes = _lanes(grounder=grounder, locator=FakeLocator(cands), cfg=GroundingConfig(slow_budget_ms=1000))
    started = time.monotonic()
    outcome = await lanes.slow("save", hint=_hint_px(VSCREEN, 900, 500, 100, 60), window_query=None)
    assert time.monotonic() - started < 2.0
    assert isinstance(outcome, SlowOutcome)
    assert outcome.point is None
    assert "timed out" in outcome.detail
    assert [c.label for c in outcome.candidates] == ["Save", "Save as", "Saved"]
    assert lanes.last_trace["outcome"] == "timeout"
    # A timeout is not a definitive miss, so it is not cached.
    grounder.delay_s = 0.0
    retry = await lanes.slow("save", hint=_hint_px(VSCREEN, 900, 500, 100, 60), window_query=None)
    assert retry.point is not None


async def test_slow_miss_returns_up_to_three_plausible_candidates_best_first() -> None:
    cands = [
        _cand("Send later", 100, 100, 60.0),
        _cand("Send", 300, 100, 92.0),
        _cand("Send now", 500, 100, 75.0),
        _cand("Sender", 700, 100, 50.0),
        _cand("x", 900, 100, 5.0),
    ]
    lanes = _lanes(grounder=FakeGrounder(), locator=FakeLocator(cands))
    outcome = await lanes.slow("send", hint=None, window_query=None)
    assert outcome.point is None
    assert [c.label for c in outcome.candidates] == ["Send", "Send now", "Send later"]


async def test_slow_single_candidate_miss_is_not_ambiguous() -> None:
    lanes = _lanes(grounder=FakeGrounder(), locator=FakeLocator([_cand("Send", 300, 100, 92.0)]))
    outcome = await lanes.slow("send", hint=None, window_query=None)
    assert outcome.point is None and outcome.candidates == ()
    assert outcome.detail


async def test_slow_without_grounder_reports_unavailable() -> None:
    lanes = _lanes(grounder=None, locator=FakeLocator())
    outcome = await lanes.slow("x", hint=None, window_query=None)
    assert outcome.point is None
    assert "grounder" in outcome.detail


async def test_slow_never_raises_when_the_grounder_blows_up() -> None:
    class Boom(FakeGrounder):
        async def _locate_crop(self, crop_jpeg: bytes, target: str, /) -> VisualTargetResult:
            raise RuntimeError("model down")

        async def locate(self, jpeg_bytes: bytes, target_description: str, /) -> VisualTargetResult:
            raise RuntimeError("model down")

    lanes = _lanes(grounder=Boom(), locator=FakeLocator())
    outcome = await lanes.slow("x", hint=_hint_px(VSCREEN, 900, 500, 100, 60), window_query=None)
    assert outcome.point is None
    assert "model down" in outcome.detail
    # Errors are not cached as misses.
    assert not lanes._misses


# ------------------------------------------------------------------------------------------
# miss cache
# ------------------------------------------------------------------------------------------


async def test_miss_cache_blocks_repeats_until_the_screen_changes() -> None:
    grounder = FakeGrounder()
    lanes = _lanes(grounder=grounder, locator=FakeLocator())
    hint = _hint_px(VSCREEN, 900, 500, 100, 60)
    first = await lanes.slow("Compose", hint=hint, window_query=None)
    assert first.point is None
    calls_after_first = len(grounder.crop_calls) + len(grounder.full_calls)
    assert calls_after_first >= 1

    again = await lanes.slow("  compose ", hint=hint, window_query=None)  # same key (casefolded)
    assert again.point is None
    assert len(grounder.crop_calls) + len(grounder.full_calls) == calls_after_first
    assert lanes.last_trace["outcome"] == "cached_miss"

    # A different window scope is a different key.
    await lanes.slow("Compose", hint=hint, window_query="zen")
    assert len(grounder.crop_calls) > 1

    # The screen changed: the retry really runs, and can now succeed.
    lanes.note_screen_changed()
    grounder.crop = _found(500, 500)
    retry = await lanes.slow("Compose", hint=hint, window_query=None)
    assert retry.point is not None
    assert lanes.last_trace["outcome"] == "hit"


async def test_miss_cache_does_not_block_a_hint_in_a_new_place() -> None:
    grounder = FakeGrounder()
    lanes = _lanes(grounder=grounder, locator=FakeLocator())
    await lanes.slow("Compose", hint=_hint_px(VSCREEN, 900, 500, 100, 60), window_query=None)
    n = len(grounder.crop_calls)
    grounder.crop = _found(500, 500)
    moved = await lanes.slow("Compose", hint=_hint_px(VSCREEN, 100, 100, 100, 60), window_query=None)
    assert moved.point is not None
    assert len(grounder.crop_calls) == n + 1


async def test_fast_lane_ignores_the_miss_cache() -> None:
    node = _node("Compose", "Button", 1500, 800, 120, 40)
    ipc = FakeIpc([node])
    lanes = _lanes(ipc=ipc, grounder=FakeGrounder(), locator=FastVisualLocator())
    hint = _hint_px(VSCREEN, 1490, 790, 140, 60)
    await lanes.slow("Compose", hint=hint, window_query=None)
    assert await lanes.fast("Compose", hint=hint, window_query=None) is not None


# ------------------------------------------------------------------------------------------
# visual grounder changes
# ------------------------------------------------------------------------------------------


def test_parse_point_json_keeps_y_first_and_maps_through_the_window() -> None:
    full = ImageWindow(0, 0, 1001, 1001, 1001, 1001)
    res = parse_point_json('{"point": [100, 900]}', backend="t", window=full)
    assert (res.x_norm, res.y_norm) == (900.0, 100.0)
    sub = ImageWindow(500, 200, 401, 201, 1001, 1001)  # right-hand crop
    res2 = parse_point_json('{"point": [500, 500]}', backend="t", window=sub)
    assert res2.x_norm == pytest.approx(700.0)
    assert res2.y_norm == pytest.approx(300.0)


@pytest.mark.parametrize(("width", "expected_calls"), [(600, 1), (COARSE_MAX_WIDTH_PX + 200, 2)])
async def test_locate_crop_skips_the_zoom_cascade_unless_the_crop_is_wide(
    monkeypatch: pytest.MonkeyPatch, width: int, expected_calls: int
) -> None:
    grounder = VisualGrounder(client=None)
    calls: list[str] = []

    async def fake_chain(**kwargs: Any) -> VisualTargetResult:
        calls.append(kwargs["tag"])
        return _found(500.0, 500.0, "stub")

    monkeypatch.setattr(grounder, "_query_chain", fake_chain)
    img = Image.new("RGB", (width, 700), (10, 10, 10))
    buf = io.BytesIO()
    img.save(buf, format="JPEG")
    res = await grounder.locate_crop(buf.getvalue(), "thing")
    assert res.found
    assert len(calls) == expected_calls


def test_quota_errors_are_recognised() -> None:
    from skyfall_brain.providers.visual_grounder import is_quota_error

    class _ApiErr(Exception):
        code = 429

    assert is_quota_error(_ApiErr("quota"))
    assert is_quota_error(RuntimeError("429 RESOURCE_EXHAUSTED. Quota exceeded"))
    assert not is_quota_error(RuntimeError("400 INVALID_ARGUMENT"))
