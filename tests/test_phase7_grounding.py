"""Phase 7 grounding tests (spec section 5): strict local acceptance, SoM, native pointing + refine.

All model calls go to an in-process fake genai client; no network, no daemon, no desktop input.
"""

from __future__ import annotations

import asyncio
import io
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from skyfall_brain.os_control.fast_locator import (
    ACCEPT_MIN_SCORE,
    LENGTH_PENALTY_FLOOR,
    FastVisualLocator,
    GroundingCandidate,
    bounds_center_norm,
    is_large_container,
    text_match_score,
)
from skyfall_brain.proto import (
    OcrSnapshotPayload,
    OcrWordBox,
    RectPx,
    UiaNode,
    UiaTreeSnapshot,
)
from skyfall_brain.providers.model_router import CognitiveRouter
from skyfall_brain.providers.visual_grounder import (
    ImageWindow,
    VisualGrounder,
    parse_point_json,
    parse_som_json,
    refine_window,
    region_window,
)

_VSCREEN = RectPx(x=0, y=0, width=1920, height=1080)


def _node(
    node_id: int,
    name: str,
    control_type: str,
    x: int,
    y: int,
    w: int,
    h: int,
    *,
    automation_id: str = "",
    hwnd: int = 0,
) -> UiaNode:
    return UiaNode(
        id=node_id,
        name=name,
        automation_id=automation_id,
        control_type=control_type,
        bounds=RectPx(x=x, y=y, width=w, height=h),
        is_enabled=True,
        window_hwnd=hwnd,
    )


class _FakeIpc:
    def __init__(self, nodes: list[UiaNode], words: list[OcrWordBox] | None = None) -> None:
        self._nodes = nodes
        self._words = words or []

    async def request_uia_snapshot(
        self,
        *,
        foreground_only: bool = True,
        target_hwnd: int | None = None,
        window_query: str | None = None,
        timeout_s: float = 3.0,
    ) -> UiaTreeSnapshot:
        return UiaTreeSnapshot(timestamp_ms=1, window_title="fake", process_id=1, nodes=list(self._nodes))

    async def request_ocr_snapshot(self, timeout_s: float = 3.0) -> OcrSnapshotPayload:
        return OcrSnapshotPayload(timestamp_ms=1, elapsed_ms=1, words=list(self._words))


def _jpeg(width: int, height: int) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), color=(30, 34, 48)).save(buf, format="JPEG")
    return buf.getvalue()


@dataclass
class _Call:
    model: str
    prompt: str
    image_size: tuple[int, int]
    thinking_budget: int | None
    temperature: float | None


Responder = Callable[[_Call], str]


@dataclass
class _FakeGenai:
    responder: Responder
    calls: list[_Call] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.aio = _FakeAio(self)


class _FakeAio:
    def __init__(self, owner: _FakeGenai) -> None:
        self.models = _FakeModels(owner)


class _FakeModels:
    def __init__(self, owner: _FakeGenai) -> None:
        self._owner = owner

    async def generate_content(self, *, model: str, contents: Any, config: Any) -> Any:
        parts = contents.parts
        image_bytes = parts[0].inline_data.data
        with Image.open(io.BytesIO(image_bytes)) as img:
            size = img.size
        call = _Call(
            model=model,
            prompt=str(parts[1].text),
            image_size=size,
            thinking_budget=config.thinking_config.thinking_budget,
            temperature=config.temperature,
        )
        self._owner.calls.append(call)

        class _Resp:
            text = self._owner.responder(call)

        return _Resp()


def _grounder(fake: _FakeGenai) -> VisualGrounder:
    return VisualGrounder(
        client=fake,  # type: ignore[arg-type]
        gemini_model="flash-primary",
        fallback_models=(),
        hedge_delay_s=0.05,
    )


# --------------------------------------------------------------------------- local locator


@pytest.mark.asyncio
async def test_youtube_ignores_fullscreen_browser_pane_and_picks_listitem() -> None:
    nodes = [
        _node(1, "YouTube - Zen Browser", "Pane", 0, 0, 1920, 1080, hwnd=7),
        _node(2, "YouTube", "Document", 0, 80, 1920, 1000, hwnd=7),
        _node(3, "YouTube", "ListItem", 80, 280, 100, 100, hwnd=9),
    ]
    locator = FastVisualLocator()
    res = await locator.resolve_fast(
        "YouTube",
        # A hint sitting on the browser pane centre must not pull the match onto the container.
        hint_x_norm=500.0,
        hint_y_norm=500.0,
        ipc=_FakeIpc(nodes),
        virtual_screen=_VSCREEN,
        latest_frame=None,
    )
    assert res is not None and res.found
    assert res.source == "local_uia"
    assert res.window_hwnd == 9
    ex, ey = bounds_center_norm(nodes[2].bounds, _VSCREEN)
    assert res.x_norm == round(ex, 2)
    assert res.y_norm == round(ey, 2)

    cands = await locator.candidates("YouTube", ipc=_FakeIpc(nodes), virtual_screen=_VSCREEN)
    assert [c.control_type for c in cands] == ["ListItem"]


@pytest.mark.asyncio
async def test_ambiguous_near_tie_returns_none_and_candidates_lists_both() -> None:
    nodes = [
        _node(1, "YouTube", "ListItem", 80, 280, 100, 100),
        _node(2, "YouTube", "Button", 900, 1040, 48, 40),
    ]
    ipc = _FakeIpc(nodes)
    locator = FastVisualLocator()
    res = await locator.resolve_fast(
        "YouTube",
        hint_x_norm=None,
        hint_y_norm=None,
        ipc=ipc,
        virtual_screen=_VSCREEN,
        latest_frame=None,
    )
    assert res is None

    cands = await locator.candidates("YouTube", ipc=ipc, virtual_screen=_VSCREEN)
    assert len(cands) == 2
    assert {c.control_type for c in cands} == {"ListItem", "Button"}
    assert all(isinstance(c, GroundingCandidate) and c.source == "uia" for c in cands)
    assert all(c.score >= ACCEPT_MIN_SCORE for c in cands)
    assert cands[0].score >= cands[1].score


@pytest.mark.asyncio
async def test_compose_button_exact_leaf_wins_over_containers_and_partials() -> None:
    nodes = [
        _node(1, "Inbox - Compose - Gmail - Zen Browser", "Window", 0, 0, 1920, 1080),
        _node(2, "Compose", "Group", 0, 60, 1500, 1000),
        _node(3, "Compose", "Button", 20, 160, 140, 56, hwnd=44),
        # Text label nested inside the button is the same element, not a competing match.
        _node(4, "Compose", "Text", 60, 175, 70, 24),
        _node(5, "Compose a new message to all contacts", "Hyperlink", 600, 400, 300, 20),
    ]
    locator = FastVisualLocator()
    res = await locator.resolve_fast(
        "Compose button",
        hint_x_norm=None,
        hint_y_norm=None,
        ipc=_FakeIpc(nodes),
        virtual_screen=_VSCREEN,
        latest_frame=None,
    )
    assert res is not None and res.found
    assert res.window_hwnd == 44
    assert res.matched_label == "Compose"
    ex, ey = bounds_center_norm(nodes[2].bounds, _VSCREEN)
    assert (res.x_norm, res.y_norm) == (round(ex, 2), round(ey, 2))


@pytest.mark.asyncio
async def test_weak_partial_match_is_not_accepted_but_offered_as_candidate() -> None:
    nodes = [_node(1, "Compose a new message to all contacts", "Hyperlink", 600, 400, 300, 20)]
    ipc = _FakeIpc(nodes)
    locator = FastVisualLocator()
    res = await locator.resolve_fast(
        "compose", hint_x_norm=None, hint_y_norm=None, ipc=ipc, virtual_screen=_VSCREEN, latest_frame=None
    )
    assert res is None
    cands = await locator.candidates("compose", ipc=ipc, virtual_screen=_VSCREEN)
    assert len(cands) == 1 and cands[0].score < ACCEPT_MIN_SCORE


@pytest.mark.asyncio
async def test_hint_only_query_returns_none() -> None:
    nodes = [_node(1, "YouTube", "ListItem", 80, 280, 100, 100)]
    ocr = [OcrWordBox(text="YouTube", bounds=RectPx(x=90, y=390, width=70, height=18))]
    ipc = _FakeIpc(nodes, ocr)
    locator = FastVisualLocator()
    for target in (None, "", "   "):
        res = await locator.resolve_fast(
            target,
            hint_x_norm=67.0,
            hint_y_norm=305.0,
            ipc=ipc,
            virtual_screen=_VSCREEN,
            latest_frame=None,
        )
        assert res is None
        assert await locator.candidates(target, ipc=ipc, virtual_screen=_VSCREEN) == []
    # A target with no textual match is also never resolved from the hint alone.
    res2 = await locator.resolve_fast(
        "Spotify", hint_x_norm=67.0, hint_y_norm=305.0, ipc=ipc, virtual_screen=_VSCREEN, latest_frame=None
    )
    assert res2 is None


@pytest.mark.asyncio
async def test_candidates_merges_ocr_dedupes_and_caps_limit() -> None:
    nodes = [
        _node(i + 1, "Save", "Button", 10 + (i % 20) * 60, 10 + (i // 20) * 50, 50, 30) for i in range(45)
    ]
    # OCR word exactly over the first button duplicates it and must be de-duplicated.
    ocr = [OcrWordBox(text="Save", bounds=RectPx(x=10, y=10, width=50, height=30))]
    locator = FastVisualLocator()
    cands = await locator.candidates("Save", ipc=_FakeIpc(nodes, ocr), virtual_screen=_VSCREEN)
    assert len(cands) == 40
    assert all(c.source == "uia" for c in cands)
    few = await locator.candidates("Save", ipc=_FakeIpc(nodes, ocr), virtual_screen=_VSCREEN, limit=3)
    assert len(few) == 3
    assert await locator.candidates("Save", ipc=_FakeIpc(nodes), virtual_screen=_VSCREEN, limit=0) == []


@pytest.mark.asyncio
async def test_offscreen_controls_never_become_edge_clicks() -> None:
    screen = RectPx(x=-1080, y=-720, width=3000, height=1800)
    ipc = _FakeIpc(
        [_node(1, "Send", "Button", -1150, -700, 100, 22)],
        [OcrWordBox(text="Send", bounds=RectPx(x=0, y=-750, width=50, height=22))],
    )
    locator = FastVisualLocator()
    assert await locator.candidates("Send", ipc=ipc, virtual_screen=screen) == []
    single_pixel = RectPx(x=-1080, y=-720, width=1, height=1)
    assert screen.norm_to_px(*bounds_center_norm(single_pixel, screen)) == (-1080, -720)
    outside = GroundingCandidate("Send", "Button", ipc._nodes[0].bounds, "uia", 112)
    assert not parse_som_json(
        '{"element_id": 1}', backend="fake", candidates=[outside], virtual_screen=screen
    ).found


@pytest.mark.asyncio
async def test_hint_cannot_promote_weak_text_above_threshold() -> None:
    # 82 * 4 / 5 + 12 = 77.6. A hint at the exact centre used to add six points.
    node = _node(1, "Saved", "Button", 10, 10, 40, 30)
    x, y = bounds_center_norm(node.bounds, _VSCREEN)
    assert (
        await FastVisualLocator().resolve_fast(
            "Save",
            hint_x_norm=x,
            hint_y_norm=y,
            ipc=_FakeIpc([node]),
            virtual_screen=_VSCREEN,
            latest_frame=None,
        )
        is None
    )


@pytest.mark.asyncio
async def test_targeted_lookup_cannot_accept_unscoped_ocr_or_shift_app_names() -> None:
    box = RectPx(x=30, y=300, width=88, height=20)
    ipc = _FakeIpc([], [OcrWordBox(text="WhatsApp", bounds=box)])
    locator = FastVisualLocator()
    assert (
        await locator.candidates("WhatsApp", ipc=ipc, virtual_screen=_VSCREEN, window_query="Other app") == []
    )
    assert (
        await locator.resolve_fast(
            "WhatsApp",
            hint_x_norm=None,
            hint_y_norm=None,
            ipc=ipc,
            virtual_screen=_VSCREEN,
            latest_frame=None,
            window_query="Other app",
        )
        is None
    )
    hit = await locator.resolve_fast(
        "WhatsApp",
        hint_x_norm=None,
        hint_y_norm=None,
        ipc=ipc,
        virtual_screen=_VSCREEN,
        latest_frame=None,
    )
    assert hit and _VSCREEN.norm_to_px(hit.x_norm, hit.y_norm) == (74, 310)


@pytest.mark.asyncio
async def test_invalidation_during_ocr_cannot_return_old_uia_candidates() -> None:
    locator = FastVisualLocator()

    class ChangingIpc(_FakeIpc):
        async def request_ocr_snapshot(self, timeout_s: float = 3.0) -> OcrSnapshotPayload:
            locator.invalidate()
            return await super().request_ocr_snapshot(timeout_s)

    ipc = ChangingIpc(
        [_node(1, "Save", "Button", 50, 50, 50, 25)],
        [OcrWordBox(text="Save", bounds=RectPx(x=100, y=200, width=60, height=20))],
    )
    assert await locator.candidates("Save", ipc=ipc, virtual_screen=_VSCREEN) == []


def test_container_rejection_rules_and_length_penalty() -> None:
    big = RectPx(x=0, y=0, width=1000, height=500)
    assert is_large_container("Pane", big, _VSCREEN)
    assert is_large_container("Document", RectPx(x=0, y=0, width=901, height=401), _VSCREEN)
    assert not is_large_container("Group", RectPx(x=0, y=0, width=300, height=60), _VSCREEN)
    # Interactive types are never treated as containers regardless of size.
    assert not is_large_container("ListItem", big, _VSCREEN)

    assert text_match_score("YouTube", "youtube") == 100.0
    assert text_match_score("YouTube - Zen Browser", "youtube") == pytest.approx(82.0 * LENGTH_PENALTY_FLOOR)
    assert text_match_score("Composer", "compose") == pytest.approx(82.0 * 7 / 8)


# --------------------------------------------------------------------------- Set-of-Mark


@pytest.mark.asyncio
async def test_som_element_id_maps_to_exact_center_of_chosen_box() -> None:
    # Two monitors: secondary display to the left of the primary (negative virtual-screen origin).
    vscreen = RectPx(x=-1920, y=0, width=3840, height=1080)
    cands = [
        GroundingCandidate("YouTube", "ListItem", RectPx(x=-1800, y=200, width=96, height=96), "uia", 112.0),
        GroundingCandidate("YouTube", "Button", RectPx(x=640, y=1032, width=48, height=40), "uia", 112.0),
        GroundingCandidate("YouTube", "Text", RectPx(x=100, y=500, width=70, height=18), "ocr", 100.0),
    ]
    fake = _FakeGenai(lambda _c: json.dumps({"element_id": 2, "confidence": 0.91}))
    res = await _grounder(fake).locate_with_som(_jpeg(3840, 1080), "YouTube", cands, virtual_screen=vscreen)

    assert res.found is True
    ex, ey = bounds_center_norm(cands[1].bounds, vscreen)
    assert res.x_norm == ex
    assert res.y_norm == ey
    assert res.confidence == pytest.approx(0.91)
    assert len(fake.calls) == 1
    call = fake.calls[0]
    assert call.image_size[0] <= 1280
    assert '[#1] ListItem "YouTube"' in call.prompt
    assert '[#2] Button "YouTube"' in call.prompt
    assert '[#3] Text "YouTube"' in call.prompt
    assert "element_id" in call.prompt
    assert call.thinking_budget == 0
    assert call.temperature == 0.0


@pytest.mark.asyncio
async def test_som_null_out_of_range_and_empty_candidates_are_not_found() -> None:
    cands = [GroundingCandidate("Save", "Button", RectPx(x=10, y=10, width=50, height=30), "uia", 112.0)]

    null_fake = _FakeGenai(lambda _c: '{"element_id": null, "confidence": 0.2}')
    res_null = await _grounder(null_fake).locate_with_som(
        _jpeg(1920, 1080), "Save", cands, virtual_screen=_VSCREEN
    )
    assert res_null.found is False and res_null.x_norm is None

    oor_fake = _FakeGenai(lambda _c: '{"element_id": 7, "confidence": 0.9}')
    res_oor = await _grounder(oor_fake).locate_with_som(
        _jpeg(1920, 1080), "Save", cands, virtual_screen=_VSCREEN
    )
    assert res_oor.found is False

    empty_fake = _FakeGenai(lambda _c: '{"element_id": 1}')
    res_empty = await _grounder(empty_fake).locate_with_som(
        _jpeg(1920, 1080), "Save", [], virtual_screen=_VSCREEN
    )
    assert res_empty.found is False
    assert empty_fake.calls == []


# --------------------------------------------------------------------------- native pointing


@pytest.mark.asyncio
async def test_locate_parses_point_as_y_then_x_without_grid() -> None:
    # 320x200 is smaller than the 240 px ROI on its short side, so no refine pass runs.
    fake = _FakeGenai(lambda _c: '{"point": [250, 750], "label": "Send", "confidence": 0.88}')
    res = await _grounder(fake).locate(_jpeg(320, 200), "Send button")
    assert res.found is True
    assert res.x_norm == 750.0
    assert res.y_norm == 250.0
    assert res.confidence == pytest.approx(0.88)
    assert len(fake.calls) == 1
    assert "[y, x]" in fake.calls[0].prompt
    assert "grid" not in fake.calls[0].prompt.lower()


@pytest.mark.asyncio
async def test_locate_refines_in_zoomed_roi_and_maps_back_to_global() -> None:
    def _respond(call: _Call) -> str:
        if "zoomed-in crop" in call.prompt:
            return '{"point": [250, 750], "confidence": 0.97}'
        return '{"point": [400, 600], "confidence": 0.7}'

    fake = _FakeGenai(_respond)
    res = await _grounder(fake).locate(_jpeg(2000, 1000), "tiny gear icon")

    # ROI side = max(240, 1000 / 2.5) = 400 px centred on (1200, 400) -> crop box (1000, 200)-(1400, 600).
    # A 400 px crop spans 399 pixel intervals, and the last desktop pixel is (1999, 999).
    assert res.found is True
    assert res.x_norm == round(1299.25 / 1999 * 1000, 2)
    assert res.y_norm == round(299.75 / 999 * 1000, 2)
    assert res.confidence == pytest.approx(0.97)
    assert len(fake.calls) == 2
    coarse_call, refine_call = fake.calls
    assert coarse_call.image_size == (1280, 640)
    assert refine_call.image_size[0] == refine_call.image_size[1]
    assert refine_call.image_size[0] >= 240

    roi = refine_window(region_window(2000, 1000, None), 600.0, 400.0)
    assert roi is not None
    assert roi.box() == (1000, 200, 1400, 600)


@pytest.mark.asyncio
async def test_locate_with_region_keeps_coarse_point_when_refine_fails() -> None:
    def _respond(call: _Call) -> str:
        if "zoomed-in crop" in call.prompt:
            return "not json at all"
        return '{"point": [500, 500]}'

    fake = _FakeGenai(_respond)
    # Region = right half of a 2000x1000 frame, pixels 1000 through 1999 inclusive.
    res = await _grounder(fake).locate(_jpeg(2000, 1000), "panel", region=(500.0, 0.0, 500.0, 1000.0))
    assert res.found is True
    assert res.x_norm == round(1499.5 / 1999 * 1000, 2)
    assert res.y_norm == pytest.approx(500.0)
    assert len(fake.calls) == 2


@pytest.mark.asyncio
async def test_locate_invalid_json_or_null_point_is_not_found() -> None:
    bad = _FakeGenai(lambda _c: "I think it is near the top left")
    res_bad = await _grounder(bad).locate(_jpeg(320, 200), "Send")
    assert res_bad.found is False
    assert res_bad.x_norm is None

    null_pt = _FakeGenai(lambda _c: '{"point": null, "confidence": 0.0}')
    res_null = await _grounder(null_pt).locate(_jpeg(320, 200), "Send")
    assert res_null.found is False

    malformed = _FakeGenai(lambda _c: '{"point": [12]}')
    res_mal = await _grounder(malformed).locate(_jpeg(320, 200), "Send")
    assert res_mal.found is False


@pytest.mark.asyncio
async def test_locate_without_client_reports_exhausted() -> None:
    res = await VisualGrounder(client=None).locate(_jpeg(320, 200), "Send")
    assert res.found is False
    assert res.backend == "fallback_exhausted"


def test_crop_extremes_remain_inside_crop_on_left_and_upper_displays() -> None:
    screen = RectPx(x=-1920, y=-1080, width=3840, height=2160)
    crop = ImageWindow(10, 20, 400, 400, screen.width, screen.height)
    assert screen.norm_to_px(*crop.to_global(0, 0)) == (-1910, -1060)
    assert screen.norm_to_px(*crop.to_global(1000, 1000)) == (-1511, -661)


@pytest.mark.parametrize(
    "reply",
    [
        '{"point":[-1,100]}',
        '{"point":[70,1001]}',
        '{"point":[NaN,200]}',
        '{"found":"false","x_norm":50,"y_norm":50}',
        '{"found":true,"x_norm":1001,"y_norm":10}',
    ],
)
def test_bad_model_points_are_not_clamped_to_screen_edges(reply: str) -> None:
    result = parse_point_json(reply, backend="fake", window=region_window(640, 480, None))
    assert not result.found
    assert result.x_norm is result.y_norm is None


@pytest.mark.asyncio
async def test_explicit_not_visible_refinement_vetoes_coarse_guess() -> None:
    def _respond(call: _Call) -> str:
        return '{"point": null}' if "zoomed-in crop" in call.prompt else '{"point": [200, 400]}'

    result = await _grounder(_FakeGenai(_respond)).locate(_jpeg(1000, 800), "Send")
    assert not result.found and result.target_absent


@pytest.mark.asyncio
async def test_simultaneous_specialist_requests_isolate_and_clean_up_screenshots(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("SKYFALL_LOCAL_VLM_URL", raising=False)
    monkeypatch.setattr("skyfall_brain.providers.visual_grounder.D_DRIVE_TMP", tmp_path)
    router = CognitiveRouter(claude_bin="mock")
    ready = asyncio.Event()
    paths: list[Path] = []

    async def _specialist(prompt: str, *, image_path: Path, **kwargs: object) -> tuple[str, str]:
        paths.append(image_path)
        if len(paths) == 2:
            ready.set()
        await ready.wait()
        with Image.open(image_path) as img:
            assert img.width == (160 if '"first"' in prompt else 320)
        return '{"point":[200,100]}', "mock"

    monkeypatch.setattr(router, "generate_specialist", _specialist)
    grounder = VisualGrounder(client=None, router=router)
    async with asyncio.timeout(2):
        results = await asyncio.gather(
            grounder.locate(_jpeg(160, 100), "first"), grounder.locate(_jpeg(320, 100), "second")
        )
    assert all(result.found for result in results)
    assert len(set(paths)) == 2
    assert all(not path.exists() for path in paths)
