"""The task agent's how-to for an app comes from a web search and reaches the first step."""

from __future__ import annotations

from pathlib import Path

from skyfall_brain.learned import AppGuidebook, guide_prompt
from skyfall_brain.task_pilot import KNOWLEDGE_HEADING, STEPS_HEADING, TaskPilot


def test_guide_prompt_asks_for_a_web_search_that_can_fall_back() -> None:
    text = guide_prompt("crop the image to a square", "Photoshop.exe", "Untitled-1")
    assert text.startswith("Search the web and answer")
    assert "crop the image to a square" in text and "Photoshop.exe" in text


def test_failed_guide_is_forgotten(tmp_path: Path) -> None:
    book = AppGuidebook(tmp_path / "apps.json")
    book.add_guide("app.exe", "crop it", "Image > Crop")
    assert book.guide("app.exe", "crop it") == "Image > Crop"
    book.drop_guide("app.exe", "crop it")
    assert book.guide("app.exe", "crop it") is None
    assert AppGuidebook(tmp_path / "apps.json").guide("app.exe", "crop it") is None


def test_knowledge_arriving_late_is_put_into_the_prompt() -> None:
    async def never(*_: object) -> object:
        raise AssertionError

    pilot = TaskPilot.__new__(TaskPilot)
    pilot.knowledge = ""
    prompt = f"RULES\n\nGOAL: crop\n\n{STEPS_HEADING}(none yet)"
    assert TaskPilot.refresh_knowledge(pilot, prompt) == prompt
    pilot.knowledge = "How to do this: press C for the Crop tool"
    once = TaskPilot.refresh_knowledge(pilot, prompt)
    assert once.index(KNOWLEDGE_HEADING) < once.index(STEPS_HEADING)
    assert "press C for the Crop tool" in once
    assert TaskPilot.refresh_knowledge(pilot, once) == once
