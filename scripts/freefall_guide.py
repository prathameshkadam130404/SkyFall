"""Isolated Freefall v0.2.0 worker. One JPEG in memory, only display instructions out."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from importlib import import_module
from typing import Any

SOURCE = "D:/SKYFALL/.toolchain/freefall-0.2.0/src"


def upstream(module: str) -> Any:
    """Resolve modules with the upstream interpreter and its own pinned dependency tree."""
    return import_module("freefall." + module)


class Display:
    """A Freefall command sink without any input, shell, clipboard or OS backend."""

    def __init__(self) -> None:
        self.held = upstream("act.events").HeldState()
        self.killswitch = upstream("safety.killswitch").KillSwitch()
        self.marks: list[dict[str, Any]] = []

    def release_all(self) -> list[object]:
        return []

    async def execute(self, cmd: Any, frame: Any) -> Any:
        if cmd.verb not in upstream("commands").GUIDE_VERBS:
            raise ValueError("Guide received an action")
        if cmd.verb == "clear":
            self.marks.clear()
        elif (
            cmd.verb
            in {
                "circle",
                "point_at",
                "arrow",
                "box",
                "highlight",
                "label",
                "step",
                "text",
                "card",
                "answer",
                "ellipse",
                "line",
            }
            and len(self.marks) < 12
        ):
            self.marks.append({"kind": cmd.verb, "args": cmd.args})
        return upstream("act.executor").ExecResult(cmd, posted_t=0.0)


async def run() -> None:
    sys.path.insert(0, SOURCE)
    header = json.loads(sys.stdin.buffer.readline(32768))
    data = sys.stdin.buffer.read(8388609)
    if not data or len(data) > 8388608:
        raise ValueError("Invalid guide frame")
    loop = upstream("brain.loop")
    ring = upstream("capture.ring").FrameRing(1)
    ring.push(upstream("types").Frame(data, header["width"], header["height"], 0.0), seq=1)
    display = Display()
    fixture = sys.argv[1:] == ["--fixture"]
    if fixture:
        provider = upstream("providers.fake").FakeProvider(
            script=[
                'click 12 12\nopen "Notepad"\nanswer "Use Search."\npoint 40 18 "Search"\n'
                'box 25 10 50 22 "Input"\narrow 140 90 40 18\n'
            ]
        )
    else:
        os.environ["GEMINI_API_KEY"] = header.pop("key")
        cfg = upstream("config").Config(data_dir="D:/SKYFALL/.toolchain/tmp/guide")
        provider = upstream("providers").get_provider("gemini:" + header["model"], cfg)
    brain = loop.Brain(
        provider=provider,
        decider=None,
        ring=ring,
        executor=display,
        gate=upstream("safety.gate").SafetyGate(None),
        clock=upstream("clock").SessionClock(),
        printer=lambda _: None,
        config=loop.BrainConfig(
            guide=True,
            draw=True,
            draw_visible=False,
            platform="windows",
            app_client=True,
            dry_run=False,
            frames_per_turn=1,
            max_turns=2,
            max_tokens=480,
            max_seconds=22,
        ),
    )
    brain.hints.append("Use answer, point, box, arrow, circle or label. This display cannot draw freehand.")
    if header.get("previous"):
        brain.hints.append("Previous question and answer in this window: " + header["previous"][:640])
    result = await brain.run(header["question"])
    if result.status != "done":
        raise RuntimeError("Guide could not complete the request")
    if fixture and sum("refused: guide mode never acts" in line for line in brain.confirmed) != 2:
        raise RuntimeError("Guide did not refuse both test actions")
    timing = getattr(provider, "timing", None)
    usage = {
        k: v for k in ("input_tokens", "output_tokens") if isinstance(v := getattr(timing, k, None), int)
    }
    print(
        json.dumps(
            {
                "answer": " ".join(brain.said)[:440],
                "marks": display.marks,
                "turns": result.turns,
                "last_turn_usage": usage,
            },
            allow_nan=False,
        )
    )


if __name__ == "__main__":
    asyncio.run(run())
