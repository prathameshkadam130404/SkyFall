"""The voice model's own live app scripting, its reviewer, launching apps and reading text in
apps that draw their own controls. Nothing here touches the real desktop."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from skyfall_brain.os_control.app_launcher import AppCatalog, AppEntry
from skyfall_brain.os_control.fast_locator import FastVisualLocator
from skyfall_brain.os_control.live_creative import (
    LiveReviewer,
    ModelRace,
    critique_issues,
)
from skyfall_brain.proto import (
    HotkeyToggleEvent,
    OcrRegionSnapshotPayload,
    OcrWordBox,
    RectPx,
    WindowInfo,
)
from skyfall_brain.providers.gemini_live import (
    DESKTOP_TOOL_NAMES,
    SYSTEM_INSTRUCTION_LIVE,
    LiveInputTranscriptEvent,
    build_desktop_tools,
)
from test_live_creative import BLENDER, _FakeClient, _ledger, _Runner
from test_phase7_live_orchestrator import Harness, _window, make_config, wait_until


class _SceneRunner(_Runner):
    """A Blender-like runner that reports the scene after each step."""

    async def run(self, code: str) -> dict[str, Any]:
        res = await super().run(code)
        if res["ok"]:
            res["state"] = {"objects": [{"name": "Wall", "type": "MESH", "dimensions": [4.0, 0.2, 3.0]}]}
        return res


def _with_blender_in_front(h: Harness) -> None:
    h.ipc.windows = [
        _window(91, "blender.exe", "Blender", fg=True, z=0),
        *(w.model_copy(update={"is_foreground": False, "z_order": w.z_order + 1}) for w in h.ipc.windows),
    ]


def _use_runner(h: Harness, runner: _Runner) -> list[str]:
    asked: list[str] = []

    async def live_runner(surface: Any, target: WindowInfo | None, **_: Any) -> _Runner:
        asked.append(surface.key)
        return runner

    h.orch._creative_engine.live_runner = live_runner  # type: ignore[method-assign]
    return asked


# --------------------------------------------------------------------------- tool declaration


def test_app_script_is_declared_and_lists_the_apps() -> None:
    decls = build_desktop_tools()[0].function_declarations or []
    tool = next(d for d in decls if d.name == "app_script")
    assert "app_script" in DESKTOP_TOOL_NAMES
    desc = tool.description or ""
    for app in ("Blender", "Photoshop", "After Effects", "DaVinci Resolve"):
        assert app in desc
    assert "keyboard" in desc and "shortcuts" in desc
    custom = build_desktop_tools(script_apps="Krita (Python)")[0].function_declarations or []
    assert "Krita (Python)" in (next(d for d in custom if d.name == "app_script").description or "")
    assert "app_script" in SYSTEM_INSTRUCTION_LIVE and len(SYSTEM_INSTRUCTION_LIVE) < 4000


# --------------------------------------------------------------------------- orchestrator


@pytest.mark.asyncio
async def test_steps_run_at_once_after_one_permission_per_app() -> None:
    runner = _SceneRunner()
    async with Harness(config=make_config(countdown_s=0.05)) as h:
        _with_blender_in_front(h)
        asked = _use_runner(h, runner)
        await h.call("p1", "app_script", goal="make a house", label="walls", code="make_walls()")
        await asyncio.sleep(0.2)
        assert runner.ran == []  # waits for the user's OK
        await h.ipc.interrupts.put(HotkeyToggleEvent())
        await wait_until(lambda: h.live.has_response("p1"))
        first = h.live.response("p1")
        assert first["ok"] is True and first["app"] == "Blender"
        assert "Wall (MESH 4x0.2x3)" in first["state"]
        assert "bpy" in first["rules"]

        second = await h.call_and_wait("p2", "app_script", goal="make a house", label="roof", code="roof()")
        assert second["ok"] is True and "rules" not in second
        assert runner.ran == ["make_walls()", "roof()"]
        assert asked == ["blender", "blender"]


@pytest.mark.asyncio
async def test_a_failed_step_returns_the_error_to_fix() -> None:
    runner = _SceneRunner()
    async with Harness(config=make_config(countdown_s=0.05)) as h:
        _with_blender_in_front(h)
        _use_runner(h, runner)
        h.orch._creative_engine.approve("blender")
        resp = await h.call_and_wait("f1", "app_script", goal="g", label="bad", code="boom()")
        assert resp["ok"] is False and "NameError" in resp["error"]
        assert "corrected step" in resp["next_step"]


@pytest.mark.asyncio
async def test_a_step_reaching_outside_the_app_needs_an_explicit_ok() -> None:
    runner = _SceneRunner()
    async with Harness(config=make_config(countdown_s=0.05)) as h:
        _with_blender_in_front(h)
        _use_runner(h, runner)
        h.orch._creative_engine.approve("blender")
        await h.call("r1", "app_script", goal="g", label="wipe", code="import os\nos.remove('x')")
        await asyncio.sleep(0.3)
        assert runner.ran == [] and not h.live.has_response("r1")
        await h.ipc.interrupts.put(HotkeyToggleEvent())
        await wait_until(lambda: h.live.has_response("r1"))
        assert runner.ran == ["import os\nos.remove('x')"]


@pytest.mark.asyncio
async def test_an_app_without_scripting_is_worked_by_keys_and_clicks() -> None:
    async with Harness() as h:
        resp = await h.call_and_wait("n1", "app_script", goal="cut the clip", label="cut", code="x")
        assert resp["ok"] is False and resp["scriptable"] is False
        assert "keyboard shortcuts" in resp["message"]


@pytest.mark.asyncio
async def test_a_scripting_app_that_cannot_be_reached_falls_back_to_keys() -> None:
    async with Harness(config=make_config(countdown_s=0.05)) as h:
        h.ipc.windows = [
            _window(93, "Resolve.exe", "DaVinci Resolve", fg=True, z=0),
            *(w.model_copy(update={"is_foreground": False, "z_order": w.z_order + 1}) for w in h.ipc.windows),
        ]

        async def none_runner(*_: Any, **__: Any) -> None:
            return None

        h.orch._creative_engine.live_runner = none_runner  # type: ignore[method-assign]
        h.orch._creative_engine.approve("resolve")
        resp = await h.call_and_wait("v1", "app_script", goal="trim", label="trim", code="t()")
        assert resp["scriptable"] is False and "Studio" in resp["message"]


# --------------------------------------------------------------------------- app launch


class _Catalog(AppCatalog):
    def __init__(self, cache_path: Path) -> None:
        super().__init__(cache_path=cache_path)
        self.launched: list[str] = []

    def resolve(self, app_query: str) -> AppEntry | None:
        if app_query.casefold() == "blender":
            return AppEntry(name="Blender", launch_kind="exe", target="D:\\Apps\\blender.exe", source="test")
        return None

    def launch(self, app_query: str, *, args: list[str] | None = None) -> AppEntry:
        self.launched.append(app_query)
        return AppEntry(name=app_query, launch_kind="exe", target=f"D:\\Apps\\{app_query}.exe", source="test")


@pytest.mark.asyncio
async def test_open_app_clicks_on_its_icon_launch_it_instead(tmp_path: Path) -> None:
    catalog = _Catalog(tmp_path / "apps.json")
    async with Harness(app_catalog=catalog) as h:
        await h.live.incoming.put(LiveInputTranscriptEvent(text="open blender"))
        await asyncio.sleep(0.05)
        resp = await h.call_and_wait("c1", "click", target="Blender icon")
        assert catalog.launched == ["Blender"]
        assert h.clicks() == []
        assert "instead of clicking" in resp["note"]


@pytest.mark.asyncio
async def test_a_click_the_user_placed_is_never_redirected(tmp_path: Path) -> None:
    catalog = _Catalog(tmp_path / "apps.json")
    async with Harness(app_catalog=catalog) as h:
        await h.live.incoming.put(
            LiveInputTranscriptEvent(text="double click the blender icon on the desktop")
        )
        await asyncio.sleep(0.05)
        await h.call_and_wait("c2", "click", target="Blender icon")
        assert catalog.launched == []


# --------------------------------------------------------------------------- reviewer


def test_critique_replies_become_short_fixes() -> None:
    assert critique_issues("DONE") is None
    assert critique_issues("1. The door is missing\n- Roof floats above walls\n\n") == [
        "The door is missing",
        "Roof floats above walls",
    ]


@pytest.mark.asyncio
async def test_the_reviewer_waits_for_a_pause_and_hands_back_fixes() -> None:
    client = _FakeClient({"strong": [(0.0, "1. No door\n2. Roof floats")]})
    race = ModelRace(client, ledger=_ledger())  # type: ignore[arg-type]
    told: list[str] = []

    async def tell(text: str) -> bool:
        told.append(text)
        return True

    async def look() -> tuple[bytes | None, str]:
        return None, "objects: Wall"

    reviewer = LiveReviewer(race, models=lambda: ["strong"], tell=tell, after_steps=2, quiet_s=0.05)
    reviewer.note_step("make a house", BLENDER, look)
    reviewer.note_step("make a house", BLENDER, look)
    reviewer.note_step("make a house", BLENDER, look)  # a newer step pushes the review back
    await asyncio.sleep(0.02)
    assert told == []
    await asyncio.sleep(0.2)
    assert len(told) == 1 and "No door" in told[0] and "Roof floats" in told[0]
    assert reviewer.reviews == 1


@pytest.mark.asyncio
async def test_the_reviewer_stops_once_the_work_looks_complete() -> None:
    client = _FakeClient({"strong": [(0.0, "DONE")]})
    race = ModelRace(client, ledger=_ledger())  # type: ignore[arg-type]
    told: list[str] = []

    async def tell(text: str) -> bool:
        told.append(text)
        return True

    async def look() -> tuple[bytes | None, str]:
        return None, ""

    reviewer = LiveReviewer(race, models=lambda: ["strong"], tell=tell, after_steps=1, quiet_s=0.01)
    reviewer.note_step("g", BLENDER, look)
    await asyncio.sleep(0.1)
    for _ in range(3):
        reviewer.note_step("g", BLENDER, look)
    await asyncio.sleep(0.1)
    assert told == [] and reviewer.reviews == 1


# --------------------------------------------------------------------------- text in custom-drawn apps


class _OcrIpc:
    def __init__(self) -> None:
        self.regions: list[RectPx] = []

    async def request_ocr_region(self, region: RectPx, timeout_s: float = 1.0) -> OcrRegionSnapshotPayload:
        self.regions.append(region)
        words = [
            OcrWordBox(text="Render", bounds=RectPx(x=120, y=40, width=60, height=18)),
            OcrWordBox(text="Outside", bounds=RectPx(x=900, y=40, width=60, height=18)),
        ]
        return OcrRegionSnapshotPayload(request_id=1, elapsed_ms=20, words=words)

    async def request_uia_snapshot(self, **_: Any) -> Any:
        raise RuntimeError("no controls in a custom-drawn app")


@pytest.mark.asyncio
async def test_text_is_read_in_the_front_window_only_inside_its_bounds() -> None:
    locator = FastVisualLocator()
    ipc = _OcrIpc()
    vs = RectPx(x=0, y=0, width=1000, height=1000)
    region = (0.0, 0.0, 1000.0, 200.0)

    none = await locator.region_elements(ipc=ipc, virtual_screen=vs, region=region, window_query="hwnd:5")  # type: ignore[arg-type]
    assert none.texts == () and ipc.regions == []  # no proof the window is in front

    locator.front_window_bounds = lambda hwnd: RectPx(x=0, y=0, width=500, height=600) if hwnd == 5 else None
    found = await locator.region_elements(ipc=ipc, virtual_screen=vs, region=region, window_query="hwnd:5")  # type: ignore[arg-type]
    assert [t.text for t in found.texts] == ["Render"]
    assert ipc.regions[-1] == RectPx(x=0, y=0, width=500, height=200)
    behind = await locator.region_elements(ipc=ipc, virtual_screen=vs, region=region, window_query="hwnd:6")  # type: ignore[arg-type]
    assert behind.texts == ()
