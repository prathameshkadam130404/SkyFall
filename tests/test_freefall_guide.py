"""Exercise the real upstream Guide loop with a generated JPEG and a fake provider."""

from __future__ import annotations

import asyncio
from io import BytesIO
from typing import Any

import pytest
from PIL import Image

from skyfall_brain.orchestrator import SkyFallOrchestrator
from skyfall_brain.proto import (
    ArrowGuideItem,
    CircleTargetItem,
    FloatingLabelItem,
    FramePacket,
    HighlightBoxItem,
    PanelStopEvent,
    PanelTextSubmittedEvent,
    SetAnnotationsCmd,
)
from skyfall_brain.providers.freefall_guide import PYTHON, FreefallGuide, GuideResult, Mark
from skyfall_brain.safety.policy_guard import PolicyGuard
from test_phase7_live_orchestrator import Harness, make_config, wait_until


def panel(guide: FreefallGuide) -> Harness:
    h = Harness()
    cfg = make_config()
    h.orch = SkyFallOrchestrator(
        config=cfg, ipc=h.ipc, audio=h.audio, policy=PolicyGuard(cfg.safety), live_factory=None, guide=guide
    )
    return h


@pytest.mark.skipif(not PYTHON.is_file(), reason="Install optional pinned Freefall runtime with -Build")
async def test_real_freefall_guide_uses_skyfall_overlay_only(monkeypatch: pytest.MonkeyPatch) -> None:
    h = panel(FreefallGuide("fixture", "", fixture=True))
    request = h.ipc.request_frame_ex

    async def blank(**kwargs: Any) -> FramePacket:
        packet = await request(**kwargs)
        image = BytesIO()
        Image.new("RGB", (320, 180), "white").save(image, format="JPEG")
        return packet.model_copy(update={"data": image.getvalue(), "width": 320, "height": 180})

    monkeypatch.setattr(h.ipc, "request_frame_ex", blank)
    async with h:
        await h.ipc.interrupts.put(PanelTextSubmittedEvent(text="Where is Search?"))
        await wait_until(lambda: bool(h.orch.control.trace), timeout_s=32)
        assert h.orch.control.trace[-1].outcome == "displayed"
        assert h.orch._bubble_assistant_text == "Use Search."
        assert h.ipc.frame_requests == [(1280, False)]
        layers = [c for c in h.ipc.overlays if isinstance(c, SetAnnotationsCmd)]
        dot, box, arrow, note, tip = layers[-1].items
        assert tip.kind == "assistant_pointer" and tip.x_norm == pytest.approx(40000 / 319)
        assert isinstance(note, FloatingLabelItem) and note.text == "Use Search."
        assert isinstance(dot, CircleTargetItem) and dot.x_norm == pytest.approx(40000 / 319)
        assert isinstance(box, HighlightBoxItem) and isinstance(arrow, ArrowGuideItem)
        assert not h.ipc.window_ops and not h.ipc.executed_actions and not h.audio.capture_enabled


class PausedGuide(FreefallGuide):
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.resume = asyncio.Event()

    async def ask(self, question: str, frame: FramePacket, previous: str = "") -> GuideResult:
        self.started.set()
        await self.resume.wait()
        return GuideResult(
            answer="Look here",
            marks=[Mark(kind="point_at", args={"x": 4, "y": 8})],
            turns=1,
            last_turn_usage={},
        )


@pytest.mark.parametrize("stop", [True, False])
async def test_guide_drops_stale_results(stop: bool) -> None:
    guide = PausedGuide()
    async with panel(guide) as h:
        await h.ipc.interrupts.put(PanelTextSubmittedEvent(text="open zen"))
        await asyncio.wait_for(guide.started.wait(), timeout=2)
        if stop:
            await h.ipc.interrupts.put(PanelStopEvent())
        else:
            h.ipc.focus(77)
            guide.resume.set()
        await wait_until(lambda: bool(h.orch.control.trace))
        assert h.orch.control.trace[-1].outcome == ("cancelled" if stop else "failed")
        assert not any(isinstance(c, SetAnnotationsCmd) for c in h.ipc.overlays)
        assert not h.ipc.window_ops and not h.ipc.executed_actions


async def test_guide_no_upload_when_tab_changes_during_capture(monkeypatch: pytest.MonkeyPatch) -> None:
    guide = PausedGuide()
    async with panel(guide) as h:
        capture = h.ipc.request_frame_ex

        async def switch(**kwargs: Any) -> FramePacket:
            packet = await capture(**kwargs)
            h.ipc.windows[0].title = "Another tab"
            return packet

        monkeypatch.setattr(h.ipc, "request_frame_ex", switch)
        await h.ipc.interrupts.put(PanelTextSubmittedEvent(text="Where is search?"))
        await wait_until(lambda: bool(h.orch.control.trace))
        assert not guide.started.is_set() and h.orch.control.trace[-1].outcome == "failed"
