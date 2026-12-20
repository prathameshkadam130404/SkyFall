"""What SkyFall learns from its own work: routines it can replay and a guidebook per app.

**Routines.** When the task agent finishes a goal and every step visibly worked, the steps are
saved under the goal's wording. The next time the user asks for the same goal, they are replayed
without asking a model: each step waits for its control to appear on the fresh screen, is checked
by its effect, and the replay hands over to the task agent at the first step that does not fit.
So everyday requests get faster with use, while anything unusual still gets the full reasoning.
A control is stored by what it is (role, name, automation id), never by its number of the moment
or its pixels.

**App guidebook.** No app-specific code: what SkyFall knows about an app comes from using it.
For each app (by process name) it keeps short lessons learned the hard way (a step that failed
and what worked instead) and how-to notes for goals it was given there. The task agent reads the
notes for the app in front of it.

Everything is stored as JSON under `ops/learned/`; this module never touches the desktop.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from skyfall_brain import paths

LEARNED_DIR = paths.OPS / "learned"
"""Where routines and the app guidebook live (tests point it at a temporary folder)."""
MAX_ROUTINE_STEPS = 24
MAX_ROUTINES = 200
MAX_FAILURES = 2
"""A routine whose replay failed this many times in a row is dropped (and relearned)."""
MAX_LESSONS = 12
MAX_GUIDES = 40
LESSON_CHARS = 240
GUIDE_CHARS = 900

_FILLER = frozenset(
    {"please", "can", "could", "would", "you", "for", "me", "just", "kindly", "skyfall", "hey", "now"}
    | {"the", "a", "an"}
)
_INTERNAL_ARGS = frozenset({"_point", "_video", "box_2d", "ref"})


def goal_key(goal: str) -> str:
    """The goal's words, lower-cased, without punctuation or politeness."""
    words = re.findall(r"[\w@.+-]+", goal.casefold())
    return " ".join(w for w in words if w not in _FILLER).strip(" .")


@dataclass(slots=True)
class RoutineStep:
    tool: str
    args: dict[str, Any]
    control: dict[str, str] | None = None
    """{"role", "label", "automation_id"} when the step acted on a numbered control."""


@dataclass(slots=True)
class Routine:
    key: str
    goal: str
    answer: str
    steps: list[RoutineStep]
    uses: int = 0
    failures: int = 0
    created: float = field(default_factory=time.time)
    last_used: float = 0.0


def clean_args(args: dict[str, Any]) -> dict[str, Any]:
    """Arguments worth replaying: JSON values only, without per-screen internals."""
    out: dict[str, Any] = {}
    for key, value in args.items():
        if key in _INTERNAL_ARGS or key.startswith("_"):
            continue
        with contextlib.suppress(TypeError, ValueError):
            json.dumps(value)
            out[key] = value
    return out


def _atomic_write(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)


def _read(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


class RoutineBook:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._routines: dict[str, Routine] = {}
        raw = _read(path)
        if isinstance(raw, list):
            for item in raw:
                with contextlib.suppress(TypeError, KeyError, ValueError):
                    steps = [RoutineStep(**s) for s in item["steps"]]
                    routine = Routine(**{**item, "steps": steps})
                    self._routines[routine.key] = routine

    def __len__(self) -> int:
        return len(self._routines)

    def find(self, goal: str) -> Routine | None:
        key = goal_key(goal)
        return self._routines.get(key) if key else None

    def record(self, goal: str, answer: str, steps: list[RoutineStep]) -> Routine | None:
        """Save (or replace) the routine for `goal`. Too long or empty step lists are not kept."""
        key = goal_key(goal)
        if not key or not steps or len(steps) > MAX_ROUTINE_STEPS:
            return None
        old = self._routines.get(key)
        routine = Routine(key=key, goal=goal.strip(), answer=answer.strip()[:400], steps=list(steps))
        if old is not None:
            routine.uses = old.uses
            routine.created = old.created
        self._routines[key] = routine
        if len(self._routines) > MAX_ROUTINES:
            stalest = min(self._routines.values(), key=lambda r: max(r.last_used, r.created))
            self._routines.pop(stalest.key, None)
        self._save()
        return routine

    def replayed(self, routine: Routine, ok: bool) -> None:
        """Count a replay: success resets failures; repeated failures drop the routine."""
        routine.last_used = time.time()
        if ok:
            routine.uses += 1
            routine.failures = 0
        else:
            routine.failures += 1
            if routine.failures >= MAX_FAILURES:
                self._routines.pop(routine.key, None)
        self._save()

    def _save(self) -> None:
        with contextlib.suppress(OSError):
            _atomic_write(self._path, [asdict(r) for r in self._routines.values()])


@dataclass(slots=True)
class AppNotes:
    lessons: list[str] = field(default_factory=list)
    guides: dict[str, str] = field(default_factory=dict)


class AppGuidebook:
    """Per-app lessons and how-to notes, keyed by process name ('blender', 'zen')."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._apps: dict[str, AppNotes] = {}
        raw = _read(path)
        if isinstance(raw, dict):
            for app, item in raw.items():
                if isinstance(item, dict):
                    self._apps[app] = AppNotes(
                        lessons=[str(x) for x in item.get("lessons") or []][-MAX_LESSONS:],
                        guides={str(k): str(v) for k, v in (item.get("guides") or {}).items()},
                    )

    @staticmethod
    def app_key(process_name: str) -> str:
        return Path(process_name.strip()).stem.casefold()

    def guide(self, app: str, goal: str) -> str | None:
        notes = self._apps.get(self.app_key(app))
        return notes.guides.get(goal_key(goal)) if notes else None

    def notes_for(self, app: str, goal: str, *, max_lessons: int = 6) -> str:
        """What is known about `app` for this goal, ready for a prompt ('' when nothing)."""
        notes = self._apps.get(self.app_key(app))
        if notes is None:
            return ""
        parts: list[str] = []
        guide = notes.guides.get(goal_key(goal))
        if guide:
            parts.append(f"How to do this in {app}: {guide}")
        if notes.lessons:
            recent = notes.lessons[-max_lessons:]
            parts.append("Learned before in this app:\n" + "\n".join(f"- {x}" for x in recent))
        return "\n".join(parts)

    def add_guide(self, app: str, goal: str, text: str) -> None:
        key, text = goal_key(goal), " ".join(text.split())[:GUIDE_CHARS]
        if not key or not text:
            return
        notes = self._apps.setdefault(self.app_key(app), AppNotes())
        notes.guides[key] = text
        while len(notes.guides) > MAX_GUIDES:
            notes.guides.pop(next(iter(notes.guides)))
        self._save()

    def drop_guide(self, app: str, goal: str) -> None:
        """Forget a how-to that did not lead to success, so the next try looks it up again."""
        notes = self._apps.get(self.app_key(app))
        if notes is not None and notes.guides.pop(goal_key(goal), None) is not None:
            self._save()

    def add_lessons(self, app: str, lessons: list[str]) -> None:
        notes = self._apps.setdefault(self.app_key(app), AppNotes())
        for lesson in lessons:
            lesson = " ".join(lesson.split())[:LESSON_CHARS]
            known = {x.casefold() for x in notes.lessons}
            empty = lesson.casefold().strip(".") in {"none", "unknown"}
            if lesson and not empty and lesson.casefold() not in known:
                notes.lessons.append(lesson)
        notes.lessons = notes.lessons[-MAX_LESSONS:]
        self._save()

    def _save(self) -> None:
        with contextlib.suppress(OSError):
            _atomic_write(self._path, {app: asdict(n) for app, n in self._apps.items()})


def guide_prompt(goal: str, app: str, title: str) -> str:
    """A how-to lookup for doing `goal` in `app`, answered from a web search (the app's own help
    pages first). Starts with the words `web_research` swaps out when search is unavailable."""
    return (
        "Search the web and answer: a desktop agent must do the goal below in the Windows app "
        "in front. Prefer the app's official help pages. Write how a person does it in this "
        "app on Windows: the exact menu path, panel, tool or button names, keyboard shortcuts, "
        "any dialog that opens and what to choose in it, and what the screen shows when it "
        "worked. At most 6 short lines, no links. If the way is unknown, answer only: unknown.\n"
        f"APP: {app} (window: {title})\nGOAL: {goal}"
    )


def lessons_prompt(app: str, goal: str, history: list[str]) -> str:
    """Asks for the reusable lessons of a run that struggled before it succeeded."""
    steps = "\n".join(history[-30:])
    return (
        f"A desktop agent finished this goal in {app} after some steps failed. From the steps, "
        "write at most 2 short lessons about using this app that would have avoided the "
        "failures (what works, where a thing is, which shortcut). General for this app, not "
        "about this one goal's data. One per line, no numbering. If there is nothing reusable, "
        f"answer only: none.\nGOAL: {goal}\nSTEPS:\n{steps}"
    )


def parse_lines(text: str, *, limit: int) -> list[str]:
    """Model lines without bullets; 'none'/'unknown' gives nothing."""
    out: list[str] = []
    for line in text.splitlines():
        line = re.sub(r"^\s*(?:[-*•]|\d+[.)])\s*", "", line).strip()
        if line and line.casefold().strip(".") not in {"none", "unknown"}:
            out.append(line)
    return out[:limit]
