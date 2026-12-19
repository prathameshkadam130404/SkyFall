"""Choose how to make an image, from what the user already has, in microseconds.

Order (unless the user names one):
1. an AI chat app or tab already on screen that makes images, and has not shown a usage-limit
   message (it uses the user's own plan, and they can see and keep the result there);
2. the Gemini image API with SkyFall's key, when it still has quota;
3. a chat app on screen that cannot paint pictures (Claude) draws one (SVG), when nothing
   else is there;
4. open an image-capable chat on the web (Gemini first) in the user's browser.

Providers are plain data, so new services are added without code. Quota and usage limits come
from the shared `QuotaLedger`: API 429s and limit messages read from the app's own window.
"""

from __future__ import annotations

import re
import time
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from skyfall_brain.proto import UiaNode, WindowInfo
from skyfall_brain.providers.quota_ledger import QuotaLedger

API_KEY_PREFIX = "api:"
"""Ledger key prefix for API image models (`api:gemini-3.1-flash-image`)."""


@dataclass(frozen=True, slots=True)
class ChatProvider:
    key: str
    label: str
    processes: tuple[str, ...]
    title_words: tuple[str, ...]
    url: str
    makes_images: bool
    prompt_prefix: str


DEFAULT_PROVIDERS: tuple[ChatProvider, ...] = (
    ChatProvider(
        "chatgpt", "ChatGPT", ("chatgpt",), ("chatgpt",), "https://chatgpt.com/", True, "Create an image: "
    ),
    ChatProvider(
        "gemini",
        "Gemini",
        ("gemini",),
        ("gemini",),
        "https://gemini.google.com/app",
        True,
        "Generate an image: ",
    ),
    ChatProvider(
        "copilot",
        "Microsoft Copilot",
        ("copilot",),
        ("copilot",),
        "https://copilot.microsoft.com/",
        True,
        "Create an image: ",
    ),
    ChatProvider("grok", "Grok", ("grok",), ("grok",), "https://grok.com/", True, "Generate an image: "),
    ChatProvider("meta", "Meta AI", (), ("meta ai",), "https://www.meta.ai/", True, "Imagine "),
)
"""Chat services that make pictures themselves. A chat that cannot (Claude, for one) is never
used for an image: typing an image request into it only starts an unrelated conversation."""

NOT_IMAGE_SERVICES = frozenset({"claude", "claude.ai", "anthropic", "perplexity", "deepseek"})

_BROWSERS = frozenset({"zen", "chrome", "msedge", "firefox", "brave", "vivaldi", "opera", "arc"})


def _stem(name: str) -> str:
    return name.casefold().removesuffix(".exe")


def provider_window(provider: ChatProvider, win: WindowInfo) -> bool:
    """`win` shows this provider: its desktop app, or a browser whose current tab is it."""
    if win.is_overlay or win.owner_hwnd or win.is_minimized:
        return False
    stem = _stem(win.process_name)
    if provider.processes and any(stem == p or stem.startswith(p) for p in provider.processes):
        return True
    if stem in _BROWSERS:
        title = win.title.casefold()
        return any(
            re.search(rf"(^|[\s\-\u2013\u2014|]){re.escape(w)}($|[\s\-\u2013\u2014|])", title)
            for w in provider.title_words
        )
    return False


@dataclass(frozen=True, slots=True)
class ImageRoute:
    kind: str  # "chat_window" | "api" | "web"
    provider: ChatProvider | None = None
    window: WindowInfo | None = None
    model: str = ""
    reason: str = ""


def choose_image_route(
    windows: Iterable[WindowInfo],
    *,
    ledger: QuotaLedger,
    api_models: list[str],
    api_ready: bool,
    preferred: str | None = None,
    providers: tuple[ChatProvider, ...] = DEFAULT_PROVIDERS,
) -> ImageRoute:
    """Pick the route for one image. Pure and fast: no network, no window reads."""
    wins = sorted(windows, key=lambda w: w.z_order)
    want = (preferred or "").strip().casefold()
    on_screen = [(p, w) for p in providers for w in wins if provider_window(p, w)]
    on_screen.sort(key=lambda pw: pw[1].z_order)
    usable_api = ledger.filter(f"{API_KEY_PREFIX}{m}" for m in api_models) if api_ready else []

    if want in {"api", "skyfall", "direct"} and usable_api:
        return ImageRoute("api", model=usable_api[0].removeprefix(API_KEY_PREFIX), reason="asked for the API")
    if want and want not in {"auto", "api", "skyfall", "direct"}:
        named = next((p for p in providers if p.makes_images and want in {p.key, p.label.casefold()}), None)
        if named is None and want in NOT_IMAGE_SERVICES:
            skip = f"{preferred} cannot make images"
        elif named is not None:
            if not ledger.available(named.key):
                skip = f"{named.label} showed a usage limit ({int(ledger.wait_s(named.key) // 60)} min left)"
            else:
                win = next((w for p, w in on_screen if p is named), None)
                if win is not None:
                    return ImageRoute("chat_window", named, win, reason=f"{named.label} is open")
                return ImageRoute("web", named, reason=f"asked for {named.label}")
        else:
            skip = f"no known image service called {preferred}"
    else:
        skip = ""

    for provider, win in on_screen:
        if provider.makes_images and ledger.available(provider.key):
            return ImageRoute("chat_window", provider, win, reason=_join(skip, f"{provider.label} is open"))
    if usable_api:
        return ImageRoute(
            "api",
            model=usable_api[0].removeprefix(API_KEY_PREFIX),
            reason=_join(skip, "no image chat is open"),
        )
    for provider in providers:
        if provider.makes_images and ledger.available(provider.key):
            return ImageRoute(
                "web", provider, reason=_join(skip, f"nothing open; using {provider.label} on the web")
            )
    return ImageRoute("none", reason=_join(skip, "every image service is out of quota right now"))


def _join(a: str, b: str) -> str:
    return f"{a}; {b}" if a else b


_COMPOSER_WORDS = re.compile(
    r"\b(message|ask|prompt|chat|type|write|reply|describe|enter a prompt|anything)\b", re.IGNORECASE
)


def find_composer(nodes: list[UiaNode]) -> UiaNode | None:
    """The chat box to type into: an enabled text field named like a message/prompt box, the
    lowest one on screen (chat apps keep it at the bottom)."""
    fields = [
        n
        for n in nodes
        if n.control_type in {"Edit", "Document", "ComboBox", "Group", "Custom"}
        and n.is_enabled
        and n.bounds.width > 120
        and n.bounds.height > 12
        and (_COMPOSER_WORDS.search(n.name) or (n.control_type == "Edit" and n.has_keyboard_focus))
        and not re.search(r"\b(search|address|url|find)\b", n.name, re.IGNORECASE)
    ]
    if not fields:
        return None
    return max(fields, key=lambda n: (n.control_type == "Edit", n.bounds.y + n.bounds.height))


def page_text(nodes: list[UiaNode], limit: int = 6000) -> str:
    """Visible text of a window, for spotting usage-limit messages."""
    out: list[str] = []
    size = 0
    for n in nodes:
        if n.name and n.control_type in {
            "Text",
            "Document",
            "Group",
            "Pane",
            "Custom",
            "Button",
            "Hyperlink",
        }:
            out.append(n.name)
            size += len(n.name)
            if size > limit:
                break
    return "\n".join(out)


def image_file_name(prompt: str, folder: Path, ext: str = "png") -> Path:
    slug = re.sub(r"[^a-z0-9]+", "-", prompt.casefold()).strip("-")[:48] or "image"
    return folder / f"{time.strftime('%Y%m%d-%H%M%S')}-{slug}.{ext}"


def extract_image(response: Any) -> tuple[bytes, str] | None:
    """First inline image of a generate_content response, with its file extension."""
    for cand in getattr(response, "candidates", None) or []:
        content = getattr(cand, "content", None)
        for part in getattr(content, "parts", None) or []:
            blob = getattr(part, "inline_data", None)
            data = getattr(blob, "data", None)
            if data:
                mime = str(getattr(blob, "mime_type", "") or "image/png")
                ext = "jpg" if "jpeg" in mime else (mime.split("/")[-1] or "png")
                return bytes(data), ext
    return None
