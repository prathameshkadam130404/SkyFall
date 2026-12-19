"""The languages this Windows user speaks, as BCP-47 codes, for speech-recognition hints.

Speech recognition left on automatic detection sometimes hears an accented English command as
German or Turkish ("von vorne los", "Tamam is"), and the voice model then acts on nonsense. The
languages a person set up in Windows (display languages and keyboard layouts, e.g. en-IN and
mr-IN) are the best general guess at what they will speak, with no per-user configuration.
"""

from __future__ import annotations

import ctypes
import sys

MAX_LANGUAGES = 4
_MUI_LANGUAGE_NAME = 0x8
_LOCALE_NAME_MAX = 85


def _ui_languages() -> list[str]:
    kernel32 = ctypes.windll.kernel32
    count = ctypes.c_ulong(0)
    size = ctypes.c_ulong(0)
    get = kernel32.GetUserPreferredUILanguages
    if not get(_MUI_LANGUAGE_NAME, ctypes.byref(count), None, ctypes.byref(size)):
        return []
    buf = ctypes.create_unicode_buffer(max(1, size.value))
    if not get(_MUI_LANGUAGE_NAME, ctypes.byref(count), buf, ctypes.byref(size)):
        return []
    # A double-NUL-terminated list of names.
    raw = ctypes.wstring_at(ctypes.addressof(buf), size.value)
    return [name for name in raw.split("\0") if name]


def _keyboard_languages() -> list[str]:
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    n = user32.GetKeyboardLayoutList(0, None)
    if n <= 0:
        return []
    layouts = (ctypes.c_void_p * n)()
    n = user32.GetKeyboardLayoutList(n, layouts)
    out: list[str] = []
    for i in range(max(0, n)):
        langid = (layouts[i] or 0) & 0xFFFF
        name = ctypes.create_unicode_buffer(_LOCALE_NAME_MAX)
        if langid and kernel32.LCIDToLocaleName(langid, name, _LOCALE_NAME_MAX, 0):
            out.append(name.value)
    return out


def merge_languages(*groups: list[str], limit: int = MAX_LANGUAGES) -> list[str]:
    """Unique codes in order of first appearance, at most `limit`."""
    seen: set[str] = set()
    out: list[str] = []
    for group in groups:
        for code in group:
            code = code.strip()
            if code and code.casefold() not in seen:
                seen.add(code.casefold())
                out.append(code)
    return out[:limit]


def windows_user_languages() -> list[str]:
    """Display languages first, then keyboard languages; empty off Windows or on any error."""
    if sys.platform != "win32":
        return []
    try:
        return merge_languages(_ui_languages(), _keyboard_languages())
    except (OSError, AttributeError, ValueError):
        return []
