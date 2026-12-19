"""Sub-25ms local visual grounding engine (UIA + WinRT OCR) with strict acceptance rules.

Phase 7 grounding contract (docs/PHASE7_BUILD_SPEC.md section 5):

* Large containers such as windows, panes and documents are never click targets.
* Interactive leaf controls receive a fixed preference bonus.
* Partial (substring/prefix) text matches are penalised by their length ratio.
* A match is accepted only when it is strong (>= 82) and unambiguous (margin >= 15 over the
  best *distinct* runner-up). Otherwise `resolve_fast` returns `None` and the ranked list is
  available via `FastVisualLocator.candidates` for Set-of-Mark escalation.
* A model coordinate hint alone never produces `found=True`.
"""

from __future__ import annotations

import asyncio
import contextlib
import difflib
import io
import math
import re
import time
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from typing import Any, Literal, Protocol, TypeVar, runtime_checkable

import numpy as np
from PIL import Image

from skyfall_brain.proto import (
    FramePacket,
    OcrSnapshotPayload,
    OcrWordBox,
    RectPx,
    UiaNode,
    UiaTreeSnapshot,
)

_FILLER_WORDS: frozenset[str] = frozenset(
    {
        "the",
        "a",
        "an",
        "my",
        "on",
        "in",
        "at",
        "of",
        "for",
        "to",
        "icon",
        "button",
        "tab",
        "shortcut",
        "app",
        "application",
        "link",
        "menu",
        "item",
        "desktop",
        "screen",
        "taskbar",
        "circle",
        "show",
        "me",
        "click",
    }
)

CONTAINER_CONTROL_TYPES: frozenset[str] = frozenset(
    {
        "Window",
        "Pane",
        "Document",
        "Group",
        "Custom",
        "TitleBar",
        "ToolBar",
        "MenuBar",
        "Tab",
        "List",
        "Tree",
        "DataGrid",
        "Table",
    }
)
"""UIA control types that are rejected when they are large (spec 5.1)."""

INTERACTIVE_CONTROL_TYPES: frozenset[str] = frozenset(
    {
        "Button",
        "ListItem",
        "TabItem",
        "MenuItem",
        "Hyperlink",
        "CheckBox",
        "RadioButton",
        "Edit",
        "ComboBox",
        "SplitButton",
        "TreeItem",
        "DataItem",
    }
)
"""UIA control types that receive `INTERACTIVE_BONUS` (spec 5.2)."""

ROW_CONTROL_TYPES: frozenset[str] = frozenset({"ListItem", "DataItem", "TreeItem"})
"""List, grid and tree rows. Their accessible name is often the row's title followed by
details (a time, a preview, a count), so the title leads the name."""
ROW_NOUNS: frozenset[str] = frozenset(
    {"chat", "chats", "conversation", "thread", "row", "item", "entry", "contact", "result", "email", "mail"}
)
"""Words that name a row's kind rather than its title ("Sakshi's chat", "chat with Sakshi")."""
ROW_TITLE_SCORE: float = 86.0
"""A row whose name starts with the whole target (e.g. 'Sakshi 8:03 am ...' for 'Sakshi')."""

INTERACTIVE_BONUS: float = 12.0
CONTAINER_MAX_AREA_FRACTION: float = 0.18
CONTAINER_MAX_WIDTH_PX: int = 900
CONTAINER_MAX_HEIGHT_PX: int = 400
LENGTH_PENALTY_FLOOR: float = 0.45
ACCEPT_MIN_SCORE: float = 82.0
ACCEPT_MIN_MARGIN: float = 15.0
MAX_CANDIDATES: int = 40

# A model hint may influence candidate ordering for Set-of-Mark, never local acceptance.
_HINT_MAX_BONUS: float = 6.0
_HINT_DECAY_PER_NORM: float = 0.02
_AUTOMATION_ID_WEIGHT: float = 0.9
_SAME_ELEMENT_IOU: float = 0.6
_DEDUPE_IOU: float = 0.6
_CONTAINMENT_TOLERANCE_PX: int = 2

_T = TypeVar("_T")

ROLE_KINDS: dict[str, frozenset[str]] = {
    "button": frozenset({"Button", "SplitButton"}),
    "icon": frozenset({"Button", "SplitButton", "Image"}),
    "link": frozenset({"Hyperlink"}),
    "tab": frozenset({"TabItem"}),
    "checkbox": frozenset({"CheckBox"}),
    "menu item": frozenset({"MenuItem"}),
    "field": frozenset({"Edit", "ComboBox"}),
    "box": frozenset({"Edit", "ComboBox"}),
    "bar": frozenset({"Edit", "ComboBox"}),
    "input": frozenset({"Edit", "ComboBox"}),
}
"""Trailing role word in a spoken target ("search box") -> UIA control types it names."""

# Box-hint scoped acceptance (Phase 8): the hint narrows the search, so the absolute bar is lower
# than the global 82, but the text must still match well and clearly beat every other element.
HINT_ACCEPT_MIN_SCORE: float = 70.0
HINT_ACCEPT_MIN_MARGIN: float = 12.0
HINT_MIN_TEXT_SCORE: float = 50.0
HINT_SPATIAL_MAX_BONUS: float = 12.0
HINT_SPATIAL_DECAY_PER_NORM: float = 0.3
HINT_ROLE_BONUS: float = 8.0
_HINT_CLUSTER_SLACK: float = 15.0
_OCR_PHRASE_GAP_RATIO: float = 0.6
_FUZZY_TOKEN_RATIO: float = 0.84
_TARGET_NOISE_WORDS: frozenset[str] = _FILLER_WORDS | frozenset(
    {"field", "box", "bar", "input", "video", "tile", "thumbnail", "checkbox", "entry", "textbox", "text"}
)

GroundingSource = Literal["uia", "ocr"]


@dataclass(frozen=True, slots=True)
class ResolvedTarget:
    """Result returned by `FastVisualLocator.resolve_fast` in single-digit milliseconds."""

    found: bool
    x_norm: float
    y_norm: float
    radius_px: int
    matched_label: str
    source: str
    elapsed_ms: float
    confidence: float = 0.95
    window_hwnd: int = 0
    bounds: RectPx | None = None
    control_type: str = ""
    automation_id: str = ""


def center_on_screen(bounds: RectPx, vscreen: RectPx) -> bool:
    """Reject invisible centres before normalization can clamp them onto a display edge."""
    return (
        bounds.width > 0
        and bounds.height > 0
        and vscreen.x <= bounds.x + bounds.width // 2 < vscreen.x + vscreen.width
        and vscreen.y <= bounds.y + bounds.height // 2 < vscreen.y + vscreen.height
    )


def bounds_center_norm(bounds: RectPx, vscreen: RectPx) -> tuple[float, float]:
    """Map the centre of physical virtual-desktop `bounds` into `[0..1000]` normalized coords.

    Handles negative virtual-screen origins (secondary displays left of / above the primary).
    """
    # Windows rectangles have exclusive right/bottom edges. Use an interior pixel
    # even for one-pixel controls, where a half-pixel can round out of bounds.
    cx = bounds.x + bounds.width // 2
    cy = bounds.y + bounds.height // 2
    vw = max(1, vscreen.width - 1)
    vh = max(1, vscreen.height - 1)
    xn = max(0.0, min(1000.0, (cx - vscreen.x) / vw * 1000.0))
    yn = max(0.0, min(1000.0, (cy - vscreen.y) / vh * 1000.0))
    return xn, yn


@dataclass(frozen=True, slots=True)
class GroundingCandidate:
    """One ranked on-screen element that matched a target description (spec 5.4)."""

    label: str
    control_type: str
    bounds: RectPx
    source: GroundingSource
    score: float
    window_hwnd: int = 0
    automation_id: str = ""

    def center_norm(self, virtual_screen: RectPx) -> tuple[float, float]:
        """Exact centre of this candidate's bounds in `[0..1000]` virtual-desktop coordinates."""
        return bounds_center_norm(self.bounds, virtual_screen)


def _spoken_label(target: str) -> str:
    """Remove quoting around a UI label, preserving punctuation inside the name."""
    raw = re.sub(r"\b(sign|log)-(in|out)\b", r"\1 \2", target.strip().casefold())
    raw = raw.translate(str.maketrans("\u2018\u2019\u201c\u201d", "''\"\""))
    raw = re.sub(r"""(?:^|(?<=\s))['"]([^"']+)['"](?=\s|$)""", r"\1", raw)
    return re.sub(
        r"\bmagnifying[ -]glass(?: (?:search|for search))?(?: (?:button|icon))?\b", "search button", raw
    )


def normalize_target_query(target: str) -> str:
    """Strip conversational filler ('icon on my desktop') so 'YouTube' matches directly."""
    raw = _spoken_label(target)
    if not raw:
        return ""
    if re.fullmatch(r"(?:the )?(?:sign|log) (?:in|out)(?: (?:link|button))?", raw):
        return raw.removeprefix("the ").removesuffix(" button").removesuffix(" link")
    tokens = [t for t in re.findall(r"[a-z0-9_.\-+]+", raw) if t not in _FILLER_WORDS]
    return " ".join(tokens) if tokens else raw


def is_large_container(control_type: str, bounds: RectPx, virtual_screen: RectPx) -> bool:
    """True when a UIA node is a container type that is too large to be a click target."""
    if control_type not in CONTAINER_CONTROL_TYPES:
        return False
    screen_area = max(1, virtual_screen.width) * max(1, virtual_screen.height)
    area = bounds.width * bounds.height
    if area > CONTAINER_MAX_AREA_FRACTION * screen_area:
        return True
    return bounds.width > CONTAINER_MAX_WIDTH_PX and bounds.height > CONTAINER_MAX_HEIGHT_PX


def text_match_score(candidate_raw: str, needle: str) -> float:
    """Pure text similarity in `[0..100]` including the substring length penalty (spec 5.3)."""
    cand = " ".join(candidate_raw.strip().lower().split())
    if not cand or not needle:
        return 0.0
    tokens = re.findall(r"[a-z0-9_.\-+]+", cand)
    cand_tokens = " ".join(tokens)
    if cand == needle or cand_tokens == needle:
        return 100.0
    # The target had filler words removed ('type a message' -> 'type message'): compare the
    # label the same way.
    if " ".join(t for t in tokens if t not in _FILLER_WORDS) == needle:
        return 100.0
    words = needle.split()
    if cand.startswith(needle) or needle == cand.split(" - ")[0].strip():
        base = 82.0
    elif needle in cand:
        base = 66.0
    elif words and all(w in cand for w in words):
        base = 52.0
    else:
        return 0.0
    ratio = len(needle) / max(1, len(cand))
    return base * max(LENGTH_PENALTY_FLOOR, min(1.0, ratio))


def row_title_score(candidate_raw: str, needle: str) -> float:
    """`ROW_TITLE_SCORE` when a row's name begins with the whole `needle` as words, else 0."""
    cand = " ".join(candidate_raw.strip().lower().split())
    if not needle or not cand.startswith(needle):
        return 0.0
    rest = cand[len(needle) :]
    return ROW_TITLE_SCORE if not rest or not (rest[0].isalnum() or rest[0] == "_") else 0.0


def row_title_query(needle: str) -> str:
    """The row title inside a target that names a row by kind: 'sakshi s chat' -> 'sakshi',
    'chat with sakshi' -> 'sakshi'. Returns `needle` unchanged when it names no row kind."""
    words = needle.split()
    if len(words) > 2 and words[0] in ROW_NOUNS and words[1] in {"with", "from"}:
        words = words[2:]
    while len(words) > 1 and words[-1] in ROW_NOUNS:
        words.pop()
        if len(words) > 1 and words[-1] == "s":
            words.pop()  # possessive: "sakshi's" tokenizes as "sakshi s"
    return " ".join(words)


def _score_candidate(
    candidate_raw: str,
    needle: str,
    *,
    control_type: str,
    cand_xy: tuple[float, float],
    hint_xy: tuple[float, float] | None,
) -> float:
    base = text_match_score(candidate_raw, needle)
    if control_type in ROW_CONTROL_TYPES:
        base = max(base, row_title_score(candidate_raw, needle))
    if base <= 0.0:
        return 0.0
    if control_type in INTERACTIVE_CONTROL_TYPES:
        base += INTERACTIVE_BONUS
    if hint_xy is not None:
        dist = math.hypot(cand_xy[0] - hint_xy[0], cand_xy[1] - hint_xy[1])
        base += max(0.0, _HINT_MAX_BONUS - dist * _HINT_DECAY_PER_NORM)
    return base


def score_uia_nodes(
    nodes: Iterable[UiaNode],
    needle: str,
    *,
    virtual_screen: RectPx,
    hint_xy: tuple[float, float] | None = None,
) -> list[GroundingCandidate]:
    """Score UIA nodes against `needle`, dropping disabled, empty and large container nodes."""
    out: list[GroundingCandidate] = []
    if not needle:
        return out
    for node in nodes:
        if not node.is_enabled or not center_on_screen(node.bounds, virtual_screen):
            continue
        if is_large_container(node.control_type, node.bounds, virtual_screen):
            continue
        cxy = bounds_center_norm(node.bounds, virtual_screen)
        s_name = _score_candidate(
            node.name, needle, control_type=node.control_type, cand_xy=cxy, hint_xy=hint_xy
        )
        s_auto = (
            _score_candidate(
                node.automation_id,
                needle,
                control_type=node.control_type,
                cand_xy=cxy,
                hint_xy=hint_xy,
            )
            * _AUTOMATION_ID_WEIGHT
        )
        score = max(s_name, s_auto)
        if score <= 0.0:
            continue
        out.append(
            GroundingCandidate(
                label=node.name or node.automation_id,
                control_type=node.control_type,
                bounds=node.bounds,
                source="uia",
                score=round(score, 3),
                window_hwnd=node.window_hwnd,
                automation_id=node.automation_id,
            )
        )
    out.sort(key=lambda c: c.score, reverse=True)
    return out


def score_ocr_words(
    words: Iterable[OcrWordBox],
    needle: str,
    *,
    virtual_screen: RectPx,
    hint_xy: tuple[float, float] | None = None,
) -> list[GroundingCandidate]:
    """Score WinRT OCR word boxes against `needle` (OCR words carry no control type)."""
    out: list[GroundingCandidate] = []
    if not needle:
        return out
    for word in words:
        if not center_on_screen(word.bounds, virtual_screen):
            continue
        cxy = bounds_center_norm(word.bounds, virtual_screen)
        score = _score_candidate(word.text, needle, control_type="Text", cand_xy=cxy, hint_xy=hint_xy)
        if score <= 0.0:
            continue
        out.append(
            GroundingCandidate(
                label=word.text,
                control_type="Text",
                bounds=word.bounds,
                source="ocr",
                score=round(score, 3),
            )
        )
    out.sort(key=lambda c: c.score, reverse=True)
    return out


def _iou(a: RectPx, b: RectPx) -> float:
    ix0 = max(a.x, b.x)
    iy0 = max(a.y, b.y)
    ix1 = min(a.x + a.width, b.x + b.width)
    iy1 = min(a.y + a.height, b.y + b.height)
    inter = max(0, ix1 - ix0) * max(0, iy1 - iy0)
    union = a.width * a.height + b.width * b.height - inter
    return inter / union if union > 0 else 0.0


def _contains(outer: RectPx, inner: RectPx) -> bool:
    tol = _CONTAINMENT_TOLERANCE_PX
    return (
        inner.x >= outer.x - tol
        and inner.y >= outer.y - tol
        and inner.x + inner.width <= outer.x + outer.width + tol
        and inner.y + inner.height <= outer.y + outer.height + tol
    )


def same_element_bounds(a: RectPx, b: RectPx) -> bool:
    """True when two boxes describe the same on-screen element (overlap or nested label)."""
    return _iou(a, b) >= _SAME_ELEMENT_IOU or _contains(a, b) or _contains(b, a)


def select_accepted(ranked: list[GroundingCandidate]) -> GroundingCandidate | None:
    """Apply the spec 5.4 acceptance rule to a score-descending candidate list."""
    if not ranked:
        return None
    best = ranked[0]
    if best.score < ACCEPT_MIN_SCORE:
        return None
    for other in ranked[1:]:
        if same_element_bounds(best.bounds, other.bounds):
            continue
        if best.score - other.score < ACCEPT_MIN_MARGIN:
            return None
        break
    return best


def _merge_ranked(*groups: list[GroundingCandidate]) -> list[GroundingCandidate]:
    merged = [c for g in groups for c in g]
    merged.sort(key=lambda c: c.score, reverse=True)
    return merged


def _dedupe(ranked: list[GroundingCandidate]) -> list[GroundingCandidate]:
    kept: list[GroundingCandidate] = []
    for cand in ranked:
        if any(_iou(cand.bounds, k.bounds) >= _DEDUPE_IOU for k in kept):
            continue
        kept.append(cand)
    return kept


def snap_norm_to_salient_icon(
    jpeg_bytes: bytes,
    x_norm: float,
    y_norm: float,
    *,
    search_radius_px: int = 72,
) -> tuple[float, float, int]:
    """Refine approximate coordinates to the local salient icon/button centroid in ~3 ms."""
    if not jpeg_bytes:
        return x_norm, y_norm, 50
    try:
        with Image.open(io.BytesIO(jpeg_bytes)) as img:
            w, h = img.size
            if w < 16 or h < 16:
                return x_norm, y_norm, 50

            cx = round(max(0.0, min(1000.0, x_norm)) / 1000.0 * (w - 1))
            cy = round(max(0.0, min(1000.0, y_norm)) / 1000.0 * (h - 1))
            rad = max(24, search_radius_px)
            x0 = max(0, cx - rad)
            y0 = max(0, cy - rad)
            x1 = min(w, cx + rad + 1)
            y1 = min(h, cy + rad + 1)
            if x1 - x0 < 12 or y1 - y0 < 12:
                return x_norm, y_norm, 50

            patch = np.asarray(img.crop((x0, y0, x1, y1)).convert("RGB"), dtype=np.float32)
            # Estimate wallpaper / local panel background from 2px perimeter ring median.
            border = np.concatenate(
                [patch[0, :, :], patch[-1, :, :], patch[:, 0, :], patch[:, -1, :]], axis=0
            )
            bg = np.median(border, axis=0)
            color_diff = np.linalg.norm(patch - bg, axis=2)

            gray = patch.mean(axis=2)
            grad = np.zeros_like(gray)
            grad[:, 1:] += np.abs(gray[:, 1:] - gray[:, :-1])
            grad[1:, :] += np.abs(gray[1:, :] - gray[:-1, :])

            ph, pw = color_diff.shape
            yy, xx = np.mgrid[0:ph, 0:pw]
            local_cx = float(cx - x0)
            local_cy = float(cy - y0)
            sigma2 = float((rad * 0.65) ** 2)
            prior = np.exp(-((xx - local_cx) ** 2 + (yy - local_cy) ** 2) / max(1.0, 2.0 * sigma2))
            score = (color_diff + grad * 0.85) * prior

            peak = float(np.max(score))
            if peak < 22.0:
                return x_norm, y_norm, 50

            mask = score >= max(14.0, peak * 0.42)
            if not np.any(mask):
                return x_norm, y_norm, 50

            weights = np.where(mask, score, 0.0)
            total_w = float(np.sum(weights))
            if total_w <= 1e-6:
                return x_norm, y_norm, 50

            snap_lx = float(np.sum(xx * weights) / total_w)
            snap_ly = float(np.sum(yy * weights) / total_w)
            xs_mask = xx[mask]
            ys_mask = yy[mask]
            span_w = int(np.max(xs_mask) - np.min(xs_mask)) if xs_mask.size else 40
            span_h = int(np.max(ys_mask) - np.min(ys_mask)) if ys_mask.size else 40
            fitted_r = max(42, min(115, max(span_w, span_h) // 2 + 16))

            gx = x0 + snap_lx
            gy = y0 + snap_ly
            out_xn = max(0.0, min(1000.0, gx / max(1, w - 1) * 1000.0))
            out_yn = max(0.0, min(1000.0, gy / max(1, h - 1) * 1000.0))
            return round(out_xn, 2), round(out_yn, 2), fitted_r
    except (OSError, ValueError, Image.DecompressionBombError):
        return x_norm, y_norm, 50


@runtime_checkable
class OcrIpcProtocol(Protocol):
    """Optional IPC capability for in-process Rust WinRT hardware OCR snapshots."""

    async def request_ocr_snapshot(self, timeout_s: float = 3.0) -> OcrSnapshotPayload:
        """Return the OCR words and physical bounds from the current desktop."""


class LocatorIpcProtocol(Protocol):
    """Minimal IPC interface required by `FastVisualLocator`."""

    async def request_uia_snapshot(
        self,
        *,
        foreground_only: bool = True,
        target_hwnd: int | None = None,
        window_query: str | None = None,
        timeout_s: float = 3.0,
    ) -> UiaTreeSnapshot:
        """Return visible UI Automation nodes for the specified window scope."""


REGION_OCR_TIMEOUT_S = 1.0
"""A region read normally takes tens of milliseconds; no answer in this time means the daemon
does not support it."""

_DESKTOP_ICON_QUERY = re.compile(r"\b(?:icon|shortcut)\b", re.IGNORECASE)


class FastVisualLocator:
    """Zero-latency local perception cache + strict UIA/OCR matcher (< 25 ms)."""

    def __init__(self, *, uia_ttl_s: float = 1.2, ocr_ttl_s: float = 1.4) -> None:
        self._uia_ttl_s = uia_ttl_s
        self._ocr_ttl_s = ocr_ttl_s
        self._generation: int = 0
        self._scoped: tuple[str, float, UiaTreeSnapshot] | None = None
        self._cached_uia: UiaTreeSnapshot | None = None
        self._cached_uia_ts: float = 0.0
        self._cached_ocr: OcrSnapshotPayload | None = None
        self._region_ocr_ok = True
        # Bounds of a window when it is the one in front (nothing of another app covers it), so
        # text read inside them belongs to it. Set by the orchestrator; None reads no text.
        self.front_window_bounds: Callable[[int], RectPx | None] | None = None
        self._cached_ocr_ts: float = 0.0
        self._inflight: dict[str, asyncio.Future[Any]] = {}

    def invalidate(self) -> None:
        """Invalidate cached UIA/OCR snapshots and bump generation to fence in-flight fetches."""
        self._generation += 1
        self._scoped = None
        self._cached_uia = None
        self._cached_ocr = None
        self._cached_uia_ts = 0.0
        self._cached_ocr_ts = 0.0
        self._inflight.clear()

    async def prewarm(self, ipc: LocatorIpcProtocol) -> None:
        """Refresh cross-window + Desktop UIA tree cleanly in background."""
        with contextlib.suppress(OSError, RuntimeError, ValueError):
            await self._get_uia(ipc, force=False)

    async def prewarm_window(self, ipc: LocatorIpcProtocol, hwnd: int) -> None:
        """Populate precisely the cache used by foreground visual commands."""
        await self._get_uia(ipc, window_query=f"hwnd:{hwnd}")

    async def _shared(self, key: str, factory: Callable[[], Awaitable[_T]]) -> _T:
        """Run `factory` once per `key`; callers share it and cancelling a caller never aborts it.

        A snapshot that outlives a caller's tight budget (for example the 450 ms fast lane) still
        completes in the background and lands in the cache, so the next attempt is a cache hit.
        """
        fut = self._inflight.get(key)
        if fut is None or fut.done():
            fut = asyncio.ensure_future(factory())
            self._inflight[key] = fut

            def _release(done: asyncio.Future[Any], key: str = key) -> None:
                if self._inflight.get(key) is done:
                    del self._inflight[key]
                if not done.cancelled():
                    done.exception()  # mark retrieved so an unawaited failure is not logged

            fut.add_done_callback(_release)
        shared: asyncio.Future[_T] = fut
        return await asyncio.shield(shared)

    def _fresh_uia(self, window_query: str | None, force: bool) -> UiaTreeSnapshot | None:
        if force:
            return None
        now = time.monotonic()
        if not window_query:
            if self._cached_uia is not None and (now - self._cached_uia_ts) < self._uia_ttl_s:
                return self._cached_uia
            return None
        if (
            self._scoped
            and self._scoped[0] == window_query
            and now - self._scoped[1] < min(0.35, self._uia_ttl_s)
        ):
            return self._scoped[2]
        return None

    async def _get_uia(
        self, ipc: LocatorIpcProtocol, *, window_query: str | None = None, force: bool = False
    ) -> UiaTreeSnapshot | None:
        fresh = self._fresh_uia(window_query, force)
        if fresh is not None:
            return fresh
        return await self._shared(f"uia:{window_query or ''}", lambda: self._fetch_uia(ipc, window_query))

    async def _fetch_uia(self, ipc: LocatorIpcProtocol, window_query: str | None) -> UiaTreeSnapshot | None:
        gen = self._generation
        bound = window_query and window_query.startswith("hwnd:") and window_query[5:].isdigit()
        snap = await ipc.request_uia_snapshot(
            foreground_only=False,
            target_hwnd=int(window_query[5:]) if bound and window_query else None,
            window_query=None if bound else window_query,
            timeout_s=1.8,
        )
        if self._generation != gen:
            return None
        if window_query:
            self._scoped = (window_query, time.monotonic(), snap)
        else:
            self._cached_uia = snap
            self._cached_uia_ts = time.monotonic()
        return snap

    async def ocr_words(self, ipc: LocatorIpcProtocol, region: RectPx | None = None) -> list[OcrWordBox]:
        """On-screen OCR words; with `region`, only that desktop rectangle is read (much faster).
        Empty when OCR is unavailable."""
        if region is not None:
            words = await self.region_ocr(ipc, region)
            if words is not None:
                return words
        snap = await self._get_ocr(ipc)
        return list(snap.words) if snap is not None else []

    async def region_ocr(self, ipc: LocatorIpcProtocol, region: RectPx) -> list[OcrWordBox] | None:
        """OCR of one rectangle, or None when the daemon cannot do it (use the full read).

        A daemon that does not know the request never answers: after one timeout the full read
        is used for the rest of the session.
        """
        read = getattr(ipc, "request_ocr_region", None)
        if read is None or not self._region_ocr_ok:
            return None
        try:
            snap = await read(region, timeout_s=REGION_OCR_TIMEOUT_S)
        except TimeoutError:
            self._region_ocr_ok = False
            return None
        except (OSError, RuntimeError, ValueError):
            return None
        return list(snap.words)

    async def _get_ocr(self, ipc: LocatorIpcProtocol, *, force: bool = False) -> OcrSnapshotPayload | None:
        if not isinstance(ipc, OcrIpcProtocol):
            return None
        now = time.monotonic()
        if not force and self._cached_ocr is not None and (now - self._cached_ocr_ts) < self._ocr_ttl_s:
            return self._cached_ocr
        return await self._shared("ocr", lambda: self._fetch_ocr(ipc))

    async def _fetch_ocr(self, ipc: OcrIpcProtocol) -> OcrSnapshotPayload | None:
        gen = self._generation
        snap = await ipc.request_ocr_snapshot(timeout_s=2.0)
        if self._generation != gen:
            return None
        self._cached_ocr = snap
        self._cached_ocr_ts = time.monotonic()
        return snap

    async def _ranked_uia(
        self,
        ipc: LocatorIpcProtocol,
        needle: str,
        *,
        virtual_screen: RectPx,
        hint_xy: tuple[float, float] | None,
        window_query: str | None,
        raw: str = "",
    ) -> list[GroundingCandidate]:
        snap = await self._get_uia(ipc, window_query=window_query)
        if snap is None or not snap.nodes:
            return []
        # Resolve the requested role against observed labels rather than a site name.
        spoken = _spoken_label(raw).removeprefix("the ")
        role = re.fullmatch(r"(.+?) (button|icon|link|tab|field|box|bar|input|checkbox|menu item)", spoken)
        name = (role[1] if role else spoken).strip()
        if window_query and (role or name == "search"):
            roles = ROLE_KINDS[role[2]] if role else {"Edit", "ComboBox"}
            candidates = [
                n
                for n in snap.nodes
                if n.control_type in roles
                and n.is_enabled
                and n.automation_id.casefold() not in {"urlbar-input", "omnibox", "addresseditbox"}
            ]
            exact = [n for n in candidates if _spoken_label(n.name) == name]
            if exact:
                return score_uia_nodes(exact, name, virtual_screen=virtual_screen, hint_xy=hint_xy)
            if name == "search" or name.endswith(" search"):
                page = name.removesuffix("search").strip()
                docs = [d for d in snap.nodes if d.control_type == "Document" and page in d.name.casefold()]
                matches = [
                    n
                    for n in candidates
                    if re.search(r"\bsearch\b", n.name, re.I)
                    and not re.search(r"\b(address|url|location)\b", n.name, re.I)
                    and (
                        (not page and not docs)
                        or any(d.window_hwnd == n.window_hwnd and _contains(d.bounds, n.bounds) for d in docs)
                    )
                ]
                if len(matches) == 1:
                    return score_uia_nodes(
                        matches,
                        matches[0].name.casefold().strip(),
                        virtual_screen=virtual_screen,
                        hint_xy=hint_xy,
                    )
                if role or page:
                    return []
            if role:
                return score_uia_nodes(candidates, name, virtual_screen=virtual_screen, hint_xy=hint_xy)
        ranked = score_uia_nodes(snap.nodes, needle, virtual_screen=virtual_screen, hint_xy=hint_xy)
        title = row_title_query(needle)
        if title != needle and select_accepted(ranked) is None:
            rows = [n for n in snap.nodes if n.control_type in ROW_CONTROL_TYPES]
            by_title = score_uia_nodes(rows, title, virtual_screen=virtual_screen, hint_xy=hint_xy)
            if select_accepted(by_title) is not None:
                return by_title
        return ranked

    async def _ranked_ocr(
        self,
        ipc: LocatorIpcProtocol,
        needle: str,
        *,
        virtual_screen: RectPx,
        hint_xy: tuple[float, float] | None,
    ) -> list[GroundingCandidate]:
        snap: OcrSnapshotPayload | None = None
        with contextlib.suppress(OSError, RuntimeError, ValueError):
            snap = await self._get_ocr(ipc)
        if snap is None or not snap.words:
            return []
        return score_ocr_words(snap.words, needle, virtual_screen=virtual_screen, hint_xy=hint_xy)

    async def candidates(
        self,
        target: str | None,
        *,
        ipc: LocatorIpcProtocol,
        virtual_screen: RectPx,
        window_query: str | None = None,
        hint_x_norm: float | None = None,
        hint_y_norm: float | None = None,
        limit: int = MAX_CANDIDATES,
    ) -> list[GroundingCandidate]:
        """Return up to `limit` (<= 40) de-duplicated UIA+OCR matches, best first.

        Used for Set-of-Mark escalation when `resolve_fast` declines an ambiguous or weak match.
        UIA/OCR transport failures degrade to an empty contribution instead of raising.
        """
        needle = normalize_target_query((target or "").strip())
        if not needle:
            return []
        generation = self._generation
        hint_xy = _hint_tuple(hint_x_norm, hint_y_norm)
        uia_ranked: list[GroundingCandidate] = []
        with contextlib.suppress(OSError, RuntimeError, ValueError):
            uia_ranked = await self._ranked_uia(
                ipc,
                needle,
                virtual_screen=virtual_screen,
                hint_xy=hint_xy,
                window_query=window_query,
                raw=target or "",
            )
        # WinRT OCR spans all windows. Only targeted UIA has a verified window identity.
        ocr_ranked = (
            []
            if window_query
            else await self._ranked_ocr(ipc, needle, virtual_screen=virtual_screen, hint_xy=hint_xy)
        )
        if generation != self._generation:
            return []
        cap = max(0, min(MAX_CANDIDATES, limit))
        return _dedupe(_merge_ranked(uia_ranked, ocr_ranked))[:cap]

    async def resolve_fast(
        self,
        target: str | None,
        *,
        hint_x_norm: float | None,
        hint_y_norm: float | None,
        ipc: LocatorIpcProtocol,
        virtual_screen: RectPx,
        latest_frame: FramePacket | None,
        window_query: str | None = None,
    ) -> ResolvedTarget | None:
        """Accept a strong, unambiguous local UIA/OCR match or return `None`.

        Hints and `latest_frame` are accepted for interface compatibility. Only observed
        UIA/OCR evidence counts toward the acceptance threshold and margin.
        """
        del latest_frame, hint_x_norm, hint_y_norm
        t0 = time.monotonic()
        raw_target = (target or "").strip()
        needle = normalize_target_query(raw_target)
        if not needle:
            return None
        generation = self._generation

        # Tier 0A: Local Windows UIA + Desktop icons + Taskbar (< 8 ms).
        uia_ranked = await self._ranked_uia(
            ipc,
            needle,
            virtual_screen=virtual_screen,
            hint_xy=None,
            window_query=window_query,
            raw=raw_target,
        )
        accepted = select_accepted(uia_ranked)
        if accepted is not None:
            return _to_resolved(accepted, raw_target, virtual_screen, t0)
        if window_query or generation != self._generation:
            return None

        # Tier 0B: Native Rust WinRT Hardware OCR (< 25 ms), judged jointly with UIA matches.
        ocr_ranked = await self._ranked_ocr(ipc, needle, virtual_screen=virtual_screen, hint_xy=None)
        if not ocr_ranked or generation != self._generation:
            return None
        accepted = select_accepted(_merge_ranked(uia_ranked, ocr_ranked))
        if accepted is not None:
            return _to_resolved(accepted, raw_target, virtual_screen, t0)
        return None

    def _front_bounds(self, window_query: str) -> RectPx | None:
        lookup = self.front_window_bounds
        if lookup is None or not window_query.startswith("hwnd:") or not window_query[5:].isdigit():
            return None
        return lookup(int(window_query[5:]))

    async def region_elements(
        self,
        *,
        ipc: LocatorIpcProtocol,
        virtual_screen: RectPx,
        region: Region,
        window_query: str | None = None,
    ) -> RegionElements:
        """UIA nodes and OCR text inside `region`, fetched concurrently.

        The OCR daemon has no region parameter, so a full-screen snapshot is filtered here. Both
        fetches are shared and keep running if the caller's budget expires.
        """

        async def _uia() -> list[UiaNode]:
            with contextlib.suppress(OSError, RuntimeError, ValueError):
                snap = await self._get_uia(ipc, window_query=window_query)
                if snap is not None:
                    return [n for n in snap.nodes if region_contains_bounds(n.bounds, virtual_screen, region)]
            return []

        async def _ocr() -> list[OcrWordBox]:
            # Read only the searched area: tens of milliseconds, where the whole desktop takes
            # longer than the local lane's budget (custom-drawn apps then had no local match).
            x0, y0 = virtual_screen.norm_to_px(region[0], region[1])
            x1, y1 = virtual_screen.norm_to_px(region[2], region[3])
            area = RectPx(x=x0, y=y0, width=max(1, x1 - x0), height=max(1, y1 - y0))
            if window_query:
                # Text on screen belongs to a window only where nothing covers it: read it for
                # the window in front, inside its own bounds (apps that draw their own controls,
                # like Blender or DaVinci Resolve, list no controls, so this is their only match).
                frame = self._front_bounds(window_query)
                if frame is None:
                    return []
                inside = _intersect(area, frame)
                if inside is None:
                    return []
                words = await self.region_ocr(ipc, inside)
                return [
                    w
                    for w in words or ()
                    if region_contains_bounds(w.bounds, virtual_screen, region) and _inside(w.bounds, frame)
                ]
            words = await self.region_ocr(ipc, area)
            if words is not None:
                return [w for w in words if region_contains_bounds(w.bounds, virtual_screen, region)]
            with contextlib.suppress(OSError, RuntimeError, ValueError):
                snap = await self._get_ocr(ipc)
                if snap is not None:
                    return [w for w in snap.words if region_contains_bounds(w.bounds, virtual_screen, region)]
            return []

        nodes, words = await asyncio.gather(_uia(), _ocr())
        return RegionElements(nodes=tuple(nodes), texts=tuple(group_ocr_lines(words)))


def _intersect(a: RectPx, b: RectPx) -> RectPx | None:
    x0, y0 = max(a.x, b.x), max(a.y, b.y)
    x1, y1 = min(a.x + a.width, b.x + b.width), min(a.y + a.height, b.y + b.height)
    if x1 - x0 < 8 or y1 - y0 < 8:
        return None
    return RectPx(x=x0, y=y0, width=x1 - x0, height=y1 - y0)


def _inside(inner: RectPx, outer: RectPx) -> bool:
    cx, cy = inner.x + inner.width / 2, inner.y + inner.height / 2
    return outer.x <= cx <= outer.x + outer.width and outer.y <= cy <= outer.y + outer.height


def _hint_tuple(hx: float | None, hy: float | None) -> tuple[float, float] | None:
    if hx is None or hy is None or not math.isfinite(hx) or not math.isfinite(hy):
        return None
    return (hx, hy)


def _to_resolved(
    cand: GroundingCandidate, raw_target: str, virtual_screen: RectPx, t0: float
) -> ResolvedTarget:
    nx, ny = cand.center_norm(virtual_screen)
    elapsed = round((time.monotonic() - t0) * 1000.0, 2)
    if cand.source == "uia":
        rad = max(42, min(140, max(cand.bounds.width, cand.bounds.height) // 2 + 16))
        return ResolvedTarget(
            found=True,
            x_norm=round(nx, 2),
            y_norm=round(ny, 2),
            radius_px=rad,
            matched_label=cand.label,
            source="local_uia",
            elapsed_ms=elapsed,
            confidence=0.97,
            window_hwnd=cand.window_hwnd,
            bounds=cand.bounds,
            control_type=cand.control_type,
            automation_id=cand.automation_id,
        )
    is_icon_query = _DESKTOP_ICON_QUERY.search(raw_target) is not None
    nx, adj_y = ocr_click_norm(cand.bounds, raw_target, virtual_screen)
    rad = 56 if is_icon_query else max(42, min(120, cand.bounds.width // 2 + 22))
    return ResolvedTarget(
        found=True,
        x_norm=round(nx, 2),
        y_norm=round(adj_y, 2),
        radius_px=rad,
        matched_label=cand.label,
        source="local_winrt_ocr",
        elapsed_ms=elapsed,
        confidence=0.93,
    )


def ocr_click_norm(bounds: RectPx, raw_target: str, virtual_screen: RectPx) -> tuple[float, float]:
    """Click point for an OCR text box. Desktop icon labels sit ~18 px below their artwork."""
    nx, ny = bounds_center_norm(bounds, virtual_screen)
    if _DESKTOP_ICON_QUERY.search(raw_target) is not None and bounds.height < 34:
        vh = max(1, virtual_screen.height - 1)
        ny = max(0.0, ny - (18.0 / vh * 1000.0))
    return nx, ny


# --------------------------------------------------------------------------------------------
# Box-hint scoped matching (Phase 8)
# --------------------------------------------------------------------------------------------

Region = tuple[float, float, float, float]
"""Normalized virtual-desktop rectangle `(x0, y0, x1, y1)` in `[0..1000]`."""


@dataclass(frozen=True, slots=True)
class RegionElements:
    """UIA nodes and OCR text (words plus phrases) whose centre lies inside a normalized region."""

    nodes: tuple[UiaNode, ...]
    texts: tuple[OcrWordBox, ...]


def _tokens(text: str) -> list[str]:
    return re.findall(r"\w+", text.casefold())


def _target_tokens(target: str) -> tuple[list[str], frozenset[str]]:
    """Content tokens of a spoken target plus the UIA control types its role word names."""
    spoken = _spoken_label(target).removeprefix("the ")
    role = re.fullmatch(r"(.+?) (button|icon|link|tab|field|box|bar|input|checkbox|menu item)", spoken)
    kinds = ROLE_KINDS[role[2]] if role else frozenset[str]()
    toks = [t for t in _tokens(role[1] if role else spoken) if t not in _TARGET_NOISE_WORDS]
    return (toks or _tokens(spoken)), kinds


def _tokens_match(a: str, b: str) -> bool:
    if a == b:
        return True
    if len(a) < 4 or len(b) < 4:
        return False
    short, long_ = (a, b) if len(a) <= len(b) else (b, a)
    if long_.startswith(short):
        return True
    return difflib.SequenceMatcher(None, a, b).ratio() >= _FUZZY_TOKEN_RATIO


def fuzzy_text_score(candidate_raw: str, target: str) -> float:
    """Token-level similarity in `[0..100]` between an element's text and a spoken target.

    Handles what exact/substring scoring cannot: filler words dropped from the query, extra
    metadata on the element ("<title> by <channel> 744 views"), truncated labels ("prathame...")
    and OCR typos. A short label fully contained in a longer description ("Close" for "close mini
    player") is accepted at a reduced score.
    """
    want, _ = _target_tokens(target)
    have = _tokens(candidate_raw)
    if not want or not have:
        return 0.0
    needle = normalize_target_query(target)
    exact = text_match_score(candidate_raw, needle) if needle else 0.0
    covered = sum(1 for w in want if any(_tokens_match(w, h) for h in have))
    extent = len([h for h in have if h not in _TARGET_NOISE_WORDS]) or len(have)
    forward = 100.0 * (covered / len(want)) * (0.75 + 0.25 * min(1.0, len(want) / extent))
    reverse = 0.0
    if len(have) <= len(want):
        used = sum(1 for h in have if any(_tokens_match(w, h) for w in want))
        if used == len(have):
            reverse = 100.0 * (0.5 + 0.35 * min(1.0, len(have) / len(want)))
    return min(100.0, max(exact, forward, reverse))


def group_ocr_lines(words: Iterable[OcrWordBox]) -> list[OcrWordBox]:
    """Merge OCR words into same-line phrases and return words plus phrases.

    Words closer than `0.6x` the text height belong to one phrase, so two neighbouring labels
    such as bookmarks stay separate while "Search or start a new chat" becomes one box.
    """
    ws = [w for w in words if w.text.strip() and w.bounds.width > 0 and w.bounds.height > 0]
    ws.sort(key=lambda w: (w.bounds.y + w.bounds.height / 2.0, w.bounds.x))
    rows: list[list[OcrWordBox]] = []
    row_cy: list[float] = []
    for w in ws:
        cy = w.bounds.y + w.bounds.height / 2.0
        if rows and abs(cy - row_cy[-1]) <= 0.5 * max(w.bounds.height, rows[-1][0].bounds.height):
            rows[-1].append(w)
        else:
            rows.append([w])
            row_cy.append(cy)
    out: list[OcrWordBox] = list(ws)
    for row in rows:
        row.sort(key=lambda w: w.bounds.x)
        phrase: list[OcrWordBox] = [row[0]]
        for w in row[1:]:
            prev = phrase[-1]
            gap = w.bounds.x - (prev.bounds.x + prev.bounds.width)
            if gap <= _OCR_PHRASE_GAP_RATIO * max(w.bounds.height, prev.bounds.height):
                phrase.append(w)
            else:
                _flush_phrase(phrase, out)
                phrase = [w]
        _flush_phrase(phrase, out)
    return out


def _flush_phrase(phrase: list[OcrWordBox], out: list[OcrWordBox]) -> None:
    if len(phrase) < 2:
        return
    x0 = min(w.bounds.x for w in phrase)
    y0 = min(w.bounds.y for w in phrase)
    x1 = max(w.bounds.x + w.bounds.width for w in phrase)
    y1 = max(w.bounds.y + w.bounds.height for w in phrase)
    out.append(
        OcrWordBox(
            text=" ".join(w.text for w in phrase), bounds=RectPx(x=x0, y=y0, width=x1 - x0, height=y1 - y0)
        )
    )


def region_contains_bounds(bounds: RectPx, virtual_screen: RectPx, region: Region) -> bool:
    """True when the element's centre lies in `region`, or it covers the region's centre."""
    x0, y0, x1, y1 = region
    cx, cy = bounds_center_norm(bounds, virtual_screen)
    if x0 <= cx <= x1 and y0 <= cy <= y1:
        return True
    px, py = virtual_screen.norm_to_px((x0 + x1) / 2.0, (y0 + y1) / 2.0)
    return bounds.x <= px < bounds.x + bounds.width and bounds.y <= py < bounds.y + bounds.height


def _spatial_bonus(bounds: RectPx, virtual_screen: RectPx, hint_center: tuple[float, float]) -> float:
    hx, hy = virtual_screen.norm_to_px(*hint_center)
    if bounds.x <= hx < bounds.x + bounds.width and bounds.y <= hy < bounds.y + bounds.height:
        return HINT_SPATIAL_MAX_BONUS
    cx, cy = bounds_center_norm(bounds, virtual_screen)
    dist = math.hypot(cx - hint_center[0], cy - hint_center[1])
    return max(0.0, HINT_SPATIAL_MAX_BONUS - dist * HINT_SPATIAL_DECAY_PER_NORM)


def score_region_elements(
    elements: RegionElements,
    target: str,
    *,
    virtual_screen: RectPx,
    hint_center: tuple[float, float],
) -> list[GroundingCandidate]:
    """Rank in-hint UIA nodes and OCR text by fuzzy text match plus control/position preferences.

    Elements whose text does not match (`< HINT_MIN_TEXT_SCORE`) are dropped, so proximity to the
    hint can never carry an element on its own.
    """
    _, kinds = _target_tokens(target)
    out: list[GroundingCandidate] = []
    for node in elements.nodes:
        if not node.is_enabled or not center_on_screen(node.bounds, virtual_screen):
            continue
        if is_large_container(node.control_type, node.bounds, virtual_screen):
            continue
        text = max(
            fuzzy_text_score(node.name, target),
            _AUTOMATION_ID_WEIGHT * fuzzy_text_score(node.automation_id, target),
        )
        if text < HINT_MIN_TEXT_SCORE:
            continue
        score = text + _spatial_bonus(node.bounds, virtual_screen, hint_center)
        if node.control_type in INTERACTIVE_CONTROL_TYPES:
            score += INTERACTIVE_BONUS
        if node.control_type in kinds:
            score += HINT_ROLE_BONUS
        out.append(
            GroundingCandidate(
                label=node.name or node.automation_id,
                control_type=node.control_type,
                bounds=node.bounds,
                source="uia",
                score=round(score, 3),
                window_hwnd=node.window_hwnd,
                automation_id=node.automation_id,
            )
        )
    for word in elements.texts:
        if not center_on_screen(word.bounds, virtual_screen):
            continue
        text = fuzzy_text_score(word.text, target)
        if text < HINT_MIN_TEXT_SCORE:
            continue
        out.append(
            GroundingCandidate(
                label=word.text,
                control_type="Text",
                bounds=word.bounds,
                source="ocr",
                score=round(text + _spatial_bonus(word.bounds, virtual_screen, hint_center), 3),
            )
        )
    out.sort(key=lambda c: c.score, reverse=True)
    return out


def select_accepted_in_hint(
    ranked: list[GroundingCandidate],
    *,
    hint_center: tuple[float, float],
    virtual_screen: RectPx,
) -> GroundingCandidate | None:
    """Accept the best in-hint match when it is strong (>= 70) and clearly ahead (margin >= 12).

    Candidates describing the same element (a UIA item and the OCR text inside it) form one
    cluster; within it an interactive control wins, then the one containing the hint centre, then
    the smallest. The margin is taken against the best candidate outside the cluster.
    """
    if not ranked or ranked[0].score < HINT_ACCEPT_MIN_SCORE:
        return None
    best = ranked[0]
    cluster = [c for c in ranked if same_element_bounds(best.bounds, c.bounds)]
    for other in ranked:
        if other in cluster:
            continue
        if best.score - other.score < HINT_ACCEPT_MIN_MARGIN:
            return None
        break
    hx, hy = virtual_screen.norm_to_px(*hint_center)

    def _rank(c: GroundingCandidate) -> tuple[int, int, int]:
        inside = (
            c.bounds.x <= hx < c.bounds.x + c.bounds.width and c.bounds.y <= hy < c.bounds.y + c.bounds.height
        )
        return (
            0 if c.control_type in INTERACTIVE_CONTROL_TYPES else 1,
            0 if inside else 1,
            c.bounds.width * c.bounds.height,
        )

    near_best = [c for c in cluster if best.score - c.score <= _HINT_CLUSTER_SLACK]
    return min(near_best, key=_rank)
