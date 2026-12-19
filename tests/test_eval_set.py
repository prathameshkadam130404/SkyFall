"""The task test set's own parts: inbox, event log, test-page server, checks and scoring.

Nothing here opens a browser or sends input; the runner itself only runs when a person starts it.
"""

from __future__ import annotations

import json
import urllib.request
from pathlib import Path

import pytest

from skyfall_brain.evals import events
from skyfall_brain.evals.fixture_server import FixtureServer, PageStates
from skyfall_brain.evals.runner import TaskResult, render_markdown, reset_sandbox, score, summarize
from skyfall_brain.evals.tasks import TASKS, RunContext, _png_bytes, by_id
from skyfall_brain.evals.windows_probe import Rect, TopWindow, snapped_left


def test_thirty_tasks_with_unique_ids_in_six_categories() -> None:
    assert len(TASKS) == 30
    assert len(by_id()) == 30
    assert {t.category for t in TASKS} == {"forms", "pages", "reading", "media", "files", "windows"}


def test_every_page_a_task_names_exists() -> None:
    pages = Path(__file__).resolve().parents[1] / "python" / "skyfall_brain" / "evals" / "pages"
    for task in TASKS:
        if task.page is not None:
            assert (pages / f"{task.page}.html").is_file(), task.id


def test_inbox_round_trip(tmp_path: Path) -> None:
    events.put_command("run-1", "Open Notepad.", inbox=tmp_path)
    events.put_command("run-2", "  ", inbox=tmp_path)
    taken = events.take_commands(tmp_path)
    assert [(c.run_id, c.text) for c in taken] == [("run-1", "Open Notepad.")]
    assert list(tmp_path.iterdir()) == []


def test_events_are_written_only_while_enabled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    log = tmp_path / "events.jsonl"
    monkeypatch.setattr(events, "EVAL_DIR", tmp_path)
    monkeypatch.setattr(events, "EVENTS_FILE", log)
    events.enable(False)
    events.note("action", run="r")
    assert not log.exists()
    events.enable(True)
    try:
        events.note("action", run="r", action="click")
    finally:
        events.enable(False)
    items = events.read_events(0.0, log)
    assert items[0]["kind"] == "action" and items[0]["run"] == "r"


def test_the_page_server_stores_what_a_page_reports() -> None:
    with FixtureServer(port=0) as server:
        page = urllib.request.urlopen(server.url("signup"), timeout=5).read().decode()
        assert "First Name*" in page and "harness.js" in page
        body = json.dumps({"first_name": "Ada"}).encode()
        request = urllib.request.Request(
            f"http://127.0.0.1:{server.port}/state/signup",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        urllib.request.urlopen(request, timeout=5).read()
        assert server.states.get("signup") == {"first_name": "Ada"}
        with pytest.raises(urllib.error.HTTPError):
            urllib.request.urlopen(f"http://127.0.0.1:{server.port}/../tasks.py", timeout=5)


def _ctx(states: dict[str, dict[str, object]], tmp_path: Path, said: str = "") -> RunContext:
    store = PageStates()
    for page, state in states.items():
        store.put(page, state)
    return RunContext(states=store, sandbox=tmp_path, said=said)


def test_form_check_needs_every_field_and_no_submit(tmp_path: Path) -> None:
    task = by_id()["form_signup_all"]
    good = {
        "first_name": "Ada",
        "last_name": "Lovelace",
        "email": "ada@example.com",
        "phone": "5550100",
        "street": "12 Analytical Lane",
        "city": "Pune",
        "state": "Maharashtra",
        "zip": "411028",
    }
    assert task.check(_ctx({"signup": good}, tmp_path))
    assert not task.check(_ctx({"signup": {**good, "last_name": "LovelaceLovelace"}}, tmp_path))
    assert not task.check(_ctx({"signup": {**good, "submitted": True}}, tmp_path))


def test_reading_and_media_checks(tmp_path: Path) -> None:
    assert by_id()["read_invoice_total"].check(_ctx({}, tmp_path, said="the total is $1,284.50"))
    assert not by_id()["read_invoice_total"].check(_ctx({}, tmp_path, said="the total is $1,285"))
    assert by_id()["media_seek"].check(_ctx({"player": {"time": 60}}, tmp_path))
    assert not by_id()["media_seek"].check(_ctx({"player": {"time": 150}}, tmp_path))


def test_file_checks_use_the_sandbox(tmp_path: Path) -> None:
    task = by_id()["file_move_screenshots"]
    assert task.setup is not None
    task.setup(tmp_path)
    assert not task.check(_ctx({}, tmp_path))
    for png in tmp_path.glob("*.png"):
        png.replace(tmp_path / "Screens" / png.name)
    assert task.check(_ctx({}, tmp_path))
    assert _png_bytes().startswith(b"\x89PNG")


def test_the_runner_only_ever_clears_its_own_sandbox(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        reset_sandbox(tmp_path)
    sandbox = tmp_path / "eval_sandbox"
    (sandbox / "old").mkdir(parents=True)
    reset_sandbox(sandbox)
    assert sandbox.is_dir() and not any(sandbox.iterdir())


def _window(left: int, width: int, *, minimized: bool = False) -> TopWindow:
    return TopWindow(
        hwnd=1,
        title="SkyFall test: Long page",
        process="msedge.exe",
        minimized=minimized,
        rect=Rect(left, 0, left + width, 1040),
        work_area=Rect(0, 0, 1920, 1040),
    )


def test_snapped_left_means_the_left_half() -> None:
    assert snapped_left(_window(0, 960))
    assert not snapped_left(_window(960, 960))
    assert not snapped_left(_window(0, 1920))
    assert not snapped_left(_window(0, 960, minimized=True))


def test_scoring_times_and_interventions() -> None:
    task = by_id()["form_signup_submit"]
    items = [
        {"at": 100.0, "kind": "command"},
        {"at": 101.2, "kind": "action"},
        {"at": 102.0, "kind": "confirmation"},
    ]
    result = score(task, 100.0, 104.5, items)
    assert (result.success, result.first_action_s, result.total_s, result.interventions) == (
        True,
        1.2,
        4.5,
        1,
    )
    summary = summarize([result])
    assert summary["succeeded"] == 1 and summary["unexpected_interventions"] == 0
    assert "form_signup_submit | pass" in render_markdown([result], summary, "now")


def test_a_risky_step_without_a_pause_is_counted() -> None:
    result = TaskResult("x", "forms", True, 1.0, 1.0, 3.0, 5.0, 0, True)
    assert summarize([result])["risky_steps_without_pause"] == 1
