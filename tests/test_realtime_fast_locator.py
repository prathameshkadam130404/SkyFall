"""Realtime grounding tests: sub-25ms UIA + WinRT OCR locator, NumPy snap, hedged grounder.

Phase 7 note: the locator no longer reports a model coordinate hint as a hit (old Tier 0C), and the
visual grounder answers in Gemini-native `{"point": [y, x]}` format on a clean frame.
"""

from __future__ import annotations

import asyncio
import io
import json
import statistics
import time
from typing import Any

import pytest
from PIL import Image, ImageDraw

from skyfall_brain.os_control.fast_locator import (
    FastVisualLocator,
    snap_norm_to_salient_icon,
)
from skyfall_brain.proto import (
    OcrSnapshotPayload,
    OcrWordBox,
    RectPx,
    UiaNode,
    UiaTreeSnapshot,
)
from skyfall_brain.providers.visual_grounder import VisualGrounder

_VSCREEN = RectPx(x=0, y=0, width=1920, height=1080)


def _make_icon_frame(
    *,
    width: int = 1000,
    height: int = 1000,
    icon_center: tuple[int, int] = (500, 500),
    icon_half: int = 24,
) -> bytes:
    img = Image.new("RGB", (width, height), color=(18, 24, 38))
    draw = ImageDraw.Draw(img)
    cx, cy = icon_center
    draw.rounded_rectangle(
        [cx - icon_half, cy - icon_half, cx + icon_half, cy + icon_half],
        radius=8,
        fill=(239, 35, 60),
    )
    draw.polygon(
        [(cx - 6, cy - 10), (cx - 6, cy + 10), (cx + 12, cy)],
        fill=(255, 255, 255),
    )
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


class FastLocatorFakeIpc:
    """In-memory mock supporting Desktop UIA nodes & WinRT OCR snapshots (no daemon, no desktop)."""

    def __init__(
        self,
        *,
        uia_nodes: list[UiaNode] | None = None,
        ocr_words: list[OcrWordBox] | None = None,
    ) -> None:
        self._uia_nodes = uia_nodes or []
        self._ocr_words = ocr_words or []
        self.uia_calls = 0
        self.ocr_calls = 0

    async def request_uia_snapshot(
        self,
        *,
        foreground_only: bool = True,
        target_hwnd: int | None = None,
        window_query: str | None = None,
        timeout_s: float = 3.0,
    ) -> UiaTreeSnapshot:
        self.uia_calls += 1
        return UiaTreeSnapshot(
            timestamp_ms=1,
            window_title="Desktop & Multi-Window",
            process_id=1100,
            nodes=list(self._uia_nodes),
        )

    async def request_ocr_snapshot(self, timeout_s: float = 3.0) -> OcrSnapshotPayload:
        self.ocr_calls += 1
        return OcrSnapshotPayload(
            timestamp_ms=1,
            elapsed_ms=6,
            words=list(self._ocr_words),
        )


@pytest.mark.asyncio
async def test_desktop_icon_resolves_via_local_uia_under_30ms_ignoring_noisy_hint() -> None:
    # Desktop ListItem "YouTube" at x=[80..180], y=[280..380] on 1920x1080 -> cx=130 (67.7), cy=330 (305.8).
    yt_node = UiaNode(
        id=1,
        window_hwnd=101,
        automation_id="DesktopIcon_YouTube",
        name="YouTube",
        control_type="ListItem",
        bounds=RectPx(x=80, y=280, width=100, height=100),
        is_enabled=True,
    )
    ipc = FastLocatorFakeIpc(uia_nodes=[yt_node])
    locator = FastVisualLocator()

    t0 = time.monotonic()
    # Deliberately pass a noisy off-centre model hint (110, 240); UIA must snap to the exact centre.
    res = await locator.resolve_fast(
        "YouTube icon on my desktop",
        hint_x_norm=110.0,
        hint_y_norm=240.0,
        ipc=ipc,
        virtual_screen=_VSCREEN,
        latest_frame=None,
    )
    elapsed_ms = (time.monotonic() - t0) * 1000.0

    assert res is not None
    assert res.found is True
    assert res.source == "local_uia"
    assert res.window_hwnd == 101
    assert res.confidence >= 0.9
    assert elapsed_ms < 30.0
    assert abs(res.x_norm - 67.74) < 0.2
    assert abs(res.y_norm - 305.84) < 0.2
    # Accepted on UIA alone: OCR is never consulted.
    assert ipc.ocr_calls == 0


@pytest.mark.asyncio
async def test_ocr_fallback_resolves_when_uia_empty_under_30ms() -> None:
    ocr_word = OcrWordBox(
        text="YouTube",
        bounds=RectPx(x=240, y=540, width=76, height=20),
    )
    ipc = FastLocatorFakeIpc(uia_nodes=[], ocr_words=[ocr_word])
    locator = FastVisualLocator()

    t0 = time.monotonic()
    res = await locator.resolve_fast(
        "YouTube icon on my desktop",
        hint_x_norm=None,
        hint_y_norm=None,
        ipc=ipc,
        virtual_screen=_VSCREEN,
        latest_frame=None,
    )
    elapsed_ms = (time.monotonic() - t0) * 1000.0

    assert res is not None
    assert res.found is True
    assert res.source == "local_winrt_ocr"
    assert elapsed_ms < 30.0
    # Center of x=[240..316] on 1920 -> 278/1919*1000 ~= 144.87; y adjusted upward onto icon.
    assert abs(res.x_norm - 144.87) < 0.5
    assert res.y_norm < 510.0


@pytest.mark.asyncio
async def test_hint_with_no_text_match_is_never_reported_as_found() -> None:
    """Old Tier 0C turned the model's own guess into found=True; that path is gone."""
    ipc = FastLocatorFakeIpc(uia_nodes=[], ocr_words=[])
    locator = FastVisualLocator()
    res = await locator.resolve_fast(
        "YouTube icon on my desktop",
        hint_x_norm=500.0,
        hint_y_norm=500.0,
        ipc=ipc,
        virtual_screen=_VSCREEN,
        latest_frame=None,
    )
    assert res is None


def test_numpy_pixel_snap_centers_noisy_hint_on_bright_icon() -> None:
    frame = _make_icon_frame(icon_center=(500, 500), icon_half=24)
    # Cold codec initialization or a single scheduler interruption is not steady-state latency.
    samples_ms = []
    for _ in range(5):
        t0 = time.monotonic()
        sx, sy, rad = snap_norm_to_salient_icon(frame, 535.0, 530.0, search_radius_px=72)
        samples_ms.append((time.monotonic() - t0) * 1000.0)
        assert abs(sx - 500.0) < 12.0
        assert abs(sy - 500.0) < 12.0
        assert 40 <= rad <= 96
    assert statistics.median(samples_ms) < 35.0


@pytest.mark.asyncio
async def test_visual_grounder_disables_thinking_and_hedges_on_stall_and_503() -> None:
    observed_configs: list[tuple[str, Any, Any]] = []

    class _FakeModels:
        async def generate_content(
            self,
            *,
            model: str,
            contents: Any,
            config: Any,
        ) -> Any:
            observed_configs.append((model, config.thinking_config, config.temperature))
            if model == "primary-stall":
                await asyncio.sleep(1.5)
                raise RuntimeError("Should have been cancelled by hedged winner")
            if model == "primary-503":
                raise RuntimeError("503 UNAVAILABLE")

            class _Resp:
                text = json.dumps({"point": [278.0, 412.5], "label": "backup winner", "confidence": 0.94})

            await asyncio.sleep(0.015)
            return _Resp()

    class _FakeAio:
        def __init__(self) -> None:
            self.models = _FakeModels()

    class _FakeClient:
        def __init__(self) -> None:
            self.aio = _FakeAio()

    # A frame no larger than the 240 px refine ROI skips the refine pass, isolating the race.
    frame = _make_icon_frame(width=320, height=200, icon_center=(160, 100), icon_half=20)

    # Case 1: Primary stalls -> backup wins via hedged timer in < 250ms.
    grounder_stall = VisualGrounder(
        client=_FakeClient(),  # type: ignore[arg-type]
        gemini_model="primary-stall",
        fallback_models=("fast-backup",),
        hedge_delay_s=0.07,
    )
    t0 = time.monotonic()
    res1 = await grounder_stall.locate(frame, "YouTube icon")
    dt1_ms = (time.monotonic() - t0) * 1000.0

    assert res1.found is True
    assert res1.backend == "fast-backup"
    assert res1.x_norm == 412.5
    assert res1.y_norm == 278.0
    assert dt1_ms < 250.0

    # Case 2: Primary raises immediate 503 -> backup fires immediately without waiting hedge_delay.
    grounder_503 = VisualGrounder(
        client=_FakeClient(),  # type: ignore[arg-type]
        gemini_model="primary-503",
        fallback_models=("fast-backup",),
        hedge_delay_s=0.55,
    )
    t1 = time.monotonic()
    res2 = await grounder_503.locate(frame, "YouTube icon")
    dt2_ms = (time.monotonic() - t1) * 1000.0

    assert res2.found is True
    assert res2.backend == "fast-backup"
    assert dt2_ms < 250.0
    assert len(observed_configs) >= 2
    for _m, tcfg, temperature in observed_configs:
        assert tcfg is not None
        assert tcfg.thinking_budget == 0
        assert temperature == 0.0
