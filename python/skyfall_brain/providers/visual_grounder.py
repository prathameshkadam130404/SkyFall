"""Hedged zero-thinking visual grounder: Set-of-Mark picking + native pointing with ROI refine.

Phase 7 (docs/PHASE7_BUILD_SPEC.md section 5):

* `VisualGrounder.locate_with_som` draws numbered badges on a clean (cursor-free) frame and asks
  the model for `{"element_id": k}`; the click point is the exact centre of candidate *k*.
* `VisualGrounder.locate` sends the clean frame with **no grid overlay**, asks for Gemini's native
  `{"point": [y, x]}` (0-1000, y first), then refines once inside a 2.5x zoom region of interest
  and maps the refined point back to global coordinates.
* Both keep the hedged Gemini race plus the local-VLM and Claude fallbacks.
"""

from __future__ import annotations

import asyncio
import base64
import functools
import io
import json
import math
import os
import tempfile
import urllib.error
import urllib.request
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from google import genai
from google.genai import types
from PIL import Image, ImageDraw, ImageFont

from skyfall_brain.os_control.fast_locator import MAX_CANDIDATES, GroundingCandidate, center_on_screen
from skyfall_brain.proto import RectPx
from skyfall_brain.providers.model_router import D_DRIVE_TMP, CognitiveRouter, extract_json_object
from skyfall_brain.providers.quota_ledger import QuotaLedger, shared_ledger

POINT_REFINE_ZOOM: float = 2.5
POINT_REFINE_MIN_SIDE_PX: int = 240
SOM_MAX_WIDTH_PX: int = 1280
COARSE_MAX_WIDTH_PX: int = 1280
_REFINE_UPSCALE_TARGET_PX: int = 768
_DEFAULT_POINT_CONFIDENCE: float = 0.8
_MAX_TARGET_CHARS: int = 200
_MAX_LABEL_CHARS: int = 80
# Some Gemini models reject a client deadline under 10 s (HTTP 400), so every request carries its own.
_MODEL_REQUEST_TIMEOUT_MS: int = 12_000
_RACE_FINAL_WAIT_S: float = 5.5


@dataclass(frozen=True, slots=True)
class VisualTargetResult:
    """Grounding outcome. An explicit negative observation can veto a coarse estimate."""

    found: bool
    x_norm: float | None
    y_norm: float | None
    confidence: float
    reason: str
    backend: str
    target_absent: bool = False


ResultParser = Callable[[str, str], VisualTargetResult]
"""`(raw_model_text, backend_name) -> VisualTargetResult`."""


ON_DEVICE_WAIT_S = 1.3


async def _as_coroutine(make: Callable[[], Awaitable[VisualTargetResult]]) -> VisualTargetResult:
    return await make()


"""How long a crop waits for the on-device model before the cloud is asked too."""


class OnDeviceGrounder(Protocol):
    """A grounding model on this PC (see `providers.local_grounder`)."""

    @property
    def ready(self) -> bool: ...

    async def locate(self, image_jpeg: bytes, target: str) -> VisualTargetResult: ...

    def nudge(self) -> None: ...


@dataclass(frozen=True, slots=True)
class ImageWindow:
    """A pixel rectangle of the source frame; maps local `[0..1000]` coords to global ones."""

    left: int
    top: int
    width: int
    height: int
    src_width: int
    src_height: int

    def to_global(self, x_local: float, y_local: float) -> tuple[float, float]:
        """Map normalized coordinates inside this window back to frame-global `[0..1000]`."""
        lx = max(0.0, min(1000.0, x_local))
        ly = max(0.0, min(1000.0, y_local))
        # Both crop and frame use the inclusive pixel spans from RectPx.norm_to_px.
        # A point at 1000 must stay on the crop's last pixel, inside its exclusive edge.
        px = self.left + lx / 1000.0 * (self.width - 1)
        py = self.top + ly / 1000.0 * (self.height - 1)
        gx = px / max(1, self.src_width - 1) * 1000.0
        gy = py / max(1, self.src_height - 1) * 1000.0
        return max(0.0, min(1000.0, gx)), max(0.0, min(1000.0, gy))

    def box(self) -> tuple[int, int, int, int]:
        return (self.left, self.top, self.left + self.width, self.top + self.height)


def annotate_grid_crop(
    jpeg_bytes: bytes,
    *,
    region: tuple[float, float, float, float] | None = None,
    max_width: int = 1280,
) -> tuple[bytes, tuple[float, float, float, float]]:
    """Crop `[x0, y0, w, h]`, downscale large full frames to <=1280px, and overlay 10x10 grid."""
    with Image.open(io.BytesIO(jpeg_bytes)) as img:
        rgb = img.convert("RGB")
        width, height = rgb.size
        if region is not None:
            rx, ry, rw, rh = region
            x0_n = max(0.0, min(990.0, rx))
            y0_n = max(0.0, min(990.0, ry))
            x1_n = max(x0_n + 10.0, min(1000.0, x0_n + rw))
            y1_n = max(y0_n + 10.0, min(1000.0, y0_n + rh))
            left = round(x0_n / 1000.0 * width)
            top = round(y0_n / 1000.0 * height)
            right = max(left + 16, round(x1_n / 1000.0 * width))
            bottom = max(top + 16, round(y1_n / 1000.0 * height))
            cropped = rgb.crop((left, top, right, bottom))
        else:
            x0_n, y0_n, x1_n, y1_n = 0.0, 0.0, 1000.0, 1000.0
            cropped = rgb

        cw, ch = cropped.size
        if cw > max_width:
            scaled_h = max(16, round(ch * (max_width / cw)))
            cropped = cropped.resize((max_width, scaled_h), Image.Resampling.BILINEAR)
            cw, ch = cropped.size

        draw = ImageDraw.Draw(cropped)
        span_x = x1_n - x0_n
        span_y = y1_n - y0_n
        for step in range(1, 10):
            gx = round(cw * step / 10.0)
            gy = round(ch * step / 10.0)
            draw.line([(gx, 0), (gx, ch)], fill=(56, 189, 248), width=1)
            draw.line([(0, gy), (cw, gy)], fill=(56, 189, 248), width=1)
            label_x = round(x0_n + span_x * step / 10.0)
            label_y = round(y0_n + span_y * step / 10.0)
            draw.text((gx + 2, 2), str(label_x), fill=(250, 204, 21))
            draw.text((2, gy + 2), str(label_y), fill=(250, 204, 21))

        out = io.BytesIO()
        cropped.save(out, format="JPEG", quality=78)
        return out.getvalue(), (x0_n, y0_n, x1_n, y1_n)


def region_window(
    src_width: int, src_height: int, region: tuple[float, float, float, float] | None
) -> ImageWindow:
    """Pixel window for an optional `[x0, y0, w, h]` normalized region (whole frame if None)."""
    if region is None:
        return ImageWindow(0, 0, src_width, src_height, src_width, src_height)
    rx, ry, rw, rh = region
    x0_n = max(0.0, min(990.0, rx))
    y0_n = max(0.0, min(990.0, ry))
    x1_n = max(x0_n + 10.0, min(1000.0, x0_n + rw))
    y1_n = max(y0_n + 10.0, min(1000.0, y0_n + rh))
    left = min(src_width - 1, round(x0_n / 1000.0 * src_width))
    top = min(src_height - 1, round(y0_n / 1000.0 * src_height))
    right = min(src_width, max(left + 16, round(x1_n / 1000.0 * src_width)))
    bottom = min(src_height, max(top + 16, round(y1_n / 1000.0 * src_height)))
    return ImageWindow(left, top, max(1, right - left), max(1, bottom - top), src_width, src_height)


def refine_window(base: ImageWindow, x_norm: float, y_norm: float) -> ImageWindow | None:
    """Square 2.5x-zoom ROI (>= 240 px) around a global point, kept inside `base`.

    Returns `None` when the ROI would not be smaller than `base` (zooming adds nothing).
    """
    short_side = min(base.width, base.height)
    side = max(POINT_REFINE_MIN_SIDE_PX, round(short_side / POINT_REFINE_ZOOM))
    if side >= short_side:
        return None
    cx = max(0.0, min(1000.0, x_norm)) / 1000.0 * (base.src_width - 1)
    cy = max(0.0, min(1000.0, y_norm)) / 1000.0 * (base.src_height - 1)
    left = round(cx - (side - 1) / 2.0)
    top = round(cy - (side - 1) / 2.0)
    left = max(base.left, min(base.left + base.width - side, left))
    top = max(base.top, min(base.top + base.height - side, top))
    return ImageWindow(left, top, side, side, base.src_width, base.src_height)


QUOTA_COOLDOWN_S = 600.0


def is_quota_error(exc: BaseException) -> bool:
    """True for HTTP 429 / RESOURCE_EXHAUSTED (daily or per-minute quota used up)."""
    code = getattr(exc, "code", None)
    text = str(exc)
    return code == 429 or "429" in text[:40] or "RESOURCE_EXHAUSTED" in text


def _decode_rgb(jpeg_bytes: bytes) -> Image.Image:
    with Image.open(io.BytesIO(jpeg_bytes)) as img:
        return img.convert("RGB")


def _encode_jpeg(img: Image.Image, *, quality: int = 85) -> bytes:
    out = io.BytesIO()
    img.save(out, format="JPEG", quality=quality)
    return out.getvalue()


def _fit_width(img: Image.Image, max_width: int) -> Image.Image:
    w, h = img.size
    if w <= max_width:
        return img
    scaled_h = max(1, round(h * (max_width / w)))
    return img.resize((max_width, scaled_h), Image.Resampling.LANCZOS)


def _window_jpeg(rgb: Image.Image, window: ImageWindow, *, upscale_to: int, max_width: int) -> bytes:
    crop = rgb.crop(window.box())
    cw, ch = crop.size
    longest = max(cw, ch)
    if 0 < longest < upscale_to:
        factor = upscale_to / longest
        crop = crop.resize((max(1, round(cw * factor)), max(1, round(ch * factor))), Image.Resampling.LANCZOS)
    return _encode_jpeg(_fit_width(crop, max_width))


@functools.cache
def _badge_font() -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    try:
        return ImageFont.load_default(size=14)
    except (OSError, ImportError, TypeError):
        return ImageFont.load_default()


def render_som_frame(
    frame_jpeg: bytes,
    candidates: Sequence[GroundingCandidate],
    virtual_screen: RectPx,
    *,
    max_width: int = SOM_MAX_WIDTH_PX,
) -> bytes:
    """Draw `#1..#N` badges at each candidate's top-left corner on a clean frame (<= 1280 px).

    The frame is assumed to cover the full virtual screen, so physical candidate bounds are mapped
    through `virtual_screen` (negative origins on secondary displays are handled).
    """
    rgb = _fit_width(_decode_rgb(frame_jpeg), max_width)
    width, height = rgb.size
    sx = width / max(1, virtual_screen.width)
    sy = height / max(1, virtual_screen.height)
    draw = ImageDraw.Draw(rgb)
    font = _badge_font()
    badge_bg = (230, 0, 115)
    pad = 2
    for k, cand in enumerate(candidates[:MAX_CANDIDATES], start=1):
        bx0 = (cand.bounds.x - virtual_screen.x) * sx
        by0 = (cand.bounds.y - virtual_screen.y) * sy
        bx1 = bx0 + cand.bounds.width * sx
        by1 = by0 + cand.bounds.height * sy
        draw.rectangle([bx0, by0, max(bx0, bx1 - 1), max(by0, by1 - 1)], outline=badge_bg, width=1)
        text = str(k)
        tl, tt, tr, tb = draw.textbbox((0, 0), text, font=font)
        tw = (tr - tl) + 2 * pad
        th = (tb - tt) + 2 * pad
        # Prefer placing the badge just above the box so it does not hide the element itself.
        badge_x = max(0.0, min(width - tw, bx0))
        badge_y = by0 - th if by0 - th >= 0 else by0
        badge_y = max(0.0, min(height - th, badge_y))
        draw.rectangle([badge_x, badge_y, badge_x + tw, badge_y + th], fill=badge_bg)
        draw.text((badge_x + pad - tl, badge_y + pad - tt), text, fill=(255, 255, 255), font=font)
    return _encode_jpeg(rgb, quality=88)


def _sanitize(text: str, limit: int) -> str:
    flat = " ".join(text.replace('"', "'").split())
    return flat[:limit]


def _point_prompt(target: str, *, refine: bool) -> str:
    lead = (
        "This image is a zoomed-in crop around a previous estimate. "
        if refine
        else "This is a clean screenshot of a Windows desktop. "
    )
    return (
        f'{lead}Point to the exact centre of: "{target}".\n'
        'Reply with strict JSON only: {"point": [y, x], "label": "short", "confidence": 0.0-1.0} '
        "where y and x are integers normalized to 0-1000 over this image (y comes first). "
        'If it is not visible, reply {"point": null, "confidence": 0.0}.'
    )


def _som_prompt(target: str, candidates: Sequence[GroundingCandidate]) -> str:
    lines = [
        f'[#{k}] {_sanitize(c.control_type, 32)} "{_sanitize(c.label, _MAX_LABEL_CHARS)}"'
        for k, c in enumerate(candidates, start=1)
    ]
    return (
        f'Target: "{target}".\n'
        "Each candidate element is outlined and has a numbered badge at its top-left corner. "
        "Badge number k corresponds to [#k] below:\n"
        + "\n".join(lines)
        + '\nReply with strict JSON only: {"element_id": <int or null>, "confidence": 0.0-1.0}. '
        "Use null if no candidate is the target."
    )


def _parse_confidence(raw: object, default: float) -> float:
    if isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
        return default
    try:
        val = float(raw)
    except (ValueError, OverflowError):
        return default
    if not math.isfinite(val):
        return default
    return max(0.0, min(1.0, val))


def _not_found(reason: str, backend: str, *, target_absent: bool = False) -> VisualTargetResult:
    return VisualTargetResult(
        found=False,
        x_norm=None,
        y_norm=None,
        confidence=0.0,
        reason=reason,
        backend=backend,
        target_absent=target_absent,
    )


def parse_point_json(raw_text: str, *, backend: str, window: ImageWindow) -> VisualTargetResult:
    """Parse Gemini-native `{"point": [y, x]}` (0-1000 over `window`) into global coordinates.

    Falls back to the legacy `{"found", "x_norm", "y_norm"}` shape, also relative to `window`.
    """
    data = extract_json_object(raw_text)
    if data is None:
        return _not_found("Invalid JSON from visual grounder", backend)
    if data.get("found", True) is not True or ("point" in data and data["point"] is None):
        return _not_found(str(data.get("label") or "Target not visible"), backend, target_absent=True)
    if "point" not in data:
        legacy = _parse_grounder_json(raw_text, backend=backend)
        if not legacy.found or legacy.x_norm is None or legacy.y_norm is None:
            return legacy
        gx, gy = window.to_global(legacy.x_norm, legacy.y_norm)
        return VisualTargetResult(
            found=True,
            x_norm=round(gx, 2),
            y_norm=round(gy, 2),
            confidence=legacy.confidence,
            reason=legacy.reason,
            backend=backend,
        )
    point = data["point"]
    if not isinstance(point, (list, tuple)) or len(point) != 2:
        return _not_found("Malformed point from visual grounder", backend)
    coords: list[float] = []
    for raw in point:
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            return _not_found("Malformed point from visual grounder", backend)
        if not 0 <= raw <= 1000:
            return _not_found("Invalid numeric coordinate values from visual grounder", backend)
        coords.append(float(raw))
    y_local, x_local = coords[0], coords[1]
    gx, gy = window.to_global(x_local, y_local)
    return VisualTargetResult(
        found=True,
        x_norm=round(gx, 2),
        y_norm=round(gy, 2),
        confidence=_parse_confidence(data.get("confidence"), _DEFAULT_POINT_CONFIDENCE),
        reason=str(data.get("label", "")),
        backend=backend,
    )


def _point_parser(window: ImageWindow) -> ResultParser:
    def _parse(raw_text: str, backend: str) -> VisualTargetResult:
        return parse_point_json(raw_text, backend=backend, window=window)

    return _parse


def parse_som_json(
    raw_text: str,
    *,
    backend: str,
    candidates: Sequence[GroundingCandidate],
    virtual_screen: RectPx,
) -> VisualTargetResult:
    """Parse `{"element_id": k}` and return the exact centre of candidate *k*'s bounds."""
    data = extract_json_object(raw_text)
    if data is None:
        return _not_found("Invalid JSON from Set-of-Mark grounder", backend)
    raw_id = data.get("element_id")
    if raw_id is None or data.get("found", True) is not True:
        return _not_found("Set-of-Mark grounder selected no element", backend)
    if isinstance(raw_id, bool):
        return _not_found("Invalid element_id from Set-of-Mark grounder", backend)
    if isinstance(raw_id, float) and raw_id.is_integer():
        elem = int(raw_id)
    elif isinstance(raw_id, int):
        elem = raw_id
    elif isinstance(raw_id, str) and len(raw_id) <= 8 and raw_id.strip().lstrip("#").isdecimal():
        elem = int(raw_id.strip().lstrip("#"))
    else:
        return _not_found("Invalid element_id from Set-of-Mark grounder", backend)
    if not 1 <= elem <= len(candidates):
        return _not_found(f"element_id {elem} is out of range 1..{len(candidates)}", backend)
    cand = candidates[elem - 1]
    if not center_on_screen(cand.bounds, virtual_screen):
        return _not_found("Selected Set-of-Mark centre lies outside the virtual screen", backend)
    x_norm, y_norm = cand.center_norm(virtual_screen)
    return VisualTargetResult(
        found=True,
        x_norm=x_norm,
        y_norm=y_norm,
        confidence=_parse_confidence(data.get("confidence"), _DEFAULT_POINT_CONFIDENCE),
        reason=f'#{elem} {cand.control_type} "{cand.label}"',
        backend=backend,
    )


@dataclass(frozen=True, slots=True)
class _PreparedFrame:
    rgb: Image.Image
    window: ImageWindow
    coarse_jpeg: bytes


def _prepare_frame(jpeg_bytes: bytes, region: tuple[float, float, float, float] | None) -> _PreparedFrame:
    rgb = _decode_rgb(jpeg_bytes)
    width, height = rgb.size
    window = region_window(width, height, region)
    coarse = _window_jpeg(rgb, window, upscale_to=0, max_width=COARSE_MAX_WIDTH_PX)
    return _PreparedFrame(rgb=rgb, window=window, coarse_jpeg=coarse)


class VisualGrounder:
    """Hedged zero-thinking grounder (Local VLM -> Fast Flash Race -> Claude Pro)."""

    def __init__(
        self,
        *,
        client: genai.Client | None,
        gemini_model: str = "gemini-4-hydrogen",
        fallback_models: tuple[str, ...] = (
            "gemini-3.8-flash",
            "gemini-3.5-flash-lite",
            "gemini-3.1-flash-lite",
        ),
        local_vlm_url: str | None = None,
        router: CognitiveRouter | None = None,
        hedge_delay_s: float = 0.55,
        ledger: QuotaLedger | None = None,
    ) -> None:
        self._client = client
        self._gemini_model = gemini_model
        seen: set[str] = {gemini_model}
        ordered_fb: list[str] = []
        for m in fallback_models:
            if m and m not in seen:
                seen.add(m)
                ordered_fb.append(m)
        self._fallback_models = tuple(ordered_fb)
        self._local_vlm_url = (local_vlm_url or os.environ.get("SKYFALL_LOCAL_VLM_URL", "")).strip()
        self._router = router
        self._hedge_delay_s = max(0.05, hedge_delay_s)
        # Shared with every other model user: a model out of quota is skipped everywhere.
        self._ledger = ledger if ledger is not None else shared_ledger()
        self._on_device: OnDeviceGrounder | None = None
        self._on_device_wait_s = ON_DEVICE_WAIT_S

    def attach_on_device(self, model: OnDeviceGrounder | None, *, wait_s: float = ON_DEVICE_WAIT_S) -> None:
        """Use a model running on this PC first for crops; the cloud is asked only if it is slow
        or finds nothing."""
        self._on_device = model
        self._on_device_wait_s = max(0.1, wait_s)

    async def on_device_only(self, image: bytes, target: str) -> VisualTargetResult | None:
        """The on-device model's answer for `image`, or None when it does not run on this PC.
        Used to cross-check one of its answers against another view of the screen."""
        local = self._on_device
        if local is None or not local.ready:
            return None
        try:
            return await local.locate(image, target)
        except Exception:
            return None

    async def cloud_only(self, image: bytes, target: str, *, refine: bool = True) -> VisualTargetResult:
        """Lookup by the cloud model alone (it reads and reasons more carefully): used when two
        on-device answers disagree. Coordinates are `[0..1000]` over `image`."""
        return await self._locate_cloud(image, target, refine=refine)

    def nudge_on_device(self) -> None:
        """Wake the on-device model's graphics card ahead of a likely click."""
        if self._on_device is not None and self._on_device.ready:
            self._on_device.nudge()

    async def locate(
        self,
        jpeg_bytes: bytes,
        target_description: str,
        *,
        region: tuple[float, float, float, float] | None = None,
        refine: bool = True,
    ) -> VisualTargetResult:
        """Point at the target on the whole frame (or `region` of it), global `[0..1000]`.

        On the whole frame the on-device model is asked first when it runs on this PC."""
        if region is None:
            return await self._on_device_first(
                jpeg_bytes,
                target_description,
                lambda: self._locate_cloud(jpeg_bytes, target_description, refine=refine),
            )
        return await self._locate_cloud(jpeg_bytes, target_description, region=region, refine=refine)

    async def _locate_cloud(
        self,
        jpeg_bytes: bytes,
        target_description: str,
        *,
        region: tuple[float, float, float, float] | None = None,
        refine: bool = True,
    ) -> VisualTargetResult:
        """Native `{"point": [y, x]}` pointing on the clean frame plus one 2.5x ROI refinement.

        Returned coordinates are global `[0..1000]` over the full frame even when `region` is set.
        `refine=False` skips the second (zoomed) model call.
        """
        target = _sanitize(target_description, _MAX_TARGET_CHARS)
        try:
            prepared = await asyncio.to_thread(_prepare_frame, jpeg_bytes, region)
        except (OSError, ValueError) as exc:
            return _not_found(f"Undecodable frame for visual grounding ({exc})", "frame_decode")

        coarse = await self._query_chain(
            image_jpeg=prepared.coarse_jpeg,
            prompt=_point_prompt(target, refine=False),
            high_res=region is not None,
            parse=_point_parser(prepared.window),
            tag="locate",
        )
        if isinstance(coarse, str):
            return _not_found(f"Visual grounder fallback exhausted ({coarse[:180]})", "fallback_exhausted")
        if not coarse.found or coarse.x_norm is None or coarse.y_norm is None:
            return coarse

        roi = refine_window(prepared.window, coarse.x_norm, coarse.y_norm) if refine else None
        if roi is None:
            return coarse
        try:
            crop_jpeg = await asyncio.to_thread(
                _window_jpeg,
                prepared.rgb,
                roi,
                upscale_to=_REFINE_UPSCALE_TARGET_PX,
                max_width=COARSE_MAX_WIDTH_PX,
            )
        except (OSError, ValueError):
            return coarse
        refined = await self._query_chain(
            image_jpeg=crop_jpeg,
            prompt=_point_prompt(target, refine=True),
            high_res=True,
            parse=_point_parser(roi),
            tag="refine",
        )
        if isinstance(refined, VisualTargetResult) and refined.target_absent:
            return refined
        if (
            isinstance(refined, VisualTargetResult)
            and refined.found
            and refined.x_norm is not None
            and refined.y_norm is not None
        ):
            return VisualTargetResult(
                found=True,
                x_norm=refined.x_norm,
                y_norm=refined.y_norm,
                confidence=refined.confidence,
                reason=f"{refined.reason} (refined in {POINT_REFINE_ZOOM}x ROI)".strip(),
                backend=refined.backend,
            )
        return coarse

    async def locate_crop(self, crop_jpeg: bytes, target_description: str) -> VisualTargetResult:
        """Point inside an already-tight crop with a single model call.

        The caller cropped around a hint, so a zoom-refine cascade would only add a second round
        trip. A crop wider than `COARSE_MAX_WIDTH_PX` is downscaled for the model, so it still
        gets one refinement. Coordinates are `[0..1000]` over the crop (y/x already resolved).
        """
        try:
            with Image.open(io.BytesIO(crop_jpeg)) as probe:
                wide = probe.size[0] > COARSE_MAX_WIDTH_PX
        except (OSError, ValueError):
            return _not_found("Undecodable crop for visual grounding", "frame_decode")
        return await self._on_device_first(
            crop_jpeg,
            target_description,
            lambda: self._locate_cloud(crop_jpeg, target_description, refine=wide),
        )

    async def _on_device_first(
        self,
        image: bytes,
        target: str,
        cloud: Callable[[], Awaitable[VisualTargetResult]],
    ) -> VisualTargetResult:
        """The on-device model answers in a few hundred milliseconds and costs nothing: the
        cloud starts only if it is slower than `wait_s` or finds nothing. Coordinates are
        `[0..1000]` over `image` from either."""
        local = self._on_device
        if local is None or not local.ready:
            return await cloud()
        task = asyncio.create_task(local.locate(image, target))
        done, _ = await asyncio.wait({task}, timeout=self._on_device_wait_s)
        if task in done:
            if task.exception() is None and task.result().found:
                return task.result()
            return await cloud()
        # Still working: whichever answers first with a point wins.
        cloud_task = asyncio.create_task(_as_coroutine(cloud))
        pending: set[asyncio.Task[VisualTargetResult]] = {task, cloud_task}
        try:
            while pending:
                finished, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
                for one in finished:
                    if one.exception() is None and one.result().found:
                        return one.result()
            return cloud_task.result() if cloud_task.exception() is None else task.result()
        finally:
            if not cloud_task.done():
                cloud_task.cancel()

    async def locate_with_som(
        self,
        frame_jpeg: bytes,
        target: str,
        candidates: Sequence[GroundingCandidate],
        *,
        virtual_screen: RectPx,
    ) -> VisualTargetResult:
        """Set-of-Mark grounding: the model picks a badge id; we click that box's exact centre."""
        cands = list(candidates[:MAX_CANDIDATES])
        if not cands:
            return _not_found("No Set-of-Mark candidates supplied", "som")
        try:
            som_jpeg = await asyncio.to_thread(render_som_frame, frame_jpeg, cands, virtual_screen)
        except (OSError, ValueError) as exc:
            return _not_found(f"Undecodable frame for Set-of-Mark grounding ({exc})", "frame_decode")

        def _parse(raw_text: str, backend: str) -> VisualTargetResult:
            return parse_som_json(raw_text, backend=backend, candidates=cands, virtual_screen=virtual_screen)

        res = await self._query_chain(
            image_jpeg=som_jpeg,
            prompt=_som_prompt(_sanitize(target, _MAX_TARGET_CHARS), cands),
            high_res=True,
            parse=_parse,
            tag="som",
        )
        if isinstance(res, str):
            return _not_found(f"Set-of-Mark grounder exhausted ({res[:180]})", "fallback_exhausted")
        return res

    async def _query_chain(
        self,
        *,
        image_jpeg: bytes,
        prompt: str,
        high_res: bool,
        parse: ResultParser,
        tag: str,
    ) -> VisualTargetResult | str:
        """Local VLM -> hedged Gemini race -> Claude. Returns an error string when all fail."""
        if self._local_vlm_url:
            local_res = await asyncio.to_thread(self._query_local_vlm, image_jpeg, prompt, parse)
            if local_res is not None:
                return local_res

        if self._client is not None:
            raced = await self._race_gemini_grounders(
                image_jpeg=image_jpeg, prompt=prompt, high_res=high_res, parse=parse
            )
            if isinstance(raced, VisualTargetResult):
                return raced
            last_err = raced
        else:
            last_err = "No visual grounding client configured"

        if self._router is not None and self._router.has_claude:
            D_DRIVE_TMP.mkdir(parents=True, exist_ok=True)
            # A distinct file per query prevents concurrent requests from replacing
            # each other's screen contents. Also clean up when the user hits Stop.
            with tempfile.NamedTemporaryFile(
                dir=D_DRIVE_TMP, prefix=f"visual_{tag}_", suffix=".jpg", delete_on_close=False
            ) as roi:
                roi.write(image_jpeg)
                roi.close()
                txt, badge = await self._router.generate_specialist(
                    prompt, image_path=Path(roi.name), timeout_s=20.0, prefer_free_first=False
                )
            if txt is not None:
                return parse(txt, badge)

        return last_err

    async def _call_single_model(
        self,
        *,
        model_id: str,
        content: types.Content,
        media_res: types.MediaResolution,
        parse: ResultParser,
    ) -> VisualTargetResult:
        client = self._client
        if client is None:
            raise RuntimeError("No visual grounding client configured")
        resp = await client.aio.models.generate_content(
            model=model_id,
            contents=content,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                temperature=0.0,
                max_output_tokens=160,
                media_resolution=media_res,
                thinking_config=types.ThinkingConfig(thinking_budget=0),
                http_options=types.HttpOptions(
                    timeout=_MODEL_REQUEST_TIMEOUT_MS, retry_options=types.HttpRetryOptions(attempts=1)
                ),
            ),
        )
        return parse(resp.text or "{}", model_id)

    async def _race_gemini_grounders(
        self,
        *,
        image_jpeg: bytes,
        prompt: str,
        high_res: bool,
        parse: ResultParser,
    ) -> VisualTargetResult | str:
        """Hedged Flash race: start primary; fire backup at `hedge_delay_s` or instant error."""
        content = types.Content(
            role="user",
            parts=[
                types.Part.from_bytes(data=image_jpeg, mime_type="image/jpeg"),
                types.Part.from_text(text=prompt),
            ],
        )
        media_res = (
            types.MediaResolution.MEDIA_RESOLUTION_HIGH
            if high_res
            else types.MediaResolution.MEDIA_RESOLUTION_MEDIUM
        )
        all_models = (self._gemini_model, *self._fallback_models)
        # Free-tier daily quotas run out: skip models in cooldown so a 429 costs one call, not one
        # per lookup. If every model is cooling down, try them all anyway.
        models = tuple(self._ledger.filter(all_models)) or all_models
        pending: set[asyncio.Task[VisualTargetResult]] = set()
        last_not_found: VisualTargetResult | None = None
        last_err = "no candidate succeeded"
        next_model = 0
        try:
            while pending or next_model < len(models):
                if next_model < len(models):
                    model_id = models[next_model]
                    next_model += 1
                    pending.add(
                        asyncio.create_task(
                            self._call_single_model(
                                model_id=model_id, content=content, media_res=media_res, parse=parse
                            ),
                            name=model_id,
                        )
                    )
                timeout = self._hedge_delay_s if next_model < len(models) else _RACE_FINAL_WAIT_S
                done, pending = await asyncio.wait(
                    pending, timeout=timeout, return_when=asyncio.FIRST_COMPLETED
                )
                if not done and next_model == len(models):
                    break
                winner: VisualTargetResult | None = None
                for finished in done:
                    try:
                        res = finished.result()
                    except Exception as exc:
                        last_err = f"{finished.get_name()}: {exc}"
                        name = finished.get_name()
                        if not self._ledger.record_error(name, str(exc)) and is_quota_error(exc):
                            self._ledger.record_exhausted(
                                name, wait_s=QUOTA_COOLDOWN_S, reason="quota exhausted (429)"
                            )
                        continue
                    if not self._ledger.available(finished.get_name()):
                        # Tried while marked unusable (every model was) and it answered: usable again.
                        self._ledger.record_ok(finished.get_name())
                    if res.found:
                        if winner is None or res.confidence > winner.confidence:
                            winner = res
                    elif last_not_found is None or res.target_absent:
                        last_not_found = res
                if winner is not None:
                    return winner
        finally:
            # Drain cancelled siblings without swallowing cancellation of the parent.
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)

        if last_not_found is not None:
            return last_not_found
        return last_err

    def _query_local_vlm(
        self, image_jpeg: bytes, prompt: str, parse: ResultParser
    ) -> VisualTargetResult | None:
        b64 = base64.b64encode(image_jpeg).decode("ascii")
        payload = json.dumps(
            {
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": prompt},
                            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                        ],
                    }
                ],
                "temperature": 0.0,
                "max_tokens": 140,
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            self._local_vlm_url,
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=2.5) as resp:
                raw = json.loads(resp.read().decode("utf-8"))
                content = str(raw["choices"][0]["message"]["content"])
                return parse(content, "local_vlm")
        except (OSError, urllib.error.URLError, KeyError, IndexError, ValueError):
            return None


def _parse_grounder_json(raw_text: str, *, backend: str) -> VisualTargetResult:
    data = extract_json_object(raw_text)
    if data is None:
        return VisualTargetResult(
            found=False,
            x_norm=None,
            y_norm=None,
            confidence=0.0,
            reason="Invalid JSON from visual grounder",
            backend=backend,
        )
    try:
        found = data.get("found") is True
        x_raw = data.get("x_norm")
        y_raw = data.get("y_norm")
        x_norm = float(str(x_raw)) if isinstance(x_raw, (int, float, str)) else None
        y_norm = float(str(y_raw)) if isinstance(y_raw, (int, float, str)) else None
        conf_raw = data.get("confidence", 0.0)
        conf = float(str(conf_raw)) if isinstance(conf_raw, (int, float, str)) else 0.0
        if x_norm is not None and not 0.0 <= x_norm <= 1000.0:
            raise ValueError("Invalid x_norm")
        if y_norm is not None and not 0.0 <= y_norm <= 1000.0:
            raise ValueError("Invalid y_norm")
        if not math.isfinite(conf):
            raise ValueError("Non-finite confidence")
        conf = max(0.0, min(1.0, conf))
    except ValueError:
        return VisualTargetResult(
            found=False,
            x_norm=None,
            y_norm=None,
            confidence=0.0,
            reason="Invalid numeric coordinate values from visual grounder",
            backend=backend,
        )
    reason = str(data.get("reason", ""))
    return VisualTargetResult(
        found=found and x_norm is not None and y_norm is not None,
        x_norm=x_norm,
        y_norm=y_norm,
        confidence=conf,
        reason=reason,
        backend=backend,
    )
