"""Conservative Windows accessibility adapter for visible browser controls."""

from __future__ import annotations

import re
from difflib import SequenceMatcher
from urllib.parse import quote_plus, urlsplit

from skyfall_brain.proto import UiaNode, WindowInfo
from skyfall_brain.task_control import TargetError


def _within_page(node: UiaNode, nodes: list[UiaNode]) -> bool:
    """A web ARIA tab or search input inside document bounds is not browser chrome."""
    x = node.bounds.x + node.bounds.width // 2
    y = node.bounds.y + node.bounds.height // 2
    return any(
        n.control_type == "Document"
        and n.window_hwnd == node.window_hwnd
        and n.bounds.x <= x < n.bounds.x + n.bounds.width
        and n.bounds.y <= y < n.bounds.y + n.bounds.height
        for n in nodes
    )


def visible_tabs(nodes: list[UiaNode]) -> list[UiaNode]:
    """Only report named, enabled tab controls exposed by the current UIA provider."""
    return [
        n
        for n in nodes
        if n.control_type == "TabItem" and n.name.strip() and n.is_enabled and not _within_page(n, nodes)
    ]


def choose_tab(tabs: list[UiaNode], name: str | None) -> UiaNode:
    """Require a unique title match or a confirmed selected tab."""
    if name:
        key = name.strip().casefold()
        matches = [n for n in tabs if n.name.casefold() == key] or [
            n for n in tabs if key in n.name.casefold()
        ]
    else:
        matches = [n for n in tabs if n.is_selected]
    if len(matches) != 1:
        raise TargetError("Tab hidden, missing or ambiguous. Ask the user to expose or identify it.")
    return matches[0]


def zen_location_field(node: UiaNode, nodes: list[UiaNode], window: WindowInfo) -> bool:
    """Validate the floating location bar against the chrome before the page subtree."""
    if (
        window.process_name.casefold().removesuffix(".exe") != "zen"
        or node.automation_id != "urlbar-input"
        or node.control_type != "ComboBox"
    ):
        return False
    toolbar = False
    inside = False
    for item in nodes:
        if item.window_hwnd != window.hwnd:
            continue
        if item.control_type == "Document":
            return False
        if item is node:
            return toolbar and inside
        if item.automation_id == "nav-bar" and item.control_type == "ToolBar":
            toolbar = True
        if toolbar and item.control_type == "Group" and item.automation_id == "urlbar":
            r, b = item.bounds, node.bounds
            inside = (
                r.x <= b.x
                and r.y <= b.y
                and b.x + b.width <= r.x + r.width
                and b.y + b.height <= r.y + r.height
            )
    return False


def address_field(nodes: list[UiaNode], window: WindowInfo) -> UiaNode | None:
    """Require one focused browser location field. Do not accept a page search box."""
    candidates = [
        n
        for n in nodes
        if n.has_keyboard_focus
        and n.is_enabled
        and n.control_type in ("Edit", "ComboBox")
        and n.window_hwnd == window.hwnd
        and (not _within_page(n, nodes) or zen_location_field(n, nodes, window))
        and (
            n.automation_id.casefold() in {"urlbar-input", "urlbar", "address and search bar"}
            or n.name.casefold()
            in {
                "address and search bar",
                "search with google or enter address",
                "address and search",
                "search or enter address",
            }
        )
    ]
    return candidates[0] if len(candidates) == 1 else None


def location(raw: str) -> str:
    """Allow bounded HTTP(S) navigation without command schemes or injected keystrokes."""
    url = "https://" + raw if raw.casefold().startswith("www.") else raw
    parts = urlsplit(url)
    if (
        parts.scheme not in {"https", "http"}
        or not parts.hostname
        or parts.username is not None
        or len(url) > 512
        or any(c.isspace() or not c.isprintable() or c == "\\" for c in url)
    ):
        raise TargetError("Expected a web address without credentials, spaces or control characters.")
    return url


def uncertain_spelling(query: str, names: list[str]) -> list[str]:
    """Offer local spellings only. Never silently substitute a different identity."""
    words = query.casefold().split()
    if len(words) != 2 or any(n.casefold() == query.casefold() for n in names):
        return []
    candidates = [
        n
        for n in names
        if len(n.split()) == 2 and SequenceMatcher(None, words[0], n.casefold().split()[0]).ratio() >= 0.78
    ][:4]
    close = [
        n for n in candidates if SequenceMatcher(None, words[1], n.casefold().split()[1]).ratio() >= 0.55
    ]
    # Multiple plausible first names still require a choice when the surname is badly garbled.
    return close or (candidates if len(candidates) > 1 else [])


def check_search_name(request: str, query: str, names: list[str]) -> None:
    """Block a different known identity and ask before using uncertain speech spelling."""

    def tokens(text: str) -> list[str]:
        return re.findall(r"\w+", text.casefold())

    heard = tokens(request)
    proposed = tokens(query)
    if not heard:
        return
    known = [tokens(n) for n in names if len(tokens(n)) >= 2]
    for phrase in known:
        first = phrase[0]
        if first not in heard or first not in proposed:
            continue
        heard_tail = heard[len(heard) - 1 - heard[::-1].index(first) :]
        proposed_tail = proposed[proposed.index(first) :]
        if heard_tail[: len(phrase)] == phrase:
            if proposed_tail[: len(phrase)] != phrase:
                raise TargetError("The search name conflicts with the request. Confirm the spelling.")
            return
    for phrase in known:
        if phrase[0] in heard and phrase[0] in proposed:
            raise TargetError("The name is ambiguous. Ask the user for the exact spelling before searching.")


def youtube_url(query: str) -> str:
    """Keep the supplied spelling intact and encode the query as data."""
    if re.search(r"(?:https?://|www\.|\byoutube\.com\b)", query, re.I):
        raise TargetError("A website address cannot replace the requested YouTube search words.")
    if not query.strip() or len(query) > 160:
        raise TargetError("Provide one specific YouTube search phrase.")
    return location("https://www.youtube.com/results?search_query=" + quote_plus(query.strip()))


def search_evidence(query: str, title: str, nodes: list[UiaNode]) -> list[str]:
    """Require a search page matching the request and relevant named content links."""
    words = re.findall(r"\w+", query.casefold())
    heading = title.casefold()
    if "youtube" not in heading or not words or not all(w in heading for w in words):
        return []
    if any(
        "confirm you're not a bot" in n.name.casefold() or "verify you are human" in n.name.casefold()
        for n in nodes
    ):
        return []
    matches = dict.fromkeys(
        n.name[:120]
        for n in nodes
        if n.control_type == "Hyperlink" and n.is_enabled and all(w in n.name.casefold() for w in words)
    )
    return list(matches)[:4]
