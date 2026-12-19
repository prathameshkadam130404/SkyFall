"""Classify destinations and controls by capability across desktop and browser apps."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from skyfall_brain.proto import UiaNode
from skyfall_brain.providers.gemini_live import LiveToolCall
from skyfall_brain.task_control import BROWSER_PROCESSES

# Fixed shell identifiers, never interpolate speech into shell commands.
FOLDERS = {
    "downloads": "Downloads",
    "documents": "Personal",
    "pictures": "My Pictures",
    "music": "My Music",
    "videos": "My Video",
    "desktop": "Desktop",
    "file explorer": "MyComputerFolder",
}
STOP_REQUEST = re.compile(
    r"(?:(?:okay|ok|please|no)[, ]+)*(?:stop(?: now| that)?|cancel(?: it| that)?|leave it|"
    r"never mind|nevermind|pause|i(?:'m| am) not saying anything)[.!? ]*",
    re.I,
)

# Spoken answers to a pending confirmation (whole utterance, so "yes, but stop" is not a yes).
APPROVE_REPLY = re.compile(
    r"(?:(?:okay|ok|yeah|yes|yep|sure|alright|all right|haan|ha|ho)[,.! ]+)*"
    r"(?:yes|yeah|yep|yup|sure|okay|ok|approve(?:d)?|confirm(?:ed)?|i(?:'ve| have) confirmed(?: it)?|"
    r"go ahead|do it|allow(?: it)?|proceed|run it|send it|haan|ha|ho)"
    r"(?:[,.! ]+(?:please|go ahead|do it|approved?|confirm(?:ed)?))*[.!? ]*",
    re.I,
)
DECLINE_REPLY = re.compile(
    r"(?:no|nope|don'?t|do not|deny|decline|cancel|not now|nahi|nako)(?:[,.! ]+\w+){0,3}[.!? ]*",
    re.I,
)


APPROVE_RESTATED = re.compile(
    r"(?:yes|yeah|yep|yup|sure|okay|ok|go ahead|haan|ha|ho)[,.! ]+(?P<rest>[\w' ,.!-]{1,80})",
    re.I,
)
"""'Yes, start creating it' / 'Yes, delete it': a yes that repeats the request."""
_NOT_PLAIN_YES = re.compile(
    r"\b(?:no|not|don'?t|do not|never|wait|stop|cancel|but|instead|except|other|different|"
    r"another|first|before|and|then|also|after)\b",
    re.I,
)


def confirmation_reply(text: str) -> bool | None:
    """True for a spoken approval, False for a refusal, None for anything else."""
    clean = text.strip().replace("\u2019", "'")
    if APPROVE_REPLY.fullmatch(clean):
        return True
    restated = APPROVE_RESTATED.fullmatch(clean.rstrip(" .!?"))
    if restated and len(restated["rest"].split()) <= 5 and not _NOT_PLAIN_YES.search(restated["rest"]):
        # Anything that changes the request ("yes, but the other one") is a new instruction.
        return True
    if DECLINE_REPLY.fullmatch(clean) or STOP_REQUEST.fullmatch(clean):
        return False
    return None


def canonical(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.casefold()))


def destination(text: str, sites: dict[str, str]) -> LiveToolCall | None:
    """Only route complete requests for known destinations. Other goals stay with Live."""
    phrase = re.sub(r"^(?:(?:now|okay|ok|please|can you|could you)[, ]+)+", "", text.strip(), flags=re.I)
    phrase = phrase.rstrip(" .!?").casefold().removesuffix(" for me").strip()
    if not phrase.isprintable() or len(phrase) > 260:
        return None
    match = re.fullmatch(
        r"(?:on the (left|right) half(?: of the screen)?[, ]+)?"
        r"(?:(?:open|launch) (?:the )?([\w-]+)(?: browser)?(?:,? (?:and then|and|then) |, ))?"
        r"(open|go to|navigate to|take me to) (?:the )?(?:home ?page of )?(?:my )?(.+?)"
        r"(?: home ?page| home| folder)?",
        phrase,
    )
    if not match:
        return None
    side, browser, _verb, label = match.groups()
    if browser and browser not in BROWSER_PROCESSES:
        return None
    name = next((k for k in sites if canonical(label) == canonical(k)), None)
    if not name:
        if label not in FOLDERS or browser or side or (label == "desktop" and "folder" not in phrase):
            return None
        name = label
    args = {"operation": "open", "name": name}
    if browser:
        args["window_query"] = browser
    if side:
        args["_side"] = side
    return LiveToolCall("instant", "manage_app", args)


def site_key(name: str, sites: dict[str, str]) -> str | None:
    """Aliases apply to exact home URLs only. Never rewrite a deep link."""
    key = name.casefold().rstrip("/")
    for site, url in sites.items():
        if key in {site.casefold(), url.casefold().rstrip("/"), urlsplit(url).hostname}:
            return site
    return None


def page_title(site: str, title: str) -> bool:
    """Use page identity as a UI hint only. A title cannot authenticate a site."""
    title = re.sub(r"^\(\d+\)\s*", "", title.strip())
    return canonical(title) == canonical(site) or (
        bool(re.search(r"\s[-\u2013\u2014]\s", title))
        and canonical(re.split(r"\s[-\u2013\u2014]\s", title)[-1]) == canonical(site)
    )


def search_fields(nodes: list[UiaNode], *, browser: bool) -> list[UiaNode]:
    """Limit browser searches to the document and exclude address bars and ordinary editors."""
    docs = [n for n in nodes if n.control_type == "Document"]

    def eligible(n: UiaNode) -> bool:
        name = canonical(n.name)
        if (
            not n.is_enabled
            or n.control_type not in {"Edit", "ComboBox"}
            or min(n.bounds.width, n.bounds.height) <= 0
        ):
            return False
        if not re.search(r"\b(search|find|filter)\b", name) or re.search(
            r"\b(address|url|password|location)\b", name
        ):
            return False
        if n.automation_id.casefold() in {"urlbar-input", "addresseditbox", "omnibox"}:
            return False
        return not browser or any(
            d.window_hwnd == n.window_hwnd
            and d.bounds.x <= n.bounds.x
            and d.bounds.y <= n.bounds.y
            and d.bounds.x + d.bounds.width >= n.bounds.x + n.bounds.width
            and d.bounds.y + d.bounds.height >= n.bounds.y + n.bounds.height
            for d in docs
        )

    return [n for n in nodes if eligible(n)]


def choose_search(nodes: list[UiaNode], hint: str, *, browser: bool) -> UiaNode | None:
    options = search_fields(nodes, browser=browser)
    exact = [n for n in options if canonical(n.name) == canonical(hint)]
    if len(exact) == 1:
        return exact[0]
    return (
        options[0]
        if len(options) == 1 and canonical(hint) in {"", "search", "search box", "search field"}
        else None
    )


def controls(nodes: list[UiaNode]) -> list[dict[str, str]]:
    """Expose bounded labels, excluding user-entered text, document content and password prompts."""
    result: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for n in nodes:
        if n.control_type not in {
            "Button",
            "TabItem",
            "MenuItem",
            "Hyperlink",
            "CheckBox",
            "RadioButton",
            "Edit",
            "ComboBox",
            "TreeItem",
        }:
            continue
        label = " ".join(n.name.split())[:72]
        if not label or not n.is_enabled or min(n.bounds.width, n.bounds.height) <= 0:
            continue
        if "password" in label.casefold() or (
            n.control_type in {"Edit", "ComboBox"} and not search_fields([n], browser=False)
        ):
            continue
        key = (n.control_type, label)
        if key in seen:
            continue
        seen.add(key)
        result.append({"role": n.control_type, "label": label})
    result.sort(key=lambda row: row["role"] not in {"Edit", "ComboBox", "TabItem"})
    return result[:24]
