"""A name match far from the model's box defers to the pixels; the same spot clicked again is
re-checked visually; apps opened for the user leave SkyFall's job. No real desktop input."""

from __future__ import annotations

import asyncio
import subprocess
from typing import Any

import pytest

from skyfall_brain.os_control import app_launcher
from skyfall_brain.providers.gemini_live import LiveInputTranscriptEvent
from skyfall_brain.providers.visual_grounder import VisualTargetResult
from test_phase7_live_orchestrator import FakeGrounder, FakeLocator, Harness


class _PixelGrounder(FakeGrounder):
    """Sees the target at one spot of the screen (0..1000), on a crop or the whole frame."""

    def __init__(self, x: float = 500.0, y: float = 500.0) -> None:
        super().__init__()
        self.at = (x, y)
        self.looks = 0

    async def locate(self, jpeg_bytes: bytes, target_description: str, /) -> VisualTargetResult:
        self.looks += 1
        return VisualTargetResult(
            found=True, x_norm=self.at[0], y_norm=self.at[1], confidence=0.9, reason="", backend="pixels"
        )


def _box(x: float, y: float, half: float = 20.0) -> list[float]:
    return [y - half, x - half, y + half, x + half]


@pytest.mark.asyncio
async def test_a_name_match_far_from_the_models_box_lets_the_pixels_decide() -> None:
    grounder = _PixelGrounder(200.0, 205.0)
    locator = FakeLocator({"download icon": (850.0, 850.0)})
    async with Harness(locator=locator, grounder=grounder) as h:
        resp = await h.call_and_wait("d1", "click", target="download icon", box_2d=_box(200.0, 200.0))
        assert resp["ok"] is True
        assert grounder.looks == 1
        click = h.clicks()[-1]
        assert abs(click.x_norm - 200.0) < 60 and abs(click.y_norm - 200.0) < 60


@pytest.mark.asyncio
async def test_a_far_name_match_is_still_used_when_the_pixels_find_nothing() -> None:
    locator = FakeLocator({"compose": (850.0, 850.0)})
    async with Harness(locator=locator, grounder=FakeGrounder()) as h:
        resp = await h.call_and_wait("d2", "click", target="compose", box_2d=_box(200.0, 200.0))
        assert resp["ok"] is True
        click = h.clicks()[-1]
        assert abs(click.x_norm - 850.0) < 2 and abs(click.y_norm - 850.0) < 2


@pytest.mark.asyncio
async def test_clicking_the_same_spot_again_looks_at_the_pixels() -> None:
    grounder = _PixelGrounder(x=300.0, y=285.0)  # a little above the first click
    locator = FakeLocator({"download icon": (300.0, 300.0)})
    async with Harness(locator=locator, grounder=grounder) as h:
        first = await h.call_and_wait("r1", "click", target="download icon", box_2d=_box(300.0, 300.0))
        assert first["ok"] is True and grounder.looks == 0
        # The user objects, which starts a new request; the model clicks the same thing again.
        await h.live.incoming.put(LiveInputTranscriptEvent(text="No, that is not it."))
        await asyncio.sleep(0.1)
        second = await h.call_and_wait("r2", "click", target="download icon", box_2d=_box(300.0, 300.0))
        assert second["ok"] is True and grounder.looks == 1
        a, b = h.clicks()[-2], h.clicks()[-1]
        assert (round(a.x_norm), round(a.y_norm)) == (300, 300)
        assert b.y_norm < a.y_norm


# --------------------------------------------------------------------------- launching


def test_user_apps_break_away_from_skyfalls_job(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []

    def fake_popen(cmd: list[str], **kw: Any) -> object:
        calls.append(int(kw["creationflags"]))
        return object()

    monkeypatch.setattr(app_launcher.subprocess, "Popen", fake_popen)
    app_launcher.spawn_user_app(["notepad.exe"])
    assert calls and calls[0] & subprocess.CREATE_BREAKAWAY_FROM_JOB


def test_an_older_app_without_breakaway_still_starts_the_program(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []

    def fake_popen(cmd: list[str], **kw: Any) -> object:
        flags = int(kw["creationflags"])
        calls.append(flags)
        if flags & subprocess.CREATE_BREAKAWAY_FROM_JOB:
            err = OSError("Access is denied")
            err.winerror = app_launcher.ERROR_ACCESS_DENIED  # type: ignore[attr-defined]
            raise err
        return object()

    monkeypatch.setattr(app_launcher.subprocess, "Popen", fake_popen)
    app_launcher.spawn_user_app(["notepad.exe"])
    assert len(calls) == 2 and not calls[1] & subprocess.CREATE_BREAKAWAY_FROM_JOB


def test_shell_opens_inside_the_job_go_through_a_helper_that_left_it(monkeypatch: pytest.MonkeyPatch) -> None:
    spawned: list[list[str]] = []
    started: list[str] = []
    monkeypatch.setattr(app_launcher, "spawn_user_app", spawned.append)
    monkeypatch.setattr(app_launcher.os, "startfile", started.append, raising=False)

    monkeypatch.setattr(app_launcher, "in_job_object", lambda: False)
    app_launcher.open_url_or_path("https://example.com/a?b=1&c=2")
    assert started == ["https://example.com/a?b=1&c=2"] and spawned == []

    monkeypatch.setattr(app_launcher, "in_job_object", lambda: True)
    app_launcher.open_url_or_path("https://example.com/a?b=1&c=2")
    assert spawned[-1][-1] == "https://example.com/a?b=1&c=2"
    assert "-c" in spawned[-1] and "startfile" in spawned[-1][spawned[-1].index("-c") + 1]
    with pytest.raises(FileNotFoundError):
        app_launcher.open_url_or_path(r"Z:\no\such\file.txt")
