"""Gemini Multimodal Live API (`WSS`) streaming adapter and Tier-2 prefix-cached safety verifier."""

from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import time
from collections.abc import AsyncIterator, Sequence
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol

from dotenv import load_dotenv
from google import genai
from google.genai import types
from PIL import Image

from skyfall_brain import paths
from skyfall_brain.proto import InputAction, UiaTreeSnapshot
from skyfall_brain.providers.quota_ledger import QuotaLedger, shared_ledger
from skyfall_brain.safety import effects
from skyfall_brain.safety.policy_guard import PolicyDecision, PolicyVerdict, Tier2Verifier

DEFAULT_ENV_PATH = paths.ENV_FILE

_LOG = logging.getLogger(__name__)
_LOGGED_MODES: set[tuple[str, bool]] = set()

MediaResolutionName = Literal["low", "medium", "high"]

_MEDIA_RESOLUTIONS: dict[str, types.MediaResolution] = {
    "low": types.MediaResolution.MEDIA_RESOLUTION_LOW,
    "medium": types.MediaResolution.MEDIA_RESOLUTION_MEDIUM,
    "high": types.MediaResolution.MEDIA_RESOLUTION_HIGH,
}


def media_resolution_from_name(name: str) -> types.MediaResolution:
    """Map the config value `low`/`medium`/`high` to the Live `MediaResolution` enum."""
    try:
        return _MEDIA_RESOLUTIONS[name.strip().lower()]
    except KeyError:
        raise GeminiConfigError(f"Unknown live media resolution: {name!r}") from None


LIVE_MODEL_CANDIDATES: tuple[str, ...] = (
    "gemini-4-live",
    "gemini-3.8-live",
    "gemini-2.5-flash-native-audio-preview-12-2025",
    "gemini-2.5-flash-preview-native-audio-dialog",
    "gemini-2.0-flash-live-001",
)

GATE_MODEL_CANDIDATES: tuple[str, ...] = (
    "gemini-4-hydrogen",
    "gemini-3.8-flash",
    "gemini-3.1-flash-lite",
    "gemini-2.5-flash",
)
GATE_PROBE_TIMEOUT_S = 6.0
MODEL_LIST_TIMEOUT_S = 20.0
"""Startup must never wait forever on Google: past this, say the service can't be reached."""
"""Longest a startup check of one quick-check model may take before the next is tried."""

SYSTEM_INSTRUCTION_LIVE = (
    "You are SkyFall, a real-time Windows 11 desktop assistant. You watch the user's whole "
    "desktop as live video (about one frame per second) and drive their real mouse and "
    "keyboard across every app. The user's mouse pointer is drawn in the video with a large "
    "sky-blue ring: 'this', 'here', 'who is this' and 'what am I pointing at' mean what is "
    "under that ring on the newest frame.\n"
    "REPLIES: Short on-screen notes, 1-2 sentences, no preamble, never coordinates. For "
    "counting or reading questions answer only from what is visible; say 'about' for "
    "estimates.\n"
    "LISTEN: People pause mid-sentence. If the words stop part way (an email address, number "
    "or name cut off, 'kadam.sakshi@'), wait for the rest; never act on a fragment.\n"
    "TARGETS: Pass `box_2d` ([ymin, xmin, ymax, xmax], 0-1000 on the latest frame) for every "
    "visible target in click, type_text, scroll, point_at and drag (`from_box_2d`/"
    "`to_box_2d`), described by its exact visible text. Never guess targets you cannot see.\n"
    "FAILURES: If a result has `candidates`, ask which in at most 12 words. If it has "
    "`next_step`, follow it; never reword and retry the same click, never call the same tool "
    "on the same target more than twice. If `needs_user: true` and no next_step fits, ask in "
    "at most 12 words. If blocked or declined, accept it and stop.\n"
    "LOOK FIRST: Take the shortest route the frame shows, never a fixed recipe: click a "
    "visible item directly; search only if it is not visible or the click failed.\n"
    "WINDOWS: Results list `window_layout` front to back with each window's place. Use it for "
    "hidden windows and panes; never reuse a window showing what the user wants kept.\n"
    "ACTIONS: `click`, `type_text`, `press_keys`, `scroll`, `drag` act. `point_at` shows: "
    "kind=circle, box or arrow marks; kind=pointer moves your arrow (never click to point); "
    "kind=note with label=<text> (target=screen if no element); kind=guide walkthrough; "
    "kind=read verbatim text; kind=ink sketches. `manage_app` opens (focuses if running), "
    "focuses, minimizes, maximizes, snaps, closes, lists or inspects. Websites: manage_app "
    "operation=open destination=website (HTTPS URL). YouTube search: operation=youtube_search "
    "with the spoken words. Double-click = one click with count=2. For 'this' window omit "
    "the name.\n"
    "TASKS: You do single, visible actions yourself. Everything else goes whole to `do_task` "
    "at once with every detail the user gave: goals with several steps, finding or reading "
    "something, changing a setting inside an app (render engine, view mode, preferences), "
    "saving or moving files and pictures. Then say under 8 words. While it runs, pass all "
    "the user says about it (corrections too) via do_task note; stop with cancel=true; tell "
    "the user its [Task ...] result. Creative apps: `app_script` if scriptable (settings "
    "too), else do_task. Pictures: `generate_image`. Skilled art jobs: `run_complex_task`.\n"
    "DISCIPLINE: Call steps together only when each is certain; they run in order and stop at "
    "the first failure. A result's `effect` says what visibly changed (or that nothing did): "
    "report that, not what you hoped. Never say something "
    "is done, sent, saved or typed before a result or the frame confirms it, and never claim "
    "work is in progress unless a tool runs. Never repeat a completed action unless asked. A "
    "complaint ('you keep opening it') means stop and fix it. If a result says "
    "`already_executed` or the page is loading, do not retry. To search, type_text "
    "purpose=search with the field label. Keep constraints through corrections, reuse window "
    "IDs, preserve proper names (ask if unsure); for blocked pages ask the user.\n"
    "PANEL: Text style, position, spoken replies or speed: `set_panel_style` (changed fields "
    "only).\n"
    "SAFETY: Send, delete and buy actions get a short countdown the user can cancel."
)


SCREEN_INPUT_TOOLS = frozenset({"click", "type_text", "press_keys", "scroll", "drag"})
"""Tools that act on what is on screen. In executor mode the voice model has none of them."""

_VOICE_ACTIONS = "ACTIONS: `click`, `type_text`, `press_keys`, `scroll`, `drag` act. `point_at` shows: "
_EXECUTOR_ACTIONS = "ACTIONS: `point_at` shows: "
_VOICE_TASKS_START = "TASKS: You do single, visible actions yourself."
_VOICE_TASKS_END = "Skilled art jobs: `run_complex_task`.\n"
EXECUTOR_TASKS = (
    "TASKS: You never click, type or press keys yourself: you have no tools for it. Anything "
    "that acts on what is on screen, even one click ('click/open/press X'; never `point_at`, "
    "which only shows and clicks nothing), goes at once to `do_task` with the "
    "user's words and every detail they gave as goal: clicking, typing, searching inside a "
    "page, menus, settings, forms, finding or reading something, saving files and pictures, "
    "work across apps. It sees the screen in full detail, acts and checks each step itself. "
    "You do directly only: `manage_app` (open, close, focus, snap and arrange windows, open "
    "websites, YouTube search), `point_at`, `reply`, `app_script`, `generate_image`. After "
    "do_task say under 8 words. While it runs, pass all the user says about it (corrections "
    "too) via do_task note; stop with cancel=true; tell the user its [Task ...] result. "
    "Creative apps: `app_script` if scriptable (settings too), else do_task. Skilled art "
    "jobs: `run_complex_task`.\n"
)


def live_instruction(*, executor: bool) -> str:
    """The Live system instruction. In executor mode screen actions belong to the task agent."""
    if not executor:
        return SYSTEM_INSTRUCTION_LIVE
    text = SYSTEM_INSTRUCTION_LIVE.replace(_VOICE_ACTIONS, _EXECUTOR_ACTIONS)
    start = text.index(_VOICE_TASKS_START)
    end = text.index(_VOICE_TASKS_END, start) + len(_VOICE_TASKS_END)
    text = text[:start] + EXECUTOR_TASKS + text[end:]
    return text.replace(
        "TARGETS: Pass `box_2d` ([ymin, xmin, ymax, xmax], 0-1000 on the latest frame) for every "
        "visible target in click, type_text, scroll, point_at and drag (`from_box_2d`/"
        "`to_box_2d`), described by its exact visible text.",
        "TARGETS: Pass `box_2d` ([ymin, xmin, ymax, xmax], 0-1000 on the latest frame) for every "
        "visible target in point_at and reply, described by its exact visible text.",
    )


# Live native-audio models reject TEXT output (1007), so spoken-pace transcription would make
# every on-screen answer crawl. Tool-call arguments arrive in one fast text burst instead.
REPLY_RULE_TEXT = (
    "\nANSWERS: Put every answer or remark for the user in ONE `reply` call (it appears instantly "
    "as a note; pass box_2d of the evidence it is about so the note sits beside it). Do not speak "
    "the answer and do not repeat it after the tool result. Use `reply` for short questions back "
    "to the user too. Call `reply` only AFTER the action tools of the turn have returned, never "
    "in the same batch as them, so it reports real results."
)
REPLY_RULE_VOICE = (
    "\nANSWERS: The user hears you. Answer aloud in 1-2 short sentences. Use `reply` only to "
    "show text that must be read (names, numbers, links), with box_2d of the evidence."
)


class GeminiConfigError(RuntimeError):
    """Raised when Gemini API credentials or Live model capabilities are unavailable."""


@dataclass(frozen=True, slots=True)
class ResolvedModels:
    """Resolved active model IDs discovered from Google AI Studio."""

    live_model: str
    fast_gate_model: str
    available_bidi_models: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class LiveToolCall:
    call_id: str
    name: str
    args: dict[str, Any]


@dataclass(frozen=True, slots=True)
class LiveAudioEvent:
    pcm24k: bytes


@dataclass(frozen=True, slots=True)
class LiveTextEvent:
    text: str


@dataclass(frozen=True, slots=True)
class LiveInputTranscriptEvent:
    text: str
    finished: bool = False


@dataclass(frozen=True, slots=True)
class LiveOutputTranscriptEvent:
    text: str


@dataclass(frozen=True, slots=True)
class LiveInterruptedEvent:
    reason: str = "server_barge_in"


@dataclass(frozen=True, slots=True)
class LiveToolCallEvent:
    calls: tuple[LiveToolCall, ...]


@dataclass(frozen=True, slots=True)
class LiveCancelledEvent:
    """Provider-supplied IDs made obsolete by a correction."""

    ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class LiveUsageEvent:
    """One raw provider observation. Counters may include retained history."""

    counters: dict[str, int]


@dataclass(frozen=True, slots=True)
class LiveTurnCompleteEvent:
    complete: bool = True


@dataclass(frozen=True, slots=True)
class LiveGoAwayEvent:
    """The server will close this connection soon; reconnect with the saved resumption handle."""

    time_left_ms: int


LiveServerEvent = (
    LiveAudioEvent
    | LiveTextEvent
    | LiveInputTranscriptEvent
    | LiveOutputTranscriptEvent
    | LiveCancelledEvent
    | LiveUsageEvent
    | LiveInterruptedEvent
    | LiveToolCallEvent
    | LiveTurnCompleteEvent
    | LiveGoAwayEvent
)


@dataclass(slots=True)
class LiveResumptionState:
    """Mutable session-resumption state shared by every session the live factory creates."""

    handle: str | None = None
    model_id: str | None = None
    # Models whose setup rejected TEXT output; later sessions go straight to AUDIO for them.
    text_rejected: set[str] = field(default_factory=set)


ToolScheduling = Literal["WHEN_IDLE", "SILENT", "INTERRUPT"]

_SCHEDULING_MAP: dict[str, types.FunctionResponseScheduling] = {
    "WHEN_IDLE": types.FunctionResponseScheduling.WHEN_IDLE,
    "SILENT": types.FunctionResponseScheduling.SILENT,
    "INTERRUPT": types.FunctionResponseScheduling.INTERRUPT,
}


class LiveSessionProtocol(Protocol):
    """Protocol satisfied by `GeminiLiveSession` and deterministic test doubles.

    There is deliberately no generic "send a text turn" method: background code must never
    inject user turns (that caused answer loops). `send_user_text` carries typed user input
    from the panel only.
    """

    async def send_audio_pcm16(self, pcm16_bytes: bytes) -> None: ...

    async def send_audio_stream_end(self) -> None: ...

    async def send_jpeg_frame(self, jpeg_bytes: bytes) -> None: ...

    async def send_user_text(self, text: str) -> None: ...

    async def send_tool_responses(
        self,
        responses: list[tuple[str, str, dict[str, Any]]],
        *,
        scheduling: ToolScheduling | None = None,
    ) -> None: ...

    def iter_events(self) -> AsyncIterator[LiveServerEvent]: ...


def _decl(
    name: str,
    description: str,
    properties: dict[str, types.Schema],
    required: list[str],
    *,
    behavior: types.Behavior | None = None,
) -> types.FunctionDeclaration:
    return types.FunctionDeclaration(
        name=name,
        description=description,
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties=properties,
            required=required,
        ),
        behavior=behavior,
    )


def _str(description: str, enum: list[str] | None = None) -> types.Schema:
    return types.Schema(type=types.Type.STRING, description=description, enum=enum)


def _bool(description: str) -> types.Schema:
    return types.Schema(type=types.Type.BOOLEAN, description=description)


def _str_list(description: str) -> types.Schema:
    return types.Schema(
        type=types.Type.ARRAY,
        items=types.Schema(type=types.Type.STRING),
        description=description,
    )


_BOX_2D_DESCRIPTION = (
    "Your best estimate of the target's bounding box in the latest screen frame, "
    "[ymin, xmin, ymax, xmax] 0-1000. Always include it when the target is visible."
)


def _box_2d(description: str = _BOX_2D_DESCRIPTION) -> types.Schema:
    return types.Schema(
        type=types.Type.ARRAY,
        items=types.Schema(type=types.Type.NUMBER),
        min_items=4,
        max_items=4,
        description=description,
    )


_EFFECT = types.Schema(
    type=types.Type.STRING,
    description=effects.SCHEMA_DESCRIPTION,
    enum=list(effects.EFFECT_NAMES),
)
_WINDOW_QUERY = _str("Optional window ID from list, process or title. Reuse IDs across steps.")
_MODIFIERS = _str_list("Optional modifier keys held during the action: SHIFT, CTRL, ALT, WIN.")
_BUTTON = _str("Mouse button.", ["left", "right", "middle"])

MANAGE_APP_OPERATIONS: tuple[str, ...] = (
    "open",
    "focus",
    "minimize",
    "maximize",
    "close",
    "close_tab",
    "tab_to_new_window",
    "snap_left",
    "snap_right",
    "snap_top_left",
    "snap_top_right",
    "snap_bottom_left",
    "snap_bottom_right",
    "list_tabs",
    "inspect",
    "select_tab",
    "youtube_search",
    "show_desktop",
    "dismiss_overlay",
    "list",
)

PANEL_POSITIONS: tuple[str, ...] = (
    "top_center",
    "top_left",
    "top_right",
    "bottom_center",
    "bottom_left",
    "bottom_right",
)

ACTION_SPEEDS: tuple[str, ...] = ("deliberate", "balanced", "fast")

KEEP_ALIVE_SILENCE = b"\x00\x00" * 320
"""20 ms of 16 kHz mono PCM16 silence."""
KEEP_ALIVE_AFTER_S = 45.0
"""Send the keep-alive once the client has been silent this long (the server gives up at 120 s)."""

DESKTOP_TOOL_NAMES: tuple[str, ...] = (
    "reply",
    "click",
    "type_text",
    "press_keys",
    "scroll",
    "drag",
    "point_at",
    "manage_app",
    "set_panel_style",
    "run_complex_task",
    "do_task",
    "generate_image",
    "app_script",
)


def script_apps_summary() -> str:
    """'Blender (Python ...), Adobe Photoshop (ExtendScript ...)...' for the app_script tool."""
    from skyfall_brain.os_control.live_creative import DEFAULT_SURFACES

    return "; ".join(f"{s.label} ({s.language.split(' (')[0]})" for s in DEFAULT_SURFACES)


def build_desktop_tools(
    *, async_tools: bool = False, script_apps: str = "", executor: bool = False
) -> list[types.Tool]:
    """Build the Live tools. No tool exposes raw coordinates except `drag.path_norm`.

    With `executor` the screen-input tools (click, type_text, press_keys, scroll, drag) are left
    out: the task agent, which sees the screen in full detail, does all on-screen work.

    `run_complex_task` is declared `NON_BLOCKING` only when the model supports asynchronous
    function calling (`async_tools=True`); otherwise the declaration stays blocking.
    """
    tools = _all_desktop_tools(async_tools=async_tools, script_apps=script_apps)
    if not executor:
        return tools
    return [
        types.Tool(
            function_declarations=[
                d
                for tool in tools
                for d in (tool.function_declarations or [])
                if d.name not in SCREEN_INPUT_TOOLS
            ]
        )
    ]


def _all_desktop_tools(*, async_tools: bool, script_apps: str) -> list[types.Tool]:
    complex_behavior = types.Behavior.NON_BLOCKING if async_tools else None
    script_apps = script_apps or script_apps_summary()
    return [
        types.Tool(
            function_declarations=[
                _decl(
                    "reply",
                    (
                        "Show your answer to the user as an on-screen note, instantly. Pass box_2d "
                        "of the thing the answer is about so the note appears beside it."
                    ),
                    {
                        "text": _str("The answer, 1-2 short sentences."),
                        "box_2d": _box_2d(
                            "Bounding box of the evidence the answer is about, [ymin, xmin, ymax, "
                            "xmax] 0-1000 on the latest frame. Omit if not about one place."
                        ),
                    },
                    ["text"],
                ),
                _decl(
                    "click",
                    "Click an on-screen element described in words (label, icon, tab title).",
                    {
                        "target": _str("What to click, described as it appears on screen."),
                        "box_2d": _box_2d(),
                        "button": _BUTTON,
                        "count": types.Schema(
                            type=types.Type.INTEGER,
                            description="1 = single, 2 = double, 3 = triple click.",
                            minimum=1,
                            maximum=3,
                        ),
                        "modifiers": _MODIFIERS,
                        "window_query": _WINDOW_QUERY,
                        "effect": _EFFECT,
                    },
                    ["target"],
                ),
                _decl(
                    "type_text",
                    "Type Unicode text, optionally clicking a described input field first.",
                    {
                        "text": _str("Exact text to type."),
                        "purpose": _str(
                            "Search replaces text only in a verified search field.", ["search", "text"]
                        ),
                        "target": _str("Optional input field to click before typing."),
                        "box_2d": _box_2d(),
                        "press_enter": types.Schema(
                            type=types.Type.BOOLEAN, description="Press Enter after typing."
                        ),
                        "clear_first": types.Schema(
                            type=types.Type.BOOLEAN, description="Select all and delete first."
                        ),
                        "window_query": _WINDOW_QUERY,
                        "effect": _EFFECT,
                    },
                    ["text"],
                ),
                _decl(
                    "press_keys",
                    "Press a keyboard chord such as ['CTRL', 'S'] or ['ALT', 'TAB'].",
                    {
                        "keys": _str_list("Keys pressed together, e.g. ['CTRL', 'SHIFT', 'T']."),
                        "window_query": _WINDOW_QUERY,
                        "effect": _EFFECT,
                    },
                    ["keys"],
                ),
                _decl(
                    "scroll",
                    (
                        "Scroll at a described target (or the current cursor). continuous=true keeps "
                        "scrolling until the user says stop; direction='stop' stops it."
                    ),
                    {
                        "direction": _str(
                            "Scroll direction, or 'stop' to end continuous scrolling.",
                            ["up", "down", "left", "right", "stop"],
                        ),
                        "amount": types.Schema(
                            type=types.Type.INTEGER,
                            description="Wheel notches 1-30 (default 5).",
                            minimum=1,
                            maximum=30,
                        ),
                        "target": _str("Optional area to scroll, e.g. 'the comments list'."),
                        "box_2d": _box_2d(),
                        "continuous": types.Schema(
                            type=types.Type.BOOLEAN,
                            description="Keep scrolling until stopped.",
                        ),
                        "window_query": _WINDOW_QUERY,
                    },
                    ["direction"],
                ),
                _decl(
                    "drag",
                    (
                        "Drag from one described element to another, or draw a freehand stroke on "
                        "a canvas with path_norm (normalized [0..1000] points)."
                    ),
                    {
                        "from_target": _str("Element to drag from."),
                        "to_target": _str("Element to drop onto."),
                        "from_box_2d": _box_2d(
                            _BOX_2D_DESCRIPTION.replace("the target's", "the drag source's")
                        ),
                        "to_box_2d": _box_2d(
                            _BOX_2D_DESCRIPTION.replace("the target's", "the drop target's")
                        ),
                        "path_norm": types.Schema(
                            type=types.Type.ARRAY,
                            items=types.Schema(
                                type=types.Type.ARRAY,
                                items=types.Schema(type=types.Type.NUMBER),
                            ),
                            description=("Freehand canvas stroke only: list of [x, y] points in [0..1000]."),
                        ),
                        "button": _BUTTON,
                        "modifiers": _MODIFIERS,
                        "window_query": _WINDOW_QUERY,
                    },
                    [],
                ),
                _decl(
                    "point_at",
                    (
                        "Show the user something: circle, arrow, box, pointer, or note on a described "
                        "element. kind='note' with label=<text> shows a free text note. It only "
                        "shows: it never clicks, plays, opens or changes anything, so never say you "
                        "did something after only pointing."
                    ),
                    {
                        "target": _str(
                            "What to point at, described as it appears on screen. "
                            "Use 'screen' for a note or a shape with no element (box_2d sets its "
                            "place and size: a bigger shape is a bigger box). dismiss=true with "
                            "target='screen' erases the drawings."
                        ),
                        "box_2d": _box_2d(
                            _BOX_2D_DESCRIPTION + " With target='screen' it says where a note goes."
                        ),
                        "kind": _str(
                            "Mark style (default circle).",
                            ["circle", "arrow", "box", "pointer", "note", "guide", "read", "ink"],
                        ),
                        "shape": _str(
                            "Star, heart, checkmark, underline, triangle, brackets, wave or cross."
                        ),
                        "color": _str("Ink color name or hex."),
                        "strokes": types.Schema(
                            type=types.Type.ARRAY,
                            items=types.Schema(
                                type=types.Type.ARRAY,
                                items=types.Schema(
                                    type=types.Type.ARRAY, items=types.Schema(type=types.Type.NUMBER)
                                ),
                            ),
                            description=(
                                "Ink strokes of [x,y] in 0..1000 relative to target, "
                                "or active window for target=screen. Up to 12 strokes, 256 points."
                            ),
                        ),
                        "label": _str("Caption shown next to the mark; the note text when kind='note'."),
                        "font_scale": types.Schema(
                            type=types.Type.NUMBER,
                            description="Note text scale 0.6 to 2.5. Target a note ID to resize.",
                        ),
                        "dismiss": types.Schema(
                            type=types.Type.BOOLEAN, description="Dismiss target note ID."
                        ),
                    },
                    ["target"],
                ),
                _decl(
                    "manage_app",
                    (
                        "Open (focuses the app if it is already running, else launches it), focus, "
                        "minimize, maximize, close, close_tab, snap, show the desktop, dismiss a "
                        "popup, or list windows. list_tabs and select_tab use visible tabs. "
                        "tab_to_new_window moves a tab (name; the current one without) into its "
                        "own window. 'Open N <site> windows' or 'in a new window': open with "
                        "new_window=true once per window, in the browser the user named. "
                        "youtube_search opens a results page in the specified browser. "
                        "Use window_query for the browser, name for query, URL or tab."
                    ),
                    {
                        "operation": _str(
                            "What to do. Inspect lists active controls.", list(MANAGE_APP_OPERATIONS)
                        ),
                        "destination": _str("What to open.", ["website", "folder", "app"]),
                        "name": _str(
                            "Window ID, app, tab title, search query, URL or path. For a window "
                            "the user only points at, pass their words: 'it' or 'that' (the window "
                            "SkyFall just opened or acted in), 'the other one' (the one before)."
                        ),
                        "window_query": _WINDOW_QUERY,
                        "side": _str(
                            "With open: put it on this half or corner of the screen in one step. A "
                            "website gets its own browser window there; other windows stay as they are.",
                            ["left", "right", "top_left", "top_right", "bottom_left", "bottom_right"],
                        ),
                        "new_window": _bool(
                            "With open of an app that is already running: open one more window of "
                            "it (another browser window) instead of bringing the existing one forward."
                        ),
                    },
                    ["operation"],
                ),
                _decl(
                    "set_panel_style",
                    "Change how SkyFall's reply panel looks and behaves. Pass only what changed.",
                    {
                        "font_scale": types.Schema(
                            type=types.Type.NUMBER,
                            description="Text size multiplier 0.6-2.5 (1.0 = default).",
                        ),
                        "text_color": _str("Text colour: CSS name or #RRGGBB."),
                        "bg_color": _str("Background colour: CSS name or #RRGGBB."),
                        "opacity": types.Schema(
                            type=types.Type.NUMBER, description="Panel opacity in percent 0-100."
                        ),
                        "position": _str("Panel position.", list(PANEL_POSITIONS)),
                        "max_lines": types.Schema(
                            type=types.Type.INTEGER, description="Transcript lines shown (1-12)."
                        ),
                        "voice_replies": types.Schema(
                            type=types.Type.BOOLEAN, description="Also speak replies aloud."
                        ),
                        "action_speed": _str("Mouse/action pace.", list(ACTION_SPEEDS)),
                    },
                    [],
                ),
                _decl(
                    "run_complex_task",
                    (
                        "Start a goal that needs real skill (Blender modelling, drawing, arranging "
                        "desktop icons) as a background task run by SkyFall's stronger planner. "
                        "It returns at once; the user's live commands keep working and go first. "
                        "Progress arrives as background_task in later results. cancel=true stops it."
                    ),
                    {
                        "goal": _str("The full user goal in one sentence."),
                        "app_name": _str("Target application, e.g. 'Blender', 'Paint'."),
                        "cancel": _bool("True to stop the running background task."),
                    },
                    ["goal"],
                    behavior=complex_behavior,
                ),
                _decl(
                    "do_task",
                    (
                        "Hand a whole multi-step goal to SkyFall's task agent, which reasons over "
                        "every screen and does all the steps itself until the goal is met (open "
                        "sites and apps, search, click, read, fill in). Use it for anything that "
                        "takes several steps or means finding or reading something, changing a "
                        "setting inside an app, saving a picture or file to the desktop or a "
                        "folder, and for work "
                        'across apps: moving a picture from one app to another ("put the image I '
                        'made in ChatGPT into Photoshop"), building something in Blender or '
                        'Photoshop "like that picture", or taking inspiration from the web and '
                        "applying it in an app. It returns at "
                        "once and later puts a [Task ...] note with the result into the "
                        "conversation. While it runs: note=<everything the user says about it, "
                        "corrections too>; cancel=true stops it."
                    ),
                    {
                        "goal": _str("The user's whole goal with every detail they gave."),
                        "note": _str("A correction or extra detail for the running task."),
                        "cancel": _bool("True to stop the running task."),
                    },
                    [],
                ),
                _decl(
                    "generate_image",
                    (
                        "Make a picture from a description. SkyFall picks the fastest way the user "
                        "already has: an AI chat app or tab already on screen that makes images "
                        "(ChatGPT, Gemini, Copilot...) unless it hit its usage limit, else its own "
                        "image API, else Gemini on the web. Pass service only when the user names one."
                    ),
                    {
                        "prompt": _str("What the image should show, in full detail."),
                        "service": _str(
                            "Only if the user named it: chatgpt, gemini, copilot, grok, meta, claude or api."
                        ),
                    },
                    ["prompt"],
                ),
                _decl(
                    "app_script",
                    (
                        "Build or change things in a creative app yourself, live: run ONE small step "
                        "of the app's own script language in the user's open app; the change shows "
                        "at once. Apps: " + script_apps + ". For any make/edit request there (model, "
                        "draw, lay out, animate, edit a timeline) start at once and keep calling, one "
                        "step per call (one object or one change, under 25 lines), until it is "
                        "complete; then say what you made in a few words. On an error, send the "
                        "corrected step. The first result gives the app's rules: follow them. "
                        "Messages starting [SkyFall status] Reviewer list fixes: make them. If the "
                        "result says the app takes no scripts here, work it like an expert: keyboard "
                        "shortcuts first (press_keys), then clicks."
                    ),
                    {
                        "goal": _str("The user's whole request in their words, the same for every step."),
                        "label": _str("What this step does, 3-6 words."),
                        "code": _str("The step's code. Omit to only read the app's state and rules."),
                        "app": _str("The app's name, only when it is not the one in front."),
                    },
                    ["goal", "label"],
                ),
            ]
        )
    ]


DESKTOP_TOOL_DECLARATIONS: list[types.Tool] = build_desktop_tools()


def load_gemini_api_key(env_path: Path = DEFAULT_ENV_PATH) -> str:
    """Load `GEMINI_API_KEY` from `.env` or environment without exposing its value."""
    if env_path.exists():
        load_dotenv(dotenv_path=env_path, override=False)
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key:
        raise GeminiConfigError(f"GEMINI_API_KEY is missing. Set it in {paths.ENV_FILE} before starting.")
    return key


def create_genai_client(
    *,
    env_path: Path = DEFAULT_ENV_PATH,
    api_version: str = "v1beta",
) -> genai.Client:
    """Construct a `google.genai.Client` loaded strictly from the SkyFall `.env` file."""
    api_key = load_gemini_api_key(env_path)
    return genai.Client(api_key=api_key, http_options={"api_version": api_version})


def create_fast_grounder_client(
    *,
    env_path: Path = DEFAULT_ENV_PATH,
    api_version: str = "v1beta",
    timeout_ms: int = 3500,
) -> genai.Client:
    """Zero-retry fast `genai.Client` (`attempts=1`) so `503` fails over in <150ms."""
    api_key = load_gemini_api_key(env_path)
    return genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(
            api_version=api_version,
            timeout=timeout_ms,
            retry_options=types.HttpRetryOptions(attempts=1),
        ),
    )


def _strip_models_prefix(name: str) -> str:
    return name.removeprefix("models/")


async def resolve_models(
    client: genai.Client,
    *,
    preferred_live: str = "gemini-4-live",
    preferred_gate: str = "gemini-4-hydrogen",
    fallback_gate: str = "gemini-3.8-flash",
    ledger: QuotaLedger | None = None,
    probe: bool = False,
) -> ResolvedModels:
    """Query Google AI Studio model catalog and select best live-bidi & gate models.

    The quick-check (gate) model is the first listed one that the shared quota record does not
    mark as out of quota, overloaded or gone. With `probe`, each candidate in turn also has to
    answer a one-token request, so a model whose quota ran out since the last run is skipped at
    startup instead of failing on every lookup.
    """
    bidi_models: list[str] = []
    gen_models: list[str] = []

    async def list_models() -> None:
        pager = await client.aio.models.list()
        async for model in pager:
            short_name = _strip_models_prefix(model.name or "")
            actions = set(model.supported_actions or [])
            if "bidiGenerateContent" in actions:
                bidi_models.append(short_name)
            if "generateContent" in actions:
                gen_models.append(short_name)

    try:
        await asyncio.wait_for(list_models(), timeout=MODEL_LIST_TIMEOUT_S)
    except TimeoutError as exc:
        raise GeminiConfigError(
            f"Could not reach Google's Gemini service within {MODEL_LIST_TIMEOUT_S:.0f} s. "
            "Check the internet connection (a firewall, VPN or proxy may be blocking "
            "generativelanguage.googleapis.com) and start SkyFall again."
        ) from exc

    if not bidi_models:
        raise GeminiConfigError(
            "No models supporting `bidiGenerateContent` were returned by Google AI Studio."
        )

    live_order = [preferred_live, *LIVE_MODEL_CANDIDATES]
    chosen_live = next((m for m in live_order if m in bidi_models), bidi_models[0])

    gate_order = [preferred_gate, fallback_gate, *GATE_MODEL_CANDIDATES]
    listed = list(dict.fromkeys(m for m in gate_order if m in gen_models))
    default_gate = gen_models[0] if gen_models else chosen_live
    record = ledger if ledger is not None else shared_ledger()
    usable = record.filter(listed) or listed
    chosen_gate = usable[0] if usable else default_gate
    if probe and usable:
        # All candidates at once, so startup waits one probe time at most, not one per model.
        answers = await asyncio.gather(*(_gate_answers(client, gate, record) for gate in usable))
        chosen_gate = next((gate for gate, ok in zip(usable, answers, strict=True) if ok), chosen_gate)

    return ResolvedModels(
        live_model=chosen_live,
        fast_gate_model=chosen_gate,
        available_bidi_models=tuple(bidi_models),
    )


async def _gate_answers(client: genai.Client, model: str, ledger: QuotaLedger) -> bool:
    """One tiny request: does `model` answer now? Quota, overload and gone errors are recorded."""
    try:
        await asyncio.wait_for(
            client.aio.models.generate_content(
                model=model,
                contents="Reply with OK.",
                config=types.GenerateContentConfig(max_output_tokens=4, temperature=0.0),
            ),
            timeout=GATE_PROBE_TIMEOUT_S,
        )
    except TimeoutError:
        return False
    except Exception as exc:
        ledger.record_error(model, str(exc))
        return False
    if not ledger.available(model):
        ledger.record_ok(model)
    return True


def parse_duration_ms(raw: object) -> int:
    """Parse a protobuf duration (`"12.5s"`, `"750ms"`, a number of seconds or a timedelta) to ms."""
    if raw is None:
        return 0
    total_seconds = getattr(raw, "total_seconds", None)
    if callable(total_seconds):
        secs = total_seconds()
        return max(0, round(float(secs) * 1000.0)) if isinstance(secs, int | float) else 0
    if isinstance(raw, bool):
        return 0
    if isinstance(raw, int | float):
        return max(0, round(float(raw) * 1000.0))
    text = str(raw).strip().lower()
    try:
        if text.endswith("ms"):
            return max(0, round(float(text[:-2])))
        if text.endswith("s"):
            return max(0, round(float(text[:-1]) * 1000.0))
        return max(0, round(float(text) * 1000.0))
    except ValueError:
        return 0


def _is_modality_rejection(exc: BaseException) -> bool:
    """True when the server refused the TEXT setup itself (close 1007 / invalid argument).

    Network blips and timeouts are not rejections: they must not pin the model to AUDIO.
    """
    text = f"{type(exc).__name__} {exc}"
    return any(m in text for m in ("1007", "INVALID_ARGUMENT", "invalid argument", "modalit"))


class GeminiLiveSession:
    """Async context manager wrapping `client.aio.live.connect(...)` WebSocket streaming.

    Sessions use sliding-window context compression (so audio+video sessions are not capped at
    ~2 minutes) and session resumption: `resumption.handle` is refreshed from every resumable
    `session_resumption_update`, and a new session created with the same `LiveResumptionState`
    resumes the conversation instead of starting fresh.
    """

    def __init__(
        self,
        client: genai.Client,
        *,
        model_id: str,
        fallback_models: tuple[str, ...] = (),
        media_resolution: types.MediaResolution | MediaResolutionName = (
            types.MediaResolution.MEDIA_RESOLUTION_MEDIUM
        ),
        system_instruction: str = SYSTEM_INSTRUCTION_LIVE,
        text_replies: bool = False,
        context_trigger_tokens: int = 24_000,
        context_target_tokens: int = 12_000,
        resumption: LiveResumptionState | None = None,
        async_tools: bool = False,
        endpoint_ms: int = 220,
        script_apps: str = "",
        executor: bool = False,
        speech_languages: Sequence[str] = (),
    ) -> None:
        self._speech_languages = tuple(speech_languages)
        self._client = client
        self._script_apps = script_apps
        self._executor = executor
        if executor and system_instruction == SYSTEM_INSTRUCTION_LIVE:
            system_instruction = live_instruction(executor=True)
        self._model_id = model_id
        self._fallback_models = tuple(m for m in fallback_models if m and m != model_id)
        self._media_resolution = (
            media_resolution_from_name(media_resolution)
            if isinstance(media_resolution, str) and not isinstance(media_resolution, types.MediaResolution)
            else media_resolution
        )
        self._system_instruction = system_instruction + (
            REPLY_RULE_TEXT if text_replies else REPLY_RULE_VOICE
        )
        self._text_requested = text_replies
        self._text_mode = text_replies
        # True when the last connect resumed the previous session (context kept).
        self.resumed = False
        self._trigger_tokens = max(1, context_trigger_tokens)
        target = max(1, context_target_tokens)
        # The target must sit below the trigger or compression would never shrink anything.
        self._target_tokens = target if target < self._trigger_tokens else max(1, self._trigger_tokens // 2)
        self._resumption = resumption if resumption is not None else LiveResumptionState()
        self._async_tools = async_tools
        self._endpoint_ms = endpoint_ms
        self._exit_stack: AsyncExitStack | None = None
        self._session: Any = None
        self._send_lock = asyncio.Lock()
        self._last_send = time.monotonic()

    @property
    def model_id(self) -> str:
        return self._model_id

    @property
    def text_mode(self) -> bool:
        """True when the connected (or, before connecting, requested) response modality is TEXT."""
        return self._text_mode

    @property
    def supports_async_tools(self) -> bool:
        return self._async_tools

    @property
    def resumption(self) -> LiveResumptionState:
        return self._resumption

    def build_connect_config(self, *, text_mode: bool | None = None) -> types.LiveConnectConfig:
        """Build the `LiveConnectConfig` (modality, compression, resumption, the 9 tools).

        TEXT mode sends text parts as they are generated and omits output transcription; AUDIO mode
        keeps output transcription because the transcript is the only text the model produces.
        """
        text = self._text_mode if text_mode is None else text_mode
        return types.LiveConnectConfig(
            response_modalities=[types.Modality.TEXT if text else types.Modality.AUDIO],
            media_resolution=self._media_resolution,
            tools=[
                *build_desktop_tools(
                    async_tools=self._async_tools, script_apps=self._script_apps, executor=self._executor
                )
            ],
            realtime_input_config=types.RealtimeInputConfig(
                automatic_activity_detection=types.AutomaticActivityDetection(
                    silence_duration_ms=self._endpoint_ms, prefix_padding_ms=80
                )
            ),
            input_audio_transcription=types.AudioTranscriptionConfig(
                language_codes=list(self._speech_languages) or None
            ),
            output_audio_transcription=None if text else types.AudioTranscriptionConfig(),
            system_instruction=types.Content(parts=[types.Part.from_text(text=self._system_instruction)]),
            context_window_compression=types.ContextWindowCompressionConfig(
                trigger_tokens=self._trigger_tokens,
                sliding_window=types.SlidingWindow(target_tokens=self._target_tokens),
            ),
            session_resumption=types.SessionResumptionConfig(handle=self._resumption.handle),
        )

    def _connect_attempts(self) -> list[tuple[str, bool, bool]]:
        """Ordered `(model, text_mode, resume)` attempts for `__aenter__`."""
        models = (self._model_id, *self._fallback_models)
        owner = self._resumption.model_id or self._model_id

        def modes(model: str) -> list[bool]:
            if self._text_requested and model not in self._resumption.text_rejected:
                return [True, False]
            return [False]

        attempts = [(model, text, False) for model in models for text in modes(model)]
        # A resumption handle belongs to the model that issued it. A rejected handle
        # must not poison the fresh connection or travel to a fallback model.
        if self._resumption.handle and owner in models:
            attempts = [(owner, text, True) for text in modes(owner)] + attempts
        return attempts

    async def __aenter__(self) -> GeminiLiveSession:
        last_exc: Exception | None = None
        text_failed: set[str] = set()
        for candidate, text, resume in self._connect_attempts():
            if not resume:
                self._resumption.handle = None
                self._resumption.model_id = None
            config = self.build_connect_config(text_mode=text)
            stack = AsyncExitStack()
            try:
                self._session = await stack.enter_async_context(
                    self._client.aio.live.connect(model=candidate, config=config)
                )
            except Exception as exc:
                last_exc = exc
                await stack.aclose()
                if self._speech_languages and _is_modality_rejection(exc):
                    # The language hints may be what the server refused: connect without them.
                    _LOG.info(
                        "Live setup refused with language hints %s; retrying without",
                        self._speech_languages,
                    )
                    self._speech_languages = ()
                    stack = AsyncExitStack()
                    try:
                        self._session = await stack.enter_async_context(
                            self._client.aio.live.connect(
                                model=candidate, config=self.build_connect_config(text_mode=text)
                            )
                        )
                    except Exception as retry_exc:
                        last_exc = retry_exc
                        await stack.aclose()
                    else:
                        self._model_id = candidate
                        self._text_mode = text
                        self.resumed = resume
                        self._exit_stack = stack
                        return self
                if text and _is_modality_rejection(exc):
                    text_failed.add(candidate)
                if text:
                    _LOG.info(
                        "Live TEXT setup failed on %s (%s); trying AUDIO", candidate, type(exc).__name__
                    )
                continue
            if not text and candidate in text_failed:
                # TEXT failed but AUDIO connected: the model rejects TEXT, not a transient outage.
                self._resumption.text_rejected.add(candidate)
            self._model_id = candidate
            self._text_mode = text
            self.resumed = resume
            self._exit_stack = stack
            if (candidate, text) not in _LOGGED_MODES:
                _LOGGED_MODES.add((candidate, text))
                _LOG.info(
                    "Live session model=%s response_modality=%s", candidate, "TEXT" if text else "AUDIO"
                )
            return self
        if last_exc is None:
            raise GeminiConfigError("No Live model candidates were configured")
        raise last_exc

    async def __aexit__(self, *exc_info: object) -> None:
        if self._exit_stack is not None:
            await self._exit_stack.aclose()
            self._exit_stack = None
        self._session = None

    @asynccontextmanager
    async def _sending(self) -> AsyncIterator[None]:
        """One message at a time on the socket; remembers when the client last spoke."""
        async with self._send_lock:
            try:
                yield
            finally:
                self._last_send = time.monotonic()

    @property
    def idle_s(self) -> float:
        """Seconds since anything was sent. The server closes a session after 120 s of client
        silence ("1008 Session closed due to client inactivity")."""
        return time.monotonic() - self._last_send

    async def keep_alive(self) -> None:
        """Send 20 ms of digital silence (not the microphone) so an idle session stays open.
        Silence never starts a turn, so the model does not react to it."""
        sess = self._require_session()
        async with self._sending():
            await sess.send_realtime_input(
                audio=types.Blob(data=KEEP_ALIVE_SILENCE, mime_type="audio/pcm;rate=16000")
            )

    def _require_session(self) -> Any:
        if self._session is None:
            raise RuntimeError("GeminiLiveSession is not connected")
        return self._session

    async def send_audio_pcm16(self, pcm16_bytes: bytes) -> None:
        """Stream a 16 kHz mono PCM16 audio chunk over the active Live WebSocket."""
        if not pcm16_bytes:
            return
        sess = self._require_session()
        async with self._sending():
            await sess.send_realtime_input(
                audio=types.Blob(data=pcm16_bytes, mime_type="audio/pcm;rate=16000")
            )

    async def send_audio_stream_end(self) -> None:
        """Notify server VAD that the user speech burst ended."""
        sess = self._require_session()
        async with self._sending():
            await sess.send_realtime_input(audio_stream_end=True)

    async def send_jpeg_frame(self, jpeg_bytes: bytes) -> None:
        """Stream a desktop JPEG frame."""
        if not jpeg_bytes:
            return
        sess = self._require_session()
        async with self._sending():
            await sess.send_realtime_input(video=types.Blob(data=jpeg_bytes, mime_type="image/jpeg"))

    async def send_user_text(self, text: str) -> None:
        """Send text the user typed into the panel. Never used for background context."""
        clean = text.strip()
        if not clean:
            return
        sess = self._require_session()
        async with self._sending():
            await sess.send_realtime_input(text=clean)

    async def send_context_note(self, text: str, *, respond: bool = False) -> None:
        """Tell the model something that happened (a background task ended, a reviewer's notes).

        By default no turn starts: it answers from it when the user asks, and does not speak up
        on its own. With `respond` the model acts on it now (used for fixes it should make)."""
        clean = text.strip()
        if not clean:
            return
        sess = self._require_session()
        async with self._sending():
            await sess.send_client_content(
                turns=[
                    types.Content(role="user", parts=[types.Part.from_text(text=f"[SkyFall status] {clean}")])
                ],
                turn_complete=respond,
            )

    async def seed_history(self, lines: list[str]) -> None:
        """Give a fresh session the recent conversation as context, without starting a turn.

        Used only after a dropped connection that could not be resumed, so the model knows
        what was already done. `turn_complete=False` means the model does not answer it.
        """
        if not lines:
            return
        sess = self._require_session()
        note = (
            "Context: the connection dropped and this is a new session. Recent conversation "
            "(already handled; do NOT act on it, wait for the user's next request):\n" + "\n".join(lines)
        )
        async with self._sending():
            await sess.send_client_content(
                turns=[types.Content(role="user", parts=[types.Part.from_text(text=note)])],
                turn_complete=False,
            )

    async def send_tool_responses(
        self,
        responses: list[tuple[str, str, dict[str, Any]]],
        *,
        scheduling: ToolScheduling | None = None,
    ) -> None:
        """Send `FunctionResponse` payloads.

        `scheduling` is attached only when this session was created with `async_tools=True`:
        models without asynchronous function calling close the socket (1007) on it.
        """
        if not responses:
            return
        sess = self._require_session()
        sched = (
            _SCHEDULING_MAP[scheduling]
            if scheduling is not None and self._async_tools and scheduling in _SCHEDULING_MAP
            else None
        )
        fn_resps: list[types.FunctionResponse] = []
        for call_id, name, payload in responses:
            if sched is not None:
                fn_resps.append(
                    types.FunctionResponse(id=call_id, name=name, response=payload, scheduling=sched)
                )
            else:
                fn_resps.append(types.FunctionResponse(id=call_id, name=name, response=payload))
        async with self._sending():
            await sess.send_tool_response(function_responses=fn_resps)

    def _note_resumption_update(self, msg: Any) -> None:
        upd = getattr(msg, "session_resumption_update", None)
        if upd is None:
            return
        new_handle = getattr(upd, "new_handle", None)
        if getattr(upd, "resumable", False) and new_handle:
            self._resumption.handle = str(new_handle)
            self._resumption.model_id = self._model_id

    async def iter_events(self) -> AsyncIterator[LiveServerEvent]:
        """Yield normalized server events across multiple turns until WebSocket closes."""
        sess = self._require_session()
        while self._session is not None:
            received_any = False
            async for msg in sess.receive():
                received_any = True
                self._note_resumption_update(msg)
                cancel = getattr(msg, "tool_call_cancellation", None)
                if cancel is not None and cancel.ids:
                    yield LiveCancelledEvent(tuple(str(i) for i in cancel.ids))
                usage = getattr(msg, "usage_metadata", None)
                if usage is not None:
                    counters: dict[str, int] = {}
                    for key in (
                        "prompt_token_count",
                        "response_token_count",
                        "cached_content_token_count",
                        "thoughts_token_count",
                        "tool_use_prompt_token_count",
                        "total_token_count",
                    ):
                        value = getattr(usage, key, None)
                        if isinstance(value, int):
                            counters[key] = value
                    for direction in ("prompt", "response"):
                        for part in getattr(usage, f"{direction}_tokens_details", None) or ():
                            modality = getattr(part, "modality", None)
                            count = getattr(part, "token_count", None)
                            if modality and isinstance(count, int):
                                counters[f"{direction}_{modality}"] = count
                    if counters:
                        yield LiveUsageEvent(counters)
                sc = getattr(msg, "server_content", None)
                if sc is not None:
                    if getattr(sc, "interrupted", False):
                        yield LiveInterruptedEvent()
                    in_tr = getattr(sc, "input_transcription", None)
                    if in_tr is not None and (
                        getattr(in_tr, "text", None) or getattr(in_tr, "finished", False)
                    ):
                        yield LiveInputTranscriptEvent(
                            text=str(in_tr.text or ""), finished=bool(getattr(in_tr, "finished", False))
                        )
                    out_tr = getattr(sc, "output_transcription", None)
                    if out_tr is not None and getattr(out_tr, "text", None):
                        yield LiveOutputTranscriptEvent(text=str(out_tr.text))
                    model_turn = getattr(sc, "model_turn", None)
                    if model_turn is not None and getattr(model_turn, "parts", None):
                        for part in model_turn.parts:
                            text = getattr(part, "text", None)
                            if text and not getattr(part, "thought", False):
                                yield LiveTextEvent(text=str(text))
                            inline_data = getattr(part, "inline_data", None)
                            if inline_data is not None and getattr(inline_data, "data", None):
                                yield LiveAudioEvent(pcm24k=bytes(inline_data.data))
                    if getattr(sc, "turn_complete", False):
                        yield LiveTurnCompleteEvent()

                tc = getattr(msg, "tool_call", None)
                if tc is not None and getattr(tc, "function_calls", None):
                    calls: list[LiveToolCall] = []
                    for fc in tc.function_calls:
                        calls.append(
                            LiveToolCall(
                                call_id=str(getattr(fc, "id", "") or ""),
                                name=str(getattr(fc, "name", "") or ""),
                                args=dict(getattr(fc, "args", None) or {}),
                            )
                        )
                    if calls:
                        yield LiveToolCallEvent(calls=tuple(calls))

                go_away = getattr(msg, "go_away", None)
                if go_away is not None:
                    yield LiveGoAwayEvent(time_left_ms=parse_duration_ms(getattr(go_away, "time_left", None)))
            if not received_any:
                break


def downscale_live_jpeg(jpeg_bytes: bytes, max_width: int = 960) -> bytes:
    """Python fallback downscale for daemons without `request_frame_ex` (Rust does it otherwise)."""
    if not jpeg_bytes:
        return jpeg_bytes
    try:
        with Image.open(io.BytesIO(jpeg_bytes)) as img:
            w, h = img.size
            if w <= max_width:
                return jpeg_bytes
            scaled_h = max(16, round(h * (max_width / w)))
            resized = img.convert("RGB").resize((max_width, scaled_h), Image.Resampling.BILINEAR)
            out = io.BytesIO()
            resized.save(out, format="JPEG", quality=74)
            return out.getvalue()
    except Exception:
        return jpeg_bytes


def create_tier2_safety_verifier(
    client: genai.Client,
    *,
    model_id: str,
    fallback_models: tuple[str, ...] = (
        "gemini-3.8-flash",
        "gemini-3.1-flash-lite",
        "gemini-2.5-flash",
    ),
    ledger: QuotaLedger | None = None,
) -> Tier2Verifier:
    """Build a stateless `<500ms` zero-thinking Tier-2 verifier with instant model cascade.

    Models the shared quota record marks as unusable are skipped, so an exhausted model costs
    one failed call, not one per checked action."""
    record = ledger if ledger is not None else shared_ledger()
    candidates: list[str] = [model_id]
    for m in fallback_models:
        if m and m not in candidates:
            candidates.append(m)

    async def _verify(
        static_prefix: str,
        action: InputAction,
        uia_snapshot: UiaTreeSnapshot | None,
    ) -> PolicyDecision:
        compact_nodes = (
            [
                {
                    "name": n.name,
                    "automation_id": n.automation_id,
                    "type": n.control_type,
                    "bounds": n.bounds.model_dump(),
                }
                for n in uia_snapshot.nodes[:25]
            ]
            if uia_snapshot is not None
            else []
        )
        prompt = (
            f"{static_prefix}\n\n"
            f"EVALUATE_ACTION:\n"
            f"window_title={uia_snapshot.window_title if uia_snapshot else 'Unknown'}\n"
            f"action={action.model_dump_json()}\n"
            f"uia_context={json.dumps(compact_nodes, ensure_ascii=False)}\n"
        )
        last_exc_name = "UnknownError"
        for cand_model in record.filter(candidates) or candidates:
            try:
                resp = await client.aio.models.generate_content(
                    model=cand_model,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                        temperature=0.0,
                        max_output_tokens=120,
                        thinking_config=types.ThinkingConfig(thinking_budget=0),
                    ),
                )
                parsed = json.loads(resp.text or "{}")
                verdict_raw = str(parsed.get("verdict", "require_confirmation")).lower()
                verdict = (
                    PolicyVerdict(verdict_raw)
                    if verdict_raw in ("allow", "require_confirmation", "deny")
                    else PolicyVerdict.REQUIRE_CONFIRMATION
                )
                reason = str(parsed.get("reason", "Tier-2 safety evaluation"))
                return PolicyDecision(verdict=verdict, tier=2, reason=reason)
            except Exception as exc:
                last_exc_name = type(exc).__name__
                record.record_error(cand_model, str(exc))
                continue
        return PolicyDecision(
            verdict=PolicyVerdict.REQUIRE_CONFIRMATION,
            tier=2,
            reason=f"Tier-2 verifier unavailable ({last_exc_name}); requiring confirmation",
        )

    return _verify
