"""Safe Rust-daemon <-> Python-client loopback test (no physical desktop clicks)."""

from __future__ import annotations

import asyncio
import contextlib
import os
import subprocess
import time
from pathlib import Path

import pytest

from skyfall_brain.__main__ import select_daemon
from skyfall_brain.ipc_client import SkyFallIpcClient
from skyfall_brain.proto import (
    AgentRunState,
    ClearAnnotationsCmd,
    ClearSpeechBubblesCmd,
    HighlightBoxItem,
    SetAnnotationsCmd,
    SetCursorRippleCmd,
    SetSpeechBubblesCmd,
    UpdateHudStatusCmd,
)

DAEMON_EXE = select_daemon()


def test_launcher_uses_latest_build_and_prefers_release_on_ties(tmp_path: Path) -> None:
    debug = tmp_path / "debug" / "skyfall-daemon.exe"
    release = tmp_path / "release" / "skyfall-daemon.exe"
    debug.parent.mkdir()
    debug.touch()
    assert select_daemon(tmp_path) == debug
    release.parent.mkdir()
    release.touch()
    for path in (debug, release):
        os.utime(path, (1_700_000_000, 1_700_000_000))
    assert select_daemon(tmp_path) == release
    os.utime(debug, (1_700_000_001, 1_700_000_001))
    assert select_daemon(tmp_path) == debug
    os.utime(release, (1_700_000_002, 1_700_000_002))
    assert select_daemon(tmp_path) == release


@pytest.mark.asyncio
async def test_live_daemon_loopback_read_and_overlay_only(tmp_path: Path) -> None:
    """Launch `skyfall-daemon` on an ephemeral port and verify auth, ping, frame, UIA, & overlay."""
    if not DAEMON_EXE.exists():
        pytest.skip(f"Daemon binary not built yet at {DAEMON_EXE}")

    token_file = tmp_path / "loopback_token"
    ready_file = tmp_path / "daemon_ready"

    proc = subprocess.Popen(
        [
            str(DAEMON_EXE),
            "--port",
            "0",
            "--token-path",
            str(token_file),
            "--ready-file",
            str(ready_file),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )

    client = SkyFallIpcClient()
    try:
        deadline = time.monotonic() + 10.0
        while not ready_file.exists() or not token_file.exists():
            if proc.poll() is not None:
                err_out = proc.stderr.read().decode("utf-8", errors="replace") if proc.stderr else ""
                pytest.fail(f"skyfall-daemon exited early ({proc.returncode}): {err_out}")
            if time.monotonic() > deadline:
                pytest.fail("Timed out waiting for skyfall-daemon ready file")
            await asyncio.sleep(0.05)

        port = int(ready_file.read_text(encoding="utf-8").strip())
        ack = await client.connect(host="127.0.0.1", port=port, token_path=token_file)
        assert ack.accepted is True
        assert ack.virtual_screen.width > 0
        assert ack.virtual_screen.height > 0

        rtt_ms = await client.ping()
        assert rtt_ms >= 0.0

        frame = await client.request_frame(timeout_s=5.0)
        assert frame.width > 0
        assert frame.height > 0
        assert len(frame.data) > 100

        uia = await client.request_uia_snapshot(foreground_only=True, timeout_s=5.0)
        assert uia.request_id > 0
        assert uia.window_title != ""

        windows = await client.list_windows(timeout_s=5.0)
        assert len(windows) >= 1
        assert all(w.hwnd > 0 for w in windows)

        multi_uia = await client.request_uia_snapshot(foreground_only=False, timeout_s=5.0)
        assert multi_uia.request_id > uia.request_id
        assert multi_uia.window_title != ""

        desktop_uia = await client.request_uia_snapshot(
            foreground_only=False, window_query="desktop", timeout_s=5.0
        )
        assert desktop_uia.window_title != ""

        ocr_snap = await client.request_ocr_snapshot(timeout_s=5.0)
        assert isinstance(ocr_snap.elapsed_ms, int)
        assert ocr_snap.elapsed_ms < 2500
        assert isinstance(ocr_snap.words, list)
        assert ocr_snap.timestamp_ms >= 0

        await client.send_overlay(
            UpdateHudStatusCmd(
                state=AgentRunState.LISTENING,
                headline="Loopback Test OK",
                latency_ms=round(rtt_ms),
                tier_badge="Free Tier",
            )
        )
        await client.send_overlay(
            SetCursorRippleCmd(
                x_norm=500.0,
                y_norm=500.0,
                color_rgb=0xFF4D6D,
                ttl_ms=300,
            )
        )
        await client.send_overlay(
            SetSpeechBubblesCmd(
                user_text="What windows are open right now?",
                assistant_text=(
                    "SkyFall sees your open desktop windows and renders floating glass "
                    "dialogue bubbles excluded from screen capture."
                ),
                action_text="Inspecting multi-window UIA tree",
                ttl_ms=400,
            )
        )
        await client.send_overlay(
            SetAnnotationsCmd(
                items=[
                    HighlightBoxItem(
                        x_norm=420.0,
                        y_norm=420.0,
                        w_norm=160.0,
                        h_norm=80.0,
                        color_rgb=0x38BDF8,
                        label="SkyFall Loopback",
                    )
                ],
                ttl_ms=300,
            )
        )
        await asyncio.sleep(0.12)
        await client.send_overlay(ClearAnnotationsCmd())
        await client.send_overlay(ClearSpeechBubblesCmd())

        # Phase 7 wire additions against the real daemon (read-only / settings only, no input).
        small = await client.request_frame_ex(max_width=640, include_cursor=False, timeout_s=5.0)
        assert 0 < small.width <= 640
        await client.set_takeover_watch(False)
        await client.set_action_speed(1.6)
        await client.set_action_speed(1.0)
        assert await client.ping() >= 0.0
    finally:
        await client.close()
        with contextlib.suppress(Exception):
            proc.terminate()
            proc.wait(timeout=3)
