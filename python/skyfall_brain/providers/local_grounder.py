"""On-device click finder: a small GUI grounding model served by llama.cpp on this PC.

The default model is MAI-UI-2B (Apache 2.0, trained only to point at UI elements); any GGUF
grounding model that answers in the same format can be dropped in. It runs in a child
`llama-server` process bound to 127.0.0.1 on a free port, so screenshots never leave the PC.

It is used only where it is fast: at start-up a warm-up request is timed, and on a PC whose
graphics card cannot run it quickly (CPU only, a busy GPU) it switches itself off and SkyFall
keeps using the cloud lane. Files are found under `<SkyFall>/.toolchain/models`, so nothing
depends on where SkyFall is installed.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import io
import json
import logging
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image

from skyfall_brain import paths
from skyfall_brain.providers.visual_grounder import VisualTargetResult

LOG = logging.getLogger(__name__)

SYSTEM_PROMPT = (
    "You are a GUI grounding agent. \n"
    "## Task\n"
    "Given a screenshot and the user's grounding instruction. Your task is to accurately locate a "
    "UI element based on the user's instructions.\n"
    "First, you should carefully examine the screenshot and analyze the user's instructions,  "
    "translate the user's instruction into a effective reasoning process, and then provide the "
    "final coordinate.\n"
    "## Output Format\n"
    "Return a json object with a reasoning process in <grounding_think></grounding_think> tags, "
    "a [x,y] format coordinate within <answer></answer> XML tags:\n"
    "<grounding_think>...</grounding_think>\n"
    "<answer>\n"
    '{"coordinate": [x,y]}\n'
    "</answer>"
)
"""The grounding prompt MAI-UI was trained with (Tongyi-MAI/MAI-UI, Apache 2.0)."""

ANSWER_PREFILL = '<grounding_think></grounding_think>\n<answer>\n{"coordinate": ['
"""Start of the answer, so the model writes only the two numbers (no reasoning to wait for)."""

_POINT_RE = re.compile(r"\[?\s*(\d{1,4}(?:\.\d+)?)\s*,\s*(\d{1,4}(?:\.\d+)?)\s*\]")
COORD_SCALE = 1000.0
"""Answers are 0..999 over the picture it was shown."""
MAX_SIDE_PX = 1280
"""Pictures are shrunk to this so one lookup stays a few hundred milliseconds."""
WARM_SIZES: tuple[tuple[int, int], ...] = ((480, 480), (1280, 480), (1280, 720), (1280, 1080), (640, 360))
"""Crop sizes the click lane sends most (a 480 px minimum, 1280 px maximum)."""
DEFAULT_MAX_WARM_MS = 1500
"""Slower than this after warming up means no usable GPU: the cloud lane is faster."""


@dataclass(frozen=True, slots=True)
class LocalModelFiles:
    server: Path
    model: Path
    mmproj: Path


def find_model_files(models_dir: Path | None = None) -> LocalModelFiles | None:
    """`llama-server.exe` and a grounding model with its image reader, if all are installed.

    The model is the first `*.gguf` (not an `mmproj`) in a folder that also holds an `mmproj*.gguf`;
    the server is any `llama-server(.exe)` below the models folder."""
    root = models_dir or paths.MODELS
    if not root.is_dir():
        return None
    exe = "llama-server.exe" if sys.platform == "win32" else "llama-server"
    server = next(iter(sorted(root.rglob(exe))), None)
    if server is None:
        return None
    for folder in sorted(p for p in root.iterdir() if p.is_dir()):
        ggufs = sorted(folder.glob("*.gguf"))
        projs = [g for g in ggufs if "mmproj" in g.name.lower()]
        models = [g for g in ggufs if "mmproj" not in g.name.lower()]
        if projs and models:
            return LocalModelFiles(server=server, model=models[0], mmproj=projs[0])
    return None


def parse_point(text: str) -> tuple[float, float] | None:
    """`(x, y)` in 0..1000 from the model's answer (with or without the prefilled start)."""
    answer = text.split("<answer>")[-1]
    match = _POINT_RE.search(answer)
    if match is None:
        return None
    x, y = float(match.group(1)), float(match.group(2))
    if not (0.0 <= x <= COORD_SCALE and 0.0 <= y <= COORD_SCALE):
        return None
    return x, y


def shrink_jpeg(image_jpeg: bytes, max_side: int = MAX_SIDE_PX) -> bytes:
    """The picture as JPEG with its longest side at most `max_side` (same framing)."""
    with Image.open(io.BytesIO(image_jpeg)) as img:
        rgb = img.convert("RGB")
        scale = max_side / max(rgb.size)
        if scale < 1.0:
            rgb = rgb.resize((max(1, round(rgb.width * scale)), max(1, round(rgb.height * scale))))
        out = io.BytesIO()
        rgb.save(out, format="JPEG", quality=90)
        return out.getvalue()


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class LocalClickModel:
    """A grounding model in a child llama.cpp server. `locate` never raises."""

    def __init__(
        self,
        files: LocalModelFiles,
        *,
        gpu_layers: int = 99,
        context_tokens: int = 4096,
        start_timeout_s: float = 90.0,
        request_timeout_s: float = 4.0,
        max_warm_ms: int = DEFAULT_MAX_WARM_MS,
        think: bool = False,
    ) -> None:
        self._files = files
        self._gpu_layers = gpu_layers
        self._ctx = context_tokens
        self._start_timeout_s = start_timeout_s
        self._request_timeout_s = request_timeout_s
        self._max_warm_ms = max_warm_ms
        self._think = think
        self._proc: subprocess.Popen[bytes] | None = None
        self._port = 0
        self._ready = False
        self._lock = asyncio.Lock()
        self.warm_ms: float | None = None
        self._last_used = 0.0
        self.last_ms: float | None = None
        self.disabled_reason = ""

    @property
    def ready(self) -> bool:
        return self._ready and self._proc is not None and self._proc.poll() is None

    @property
    def name(self) -> str:
        return self._files.model.stem

    async def start(self) -> bool:
        """Start the server, wait until it answers and time one warm lookup."""
        if self.ready:
            return True
        self._port = _free_port()
        args = [
            str(self._files.server),
            "-m",
            str(self._files.model),
            "--mmproj",
            str(self._files.mmproj),
            "--host",
            "127.0.0.1",
            "--port",
            str(self._port),
            "-ngl",
            str(self._gpu_layers),
            "-c",
            str(self._ctx),
            "-np",
            "1",
            "--no-webui",
        ]
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        log_path = paths.TMP / "local_grounder.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with log_path.open("wb") as log:
                self._proc = subprocess.Popen(
                    args,
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    cwd=str(self._files.server.parent),
                    creationflags=flags,
                )
        except OSError as exc:
            self.disabled_reason = f"could not start llama-server: {exc}"
            return False
        deadline = time.monotonic() + self._start_timeout_s
        while time.monotonic() < deadline:
            if self._proc.poll() is not None:
                self.disabled_reason = f"llama-server exited (code {self._proc.returncode}); see {log_path}"
                self._proc = None
                return False
            if await asyncio.to_thread(self._healthy):
                break
            await asyncio.sleep(0.25)
        else:
            self.disabled_reason = "llama-server did not start in time"
            await self.close()
            return False
        self._ready = True
        # The first lookup of each picture size is several times slower (the GPU prepares its
        # work for that size), so the usual crop sizes are looked at once now. The last, small
        # lookup is timed: it tells whether this PC is fast enough.
        for size in WARM_SIZES:
            await self.locate(_probe_jpeg(size), "the OK button")
        probe = _probe_jpeg()
        started = time.monotonic()
        await self.locate(probe, "the OK button")
        warm = (time.monotonic() - started) * 1000
        self.warm_ms = warm
        if warm > self._max_warm_ms:
            self.disabled_reason = f"too slow on this PC ({warm:.0f} ms per lookup)"
            await self.close()
            return False
        return True

    def _healthy(self) -> bool:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{self._port}/health", timeout=1.0) as resp:
                return bool(resp.status == 200)
        except (urllib.error.URLError, OSError, TimeoutError):
            return False

    def _messages(self, image_jpeg: bytes, target: str) -> list[dict[str, Any]]:
        data = base64.b64encode(image_jpeg).decode("ascii")
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": f"{target.strip()}\n"},
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{data}"}},
                ],
            },
        ]
        if not self._think:
            messages.append({"role": "assistant", "content": ANSWER_PREFILL})
        return messages

    def _post(self, body: dict[str, Any]) -> str:
        req = urllib.request.Request(
            f"http://127.0.0.1:{self._port}/v1/chat/completions",
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self._request_timeout_s) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        return str(payload["choices"][0]["message"].get("content") or "")

    async def locate(self, image_jpeg: bytes, target: str) -> VisualTargetResult:
        """Point at `target` in the picture: x/y in 0..1000 over it. Not found on any failure."""
        if not self.ready:
            return _missing(self.disabled_reason or "local model not running")
        started = time.monotonic()
        try:
            small = await asyncio.to_thread(shrink_jpeg, image_jpeg)
        except (OSError, ValueError):
            return _missing("undecodable picture")
        body = {
            "messages": self._messages(small, target),
            "temperature": 0.0,
            "max_tokens": 400 if self._think else 16,
            "seed": 42,
        }
        async with self._lock:  # one lookup at a time: the GPU runs them one by one anyway
            try:
                text = await asyncio.to_thread(self._post, body)
            except (urllib.error.URLError, OSError, TimeoutError, ValueError, KeyError) as exc:
                return _missing(f"local model failed: {exc}")
        self.last_ms = (time.monotonic() - started) * 1000
        self._last_used = time.monotonic()
        point = parse_point(text if self._think else ANSWER_PREFILL + text)
        if point is None:
            return _missing(f"unreadable answer {text[:60]!r}")
        x, y = point
        return VisualTargetResult(
            found=True,
            x_norm=x,
            y_norm=y,
            confidence=0.7,
            reason=f"{self.name} {self.last_ms:.0f} ms",
            backend=f"ondevice:{self.name}",
        )

    def nudge(self, idle_s: float = 5.0) -> None:
        """Wake the GPU in the background if the model has been idle (laptop graphics cards
        power down after a few idle seconds, and waking them added over a second to a click)."""
        if not self.ready or self._lock.locked() or time.monotonic() - self._last_used < idle_s:
            return
        self._last_used = time.monotonic()
        task = asyncio.get_running_loop().create_task(self._touch())
        _NUDGES.add(task)
        task.add_done_callback(_NUDGES.discard)

    async def _touch(self) -> None:
        body = {
            "messages": self._messages(_probe_jpeg((64, 64)), "OK"),
            "temperature": 0.0,
            "max_tokens": 1,
        }
        async with self._lock:
            with contextlib.suppress(urllib.error.URLError, OSError, TimeoutError, ValueError, KeyError):
                await asyncio.to_thread(self._post, body)

    async def close(self) -> None:
        self._ready = False
        proc, self._proc = self._proc, None
        if proc is None or proc.poll() is not None:
            return
        proc.terminate()
        with contextlib.suppress(subprocess.TimeoutExpired):
            await asyncio.to_thread(proc.wait, 5)
            return
        proc.kill()


_NUDGES: set[asyncio.Task[None]] = set()


def _missing(reason: str) -> VisualTargetResult:
    return VisualTargetResult(
        found=False, x_norm=None, y_norm=None, confidence=0.0, reason=reason, backend="ondevice"
    )


def _probe_jpeg(size: tuple[int, int] = (640, 360)) -> bytes:
    """A dialog-like picture for warming up (no real screen content)."""
    from PIL import ImageDraw

    w, h = size
    img = Image.new("RGB", (w, h), (240, 240, 240))
    draw = ImageDraw.Draw(img)
    draw.rectangle((w - 220, h - 70, w - 120, h - 35), fill=(0, 120, 215))
    draw.text((w - 185, h - 60), "OK", fill=(255, 255, 255))
    draw.rectangle((w - 110, h - 70, w - 10, h - 35), outline=(120, 120, 120))
    draw.text((w - 85, h - 60), "Cancel", fill=(0, 0, 0))
    out = io.BytesIO()
    img.save(out, format="JPEG", quality=90)
    return out.getvalue()
