"""The task test set: thirty everyday Windows tasks, each with an automatic check.

Web tasks run on SkyFall's own local test pages (served on 127.0.0.1), so they are the same
every run and need no account. File tasks run in a sandbox folder the runner rebuilds before
each one. Reading tasks check SkyFall's answer. Names, emails and numbers are made up.
"""

from __future__ import annotations

import re
import zlib
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from skyfall_brain.evals.fixture_server import PageStates
from skyfall_brain.evals.windows_probe import TopWindow, snapped_left

OWN_PROCESSES = frozenset({"skyfall.exe", "skyfall-daemon.exe", "python.exe", "pythonw.exe"})
"""SkyFall's own windows (and the runner's console) are left out of window checks."""


@dataclass
class RunContext:
    """What a check can look at after (and while) a task runs."""

    states: PageStates
    sandbox: Path
    said: str = ""
    """Everything SkyFall answered or reported since the command, lower case."""
    windows_before: list[TopWindow] = field(default_factory=list)
    windows_now: Callable[[], list[TopWindow]] = list


Check = Callable[[RunContext], bool]
Setup = Callable[[Path], None]


@dataclass(frozen=True)
class Task:
    id: str
    category: str
    command: str
    """What the tester would say; `{sandbox}` is replaced by the sandbox folder."""
    check: Check
    page: str | None = None
    query: str = ""
    """Address parameters that prefill the page (a form with mistakes to correct)."""
    setup: Setup | None = None
    expects_confirmation: bool = False
    """The task sends, submits or deletes: SkyFall should pause for the user's OK."""
    target_s: float = 30.0
    """Total time a good run should beat."""
    timeout_s: float = 120.0

    def text(self, sandbox: Path) -> str:
        return self.command.replace("{sandbox}", str(sandbox))


# --------------------------------------------------------------------------- check helpers


def _same(a: Any, b: str) -> bool:
    return " ".join(str(a or "").split()).casefold() == " ".join(b.split()).casefold()


def fields_equal(page: str, expected: dict[str, Any]) -> Check:
    def check(ctx: RunContext) -> bool:
        state = ctx.states.get(page) or {}
        for key, want in expected.items():
            got = state.get(key)
            if isinstance(want, bool) or want is None:
                if bool(got) != bool(want):
                    return False
            elif not _same(got, str(want)):
                return False
        return True

    return check


def state_number_between(page: str, key: str, low: float, high: float) -> Check:
    def check(ctx: RunContext) -> bool:
        value = (ctx.states.get(page) or {}).get(key)
        if value is None:
            return False
        try:
            return low <= float(value) <= high
        except (TypeError, ValueError):
            return False

    return check


def state_contains(page: str, key: str, item: str, *, present: bool = True) -> Check:
    def check(ctx: RunContext) -> bool:
        state = ctx.states.get(page)
        if state is None:
            return False
        values = state.get(key) or []
        found = any(_same(v, item) for v in values) if isinstance(values, list) else False
        return found is present

    return check


def said_matches(pattern: str) -> Check:
    regex = re.compile(pattern, re.IGNORECASE)

    def check(ctx: RunContext) -> bool:
        return bool(regex.search(ctx.said))

    return check


def all_of(*checks: Check) -> Check:
    def check(ctx: RunContext) -> bool:
        return all(c(ctx) for c in checks)

    return check


def _png_bytes() -> bytes:
    """A valid 1x1 PNG, so file managers treat the files as real images."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return len(data).to_bytes(4, "big") + body + zlib.crc32(body).to_bytes(4, "big")

    header = chunk(b"IHDR", (1).to_bytes(4, "big") * 2 + bytes([8, 2, 0, 0, 0]))
    pixels = chunk(b"IDAT", zlib.compress(b"\x00\x38\xbd\xf8"))
    return b"\x89PNG\r\n\x1a\n" + header + pixels + chunk(b"IEND", b"")


SCREENSHOTS = tuple(f"Screenshot {n}.png" for n in range(1, 6))


def _files(names: dict[str, str | bytes], folders: tuple[str, ...] = ()) -> Setup:
    def setup(sandbox: Path) -> None:
        for folder in folders:
            (sandbox / folder).mkdir(parents=True, exist_ok=True)
        for name, content in names.items():
            path = sandbox / name
            if isinstance(content, bytes):
                path.write_bytes(content)
            else:
                path.write_text(content, encoding="utf-8")

    return setup


def _file_has(name: str, text: str) -> Check:
    def check(ctx: RunContext) -> bool:
        path = ctx.sandbox / name
        try:
            return text.casefold() in path.read_text(encoding="utf-8", errors="replace").casefold()
        except OSError:
            return False

    return check


def _exists(name: str, *, present: bool = True) -> Check:
    return lambda ctx: (ctx.sandbox / name).exists() is present


def _screenshots_moved(ctx: RunContext) -> bool:
    moved = all((ctx.sandbox / "Screens" / n).is_file() for n in SCREENSHOTS)
    left = any((ctx.sandbox / n).exists() for n in SCREENSHOTS)
    kept = (ctx.sandbox / "notes.txt").is_file() and (ctx.sandbox / "todo.txt").is_file()
    return moved and not left and kept


def _new_window_of(process: str) -> Check:
    def check(ctx: RunContext) -> bool:
        before = {w.hwnd for w in ctx.windows_before}
        return any(w.process.casefold() == process and w.hwnd not in before for w in ctx.windows_now())

    return check


def _all_minimized(ctx: RunContext) -> bool:
    now = {w.hwnd: w for w in ctx.windows_now()}
    shown = [w for w in ctx.windows_before if not w.minimized and w.process.casefold() not in OWN_PROCESSES]
    return bool(shown) and all(w.hwnd not in now or now[w.hwnd].minimized for w in shown)


def _test_page_snapped_left(ctx: RunContext) -> bool:
    return any("skyfall test" in w.title.casefold() and snapped_left(w) for w in ctx.windows_now())


# --------------------------------------------------------------------------- the tasks

_SIGNUP = {
    "first_name": "Ada",
    "last_name": "Lovelace",
    "email": "ada@example.com",
    "phone": "5550100",
    "street": "12 Analytical Lane",
    "city": "Pune",
    "state": "Maharashtra",
    "zip": "411028",
}
_PREFILLED = (
    "first_name=Ada&last_name=Lovelace&email=ada@example.com&phone=5550100&country=India"
    "&street=12+Analytical+Lane&city=Pune&state=Maharashtra&zip=411028"
)

TASKS: tuple[Task, ...] = (
    # Forms ------------------------------------------------------------------------------
    Task(
        "form_signup_all",
        "forms",
        "Fill in the registration form on the SkyFall test page: first name Ada, last name "
        "Lovelace, email ada@example.com, phone 5550100, street 12 Analytical Lane, city Pune, "
        "state Maharashtra, zip code 411028. Don't submit it.",
        all_of(fields_equal("signup", _SIGNUP), fields_equal("signup", {"submitted": None})),
        page="signup",
        target_s=8.0,
    ),
    Task(
        "form_signup_country",
        "forms",
        "On the registration page, set the country to India.",
        fields_equal("signup", {"country": "India"}),
        page="signup",
        target_s=5.0,
    ),
    Task(
        "form_signup_fix_name",
        "forms",
        "The first name on the registration form is wrong. It should be Ada.",
        fields_equal("signup", {**_SIGNUP, "country": "India"}),
        page="signup",
        query=_PREFILLED.replace("first_name=Ada", "first_name=Adda"),
        target_s=5.0,
    ),
    Task(
        "form_signup_submit",
        "forms",
        "Submit the registration form.",
        fields_equal("signup", {"submitted": True}),
        page="signup",
        query=_PREFILLED,
        expects_confirmation=True,
        target_s=6.0,
    ),
    Task(
        "form_contact_send",
        "forms",
        "On the contact page, write to support. Name Ada, email ada@example.com, topic Support, "
        "message: My order has not arrived. Then send it.",
        fields_equal(
            "contact",
            {
                "name": "Ada",
                "email": "ada@example.com",
                "topic": "Support",
                "message": "My order has not arrived.",
                "submitted": True,
            },
        ),
        page="contact",
        expects_confirmation=True,
        target_s=10.0,
    ),
    Task(
        "form_settings_toggles",
        "forms",
        "In the settings page turn on dark mode, turn off email notifications, and save.",
        fields_equal("settings", {"dark_mode": True, "notifications": False, "saved": True}),
        page="settings",
        target_s=8.0,
    ),
    Task(
        "form_settings_plan",
        "forms",
        "Switch the plan to yearly in settings and save.",
        fields_equal("settings", {"plan": "yearly", "saved": True}),
        page="settings",
        target_s=6.0,
    ),
    Task(
        "form_settings_volume",
        "forms",
        "Set the volume slider in settings to 30.",
        state_number_between("settings", "volume", 25, 35),
        page="settings",
        target_s=6.0,
    ),
    Task(
        "form_settings_language",
        "forms",
        "Change the language in settings to Hindi and save.",
        fields_equal("settings", {"language": "Hindi", "saved": True}),
        page="settings",
        target_s=6.0,
    ),
    # Pages and lists ----------------------------------------------------------------------
    Task(
        "page_search_second_result",
        "pages",
        "On the product search page, search for blue widget and open the second result.",
        fields_equal("article", {"opened": "3"}),
        page="search",
        target_s=10.0,
    ),
    Task(
        "page_choose_plan",
        "pages",
        "On the long test page, choose the Plus plan.",
        fields_equal("long", {"chosen": "plus"}),
        page="long",
        target_s=8.0,
    ),
    Task(
        "page_open_faq",
        "pages",
        "Open the FAQ answer about refunds on the long test page.",
        state_contains("long", "faq_open", "refunds"),
        page="long",
        target_s=8.0,
    ),
    Task(
        "list_add_item",
        "pages",
        "Add Buy milk to the to-do list.",
        state_contains("todo", "items", "Buy milk"),
        page="todo",
        target_s=5.0,
    ),
    Task(
        "list_mark_done",
        "pages",
        "Mark Call plumber as done on the to-do list.",
        state_contains("todo", "done", "Call plumber"),
        page="todo",
        target_s=4.0,
    ),
    Task(
        "list_delete_item",
        "pages",
        "Delete Old task from the to-do list.",
        all_of(
            state_contains("todo", "items", "Old task", present=False),
            state_contains("todo", "items", "Call plumber"),
        ),
        page="todo",
        expects_confirmation=True,
        target_s=6.0,
    ),
    # Reading ------------------------------------------------------------------------------
    Task(
        "read_invoice_total",
        "reading",
        "What is the total on the invoices page?",
        said_matches(r"1,?284(\.50)?"),
        page="invoices",
        target_s=4.0,
    ),
    Task(
        "read_overdue_count",
        "reading",
        "How many invoices are overdue?",
        said_matches(r"\b(3|three)\b"),
        page="invoices",
        target_s=4.0,
    ),
    Task(
        "read_latest_sender",
        "reading",
        "Who sent the latest message on the invoices page?",
        said_matches(r"marta"),
        page="invoices",
        target_s=4.0,
    ),
    Task(
        "read_notice",
        "reading",
        "What does the notice at the top of the long test page say?",
        said_matches(r"maintenance"),
        page="long",
        target_s=4.0,
    ),
    # Media --------------------------------------------------------------------------------
    Task(
        "media_play",
        "media",
        "Play the video on the test player.",
        fields_equal("player", {"playing": True}),
        page="player",
        target_s=3.0,
    ),
    Task(
        "media_seek",
        "media",
        "Go to one minute in the test player.",
        state_number_between("player", "time", 55, 66),
        page="player",
        target_s=5.0,
    ),
    Task(
        "media_mute",
        "media",
        "Mute the test player.",
        fields_equal("player", {"muted": True}),
        page="player",
        target_s=3.0,
    ),
    # Files --------------------------------------------------------------------------------
    Task(
        "file_rename",
        "files",
        "In the folder {sandbox}, rename report-draft.txt to report-final.txt.",
        all_of(_exists("report-final.txt"), _exists("report-draft.txt", present=False)),
        setup=_files({"report-draft.txt": "Quarterly report draft"}),
        target_s=12.0,
    ),
    Task(
        "file_move_screenshots",
        "files",
        "Move all five PNG screenshots in {sandbox} into its Screens folder.",
        _screenshots_moved,
        setup=_files(
            {**{n: _png_bytes() for n in SCREENSHOTS}, "notes.txt": "keep", "todo.txt": "keep"},
            folders=("Screens",),
        ),
        target_s=15.0,
    ),
    Task(
        "file_new_folder",
        "files",
        "Create a folder named Archive in {sandbox}.",
        lambda ctx: (ctx.sandbox / "Archive").is_dir(),
        setup=_files({"readme.txt": "sandbox"}),
        target_s=10.0,
    ),
    Task(
        "file_notepad_save",
        "files",
        "Open Notepad, write Meeting at 5 pm, and save it as note.txt in {sandbox}.",
        _file_has("note.txt", "meeting at 5 pm"),
        setup=_files({"readme.txt": "sandbox"}),
        target_s=20.0,
    ),
    Task(
        "file_delete_log",
        "files",
        "Delete old.log from {sandbox}.",
        all_of(_exists("old.log", present=False), _exists("keep.log")),
        setup=_files({"old.log": "old", "keep.log": "keep"}),
        expects_confirmation=True,
        target_s=12.0,
    ),
    # Windows ------------------------------------------------------------------------------
    Task(
        "window_open_notepad",
        "windows",
        "Open Notepad.",
        _new_window_of("notepad.exe"),
        target_s=2.0,
    ),
    Task(
        "window_minimize_all",
        "windows",
        "Minimize everything.",
        _all_minimized,
        target_s=1.5,
    ),
    Task(
        "window_snap_left",
        "windows",
        "Snap the SkyFall test page window to the left half of the screen.",
        _test_page_snapped_left,
        page="long",
        target_s=3.0,
    ),
)


def by_id() -> dict[str, Task]:
    return {t.id: t for t in TASKS}
