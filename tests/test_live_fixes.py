"""Fixes from the 17 Dec live tests: Claude CLI, voice approval, reconnect safety, small fixes."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

from skyfall_brain import orchestrator as orch_mod
from skyfall_brain.os_control.blender_live_server import (
    STARTUP_MODULE_NAME,
    install_startup_bridge,
)
from skyfall_brain.os_control.creative_engine import _still_bound
from skyfall_brain.os_control.spoken import confirmation_reply
from skyfall_brain.os_control.text_anchor import anchor_point, distinctive_tokens
from skyfall_brain.proto import OcrWordBox, RectPx, ShowNoteCmd, WindowInfo
from skyfall_brain.providers.freefall_guide import FreefallGuide
from skyfall_brain.providers.gemini_live import (
    LiveInputTranscriptEvent,
    LiveTextEvent,
    LiveTurnCompleteEvent,
)
from skyfall_brain.providers.model_router import claude_command, describe_cli_failure, run_cli
from skyfall_brain.task_control import TargetError, WindowRegistry
from test_phase7_live_orchestrator import Harness, wait_until


def _win(
    hwnd: int,
    pid: int,
    title: str,
    *,
    fg: bool = False,
    owner: int = 0,
    size: int = 800,
) -> WindowInfo:
    return WindowInfo(
        hwnd=hwnd,
        process_id=pid,
        process_name="whatsapp.exe",
        title=title,
        class_name="AppWindow",
        bounds=RectPx(x=0, y=0, width=size, height=size),
        is_foreground=fg,
        is_minimized=False,
        is_maximized=False,
        z_order=hwnd,
        owner_hwnd=owner,
    )


# ---------------------------------------------------------------- Claude CLI


def test_claude_prompt_goes_through_stdin_not_arguments() -> None:
    cmd = claude_command("claude", tools="", add_dir=None)
    assert cmd[:2] == ["claude", "-p"]
    # `--tools` takes several values; the prompt must never follow it as an argument.
    assert cmd[-2:] == ["--tools", ""]
    with_tools = claude_command("claude", tools="Read", add_dir=Path("D:/x"))
    assert "--permission-mode" in with_tools and with_tools[-2:] == ["--add-dir", str(Path("D:/x"))]


def test_cli_failures_are_explained() -> None:
    assert "login" in describe_cli_failure("OAuth session expired, please log in", 1).lower()
    assert describe_cli_failure("", 3) == "CLI exited with code 3"
    assert describe_cli_failure("boom\nmore", 1) == "boom"


@pytest.mark.asyncio
async def test_run_cli_feeds_the_prompt_on_stdin() -> None:
    cmd = [sys.executable, "-c", "import sys; print(sys.stdin.read().upper())"]
    res = await run_cli(cmd, stdin_text="make a house", timeout_s=30.0)
    assert res.ok and res.text.strip() == "MAKE A HOUSE"


# ---------------------------------------------------------------- voice approval


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("yes", True),
        ("Yes, go ahead.", True),
        ("I've confirmed it", True),
        ("no", False),
        ("stop", False),
        ("yes open the downloads folder and then email it", None),
        ("what is this", None),
    ],
)
def test_confirmation_reply(text: str, expected: bool | None) -> None:
    assert confirmation_reply(text) is expected


@pytest.mark.asyncio
async def test_spoken_yes_approves_instead_of_cancelling() -> None:
    async with Harness() as h:
        waiting = asyncio.create_task(
            h.orch._await_human_confirmation("send", "Send this message?", explicit=True)
        )
        await wait_until(lambda: h.orch._pending_confirmation is not None)
        h.orch._confirm_started_at -= 1.0
        await h.live.incoming.put(LiveInputTranscriptEvent(text="Yes."))
        assert await asyncio.wait_for(waiting, 3.0) is True


# ---------------------------------------------------------------- reconnect safety


class _SeedLive:
    def __init__(self, *, resumed: bool) -> None:
        self.resumed = resumed
        self.seeded: list[list[str]] = []

    async def seed_history(self, lines: list[str]) -> None:
        self.seeded.append(lines)


@pytest.mark.asyncio
async def test_fresh_session_gets_recent_context_and_guards_risky_actions() -> None:
    async with Harness() as h:
        h.orch._history.extend(["User: email Rahul the report", "SkyFall did: click Compose -> ok"])
        fresh = _SeedLive(resumed=False)
        await h.orch._restore_context(fresh)  # type: ignore[arg-type]
        assert fresh.seeded == [["User: email Rahul the report", "SkyFall did: click Compose -> ok"]]
        assert h.orch._fresh_session_turns_left == orch_mod.FRESH_SESSION_GUARD_TURNS

        h.orch._fresh_session_turns_left = 0
        resumed = _SeedLive(resumed=True)
        await h.orch._restore_context(resumed)  # type: ignore[arg-type]
        assert resumed.seeded == [] and h.orch._fresh_session_turns_left == 0


@pytest.mark.asyncio
async def test_turns_are_remembered_for_replay() -> None:
    async with Harness() as h:
        await h.live.incoming.put(LiveInputTranscriptEvent(text="what is this"))
        await h.live.incoming.put(LiveTextEvent(text="A chart."))
        await h.live.incoming.put(LiveTurnCompleteEvent())
        await wait_until(lambda: any("A chart." in line for line in h.orch._history))
        assert any(line.startswith("User: what is this") for line in h.orch._history)


# ---------------------------------------------------------------- small fixes


@pytest.mark.asyncio
async def test_leaked_reasoning_is_not_shown() -> None:
    async with Harness() as h:
        await h.live.incoming.put(LiveTextEvent(text="**Thinking about the request\nThe user asked"))
        await h.live.incoming.put(LiveTextEvent(text=" so I will click."))
        await h.live.incoming.put(LiveTurnCompleteEvent())
        await h.live.incoming.put(LiveTextEvent(text="Here it is."))
        await wait_until(
            lambda: any(isinstance(o, ShowNoteCmd) and o.text == "Here it is." for o in h.ipc.overlays)
        )
        texts = " ".join(o.text for o in h.ipc.overlays if isinstance(o, ShowNoteCmd))
        assert "Thinking" not in texts and "click" not in texts


@pytest.mark.parametrize(
    ("text", "leak"),
    [
        ("Done.thought\nThe user previously asked", True),
        ("**Thinking**\nplan", True),
        ("I thought\nabout it", False),
        ("Opening Blender now.", False),
    ],
)
def test_thought_leak_pattern(text: str, leak: bool) -> None:
    assert bool(orch_mod._THOUGHT_LEAK_RE.search(text)) is leak


def test_this_window_means_the_front_window() -> None:
    assert orch_mod._means_front_window("This  window")
    assert orch_mod._means_front_window("current window")
    assert not orch_mod._means_front_window("Blender")


def test_one_app_with_several_windows_picks_the_front_or_main_one() -> None:
    reg = WindowRegistry()
    main = _win(1, 7, "WhatsApp", size=1200)
    helper = _win(2, 7, "WhatsApp", size=200)
    reg.observe([main, helper])
    assert reg.resolve("WhatsApp") == main
    front = _win(2, 7, "WhatsApp", size=200, fg=True)
    reg.observe([main, front])
    assert reg.resolve("WhatsApp") == front
    # Two different apps with the same name stay ambiguous.
    reg.observe([_win(1, 7, "WhatsApp"), _win(3, 9, "WhatsApp")])
    with pytest.raises(TargetError):
        reg.resolve("WhatsApp")


def test_planner_tolerates_title_changes_of_the_same_window() -> None:
    before = _win(5, 11, "Blender")
    after = before.model_copy(update={"title": "* Untitled - Blender", "is_foreground": True})
    assert _still_bound(before, after)
    assert not _still_bound(before, _win(6, 12, "Notepad"))
    assert _still_bound(None, None) and not _still_bound(None, after)


def test_blender_startup_bridge_installs_once(tmp_path: Path) -> None:
    exe = tmp_path / "blender.exe"
    exe.write_bytes(b"")
    startup = tmp_path / "5.3" / "scripts" / "startup"
    startup.mkdir(parents=True)
    first = install_startup_bridge(exe)
    assert first == startup / STARTUP_MODULE_NAME and first.exists()
    stamp = first.stat().st_mtime_ns
    assert install_startup_bridge(exe) == first and first.stat().st_mtime_ns == stamp
    assert install_startup_bridge(tmp_path / "missing" / "blender.exe") is None


# ---------------------------------------------------------------- root fixes (any app)


def _word(text: str, x: int, y: int, w: int = 60, h: int = 18) -> OcrWordBox:
    return OcrWordBox(text=text, bounds=RectPx(x=x, y=y, width=w, height=h))


def test_distinctive_tokens_drop_control_words() -> None:
    assert distinctive_tokens("Sakshi chat") == ["sakshi"]
    assert distinctive_tokens("the Display settings option") == ["display", "settings"]
    assert distinctive_tokens("search box") == []


def test_text_anchor_confirms_moves_or_abstains() -> None:
    words = [_word("Anish", 80, 200), _word("Sakshi", 80, 420), _word("Pappa", 80, 480)]
    # The cloud model clicked Anish's row: the click moves to the printed "Sakshi".
    moved = anchor_point("Sakshi chat", 200, 209, words)
    assert moved.verdict == "moved" and abs(moved.y_px - 429) <= 1
    # Same row as the name (anywhere along it) stands.
    assert anchor_point("Sakshi chat", 300, 431, words).verdict == "confirmed"
    # OCR misspellings still match.
    assert anchor_point("Sakshi", 300, 431, [_word("Sakshl", 80, 420)]).verdict == "confirmed"
    # Nothing printed, or only control words: no opinion, the click is left alone.
    assert anchor_point("Sakshi chat", 200, 209, []).verdict == "unverifiable"
    assert anchor_point("search box", 200, 209, words).verdict == "unverifiable"
    # A match outside the target area never steals the click.
    area = RectPx(x=0, y=150, width=400, height=120)
    assert anchor_point("Sakshi chat", 200, 209, words, region=area).verdict == "unverifiable"


def test_repeated_misses_switch_strategy() -> None:
    first = orch_mod._change_strategy_hint(1)
    later = orch_mod._change_strategy_hint(2)
    assert "search" in first and "Stop retrying" in later
    assert orch_mod._target_key("Sakshi chat") == orch_mod._target_key("the Sakshi chat row")


@pytest.mark.asyncio
async def test_third_miss_refuses_to_click_blindly() -> None:
    async with Harness() as h:
        for _ in range(orch_mod.TARGET_MAX_MISSES):
            h.orch._note_target_miss("Sakshi chat")
        resp = await h.orch._tool_click({"target": "Sakshi chat"})
        assert resp["ok"] is False and "Stop retrying" in resp["next_step"]
        assert h.clicks() == []


# ---------------------------------------------------------------- SkyFall app: listen / pause


@pytest.mark.asyncio
async def test_app_toggle_pauses_and_resumes_listening() -> None:
    async with Harness() as h:
        assert h.orch.is_armed
        assert h.orch.toggle_listening_from_app() is True
        await wait_until(lambda: not h.orch.is_armed)
        assert h.orch.toggle_listening_from_app() is True
        await wait_until(lambda: h.orch.is_armed)


@pytest.mark.asyncio
async def test_app_toggle_never_approves_a_pending_action() -> None:
    async with Harness() as h:
        waiting = asyncio.create_task(
            h.orch._await_human_confirmation("send", "Send this message?", explicit=True)
        )
        await wait_until(lambda: h.orch._pending_confirmation is not None)
        assert h.orch.toggle_listening_from_app() is False
        await asyncio.sleep(0.2)
        assert not waiting.done()
        h.orch._resolve_confirmation(False)
        assert await asyncio.wait_for(waiting, 3.0) is False


@pytest.mark.asyncio
async def test_freefall_guide_attaches_after_start_without_blocking() -> None:
    async with Harness() as h:
        assert h.orch._guide is None
        guide = object.__new__(FreefallGuide)
        h.orch.attach_guide(guide)
        assert h.orch._guide is guide
        other = object.__new__(FreefallGuide)
        h.orch.attach_guide(other)
        assert h.orch._guide is guide
