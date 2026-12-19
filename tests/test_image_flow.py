"""Pictures move between apps, inspiration comes from research, and the Live session stays open.

Nothing here touches the real clipboard, desktop or apps: those are replaced with recorders."""

from __future__ import annotations

import asyncio
import io
import json
import os
import time
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from skyfall_brain import orchestrator as orch_mod
from skyfall_brain.orchestrator import _PILOT
from skyfall_brain.os_control.image_shelf import (
    ImageShelf,
    clipboard_payloads,
    crop_box,
    newest_download,
    place_script,
)
from skyfall_brain.os_control.live_creative import REFERENCE_NOTE, build_prompt, side_by_side
from skyfall_brain.proto import FramePacket, ImageFormat
from skyfall_brain.providers.quota_ledger import QuotaLedger
from skyfall_brain.providers.web_research import SEARCH_KEY_PREFIX, research
from skyfall_brain.task_pilot import PilotStep, step_is_complete
from skyfall_brain.task_pilot import build_prompt as pilot_prompt
from test_phase7_live_orchestrator import FakeLive, Harness, wait_until


def _jpeg(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=95)
    return buf.getvalue()


def _desktop() -> Image.Image:
    """A 2000x1000 'desktop' with a 400x200 red picture at x 1000-1400, y 500-700."""
    img = Image.new("RGB", (2000, 1000), (240, 240, 240))
    img.paste((200, 20, 20), (1000, 500, 1400, 700))
    return img


# --------------------------------------------------------------------------- grabbing


def test_a_screen_grab_is_cut_from_the_full_resolution_frame() -> None:
    picture = crop_box(_jpeg(_desktop()), [500, 500, 700, 700])
    assert picture.size == (400, 200)
    r, g, b = picture.getpixel((200, 100))  # type: ignore[misc]
    assert r > 150 and g < 80 and b < 80
    with pytest.raises(ValueError):
        crop_box(_jpeg(_desktop()), [500, 500, 501, 501])
    with pytest.raises(ValueError):
        crop_box(_jpeg(_desktop()), "the picture")


def test_the_newest_finished_download_is_found(tmp_path: Path) -> None:
    old = tmp_path / "old.png"
    Image.new("RGB", (20, 20)).save(old)
    os.utime(old, (time.time() - 3600, time.time() - 3600))
    # The task starts after the old file arrived (creation time cannot be backdated on Windows).
    started = time.time() + 3
    (tmp_path / "half.png.crdownload").write_bytes(b"x")
    (tmp_path / "notes.txt").write_text("not a picture")
    assert newest_download(started, tmp_path) is None
    new = tmp_path / "ChatGPT Image.png"
    Image.new("RGB", (20, 20)).save(new)
    os.utime(new, (started + 5, started + 5))
    assert newest_download(started, tmp_path) == new


def test_the_shelf_keeps_transparency_and_the_newest_last(tmp_path: Path) -> None:
    shelf = ImageShelf(tmp_path, keep=2)
    first = shelf.add_image(Image.new("RGBA", (30, 20), (0, 0, 0, 0)), "clipboard")
    with Image.open(first.path) as img:
        assert img.mode == "RGBA"
    shelf.add_image(Image.new("RGB", (30, 20)), "screen")
    last = shelf.add_image(Image.new("RGB", (40, 20)), "screen")
    assert shelf.latest == last and len(shelf.items()) == 2 and last.describe()["size"] == "40x20"


def test_the_clipboard_gets_a_bitmap_every_app_pastes_and_png_with_alpha() -> None:
    payloads = dict(clipboard_payloads(Image.new("RGBA", (10, 6), (255, 0, 0, 128))))
    dib = payloads["CF_DIB"]
    assert int.from_bytes(dib[:4], "little") == 40  # BITMAPINFOHEADER
    assert int.from_bytes(dib[4:8], "little", signed=True) == 10
    with Image.open(io.BytesIO(payloads["PNG"])) as png:
        assert png.mode == "RGBA" and png.getpixel((0, 0))[3] == 128  # type: ignore[index]


# --------------------------------------------------------------------------- placing


def test_photoshop_places_a_layer_or_opens_a_document_with_the_path_quoted() -> None:
    path = Path('D:/pics/O\'Brien "cat".png')
    code = place_script("photoshop", path)
    assert code is not None
    assert "placeEvent" in code and "app.documents.length==0" in code and "app.open(f)" in code
    assert json.dumps(path.resolve().as_posix()) in code
    only_doc = place_script("photoshop", path, mode="new_document")
    assert only_doc is not None and "placeEvent" not in only_doc


def test_python_apps_get_scripts_that_compile() -> None:
    for mode in ("reference", "plane"):
        code = place_script("blender", Path("D:/pics/bear.png"), mode=mode)
        assert code is not None and "bpy.data.images.load" in code
        compile(code, "blender_step", "exec")
    resolve = place_script("resolve", Path("D:/pics/bear.png"))
    assert resolve is not None and "ImportMedia" in resolve
    compile(resolve, "resolve_step", "exec")
    for key in ("illustrator", "indesign", "aftereffects"):
        assert place_script(key, Path("D:/pics/bear.png")) is not None
    assert place_script("notepad", Path("D:/pics/bear.png")) is None


# --------------------------------------------------------------------------- creative reference


def test_the_reference_picture_reaches_the_first_pass_and_the_review() -> None:
    from skyfall_brain.os_control.live_creative import DEFAULT_SURFACES

    blender = DEFAULT_SURFACES[0]
    assert REFERENCE_NOTE.format(app="Blender") in build_prompt(blender, "a hut", "", reference=True)
    assert "REFERENCE" not in build_prompt(blender, "a hut", "")
    both = side_by_side(_jpeg(Image.new("RGB", (300, 600))), _jpeg(Image.new("RGB", (800, 600))), height=300)
    with Image.open(io.BytesIO(both)) as img:
        assert img.size == (150 + 12 + 400, 300)


# --------------------------------------------------------------------------- research


class _Resp:
    def __init__(self, text: str) -> None:
        self.text = text
        self.candidates: list[Any] = []


class _Models:
    def __init__(self, grounded_error: Exception | None) -> None:
        self.calls: list[tuple[str, bool]] = []
        self._error = grounded_error

    async def generate_content(self, *, model: str, contents: str, config: Any) -> _Resp:
        grounded = bool(getattr(config, "tools", None))
        self.calls.append((model, grounded))
        if grounded and self._error is not None:
            raise self._error
        return _Resp("Low wooden frame, clay walls (#E3DCCB), steep dark roof.")


class _Client:
    def __init__(self, grounded_error: Exception | None) -> None:
        self.models = _Models(grounded_error)
        self.aio = self


@pytest.mark.asyncio
async def test_without_web_search_the_notes_come_from_the_model_and_the_model_stays_usable() -> None:
    ledger = QuotaLedger(None)
    client = _Client(RuntimeError("429 RESOURCE_EXHAUSTED quota"))
    notes = await research(client, ["m1"], "tea house look", ledger=ledger)  # type: ignore[arg-type]
    assert notes.searched is False and "clay walls" in notes.text
    assert not ledger.available(SEARCH_KEY_PREFIX + "m1")
    assert ledger.available("m1")  # the task agent can still think with it
    again = await research(client, ["m1"], "tea house look", ledger=ledger)  # type: ignore[arg-type]
    assert again.searched is False
    assert client.models.calls.count(("m1", True)) == 1  # search is not retried while it cools down


def test_research_notes_stay_in_view_and_new_steps_are_validated() -> None:
    from skyfall_brain.task_pilot import Observation

    prompt = pilot_prompt(
        goal="build a tea house",
        notes=[],
        history=[],
        observation=Observation(None, "", "", ""),
        round_no=3,
        max_rounds=30,
        elapsed_s=20,
        facts=["Research: tea house\nclay walls"],
    )
    assert "FOUND SO FAR:\nResearch: tea house" in prompt
    assert step_is_complete(PilotStep("image", {"operation": "grab", "from": "clipboard"}))
    assert not step_is_complete(PilotStep("image", {"operation": "grab", "from": "screen"}))
    assert step_is_complete(PilotStep("image", {"operation": "put", "app": "Photoshop"}))
    assert not step_is_complete(PilotStep("create_in_app", {"app": "Blender"}))


# --------------------------------------------------------------------------- through the orchestrator


@pytest.mark.asyncio
async def test_a_picture_from_the_screen_goes_into_an_app_or_the_clipboard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pasted: list[tuple[int, int]] = []
    monkeypatch.setattr(orch_mod, "write_clipboard_image", lambda img: pasted.append(img.size))
    async with Harness() as h:
        h.orch._image_shelf = ImageShelf(tmp_path)
        frame = _jpeg(_desktop())

        async def full_frame(**_: Any) -> FramePacket:
            return FramePacket(
                seq=1,
                timestamp_ms=0,
                width=2000,
                height=1000,
                dirty_ratio=0.0,
                format=ImageFormat.JPEG,
                data=frame,
            )

        h.ipc.request_frame_ex = full_frame  # type: ignore[method-assign]
        _PILOT.set(True)
        grabbed = await h.orch._pilot_act(
            "image", {"operation": "grab", "from": "screen", "box_2d": [500, 500, 700, 700]}
        )
        assert grabbed["ok"] is True and grabbed["size"] == "400x200"
        # Photoshop is not open on the fake desktop: the picture goes to the clipboard to paste.
        put = await h.orch._pilot_act("image", {"operation": "put", "to": "app", "app": "Photoshop"})
        assert put["ok"] is True and put["clipboard"] is True and pasted == [(400, 200)]
        assert "CTRL+V" in put["message"]


@pytest.mark.asyncio
async def test_create_in_app_builds_from_the_grabbed_picture(tmp_path: Path) -> None:
    async with Harness() as h:
        h.orch._image_shelf = ImageShelf(tmp_path)
        h.orch._image_shelf.add_image(Image.new("RGB", (64, 32), (10, 200, 10)), "download")
        seen: dict[str, Any] = {}

        async def execute(**kw: Any) -> dict[str, Any]:
            seen.update(kw)
            return {"ok": True, "verified": True, "summary": "12 steps in Blender"}

        h.orch._creative_engine.execute = execute  # type: ignore[method-assign]
        _PILOT.set(True)
        res = await h.orch._pilot_act(
            "create_in_app", {"app": "Blender", "goal": "a hut like the picture", "use_image": True}
        )
        assert res["ok"] is True and "12 steps" in res["summary"]
        assert seen["app_name"] == "Blender" and seen["reference_jpeg"][:2] == b"\xff\xd8"


@pytest.mark.asyncio
async def test_research_notes_are_handed_to_the_task(monkeypatch: pytest.MonkeyPatch) -> None:
    from skyfall_brain.providers.web_research import ResearchNotes

    async def fake_research(*_: Any, **__: Any) -> ResearchNotes:
        return ResearchNotes(text="steep roof, clay walls", model="m", searched=False)

    monkeypatch.setattr(orch_mod, "web_research", fake_research)
    async with Harness() as h:
        _PILOT.set(True)
        res = await h.orch._pilot_act("research", {"question": "tea house look"})
        assert res["ok"] is True and "steep roof" in res["remember"]


class KeepAliveLive(FakeLive):
    def __init__(self) -> None:
        super().__init__()
        self.pings = 0

    @property
    def idle_s(self) -> float:
        return 999.0

    async def keep_alive(self) -> None:
        self.pings += 1


@pytest.mark.asyncio
async def test_an_idle_session_is_kept_open(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(orch_mod, "KEEP_ALIVE_POLL_S", 0.01)
    h = Harness(start_armed=False)
    h.live = KeepAliveLive()
    async with h:
        live = h.live
        assert isinstance(live, KeepAliveLive)
        await wait_until(lambda: live.pings >= 2)
        await asyncio.sleep(0)
