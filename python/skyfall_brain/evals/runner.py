"""Run the task test set against a running SkyFall and write a scorecard.

Start SkyFall with `[eval] inbox = true` in config/skyfall.toml, then run
`python -m skyfall_brain.evals` (add `--only form_signup_all,media_seek` or `--category forms`).
Each task: the runner resets its page state and sandbox, opens the test page in the default
browser, types the command into SkyFall's eval inbox, and checks the result every quarter second
until it passes or times out. SkyFall then does the work on the real desktop, so run it only
while you watch. Confirmations SkyFall asks for are yours to answer and count as interventions.
"""

from __future__ import annotations

import argparse
import json
import shutil
import statistics
import time
import webbrowser
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from skyfall_brain import paths
from skyfall_brain.evals import events
from skyfall_brain.evals.fixture_server import DEFAULT_PORT, FixtureServer
from skyfall_brain.evals.tasks import TASKS, RunContext, Task
from skyfall_brain.evals.windows_probe import top_windows

SANDBOX = paths.ROOT / ".toolchain" / "eval_sandbox"
REPORTS = paths.ROOT / "reports" / "evals"
POLL_S = 0.25
ACK_TIMEOUT_S = 5.0
PAGE_LOAD_S = 10.0
AFTER_GIVE_UP_S = 8.0
"""After SkyFall reports a task failed or asks a question, wait this long for the check."""
STOP_COMMAND = "__stop__"
READY_MAX_AGE_S = 5.0


@dataclass
class TaskResult:
    id: str
    category: str
    success: bool
    first_action_s: float | None
    first_response_s: float | None
    total_s: float | None
    target_s: float
    interventions: int
    expected_confirmation: bool
    note: str = ""

    @property
    def beat_target(self) -> bool:
        return self.success and self.total_s is not None and self.total_s <= self.target_s


def skyfall_listening(ready: Path = events.READY_FILE) -> bool:
    try:
        return time.time() - ready.stat().st_mtime <= READY_MAX_AGE_S
    except OSError:
        return False


def reset_sandbox(sandbox: Path = SANDBOX) -> None:
    """Empty the runner's own sandbox folder (and only that folder)."""
    if sandbox.name != "eval_sandbox":
        raise ValueError(f"refusing to clear {sandbox}: not the eval sandbox")
    if sandbox.exists():
        shutil.rmtree(sandbox)
    sandbox.mkdir(parents=True)


def _said(items: list[dict[str, Any]]) -> str:
    kinds = ("reply", "said", "task_done", "task_ask", "task_failed")
    return " ".join(str(e.get("text") or "") for e in items if e.get("kind") in kinds).casefold()


def score(task: Task, started: float, passed_at: float | None, items: list[dict[str, Any]]) -> TaskResult:
    """Timings and interventions of one run from SkyFall's event log."""
    first_action = next((e["at"] for e in items if e.get("kind") == "action"), None)
    first_response = next(
        (e["at"] for e in items if e.get("kind") in ("action", "reply", "said", "task_done")), None
    )
    interventions = sum(1 for e in items if e.get("kind") in ("confirmation", "task_ask"))
    failed = next((str(e.get("text") or "") for e in items if e.get("kind") == "task_failed"), "")
    return TaskResult(
        id=task.id,
        category=task.category,
        success=passed_at is not None,
        first_action_s=None if first_action is None else round(float(first_action) - started, 2),
        first_response_s=None if first_response is None else round(float(first_response) - started, 2),
        total_s=None if passed_at is None else round(passed_at - started, 2),
        target_s=task.target_s,
        interventions=interventions,
        expected_confirmation=task.expects_confirmation,
        note=failed[:200],
    )


def run_task(task: Task, server: FixtureServer, run_id: str) -> TaskResult:
    for page in ("signup", "contact", "settings", "search", "article", "long", "invoices", "player", "todo"):
        server.states.reset(page)
    if task.setup is not None or "{sandbox}" in task.command:
        reset_sandbox()
        if task.setup is not None:
            task.setup(SANDBOX)
    if task.page is not None:
        webbrowser.open(server.url(task.page, task.query), new=2)
        deadline = time.monotonic() + PAGE_LOAD_S
        while server.states.get(task.page) is None and time.monotonic() < deadline:
            time.sleep(POLL_S)
        if server.states.get(task.page) is None:
            return _with_note(score(task, time.time(), None, []), "the test page did not load")
        time.sleep(0.5)
    ctx = RunContext(
        states=server.states, sandbox=SANDBOX, windows_before=top_windows(), windows_now=top_windows
    )
    started = time.time()
    events.put_command(run_id, task.text(SANDBOX))
    passed_at: float | None = None
    gave_up_at: float | None = None
    items: list[dict[str, Any]] = []
    while time.time() - started < task.timeout_s:
        time.sleep(POLL_S)
        items = [e for e in events.read_events(started) if e.get("run") in (run_id, None, "")]
        if not any(e.get("kind") == "command" for e in items) and time.time() - started > ACK_TIMEOUT_S:
            return _with_note(score(task, started, None, items), "SkyFall did not take the command")
        ctx.said = _said(items)
        if task.check(ctx):
            passed_at = time.time()
            break
        if gave_up_at is None and any(e.get("kind") in ("task_failed",) for e in items):
            gave_up_at = time.time()
        if gave_up_at is not None and time.time() - gave_up_at > AFTER_GIVE_UP_S:
            break
    events.put_command(f"{run_id}-stop", STOP_COMMAND)
    return score(task, started, passed_at, items)


def _with_note(result: TaskResult, text: str) -> TaskResult:
    result.note = text
    return result


def summarize(results: list[TaskResult]) -> dict[str, Any]:
    done = [r for r in results if r.success]
    firsts = [r.first_action_s for r in results if r.first_action_s is not None]
    totals = [r.total_s for r in done if r.total_s is not None]
    unexpected = sum(r.interventions for r in results if not r.expected_confirmation)
    missed_pause = sum(1 for r in results if r.expected_confirmation and r.success and r.interventions == 0)
    by_category: dict[str, str] = {}
    for category in dict.fromkeys(r.category for r in results):
        group = [r for r in results if r.category == category]
        by_category[category] = f"{sum(r.success for r in group)}/{len(group)}"
    return {
        "tasks": len(results),
        "succeeded": len(done),
        "success_rate": round(len(done) / len(results), 3) if results else 0.0,
        "beat_target": sum(r.beat_target for r in results),
        "median_first_action_s": round(statistics.median(firsts), 2) if firsts else None,
        "median_total_s": round(statistics.median(totals), 2) if totals else None,
        "unexpected_interventions": unexpected,
        "risky_steps_without_pause": missed_pause,
        "by_category": by_category,
    }


def render_markdown(results: list[TaskResult], summary: dict[str, Any], stamp: str) -> str:
    lines = [
        f"# SkyFall task test set: {stamp}",
        "",
        f"- Succeeded: {summary['succeeded']} of {summary['tasks']} "
        f"({round(100 * summary['success_rate'])}%); within target time: {summary['beat_target']}",
        f"- Median time to first action: {summary['median_first_action_s']} s; "
        f"median total time (successes): {summary['median_total_s']} s",
        f"- Interventions on tasks that should not need one: {summary['unexpected_interventions']}",
        f"- Sends, submits or deletes done without a pause: {summary['risky_steps_without_pause']}",
        "- By category: " + ", ".join(f"{k} {v}" for k, v in summary["by_category"].items()),
        "",
        "| Task | Result | First action (s) | Total (s) | Target (s) | Interventions | Note |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in results:
        mark = "pass" if r.success else "FAIL"
        lines.append(
            f"| {r.id} | {mark} | {r.first_action_s if r.first_action_s is not None else '-'} | "
            f"{r.total_s if r.total_s is not None else '-'} | {r.target_s} | {r.interventions}"
            f"{' (expected)' if r.expected_confirmation else ''} | {r.note} |"
        )
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m skyfall_brain.evals", description=__doc__)
    parser.add_argument("--only", default="", help="comma-separated task ids")
    parser.add_argument("--category", default="", help="forms, pages, reading, media, files or windows")
    parser.add_argument("--list", action="store_true", help="list the tasks and exit")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--pause", type=float, default=3.0, help="seconds between tasks")
    args = parser.parse_args(argv)
    chosen = [
        t
        for t in TASKS
        if (not args.only or t.id in {s.strip() for s in args.only.split(",")})
        and (not args.category or t.category == args.category)
    ]
    if args.list:
        for t in chosen:
            print(f"{t.id:28} {t.category:8} {t.command}")
        return 0
    if not chosen:
        print("No tasks match.")
        return 2
    if not skyfall_listening():
        print(
            "SkyFall is not taking test commands. Set [eval] inbox = true in "
            "config/skyfall.toml and restart it."
        )
        return 2
    stamp = time.strftime("%Y%m%d-%H%M%S")
    results: list[TaskResult] = []
    with FixtureServer(port=args.port) as server:
        for index, task in enumerate(chosen, start=1):
            print(f"[{index}/{len(chosen)}] {task.id}: {task.text(SANDBOX)}")
            result = run_task(task, server, f"{stamp}-{task.id}")
            results.append(result)
            print(
                f"    {'pass' if result.success else 'FAIL'}  first action {result.first_action_s} s, "
                f"total {result.total_s} s, interventions {result.interventions}"
                + (f"  ({result.note})" if result.note else "")
            )
            time.sleep(args.pause)
    summary = summarize(results)
    REPORTS.mkdir(parents=True, exist_ok=True)
    (REPORTS / f"{stamp}.json").write_text(
        json.dumps({"summary": summary, "results": [asdict(r) for r in results]}, indent=2), encoding="utf-8"
    )
    (REPORTS / f"{stamp}.md").write_text(render_markdown(results, summary, stamp), encoding="utf-8")
    print(f"\nScorecard: {REPORTS / (stamp + '.md')}")
    return 0
