"""Show two synthetic targets using the installed daemon. No screenshots, provider or input."""

from __future__ import annotations

import asyncio
import ctypes
import tempfile
from pathlib import Path

from skyfall_brain.__main__ import select_daemon
from skyfall_brain.config import load_config
from skyfall_brain.ipc_client import SkyFallIpcClient
from skyfall_brain.proto import (
    AssistantPointerItem,
    CircleTargetItem,
    ClearAnnotationsCmd,
    FloatingLabelItem,
    SetAnnotationsCmd,
)


async def preview() -> None:
    ctypes.windll.user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
    ipc = SkyFallIpcClient(load_config())
    with tempfile.TemporaryDirectory(dir="D:/SKYFALL/.toolchain/tmp") as folder:
        ready = Path(folder) / "ready"
        token = Path(folder) / "token"
        proc = await asyncio.create_subprocess_exec(
            select_daemon(),
            "--port",
            "0",
            "--ready-file",
            ready,
            "--token-path",
            token,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            async with asyncio.timeout(8):
                while not ready.exists() or not token.exists():
                    if proc.returncode is not None:
                        raise RuntimeError("Daemon exited before handshake")
                    await asyncio.sleep(0.025)
                ack = await ipc.connect(port=int(ready.read_text()), token_path=token)
                screen = ack.virtual_screen
                for x, label in [(0.36, "SkyFall pointer"), (0.59, "Second target")]:
                    # Both anchors are on the primary display, even with negative desktop origins.
                    metrics = ctypes.windll.user32.GetSystemMetrics
                    nx = 1000 * (metrics(0) * x - screen.x) / max(1, screen.width - 1)
                    ny = 1000 * (metrics(1) * 0.45 - screen.y) / max(1, screen.height - 1)
                    await ipc.send_overlay(
                        SetAnnotationsCmd(
                            items=[
                                CircleTargetItem(x_norm=nx, y_norm=ny, radius_px=43, color_rgb=0xFF4D6D),
                                FloatingLabelItem(
                                    x_norm=nx + 55_000 / screen.width,
                                    y_norm=ny,
                                    text=label,
                                    color_rgb=0x455263,
                                ),
                                AssistantPointerItem(x_norm=nx, y_norm=ny),
                            ],
                            ttl_ms=1800,
                        )
                    )
                    await asyncio.sleep(0.8)
                await ipc.send_overlay(ClearAnnotationsCmd())
                latency = await ipc.ping()
                print(f"Native overlay commands accepted. IPC round trip {latency:.2f} ms.")
        finally:
            try:
                await ipc.close()
            finally:
                if proc.returncode is None:
                    proc.terminate()
                await proc.wait()


if __name__ == "__main__":
    asyncio.run(preview())
