"""Duplicate-action loop guard for Live tool calls (Phase 7, spec §3.3).

The Live model sometimes re-issues an action it has already completed, for example after
seeing a fresh frame or after a reconnect. `ActionLoopGuard` remembers every mutating tool
call that succeeded for the current user utterance. An identical call (same name and the same
canonical arguments) arriving within `window_s` is answered with `already_executed` instead
of touching the desktop again.

A new utterance starts with the first input transcript after a completed turn, or when the
user submits typed text in the panel.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

DEFAULT_WINDOW_S: float = 4.0

# Where the model guesses a target is drawn; two calls on the same target are the same action
# even when the guessed box differs.
HINT_ARGS: frozenset[str] = frozenset({"box_2d"})

ALREADY_EXECUTED_INSTRUCTION = (
    "This exact action already completed for the current request. Do not repeat it; reply briefly."
)


def canonical_json(args: Mapping[str, Any]) -> str:
    """Serialize tool arguments deterministically (sorted keys, compact separators)."""
    return json.dumps(dict(args), sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def is_read_only_tool(name: str, args: Mapping[str, Any]) -> bool:
    """Return True for tools that never mutate desktop input state (exempt from the guard)."""
    if name in ("set_panel_style", "reply", "do_task"):
        return True
    if name == "manage_app":
        raw_op = args.get("operation")
        return raw_op is not None and str(raw_op).strip().lower() in {"list", "list_tabs", "inspect"}
    return False


@dataclass(frozen=True, slots=True)
class _SuccessRecord:
    utterance_id: int
    at: float


class ActionLoopGuard:
    """Blocks repeated identical mutating tool calls within one user utterance."""

    def __init__(
        self,
        *,
        window_s: float = DEFAULT_WINDOW_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._window_s = max(0.0, window_s)
        self._clock = clock
        self._utterance_id = 0
        self._awaiting_new_utterance = True
        self._pending: set[tuple[str, str]] = set()
        self._succeeded: dict[tuple[str, str], _SuccessRecord] = {}

    @property
    def utterance_id(self) -> int:
        return self._utterance_id

    @property
    def window_s(self) -> float:
        return self._window_s

    def new_utterance(self) -> int:
        """Force a new utterance (typed panel input) and return its id."""
        self._utterance_id += 1
        self._awaiting_new_utterance = False
        self._succeeded.clear()
        self._pending.clear()
        return self._utterance_id

    def note_input_transcript(self) -> bool:
        """Record an input transcript chunk; returns True if it started a new utterance."""
        if not self._awaiting_new_utterance:
            return False
        self.new_utterance()
        return True

    def note_turn_complete(self) -> None:
        """The model finished its turn: the next input transcript begins a new utterance."""
        self._awaiting_new_utterance = True

    @staticmethod
    def call_key(name: str, args: Mapping[str, Any]) -> tuple[str, str]:
        return (name, canonical_json({k: v for k, v in args.items() if k not in HINT_ARGS}))

    @staticmethod
    def submits(name: str, args: Mapping[str, Any]) -> bool:
        """Text typed and then submitted with Enter (a message, a post, a form, a command)."""
        return name == "type_text" and bool(args.get("press_enter")) and bool(str(args.get("text") or ""))

    @staticmethod
    def submit_key(args: Mapping[str, Any]) -> tuple[str, str]:
        """What a submission is: its text and its window. Not where the field was guessed."""
        text = " ".join(str(args.get("text") or "").split()).casefold()
        return ("submit", f"{text}\x00{str(args.get('window_query') or '').casefold()}")

    def check(self, name: str, args: Mapping[str, Any]) -> dict[str, Any] | None:
        """Return the `already_executed` response for a duplicate call, otherwise None."""
        if is_read_only_tool(name, args):
            return None
        if self.call_key(name, args) in self._pending:
            return {
                "ok": False,
                "blocked": True,
                "outcome": "pending",
                "reason": "Previous action may have taken effect. Recheck it without resubmitting.",
            }
        if self.submits(name, args):
            # Submitting the same text twice for one request is never intended, however long
            # the steps in between took.
            done = self._succeeded.get(self.submit_key(args))
            if done is not None and done.utterance_id == self._utterance_id:
                return {"ok": True, "already_executed": True, "instruction": ALREADY_EXECUTED_INSTRUCTION}
        record = self._succeeded.get(self.call_key(name, args))
        if record is None or record.utterance_id != self._utterance_id:
            return None
        if (self._clock() - record.at) > self._window_s:
            return None
        return {"ok": True, "already_executed": True, "instruction": ALREADY_EXECUTED_INSTRUCTION}

    def record_pending(self, name: str, args: Mapping[str, Any]) -> None:
        """Do not resubmit an operation of uncertain effect during this request."""
        self._pending.add(self.call_key(name, args))

    def record_success(self, name: str, args: Mapping[str, Any]) -> None:
        """Remember that a mutating call succeeded under the current utterance."""
        if is_read_only_tool(name, args):
            return
        now = self._clock()
        self._succeeded = {
            k: v
            for k, v in self._succeeded.items()
            if v.utterance_id == self._utterance_id and (k[0] == "submit" or (now - v.at) <= self._window_s)
        }
        record = _SuccessRecord(utterance_id=self._utterance_id, at=now)
        self._succeeded[self.call_key(name, args)] = record
        if self.submits(name, args):
            self._succeeded[self.submit_key(args)] = record
