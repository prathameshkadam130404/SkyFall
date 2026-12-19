"""Real-time creative work in any app: start acting within about a second, then refine.

How a request like "make a house" runs:

1. Pick the lane for the app in front. An app with a scripting surface (Blender's Python,
   Photoshop/Illustrator/InDesign JavaScript over COM, After Effects scripts, DaVinci Resolve
   Studio's Python API, or any app running a SkyFall JSON bridge) is driven by script; every
   other app is driven through its UI (screen + accessibility + keyboard).
2. Read what the user is looking at: the app's own state (scene, document, layers, timeline,
   playhead) through its scripting surface, plus a picture of the app window.
3. Ask several models at once and stream the answer of the first one that produces a usable
   step. The answer is a list of small steps; each step runs the moment it has arrived, so the
   user sees the work build up while the rest is still being written.
4. A failing step is repaired once, with its error, before the next step runs.
5. A stronger model then looks at the result (picture + state) and streams fix-up steps, until
   it says the goal is met or the review budget is used.

Nothing here is specific to one app: apps are described by data (`ScriptSurface`), and the
UI lane works on any window. Models that are out of quota are skipped (`QuotaLedger`).
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import io
import json
import os
import re
import subprocess
import sys
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from google import genai
from google.genai import types
from PIL import Image

from skyfall_brain import paths
from skyfall_brain.providers.quota_ledger import QuotaLedger, shared_ledger

TMP_DIR = paths.TMP / "live_creative"

# --------------------------------------------------------------------------- model race


@dataclass(slots=True)
class StreamResult:
    """What the race produced: the winning model and its full text."""

    model: str = ""
    text: str = ""
    error: str = ""


def _thinking_variants() -> list[types.ThinkingConfig | None]:
    """Ways to ask for the least thinking. Model families accept different fields, so each is
    tried in turn and the one a model accepts is remembered."""
    return [
        types.ThinkingConfig(thinking_level="minimal"),  # type: ignore[arg-type]
        types.ThinkingConfig(thinking_budget=0),
        None,
    ]


class ModelRace:
    """Stream from several models at once and keep the first that produces a usable unit.

    `ready(text)` says when a model's text so far holds its first usable unit (one complete
    step). The first model to get there wins; the others are cancelled. Models cooling down in
    the ledger are not asked at all.
    """

    def __init__(
        self,
        client: genai.Client | None,
        *,
        ledger: QuotaLedger | None = None,
        max_parallel: int = 2,
        first_unit_timeout_s: float = 20.0,
    ) -> None:
        self._client = client
        self._ledger = ledger if ledger is not None else shared_ledger()
        self._max_parallel = max(1, max_parallel)
        self._first_unit_timeout_s = first_unit_timeout_s
        self._variant: dict[str, int] = {}

    @property
    def ledger(self) -> QuotaLedger:
        return self._ledger

    def candidates(self, models: Iterable[str], *, limit: int | None = None) -> list[str]:
        seen: list[str] = []
        for m in models:
            if m and m not in seen:
                seen.append(m)
        return self._ledger.filter(seen)[: limit or self._max_parallel]

    async def _model_stream(
        self, model: str, contents: types.Content, temperature: float
    ) -> AsyncIterator[str]:
        """Text chunks from one model, trying thinking settings until one is accepted."""
        if self._client is None:
            raise RuntimeError("No model client")
        variants = _thinking_variants()
        start = self._variant.get(model, 0)
        last_error: Exception | None = None
        for index in range(start, len(variants)):
            thinking = variants[index]
            config = types.GenerateContentConfig(temperature=temperature, thinking_config=thinking)
            try:
                stream = await self._client.aio.models.generate_content_stream(
                    model=model, contents=contents, config=config
                )
                first = True
                async for chunk in stream:
                    if first:
                        self._variant[model] = index
                        first = False
                    text = chunk.text or ""
                    if text:
                        yield text
                self._ledger.record_ok(model)
                return
            except Exception as exc:
                text = str(exc)
                if "400" in text[:40] and "INVALID_ARGUMENT" in text and index + 1 < len(variants):
                    last_error = exc
                    continue
                self._ledger.record_error(model, text)
                raise
        if last_error is not None:
            raise last_error

    async def stream(
        self,
        models: Iterable[str],
        prompt: str,
        *,
        image_jpeg: bytes | None = None,
        ready: Callable[[str], bool],
        temperature: float = 0.2,
        parallel: int | None = None,
        first_unit_timeout_s: float | None = None,
    ) -> AsyncIterator[tuple[str, str]]:
        """Yield `(model, chunk)` from the winning model only, starting with everything it had
        produced by the time it won."""
        names = self.candidates(models, limit=parallel)
        if not names or self._client is None:
            return
        parts: list[types.Part] = []
        if image_jpeg:
            parts.append(types.Part.from_bytes(data=image_jpeg, mime_type="image/jpeg"))
        parts.append(types.Part.from_text(text=prompt))
        contents = types.Content(role="user", parts=parts)

        queues: dict[str, asyncio.Queue[str | BaseException | None]] = {n: asyncio.Queue() for n in names}
        buffers: dict[str, str] = dict.fromkeys(names, "")
        winner: list[str] = []

        async def run(name: str) -> None:
            q = queues[name]
            try:
                async for chunk in self._model_stream(name, contents, temperature):
                    await q.put(chunk)
            except asyncio.CancelledError:
                raise
            except BaseException as exc:
                await q.put(exc)
            finally:
                await q.put(None)

        tasks = {n: asyncio.create_task(run(n)) for n in names}
        finished: set[str] = set()
        try:
            deadline = time.monotonic() + (first_unit_timeout_s or self._first_unit_timeout_s)
            # Phase 1: read every stream until one holds a usable unit (or all end).
            while not winner and len(finished) < len(names):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                getters = {asyncio.create_task(queues[n].get()): n for n in names if n not in finished}
                done, pending = await asyncio.wait(
                    getters, timeout=remaining, return_when=asyncio.FIRST_COMPLETED
                )
                for g in pending:
                    g.cancel()
                for g in done:
                    name = getters[g]
                    item = g.result()
                    if item is None or isinstance(item, BaseException):
                        finished.add(name)
                        if buffers[name] and not winner:
                            # A short answer that ended before looking "ready" still counts.
                            winner.append(name)
                        continue
                    buffers[name] += item
                    if not winner and ready(buffers[name]):
                        winner.append(name)
            if not winner:
                return
            name = winner[0]
            for other, task in tasks.items():
                if other != name:
                    task.cancel()
            yield name, buffers[name]
            if name in finished:
                return
            # Phase 2: pass the winner's remaining chunks straight through.
            q = queues[name]
            while True:
                item = await q.get()
                if item is None or isinstance(item, BaseException):
                    return
                yield name, item
        finally:
            for task in tasks.values():
                task.cancel()
            await asyncio.gather(*tasks.values(), return_exceptions=True)

    async def complete(
        self,
        models: Iterable[str],
        prompt: str,
        *,
        image_jpeg: bytes | None = None,
        temperature: float = 0.2,
    ) -> StreamResult:
        """Whole answer of the first model to answer."""
        result = StreamResult()
        async for model, chunk in self.stream(
            models, prompt, image_jpeg=image_jpeg, ready=lambda t: bool(t.strip()), temperature=temperature
        ):
            result.model = model
            result.text += chunk
        return result


# --------------------------------------------------------------------------- streamed steps

_STEP_RE = re.compile(r"^[ \t]*(?:#|//|--|;)[ \t]*STEP:[ \t]*(.*)$", re.MULTILINE)
_FENCE_RE = re.compile(r"^[ \t]*```[a-zA-Z0-9_+-]*[ \t]*$", re.MULTILINE)


@dataclass(frozen=True, slots=True)
class CodeStep:
    label: str
    code: str


class CodeStepParser:
    """Split streamed code into `# STEP: label` sections; a section is complete when the next
    marker arrives (or the stream ends). Markdown fences are dropped."""

    def __init__(self) -> None:
        self._text = ""
        self._emitted = 0

    def feed(self, chunk: str) -> list[CodeStep]:
        self._text += chunk
        return self._take(final=False)

    def finish(self) -> list[CodeStep]:
        return self._take(final=True)

    def _take(self, *, final: bool) -> list[CodeStep]:
        clean = _FENCE_RE.sub("", self._text)
        marks = list(_STEP_RE.finditer(clean))
        if not marks:
            if final and clean.strip() and self._emitted == 0 and not is_done_reply(clean):
                self._emitted = 1
                return [CodeStep("Step 1", clean.strip("\n"))]
            return []
        bounds = [(m.start(), m.end(), m.group(1).strip()) for m in marks]
        complete = len(bounds) if final else len(bounds) - 1
        steps: list[CodeStep] = []
        for i in range(self._emitted, complete):
            _, body_start, label = bounds[i]
            body_end = bounds[i + 1][0] if i + 1 < len(bounds) else len(clean)
            body = clean[body_start:body_end].strip("\n")
            if body.strip():
                steps.append(CodeStep(label or f"Step {i + 1}", body))
        self._emitted = max(self._emitted, complete)
        return steps


def has_first_step(text: str) -> bool:
    """`ready` for code: the first step is complete once a second marker appears."""
    return len(_STEP_RE.findall(text)) >= 2


def is_done_reply(text: str) -> bool:
    """A review that says the goal is met (and wrote no steps)."""
    return not _STEP_RE.search(text) and bool(re.search(r"\bDONE\b", text))


class JsonLineParser:
    """Complete JSON objects, one per line, from a streamed answer."""

    def __init__(self) -> None:
        self._text = ""

    def feed(self, chunk: str) -> list[dict[str, Any]]:
        self._text += chunk
        *lines, self._text = self._text.split("\n")
        return [obj for obj in (_json_line(line) for line in lines) if obj is not None]

    def finish(self) -> list[dict[str, Any]]:
        rest, self._text = self._text, ""
        obj = _json_line(rest)
        return [obj] if obj is not None else []


def _json_line(line: str) -> dict[str, Any] | None:
    s = line.strip().rstrip(",")
    if not s.startswith("{"):
        return None
    try:
        obj = json.loads(s)
    except ValueError:
        return None
    return {str(k): v for k, v in obj.items()} if isinstance(obj, dict) else None


def has_first_json_line(text: str) -> bool:
    return any(_json_line(line) is not None for line in text.split("\n")[:-1])


# --------------------------------------------------------------------------- script surfaces


@dataclass(frozen=True, slots=True)
class ScriptSurface:
    """How SkyFall can drive one app by script. Pure data: new apps are added by config.

    kind:
      json_bridge     a SkyFall JSON-line bridge inside the app on 127.0.0.1:`port`
                      (Blender ships one; any app that can run Python can host the same one)
      com_javascript  a COM automation object (`progid`) whose `method` runs JavaScript
                      (Photoshop/Illustrator: DoJavaScript; InDesign: DoScript + language id)
      ae_script       After Effects: `AfterFX.exe -r script.jsx` runs in the open instance
      resolve_python  DaVinci Resolve Studio's external Python API (DaVinciResolveScript)
    """

    key: str
    label: str
    processes: tuple[str, ...]
    kind: str
    language: str
    comment: str = "#"
    progid: str = ""
    method: str = "DoJavaScript"
    method_args: tuple[Any, ...] = ()
    port: int = 0
    context_code: str = ""
    hints: str = ""
    # Whether names a step defines are still there in the next step.
    shared_names: bool = True


_PS_CONTEXT = (
    "var out=[];try{var d=app.activeDocument;out.push('document: '+d.name+' '+d.width+'x'+d.height+"
    "' mode '+d.mode);out.push('active layer: '+d.activeLayer.name);var n=Math.min(d.layers.length,30);"
    "for(var i=0;i<n;i++){var l=d.layers[i];out.push('layer '+i+': '+l.name+(l.visible?'':' (hidden)'));}"
    "}catch(e){out.push('no open document');}out.join('\\n');"
)
_AI_CONTEXT = (
    "var out=[];try{var d=app.activeDocument;out.push('document: '+d.name+' '+d.width+'x'+d.height);"
    "out.push('artboards: '+d.artboards.length+', layers: '+d.layers.length+', selected: '+"
    "d.selection.length);for(var i=0;i<Math.min(d.layers.length,20);i++){out.push('layer '+i+': '+"
    "d.layers[i].name);}}catch(e){out.push('no open document');}out.join('\\n');"
)
_ID_CONTEXT = (
    "var out=[];try{var d=app.activeDocument;out.push('document: '+d.name+', pages: '+d.pages.length+"
    "', stories: '+d.stories.length+', selected: '+app.selection.length);}catch(e){out.push('no open "
    "document');}out.join('\\n');"
)
_AE_CONTEXT = (
    "var out=[];var c=app.project.activeItem;if(c&&c instanceof CompItem){out.push('composition: '+c.name+' '"
    "+c.width+'x'+c.height+' '+c.duration+'s @'+c.frameRate+'fps, time '+c.time);out.push('selected layers: '"
    "+c.selectedLayers.length);for(var i=1;i<=Math.min(c.numLayers,25);i++){var l=c.layer(i);"
    "out.push('layer '"
    "+i+': '+l.name+(l.enabled?'':' (off)'));}}else{out.push('no active composition; project items: '+"
    "app.project.numItems);}out.join('\\n');"
)
_RESOLVE_CONTEXT = """
out = []
pm = resolve.GetProjectManager()
project = pm.GetCurrentProject()
out.append("page: %s" % resolve.GetCurrentPage())
if project:
    out.append("project: %s" % project.GetName())
    tl = project.GetCurrentTimeline()
    if tl:
        out.append("timeline: %s, timecode %s, video tracks %s, audio tracks %s" % (
            tl.GetName(), tl.GetCurrentTimecode(), tl.GetTrackCount("video"), tl.GetTrackCount("audio")))
        item = tl.GetCurrentVideoItem()
        if item:
            out.append("clip under playhead: %s" % item.GetName())
result = "\\n".join(out)
"""

DEFAULT_SURFACES: tuple[ScriptSurface, ...] = (
    ScriptSurface(
        key="blender",
        label="Blender",
        processes=("blender",),
        kind="json_bridge",
        language="Python (bpy, bmesh, mathutils; Blender 4/5 API)",
        port=9488,
        hints=(
            "Prefer bpy.data and bmesh over bpy.ops where context matters. Give every new "
            "object a clear name and a material: set the Principled BSDF Base Color and also "
            "material.diffuse_color (that is the colour the solid viewport shows). Openings in "
            "walls must be visible: cut them with a Boolean modifier and apply it, or build "
            "the wall around them. Never delete objects the user made unless asked."
        ),
    ),
    ScriptSurface(
        key="photoshop",
        shared_names=False,
        label="Adobe Photoshop",
        processes=("photoshop",),
        kind="com_javascript",
        language="ExtendScript JavaScript (ES3) for Photoshop",
        comment="//",
        progid="Photoshop.Application",
        context_code=_PS_CONTEXT,
        hints="Work on new layers; never flatten, close or save unless asked. Use app.activeDocument.",
    ),
    ScriptSurface(
        key="illustrator",
        shared_names=False,
        label="Adobe Illustrator",
        processes=("illustrator",),
        kind="com_javascript",
        language="ExtendScript JavaScript (ES3) for Illustrator",
        comment="//",
        progid="Illustrator.Application",
        context_code=_AI_CONTEXT,
        hints="Draw on a new layer; never close or save unless asked.",
    ),
    ScriptSurface(
        key="indesign",
        shared_names=False,
        label="Adobe InDesign",
        processes=("indesign",),
        kind="com_javascript",
        language="ExtendScript JavaScript (ES3) for InDesign",
        comment="//",
        progid="InDesign.Application",
        method="DoScript",
        method_args=(1246973031,),  # ScriptLanguage.JAVASCRIPT
        context_code=_ID_CONTEXT,
    ),
    ScriptSurface(
        key="aftereffects",
        shared_names=False,
        label="Adobe After Effects",
        processes=("afterfx",),
        kind="ae_script",
        language="ExtendScript JavaScript (ES3) for After Effects",
        comment="//",
        context_code=_AE_CONTEXT,
        hints=(
            "Wrap changes in app.beginUndoGroup/endUndoGroup. Use app.project.activeItem as the "
            "composition the user is looking at."
        ),
    ),
    ScriptSurface(
        key="resolve",
        label="DaVinci Resolve",
        processes=("resolve",),
        kind="resolve_python",
        language="Python with the DaVinci Resolve scripting API (`resolve` is connected)",
        context_code=_RESOLVE_CONTEXT,
        hints=(
            "Use resolve.GetProjectManager().GetCurrentProject() and its GetCurrentTimeline(). "
            "Assign a short text to `result` when a step reads something."
        ),
    ),
)


def surface_for(process_name: str, surfaces: Iterable[ScriptSurface]) -> ScriptSurface | None:
    """The scripting surface for a running program, matched on the program name."""
    stem = process_name.casefold().removesuffix(".exe")
    for s in surfaces:
        if any(stem == p or stem.startswith(p) for p in s.processes):
            return s
    return None


# --------------------------------------------------------------------------- script safety

_RISKY_PY = re.compile(
    r"\b(?:import\s+(?:os|sys|subprocess|shutil|socket|urllib|requests|http|ctypes|winreg|pathlib)"
    r"|from\s+(?:os|subprocess|shutil|socket|urllib|requests|http|ctypes|winreg|pathlib)\b"
    r"|__import__|open\s*\(|eval\s*\(|exec\s*\(|os\.|subprocess\.|shutil\."
    r"|wm\.quit|save_as_mainfile|save_mainfile|wm\.read_|\.remove\s*\(\s*bpy\.data\.libraries"
    r"|DeleteTimelines|DeleteProjects|DeleteMediaPool|ExportProject|Quit\s*\()",
)
_RISKY_JS = re.compile(
    r"\b(?:File\s*\(|Folder\s*\(|system\.callSystem|app\.system|Socket\s*\(|\$\.evalFile|"
    r"\.saveAs\s*\(|\.save\s*\(|\.close\s*\(|\.remove\s*\(\s*\)\s*;?\s*//?\s*file|app\.quit|"
    r"executeAction\s*\(\s*(?:charIDToTypeID|stringIDToTypeID)\s*\(\s*['\"](?:save|Sv)|"
    r"app\.project\.save|app\.project\.close)",
    re.IGNORECASE,
)


def script_risk(code: str, surface: ScriptSurface) -> str | None:
    """Reason a step needs the user's explicit OK (files, processes, network, saving, quitting),
    or None for an ordinary edit inside the app."""
    pattern = _RISKY_JS if surface.comment == "//" else _RISKY_PY
    match = pattern.search(code)
    if match is None:
        return None
    return f"The script reaches outside the {surface.label} document ({match.group(0).strip()[:40]})."


# --------------------------------------------------------------------------- runners


class ScriptRunner(Protocol):
    surface: ScriptSurface

    async def ready(self) -> bool: ...

    async def run(self, code: str) -> dict[str, Any]: ...

    async def context(self) -> str: ...

    async def close(self) -> None: ...


class JsonBridgeRunner:
    """A SkyFall JSON-line bridge inside the app (Blender's runs on 127.0.0.1:9488)."""

    def __init__(
        self,
        surface: ScriptSurface,
        *,
        token_path: Path,
        query: Callable[..., dict[str, Any]],
    ) -> None:
        self.surface = surface
        self._token_path = token_path
        self._query = query
        self._fresh = True

    async def _ask(self, request: dict[str, Any], timeout_s: float) -> dict[str, Any]:
        return await asyncio.to_thread(
            self._query, request, port=self.surface.port, token_path=self._token_path, timeout_s=timeout_s
        )

    async def ready(self) -> bool:
        try:
            return bool((await self._ask({"op": "inspect_scene"}, 1.2)).get("ok"))
        except (OSError, ValueError):
            return False

    def new_session(self) -> None:
        """The next step starts a new shared namespace in the app."""
        self._fresh = True

    async def run(self, code: str) -> dict[str, Any]:
        fresh, self._fresh = self._fresh, False
        try:
            resp = await self._ask({"op": "exec_python", "code": code, "fresh": fresh}, 20.0)
        except (OSError, ValueError) as exc:
            return {"ok": False, "error": f"Bridge unreachable: {exc}"}
        if not resp.get("ok"):
            return {"ok": False, "error": str(resp.get("traceback") or resp.get("error") or "failed")[-1500:]}
        out: dict[str, Any] = {"ok": True, "result": resp.get("result"), "state": resp.get("scene")}
        if isinstance(resp.get("changed"), bool):
            out["changed"] = resp["changed"]
        return out

    async def picture(self) -> bytes | None:
        """A rendered view of the whole scene (independent of what is on screen)."""
        TMP_DIR.mkdir(parents=True, exist_ok=True)
        path = TMP_DIR / f"bridge_snapshot_{self.surface.key}.jpg"
        try:
            resp = await self._ask({"op": "snapshot", "path": path.as_posix(), "size": 640}, 15.0)
        except (OSError, ValueError):
            return None
        if not resp.get("ok") or not path.exists():
            return None
        return await asyncio.to_thread(path.read_bytes)

    async def context(self) -> str:
        try:
            resp = await self._ask({"op": "inspect_scene"}, 3.0)
        except (OSError, ValueError):
            return ""
        return json.dumps(resp.get("scene", {}))[:3000] if resp.get("ok") else ""

    async def close(self) -> None:
        return None


class _LineWorker:
    """A long-lived helper process that runs one request per line (base64 JSON in, JSON out),
    so each step costs milliseconds instead of a process start."""

    def __init__(self, cmd: list[str], env: dict[str, str] | None = None) -> None:
        self._cmd = cmd
        self._env = env
        self._proc: asyncio.subprocess.Process | None = None
        self._lock = asyncio.Lock()

    async def _start(self) -> asyncio.subprocess.Process:
        if self._proc is not None and self._proc.returncode is None:
            return self._proc
        TMP_DIR.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ)
        env["TEMP"] = env["TMP"] = str(TMP_DIR)
        if self._env:
            env.update(self._env)
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        self._proc = await asyncio.create_subprocess_exec(
            *self._cmd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=env,
            cwd=str(TMP_DIR),
            creationflags=flags,
        )
        return self._proc

    async def call(self, request: dict[str, Any], timeout_s: float) -> dict[str, Any]:
        async with self._lock:
            try:
                proc = await self._start()
            except OSError as exc:
                return {"ok": False, "error": f"Cannot start helper: {exc}"}
            if proc.stdin is None or proc.stdout is None:
                return {"ok": False, "error": "Helper has no pipes"}
            line = base64.b64encode(json.dumps(request).encode("utf-8")) + b"\n"
            try:
                proc.stdin.write(line)
                await proc.stdin.drain()
                raw = await asyncio.wait_for(proc.stdout.readline(), timeout=timeout_s)
            except (TimeoutError, OSError, ConnectionError) as exc:
                await self.close()
                return {"ok": False, "error": f"Helper did not answer ({type(exc).__name__})"}
            if not raw:
                await self.close()
                return {"ok": False, "error": "Helper stopped"}
            try:
                parsed = json.loads(raw.decode("utf-8", errors="replace"))
            except ValueError:
                return {"ok": False, "error": "Helper sent an unreadable reply"}
            return parsed if isinstance(parsed, dict) else {"ok": False, "error": "Bad reply"}

    async def close(self) -> None:
        proc, self._proc = self._proc, None
        if proc is not None and proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            with contextlib.suppress(Exception):
                await proc.wait()


# Windows PowerShell 5.1 (not pwsh): COM late binding works there for every automation server.
COM_WORKER_PS = r"""
$ErrorActionPreference = 'Stop'
$progid = $args[0]; $method = $args[1]; $extra = @()
if ($args.Count -gt 2 -and $args[2]) { $extra = @($args[2] | ConvertFrom-Json) }
$app = $null
while ($true) {
  $line = [Console]::In.ReadLine()
  if ($null -eq $line) { break }
  try {
    $req = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($line)) | ConvertFrom-Json
    if ($null -eq $app) { $app = New-Object -ComObject $progid }
    $callArgs = @($req.code) + $extra
    $flags = [Reflection.BindingFlags]::InvokeMethod
    $res = $app.GetType().InvokeMember($method, $flags, $null, $app, $callArgs)
    $out = @{ ok = $true; result = [string]$res }
  } catch {
    $out = @{ ok = $false; error = $_.Exception.Message }
  }
  [Console]::Out.WriteLine(($out | ConvertTo-Json -Compress))
  [Console]::Out.Flush()
}
"""


class ComScriptRunner:
    """Run code through a COM automation object (Photoshop/Illustrator `DoJavaScript`,
    InDesign `DoScript`, or any app's equivalent named in its surface)."""

    def __init__(self, surface: ScriptSurface, *, powershell: str = "powershell.exe") -> None:
        self.surface = surface
        TMP_DIR.mkdir(parents=True, exist_ok=True)
        script = TMP_DIR / "com_worker.ps1"
        if not script.exists() or script.read_text(encoding="utf-8") != COM_WORKER_PS:
            script.write_text(COM_WORKER_PS, encoding="utf-8")
        extra = json.dumps(list(surface.method_args)) if surface.method_args else ""
        self._worker = _LineWorker(
            [
                powershell,
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(script),
                surface.progid,
                surface.method,
                extra,
            ]
        )

    async def ready(self) -> bool:
        res = await self._worker.call({"code": "1"}, 15.0)
        return bool(res.get("ok"))

    async def run(self, code: str) -> dict[str, Any]:
        wrapped = f"try{{{code}\n}}catch(e){{'SKYFALL_ERROR: '+e.toString()+' (line '+e.line+')'}}"
        res = await self._worker.call({"code": wrapped}, 30.0)
        text = str(res.get("result") or "")
        if res.get("ok") and text.startswith("SKYFALL_ERROR: "):
            return {"ok": False, "error": text.removeprefix("SKYFALL_ERROR: ")[:1500]}
        return {"ok": bool(res.get("ok")), "result": text[:2000], "error": str(res.get("error") or "")}

    async def context(self) -> str:
        if not self.surface.context_code:
            return ""
        res = await self._worker.call({"code": self.surface.context_code}, 10.0)
        return str(res.get("result") or "")[:3000] if res.get("ok") else ""

    async def close(self) -> None:
        await self._worker.close()


class AfterEffectsRunner:
    """After Effects runs `AfterFX.exe -r file.jsx` inside the open instance. The script writes
    its result to a file, which is read back."""

    def __init__(self, surface: ScriptSurface, *, exe: str) -> None:
        self.surface = surface
        self._exe = exe
        self._serial = 0

    async def _exec(self, code: str, timeout_s: float) -> dict[str, Any]:
        TMP_DIR.mkdir(parents=True, exist_ok=True)
        self._serial += 1
        out = TMP_DIR / f"ae_result_{os.getpid()}_{self._serial}.txt"
        src = TMP_DIR / f"ae_step_{os.getpid()}_{self._serial}.jsx"
        out.unlink(missing_ok=True)
        target = out.as_posix()
        src.write_text(
            "(function(){var r;try{r=(function(){return eval("
            + json.dumps(code)
            + ");})();r='OK:'+(r===undefined?'':String(r));}"
            + "catch(e){r='ERR:'+e.toString()+' (line '+e.line+')';}"
            + f"var f=new File({json.dumps(target)});f.encoding='UTF-8';f.open('w');"
            + "f.write(r);f.close();})();",
            encoding="utf-8",
        )
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        try:
            subprocess.Popen(
                [self._exe, "-r", str(src)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=flags,
            )
        except OSError as exc:
            return {"ok": False, "error": f"Cannot reach After Effects: {exc}"}
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            await asyncio.sleep(0.05)
            if out.exists():
                with contextlib.suppress(OSError):
                    text = out.read_text(encoding="utf-8")
                    if text:
                        out.unlink(missing_ok=True)
                        src.unlink(missing_ok=True)
                        if text.startswith("OK:"):
                            return {"ok": True, "result": text[3:2003]}
                        return {"ok": False, "error": text.removeprefix("ERR:")[:1500]}
        return {"ok": False, "error": "After Effects did not run the script in time"}

    async def ready(self) -> bool:
        return bool((await self._exec("1", 10.0)).get("ok"))

    async def run(self, code: str) -> dict[str, Any]:
        return await self._exec(code, 30.0)

    async def context(self) -> str:
        res = await self._exec(self.surface.context_code, 10.0) if self.surface.context_code else {}
        return str(res.get("result") or "")[:3000] if res.get("ok") else ""

    async def close(self) -> None:
        return None


RESOLVE_WORKER_PY = r"""
import base64, json, sys, traceback
import DaVinciResolveScript as dvr
resolve = dvr.scriptapp("Resolve")
ns = {"resolve": resolve, "dvr": dvr, "result": None}
for line in sys.stdin:
    try:
        req = json.loads(base64.b64decode(line.strip()).decode("utf-8"))
        if resolve is None:
            raise RuntimeError("Resolve is not reachable (external scripting needs Resolve Studio with "
                               "Preferences > System > General > External scripting set to Local)")
        ns["result"] = None
        exec(compile(req["code"], "<skyfall_resolve>", "exec"), ns, ns)
        out = {"ok": True, "result": None if ns.get("result") is None else str(ns["result"])[:2000]}
    except Exception as exc:
        out = {"ok": False, "error": "".join(traceback.format_exception_only(type(exc), exc))[-1500:]}
    sys.stdout.write(json.dumps(out) + "\n"); sys.stdout.flush()
"""


def resolve_environment() -> dict[str, str]:
    """Environment the Resolve scripting module needs (standard Windows install paths)."""
    program_data = os.environ.get("PROGRAMDATA", "C:/ProgramData")
    program_files = os.environ.get("PROGRAMFILES", "C:/Program Files")
    api = Path(program_data) / "Blackmagic Design/DaVinci Resolve/Support/Developer/Scripting"
    lib = Path(program_files) / "Blackmagic Design/DaVinci Resolve/fusionscript.dll"
    modules = str(api / "Modules")
    path = os.environ.get("PYTHONPATH", "")
    return {
        "RESOLVE_SCRIPT_API": str(api),
        "RESOLVE_SCRIPT_LIB": str(lib),
        "PYTHONPATH": f"{modules}{os.pathsep}{path}" if path else modules,
    }


class ResolveRunner:
    """DaVinci Resolve Studio's external Python API, in a long-lived helper process."""

    def __init__(self, surface: ScriptSurface, *, python: str = sys.executable) -> None:
        self.surface = surface
        TMP_DIR.mkdir(parents=True, exist_ok=True)
        script = TMP_DIR / "resolve_worker.py"
        if not script.exists() or script.read_text(encoding="utf-8") != RESOLVE_WORKER_PY:
            script.write_text(RESOLVE_WORKER_PY, encoding="utf-8")
        self._worker = _LineWorker([python, "-I", str(script)], env=resolve_environment())

    async def ready(self) -> bool:
        return bool(
            (await self._worker.call({"code": "result = resolve.GetVersionString()"}, 15.0)).get("ok")
        )

    async def run(self, code: str) -> dict[str, Any]:
        return await self._worker.call({"code": code}, 30.0)

    async def context(self) -> str:
        res = await self._worker.call({"code": self.surface.context_code}, 10.0)
        return str(res.get("result") or "")[:3000] if res.get("ok") else ""

    async def close(self) -> None:
        await self._worker.close()


# --------------------------------------------------------------------------- pictures


def window_jpeg(
    frame_jpeg: bytes, region_norm: tuple[float, float, float, float] | None, *, max_side: int = 1024
) -> bytes:
    """Crop the desktop frame to a window (`x, y, w, h` in 0..1000 of the frame) and shrink it."""
    with Image.open(io.BytesIO(frame_jpeg)) as img:
        rgb = img.convert("RGB")
        if region_norm is not None:
            w, h = rgb.size
            x, y, rw, rh = region_norm
            box = (
                max(0, round(x / 1000 * w)),
                max(0, round(y / 1000 * h)),
                min(w, max(1, round((x + rw) / 1000 * w))),
                min(h, max(1, round((y + rh) / 1000 * h))),
            )
            if box[2] - box[0] > 16 and box[3] - box[1] > 16:
                rgb = rgb.crop(box)
        rgb.thumbnail((max_side, max_side))
        buf = io.BytesIO()
        rgb.save(buf, format="JPEG", quality=80)
        return buf.getvalue()


# --------------------------------------------------------------------------- the scripted lane


@dataclass(slots=True)
class LiveReport:
    ok: bool = False
    steps_run: int = 0
    steps_failed: int = 0
    repaired: int = 0
    reviews: int = 0
    first_step_ms: int = 0
    models: list[str] = field(default_factory=list)
    # First error of each step that failed (before any repair), for the run log.
    errors: list[str] = field(default_factory=list)
    summary: str = ""
    error: str = ""


Progress = Callable[[str, str], Awaitable[None]]
Confirm = Callable[..., Awaitable[bool]]


REFERENCE_NOTE = (
    "REFERENCE: the attached picture is what the user wants it to look like. Match its overall "
    "shape, proportions, parts, colours and style as closely as {app} allows; the request says "
    "what to take from it."
)


def side_by_side(reference_jpeg: bytes, current_jpeg: bytes | None, *, height: int = 640) -> bytes:
    """One picture with the user's reference on the left and the work so far on the right, for
    models that take a single image."""
    with Image.open(io.BytesIO(reference_jpeg)) as ref:
        left = ref.convert("RGB")
    left = left.resize((max(1, round(left.width * height / max(1, left.height))), height))
    if current_jpeg is None:
        right = Image.new("RGB", (height, height), (40, 40, 40))
    else:
        with Image.open(io.BytesIO(current_jpeg)) as cur:
            right = cur.convert("RGB")
        right = right.resize((max(1, round(right.width * height / max(1, right.height))), height))
    out = Image.new("RGB", (left.width + right.width + 12, height), (255, 255, 255))
    out.paste(left, (0, 0))
    out.paste(right, (left.width + 12, 0))
    buf = io.BytesIO()
    out.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def build_prompt(
    surface: ScriptSurface,
    goal: str,
    context: str,
    *,
    done: list[str] | None = None,
    reference: bool = False,
) -> str:
    m = surface.comment
    lines = [
        f"You drive {surface.label} live by script, in {surface.language}. The user is watching the "
        "app, so build the result in small visible steps, most important shapes first.",
        f"Write each step as a line `{m} STEP: <short label>` followed by its code. Each step runs on "
        "its own the moment it arrives"
        + (
            ", in a namespace shared with the earlier steps (names they defined still exist)."
            if surface.shared_names
            else ". Steps do NOT share variables: look objects up again (by name) in every step."
        )
        + " Steps must not depend on code that comes after them. A failing step is undone, so "
        "each step should do one thing completely.",
        "Output only steps: no prose, no Markdown fences. Never save, close, quit, delete the user's "
        "own work, or touch files, processes or the network unless the request says so.",
    ]
    if surface.hints:
        lines.append(f"Notes for {surface.label}: {surface.hints}")
    lines.append(
        f"WHAT THE USER HAS OPEN NOW:\n{context or '(state unavailable; the picture shows the app)'}"
    )
    if done:
        lines.append("ALREADY DONE (do not repeat):\n" + "\n".join(f"- {d}" for d in done[-30:]))
    if reference:
        lines.append(REFERENCE_NOTE.format(app=surface.label))
    lines.append(f"REQUEST: {goal}")
    return "\n\n".join(lines)


def review_prompt(
    surface: ScriptSurface, goal: str, context: str, done: list[str], *, reference: bool = False
) -> str:
    m = surface.comment
    shows = (
        "The picture shows the user's reference on the LEFT and the app now on the RIGHT: the "
        "result must resemble the reference as the request asks"
        if reference
        else "The picture shows the app now"
    )
    return (
        f"You check work done live in {surface.label} ({surface.language}). {shows}; the state "
        "below is read from the app.\n\n"
        f"REQUEST: {goal}\n\nSTEPS ALREADY RUN:\n" + "\n".join(f"- {d}" for d in done[-40:]) + "\n\n"
        f"STATE NOW:\n{context or '(unavailable)'}\n\n"
        "Be strict, like the user looking at it: list to yourself every part a person expects from "
        "this request (for an object: all its usual parts, sensible proportions, parts touching, "
        "nothing floating or hidden inside another, visible colours), then compare with the picture "
        "and the state. Answer only DONE when nothing important is missing or wrong. Otherwise "
        "write the fix-up steps that make it right, each as "
        f"`{m} STEP: <short label>` followed by its code (same rules: "
        "small visible steps, no prose, no Markdown, never save/close/quit or touch files)."
    )


def repair_prompt(surface: ScriptSurface, goal: str, step: CodeStep, error: str, context: str) -> str:
    m = surface.comment
    return (
        f"This step failed in {surface.label} ({surface.language}) while working on: {goal}\n"
        f"STEP: {step.label}\nCODE:\n{step.code}\n\nERROR:\n{error[-1200:]}\n\n"
        f"STATE NOW:\n{context[:1500]}\n\n"
        f"Write the corrected step only, as `{m} STEP: {step.label}` followed by its code. No prose."
    )


REVIEW_WAIT_S = 60.0
"""How long a review may take to write its first step. It runs after the visible build, so a
slow review never delays the first changes."""


class LiveScriptSession:
    """Stream steps from the fastest capable model into an app's scripting surface."""

    def __init__(
        self,
        race: ModelRace,
        runner: ScriptRunner,
        *,
        fast_models: list[str],
        strong_models: list[str],
        review_rounds: int = 2,
        capture: Callable[[], Awaitable[bytes | None]] | None = None,
        on_progress: Progress,
        confirm: Confirm | None,
        is_active: Callable[[], bool],
        fallback: Callable[[str, bytes | None], Awaitable[str | None]] | None = None,
        reference_jpeg: bytes | None = None,
    ) -> None:
        self._race = race
        self._runner = runner
        self._reference = reference_jpeg
        self._fast = fast_models
        self._strong = strong_models
        self._review_rounds = max(0, review_rounds)
        self._capture = capture
        self._progress = on_progress
        self._confirm = confirm
        self._active = is_active
        self._fallback = fallback
        self.done: list[str] = []
        self.report = LiveReport()

    @property
    def surface(self) -> ScriptSurface:
        return self._runner.surface

    async def _picture(self) -> bytes | None:
        """The app's own picture of the work when it can render one (it shows the work even
        when the app is behind other windows), else a capture of the app window."""
        own = getattr(self._runner, "picture", None)
        if own is not None:
            with contextlib.suppress(Exception):
                shot = await own()
                if shot:
                    return bytes(shot)
        if self._capture is None:
            return None
        with contextlib.suppress(Exception):
            return await self._capture()
        return None

    async def _run_step(self, goal: str, step: CodeStep) -> bool:
        risk = script_risk(step.code, self.surface)
        if risk is not None and (
            self._confirm is None or not await self._confirm(step.code[:400], risk, explicit=True)
        ):
            self.done.append(f"{step.label} (skipped: needs the user's OK)")
            return False
        await self._progress(step.label[:80], self.report.models[-1] if self.report.models else "")
        res = await self._runner.run(step.code)
        if res.get("ok"):
            self.report.steps_run += 1
            self.done.append(step.label)
            return True
        error = str(res.get("error") or "failed")
        last = error.strip().splitlines()[-1] if error.strip() else "failed"
        self.report.errors.append(f"{step.label}: {last[:160]}")
        # One repair, with the error and the current state, before moving on.
        context = await self._runner.context()
        fixed = await self._race.complete(
            self._fast + self._strong, repair_prompt(self.surface, goal, step, error, context)
        )
        steps = CodeStepParser()
        repaired = steps.feed(fixed.text) + steps.finish()
        if repaired and self._active():
            again = await self._runner.run(repaired[0].code)
            if again.get("ok"):
                self.report.steps_run += 1
                self.report.repaired += 1
                self.done.append(f"{step.label} (repaired)")
                return True
        self.report.steps_failed += 1
        self.done.append(f"{step.label} (failed: {error.splitlines()[-1][:100] if error else 'error'})")
        return False

    async def _stream_steps(
        self,
        goal: str,
        models: list[str],
        prompt: str,
        picture: bytes | None,
        started: float,
        *,
        parallel: int | None = None,
        wait_s: float | None = None,
    ) -> tuple[int, str]:
        """Run steps as they arrive. Returns (steps seen, full text)."""
        parser = CodeStepParser()
        seen = 0
        text = ""
        async for model, chunk in self._race.stream(
            models,
            prompt,
            image_jpeg=picture,
            ready=has_first_step,
            parallel=parallel,
            first_unit_timeout_s=wait_s,
        ):
            if not self.report.models or self.report.models[-1] != model:
                self.report.models.append(model)
            text += chunk
            for step in parser.feed(chunk):
                if not self._active():
                    return seen, text
                if seen == 0 and not self.report.first_step_ms:
                    self.report.first_step_ms = round((time.monotonic() - started) * 1000)
                seen += 1
                await self._run_step(goal, step)
        for step in parser.finish():
            if not self._active():
                break
            seen += 1
            await self._run_step(goal, step)
        if not text and self._fallback is not None:
            # Every streaming model is cooling down: ask the slower fallback once.
            answer = await self._fallback(prompt, picture)
            if answer:
                fallback_steps = CodeStepParser()
                for step in fallback_steps.feed(answer) + fallback_steps.finish():
                    if not self._active():
                        break
                    seen += 1
                    await self._run_step(goal, step)
                text = answer
        return seen, text

    async def run(self, goal: str) -> LiveReport:
        started = time.monotonic()
        reset = getattr(self._runner, "new_session", None)
        if reset is not None:
            reset()
        # The first pass starts from the app's own state (tens of milliseconds to read), not a
        # picture: a picture makes the first model answer several times slower. Pictures are
        # used by the reviews, after the user already sees the work.
        context = await self._runner.context()
        await self._progress(f"Working in {self.surface.label}", "")
        # With a reference picture the first pass must see it: it is what to build.
        seen, _ = await self._stream_steps(
            goal,
            self._fast + self._strong,
            build_prompt(self.surface, goal, context, reference=self._reference is not None),
            self._reference,
            started,
        )
        if seen == 0:
            self.report.error = "No model wrote any steps (all models busy or out of quota)."
            return self.report
        for _ in range(self._review_rounds):
            if not self._active():
                break
            await self._progress("Checking the result", "")
            context, picture = await asyncio.gather(self._runner.context(), self._picture())
            if self._reference is not None:
                picture = side_by_side(self._reference, picture)
            prompt = review_prompt(
                self.surface, goal, context, self.done, reference=self._reference is not None
            )
            # Strong models and the fastest one race; whichever writes first does the fixes.
            text_seen, text = await self._stream_steps(
                goal,
                self._strong[:2] + self._fast[:1] + self._strong[2:] + self._fast[1:],
                prompt,
                picture,
                started,
                parallel=3,
                wait_s=REVIEW_WAIT_S,
            )
            self.report.reviews += 1
            if text_seen == 0 or is_done_reply(text):
                break
        self.report.ok = self.report.steps_run > 0 and self.report.steps_failed <= self.report.steps_run // 2
        self.report.summary = (
            f"{self.report.steps_run} steps in {self.surface.label}"
            + (f", {self.report.repaired} repaired" if self.report.repaired else "")
            + (f", {self.report.steps_failed} failed" if self.report.steps_failed else "")
            + f"; first change after {self.report.first_step_ms} ms"
        )
        return self.report


def make_runner(
    surface: ScriptSurface,
    *,
    exe_path: str | None,
    token_path: Path,
    bridge_query: Callable[..., dict[str, Any]],
) -> ScriptRunner | None:
    """The runner for a surface, or None when this machine cannot drive it that way."""
    if surface.kind == "json_bridge":
        return JsonBridgeRunner(surface, token_path=token_path, query=bridge_query)
    if sys.platform != "win32":
        return None
    if surface.kind == "com_javascript" and surface.progid:
        return ComScriptRunner(surface)
    if surface.kind == "ae_script" and exe_path:
        return AfterEffectsRunner(surface, exe=exe_path)
    if surface.kind == "resolve_python":
        return ResolveRunner(surface)
    return None


# --------------------------------------------------------------------------- reviewer for live steps

REVIEW_AFTER_STEPS = 3
"""Steps the voice model makes before its work is looked at."""
REVIEW_QUIET_S = 1.2
"""The review starts once no step has arrived for this long (the model has paused or finished)."""
MAX_REVIEWS_PER_GOAL = 2
REVIEW_TIMEOUT_S = 25.0


def critique_prompt(surface: ScriptSurface, goal: str, context: str) -> str:
    """Ask for problems a person would notice, in words (the voice model writes the fixes)."""
    return "\n".join(
        [
            f'Someone is changing {surface.label} live for this request: "{goal}".',
            "Look at the picture of the app now and the state below. Be strict, like the user: "
            "think of every part a person expects from this request (all its usual parts, sensible "
            "proportions, parts touching, nothing floating or hidden inside another, visible "
            "colours) and compare.",
            "If nothing important is missing or wrong, answer only DONE. Otherwise list at most 3 "
            "concrete problems, one per line, each under 15 words, most important first. No code.",
            f"State:\n{context[:2500] or '(none)'}",
        ]
    )


def critique_issues(text: str) -> list[str] | None:
    """The reviewer's problems as short lines; None when it said the work is done."""
    if is_done_reply(text):
        return None
    issues: list[str] = []
    for raw in text.splitlines():
        line = re.sub(r"^\s*(?:[-*\u2022]|\d+[.)])\s*", "", raw).strip()
        if line and line.upper() != "DONE":
            issues.append(line[:140])
    return issues[:3] or None


class LiveReviewer:
    """Looks at the voice model's live script work once it pauses, and hands back what to fix.

    The voice model writes each step itself (fast, and it knows the conversation and the
    screen); this reviewer adds the judgement of a stronger model without slowing any step:
    it runs only while no step is arriving, and a new step cancels a review in progress.
    """

    def __init__(
        self,
        race: ModelRace,
        *,
        models: Callable[[], list[str]],
        tell: Callable[[str], Awaitable[bool]],
        on_log: Callable[[str], None] | None = None,
        after_steps: int = REVIEW_AFTER_STEPS,
        quiet_s: float = REVIEW_QUIET_S,
        max_reviews: int = MAX_REVIEWS_PER_GOAL,
    ) -> None:
        self._race = race
        self._models = models
        self._tell = tell
        self._log = on_log or (lambda _text: None)
        self._after_steps = after_steps
        self._quiet_s = quiet_s
        self._max_reviews = max_reviews
        self._goal = ""
        self._steps = 0
        self._reviews = 0
        self._done = False
        self._task: asyncio.Task[None] | None = None

    @property
    def goal(self) -> str:
        return self._goal

    @property
    def reviews(self) -> int:
        return self._reviews

    def cancel(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()
        self._task = None

    def note_step(
        self,
        goal: str,
        surface: ScriptSurface,
        look: Callable[[], Awaitable[tuple[bytes | None, str]]],
    ) -> None:
        """A step just ran for `goal`. Schedules (or pushes back) the next review."""
        if goal != self._goal:
            self.cancel()
            self._goal, self._steps, self._reviews, self._done = goal, 0, 0, False
        self.cancel()  # a newer step makes any picture taken so far out of date
        if self._done or self._reviews >= self._max_reviews:
            return
        self._steps += 1
        if self._steps < self._after_steps or not self._race.candidates(self._models()):
            return
        self._task = asyncio.create_task(self._review_later(goal, surface, look))

    async def _review_later(
        self,
        goal: str,
        surface: ScriptSurface,
        look: Callable[[], Awaitable[tuple[bytes | None, str]]],
    ) -> None:
        await asyncio.sleep(self._quiet_s)
        picture, context = await look()
        started = time.monotonic()
        try:
            reply = await asyncio.wait_for(
                self._race.complete(
                    self._models(), critique_prompt(surface, goal, context), image_jpeg=picture
                ),
                timeout=REVIEW_TIMEOUT_S,
            )
        except TimeoutError:
            self._log(f"Review of {surface.label} timed out")
            return
        if goal != self._goal or not reply.text.strip():
            return
        self._reviews += 1
        self._steps = 0
        issues = critique_issues(reply.text)
        took = round((time.monotonic() - started) * 1000)
        if issues is None:
            self._done = True
            self._log(f"{surface.label} looks complete ({reply.model}, {took} ms)")
            return
        self._log(f"{surface.label}: {len(issues)} fixes from {reply.model} ({took} ms)")
        listed = "; ".join(f"{i}) {text}" for i, text in enumerate(issues, 1))
        await self._tell(
            f'Reviewer looking at {surface.label} now, for "{goal}". Still to fix: {listed}. '
            "Fix these now with app_script, then say in a few words what you changed."
        )
