"""Windows adapter for Freefall v0.2.0 instant commands (MIT).

Copyright (c) 2026 Freefall contributors. See third_party/freefall/LICENSE.
Adapted from src/freefall/instant.py at e92774592e0f7502c630040acdf3fe2df6da1872.
Only explicit typed commands enter this path. Speech chunks already belong to Live.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from skyfall_brain.ink import SHAPES
from skyfall_brain.providers.gemini_live import LiveToolCall

REPEAT_WINDOW_S = 15.0
DEFAULT_NOTCHES = 3
MAX_NOTCHES = 30
PAGE_FRACTION = 0.85  # a page: this much of the frame height, so a little context stays
MAX_PAGES = 10

# Words that make a phrase a task for the model rather than an instant command.
_TASKY = re.compile(
    r"\b(and|then|in|into|on|onto|to|with|for|from|at|about|after|before|until|so|that|which|if)\b|[,;:!?]",
    re.I,
)
_POLITE = re.compile(
    r"^(?:please\s+|hey\s+(?:freefall|skyfall)[,\s]+|(?:freefall|skyfall)[,\s]+|can you\s+|could you\s+)+",
    re.I,
)
_SCROLL = re.compile(
    r"^scroll\s+(up|down)(?:\s+(?:by\s+)?(\d{1,3})(?:\s+(?:times|notches|steps|lines))?|\s+(a\s+(?:little\s+)?bit|a\s+little|a\s+lot|more))?$",
    re.I,
)
_NUM = {"a": 1, "one": 1, "1": 1, "two": 2, "three": 3, "four": 4, "five": 5}
_PAGE_SCROLL = re.compile(
    r"^(?:scroll|go|move)\s+(up|down)\s+(?:by\s+)?"
    r"(?:(half)\s+(?:a\s+|of\s+a\s+)?|(a|one|two|three|four|five|\d{1,2})\s+(?:full\s+|whole\s+|entire\s+)?)"
    r"(?:page|screen)s?$",
    re.I,
)
_PAGE_KEY = re.compile(r"^page\s+(up|down)$", re.I)
_ANOTHER_PAGE = re.compile(
    r"^(?:another|one\s+more|next)\s+(?:full\s+)?(?:page|screen)$|^another(?:\s+one)?$", re.I
)
_TAB = re.compile(r"^(?:(?:go|switch)\s+to\s+)?(?:the\s+)?(next|previous|prev)\s+tab$", re.I)
# A whole window by its app name: "minimize YouTube", "switch to OBS", "bring up Blender".
_WINDOW_OP = re.compile(
    r"^(?:(?P<op>minimi[sz]e|maximi[sz]e|restore)|switch to|focus|bring up)\s+"
    r"(?:the\s+|my\s+)?(?P<name>[a-z0-9][a-z0-9 .'+-]{1,39}?)(?:\s+(?:window|app|itself))?$"
)
_ALL_WINDOWS = re.compile(r"(?:all\s+)?(?:the\s+)?(?:windows|everything|all|all apps|apps)")
_ONE_WINDOW = re.compile(r"(?:this|that|the|current|active|front)?\s*window")
_ZOOM = re.compile(r"^zoom\s+(in|out)$", re.I)


def point_subject(words: str) -> str:
    """The thing to mark in 'circle me where my YouTube icon is?': 'my YouTube icon'."""
    text = words.strip().rstrip("?.!").strip()
    text = re.sub(r"^(?:for me\s+|me\s+)?(?:where\s+(?:is\s+|are\s+)?)?", "", text, flags=re.I)
    text = re.sub(r"\s+(?:is|are)(?:\s+located)?$|\s+for me$|\s+please$", "", text, flags=re.I)
    return text.strip()


_REPEAT = re.compile(
    r"^(?:(again|once\s+more|one\s+more\s+time|keep\s+going|keep\s+scrolling|scroll\s+more|more)"
    r"|((?:a\s+)?(?:little|tiny|bit|wee)(?:\s+bit)?\s+more))$",
    re.I,
)


@dataclass(frozen=True, slots=True)
class ScrollMemory:
    at: float
    window_id: str
    notches: int


def _clean(text: str) -> str:
    s = text.strip().replace("\u2019", "'")
    s = _POLITE.sub("", s)
    s = re.sub(r",?\s+please[.!]*$", "", s, flags=re.I)
    return s.rstrip(" .!").strip()


_APPS = {
    "zen": "zen",
    "zen browser": "zen",
    "firefox": "firefox",
    "chrome": "chrome",
    "google chrome": "chrome",
    "edge": "msedge",
    "microsoft edge": "msedge",
    "brave": "brave",
    "notepad": "notepad",
    "calculator": "calculator",
    "paint": "paint",
}
_SEARCH = re.compile(
    r"(?:(?:open|launch)\s+(?:the\s+)?(?P<browser>zen(?: browser)?|firefox|chrome|edge|brave)"
    r"(?:,\s*|\s+(?:and |then )?))?"
    r"(?:(?:open\s+(?:my\s+)?youtube(?:,\s*|\s+(?:and |then )?)search(?:\s+for)?)"
    r"|(?:search\s+(?:on\s+)?youtube\s+for))\s+(?P<query>[^,;!?]{1,160})",
    re.I,
)


def match(text: str, *, now: float, previous: ScrollMemory | None = None) -> LiveToolCall | None:
    """Map a complete instruction to one existing tool, never a prefix of a compound task."""
    if len(text) > 300 or not text.isprintable():
        return None
    s = _clean(text)
    low = s.lower()
    verb, _, rest = low.partition(" ")
    rest = rest.strip()

    def manage(op: str, **args: Any) -> LiveToolCall:
        return LiveToolCall("instant", "manage_app", {"operation": op, **args})

    def wheel(n: int = 0, pages: float = 0.0, ref: str | None = None) -> LiveToolCall:
        return LiveToolCall(
            "instant",
            "scroll",
            {
                "direction": "down" if (n or pages) > 0 else "up",
                "amount": abs(n),
                "window_query": ref,
                "_pages": abs(pages),
            },
        )

    scoped = re.fullmatch(r"in (win-\d+),?\s+(.+)", s, re.I)
    if scoped:
        body = scoped[2]
        if body.casefold().startswith("in "):
            return None
        call = match(body, now=now)
        if (
            call
            and call.name == "manage_app"
            and not call.args.get("window_query")
            and call.args["operation"] in {"list_tabs", "select_tab", "youtube_search"}
        ):
            call.args["window_query"] = scoped[1].lower()
            return call
        return None
    video = re.fullmatch(
        r'play (?:the )?(?:youtube )?video (?:called |titled )?["“]?(.{5,130}?)["”]?', s, re.I
    )
    if video and not re.search(r"\b(?:then|after|before|and|until)\b", video[1], re.I):
        return LiveToolCall("instant", "click", {"target": video[1], "_video": True})
    resize = re.fullmatch(
        r"(?:snap|move|resize) (?:this|the|current|active) window (?:to |on )?(?:the )?"
        r"(left|right)(?: half| side)?(?: of (?:the )?screen)?",
        low,
    )
    if resize:
        return manage("snap_" + resize[1], name="current window")
    size = re.fullmatch(r"(maximize|restore|minimize) (?:this|the|current|active) window", low)
    if size:
        return manage(size[1], name="current window")
    if re.fullmatch(
        r"(?:read (?:the )?(?:visible text|text on (?:the )?screen|screen)|"
        r"what(?: is|'s) written (?:here|on (?:the )?screen))\??",
        low,
    ):
        return LiveToolCall("instant", "point_at", {"kind": "read", "target": "screen"})
    if low in {"show windows", "list windows", "list apps"}:
        return manage("list")
    if low in {"show tabs", "list tabs", "list browser tabs"}:
        return manage("list_tabs")
    tab = re.fullmatch(r"(?:switch to|select) (?:the )?tab (.{1,100})", s, re.I)
    if tab and not _TASKY.search(tab[1]):
        return manage("select_tab", name=tab[1])
    window = _WINDOW_OP.fullmatch(low)
    if window:
        name = window["name"].strip()
        if window["op"] == "minimize" and _ALL_WINDOWS.fullmatch(name):
            return manage("show_desktop")
        if _ONE_WINDOW.fullmatch(name):
            # "the window", "this window": the one in front, never an app called "Window...".
            return manage(window["op"], name="current window") if window["op"] else None
        if _ALL_WINDOWS.fullmatch(name):
            return None
        if name and not _TASKY.search(name) and not re.search(r"\b(?:tab|tabs|desktop)\b", name):
            op = (window["op"] or "focus").replace("maximise", "maximize").replace("minimise", "minimize")
            return manage(op, name=name)
    search = _SEARCH.fullmatch(s)
    if search and not re.search(r"\b(and|then|after|before|until)\b", search["query"], re.I):
        browser = _APPS.get((search["browser"] or "").lower())
        return manage("youtube_search", name=search["query"].strip(), window_query=browser)
    if verb == "open" and rest:
        name = re.sub(r"^(the|my)\s+", "", rest).strip()
        name = re.sub(r"\s+(app|application)$", "", name).strip()
        if name in _APPS:
            return manage("open", name=_APPS[name])
    if low in {"open youtube", "open my youtube"}:
        return manage("open", name="https://www.youtube.com/")
    note = re.fullmatch(r"(dismiss|enlarge|shrink) (note-\d+)", low)
    if note:
        return LiveToolCall(
            "instant",
            "point_at",
            {
                "target": note[2],
                "dismiss": note[1] == "dismiss",
                "font_scale": 1.5 if note[1] == "enlarge" else 0.85,
            },
        )
    caption = re.fullmatch(
        r"(?:show (?:me )?(?:the )?(?:text|note)|display (?:text|note)|write a note)\s*[: ]\s*(.{1,240})",
        s,
        re.I,
    )
    if caption:
        return LiveToolCall(
            "instant",
            "point_at",
            {"kind": "note", "target": "screen", "label": caption[1].strip('"'), "move_cursor": False},
        )
    shape = re.fullmatch(
        r"(?:draw|sketch|trace) (?:a |an )?(?:(red|blue|green|pink|yellow|orange|purple|white|black|cyan) )?"
        r"(" + "|".join(SHAPES) + r")(?: (?:on|around|over|under) (.{1,120}))?",
        s,
        re.I,
    )
    under = re.fullmatch(r"underline (.{1,120})", s, re.I)
    if shape or under:
        subject = (shape[3] or "screen") if shape else (under[1] if under else "")
        if re.search(r"\b(and|then|after|before|until|while|instead)\b|[,;]", subject, re.I):
            return None
        if subject.casefold() in {"the screen", "this window", "my screen", "the window"}:
            subject = "screen"
        return LiveToolCall(
            "instant",
            "point_at",
            {
                "target": subject,
                "kind": "ink",
                "shape": shape[2].lower() if shape else "underline",
                "color": shape[1] if shape else None,
            },
        )
    point = re.fullmatch(
        r"(point (?:at|to)|highlight|circle|draw a circle around|box|draw an arrow (?:to|at)|"
        r"move (?:the |my |your )?(?:mouse|cursor|pointer) (?:to|over)) (.{1,120})",
        s,
        re.I,
    )
    if point and not re.search(r"\b(and|then|after|before|until|while|instead)\b|[,;]", point[2], re.I):
        verb = point[1].lower()
        kind = "arrow" if "arrow" in verb else "box" if verb in {"box", "highlight"} else "circle"
        if verb.startswith(("move ", "point ")):
            kind = "pointer"
        subject = point_subject(point[2])
        if subject:
            return LiveToolCall(
                "instant",
                "point_at",
                {"target": subject, "kind": kind, "move_cursor": False},
            )
    repeat = _REPEAT.match(low)
    if (repeat or _ANOTHER_PAGE.match(low)) and previous and 0 <= now - previous.at <= REPEAT_WINDOW_S:
        n = previous.notches
        if repeat and repeat.group(2):
            n = (1 if n > 0 else -1) * max(1, round(abs(n) * 0.5))
        return wheel(n, ref=previous.window_id)
    if _ANOTHER_PAGE.match(low) and ("page" in low or "screen" in low):
        return wheel(pages=1)
    m = _SCROLL.match(low)
    if m:
        sign = 1 if m.group(1) == "down" else -1
        notches = DEFAULT_NOTCHES
        if m.group(2):
            notches = int(m.group(2))
            if not 1 <= notches <= MAX_NOTCHES:
                return None
        elif m.group(3):
            word = m.group(3)
            notches = 8 if "lot" in word else DEFAULT_NOTCHES if word == "more" else 1
        return wheel(sign * notches)

    m = _PAGE_SCROLL.match(low)
    if m:
        sign = 1 if m.group(1) == "down" else -1
        if m.group(2):
            return wheel(pages=sign * 0.5)
        n = _NUM.get(m.group(3)) or int(m.group(3))
        if not 1 <= n <= MAX_PAGES:
            return None
        return wheel(pages=float(sign * n))

    m = _PAGE_KEY.match(low)
    if m:
        return wheel(pages=1.0 if m.group(1) == "down" else -1.0)

    m = _TAB.match(low)
    if m:
        return manage("select_tab", _step=1 if m.group(1) == "next" else -1)
    m = _ZOOM.match(low)
    if m:
        return LiveToolCall("instant", "press_keys", {"keys": ["CTRL", "=" if m.group(1) == "in" else "-"]})
    return None
