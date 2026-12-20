"""SkyFall's task agent: finishes a multi-step goal by itself, reasoning over every screen.

The Live voice model is quick but shallow: it does one or two steps, talks, and waits for the
user to say the next step. A goal like "open Gmail and find my latest Infosys admit card email"
then becomes the user steering the mouse by voice. The task agent takes the whole goal and loops
look -> think -> act until the goal is met:

- look: a fresh screenshot, the window list and the front window's readable text;
- think: a reasoning model (thinking on) decides what the screen shows, what is left and the
  next one to three steps, or that the goal is met (with the answer) or that only the user can
  answer something;
- act: the steps run through SkyFall's own tools, so grounding, the safety countdown and the
  focus checks are the same as for voice commands.

The user's corrections while it runs ("no, it's the first email") are passed in as notes and
read in the next round. Everything here is pure and injected, so it is tested without a desktop.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

PILOT_TOOLS: tuple[str, ...] = (
    "manage_app",
    "click",
    "type_text",
    "fill",
    "press_keys",
    "scroll",
    "drag",
    "wait",
    "image",
    "research",
    "create_in_app",
)
"""Tools the task agent may call. `wait` is its own (pause for a page to load)."""

MAX_ROUNDS = 30
MAX_SECONDS = 480.0
MAX_ACTIONS_PER_ROUND = 8
MAX_BAD_ANSWERS = 3
MAX_FAILURES = 6
SAME_FAILURE_LIMIT = 2


def _failure_key(step: str, notes: int) -> str:
    """Failures count per step until the user adds a note: a note may make the step work."""
    return f"{notes}|{step}"


ASK_WAIT_S = 150.0
MAX_WAIT_S = 8.0
SETTLE_S = 0.5
MEASURED_SETTLE_S = 0.08
HISTORY_KEPT = 14
MAX_FACTS = 4
FACT_CHARS = 1500
MAX_DONE_CHECKS = 2
"""Times a claimed "done" is checked against the screen before it is believed."""
PAGE_TEXT_CHARS = 6000

STATUSES = ("continue", "done", "ask")
_COMMIT_WORDS = re.compile(
    r"\b(send|submit|post|publish|reply|delete|remove|buy|pay|order|confirm|share|save)\b", re.I
)
"""A click on one of these finalises what the round before it edited."""
SCREEN_SWITCHING_OPS = frozenset(
    {"open", "focus", "new_tab", "select_tab", "close", "close_tab", "tab_to_new_window"}
)
"""manage_app operations after which the next screen is a different one."""


@dataclass(frozen=True, slots=True)
class Observation:
    """What the agent sees in one round."""

    image_jpeg: bytes | None
    layout: str
    front: str
    text: str
    controls: str = ""
    """Numbered controls of the front window (`[12] Button "Send" box=[...]`)."""
    context: str = ""
    """Recent windows and SkyFall's last actions, for "it", "that" and "the other one"."""


@dataclass(frozen=True, slots=True)
class PilotStep:
    tool: str
    args: dict[str, Any]


@dataclass(frozen=True, slots=True)
class PilotDecision:
    thought: str
    status: str
    say: str
    actions: tuple[PilotStep, ...]
    finish: bool = False
    """"done" sent with steps: the goal ends after them if every step visibly worked."""


@dataclass(slots=True)
class PilotOutcome:
    ok: bool
    status: str
    """'done', 'needs_user', 'failed' or 'cancelled'."""
    answer: str
    rounds: int
    steps: int
    history: list[str] = field(default_factory=list)


Think = Callable[[str, bytes | None], Awaitable[str]]
Observe = Callable[[], Awaitable[Observation]]
Act = Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]]
Tell = Callable[[str, str], Awaitable[None]]
"""`tell(kind, text)`: kind is 'progress', 'done', 'ask' or 'failed'."""


TOOLS_HELP = "\n".join(
    [
        "Tools (args are JSON):",
        '- manage_app: {"operation": "open", "destination": "website", "name": '
        '"https://mail.google.com"} opens a site; destination "app" opens an app by name. '
        "Other operations: focus, maximize, minimize, close, close_tab, select_tab, new_tab, "
        "tab_to_new_window (moves the named tab, or the current one, into its own window) "
        '(name = window ID, app or tab title). To place windows add "side" to open: left, '
        "right, top_left, top_right, bottom_left or bottom_right (a website then gets its own "
        "new browser window there, so four sides give four windows); or move a window with "
        "operation snap_left, snap_right, snap_top_left, snap_top_right, snap_bottom_left or "
        'snap_bottom_right (name = window ID). With open of a running app, "new_window": '
        "true opens one more window of it; without it the existing window is brought forward.",
        '- click: {"ref": 12} clicks control [12] of CONTROLS exactly (fastest, never misses). '
        'Only for things not in CONTROLS (pictures, canvases, timelines, viewports): {"target": '
        '"visible text or short description", "box_2d": [ymin, xmin, ymax, xmax]}. Optional '
        '"count": 2 (double click), "button": "right" (context menu, e.g. a picture\'s Copy image).',
        '- type_text: {"ref": 5, "text": "...", "press_enter": false, "clear_first": false} '
        'types into control [5]; without a listed control use "target" and "box_2d".',
        '- fill: {"fields": [{"ref": 3, "value": "Ada"}, {"ref": 4, "value": "Lovelace"}, '
        '{"ref": 9, "value": "India"}]} sets every listed form field in one step and REPLACES '
        "what each holds (text boxes, and drop-down lists by the option's visible text). "
        "Fastest and exact: use it for any form, one call for all visible fields.",
        '- press_keys: {"keys": ["CTRL", "L"]} keys pressed together (ENTER, ESC, TAB, '
        "PAGEDOWN, PAGEUP, HOME, END, UP, DOWN, F5...).",
        '- scroll: {"direction": "down", "amount": 5, "target": "the area to scroll", "box_2d": [...]}.',
        '- drag: {"from_target": "...", "from_box_2d": [...], "to_target": "...", "to_box_2d": [...]}.',
        '- wait: {"seconds": 2} for a page or app that is still loading.',
        '- image: move a picture between apps. {"operation": "grab", "from": "screen", '
        '"box_2d": [...]} takes the picture inside the box from the screen; "from": "clipboard" '
        'after a Copy image; "from": "downloads" after a download button saved it (best '
        'quality). Then {"operation": "put", "to": "app", "app": "Photoshop"} brings the last '
        "grabbed picture into that app (Photoshop: new layer, or a new document if none is "
        'open; Blender: "mode": "reference" image or "plane"; Illustrator, InDesign, After '
        'Effects, DaVinci Resolve), or {"operation": "put", "to": "clipboard"} for any other '
        'app (then click where it goes and press CTRL+V), or {"operation": "put", "to": '
        '"folder", "folder": "desktop", "name": "file name"} saves it as a file in the Desktop, '
        "Pictures, Documents or Downloads folder (no Save dialog needed).",
        '- research: {"question": "...", "purpose": "what it is for"} short concrete notes '
        "from the web (shapes, proportions, colours, materials, facts, or how to do something "
        "in an app: menu path, shortcut). Notes stay in FOUND SO FAR.",
        '- create_in_app: {"app": "Blender", "goal": "what to build, with the details from '
        'FOUND SO FAR", "use_image": true} builds or edits it in a creative app by script, '
        "end to end; use_image makes the last grabbed picture the visual reference to match. "
        "Takes up to a minute or two.",
    ]
)

KNOWLEDGE_HEADING = (
    "KNOWN ABOUT THIS APP (looked up on the web or learned from earlier use; trust the "
    "screen if it differs):\n"
)
STEPS_HEADING = "STEPS SO FAR:\n"

RULES = "\n".join(
    [
        "You are SkyFall's task agent on the user's Windows 11 PC. You finish the user's goal "
        "yourself, end to end, by looking at the screen and acting with the real mouse and "
        "keyboard. Each round you get a screenshot of the whole desktop, the window list (front "
        "first), the front window's readable text, the user's notes, and every step so far "
        "with its result.",
        "",
        "Think first: what does the screen show now, did the last steps work, what is still "
        "missing for the goal, and what is the most reliable next move. Then act.",
        "- Do the whole goal without the user. Never hand a step back to the user that you can "
        "do. Ask only for what only the user knows (a password, which of two equal choices, a "
        "missing detail) or before something risky the goal did not ask for.",
        "- Prefer reliable routes: open sites by URL, use a site's own search box, keyboard "
        "shortcuts, clicking visible text. Search instead of hunting when the item is not "
        "visible.",
        "- Check the screenshot and text before building on a step: a page may still be loading "
        "(wait), a click may have missed (try another target description or the keyboard). "
        "Never repeat a failed step the same way twice.",
        "- List every step you can already see how to do, up to 8, in order: they run one by "
        "one and the round stops by itself at the first step that fails or visibly changes "
        "nothing, so a longer list costs nothing when it goes wrong. Never act on something "
        "you cannot see yet: steps after one that switches app, window or tab wait for the "
        "next look.",
        "- Each result says its effect: what opened, closed or changed on screen, or that "
        "nothing visible changed (then that step missed: try another way, never the same).",
        '- Fields in CONTROLS show value="..." with what they hold right now. Trust it over '
        "the screenshot. Never type into a field that already holds the right text; to change "
        "a field use fill (it replaces), never type_text (it adds to the end). Fill every "
        "field the goal gives in one fill step, then check the values in the next look.",
        "- Targets: use a ref from CONTROLS whenever the thing is listed. Otherwise describe it "
        "by its exact visible text and pass box_2d ([ymin, xmin, ymax, xmax], 0-1000 of the "
        "screenshot).",
        "- The user's notes are corrections or extra details: follow them; they win over your plan. "
        "People speak in pieces: read consecutive notes as one sentence. A corrected detail (an "
        "address, name, number or wording) is fixed where it already is: edit that field or "
        "remove the wrong entry, never start over or open a second draft.",
        "- Before a step that sends, submits, posts, saves or deletes, read the screenshot: every "
        "field must match the goal and the newest notes exactly (an email address letter by "
        "letter, the recipient, subject and text). Fix any difference first.",
        "- A goal this round's steps finish by themselves (one click, a search, opening "
        'something): send the steps with status "done" and say what the result will be. It '
        "is reported only if every step visibly works; otherwise you get the next screen.",
        "- When the goal is to find or read something, finish only once it is open on screen, "
        'then status "done" with the answer in say (who it is from, what it says, what the '
        'user must do; at most 4 short sentences). For an action goal, "done" once the screen '
        "shows it worked.",
        "- Pictures between apps: the image tool moves the actual file, which is faster and "
        "sharper than redrawing or pasting by hand. Take a picture made in a chat app "
        "with its own download button (then image grab from downloads) "
        "or copy button (then image grab from clipboard); when it has neither, image grab "
        "from screen with the whole picture's box_2d. Then image put to the app; do not paste "
        "into an app image put can place it in. To save a picture as a file ('save it to my "
        "desktop'), grab it the same way, then image put to folder: no Save dialog.",
        '- "Make it like that", "like this picture" or "take inspiration from" a picture: first '
        "image grab that picture in this task (create_in_app with use_image uses the last "
        "grabbed one), then create_in_app with use_image and a goal saying what to take from it.",
        "- Inspiration from the web: research for the details, and for looks also open an "
        "image search (manage_app website https://www.google.com/search?udm=2&q=...) and grab "
        "the best picture; then create_in_app with those details (and use_image).",
        "- A creative app's own result (create_in_app ... verified) is trustworthy even if the "
        "view is small; look at the app to confirm before saying done.",
        "- Never delete, clear, close, discard or overwrite the user's existing work (select all "
        "+ Delete, closing a document, starting over) unless the goal asks for it. If a result "
        "came out wrong, fix or add to it (create_in_app with what to change), never wipe it.",
        "- Sending, deleting, buying and similar steps show the user a short countdown; do them "
        "only when the goal asks for them.",
        "- Never write into an AI chat or message box (Gemini, ChatGPT, a messenger) unless the "
        "goal asks to ask or send something there: typing there makes a new chat or message. To "
        "find an earlier chat, document or item, open the app's history, sidebar or search.",
        "- Use exactly the app, browser and kind of thing the goal names: 'in Edge' means Edge "
        "even if another browser is in front; 'windows' means separate windows, not tabs.",
        "- In an app create_in_app can script (Blender and other creative apps), make every "
        "change to the work through create_in_app (build, delete, move, resize, materials): "
        "never keyboard shortcuts, menus or clicks on objects in the viewport, which miss and "
        "cannot be checked.",
        "- Video and audio players: to go to a time, use the player's keys (arrow keys skip a "
        "few seconds; 0-9 on YouTube jump to 0-90 %; Home restarts) or click the seek bar at "
        "(time / length) of its width with a narrow box_2d on that spot; then read the time "
        "shown before saying done.",
        '- Declare "agree" only for accepting terms or granting permissions; connecting, '
        'signing in or opening a service is "move".',
        '- Give every click, type_text and press_keys step an "effect": none (look, select, '
        "type into a field, scroll), move (navigate, open, switch), send (send, submit, post, "
        "share), delete (delete, remove, discard), run (run, install), agree (accept terms, allow "
        "permissions) or pay (buy, pay, place an order). Declare the strongest one honestly: "
        "SkyFall checks the target too, and pay and agree wait for the user's Ctrl+Space.",
        "",
        "Answer with ONE JSON object only:",
        '{"thought": "what you see and why the next steps", "status": "continue" | "done" | '
        '"ask", "say": "what these actions are doing, a few words in the present tense '
        "('Opening Gmail', 'Sending the email'); the final answer when done; your question "
        'when ask", "actions": [{"tool": "...", "args": {...}, "effect": "none"}]}',
        "Results report what each step visibly changed; say only what they show.",
    ]
)


def build_prompt(
    *,
    goal: str,
    notes: Sequence[str],
    history: Sequence[str],
    observation: Observation,
    round_no: int,
    max_rounds: int,
    elapsed_s: float,
    facts: Sequence[str] = (),
    knowledge: str = "",
) -> str:
    text = observation.text.strip()
    if len(text) > PAGE_TEXT_CHARS:
        text = text[:PAGE_TEXT_CHARS] + " ..."
    parts = [
        RULES,
        TOOLS_HELP,
        f"GOAL: {goal}",
        "USER NOTES (newest last):\n" + ("\n".join(f"- {n}" for n in notes) if notes else "(none)"),
        "FOUND SO FAR:\n" + ("\n\n".join(facts) if facts else "(nothing yet)"),
        *([KNOWLEDGE_HEADING + knowledge] if knowledge else []),
        STEPS_HEADING + ("\n".join(history[-HISTORY_KEPT:]) if history else "(none yet)"),
        f"WINDOWS (front first):\n{observation.layout or '(none)'}",
        f"FRONT WINDOW: {observation.front or '(desktop)'}",
        *([f"RECENT CONTEXT:\n{observation.context}"] if observation.context else []),
        f"FRONT WINDOW TEXT:\n{text or '(no readable text)'}",
        "CONTROLS of the front window (act on them by ref; boxes are 0-1000 of the screenshot):\n"
        + (observation.controls or "(none listed: use targets with box_2d)"),
        f"Round {round_no} of at most {max_rounds}, {round(elapsed_s)} s so far. The screenshot is attached.",
    ]
    return "\n\n".join(parts)


_FENCE = re.compile(r"^```[a-zA-Z]*\s*|\s*```$", re.MULTILINE)


def parse_decision(raw: str) -> PilotDecision | None:
    """The model's JSON answer, or None when it is not usable."""
    text = _FENCE.sub("", raw.strip())
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(text[start : end + 1])
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    status = str(data.get("status") or "continue").strip().lower()
    if status not in STATUSES:
        status = "continue"
    actions: list[PilotStep] = []
    raw_actions = data.get("actions") or []
    if isinstance(raw_actions, dict):
        raw_actions = [raw_actions]
    if isinstance(raw_actions, list):
        for item in raw_actions:
            if not isinstance(item, dict):
                continue
            tool = str(item.get("tool") or "").strip()
            raw_args = item.get("args")
            if isinstance(raw_args, dict):
                args = dict(raw_args)
            else:
                # Some models put the arguments beside "tool" instead of under "args".
                args = {k: v for k, v in item.items() if k not in ("tool", "args")}
            declared = item.get("effect", args.get("effect"))
            if isinstance(declared, str) and declared.strip():
                args["effect"] = declared.strip().lower()
            step = PilotStep(tool, args)
            if tool and step_is_complete(step):
                actions.append(step)
    finish = False
    if status == "done" and actions:
        # "Done" with steps still listed: run them; it ends only if each visibly worked.
        status = "continue"
        finish = True
    if status == "continue" and not actions:
        return None
    return PilotDecision(
        thought=str(data.get("thought") or "").strip()[:600],
        status=status,
        say=str(data.get("say") or "").strip()[:600],
        actions=tuple(actions[:MAX_ACTIONS_PER_ROUND]),
        finish=finish,
    )


def step_is_complete(step: PilotStep) -> bool:
    """A step with the arguments it cannot run without (a model sometimes leaves them out)."""
    args = step.args

    def has(key: str) -> bool:
        value = args.get(key)
        return value not in (None, "", [], {})

    if step.tool == "manage_app":
        return has("operation")
    if step.tool == "click":
        return has("ref") or has("target") or has("box_2d")
    if step.tool == "type_text":
        return has("text")
    if step.tool == "fill":
        fields = args.get("fields")
        return isinstance(fields, list) and any(isinstance(f, dict) and "ref" in f for f in fields)
    if step.tool == "press_keys":
        return isinstance(args.get("keys"), list) and bool(args.get("keys"))
    if step.tool == "drag":
        return (has("from_target") or has("from_box_2d")) and (has("to_target") or has("to_box_2d"))
    if step.tool == "image":
        op = str(args.get("operation") or "").casefold()
        if op == "grab":
            source = str(args.get("from") or "").casefold()
            return source in ("clipboard", "downloads") or (source == "screen" and has("box_2d"))
        to = str(args.get("to") or "").casefold()
        return op == "put" and (to == "clipboard" or has("app") or (to == "folder" and has("folder")))
    if step.tool == "research":
        return has("question")
    if step.tool == "create_in_app":
        return has("app") and has("goal")
    return True


def switches_screen(step: PilotStep) -> bool:
    """A step after which a different app, window or tab is in front."""
    return (
        step.tool == "manage_app" and str(step.args.get("operation") or "").casefold() in SCREEN_SWITCHING_OPS
    )


def points_at_screen(step: PilotStep) -> bool:
    """A step aimed at something on the current screenshot."""
    if step.tool in ("click", "type_text", "fill", "scroll", "drag"):
        return True
    return step.tool == "image" and str(step.args.get("from") or "").casefold() == "screen"


def commits(step: PilotStep) -> bool:
    """A click that sends, submits, saves or deletes something."""
    return step.tool == "click" and bool(_COMMIT_WORDS.search(str(step.args.get("target") or "")))


def sends_something(step: PilotStep) -> bool:
    """A step that submits what it typed (a message, a search, a form): repeating it repeats the
    submission."""
    return step.tool == "type_text" and bool(step.args.get("press_enter"))


def verify_prompt(*, goal: str, notes: Sequence[str], history: Sequence[str], answer: str) -> str:
    """Asks for an independent check that the goal is really met on the attached screen."""
    return "\n\n".join(
        [
            "You check another agent's work on the user's Windows PC. It says the goal below is "
            "complete. Look at the attached screenshot and the steps taken, and decide whether the "
            "goal is really met: the thing asked for is open, done or saved, not just about to be. "
            "For a question, its answer must be readable on screen or follow from the steps.",
            f"GOAL: {goal}",
            "USER NOTES:\n" + ("\n".join(f"- {n}" for n in notes) if notes else "(none)"),
            "STEPS:\n" + ("\n".join(history[-HISTORY_KEPT:]) if history else "(none)"),
            f"THE AGENT'S ANSWER: {answer or '(none)'}",
            'Answer with ONE JSON object only: {"complete": true | false, "missing": "what is '
            'still to do, if anything"}',
        ]
    )


def parse_verdict(raw: str) -> tuple[bool | None, str]:
    """(complete, what is missing); complete is None when the answer is unusable."""
    text = _FENCE.sub("", raw.strip())
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None, ""
    try:
        data = json.loads(text[start : end + 1])
    except ValueError:
        return None, ""
    if not isinstance(data, dict) or not isinstance(data.get("complete"), bool):
        return None, ""
    return bool(data["complete"]), str(data.get("missing") or "").strip()[:300]


def visibly_worked(result: dict[str, Any]) -> bool:
    """The step succeeded and something on screen shows it (a checked result or a change)."""
    return result.get("ok") is True and (result.get("verified") is True or result.get("changed") is True)


def describe_step(step: PilotStep) -> str:
    args = step.args
    if step.tool == "manage_app":
        bits = [
            str(args.get("operation") or ""),
            str(args.get("destination") or ""),
            str(args.get("name") or ""),
        ]
        return "manage_app " + " ".join(b for b in bits if b)
    if step.tool == "type_text":
        where = (
            f" into [{args.get('ref')}]"
            if args.get("ref") not in (None, "")
            else (f" into '{args.get('target')}'" if args.get("target") else "")
        )
        enter = " + Enter" if args.get("press_enter") else ""
        return f"type '{str(args.get('text') or '')[:80]}'{where}{enter}"
    if step.tool == "fill":
        raw_fields = args.get("fields")
        fields: list[Any] = raw_fields if isinstance(raw_fields, list) else []
        parts = [
            f"[{f.get('ref')}]={str(f.get('value') or '')[:40]!r}" for f in fields if isinstance(f, dict)
        ]
        return "fill " + ", ".join(parts[:12])
    if step.tool == "press_keys":
        keys = args.get("keys")
        return "press " + "+".join(str(k) for k in keys) if isinstance(keys, list) else "press keys"
    if step.tool == "scroll":
        return f"scroll {args.get('direction') or 'down'} {args.get('target') or ''}".rstrip()
    if step.tool == "wait":
        return f"wait {args.get('seconds') or 2}s"
    if step.tool == "drag":
        return f"drag '{args.get('from_target') or ''}' to '{args.get('to_target') or ''}'"
    if step.tool == "image":
        if str(args.get("operation") or "").casefold() == "grab":
            return f"image grab from {args.get('from') or '?'}"
        if str(args.get("to") or "").casefold() == "folder":
            return f"image put to folder {args.get('folder') or '?'}"
        return f"image put to {args.get('app') or args.get('to') or '?'}"
    if step.tool == "research":
        return f"research '{str(args.get('question') or '')[:80]}'"
    if step.tool == "create_in_app":
        ref = " with the picture as reference" if args.get("use_image") else ""
        return f"create_in_app {args.get('app') or ''}: {str(args.get('goal') or '')[:80]}{ref}"
    what = f"[{args.get('ref')}]" if args.get("ref") not in (None, "") else f"'{args.get('target') or ''}'"
    if step.tool == "click" and str(args.get("button") or "").casefold() == "right":
        return f"right-click {what}"
    if step.tool == "click" and _int(args.get("count")) == 2:
        return f"double-click {what}"
    return f"{step.tool} {what}"


def describe_result(result: dict[str, Any]) -> str:
    if result.get("ok") is True:
        bits = ["ok"]
        if result.get("verified"):
            bits.append("verified")
        if result.get("effect"):
            bits.append(f"effect: {str(result.get('effect'))[:160]}")
        elif result.get("screen_changed") is False:
            bits.append("screen did not change")
        fg = result.get("foreground_window")
        if isinstance(fg, dict) and fg.get("title"):
            bits.append(f"front: {str(fg.get('title'))[:60]}")
        if result.get("summary"):
            bits.append(str(result.get("summary"))[:200])
        elif result.get("message"):
            bits.append(str(result.get("message"))[:200])
        return ", ".join(bits)
    reason = result.get("reason") or result.get("error") or "failed"
    hint = result.get("next_step")
    return f"FAILED: {str(reason)[:160]}" + (f" (hint: {str(hint)[:120]})" if hint else "")


class TaskPilot:
    """Runs one goal to the end. Create one per goal; `steer` and `cancel` work while it runs."""

    def __init__(
        self,
        goal: str,
        *,
        think: Think,
        observe: Observe,
        act: Act,
        tell: Tell,
        max_rounds: int = MAX_ROUNDS,
        max_seconds: float = MAX_SECONDS,
        ask_wait_s: float = ASK_WAIT_S,
        settle_s: float = SETTLE_S,
    ) -> None:
        self.goal = goal.strip()
        self.careful = False
        """Think at full depth next round: set after a failed step or a bad answer, cleared once
        a round has been decided. Routine rounds think as little as possible, for speed."""
        self._think = think
        self._observe = observe
        self._act = act
        self._tell = tell
        self._max_rounds = max_rounds
        self._max_seconds = max_seconds
        self._ask_wait_s = ask_wait_s
        self._settle_s = settle_s
        self.notes: list[str] = []
        self.history: list[str] = []
        self.facts: list[str] = []
        self.knowledge = ""
        """What SkyFall learned about the app in front (set by the orchestrator)."""
        self.step_text = "Starting"
        self._note_arrived = asyncio.Event()
        self._checks_left = MAX_DONE_CHECKS

    def steer(self, note: str) -> None:
        """A correction or extra detail from the user; read in the next round."""
        cleaned = " ".join(note.split())[:400]
        if cleaned and (not self.notes or self.notes[-1] != cleaned):
            self.notes.append(cleaned)
            self._note_arrived.set()

    def refresh_knowledge(self, prompt: str) -> str:
        """`prompt` with the current app knowledge in it (it may have arrived after the prompt was
        built); unchanged when there is none or it is already there."""
        if not self.knowledge or KNOWLEDGE_HEADING in prompt or STEPS_HEADING not in prompt:
            return prompt
        head, _, tail = prompt.partition(STEPS_HEADING)
        return f"{head}{KNOWLEDGE_HEADING}{self.knowledge}\n\n{STEPS_HEADING}{tail}"

    async def run(self) -> PilotOutcome:
        started = time.monotonic()
        steps = 0
        bad_answers = 0
        failures = 0
        failed_counts: dict[str, int] = {}
        done_steps: dict[str, tuple[int, int]] = {}
        """Step line -> (round it succeeded in, how many user notes there were then)."""
        for round_no in range(1, self._max_rounds + 1):
            elapsed = time.monotonic() - started
            if elapsed > self._max_seconds:
                return await self._end(
                    "failed", f"Stopped after {round(elapsed)} s without finishing.", round_no, steps
                )
            self._note_arrived.clear()
            observation = await self._observe()
            prompt = build_prompt(
                goal=self.goal,
                notes=self.notes,
                history=self.history,
                observation=observation,
                round_no=round_no,
                max_rounds=self._max_rounds,
                elapsed_s=elapsed,
                facts=self.facts,
                knowledge=self.knowledge,
            )
            try:
                raw = await self._think(prompt, observation.image_jpeg)
            except Exception as exc:
                self.careful = True
                bad_answers += 1
                self.history.append(f"(thinking failed: {type(exc).__name__})")
                if bad_answers >= MAX_BAD_ANSWERS:
                    return await self._end(
                        "failed", "The reasoning model is not answering right now.", round_no, steps
                    )
                continue
            decision = parse_decision(raw)
            self.careful = decision is None
            if decision is None:
                bad_answers += 1
                self.history.append(
                    "(the last answer was not a valid JSON decision with actions; answer again)"
                )
                if bad_answers >= MAX_BAD_ANSWERS:
                    return await self._end("failed", "Could not decide the next step.", round_no, steps)
                continue
            bad_answers = 0
            if decision.status == "done":
                missing = await self._still_missing(decision.say, observation)
                if missing is None:
                    return await self._end("done", decision.say or "Done.", round_no, steps)
                self.history.append(f"Round {round_no}: said done, but a check of the screen says: {missing}")
                continue
            if decision.status == "ask":
                question = decision.say or "I need a detail from you to continue."
                self.history.append(f"Round {round_no}: asked the user: {question}")
                await self._tell("ask", question)
                if not await self._wait_for_note(self._ask_wait_s):
                    return await self._end("needs_user", question, round_no, steps, told=True)
                continue
            if decision.say and not decision.finish:
                self.step_text = decision.say[:80]
                await self._tell("progress", decision.say)
            round_results: list[dict[str, Any]] = []
            for index, step in enumerate(decision.actions):
                if self._note_arrived.is_set():
                    # The user corrected something: look again before going on.
                    self.history.append("(stopped this round: the user added a note)")
                    break
                line = describe_step(step)
                if index > 0 and commits(step):
                    # Never send in the same round as the edits: the next round checks the
                    # edited fields on a fresh screenshot first, and sends only if they match.
                    self.history.append(
                        f"(held '{line}' for the next round: check the edited fields on the new "
                        "screenshot first)"
                    )
                    break
                if step.tool not in PILOT_TOOLS:
                    self.history.append(f"Round {round_no}: {line} -> REJECTED: unknown tool")
                    continue
                if step.tool == "wait":
                    seconds = _clamp_seconds(step.args.get("seconds"))
                    await self._wait_for_note(seconds)
                    self.history.append(f"Round {round_no}: {line} -> ok")
                    continue
                key = line.casefold()
                earlier = done_steps.get(key)
                if earlier is not None and sends_something(step) and earlier[1] == len(self.notes):
                    # Typing the same message and pressing Enter again sends it twice.
                    self.history.append(
                        f"Round {round_no}: {line} -> REJECTED: already sent in round "
                        f"{earlier[0]}; it is not sent again. Look at the screen: the answer "
                        "may still be coming (wait) or be further down (scroll)."
                    )
                    continue
                fails = failed_counts.get(_failure_key(key, len(self.notes)), 0)
                if fails >= SAME_FAILURE_LIMIT:
                    # A note was not enough: the model kept retrying a step that fails the same
                    # way. It is not run again until the user adds a note.
                    self.history.append(
                        f"Round {round_no}: {line} -> REJECTED: it failed {fails} times the same "
                        "way and is not tried again. Use another way (a keyboard shortcut, a "
                        "different control, opening it from a menu) or ask the user."
                    )
                    failures += 1
                    self.careful = True
                    break
                try:
                    result = await self._act(step.tool, step.args)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:160]}
                steps += 1
                round_results.append(result)
                fact = result.get("remember")
                if isinstance(fact, str) and fact.strip():
                    self.facts = [*self.facts, fact.strip()[:FACT_CHARS]][-MAX_FACTS:]
                summary = describe_result(result)
                if result.get("ok") is True and earlier is not None:
                    summary += f" (the same step already ran in round {earlier[0]})"
                self.history.append(f"Round {round_no}: {line} -> {summary}")
                if result.get("ok") is True:
                    done_steps.setdefault(key, (round_no, len(self.notes)))
                    rest = decision.actions[index + 1 :]
                    if result.get("changed") is False and rest:
                        # The planned steps assumed this one worked; it visibly did nothing.
                        self.history.append(
                            f"(stopped the round after '{line}': nothing visible changed, so "
                            "the steps after it were not run)"
                        )
                        break
                    if switches_screen(step) and any(points_at_screen(s) for s in rest):
                        # Its next steps were aimed at a screenshot that no longer shows.
                        self.history.append(
                            f"(stopped the round after '{line}': the screen changed, so the "
                            "next steps are planned on the new screenshot)"
                        )
                        break
                if result.get("ok") is not True:
                    failures += 1
                    self.careful = True
                    fkey = _failure_key(line.casefold(), len(self.notes))
                    failed_counts[fkey] = failed_counts.get(fkey, 0) + 1
                    if failed_counts[fkey] >= SAME_FAILURE_LIMIT:
                        self.history.append(
                            f"(this step failed {failed_counts[fkey]} times: it will not run again; "
                            "use another way)"
                        )
                    if failures >= MAX_FAILURES:
                        question = "Several steps failed; tell me what to try or where to look."
                        await self._tell("ask", question)
                        if not await self._wait_for_note(self._ask_wait_s):
                            return await self._end("needs_user", question, round_no, steps, told=True)
                        failures = 0
                    break
            planned = [s for s in decision.actions if s.tool != "wait"]
            if (
                decision.finish
                and planned
                and len(round_results) == len(planned)
                and all(visibly_worked(r) for r in round_results)
            ):
                return await self._end("done", decision.say or "Done.", round_no, steps)
            if decision.finish:
                self.history.append(
                    f"Round {round_no}: planned to finish, but not every step visibly worked; "
                    "check this screen"
                )
            # A step whose visible effect was measured already waited for the screen to settle;
            # waiting again only adds to every round.
            measured = bool(round_results) and "changed" in round_results[-1]
            await asyncio.sleep(MEASURED_SETTLE_S if measured else self._settle_s)
        return await self._end("failed", "Ran out of steps before finishing.", self._max_rounds, steps)

    async def _still_missing(self, answer: str, observation: Observation) -> str | None:
        """None when an independent look agrees the goal is met (or cannot tell); otherwise what
        is still missing. Checks are limited so a stubborn disagreement cannot loop forever."""
        if self._checks_left <= 0:
            return None
        self._checks_left -= 1
        prompt = verify_prompt(goal=self.goal, notes=self.notes, history=self.history, answer=answer)
        try:
            complete, missing = parse_verdict(await self._think(prompt, observation.image_jpeg))
        except Exception:
            return None
        if complete is False:
            return missing or "the goal is not met on screen yet"
        return None

    async def _wait_for_note(self, seconds: float) -> bool:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._note_arrived.wait(), timeout=max(0.0, seconds))
        arrived = self._note_arrived.is_set()
        self._note_arrived.clear()
        return arrived

    async def _end(
        self, status: str, text: str, rounds: int, steps: int, *, told: bool = False
    ) -> PilotOutcome:
        if not told:
            await self._tell("done" if status == "done" else "failed", text)
        return PilotOutcome(
            ok=status == "done",
            status=status,
            answer=text,
            rounds=rounds,
            steps=steps,
            history=list(self.history),
        )


def _int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _clamp_seconds(value: Any) -> float:
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        seconds = 2.0
    return max(0.2, min(MAX_WAIT_S, seconds))
