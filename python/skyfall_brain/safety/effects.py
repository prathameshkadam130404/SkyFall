"""Declared step effects.

Every desktop step says what it will do (`effect`): none, move, send, delete, pay, agree or run.
SkyFall never trusts that declaration alone: it also reads the effect off the real target (the
control's name, the typed text, the key chord, the window) and keeps whichever is riskier. The
model can raise the level but never lower it.

* none / move: no confirmation.
* send / delete / run: confirmation (a spoken yes or Ctrl+Space).
* pay / agree: a physical Ctrl+Space only. A spoken yes does not count, because any audio playing
  on the computer (a video, a call) could say "yes".
"""

from __future__ import annotations

import re
from enum import IntEnum

from skyfall_brain.proto import (
    ActivateControlAction,
    ControlOperation,
    InputAction,
    KeyChordAction,
    TypeTextAction,
    UiaNode,
    WindowControlAction,
)


class Effect(IntEnum):
    """Ordered from harmless to most consequential."""

    NONE = 0
    MOVE = 1
    SEND = 2
    DELETE = 3
    RUN = 4
    AGREE = 5
    PAY = 6

    @property
    def label(self) -> str:
        return self.name.lower()


EFFECT_NAMES: tuple[str, ...] = tuple(e.label for e in Effect)

# Words on a control (or in a step's description) that commit each effect. Whole words only, so
# "Sender" or "Payload" never match.
_WORDS: tuple[tuple[Effect, re.Pattern[str]], ...] = (
    (
        Effect.PAY,
        re.compile(
            r"\b(?:pay|pay now|place (?:your )?order|buy|buy now|purchase|complete purchase|donate|"
            r"send money|transfer money|confirm (?:payment|purchase|order))\b"
        ),
    ),
    (
        Effect.AGREE,
        re.compile(r"\b(?:i agree|agree|accept|accept all|allow|grant access|authori[sz]e)\b"),
    ),
    (Effect.RUN, re.compile(r"\b(?:run|install|uninstall|execute|factory reset)\b")),
    (
        Effect.DELETE,
        re.compile(
            r"\b(?:delete|delete forever|permanently delete|erase|trash|move to trash|discard|"
            r"empty (?:recycle bin|trash)|wipe|deactivate|close account)\b"
        ),
    ),
    (Effect.SEND, re.compile(r"\b(?:send|submit|post|publish)\b")),
)

_DELETE_CHORDS: tuple[frozenset[str], ...] = (
    frozenset({"SHIFT", "DELETE"}),
    frozenset({"SHIFT", "DEL"}),
)
_COMMIT_ROLES = frozenset({"Button", "MenuItem", "Hyperlink", "SplitButton", "ListItem"})


def parse(value: object) -> Effect:
    """The model's declared effect; anything unknown counts as none (the target check still runs)."""
    if isinstance(value, str):
        text = value.strip().casefold()
        for effect in Effect:
            if effect.label == text:
                return effect
    return Effect.NONE


def from_text(text: str) -> Effect:
    """The strongest effect a short label or description names."""
    lowered = text.casefold()
    found = Effect.NONE
    for effect, pattern in _WORDS:
        if effect > found and pattern.search(lowered):
            found = effect
    return found


def from_node(node: UiaNode | None) -> Effect:
    """What pressing this control commits, read from its name and automation id."""
    if node is None or node.control_type not in _COMMIT_ROLES:
        return Effect.NONE
    return from_text(f"{node.name} {node.automation_id}")


def from_action(action: InputAction, target: UiaNode | None = None) -> Effect:
    """Re-classify a step from what it really does, independent of what the model declared."""
    if isinstance(action, KeyChordAction):
        keys = frozenset(k.strip().upper() for k in action.keys)
        if any(chord <= keys for chord in _DELETE_CHORDS):
            return Effect.DELETE
        if keys == frozenset({"ENTER"}) or keys == frozenset({"RETURN"}):
            # Enter commits whatever the focused control commits.
            return from_node(target)
        return Effect.NONE
    if isinstance(action, TypeTextAction):
        return Effect.NONE
    if isinstance(action, WindowControlAction):
        if action.operation == ControlOperation.SET_TEXT:
            return Effect.NONE
        return from_node(action.node)
    if isinstance(action, ActivateControlAction):
        return from_node(action.node)
    return from_node(target)


_SEARCH_FIELD = re.compile(
    r"\b(?:search|find|query|address(?: and search)? bar|address|url|location|omnibox|"
    r"search or enter|enter address)\b",
    re.I,
)
_FIELD_ROLES = frozenset({"Edit", "ComboBox", "Document", "Text", "Custom", "Group"})


def search_field(node: UiaNode | None, hint: str = "") -> bool:
    """True when typing goes into a search box or a browser address bar: pressing Enter there
    searches or navigates, which is a move, never a send."""
    if (
        node is not None
        and node.control_type in _FIELD_ROLES
        and _SEARCH_FIELD.search(f"{node.name} {node.automation_id}")
    ):
        return True
    return bool(hint) and _SEARCH_FIELD.search(hint) is not None


def resolve(declared: Effect, observed: Effect, window_title: str = "") -> Effect:
    """The riskier of the declared and observed effect; payment pages raise sends to pay."""
    effect = max(declared, observed)
    title = window_title.casefold()
    if effect >= Effect.SEND and any(w in title for w in ("checkout", "payment", "billing", "cart")):
        effect = max(effect, Effect.PAY)
    return effect


def needs_confirmation(effect: Effect) -> bool:
    return effect >= Effect.SEND


def needs_physical(effect: Effect) -> bool:
    """Only a physical Ctrl+Space approves these; a spoken yes does not."""
    return effect >= Effect.AGREE


SCHEMA_DESCRIPTION = (
    "What this step does once it lands: none (look, scroll, select, type into a field), move "
    "(navigate, open, switch, rearrange), send (send/submit/post/share), delete (delete/remove/"
    "discard), run (run, install, execute), agree (accept terms, allow permissions), pay (buy, pay, "
    "place an order). Declare the strongest one; SkyFall also checks the target itself."
)
