"""Real-time creative lanes: model race, streamed steps, script surfaces, quota, image routes."""

from __future__ import annotations

import asyncio
import socket
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from skyfall_brain.config import CreativeConfig, ScriptSurfaceConfig
from skyfall_brain.os_control.app_launcher import new_window_command
from skyfall_brain.os_control.blender_live_server import SkyFallBlenderRpcServer
from skyfall_brain.os_control.creative_engine import CreativeTaskEngine
from skyfall_brain.os_control.image_providers import (
    DEFAULT_PROVIDERS,
    choose_image_route,
    find_composer,
    provider_window,
)
from skyfall_brain.os_control.live_creative import (
    DEFAULT_SURFACES,
    CodeStepParser,
    JsonLineParser,
    LiveScriptSession,
    ModelRace,
    ScriptSurface,
    build_prompt,
    has_first_step,
    is_done_reply,
    script_risk,
    surface_for,
)
from skyfall_brain.proto import RectPx, UiaNode, WindowInfo
from skyfall_brain.providers.quota_ledger import QuotaLedger, limit_message_wait_s, retry_after_s

BLENDER = DEFAULT_SURFACES[0]
# Per-model replies chosen by a phrase of the prompt (review / repair prompts).
REPLIES: dict[str, dict[str, list[tuple[float, str]]]] = {}
REVIEW = "You check work done live"
REPAIR = "This step failed"
PHOTOSHOP = next(s for s in DEFAULT_SURFACES if s.key == "photoshop")

# --------------------------------------------------------------------------- fakes


class _Chunk:
    def __init__(self, text: str) -> None:
        self.text = text


class _FakeModels:
    """`client.aio.models` that streams scripted chunks per model, with delays or errors."""

    def __init__(self, scripts: dict[str, list[tuple[float, str]] | Exception]) -> None:
        self.scripts = scripts
        self.calls: list[tuple[str, Any]] = []

    async def generate_content_stream(
        self, *, model: str, contents: Any, config: Any
    ) -> AsyncIterator[_Chunk]:
        self.calls.append((model, config.thinking_config))
        script = self.scripts[model]
        if isinstance(script, Exception):
            raise script
        prompt = contents.parts[-1].text if hasattr(contents, "parts") else str(contents)
        for marker, alt in REPLIES.get(model, {}).items():
            if marker in prompt:
                script = alt

        async def gen() -> AsyncIterator[_Chunk]:
            for delay, text in script:
                await asyncio.sleep(delay)
                yield _Chunk(text)

        return gen()


class _FakeClient:
    def __init__(self, scripts: dict[str, list[tuple[float, str]] | Exception]) -> None:
        self.models = _FakeModels(scripts)

        class _Aio:
            pass

        self.aio = _Aio()
        self.aio.models = self.models  # type: ignore[attr-defined]


class _Runner:
    """A scripting surface that records steps; code containing 'boom' fails."""

    def __init__(self, surface: ScriptSurface = BLENDER) -> None:
        self.surface = surface
        self.ran: list[str] = []
        self.ran_at: list[float] = []

    async def ready(self) -> bool:
        return True

    async def run(self, code: str) -> dict[str, Any]:
        self.ran.append(code.strip())
        self.ran_at.append(asyncio.get_running_loop().time())
        if "boom" in code:
            return {"ok": False, "error": "Traceback...\nNameError: name 'boom' is not defined"}
        return {"ok": True}

    async def context(self) -> str:
        return '{"objects": [{"name": "Cube"}]}'

    async def close(self) -> None:
        return None


def _ledger() -> QuotaLedger:
    return QuotaLedger(path=None)


async def _progress(text: str, badge: str) -> None:
    return None


# --------------------------------------------------------------------------- parsers


def test_code_steps_run_only_once_complete_and_without_fences() -> None:
    p = CodeStepParser()
    assert p.feed("```python\n# STEP: Walls\nwalls = 1\n") == []
    assert p.feed("walls += 1\n# STEP: Roof\n") == [p_step("Walls", "walls = 1\nwalls += 1")]
    assert p.feed("roof = 2\n```\n") == []
    assert p.finish() == [p_step("Roof", "roof = 2")]
    assert p.finish() == []


def p_step(label: str, code: str) -> Any:
    from skyfall_brain.os_control.live_creative import CodeStep

    return CodeStep(label, code)


def test_code_without_markers_is_one_step_but_done_never_runs() -> None:
    p = CodeStepParser()
    p.feed("x = 1\n")
    assert [s.code for s in p.finish()] == ["x = 1"]
    done = CodeStepParser()
    done.feed("DONE")
    assert done.finish() == []
    assert is_done_reply("DONE.") and not is_done_reply("# STEP: x\nDONE = 1")


def test_javascript_and_lua_markers_work_too() -> None:
    assert has_first_step("// STEP: a\nx\n// STEP: b\n")
    assert has_first_step("-- STEP: a\nx\n-- STEP: b\n")
    assert not has_first_step("# STEP: a\nx\n")


def test_json_lines_arrive_one_by_one() -> None:
    p = JsonLineParser()
    assert p.feed('{"op": "click", "x_norm": 1, ') == []
    assert p.feed('"y_norm": 2}\n{"op": "hotkey"') == [{"op": "click", "x_norm": 1, "y_norm": 2}]
    assert p.feed(', "keys": ["CTRL", "S"]}\nnot json\n') == [{"op": "hotkey", "keys": ["CTRL", "S"]}]
    assert p.feed('{"status": "done", "summary": "ok"}') == []
    assert p.finish() == [{"status": "done", "summary": "ok"}]


# --------------------------------------------------------------------------- model race


@pytest.mark.asyncio
async def test_the_first_model_with_a_usable_step_wins_and_the_other_is_dropped() -> None:
    client = _FakeClient(
        {
            "slow-strong": [(0.5, "# STEP: A\nslow = 1\n# STEP: B\n")],
            "fast": [(0.01, "# STEP: Walls\nw = 1\n"), (0.01, "# STEP: Roof\nr = 1\n"), (0.01, "")],
        }
    )
    race = ModelRace(client, ledger=_ledger())  # type: ignore[arg-type]
    started = asyncio.get_running_loop().time()
    got = [(m, c) async for m, c in race.stream(["slow-strong", "fast"], "p", ready=has_first_step)]
    assert {m for m, _ in got} == {"fast"}
    assert "".join(c for _, c in got) == "# STEP: Walls\nw = 1\n# STEP: Roof\nr = 1\n"
    assert asyncio.get_running_loop().time() - started < 0.4


@pytest.mark.asyncio
async def test_exhausted_models_are_skipped_and_errors_are_recorded() -> None:
    ledger = _ledger()
    client = _FakeClient(
        {
            "quota": RuntimeError("429 RESOURCE_EXHAUSTED. retryDelay: '42s'"),
            "ok": [(0.0, "# STEP: a\nx\n# STEP: b\n")],
        }
    )
    race = ModelRace(client, ledger=ledger)  # type: ignore[arg-type]
    text = "".join([c async for _, c in race.stream(["quota", "ok"], "p", ready=has_first_step)])
    assert text.startswith("# STEP: a")
    assert not ledger.available("quota") and 30 < ledger.wait_s("quota") <= 42
    assert race.candidates(["quota", "ok"]) == ["ok"]


@pytest.mark.asyncio
async def test_a_rejected_thinking_setting_falls_back_and_is_remembered() -> None:
    calls = 0

    class _Picky(_FakeModels):
        async def generate_content_stream(
            self, *, model: str, contents: Any, config: Any
        ) -> AsyncIterator[_Chunk]:
            nonlocal calls
            calls += 1
            if config.thinking_config is not None and config.thinking_config.thinking_level is not None:
                raise RuntimeError("400 INVALID_ARGUMENT. thinking_level not supported")
            return await super().generate_content_stream(model=model, contents=contents, config=config)

    client = _FakeClient({"m": [(0.0, "hi")]})
    client.aio.models = _Picky({"m": [(0.0, "hi")]})  # type: ignore[attr-defined]
    race = ModelRace(client, ledger=_ledger())  # type: ignore[arg-type]
    assert (await race.complete(["m"], "p")).text == "hi"
    assert (await race.complete(["m"], "p")).text == "hi"
    assert calls == 3  # minimal refused once, then the accepted setting is used directly


# --------------------------------------------------------------------------- live script session


def _session(client: _FakeClient, runner: _Runner, **kw: Any) -> LiveScriptSession:
    return LiveScriptSession(
        ModelRace(client, ledger=_ledger()),  # type: ignore[arg-type]
        runner,
        fast_models=["fast"],
        strong_models=["strong"],
        on_progress=_progress,
        confirm=kw.pop("confirm", None),
        is_active=lambda: True,
        **kw,
    )


@pytest.mark.asyncio
async def test_steps_run_while_the_model_is_still_writing() -> None:
    client = _FakeClient(
        {
            "fast": [
                (0.0, "# STEP: Walls\nwalls()\n# STEP: Roof\n"),
                (0.3, "roof()\n# STEP: Door\ndoor()\n"),
            ],
            "strong": [(0.0, "DONE")],
        }
    )
    REPLIES.clear()
    REPLIES["fast"] = {REVIEW: [(0.0, "DONE")]}
    runner = _Runner()
    loop = asyncio.get_running_loop()
    started = loop.time()
    report = await _session(client, runner, review_rounds=1).run("make a house")
    assert runner.ran == ["walls()", "roof()", "door()"]
    assert runner.ran_at[0] - started < 0.2  # the first change did not wait for the whole answer
    assert report.ok and report.steps_run == 3 and report.reviews == 1


@pytest.mark.asyncio
async def test_a_failing_step_is_repaired_once_with_its_error() -> None:
    client = _FakeClient(
        {
            "fast": [(0.0, "# STEP: Walls\nboom()\n# STEP: Roof\nroof()\n")],
            "strong": [(5.0, "slow")],
        }
    )
    REPLIES.clear()
    REPLIES["fast"] = {REPAIR: [(0.0, "# STEP: Walls\nwalls_fixed()\n")]}
    runner = _Runner()
    report = await _session(client, runner, review_rounds=0).run("make a house")
    assert runner.ran == ["boom()", "walls_fixed()", "roof()"]
    assert report.repaired == 1 and report.steps_failed == 0
    assert report.errors == ["Walls: NameError: name 'boom' is not defined"]


@pytest.mark.asyncio
async def test_a_step_that_reaches_outside_the_app_needs_the_users_ok() -> None:
    asked: list[str] = []

    async def deny(code: str, reason: str, *, explicit: bool = False) -> bool:
        asked.append(reason)
        return False

    client = _FakeClient(
        {"fast": [(0.0, "# STEP: Save\nbpy.ops.wm.save_as_mainfile()\n# STEP: Roof\nroof()\n")]}
    )
    runner = _Runner()
    report = await _session(client, runner, review_rounds=0, confirm=deny).run("house")
    assert runner.ran == ["roof()"] and len(asked) == 1
    assert report.steps_run == 1


def test_script_risk_spots_files_processes_and_saving() -> None:
    assert script_risk("import os\nos.remove('x')", BLENDER)
    assert script_risk("bpy.ops.wm.save_mainfile()", BLENDER)
    assert script_risk("var f = new File('C:/x'); f.remove();", PHOTOSHOP)
    assert script_risk("app.activeDocument.close(SaveOptions.DONOTSAVECHANGES)", PHOTOSHOP)
    assert script_risk("bpy.ops.mesh.primitive_cube_add(location=(0, 0, 1))", BLENDER) is None
    assert script_risk("app.activeDocument.artLayers.add().name = 'Sky';", PHOTOSHOP) is None


def test_surfaces_cover_many_apps_and_config_can_add_more() -> None:
    assert surface_for("blender.exe", DEFAULT_SURFACES) is BLENDER
    assert surface_for("Photoshop.exe", DEFAULT_SURFACES) is PHOTOSHOP
    assert surface_for("AfterFX.exe", DEFAULT_SURFACES).key == "aftereffects"  # type: ignore[union-attr]
    assert surface_for("Resolve.exe", DEFAULT_SURFACES).key == "resolve"  # type: ignore[union-attr]
    assert surface_for("mspaint.exe", DEFAULT_SURFACES) is None  # driven through its window instead
    assert "do NOT share variables" in build_prompt(PHOTOSHOP, "x", "")
    assert "shared with the earlier steps" in build_prompt(BLENDER, "x", "")

    cfg = CreativeConfig(
        surfaces=[
            ScriptSurfaceConfig(
                key="corel",
                label="CorelDRAW",
                processes=["CorelDRW"],
                kind="com_javascript",
                language="JavaScript",
                comment="//",
                progid="CorelDRAW.Application",
            )
        ]
    )

    class _Router:
        client = None
        ledger = _ledger()

    engine = CreativeTaskEngine(router=_Router(), app_catalog=None, policy=None, creative=cfg)  # type: ignore[arg-type]
    assert surface_for("CorelDRW.exe", engine._surfaces).label == "CorelDRAW"  # type: ignore[union-attr]


# --------------------------------------------------------------------------- quota ledger


def test_ledger_reads_retry_delays_and_limit_messages(tmp_path: Path) -> None:
    assert retry_after_s("429 ... 'retryDelay': '37s'") == 37.0
    assert retry_after_s("Please retry in 12.5s.") == 12.5
    assert (
        limit_message_wait_s("You've reached your image generation limit. Try again in 3 hours") == 3 * 3600
    )
    assert limit_message_wait_s("A lovely sunset over the sea") is None

    now = [1000.0]
    path = tmp_path / "ledger.json"
    led = QuotaLedger(path, clock=lambda: now[0])
    led.record_error("m", "503 UNAVAILABLE. This model is currently experiencing high demand")
    assert not led.available("m")
    assert led.note_screen_text("chatgpt", "You've hit the usage limit. Upgrade to continue.")
    again = QuotaLedger(path, clock=lambda: now[0])  # survives a restart
    assert not again.available("chatgpt") and "usage limit" in again.summary()["chatgpt"]
    now[0] += 120
    assert again.available("m") and not again.available("chatgpt")


# --------------------------------------------------------------------------- image routes


def _win(hwnd: int, proc: str, title: str, z: int) -> WindowInfo:
    return WindowInfo(
        hwnd=hwnd,
        process_id=hwnd,
        process_name=proc,
        title=title,
        class_name="C",
        bounds=RectPx(x=0, y=0, width=800, height=600),
        is_foreground=z == 0,
        is_minimized=False,
        is_maximized=False,
        z_order=z,
    )


def test_an_open_image_chat_is_used_first_and_skipped_when_out_of_messages() -> None:
    ledger = _ledger()
    wins = [
        _win(1, "Code.exe", "editor", 0),
        _win(2, "zen.exe", "ChatGPT — Zen Browser", 1),
        _win(3, "claude.exe", "Claude", 2),
    ]
    route = choose_image_route(wins, ledger=ledger, api_models=["img"], api_ready=True)
    assert route.kind == "chat_window" and route.provider is not None and route.provider.key == "chatgpt"
    ledger.note_screen_text("chatgpt", "You've reached your limit. Try again after 2 hours")
    route = choose_image_route(wins, ledger=ledger, api_models=["img"], api_ready=True)
    assert route.kind == "api" and route.model == "img"
    ledger.record_exhausted("api:img")
    route = choose_image_route(wins, ledger=ledger, api_models=["img"], api_ready=True)
    # Claude is open but cannot make pictures: never type an image request into it.
    assert route.kind == "web" and route.provider is not None and route.provider.key == "gemini"
    route = choose_image_route(wins[:1], ledger=ledger, api_models=["img"], api_ready=True)
    assert route.kind == "web" and route.provider is not None and route.provider.key == "gemini"


def test_a_chat_that_cannot_make_images_is_never_used_even_when_named() -> None:
    ledger = _ledger()
    wins = [_win(3, "claude.exe", "Claude", 0)]
    route = choose_image_route(wins, ledger=ledger, api_models=[], api_ready=False)
    assert route.provider is not None and route.provider.key != "claude" and route.kind == "web"
    named = choose_image_route(wins, ledger=ledger, api_models=[], api_ready=False, preferred="Claude")
    assert named.provider is not None and named.provider.key != "claude"
    assert "cannot make images" in named.reason


def test_a_named_service_wins_and_titles_must_name_it() -> None:
    ledger = _ledger()
    wins = [_win(2, "chrome.exe", "Gemini - Google Chrome", 0), _win(3, "chatgpt.exe", "ChatGPT", 1)]
    route = choose_image_route(wins, ledger=ledger, api_models=[], api_ready=False, preferred="ChatGPT")
    assert route.provider is not None and route.provider.key == "chatgpt" and route.window is wins[1]
    gemini = next(p for p in DEFAULT_PROVIDERS if p.key == "gemini")
    assert provider_window(gemini, wins[0])
    assert not provider_window(gemini, _win(4, "chrome.exe", "Geminid meteor shower - Chrome", 0))


def test_the_chat_box_is_found_by_role_and_position() -> None:
    def node(name: str, kind: str, y: int, focus: bool = False) -> UiaNode:
        return UiaNode(
            id=y,
            name=name,
            automation_id="",
            control_type=kind,
            bounds=RectPx(x=0, y=y, width=600, height=40),
            is_enabled=True,
            has_keyboard_focus=focus,
            window_hwnd=1,
        )

    nodes = [
        node("Search chats", "Edit", 50),
        node("Ask anything", "Edit", 900),
        node("Chat history", "Group", 100),
    ]
    found = find_composer(nodes)
    assert found is not None and found.name == "Ask anything"


# --------------------------------------------------------------------------- panes and bridge


def test_new_windows_use_each_browser_familys_flag() -> None:
    assert new_window_command("D:/Zen Browser/zen.exe", "https://a") == [
        "D:/Zen Browser/zen.exe",
        "-new-window",
        "https://a",
    ]
    assert new_window_command("C:/x/chrome.exe", "https://a")[1] == "--new-window"
    assert new_window_command("C:/x/msedge.exe", "https://a")[1] == "--new-window"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows port sharing rule")
def test_two_bridges_can_never_share_a_port(tmp_path: Path) -> None:
    first = SkyFallBlenderRpcServer(port=0, token_path=tmp_path / "t")
    try:
        with pytest.raises(OSError):
            SkyFallBlenderRpcServer(port=first.port, token_path=tmp_path / "t")
    finally:
        first.stop()
    probe = socket.socket()
    probe.close()
