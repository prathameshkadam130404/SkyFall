"""SkyFall Mission Control state manager and CLI tracker.

Maintains atomic telemetry in D:\\SKYFALL\\ops\\mission_state.json so the user
can monitor overall completion, active work, failures & self-healing, plan
adherence/changes, QA subagent audits, disk-space isolation, Gemini token
routing, and upcoming user inputs via both CLI and web dashboard.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Literal, TypedDict, cast

OPS_DIR = Path(__file__).resolve().parent
STATE_FILE = OPS_DIR / "mission_state.json"

MilestoneStatus = Literal["pending", "in_progress", "done", "blocked", "skipped"]
SeverityLevel = Literal["low", "medium", "high", "critical"]


class DiskSnapshot(TypedDict):
    drive: str
    free_gb: float
    total_gb: float
    used_gb: float
    status: Literal["ok", "warning", "critical"]


class Milestone(TypedDict):
    id: str
    phase: str
    title: str
    progress_pct: int
    status: MilestoneStatus
    notes: str


class FailureRecord(TypedDict):
    id: str
    timestamp: str
    component: str
    severity: SeverityLevel
    error_summary: str
    resolution_strategy: str
    status: Literal["investigating", "resolved"]
    resolved_at: str | None


class PlanChangeRecord(TypedDict):
    id: str
    timestamp: str
    reason: str
    old_plan: str
    new_plan: str


class QaAuditRecord(TypedDict):
    id: str
    timestamp: str
    gate: str
    agent: str
    verdict: Literal["pass", "pass_with_fixes", "fail", "in_progress"]
    findings_count: int
    summary: str


class GeminiRoutingRule(TypedDict):
    tier: str
    model_id: str
    role: str
    token_strategy: str
    cost_tier: str


class UserInputItem(TypedDict):
    id: str
    phase: str
    title: str
    why_needed: str
    provided: bool
    required_now: bool


class CheckStatus(TypedDict):
    name: str
    status: Literal["pending", "passed", "failed"]
    last_run: str | None
    detail: str


class MissionState(TypedDict):
    project_name: str
    workspace_root: str
    updated_at: str
    overall_progress_pct: int
    current_phase: str
    current_task: str
    active_agent: str
    plan_status: Literal["ON_BASELINE_PLAN", "PLAN_ADJUSTED"]
    baseline_c_free_gb: float
    disks: list[DiskSnapshot]
    milestones: list[Milestone]
    failures: list[FailureRecord]
    plan_changes: list[PlanChangeRecord]
    qa_audits: list[QaAuditRecord]
    checks: list[CheckStatus]
    gemini_matrix: list[GeminiRoutingRule]
    user_inputs_needed: list[UserInputItem]


def _utc_now_iso() -> str:
    return dt.datetime.now(dt.UTC).astimezone().isoformat(timespec="seconds")


def sample_disks() -> list[DiskSnapshot]:
    """Sample real-time free/total space on C: and D: drives."""
    snapshots: list[DiskSnapshot] = []
    for drive in ("C:\\", "D:\\"):
        try:
            usage = shutil.disk_usage(drive)
            free_gb = round(usage.free / (1024**3), 2)
            total_gb = round(usage.total / (1024**3), 2)
            used_gb = round(usage.used / (1024**3), 2)
            status: Literal["ok", "warning", "critical"] = "ok"
            if drive.startswith("C:") and free_gb < 9.0:
                status = "critical"
            elif (drive.startswith("C:") and free_gb < 10.0) or (drive.startswith("D:") and free_gb < 5.0):
                status = "warning"
            snapshots.append(
                {
                    "drive": drive[:2],
                    "free_gb": free_gb,
                    "total_gb": total_gb,
                    "used_gb": used_gb,
                    "status": status,
                }
            )
        except OSError:
            snapshots.append(
                {
                    "drive": drive[:2],
                    "free_gb": 0.0,
                    "total_gb": 0.0,
                    "used_gb": 0.0,
                    "status": "critical",
                }
            )
    return snapshots


def _phase7_milestone() -> Milestone:
    """Track Gate 8 separately from the earlier HUD prototype."""
    return {
        "id": "p7-live",
        "phase": "Phase 7",
        "title": "SkyTag, grounding, live control and takeover safety",
        "progress_pct": 0,
        "status": "pending",
        "notes": "QA Gate 8 and operator acceptance",
    }


def default_state() -> MissionState:
    """Create the baseline initial state for SkyFall."""
    disks = sample_disks()
    c_free = next((d["free_gb"] for d in disks if d["drive"] == "C:"), 10.4)
    return {
        "project_name": "SkyFall",
        "workspace_root": "D:\\SKYFALL",
        "updated_at": _utc_now_iso(),
        "overall_progress_pct": 5,
        "current_phase": "Phase 1 & 2 Initialization",
        "current_task": (
            "Initializing D:\\SKYFALL workspace, Mission Control overlay, skills, and QA verifier"
        ),
        "active_agent": "Orchestrator",
        "plan_status": "ON_BASELINE_PLAN",
        "baseline_c_free_gb": c_free,
        "disks": disks,
        "milestones": [
            {
                "id": "p0-init",
                "phase": "Setup",
                "title": "D:\\ Isolation, Mission Control Overlay, Skills & QA Agent",
                "progress_pct": 50,
                "status": "in_progress",
                "notes": (
                    "Setting up D:\\SKYFALL\\.toolchain caches, ops dashboard, "
                    ".agents/skills, and code-qa-verifier."
                ),
            },
            {
                "id": "p1-proto",
                "phase": "Phase 1",
                "title": "Workspace Configs & Cross-Language IPC Protocol (skyfall-proto)",
                "progress_pct": 0,
                "status": "pending",
                "notes": (
                    "Cargo workspace, uv pyproject, skyfall.default.toml, MessagePack schema + parity tests."
                ),
            },
            {
                "id": "p2-capture",
                "phase": "Phase 2",
                "title": "Native Screen Capture & Dirty-Block Gate (skyfall-capture)",
                "progress_pct": 0,
                "status": "pending",
                "notes": (
                    "DXGI Desktop Duplication + Optimus adapter enumeration + "
                    "GDI BitBlt fallback + 16x16 luma filter."
                ),
            },
            {
                "id": "p2-input",
                "phase": "Phase 2",
                "title": "DPI-Aware Actuator & Hardware Takeover Hooks (skyfall-input)",
                "progress_pct": 0,
                "status": "pending",
                "notes": (
                    "Per-Monitor V2 SendInput, LLMHF_INJECTED mouse takeover, "
                    "double-Escape kill switch, Ctrl+Space hotkey."
                ),
            },
            {
                "id": "p2-uia",
                "phase": "Phase 2",
                "title": "Sub-5ms Windows UI Automation Inspector (skyfall-uia)",
                "progress_pct": 0,
                "status": "pending",
                "notes": (
                    "COM-guarded IUIAutomation tree walker with depth/node budget and fuzzy element matching."
                ),
            },
            {
                "id": "p2-overlay",
                "phase": "Phase 2",
                "title": "WDA_EXCLUDEFROMCAPTURE Click-Through Overlay (skyfall-overlay)",
                "progress_pct": 0,
                "status": "pending",
                "notes": "Transparent layered Win32/GDI HUD + annotations invisible to AI capture.",
            },
            {
                "id": "p2-daemon",
                "phase": "Phase 2",
                "title": "Authenticated Rust Daemon & Python Client Loopback (skyfall-daemon)",
                "progress_pct": 0,
                "status": "pending",
                "notes": (
                    "127.0.0.1:9477 MessagePack IPC, --self-test diagnostics, and Python asyncio client."
                ),
            },
            {
                "id": "p3-live",
                "phase": "Phase 3",
                "title": "Gemini Live API Streaming & Silero VAD Audio Barge-In",
                "progress_pct": 0,
                "status": "pending",
                "notes": "Queued for next sprint after Phase 1 & 2 verification.",
            },
            {
                "id": "p4-grounder",
                "phase": "Phase 4",
                "title": "Local RTX 4050 Vision Grounder (<3.5GB VRAM) & OAuth Planners",
                "progress_pct": 0,
                "status": "pending",
                "notes": (
                    "Queued: GUI-Actor-3B / ShowUI-2B + Codex CLI (ChatGPT Plus) & Claude Code (Claude Pro)."
                ),
            },
            {
                "id": "p5-hud",
                "phase": "Phase 5",
                "title": "Interactive User Control Pill & Sub-300ms Latency Benchmarking",
                "progress_pct": 0,
                "status": "pending",
                "notes": "Queued: End-to-end latency profiling & Tier-2 safety confirmation UI.",
            },
            _phase7_milestone(),
        ],
        "failures": [],
        "plan_changes": [],
        "qa_audits": [],
        "checks": [
            {"name": "cargo fmt --check", "status": "pending", "last_run": None, "detail": "Pending"},
            {
                "name": "cargo clippy -D warnings",
                "status": "pending",
                "last_run": None,
                "detail": "Pending",
            },
            {"name": "cargo test --workspace", "status": "pending", "last_run": None, "detail": "Pending"},
            {
                "name": "skyfall-daemon --self-test",
                "status": "pending",
                "last_run": None,
                "detail": "Pending",
            },
            {"name": "uv run ruff check", "status": "pending", "last_run": None, "detail": "Pending"},
            {"name": "uv run mypy --strict", "status": "pending", "last_run": None, "detail": "Pending"},
            {"name": "uv run pytest", "status": "pending", "last_run": None, "detail": "Pending"},
        ],
        "gemini_matrix": [
            {
                "tier": "Tier 1 — Real-Time Screen + Voice Stream",
                "model_id": "gemini-4-live",
                "role": (
                    "Primary duplex WebSocket stream (16 kHz PCM voice + "
                    "dirty-gated desktop frames + tool calls)"
                ),
                "token_strategy": (
                    "Gate frames via Rust 16x16 luma delta (<=1 FPS idle, 2-4 FPS burst); "
                    "use media_resolution='low' for navigation, 'medium' for UI state, "
                    "'high' only on cropped ROIs; VAD-gated mic upload."
                ),
                "cost_tier": "Google AI Studio Free Tier ($0)",
            },
            {
                "tier": "Tier 2 — Fast Safety Gate & UIA Filter",
                "model_id": "gemini-4-hydrogen (fallback: gemini-3.8-flash)",
                "role": (
                    "Stateless Tier-2 destructive-action verification, UIA JSON filtering, & OCR text cleanup"
                ),
                "token_strategy": (
                    "Send compact UIA accessibility JSON instead of raw images whenever "
                    "possible; keep static system/policy prefix >=4,096 tokens for "
                    "95% implicit context cache hit."
                ),
                "cost_tier": "Google AI Studio Free Tier ($0)",
            },
            {
                "tier": "Tier 3 — Deep Multi-Step Planner",
                "model_id": ("gemini-4-carbon / ChatGPT Plus (Codex OAuth) / Claude Pro (Claude Code OAuth)"),
                "role": (
                    "Complex task decomposition, PowerShell/script synthesis, "
                    "& recovery after >=2 grounding misses"
                ),
                "token_strategy": (
                    "Never called in the 100 ms hot loop; invoked asynchronously on "
                    "plan initialization or recovery only, with implicit prefix caching."
                ),
                "cost_tier": "$0 extra (Existing Subscriptions)",
            },
            {
                "tier": "Tier 0 — Local Hot-Path Grounding",
                "model_id": ("Win32 IUIAutomation + Local Q4 GUI-Actor-3B / ShowUI-2B (RTX 4050)"),
                "role": (
                    "Sub-5 ms accessibility element resolution; ~100 ms local GPU "
                    "fallback for custom canvases"
                ),
                "token_strategy": (
                    "0 cloud tokens consumed for ~80% of Windows/browser UI clicks "
                    "and canvas coordinate grounding."
                ),
                "cost_tier": "$0 (100% Local, <=3.5 GB VRAM)",
            },
        ],
        "user_inputs_needed": [
            {
                "id": "req-gemini-key",
                "phase": "Phase 3",
                "title": "Google AI Studio API Key (Free Tier)",
                "why_needed": (
                    "Required in Phase 3 to authenticate WebSocket sessions to "
                    "gemini-4-live and gemini-4-hydrogen without billing."
                ),
                "provided": False,
                "required_now": False,
            },
            {
                "id": "req-oauth-clis",
                "phase": "Phase 4",
                "title": "Verify Claude Code & Codex CLI OAuth Login",
                "why_needed": (
                    "Allows SkyFall's Tier-3 planner to invoke your Claude Pro and "
                    "ChatGPT Plus subscriptions via official CLI OAuth."
                ),
                "provided": False,
                "required_now": False,
            },
            {
                "id": "req-safety-prefs",
                "phase": "Phase 3",
                "title": "Confirm Protected Apps / Confirmation Policy",
                "why_needed": (
                    "Choose whether banking/terminal/delete actions always require "
                    "explicit click-to-approve in the overlay."
                ),
                "provided": False,
                "required_now": False,
            },
            {
                "id": "req-hotkey-pref",
                "phase": "Phase 2/3",
                "title": "Preferred Activation Hotkey (Default: Ctrl+Space)",
                "why_needed": (
                    "Mirrors OpenAI Skydive shortcut; let us know if Ctrl+Space "
                    "conflicts with IME/PowerToys on your system."
                ),
                "provided": False,
                "required_now": False,
            },
        ],
    }


def _recompute_overall(state: MissionState) -> None:
    """Compute overall completion with normalized milestone weights."""
    weights: dict[str, float] = {
        "p0-init": 0.08,
        "p1-proto": 0.14,
        "p2-capture": 0.10,
        "p2-input": 0.10,
        "p2-uia": 0.08,
        "p2-overlay": 0.10,
        "p2-daemon": 0.10,
        "p3-live": 0.10,
        "p4-grounder": 0.12,
        "p5-hud": 0.08,
        "p7-live": 0.12,
    }
    total = 0.0
    for m in state["milestones"]:
        w = weights.get(m["id"], 0.0)
        total += w * (max(0, min(100, m["progress_pct"])) / 100.0)
    state["overall_progress_pct"] = round(total * 100.0 / sum(weights.values()))


def load_state() -> MissionState:
    """Load mission state from disk, initializing if missing."""
    if not STATE_FILE.exists():
        state = default_state()
        save_state(state)
        return state
    raw = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    state = cast(MissionState, raw)
    if not any(m["id"] == "p7-live" for m in state["milestones"]):
        state["milestones"].append(_phase7_milestone())
    state["disks"] = sample_disks()
    return state


def save_state(state: MissionState) -> None:
    """Atomically persist mission_state.json inside D:\\SKYFALL\\ops."""
    OPS_DIR.mkdir(parents=True, exist_ok=True)
    state["updated_at"] = _utc_now_iso()
    state["disks"] = sample_disks()
    _recompute_overall(state)
    payload = json.dumps(state, indent=2, ensure_ascii=False)
    fd, tmp_path = tempfile.mkstemp(prefix=".mission_", suffix=".tmp", dir=str(OPS_DIR))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
        os.replace(tmp_path, STATE_FILE)
    except Exception:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
        raise


def render_cli_status(state: MissionState) -> str:
    """Render a clean terminal status summary."""
    lines: list[str] = []
    header = (
        f"=== SKYFALL MISSION CONTROL | Overall: {state['overall_progress_pct']}% "
        f"| Plan: {state['plan_status']} ==="
    )
    lines.append(header)
    lines.append(f"Phase:   {state['current_phase']}")
    lines.append(f"Doing:   {state['current_task']} [{state['active_agent']}]")
    disk_str = " | ".join(
        f"{d['drive']} {d['free_gb']}GB free ({d['status'].upper()})" for d in state["disks"]
    )
    lines.append(f"Disks:   {disk_str}")
    lines.append("")
    lines.append("Milestones:")
    for m in state["milestones"]:
        filled = int(m["progress_pct"] / 10)
        bar = "#" * filled + "-" * (10 - filled)
        lines.append(f"  [{bar}] {m['progress_pct']:3d}%  {m['id']:<12} ({m['status']:<11}) {m['title']}")
    open_failures = [f for f in state["failures"] if f["status"] != "resolved"]
    lines.append("")
    lines.append(f"Failures: {len(open_failures)} active / {len(state['failures'])} total logged")
    for f in state["failures"][-5:]:
        lines.append(f"  - [{f['status'].upper()}] {f['id']} ({f['component']}): {f['error_summary']}")
        lines.append(f"    Fix: {f['resolution_strategy']}")
    lines.append(f"QA Audits: {len(state['qa_audits'])} logged")
    for qa in state["qa_audits"][-3:]:
        lines.append(f"  - [{qa['verdict'].upper()}] {qa['gate']} by {qa['agent']}: {qa['summary']}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="SkyFall Mission Control CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init", help="Initialize mission_state.json if missing")
    sub.add_parser("status", help="Print current mission status")

    p_watch = sub.add_parser("watch", help="Live refreshing CLI tracker")
    p_watch.add_argument("--interval", type=float, default=1.5)

    p_task = sub.add_parser("set-task", help="Update current phase, task, and agent")
    p_task.add_argument("--phase", required=True)
    p_task.add_argument("--task", required=True)
    p_task.add_argument("--agent", default="Orchestrator")

    p_mile = sub.add_parser("update-milestone", help="Update a milestone percentage and status")
    p_mile.add_argument("--id", required=True)
    p_mile.add_argument("--progress", type=int, required=True)
    p_mile.add_argument(
        "--status",
        choices=["pending", "in_progress", "done", "blocked", "skipped"],
        required=True,
    )
    p_mile.add_argument("--notes")

    p_fail = sub.add_parser("log-failure", help="Log a failure and how it is being solved")
    p_fail.add_argument("--component", required=True)
    p_fail.add_argument("--severity", choices=["low", "medium", "high", "critical"], default="medium")
    p_fail.add_argument("--error", required=True)
    p_fail.add_argument("--resolution", required=True)
    p_fail.add_argument("--status", choices=["investigating", "resolved"], default="investigating")

    p_res = sub.add_parser("resolve-failure", help="Mark a logged failure as resolved")
    p_res.add_argument("--id", required=True)
    p_res.add_argument("--resolution")

    p_plan = sub.add_parser("log-plan-change", help="Record an explicit deviation from baseline")
    p_plan.add_argument("--reason", required=True)
    p_plan.add_argument("--old-plan", required=True)
    p_plan.add_argument("--new-plan", required=True)

    p_qa = sub.add_parser("log-qa", help="Record a QA subagent audit entry")
    p_qa.add_argument("--gate", required=True)
    p_qa.add_argument("--agent", default="code-qa-verifier")
    p_qa.add_argument(
        "--verdict",
        choices=["pass", "pass_with_fixes", "fail", "in_progress"],
        required=True,
    )
    p_qa.add_argument("--findings", type=int, default=0)
    p_qa.add_argument("--summary", required=True)

    p_chk = sub.add_parser("set-check", help="Record status of an automated verification check")
    p_chk.add_argument("--name", required=True)
    p_chk.add_argument("--status", choices=["pending", "passed", "failed"], required=True)
    p_chk.add_argument("--detail", required=True)

    p_inp = sub.add_parser("set-user-input", help="Mark a user readiness input item as provided")
    p_inp.add_argument("--id", required=True)
    p_inp.add_argument("--provided", choices=["true", "false"], required=True)

    args = parser.parse_args(argv)

    if args.cmd == "init":
        state = load_state()
        save_state(state)
        print(f"Initialized {STATE_FILE}")
        return 0

    if args.cmd == "status":
        print(render_cli_status(load_state()))
        return 0

    if args.cmd == "watch":
        try:
            while True:
                os.system("cls" if os.name == "nt" else "clear")
                print(render_cli_status(load_state()))
                time.sleep(max(0.5, float(args.interval)))
        except KeyboardInterrupt:
            return 0

    state = load_state()

    if args.cmd == "set-task":
        state["current_phase"] = str(args.phase)
        state["current_task"] = str(args.task)
        state["active_agent"] = str(args.agent)
        save_state(state)
        return 0

    if args.cmd == "update-milestone":
        matched = False
        for m in state["milestones"]:
            if m["id"] == args.id:
                m["progress_pct"] = max(0, min(100, int(args.progress)))
                m["status"] = cast(MilestoneStatus, args.status)
                if args.notes:
                    m["notes"] = str(args.notes)
                matched = True
                break
        if not matched:
            print(f"Unknown milestone id: {args.id}", file=sys.stderr)
            return 1
        save_state(state)
        return 0

    if args.cmd == "log-failure":
        fid = f"ERR-{len(state['failures']) + 1:03d}"
        status_val = cast(Literal["investigating", "resolved"], args.status)
        rec: FailureRecord = {
            "id": fid,
            "timestamp": _utc_now_iso(),
            "component": str(args.component),
            "severity": cast(SeverityLevel, args.severity),
            "error_summary": str(args.error),
            "resolution_strategy": str(args.resolution),
            "status": status_val,
            "resolved_at": _utc_now_iso() if status_val == "resolved" else None,
        }
        state["failures"].append(rec)
        save_state(state)
        print(fid)
        return 0

    if args.cmd == "resolve-failure":
        for f in state["failures"]:
            if f["id"] == args.id:
                f["status"] = "resolved"
                f["resolved_at"] = _utc_now_iso()
                if args.resolution:
                    f["resolution_strategy"] = str(args.resolution)
                save_state(state)
                return 0
        print(f"Unknown failure id: {args.id}", file=sys.stderr)
        return 1

    if args.cmd == "log-plan-change":
        pid = f"PLAN-{len(state['plan_changes']) + 1:03d}"
        state["plan_status"] = "PLAN_ADJUSTED"
        state["plan_changes"].append(
            {
                "id": pid,
                "timestamp": _utc_now_iso(),
                "reason": str(args.reason),
                "old_plan": str(args.old_plan),
                "new_plan": str(args.new_plan),
            }
        )
        save_state(state)
        return 0

    if args.cmd == "log-qa":
        qid = f"QA-{len(state['qa_audits']) + 1:03d}"
        state["qa_audits"].append(
            {
                "id": qid,
                "timestamp": _utc_now_iso(),
                "gate": str(args.gate),
                "agent": str(args.agent),
                "verdict": cast(
                    Literal["pass", "pass_with_fixes", "fail", "in_progress"],
                    args.verdict,
                ),
                "findings_count": int(args.findings),
                "summary": str(args.summary),
            }
        )
        save_state(state)
        return 0

    if args.cmd == "set-check":
        for chk in state["checks"]:
            if chk["name"] == args.name:
                chk["status"] = cast(Literal["pending", "passed", "failed"], args.status)
                chk["last_run"] = _utc_now_iso()
                chk["detail"] = str(args.detail)
                save_state(state)
                return 0
        state["checks"].append(
            {
                "name": str(args.name),
                "status": cast(Literal["pending", "passed", "failed"], args.status),
                "last_run": _utc_now_iso(),
                "detail": str(args.detail),
            }
        )
        save_state(state)
        return 0

    if args.cmd == "set-user-input":
        for item in state["user_inputs_needed"]:
            if item["id"] == args.id:
                item["provided"] = args.provided == "true"
                save_state(state)
                return 0
        print(f"Unknown user input id: {args.id}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
