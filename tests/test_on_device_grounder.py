"""The on-device click model: answer parsing, finding its files, and racing it with the cloud.
No model or server runs here."""

from __future__ import annotations

import asyncio
import io
from pathlib import Path

import pytest
from PIL import Image

from skyfall_brain.model_setup import Pinned, extract_server, is_installed
from skyfall_brain.providers.local_grounder import (
    ANSWER_PREFILL,
    find_model_files,
    parse_point,
    shrink_jpeg,
)
from skyfall_brain.providers.visual_grounder import VisualGrounder, VisualTargetResult


def _jpeg(w: int, h: int) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (w, h), (200, 200, 200)).save(out, format="JPEG")
    return out.getvalue()


def test_answers_with_and_without_reasoning_are_read() -> None:
    assert parse_point(ANSWER_PREFILL + "512,87]}\n</answer>") == (512.0, 87.0)
    full = (
        "<grounding_think>the save icon [3,4]</grounding_think>\n"
        '<answer>\n{"coordinate": [ 20, 999 ]}\n</answer>'
    )
    assert parse_point(full) == (20.0, 999.0)
    assert parse_point("no idea") is None
    assert parse_point(ANSWER_PREFILL + "1500,20]}") is None


def test_files_are_found_wherever_skyfall_is_installed(tmp_path: Path) -> None:
    assert find_model_files(tmp_path) is None
    (tmp_path / "llama-cpp").mkdir()
    (tmp_path / "llama-cpp" / "llama-server.exe").write_bytes(b"")
    model_dir = tmp_path / "some-grounder"
    model_dir.mkdir()
    (model_dir / "model.Q8_0.gguf").write_bytes(b"")
    assert find_model_files(tmp_path) is None  # no image reader yet
    (model_dir / "model.mmproj-Q8_0.gguf").write_bytes(b"")
    files = find_model_files(tmp_path)
    assert files is not None
    assert files.model.name == "model.Q8_0.gguf" and files.mmproj.name == "model.mmproj-Q8_0.gguf"


def test_big_pictures_are_shrunk_keeping_their_shape() -> None:
    with Image.open(io.BytesIO(shrink_jpeg(_jpeg(1920, 1080)))) as img:
        assert img.size == (1280, 720)
    with Image.open(io.BytesIO(shrink_jpeg(_jpeg(600, 400)))) as img:
        assert img.size == (600, 400)


class _OnDevice:
    def __init__(self, delay_s: float, found: bool) -> None:
        self.delay_s = delay_s
        self.found = found
        self.calls = 0

    @property
    def ready(self) -> bool:
        return True

    async def locate(self, image_jpeg: bytes, target: str) -> VisualTargetResult:
        self.calls += 1
        await asyncio.sleep(self.delay_s)
        return VisualTargetResult(
            found=self.found,
            x_norm=400.0 if self.found else None,
            y_norm=600.0 if self.found else None,
            confidence=0.7,
            reason="",
            backend="ondevice:test",
        )


class _CloudGrounder(VisualGrounder):
    def __init__(self, delay_s: float) -> None:
        super().__init__(client=None)
        self.delay_s = delay_s
        self.cloud_calls = 0

    async def _locate_cloud(  # type: ignore[override]
        self, jpeg_bytes: bytes, target_description: str, **_: object
    ) -> VisualTargetResult:
        self.cloud_calls += 1
        await asyncio.sleep(self.delay_s)
        return VisualTargetResult(
            found=True, x_norm=10.0, y_norm=20.0, confidence=0.9, reason="", backend="cloud"
        )


@pytest.mark.asyncio
async def test_a_quick_on_device_answer_never_calls_the_cloud() -> None:
    grounder = _CloudGrounder(delay_s=0.5)
    grounder.attach_on_device(_OnDevice(delay_s=0.01, found=True), wait_s=0.3)
    res = await grounder.locate_crop(_jpeg(640, 480), "Save")
    assert res.backend == "ondevice:test" and (res.x_norm, res.y_norm) == (400.0, 600.0)
    assert grounder.cloud_calls == 0


@pytest.mark.asyncio
async def test_the_cloud_is_asked_when_the_on_device_model_finds_nothing() -> None:
    grounder = _CloudGrounder(delay_s=0.01)
    grounder.attach_on_device(_OnDevice(delay_s=0.01, found=False), wait_s=0.3)
    res = await grounder.locate_crop(_jpeg(640, 480), "Save")
    assert res.backend == "cloud" and grounder.cloud_calls == 1


@pytest.mark.asyncio
async def test_a_slow_on_device_model_races_the_cloud() -> None:
    grounder = _CloudGrounder(delay_s=0.05)
    grounder.attach_on_device(_OnDevice(delay_s=0.4, found=True), wait_s=0.1)
    res = await grounder.locate_crop(_jpeg(640, 480), "Save")
    assert res.backend == "cloud"
    slow_cloud = _CloudGrounder(delay_s=1.0)
    slow_cloud.attach_on_device(_OnDevice(delay_s=0.2, found=True), wait_s=0.1)
    res = await slow_cloud.locate_crop(_jpeg(640, 480), "Save")
    assert res.backend == "ondevice:test"


@pytest.mark.asyncio
async def test_whole_screen_lookups_ask_the_on_device_model_too() -> None:
    grounder = _CloudGrounder(delay_s=0.5)
    on_device = _OnDevice(delay_s=0.01, found=True)
    grounder.attach_on_device(on_device, wait_s=0.3)
    res = await grounder.locate(_jpeg(1920, 1080), "Save")
    assert res.backend == "ondevice:test" and grounder.cloud_calls == 0
    # A region of the frame is the cloud's zoom step: answered by the cloud only.
    await grounder.locate(_jpeg(1920, 1080), "Save", region=(0.0, 0.0, 500.0, 500.0))
    assert grounder.cloud_calls == 1 and on_device.calls == 1


def test_setup_trusts_only_files_with_the_pinned_checksum(tmp_path: Path) -> None:
    good = tmp_path / "m.gguf"
    good.write_bytes(b"abc")
    sha = "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    assert is_installed(Pinned("https://x", good, sha, 3))
    assert not is_installed(Pinned("https://x", good, "0" * 64, 3))
    assert not is_installed(Pinned("https://x", tmp_path / "absent.gguf", sha, 3))


def test_setup_refuses_archives_that_write_outside_their_folder(tmp_path: Path) -> None:
    import zipfile

    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(bad, "w") as zf:
        zf.writestr("../escape.txt", "x")
    with pytest.raises(RuntimeError, match="unsafe path"):
        extract_server(bad, tmp_path / "out")
    assert not (tmp_path / "escape.txt").exists()
    good = tmp_path / "good.zip"
    with zipfile.ZipFile(good, "w") as zf:
        zf.writestr("llama-server.exe", "")
    assert extract_server(good, tmp_path / "srv").name == "llama-server.exe"
