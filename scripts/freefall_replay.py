"""Run only synthetic commands through the pinned upstream CLI with no capture or input."""

import asyncio
import os
import sys
from pathlib import Path

ROOT = Path("D:/SKYFALL")
SOURCE = ROOT / ".toolchain/freefall-0.2.0"
CLIENT = ROOT / "target/freefall/release/freefall-windows.exe"


async def replay() -> None:
    allowed = {"SYSTEMROOT", "WINDIR", "TEMP", "TMP", "PYTHONPATH", "PATH", "COMSPEC", "SYSTEMDRIVE"}
    env = {k: v for k, v in os.environ.items() if k.upper() in allowed}
    env["USERPROFILE"] = str(ROOT / ".toolchain/freefall-env")
    env["PYTHONPATH"] = str(SOURCE / "src")
    brain = await asyncio.create_subprocess_exec(
        sys.executable,
        str(SOURCE / "clients/scripts/fake_brain.py"),
        "--data-dir",
        str(ROOT / ".toolchain/tmp/freefall-demo"),
        cwd=SOURCE,
        env=env,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
    )
    try:
        if brain.stdout is None:
            raise RuntimeError("No brain output pipe")
        line = await asyncio.wait_for(brain.stdout.readline(), timeout=15)
        if not line.startswith(b"PORT "):
            raise RuntimeError("Freefall did not report a loopback port")
        url = f"ws://127.0.0.1:{int(line[5:])}/v1/session"
        for text in ("zoom in", "scroll down half a page", "next tab"):
            print(f"Testing {text!r} with fake inputs and screen", flush=True)
            client = await asyncio.create_subprocess_exec(
                str(CLIENT),
                "--fake",
                "--mode",
                "dry-run",
                "--brain",
                url,
                "--text",
                text,
                "--seconds",
                "10",
                cwd=SOURCE,
                env=env,
                stdout=asyncio.subprocess.PIPE,
            )
            try:
                output, _ = await asyncio.wait_for(client.communicate(), timeout=20)
                print(output.decode("utf8", errors="replace").strip())
                if client.returncode or b"ok=true" not in output or b"ok=false" in output:
                    raise RuntimeError(f"Dry run failed for {text!r}")
            finally:
                if client.returncode is None:
                    client.kill()
                    await client.wait()
    finally:
        if brain.stdin:
            brain.stdin.close()
        try:
            await asyncio.wait_for(brain.wait(), timeout=4)
        except TimeoutError:
            brain.kill()
            await brain.wait()


if __name__ == "__main__":
    asyncio.run(replay())
