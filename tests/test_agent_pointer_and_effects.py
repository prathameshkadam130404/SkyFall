"""Agent pointer and click route, declared step effects, world state for vague words, text
outlines that follow the lines, the Codex lane and action telemetry."""

from __future__ import annotations

import asyncio
import json
import math
from pathlib import Path
from typing import Any

import pytest

from skyfall_brain import telemetry
from skyfall_brain.orchestrator import _input_rung
from skyfall_brain.os_control import text_marks
from skyfall_brain.proto import (
    ActivateControlAction,
    ClickAction,
    ControlOperation,
    HotkeyToggleEvent,
    KeyChordAction,
    MouseButton,
    OcrWordBox,
    RectPx,
    ScrollAction,
    TypeTextAction,
    UiaNode,
    WindowControlAction,
    WindowInfo,
)
from skyfall_brain.providers.codex_lane import CodexReasoner, LaneReasoner, exec_command
from skyfall_brain.safety import effects
from skyfall_brain.safety.effects import Effect
from skyfall_brain.task_pilot import parse_decision
from skyfall_brain.world_state import WorldState
from test_phase7_live_orchestrator import Harness, make_config, wait_until


def _node(name: str, role: str = "Button") -> UiaNode:
    return UiaNode(
        id=1,
        name=name,
        automation_id="",
        control_type=role,
        bounds=RectPx(x=10, y=10, width=80, height=24),
        is_enabled=True,
    )


def _win(hwnd: int, process: str, title: str, *, front: bool = False) -> WindowInfo:
    return WindowInfo.model_validate(
        {
            "hwnd": hwnd,
            "title": title,
            "process_name": f"{process}.exe",
            "process_id": hwnd,
            "bounds": {"x": 0, "y": 0, "width": 800, "height": 600},
            "is_foreground": front,
            "is_minimized": False,
            "is_maximized": False,
            "class_name": "Window",
            "z_order": 0 if front else hwnd,
        }
    )


# --------------------------------------------------------------------------- click route


def test_each_input_names_the_route_it_takes() -> None:
    node = _node("Save")
    assert _input_rung(ActivateControlAction(node=node, process_id=1, x_norm=1, y_norm=1)) == "uia_pattern"
    assert (
        _input_rung(WindowControlAction(node=node, process_id=1, operation=ControlOperation.ACTIVATE))
        == "uia_pattern"
    )
    click = ClickAction(button=MouseButton.LEFT, count=1, x_norm=5, y_norm=5)
    assert _input_rung(click) == "real_pointer"
    assert _input_rung(click.model_copy(update={"borrow": True})) == "borrowed_pointer"
    scroll = ScrollAction(target_hwnd=1, process_id=1, delta_x=0, delta_y=-120, x_norm=1, y_norm=1)
    assert _input_rung(scroll) == "window_message"
    assert _input_rung(TypeTextAction(text="hi")) == "keyboard"


async def test_clicks_borrow_the_pointer_and_show_the_agent_pointer() -> None:
    async with Harness(config=make_config(countdown_s=0.05)) as h:
        await h.call_and_wait("c1", "click", target="Refresh")
        assert h.clicks() and all(c.borrow for c in h.clicks())


# --------------------------------------------------------------------------- effects


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Send", Effect.SEND),
        ("Place your order", Effect.PAY),
        ("Buy now", Effect.PAY),
        ("Accept all", Effect.AGREE),
        ("Delete forever", Effect.DELETE),
        ("Install", Effect.RUN),
        ("Reply", Effect.NONE),
        ("Sender", Effect.NONE),
        ("Remove background", Effect.NONE),
    ],
)
def test_the_target_itself_says_what_a_press_commits(name: str, expected: Effect) -> None:
    assert effects.from_node(_node(name)) is expected


def test_text_and_non_buttons_commit_nothing() -> None:
    assert effects.from_node(_node("Send", role="Text")) is Effect.NONE
    assert effects.from_action(TypeTextAction(text="send money now")) is Effect.NONE
    assert effects.from_action(KeyChordAction(keys=["SHIFT", "DELETE"])) is Effect.DELETE
    assert effects.from_action(KeyChordAction(keys=["ENTER"]), _node("Submit")) is Effect.SEND


def test_the_riskier_of_declared_and_observed_wins() -> None:
    assert effects.resolve(Effect.NONE, Effect.SEND) is Effect.SEND
    assert effects.resolve(Effect.PAY, Effect.NONE) is Effect.PAY
    assert effects.resolve(Effect.SEND, Effect.NONE, "Checkout - Shop") is Effect.PAY
    assert effects.parse("delete") is Effect.DELETE and effects.parse("bogus") is Effect.NONE
    assert not effects.needs_confirmation(Effect.MOVE)
    assert effects.needs_confirmation(Effect.SEND) and not effects.needs_physical(Effect.DELETE)
    assert effects.needs_physical(Effect.AGREE) and effects.needs_physical(Effect.PAY)


def test_the_task_agent_declares_an_effect_per_step() -> None:
    decision = parse_decision(
        '{"thought": "t", "status": "continue", "say": "Buying", '
        '"actions": [{"tool": "click", "args": {"ref": 4}, "effect": "PAY"}]}'
    )
    assert decision is not None
    assert decision.actions[0].args["effect"] == "pay"


async def test_a_paying_step_waits_for_a_physical_key_not_a_spoken_yes() -> None:
    async with Harness(config=make_config(countdown_s=0.05)) as h:
        await h.call("p1", "click", target="Refresh", effect="pay")
        await wait_until(lambda: h.orch._physical_only)
        await asyncio.sleep(0.3)
        assert h.clicks() == []
        assert not h.live.has_response("p1")
        await h.ipc.interrupts.put(HotkeyToggleEvent())
        await wait_until(lambda: h.live.has_response("p1"))
        assert h.live.response("p1")["ok"] is True
        assert len(h.clicks()) == 1


async def test_an_undeclared_harmless_click_asks_nothing() -> None:
    async with Harness(config=make_config(countdown_s=5.0)) as h:
        result = await h.call_and_wait("n1", "click", target="Refresh")
        assert result["ok"] is True
        assert h.orch._last_effect is Effect.NONE


# --------------------------------------------------------------------------- world state


def test_it_means_what_skyfall_just_opened_until_the_user_switches() -> None:
    world = WorldState()
    mail, notes = _win(1, "msedge", "Inbox"), _win(2, "notepad", "notes")
    world.observe_windows([mail.model_copy(update={"is_foreground": True}), notes])
    world.note_opened(notes)
    windows = [mail.model_copy(update={"is_foreground": True}), notes]
    assert world.refers_to("it", windows) == notes
    # The user then switches to another window themselves: "it" is now that one.
    later = [mail, notes, _win(3, "explorer", "Downloads", front=True)]
    world.observe_windows(later)
    assert world.refers_to("close it", later) is None  # not a bare pointing word
    assert world.refers_to("it", later) == later[2]


def test_the_other_one_is_the_window_in_front_before() -> None:
    world = WorldState()
    a, b = _win(1, "code", "main.py"), _win(2, "msedge", "Docs")
    world.observe_windows([a.model_copy(update={"is_foreground": True}), b])
    now = [a, b.model_copy(update={"is_foreground": True})]
    world.observe_windows(now)
    assert world.refers_to("the other one", now) == a
    assert world.refers_to("Docs", now) is None
    world.note_action("click", "Run", now[1], ok=True)
    block = world.block()
    assert "Recent windows" in block and "'Run'" in block and len(block) < 1400
    assert world.brief()["previous_window"].startswith("code")


# --------------------------------------------------------------------------- text outlines


def _words(lines: list[str], *, left: int = 100, top: int = 200) -> list[OcrWordBox]:
    out: list[OcrWordBox] = []
    for row, line in enumerate(lines):
        x = left
        for word in line.split():
            width = 9 * len(word)
            out.append(OcrWordBox(text=word, bounds=RectPx(x=x, y=top + row * 22, width=width, height=16)))
            x += width + 6
    return out


PAGE = [
    "Quarterly results were strong across",
    "every region and the team shipped",
    "three releases.",
    "",
    "",
    "Next steps include hiring two engineers",
    "and opening the Pune office.",
]


def test_a_named_phrase_is_found_across_a_line_break() -> None:
    words = _words(PAGE)
    found = text_marks.find_phrase(words, text_marks.phrase_words('"strong across every region"'))
    assert [w.text for w in found] == ["strong", "across", "every", "region"]
    lines = text_marks.line_extents(found)
    assert len(lines) == 2


def test_a_paragraph_stops_at_the_blank_gap() -> None:
    words = _words(PAGE)
    lines = text_marks.lines_for(words, "highlight this paragraph", (150, 205))
    assert len(lines) == 3
    later = text_marks.lines_for(words, "the paragraph starting with 'Next steps'", None)
    assert len(later) == 2 and later[0].top > lines[-1].bottom


def test_the_outline_wraps_each_line_closely() -> None:
    lines = text_marks.line_extents(_words(PAGE[:3]))
    path = text_marks.text_outline(lines, "key")
    xs, ys = [p[0] for p in path], [p[1] for p in path]
    longest = max(ln.right for ln in lines)
    assert min(xs) < lines[0].left and max(xs) > longest - 2
    assert min(ys) < lines[0].top and max(ys) > lines[-1].bottom
    # Hugs the short last line instead of boxing the whole block: the bottom-right is open.
    short_right = lines[-1].right
    assert not any(x > short_right + 20 and y > lines[-1].top + 4 for x, y in path)
    assert path == text_marks.text_outline(lines, "key")  # same text, same drawing
    assert math.dist(path[0], path[-1]) < 40  # loops back past its start like a pen


def test_outline_converts_to_desktop_coordinates() -> None:
    desktop = RectPx(x=-1920, y=0, width=3840, height=1080)
    norm = text_marks.to_norm([(-1920, 0), (1919, 1079), (5000, -5)], desktop)
    assert norm[0] == (0.0, 0.0) and norm[1] == (1000.0, 1000.0) and norm[2] == (1000.0, 0.0)


def test_only_text_like_targets_get_text_outlines() -> None:
    assert text_marks.text_target('the line "three releases"')
    assert text_marks.text_target("this paragraph")
    assert not text_marks.text_target("save button")


# --------------------------------------------------------------------------- Codex lane


def test_codex_reads_the_prompt_from_stdin_read_only() -> None:
    cmd = exec_command(
        "codex", image=Path("D:/x/look.jpg"), answer=Path("D:/x/a.txt"), model="", effort="low"
    )
    assert cmd[:3] == ["codex", "exec", "-"]
    assert cmd[cmd.index("--sandbox") + 1] == "read-only"
    assert cmd[cmd.index("-i") + 1].endswith("look.jpg")
    assert "model_reasoning_effort=low" in cmd


class _Think:
    def __init__(self, name: str, answer: str | None) -> None:
        self.last_model = ""
        self.last_ms = 0
        self.last_usage: dict[str, int] = {}
        self._name = name
        self._answer = answer
        self.calls = 0

    @property
    def available(self) -> bool:
        return True

    async def __call__(self, prompt: str, image_jpeg: bytes | None) -> str:
        self.calls += 1
        if self._answer is None:
            raise RuntimeError("not signed in")
        self.last_model = self._name
        self.last_ms = 5
        return self._answer


async def test_codex_answers_when_it_works_and_gemini_covers_when_it_fails() -> None:
    gemini = _Think("gemini-3.7-flash", "from gemini")
    lane = LaneReasoner(gemini, _Think("codex", "from codex"))
    assert lane.lane == "codex"
    assert await lane("p", None) == "from codex" and gemini.calls == 0
    broken = LaneReasoner(gemini, _Think("codex", None))
    assert await broken("p", None) == "from gemini"
    assert "Codex failed" in broken.last_model and broken.codex_failure == "not signed in"
    assert LaneReasoner(gemini, None).lane == "gemini"


async def test_codex_reasoner_cleans_up_its_files(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    seen: dict[str, Any] = {}

    async def fake_run(cmd: list[str], *, stdin_text: str, timeout_s: float) -> Any:
        seen["cmd"], seen["prompt"] = cmd, stdin_text
        Path(cmd[cmd.index("-o") + 1]).write_text('{"status": "done"}', encoding="utf-8")
        assert Path(cmd[cmd.index("-i") + 1]).read_bytes() == b"jpeg"

        class _Res:
            ok, text, error = True, "", ""

        return _Res()

    monkeypatch.setattr("skyfall_brain.providers.codex_lane.run_cli", fake_run)
    codex = CodexReasoner("codex", workdir=tmp_path)
    assert await codex("decide", b"jpeg") == '{"status": "done"}'
    assert seen["prompt"] == "decide" and list(tmp_path.iterdir()) == []
    assert codex.last_model == "codex"


# --------------------------------------------------------------------------- telemetry


def test_actions_are_logged_one_json_line_each() -> None:
    telemetry.record_action({"tool": "click", "rung": "uia_pattern", "ok": True})
    telemetry.record_action({"tool": "type_text", "rung": "keyboard", "ok": False})
    files = list(telemetry.TELEMETRY_DIR.glob("actions-*.jsonl"))
    rows = [json.loads(line) for line in files[0].read_text(encoding="utf-8").splitlines()]
    assert [r["rung"] for r in rows] == ["uia_pattern", "keyboard"] and "at" in rows[0]
