"""Windows installed-application indexer, detached launcher, clipboard & shell tools."""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import json
import os
import re
import subprocess
import sys
import tempfile
import winreg
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from skyfall_brain import paths

DEFAULT_APP_CATALOG_PATH = paths.OPS / "app_catalog.json"
D_DRIVE_TMP = paths.TMP

_SKIP_DIR_NAMES: frozenset[str] = frozenset(
    {
        ".toolchain",
        ".venv",
        ".git",
        "target",
        "node_modules",
        "downloads backup",
        "$recycle.bin",
        "system volume information",
        "windows",
        "recovery",
        "__pycache__",
        "conda",
        "miniconda3",
    }
)


_NOISE_EXE_SUBSTRINGS: tuple[str, ...] = (
    "unins",
    "setup",
    "install",
    "webview2",
    "updater",
    "update",
    "crashpad",
    "crash",
    "vc_redist",
    "redist",
    "helper",
    "elevate",
    "reporter",
    "diagnos",
    "benchmark",
)

_CANONICAL_APP_ALIASES: dict[str, tuple[str, ...]] = {
    "edge": ("msedge", "microsoft edge"),
    "microsoft edge": ("msedge", "microsoft edge"),
    "chrome": ("chrome", "google chrome"),
    "google chrome": ("chrome", "google chrome"),
    "brave": ("brave", "brave browser"),
    "brave browser": ("brave", "brave browser"),
    "zen": ("zen", "zen browser"),
    "zen browser": ("zen", "zen browser"),
    "vscode": ("code", "visual studio code"),
    "vs code": ("code", "visual studio code"),
    "terminal": ("wt", "windows terminal", "pwsh", "powershell"),
    "windows terminal": ("wt", "windows terminal"),
    "explorer": ("explorer", "file explorer"),
    "file explorer": ("explorer", "file explorer"),
    "paint": ("mspaint", "paint"),
    "notepad": ("notepad",),
    "blender": ("blender",),
    "photoshop": ("photoshop", "adobe photoshop"),
}


def _is_noise_exe_name(name: str) -> bool:
    low = name.strip().lower()
    return any(tok in low for tok in _NOISE_EXE_SUBSTRINGS)


def _scan_well_known_apps() -> list[AppEntry]:
    candidates: tuple[tuple[str, str], ...] = (
        ("Microsoft Edge", r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
        ("Microsoft Edge", r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
        ("Google Chrome", r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
        ("Google Chrome", r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
        ("Brave", r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe"),
        ("File Explorer", r"C:\Windows\explorer.exe"),
        ("Notepad", r"C:\Windows\System32\notepad.exe"),
        ("Paint", r"C:\Windows\System32\mspaint.exe"),
    )
    out: list[AppEntry] = []
    for label, exe_path in candidates:
        if Path(exe_path).exists():
            out.append(
                AppEntry(
                    name=label,
                    launch_kind="exe",
                    target=exe_path,
                    source="well_known",
                )
            )
    return out


class AppEntry(BaseModel):
    """Discoverable Windows desktop or UWP application entry."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    name: str
    launch_kind: Literal["exe", "apps_folder"]
    target: str
    source: str


def _scan_dir_exes(root: Path, max_depth: int = 3) -> list[AppEntry]:
    results: list[AppEntry] = []
    if not root.exists() or not root.is_dir():
        return results
    queue: list[tuple[Path, int]] = [(root, 0)]
    while queue:
        cur, depth = queue.pop(0)
        try:
            entries = list(cur.iterdir())
        except OSError:
            continue
        for entry in entries:
            lower = entry.name.lower()
            if entry.is_dir():
                if depth < max_depth and lower not in _SKIP_DIR_NAMES and not lower.startswith("."):
                    queue.append((entry, depth + 1))
            elif entry.is_file() and lower.endswith(".exe"):
                stem = entry.stem
                if _is_noise_exe_name(stem):
                    continue
                results.append(
                    AppEntry(
                        name=stem,
                        launch_kind="exe",
                        target=str(entry),
                        source=f"dir:{root}",
                    )
                )
    return results


def _scan_registry_app_paths() -> list[AppEntry]:
    entries: list[AppEntry] = []
    subkey_path = r"Software\Microsoft\Windows\CurrentVersion\App Paths"
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            with winreg.OpenKey(hive, subkey_path) as key:
                idx = 0
                while True:
                    try:
                        subname = winreg.EnumKey(key, idx)
                        idx += 1
                    except OSError:
                        break
                    try:
                        with winreg.OpenKey(key, subname) as sub:
                            val, _ = winreg.QueryValueEx(sub, "")
                            exe_path = str(val).strip().strip('"')
                            if exe_path.lower().endswith(".exe") and Path(exe_path).exists():
                                entries.append(
                                    AppEntry(
                                        name=Path(subname).stem,
                                        launch_kind="exe",
                                        target=exe_path,
                                        source="winreg_app_paths",
                                    )
                                )
                    except OSError:
                        continue
        except OSError:
            continue
    return entries


def _scan_start_apps() -> list[AppEntry]:
    entries: list[AppEntry] = []
    try:
        proc = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-Command",
                "Get-StartApps | Select-Object Name, AppID | ConvertTo-Json -Compress",
            ],
            capture_output=True,
            text=True,
            timeout=6,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return entries
        parsed = json.loads(proc.stdout)
        items = parsed if isinstance(parsed, list) else [parsed]
        for item in items:
            if not isinstance(item, dict):
                continue
            name = str(item.get("Name", "")).strip()
            app_id = str(item.get("AppID", "")).strip()
            if name and app_id:
                entries.append(
                    AppEntry(
                        name=name,
                        launch_kind="apps_folder",
                        target=app_id,
                        source="start_apps",
                    )
                )
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
        return entries
    return entries


class AppCatalog:
    """Indexes and launches any installed Windows app even when closed/off-screen."""

    def __init__(self, cache_path: Path = DEFAULT_APP_CATALOG_PATH) -> None:
        self._cache_path = cache_path
        self._entries: list[AppEntry] = []

    @property
    def entries(self) -> list[AppEntry]:
        return list(self._entries)

    def load_or_refresh(self, *, force_refresh: bool = False) -> list[AppEntry]:
        """Load cached `app_catalog.json` or rescan Windows StartApps/Registry/D: & Program Files."""
        is_default_catalog = self._cache_path == DEFAULT_APP_CATALOG_PATH
        if not force_refresh and self._entries:
            return list(self._entries)
        if not force_refresh and self._cache_path.exists():
            try:
                raw = json.loads(self._cache_path.read_text(encoding="utf-8"))
                if isinstance(raw, list):
                    loaded = [AppEntry.model_validate(item) for item in raw]
                    filtered = [
                        e
                        for e in loaded
                        if e.launch_kind != "exe" or not _is_noise_exe_name(Path(e.target).stem)
                    ]
                    if is_default_catalog:
                        seen_targets = {(e.launch_kind, e.target.lower()) for e in filtered}
                        for wk in _scan_well_known_apps():
                            if (wk.launch_kind, wk.target.lower()) not in seen_targets:
                                filtered.append(wk)
                                seen_targets.add((wk.launch_kind, wk.target.lower()))
                    self._entries = filtered
                    if self._entries:
                        return list(self._entries)
            except (OSError, ValueError):
                self._entries = []

        discovered: list[AppEntry] = []
        if is_default_catalog:
            discovered.extend(_scan_well_known_apps())
        # Prioritize D:\ portable installs first, then registry, Program Files, and StartApps.
        local_prog = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs"
        for root in (
            Path("D:/"),
            Path("C:/Program Files"),
            Path("C:/Program Files (x86)"),
            local_prog,
        ):
            if str(root):
                discovered.extend(_scan_dir_exes(root, max_depth=3))

        discovered.extend(_scan_registry_app_paths())
        discovered.extend(_scan_start_apps())

        dedup: dict[tuple[str, str], AppEntry] = {}
        for entry in discovered:
            key = (entry.launch_kind, entry.target.lower())
            if key not in dedup:
                dedup[key] = entry
        self._entries = list(dedup.values())

        self._cache_path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps([e.model_dump() for e in self._entries], indent=2)
        fd, tmp = tempfile.mkstemp(prefix=".apps_", suffix=".tmp", dir=str(self._cache_path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
            os.replace(tmp, self._cache_path)
        except Exception:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise
        return list(self._entries)

    def resolve(self, app_query: str) -> AppEntry | None:
        """Return best matching `AppEntry` for a natural app name (e.g. 'Blender', 'Zen', 'Edge')."""
        needle = app_query.strip().lower()
        if not needle:
            return None
        allow_noise = any(tok in needle for tok in ("setup", "install", "uninstall"))
        aliases = _CANONICAL_APP_ALIASES.get(needle, ())
        q_tokens = re.findall(r"[a-z0-9]+", needle)
        entries = self.load_or_refresh()
        best: tuple[int, AppEntry] | None = None
        for entry in entries:
            name_l = entry.name.lower()
            target_l = entry.target.lower()
            stem_l = Path(target_l).stem if entry.launch_kind == "exe" else ""
            if not allow_noise and entry.launch_kind == "exe" and _is_noise_exe_name(stem_l):
                continue

            words = set(re.findall(r"[a-z0-9]+", f"{name_l} {stem_l}"))
            if aliases and (name_l in aliases or stem_l in aliases):
                score = 100
            elif name_l == needle or stem_l == needle:
                score = 95
            elif q_tokens and all(tok in words for tok in q_tokens):
                score = 80
            elif name_l.startswith(needle) or stem_l.startswith(needle):
                score = 55
            elif needle in name_l or needle in stem_l:
                score = 15
            elif needle in target_l:
                score = 8
            else:
                score = 0

            if score == 0:
                continue
            # Prefer D:\ installs & direct executables over UWP/C: duplicates.
            if entry.launch_kind == "exe":
                score += 4
            if target_l.startswith("d:"):
                score += 3
            if best is None or score > best[0]:
                best = (score, entry)
        return best[1] if best is not None else None

    def launch(self, app_query: str, *, args: list[str] | None = None) -> AppEntry:
        """Launch matched application detached and return its `AppEntry`."""
        entry = self.resolve(app_query)
        # A miss must not trigger a second full drive scan on the command path.
        # The catalog can still be refreshed explicitly with load_or_refresh.
        if entry is None:
            raise FileNotFoundError(f"Could not find installed application matching '{app_query}'")

        if entry.launch_kind == "exe":
            extra_args = list(args or [])
            if (
                Path(entry.target).name.lower() == "blender.exe"
                and "--python" not in extra_args
                and "-P" not in extra_args
            ):
                extra_args.extend(
                    ["--python", str(Path(__file__).resolve().with_name("blender_live_server.py"))]
                )
            spawn_user_app([entry.target, *extra_args])
        else:
            spawn_user_app(["explorer.exe", f"shell:AppsFolder\\{entry.target}"])
        return entry


CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002


def set_clipboard_text(text: str) -> None:
    """Write Unicode text directly to the Windows clipboard with RAII cleanup."""
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    kernel32.GlobalAlloc.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
    user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
    user32.SetClipboardData.restype = ctypes.c_void_p

    encoded = text.encode("utf-16-le") + b"\x00\x00"
    if not user32.OpenClipboard(None):
        raise OSError("OpenClipboard failed")
    try:
        user32.EmptyClipboard()
        h_mem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(encoded))
        if not h_mem:
            raise MemoryError("GlobalAlloc failed")
        ptr = kernel32.GlobalLock(h_mem)
        if not ptr:
            kernel32.GlobalFree(h_mem)
            raise MemoryError("GlobalLock failed")
        try:
            ctypes.memmove(ptr, encoded, len(encoded))
        finally:
            kernel32.GlobalUnlock(h_mem)
        if not user32.SetClipboardData(CF_UNICODETEXT, h_mem):
            kernel32.GlobalFree(h_mem)
            raise OSError("SetClipboardData failed")
    finally:
        user32.CloseClipboard()


def get_clipboard_text() -> str:
    """Read Unicode text from the Windows clipboard safely."""
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    user32.GetClipboardData.argtypes = [ctypes.c_uint]
    user32.GetClipboardData.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]

    if not user32.OpenClipboard(None):
        raise OSError("OpenClipboard failed")
    try:
        handle = user32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return ""
        ptr = kernel32.GlobalLock(handle)
        if not ptr:
            return ""
        try:
            return ctypes.wstring_at(ptr)
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()


# Browsers built on Firefox take single-dash flags; Chromium browsers take double-dash ones.
_FIREFOX_FAMILY = frozenset({"zen", "firefox", "librewolf", "waterfox", "floorp"})


def process_image_path(pid: int) -> str | None:
    """Full path of the program a process runs, or None (other OS, process gone, no access)."""
    if sys.platform != "win32" or pid <= 0:
        return None
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
    kernel32.QueryFullProcessImageNameW.restype = ctypes.c_int
    kernel32.QueryFullProcessImageNameW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_ulong,
        ctypes.c_wchar_p,
        ctypes.POINTER(ctypes.c_ulong),
    ]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    process_query_limited_information = 0x1000
    handle = kernel32.OpenProcess(process_query_limited_information, 0, pid)
    if not handle:
        return None
    try:
        size = ctypes.c_ulong(32768)
        buf = ctypes.create_unicode_buffer(size.value)
        if not kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return None
        return buf.value or None
    finally:
        kernel32.CloseHandle(handle)


def new_window_command(browser_exe: str, url: str = "") -> list[str]:
    """Command that opens a new window of this browser, showing `url` if given (else its own
    start page): no typing, no tab reuse."""
    stem = Path(browser_exe).stem.casefold()
    flag = "-new-window" if stem in _FIREFOX_FAMILY else "--new-window"
    return [browser_exe, flag, *([url] if url else [])]


ERROR_ACCESS_DENIED = 5


def spawn_user_app(cmd: list[str]) -> None:
    """Start a program the user keeps: detached, and outside SkyFall's job object.

    The SkyFall app runs the brain in a job that ends every process in it when SkyFall stops.
    Apps opened for the user must survive that, so they break away from the job. If the job
    does not allow it (an older SkyFall app), the app still starts, inside the job."""
    base = 0
    breakaway = 0
    if sys.platform == "win32":
        base = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        breakaway = subprocess.CREATE_BREAKAWAY_FROM_JOB
    attempts = (base | breakaway, base) if breakaway else (base,)
    for flags in attempts:
        try:
            subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
                creationflags=flags,
            )
            return
        except OSError as exc:
            if flags & breakaway and getattr(exc, "winerror", None) == ERROR_ACCESS_DENIED:
                continue
            raise


def launch_detached(cmd: list[str]) -> None:
    """Start a program without waiting for it or tying it to SkyFall (see `spawn_user_app`)."""
    spawn_user_app(cmd)


def in_job_object() -> bool:
    """True when this process runs inside a Windows job object (as under the SkyFall app)."""
    if sys.platform != "win32":
        return False
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.IsProcessInJob.argtypes = (wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL))
    kernel32.IsProcessInJob.restype = wintypes.BOOL
    result = wintypes.BOOL(False)
    if not kernel32.IsProcessInJob(kernel32.GetCurrentProcess(), None, ctypes.byref(result)):
        return False
    return bool(result.value)


_STARTFILE_HELPER = "import os,sys;os.startfile(sys.argv[1])"


def open_url_or_path(target: str) -> None:
    """Open a URL, file, or folder via the Windows shell, as the user would.

    Inside SkyFall's job the shell would start the app inside the job too (closed when SkyFall
    stops), so a tiny helper that has left the job asks the shell instead. The target is passed
    as one argument: nothing is parsed by a command shell."""
    cleaned = target.strip()
    if not cleaned:
        raise ValueError("Target URL or path cannot be empty")
    if not in_job_object():
        os.startfile(cleaned)
        return
    is_address = "://" in cleaned or cleaned.lower().startswith(("shell:", "mailto:"))
    if not is_address and not Path(cleaned).exists():
        raise FileNotFoundError(cleaned)
    spawn_user_app([sys.executable, "-I", "-S", "-c", _STARTFILE_HELPER, cleaned])


async def run_powershell_command(command: str, *, timeout_s: float = 15.0) -> dict[str, object]:
    """Execute a PowerShell command asynchronously with TEMP/TMP isolated on D:\\."""
    D_DRIVE_TMP.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env["TEMP"] = str(D_DRIVE_TMP)
    env["TMP"] = str(D_DRIVE_TMP)

    proc = await asyncio.create_subprocess_exec(
        "powershell.exe",
        "-NoProfile",
        "-NonInteractive",
        "-Command",
        command,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
    )
    try:
        stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout_s)
    except TimeoutError:
        with contextlib.suppress(Exception):
            proc.kill()
            await proc.wait()
        return {"ok": False, "returncode": -1, "stdout": "", "stderr": "Command timed out"}

    stdout_s = stdout_b.decode("utf-8", errors="replace").strip()[:4000]
    stderr_s = stderr_b.decode("utf-8", errors="replace").strip()[:2000]
    return {
        "ok": proc.returncode == 0,
        "returncode": proc.returncode,
        "stdout": stdout_s,
        "stderr": stderr_s,
    }
