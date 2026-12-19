"""Measure local daemon latency with no cloud connection or input injection."""

from __future__ import annotations

import argparse
import asyncio
import statistics
import tempfile
import time
from collections.abc import Awaitable, Callable
from pathlib import Path

from skyfall_brain.ipc_client import SkyFallIpcClient

ROOT = Path(__file__).resolve().parents[1]


async def measure(client: SkyFallIpcClient, samples: int) -> None:
    """Print timing aggregates only, excluding the first sample from warm measurements."""
    operations: list[tuple[str, Callable[[], Awaitable[object]]]] = [
        ("ping", client.ping),
        ("list_windows", client.list_windows),
        ("live_960", lambda: client.request_frame_ex(max_width=960, include_cursor=True)),
        ("clean_native", lambda: client.request_frame_ex(max_width=0, include_cursor=False)),
        ("center_hit_test", lambda: client.element_at_point(500, 500)),
        ("foreground_uia", client.request_uia_snapshot),
    ]
    print("operation,first_ms,warm_median_ms,warm_max_ms")
    for name, operation in operations:
        times = []
        for _ in range(samples + 1):
            start = time.perf_counter()
            await operation()
            times.append((time.perf_counter() - start) * 1000)
        print(f"{name},{times[0]:.2f},{statistics.median(times[1:]):.2f},{max(times[1:]):.2f}")


async def benchmark(profile: str, samples: int) -> None:
    """Start an isolated loopback daemon with an ephemeral token and port."""
    daemon = ROOT / "target" / profile / "skyfall-daemon.exe"
    with tempfile.TemporaryDirectory(dir=ROOT / ".toolchain" / "tmp") as folder:
        token = Path(folder) / "token"
        ready = Path(folder) / "ready"
        client = SkyFallIpcClient()
        proc = await asyncio.create_subprocess_exec(
            str(daemon),
            "--port",
            "0",
            "--token-path",
            str(token),
            "--ready-file",
            str(ready),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            async with asyncio.timeout(10):
                while not ready.exists() or not token.exists():
                    if proc.returncode is not None:
                        raise RuntimeError(f"Daemon exited during startup ({proc.returncode})")
                    await asyncio.sleep(0.05)
            await client.connect(port=int(ready.read_text()), token_path=token)
            await measure(client, samples)
        finally:
            try:
                await client.close()
            finally:
                if proc.returncode is None:
                    proc.terminate()
                await proc.wait()


def main() -> None:
    """Run one local benchmark for the selected build profile."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=("debug", "release"), default="release")
    parser.add_argument("--samples", type=int, default=12)
    args = parser.parse_args()
    if args.samples < 1:
        parser.error("--samples must be positive")
    asyncio.run(benchmark(args.profile, args.samples))


if __name__ == "__main__":
    main()
