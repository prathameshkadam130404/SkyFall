"""Universal creative & complex workflow engine (Blender 3D, Photoshop, Paint, DaVinci, ALL apps)."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import socket
from pathlib import Path
from typing import Any

from skyfall_brain.config import CreativeConfig
from skyfall_brain.os_control.app_launcher import (
    AppCatalog,
    process_image_path,
    set_clipboard_text,
)
from skyfall_brain.os_control.blender_live_server import (
    DEFAULT_BLENDER_PORT,
    DEFAULT_TOKEN_PATH,
    install_startup_bridge,
    registered_port,
)
from skyfall_brain.os_control.live_creative import (
    DEFAULT_SURFACES,
    JsonLineParser,
    LiveScriptSession,
    ModelRace,
    ScriptRunner,
    ScriptSurface,
    has_first_json_line,
    make_runner,
    surface_for,
    window_jpeg,
)
from skyfall_brain.proto import (
    CircleTargetItem,
    ClickAction,
    DragAction,
    FloatingLabelItem,
    FramePacket,
    InputAction,
    KeyChordAction,
    MouseButton,
    MoveNormalizedAction,
    RectPx,
    ScrollAction,
    SetAnnotationsCmd,
    SetCursorRippleCmd,
    StrokePathAction,
    TypeTextAction,
    WindowInfo,
    WindowOperation,
)
from skyfall_brain.providers.model_router import D_DRIVE_TMP, CognitiveRouter, extract_json_object
from skyfall_brain.providers.visual_grounder import annotate_grid_crop
from skyfall_brain.safety.policy_guard import PolicyGuard, PolicyVerdict
from skyfall_brain.task_control import same_window, window_candidates


def query_blender_rpc(
    request: dict[str, Any],
    *,
    host: str = "127.0.0.1",
    port: int = DEFAULT_BLENDER_PORT,
    token_path: Path = DEFAULT_TOKEN_PATH,
    timeout_s: float = 15.0,
) -> dict[str, Any]:
    """Send one authenticated JSON-line RPC request to the live Blender bridge."""
    if host != "127.0.0.1":
        raise ValueError("Blender RPC requires 127.0.0.1")
    payload = dict(request)
    if token_path.exists():
        payload["token"] = token_path.read_text(encoding="utf-8").strip()
    raw = (json.dumps(payload) + "\n").encode("utf-8")

    with socket.create_connection((host, port), timeout=timeout_s) as sock:
        sock.settimeout(timeout_s)
        sock.sendall(raw)
        chunks = bytearray()
        while len(chunks) < 2_097_152:
            data = sock.recv(4096)
            if not data:
                break
            chunks.extend(data)
            if b"\n" in data:
                break
    decoded = bytes(chunks).decode("utf-8", errors="replace").strip()
    if not decoded:
        return {"ok": False, "error": "Empty reply from Blender RPC bridge"}
    parsed = json.loads(decoded.splitlines()[0])
    return parsed if isinstance(parsed, dict) else {"ok": False, "error": "Invalid JSON reply"}


def _clean_code_block(raw: str) -> str:
    txt = raw.strip()
    if txt.startswith("```"):
        lines = txt.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        return "\n".join(lines).strip()
    return txt


class CreativeTaskEngine:
    """Executes complex 3D, artistic, and cross-application workflows using Tier-3 + Real OS I/O."""

    def __init__(
        self,
        *,
        router: CognitiveRouter,
        app_catalog: AppCatalog,
        policy: PolicyGuard,
        blender_port: int = DEFAULT_BLENDER_PORT,
        token_path: Path = DEFAULT_TOKEN_PATH,
        creative: CreativeConfig | None = None,
        race: ModelRace | None = None,
    ) -> None:
        self._router = router
        self._catalog = app_catalog
        self._policy = policy
        self._blender_port = blender_port
        self._token_path = token_path
        self._creative = creative or CreativeConfig()
        client = getattr(router, "client", None)
        self._race = race or ModelRace(client, ledger=getattr(router, "ledger", None))
        extra = tuple(
            ScriptSurface(
                key=c.key,
                label=c.label,
                processes=tuple(p.casefold() for p in c.processes),
                kind=c.kind,
                language=c.language,
                comment=c.comment,
                progid=c.progid,
                method=c.method,
                method_args=tuple(c.method_args),
                port=c.port,
                context_code=c.context_code,
                hints=c.hints,
                shared_names=c.shared_names,
            )
            for c in self._creative.surfaces
        )
        # User-configured surfaces first, so they can override a built-in one.
        built_in = tuple(
            dataclasses.replace(s, port=blender_port) if s.key == "blender" else s for s in DEFAULT_SURFACES
        )
        self._surfaces: tuple[ScriptSurface, ...] = extra + built_in
        # Apps the user allowed SkyFall to edit by script in this session (asked once per app).
        self._approved: set[str] = set()
        self._runners: dict[str, ScriptRunner] = {}

    @property
    def fast_models(self) -> list[str]:
        return list(self._creative.fast_models)

    @property
    def strong_models(self) -> list[str]:
        return list(self._creative.strong_models)

    async def execute(
        self,
        *,
        goal: str,
        app_name: str | None,
        ipc: Any,
        virtual_screen: RectPx,
        on_progress: Any,
        confirm_callback: Any,
        is_active_fn: Any,
        verify_visually: bool = True,
        reference_jpeg: bytes | None = None,
    ) -> dict[str, Any]:
        """Do `goal` in a creative app as it happens. `reference_jpeg` is a picture the result
        should look like (an image the user grabbed from the web or another app).

        An app with a scripting surface is driven by script, step by step as the model writes
        them; any other app (or one whose scripting is not reachable) is driven through its UI,
        also step by step. Nothing waits for a whole plan before the first change.
        """
        wins: list[WindowInfo] = await ipc.list_windows()
        target_app = (app_name or "").strip()
        target = self._target_window(wins, target_app, goal)
        surface = surface_for(target.process_name, self._surfaces) if target is not None else None
        if surface is None and target is None and target_app:
            # The app is not open: its name still says whether it has a scripting surface.
            surface = surface_for(target_app.replace(" ", ""), self._surfaces) or next(
                (s for s in self._surfaces if s.label.casefold() == target_app.casefold()), None
            )
        if surface is None and "blender" in f"{target_app} {goal}".lower():
            surface = next(s for s in self._surfaces if s.key == "blender")
        if surface is not None:
            scripted = await self._execute_scripted(
                surface=surface,
                target=target,
                goal=goal,
                ipc=ipc,
                windows=wins,
                virtual_screen=virtual_screen,
                on_progress=on_progress,
                confirm_callback=confirm_callback,
                is_active_fn=is_active_fn,
                reference_jpeg=reference_jpeg,
            )
            if scripted is not None:
                return scripted

        if target is None and target_app:
            with contextlib.suppress(OSError, ValueError, RuntimeError):
                target = await self._ensure_app_focused(target_app, ipc=ipc)
        if target is not None and not target.is_foreground and not _background(ipc):
            ok, _, _ = await ipc.manage_window(WindowOperation.FOCUS, target_hwnd=target.hwnd)
            if not ok:
                return {"ok": False, "blocked": True, "reason": "Could not bring the app to the front."}

        return await self._execute_universal_vision_gui(
            goal=goal,
            app_name=(target.process_name if target is not None else target_app) or None,
            ipc=ipc,
            virtual_screen=virtual_screen,
            on_progress=on_progress,
            confirm_callback=confirm_callback,
            is_active_fn=is_active_fn,
            verify_visually=verify_visually,
        )

    @staticmethod
    def _target_window(wins: list[WindowInfo], app_name: str, goal: str) -> WindowInfo | None:
        """The app window the goal is about: the named app, else the window in front."""
        main = [w for w in wins if not w.is_overlay and not w.owner_hwnd and not w.is_minimized]
        if app_name:
            matches = [w for w in window_candidates(wins, app_name) if w in main]
            return matches[0] if matches else None
        if "blender" in goal.lower():
            blender = [w for w in main if "blender" in w.process_name.lower()]
            if blender:
                return blender[0]
        return next((w for w in main if w.is_foreground), None)

    # ------------------------------------------------------------------ live (voice model) scripting

    @property
    def race(self) -> ModelRace:
        return self._race

    def surface_of(self, window: WindowInfo) -> ScriptSurface | None:
        """The scripting surface of the app this window belongs to, if it has one."""
        return surface_for(window.process_name, self._surfaces)

    def surface_named(self, name: str) -> ScriptSurface | None:
        """A scripting surface by app name ("blender", "Photoshop", "Adobe After Effects")."""
        clean = name.casefold().strip()
        return surface_for(clean.replace(" ", ""), self._surfaces) or next(
            (s for s in self._surfaces if clean in (s.key, s.label.casefold())), None
        )

    def is_approved(self, key: str) -> bool:
        return key in self._approved

    def approve(self, key: str) -> None:
        """The user allowed live scripting of this app for the session."""
        self._approved.add(key)

    async def live_runner(
        self, surface: ScriptSurface, target: WindowInfo | None, *, ipc: Any, windows: list[WindowInfo]
    ) -> ScriptRunner | None:
        """A ready runner for the voice model's own script steps (shared with background tasks)."""
        return await self._runner_for(surface, target, ipc=ipc, windows=windows)

    async def _runner_for(
        self,
        surface: ScriptSurface,
        target: WindowInfo | None,
        *,
        ipc: Any,
        windows: list[WindowInfo],
    ) -> ScriptRunner | None:
        """A ready runner for this app, connecting (and for Blender, starting the bridge) once."""
        if surface.kind == "json_bridge" and target is not None:
            # Several windows of the same app each run their own bridge: talk to the one the
            # user is working in, never to another window's.
            own = await asyncio.to_thread(registered_port, target.process_id, surface.key)
            if own is not None:
                surface = dataclasses.replace(surface, port=own)
        cache_key = f"{surface.key}:{surface.port}"
        runner = self._runners.get(cache_key)
        if runner is not None and await runner.ready():
            return runner
        exe = await asyncio.to_thread(process_image_path, target.process_id) if target is not None else None
        runner = make_runner(
            surface,
            exe_path=exe,
            token_path=self._token_path,
            bridge_query=query_blender_rpc,
        )
        if runner is None:
            return None
        if not await runner.ready():
            if surface.key != "blender":
                await runner.close()
                return None
            try:
                ready = await self._ensure_blender_rpc_ready(ipc=ipc, windows=windows)
            except RuntimeError:
                ready = False
            if not ready or not await runner.ready():
                return None
        self._runners[cache_key] = runner
        return runner

    async def _execute_scripted(
        self,
        *,
        surface: ScriptSurface,
        target: WindowInfo | None,
        goal: str,
        ipc: Any,
        windows: list[WindowInfo],
        virtual_screen: RectPx,
        on_progress: Any,
        confirm_callback: Any,
        is_active_fn: Any,
        reference_jpeg: bytes | None = None,
    ) -> dict[str, Any] | None:
        """Drive the app by script, live. None when its scripting cannot be reached (the caller
        then uses the app's UI instead)."""
        if surface.key not in self._approved:
            if confirm_callback is None or not await confirm_callback(
                goal, f"Allow SkyFall to edit {surface.label} live by script for this session?"
            ):
                return {
                    "ok": False,
                    "blocked": True,
                    "reason": f"Editing {surface.label} by script was declined",
                }
            if not is_active_fn():
                return {"ok": False, "error": "Stopped by user"}
            self._approved.add(surface.key)
        await on_progress(f"Connecting to {surface.label}", "")
        runner = await self._runner_for(surface, target, ipc=ipc, windows=windows)
        if runner is None:
            await on_progress(f"{surface.label} scripting not reachable; working through its window", "")
            return None
        if target is None:
            target = next(
                (w for w in await ipc.list_windows() if surface_for(w.process_name, (surface,)) is not None),
                None,
            )

        async def capture() -> bytes | None:
            if target is None:
                return None
            pkt: FramePacket = await ipc.request_frame(timeout_s=3.0)
            b = target.bounds
            span_w = max(1, virtual_screen.width)
            span_h = max(1, virtual_screen.height)
            region = (
                (b.x - virtual_screen.x) / span_w * 1000.0,
                (b.y - virtual_screen.y) / span_h * 1000.0,
                b.width / span_w * 1000.0,
                b.height / span_h * 1000.0,
            )
            return await asyncio.to_thread(window_jpeg, pkt.data, region)

        async def fallback(prompt: str, picture: bytes | None) -> str | None:
            image_path = None
            if picture:
                D_DRIVE_TMP.mkdir(parents=True, exist_ok=True)
                image_path = D_DRIVE_TMP / "creative_fallback.jpg"
                await asyncio.to_thread(image_path.write_bytes, picture)
            text, _ = await self._router.generate_specialist(
                prompt, image_path=image_path, timeout_s=BLENDER_CODE_TIMEOUT_S, prefer_free_first=False
            )
            return text

        session = LiveScriptSession(
            self._race,
            runner,
            fast_models=self.fast_models,
            strong_models=self.strong_models,
            review_rounds=self._creative.review_rounds,
            capture=capture,
            on_progress=on_progress,
            confirm=confirm_callback,
            is_active=is_active_fn,
            fallback=fallback,
            reference_jpeg=reference_jpeg,
        )
        report = await session.run(goal)
        if report.steps_run:
            await _show_done(ipc, f"{surface.label}: {report.summary}", True)
        return {
            "ok": report.ok,
            "verified": report.reviews > 0,
            "summary": report.summary or report.error,
            "error": report.error or None,
            "steps": session.done[-20:],
            "models": report.models,
            "first_step_ms": report.first_step_ms,
            "tier": " + ".join(report.models) or "Unavailable",
        }

    async def _ensure_app_focused(self, app_query: str, *, ipc: Any) -> WindowInfo | None:
        wins: list[WindowInfo] = await ipc.list_windows()
        matches = window_candidates(wins, app_query)
        if not matches:
            await asyncio.to_thread(self._catalog.launch, app_query)
            for _ in range(15):
                await asyncio.sleep(0.1)
                matches = window_candidates(await ipc.list_windows(), app_query)
                if matches:
                    break
        if len(matches) != 1 or matches[0].is_overlay or matches[0].owner_hwnd:
            return None
        target = matches[0]
        if not target.is_foreground:
            ok, _, _ = await ipc.manage_window(WindowOperation.FOCUS, target_hwnd=target.hwnd)
            if not ok:
                return None
        current = next((w for w in await ipc.list_windows() if w.is_foreground), None)
        return target if same_window(target, current) else None

    async def _bridge_alive(self) -> bool:
        """True when the Blender bridge already answers (no setup or console typing needed)."""
        try:
            probe = await asyncio.to_thread(
                query_blender_rpc,
                {"op": "inspect_scene"},
                port=self._blender_port,
                token_path=self._token_path,
                timeout_s=1.2,
            )
        except (OSError, ValueError):
            return False
        return bool(probe.get("ok"))

    def prepare_blender_bridge(self) -> Path | None:
        """Install the Blender startup bridge ahead of time, so Blender opens ready for tasks."""
        entry = self._catalog.resolve("Blender")
        if entry is None or not entry.target.lower().endswith(".exe"):
            return None
        return install_startup_bridge(Path(entry.target))

    async def _ensure_blender_rpc_ready(self, *, ipc: Any, windows: list[WindowInfo]) -> bool:
        with contextlib.suppress(OSError):
            probe = await asyncio.to_thread(
                query_blender_rpc,
                {"op": "inspect_scene"},
                port=self._blender_port,
                token_path=self._token_path,
                timeout_s=1.2,
            )
            if bool(probe.get("ok")):
                return True

        # Install the bridge into Blender's startup folder once, so every later launch is ready.
        entry = self._catalog.resolve("Blender")
        if entry is not None and entry.target.lower().endswith(".exe"):
            await asyncio.to_thread(install_startup_bridge, Path(entry.target))
        win = next((w for w in windows if "blender" in w.process_name.lower()), None)
        if win is None:
            await asyncio.to_thread(self._catalog.launch, "Blender")
            # Blender takes several seconds to start; the startup bridge comes up ~1 s later.
            for _ in range(60):
                await asyncio.sleep(0.4)
                try:
                    probe = await asyncio.to_thread(
                        query_blender_rpc,
                        {"op": "inspect_scene"},
                        port=self._blender_port,
                        token_path=self._token_path,
                        timeout_s=1.0,
                    )
                    if bool(probe.get("ok")):
                        return True
                except OSError:
                    continue
            return False

        # Already-open Blender instance without `--python`: bootstrap cleanly via Python Console!
        focused, _, _ = await ipc.manage_window(WindowOperation.FOCUS, target_hwnd=win.hwnd)
        if not focused:
            raise RuntimeError("Cannot focus Blender for console setup")
        await asyncio.sleep(0.15)
        bridge = Path(__file__).resolve().with_name("blender_live_server.py").as_posix()
        bootstrap_cmd = f"import runpy; runpy.run_path(r'{bridge}', run_name='__main__')"
        await asyncio.to_thread(set_clipboard_text, bootstrap_cmd)
        for chord, pause in (
            (["SHIFT", "F4"], 0.25),
            (["CTRL", "V"], 0.1),
            (["ENTER"], 0.35),
            (["SHIFT", "F5"], 0.15),
        ):
            if not any(w.hwnd == win.hwnd and w.is_foreground for w in await ipc.list_windows()):
                raise RuntimeError("Blender lost focus during console setup")
            ok, error = await ipc.execute_input(KeyChordAction(keys=chord))
            if not ok:
                raise RuntimeError(error or "Blender console setup interrupted")
            await asyncio.sleep(pause)
        try:
            probe = await asyncio.to_thread(
                query_blender_rpc,
                {"op": "inspect_scene"},
                port=self._blender_port,
                token_path=self._token_path,
                timeout_s=2.0,
            )
            return bool(probe.get("ok"))
        except OSError:
            return False

    async def _execute_universal_vision_gui(
        self,
        *,
        goal: str,
        app_name: str | None,
        ipc: Any,
        virtual_screen: RectPx,
        on_progress: Any,
        confirm_callback: Any,
        is_active_fn: Any,
        verify_visually: bool,
    ) -> dict[str, Any]:
        """Look, act, check, repeat: a planner model drives real input in short rounds.

        Each round captures the screen, asks the planner (Claude first) for the next few steps
        or for `done`, runs them with the usual policy and focus checks, and loops. The bound
        window is the foreground app, or the desktop itself when no app window is in front.
        """
        windows: list[WindowInfo] = await ipc.list_windows()
        bound = next((w for w in windows if w.is_foreground), None)
        desktop_mode = bound is None
        if bound is not None and (
            bound.is_overlay or (app_name and window_candidates(windows, app_name) != [bound])
        ):
            return {"ok": False, "blocked": True, "reason": "Creative target changed before capture."}
        if bound is not None and _background(ipc):
            # A background task keeps working in this window even when the user brings
            # another one to the front.
            ipc.bind_window(bound)
        history: list[str] = []
        executed = 0
        tier = "Unavailable"
        for round_no in range(1, PLANNER_MAX_ROUNDS + 1):
            if not is_active_fn():
                return {"ok": False, "tier": tier, "executed_steps": executed, "error": "Stopped by user"}
            await on_progress(f"Looking at the screen (round {round_no})", tier)
            seen = await self._capture_for_plan(ipc, bound, virtual_screen)
            if isinstance(seen, dict):
                return seen
            frame_path, uia, uia_brief = seen
            target_label = app_name or (bound.title if bound else "Windows desktop")
            if self._race.candidates(self.fast_models + self.strong_models):
                streamed = await self._stream_gui_round(
                    prompt=_round_prompt(
                        goal=goal,
                        target=target_label,
                        uia_brief=uia_brief,
                        history=history,
                        round_no=round_no,
                        streaming=True,
                    ),
                    frame_path=frame_path,
                    ipc=ipc,
                    bound=bound,
                    desktop_mode=desktop_mode,
                    uia=uia,
                    virtual_screen=virtual_screen,
                    on_progress=on_progress,
                    confirm_callback=confirm_callback,
                    is_active_fn=is_active_fn,
                    executed_before=executed,
                )
                if streamed is not None:
                    done_now, status, summary, failure, tier = streamed
                    executed += done_now
                    if failure is not None:
                        failure.setdefault("tier", tier)
                        failure["executed_steps"] = executed
                        return failure
                    if status == "done":
                        await _show_done(ipc, summary or "Done", verify_visually)
                        return {
                            "ok": True,
                            "tier": tier,
                            "verified": True,
                            "summary": summary or "Done.",
                            "executed_steps": executed,
                            "rounds": round_no,
                        }
                    if status in ("impossible", "blocked", "need_user"):
                        return {
                            "ok": False,
                            "needs_user": True,
                            "tier": tier,
                            "reason": summary or "The planner needs your help to continue.",
                            "executed_steps": executed,
                        }
                    history.append(f"Round {round_no}: {summary or 'ran steps'} ({done_now} steps).")
                    await asyncio.sleep(0.25)
                    continue
            prompt = _round_prompt(
                goal=goal,
                target=target_label,
                uia_brief=uia_brief,
                history=history,
                round_no=round_no,
            )
            await on_progress(f"Planning next steps (round {round_no})", tier)
            raw, tier = await self._router.generate_specialist(
                prompt, image_path=frame_path, timeout_s=PLANNER_TIMEOUT_S, prefer_free_first=False
            )
            plan = extract_json_object(raw or "") if raw else None
            if not isinstance(plan, dict):
                reason = getattr(self._router, "claude_error", "") or "No planner model answered."
                return {
                    "ok": False,
                    "tier": tier,
                    "executed_steps": executed,
                    "error": f"Could not plan the next step: {reason}",
                }
            status = str(plan.get("status") or "continue").lower()
            summary = str(plan.get("summary") or "").strip()[:300]
            if status == "done":
                await _show_done(ipc, summary or "Done", verify_visually)
                return {
                    "ok": True,
                    "tier": tier,
                    "verified": True,
                    "summary": summary or "Done.",
                    "executed_steps": executed,
                    "rounds": round_no,
                }
            if status in ("impossible", "blocked", "need_user"):
                return {
                    "ok": False,
                    "needs_user": True,
                    "tier": tier,
                    "reason": summary or "The planner needs your help to continue.",
                    "executed_steps": executed,
                }
            raw_steps = plan.get("steps")
            if not isinstance(raw_steps, list) or not raw_steps:
                return {"ok": False, "tier": tier, "error": "Planner returned no steps."}
            done_now, failure = await self._run_steps(
                raw_steps[:PLANNER_MAX_STEPS],
                ipc=ipc,
                bound=bound,
                desktop_mode=desktop_mode,
                uia=uia,
                virtual_screen=virtual_screen,
                on_progress=on_progress,
                confirm_callback=confirm_callback,
                is_active_fn=is_active_fn,
                tier=tier,
                executed_before=executed,
            )
            executed += done_now
            if failure is not None:
                failure.setdefault("tier", tier)
                failure["executed_steps"] = executed
                return failure
            if "status" not in plan:
                # A one-shot plan (no round protocol): its steps are the whole job.
                await _show_done(ipc, summary or f"Ran {executed} steps.", verify_visually)
                return {
                    "ok": True,
                    "tier": tier,
                    "verified": False,
                    "summary": summary or f"Ran {executed} steps.",
                    "executed_steps": executed,
                    "rounds": round_no,
                }
            history.append(f"Round {round_no}: {summary or 'ran steps'} ({done_now} steps).")
            # Let the UI settle before looking again.
            await asyncio.sleep(0.6)
        await _show_done(ipc, f"Ran {executed} steps. Check the result.", verify_visually)
        return {
            "ok": True,
            "tier": tier,
            "verified": False,
            "summary": f"Ran {executed} steps over {PLANNER_MAX_ROUNDS} rounds without a final check.",
            "executed_steps": executed,
        }

    async def _stream_gui_round(
        self,
        *,
        prompt: str,
        frame_path: Path,
        ipc: Any,
        bound: WindowInfo | None,
        desktop_mode: bool,
        uia: Any,
        virtual_screen: RectPx,
        on_progress: Any,
        confirm_callback: Any,
        is_active_fn: Any,
        executed_before: int,
    ) -> tuple[int, str, str, dict[str, Any] | None, str] | None:
        """One look-and-act round where every step runs the moment its line arrives.

        Returns (steps run, status, summary, failure, model) or None when no model answered
        (the caller then plans the slower way).
        """
        image = await asyncio.to_thread(frame_path.read_bytes)
        parser = JsonLineParser()
        executed = 0
        status = "continue"
        summary = ""
        model = ""
        got_any = False

        async def handle(obj: dict[str, Any]) -> dict[str, Any] | None:
            nonlocal executed, status, summary
            if "op" in obj:
                done_now, failure = await self._run_steps(
                    [obj],
                    ipc=ipc,
                    bound=bound,
                    desktop_mode=desktop_mode,
                    uia=uia,
                    virtual_screen=virtual_screen,
                    on_progress=on_progress,
                    confirm_callback=confirm_callback,
                    is_active_fn=is_active_fn,
                    tier=model,
                    executed_before=executed_before + executed,
                )
                executed += done_now
                return failure
            if "status" in obj:
                status = str(obj.get("status") or "continue").lower()
                summary = str(obj.get("summary") or "").strip()[:300]
            return None

        async for model, chunk in self._race.stream(
            self.fast_models + self.strong_models, prompt, image_jpeg=image, ready=has_first_json_line
        ):
            got_any = True
            for obj in parser.feed(chunk):
                if not is_active_fn():
                    return executed, "stopped", summary, {"ok": False, "error": "Stopped by user"}, model
                failure = await handle(obj)
                if failure is not None:
                    return executed, "failed", summary, failure, model
                if executed >= PLANNER_MAX_STEPS:
                    break
        if not got_any:
            return None
        for obj in parser.finish():
            failure = await handle(obj)
            if failure is not None:
                return executed, "failed", summary, failure, model
        return executed, status, summary, None, model

    async def _capture_for_plan(
        self, ipc: Any, bound: WindowInfo | None, virtual_screen: RectPx
    ) -> tuple[Path, Any, list[dict[str, Any]]] | dict[str, Any]:
        """Grid-annotated frame plus a short accessibility list for one planning round."""
        wins: list[WindowInfo] = await ipc.list_windows()
        if not _bound_ok(ipc, bound, wins):
            return {"ok": False, "blocked": True, "reason": "Workspace changed. Refresh before acting."}
        pkt: FramePacket = await ipc.request_frame(timeout_s=3.5)
        uia = await _bound_uia(ipc, bound, timeout_s=3.0)
        if bound is not None and uia.process_id != bound.process_id:
            return {"ok": False, "blocked": True, "reason": "Workspace changed during capture."}
        grid_jpeg, _ = annotate_grid_crop(pkt.data, region=None)
        D_DRIVE_TMP.mkdir(parents=True, exist_ok=True)
        frame_path = D_DRIVE_TMP / "creative_workspace_grid.jpg"
        await asyncio.to_thread(frame_path.write_bytes, grid_jpeg)
        vw_span = max(1, virtual_screen.width - 1)
        vh_span = max(1, virtual_screen.height - 1)

        def norm(v: float, origin: int, span: int) -> float:
            return round(max(0.0, min(1000.0, (v - origin) / span * 1000.0)), 1)

        brief = [
            {
                "name": n.name[:50],
                "type": n.control_type,
                "x": norm(n.bounds.x + n.bounds.width / 2, virtual_screen.x, vw_span),
                "y": norm(n.bounds.y + n.bounds.height / 2, virtual_screen.y, vh_span),
            }
            for n in uia.nodes[:60]
            if n.name.strip()
        ]
        return frame_path, uia, brief

    async def _run_steps(
        self,
        steps: list[Any],
        *,
        ipc: Any,
        bound: WindowInfo | None,
        desktop_mode: bool,
        uia: Any,
        virtual_screen: RectPx,
        on_progress: Any,
        confirm_callback: Any,
        is_active_fn: Any,
        tier: str,
        executed_before: int,
    ) -> tuple[int, dict[str, Any] | None]:
        """Run one round of planner steps; returns (steps run, failure result or None)."""
        executed = 0
        for raw_step in steps:
            if not is_active_fn():
                return executed, {"ok": False, "error": "Stopped by user"}
            if not isinstance(raw_step, dict):
                return executed, {"ok": False, "error": "Invalid planner step."}
            op = str(raw_step.get("op", "")).lower()
            label = str(raw_step.get("label") or f"Step {executed_before + executed + 1}: {op}")
            await on_progress(label[:80], tier)
            if op == "wait_ms":
                ms = max(20, min(3000, int(raw_step.get("ms", 150))))
                await asyncio.sleep(ms / 1000.0)
                executed += 1
                continue
            if op == "annotate":
                await ipc.send_overlay(
                    SetAnnotationsCmd(
                        items=[
                            CircleTargetItem(
                                x_norm=float(raw_step.get("x_norm", 500.0)),
                                y_norm=float(raw_step.get("y_norm", 500.0)),
                                radius_px=48,
                                color_rgb=0xFF4D6D,
                                label=str(raw_step.get("label") or "Target"),
                            )
                        ],
                        ttl_ms=8000,
                    )
                )
                executed += 1
                continue
            try:
                actions = _step_to_input_actions(raw_step)
            except (KeyError, TypeError, ValueError):
                actions = []
            if not actions:
                return executed, {"ok": False, "error": f"Unsupported planner step '{op}'."}
            for act in actions:
                wins = await ipc.list_windows()
                if not _bound_ok(ipc, bound, wins) or not is_active_fn():
                    return executed, {
                        "ok": False,
                        "blocked": True,
                        "reason": "Workspace changed. Refresh before acting.",
                    }
                if executed or not isinstance(act, (ClickAction, DragAction, StrokePathAction)):
                    uia = await _bound_uia(ipc, bound, timeout_s=2.0)
                    if bound is not None and uia.process_id != bound.process_id:
                        return executed, {
                            "ok": False,
                            "blocked": True,
                            "reason": "Focus changed during the plan.",
                        }
                if isinstance(act, ScrollAction) and bound is not None:
                    act = act.model_copy(update={"target_hwnd": bound.hwnd, "process_id": bound.process_id})
                dec = await self._policy.evaluate_async(
                    act, uia_snapshot=uia, virtual_screen=virtual_screen, windows=wins
                )
                if dec.verdict == PolicyVerdict.DENY:
                    return executed, {"ok": False, "blocked": True, "reason": dec.reason}
                if dec.verdict == PolicyVerdict.REQUIRE_CONFIRMATION and (
                    confirm_callback is None
                    or not await confirm_callback(act, dec.reason, explicit=dec.explicit)
                ):
                    return executed, {"ok": False, "blocked": True, "reason": dec.reason}
                await _emit_ripple(ipc, act)
                if not is_active_fn() or not _bound_ok(ipc, bound, await ipc.list_windows()):
                    return executed, {
                        "ok": False,
                        "blocked": True,
                        "reason": "Destination changed before input.",
                    }
                ok, err = await ipc.execute_input(act)
                if not ok:
                    return executed, {"ok": False, "error": err or "Input failed"}
            executed += 1
            await asyncio.sleep(0.06)
        if desktop_mode:
            # Icon moves and drops settle asynchronously in Explorer.
            await asyncio.sleep(0.25)
        return executed, None


BLENDER_CODE_TIMEOUT_S = 120.0
PLANNER_MAX_ROUNDS = 8
PLANNER_MAX_STEPS = 10
PLANNER_TIMEOUT_S = 75.0


def _background(ipc: Any) -> bool:
    """True for a background task's IPC view (`SharedDesktopIpc`), which can act on a window
    that is not in front."""
    return getattr(type(ipc), "background_capable", False) is True


def _bound_ok(ipc: Any, bound: WindowInfo | None, windows: list[WindowInfo]) -> bool:
    """The task's window is still the one to act in: in front, or (for a background task)
    still open and not minimized, wherever it is in the stack."""
    active = next((w for w in windows if w.is_foreground), None)
    if _still_bound(bound, active):
        return True
    return (
        bound is not None
        and _background(ipc)
        and any(
            w.hwnd == bound.hwnd and w.process_id == bound.process_id and not w.is_minimized for w in windows
        )
    )


async def _bound_uia(ipc: Any, bound: WindowInfo | None, *, timeout_s: float) -> Any:
    """Accessibility snapshot of the task's own window (background) or of the front window."""
    if bound is not None and _background(ipc):
        return await ipc.request_uia_snapshot(
            foreground_only=False, target_hwnd=bound.hwnd, timeout_s=timeout_s
        )
    return await ipc.request_uia_snapshot(foreground_only=True, timeout_s=timeout_s)


def _still_bound(bound: WindowInfo | None, active: WindowInfo | None) -> bool:
    """Same foreground window, or still the bare desktop in desktop mode.

    The title and size may change while the plan runs (Blender marks unsaved work in its
    title), so only a different window or process counts as a change.
    """
    if bound is None:
        return active is None
    return same_window(bound, active)


def _round_prompt(
    *,
    goal: str,
    target: str,
    uia_brief: list[dict[str, Any]],
    history: list[str],
    round_no: int,
    streaming: bool = False,
) -> str:
    done = "\n".join(history) if history else "Nothing yet."
    if streaming:
        return (
            "You are SkyFall's desktop operator. You control the user's real Windows 11 mouse and "
            "keyboard live: each line you write runs the moment it arrives, then you see a fresh "
            "screenshot. Work like an expert user of this app: use its menus, tools and keyboard "
            "shortcuts, and act on what the screenshot shows now.\n"
            f"TARGET: {target}\nGOAL: {goal}\nROUND: {round_no} of {PLANNER_MAX_ROUNDS}\n"
            f"DONE SO FAR:\n{done}\n"
            f"ACCESSIBILITY ELEMENTS (centres, normalized 0..1000): {json.dumps(uia_brief)}\n\n"
            "The image has a cyan 0..1000 grid over the whole virtual desktop; use it for coordinates. "
            f"Write at most {PLANNER_MAX_STEPS} steps, ONE JSON object per line, no Markdown, then a "
            "last line with the status. Step forms:\n"
            '{"op": "click", "x_norm": 500, "y_norm": 500, "button": "left", "count": 1, "label": "..."}\n'
            '{"op": "drag", "start_x_norm": 400, "start_y_norm": 400, "end_x_norm": 600, "end_y_norm": 600}\n'
            '{"op": "stroke_path", "points": [[x1,y1],[x2,y2]], "duration_ms": 400}\n'
            '{"op": "type", "x_norm": 400, "y_norm": 300, "text": "...", "press_enter": false}\n'
            '{"op": "hotkey", "keys": ["CTRL", "S"]}\n'
            '{"op": "scroll", "x_norm": 500, "y_norm": 500, "delta_y": -240}\n'
            '{"op": "wait_ms", "ms": 300}\n'
            'Last line: {"status": "continue" | "done" | "need_user", "summary": "one sentence"}. '
            'Use "done" with no steps only when the screenshot shows the goal is complete. Never send, '
            "delete, buy or post unless the goal says so."
        )
    return (
        "You are SkyFall's desktop planner. You control the user's real Windows 11 mouse and "
        "keyboard in short rounds: look at the screenshot, plan the next few steps, they run, "
        "then you see a fresh screenshot.\n"
        f"TARGET: {target}\nGOAL: {goal}\nROUND: {round_no} of {PLANNER_MAX_ROUNDS}\n"
        f"DONE SO FAR:\n{done}\n"
        f"ACCESSIBILITY ELEMENTS (centres, normalized 0..1000): {json.dumps(uia_brief)}\n\n"
        "The attached image has a cyan 0..1000 grid over the whole virtual desktop; use it for "
        "coordinates. Plan at most "
        f"{PLANNER_MAX_STEPS} steps per round. Desktop icons open with a double click "
        '(count 2). Moving a desktop icon is a "drag" from its centre to the new place. '
        "Prefer keyboard shortcuts when the app has them. Never send, delete, buy or post "
        "unless the goal says so.\n"
        "Return STRICT JSON ONLY:\n"
        '{"status": "continue" | "done" | "need_user", "summary": "what you see / did, one '
        'sentence", "steps": [\n'
        '  {"op": "click", "x_norm": 500, "y_norm": 500, "button": "left", "count": 1, '
        '"label": "short label"},\n'
        '  {"op": "drag", "start_x_norm": 400, "start_y_norm": 400, "end_x_norm": 600, '
        '"end_y_norm": 600},\n'
        '  {"op": "stroke_path", "points": [[x1,y1],[x2,y2]], "duration_ms": 400},\n'
        '  {"op": "type", "x_norm": 400, "y_norm": 300, "text": "...", "press_enter": false},\n'
        '  {"op": "hotkey", "keys": ["CTRL", "S"]},\n'
        '  {"op": "scroll", "x_norm": 500, "y_norm": 500, "delta_y": -240},\n'
        '  {"op": "wait_ms", "ms": 300}\n'
        "]}\n"
        'Use "done" (with no steps) only when the screenshot shows the goal is complete, and '
        '"need_user" when you cannot continue safely.'
    )


async def _show_done(ipc: Any, text: str, visible: bool) -> None:
    if not visible:
        return
    with contextlib.suppress(Exception):
        await ipc.send_overlay(
            SetAnnotationsCmd(
                items=[FloatingLabelItem(x_norm=500.0, y_norm=160.0, text=text[:120], color_rgb=0x22C55E)],
                ttl_ms=5000,
            )
        )


def _step_to_input_actions(step: dict[str, Any]) -> list[InputAction]:
    op = str(step.get("op", "")).lower()
    if op == "click":
        btn_s = str(step.get("button", "left")).lower()
        btn = MouseButton(btn_s) if btn_s in ("left", "right", "middle") else MouseButton.LEFT
        mods = [str(m) for m in step.get("modifiers", [])] if isinstance(step.get("modifiers"), list) else []
        return [
            ClickAction(
                button=btn,
                count=max(1, min(3, int(step.get("count", 1)))),
                x_norm=float(step["x_norm"]),
                y_norm=float(step["y_norm"]),
                modifiers=mods,
            )
        ]
    if op == "move":
        return [MoveNormalizedAction(x_norm=float(step["x_norm"]), y_norm=float(step["y_norm"]))]
    if op == "drag":
        btn_s = str(step.get("button", "left")).lower()
        btn = MouseButton(btn_s) if btn_s in ("left", "right", "middle") else MouseButton.LEFT
        mods = [str(m) for m in step.get("modifiers", [])] if isinstance(step.get("modifiers"), list) else []
        return [
            DragAction(
                start_x_norm=float(step["start_x_norm"]),
                start_y_norm=float(step["start_y_norm"]),
                end_x_norm=float(step["end_x_norm"]),
                end_y_norm=float(step["end_y_norm"]),
                duration_ms=max(40, int(step.get("duration_ms", 250))),
                button=btn,
                modifiers=mods,
            )
        ]
    if op == "stroke_path":
        raw_pts = step.get("points", [])
        pts = [(float(p[0]), float(p[1])) for p in raw_pts if isinstance(p, (list, tuple)) and len(p) >= 2]
        if len(pts) < 2:
            return []
        btn_s = str(step.get("button", "left")).lower()
        btn = MouseButton(btn_s) if btn_s in ("left", "right", "middle") else MouseButton.LEFT
        mods = [str(m) for m in step.get("modifiers", [])] if isinstance(step.get("modifiers"), list) else []
        return [
            StrokePathAction(
                points=pts,
                duration_ms=max(80, int(step.get("duration_ms", 360))),
                button=btn,
                modifiers=mods,
            )
        ]
    if op == "type":
        actions: list[InputAction] = []
        if step.get("x_norm") is not None and step.get("y_norm") is not None:
            actions.append(
                ClickAction(
                    button=MouseButton.LEFT,
                    count=1,
                    x_norm=float(step["x_norm"]),
                    y_norm=float(step["y_norm"]),
                )
            )
        if step.get("clear_first"):
            actions.append(KeyChordAction(keys=["CTRL", "A"]))
            actions.append(KeyChordAction(keys=["BACKSPACE"]))
        actions.append(TypeTextAction(text=str(step.get("text", ""))))
        if step.get("press_enter"):
            actions.append(KeyChordAction(keys=["ENTER"]))
        return actions
    if op == "hotkey":
        raw_keys = step.get("keys", [])
        return [KeyChordAction(keys=[str(k) for k in raw_keys])] if raw_keys else []
    if op == "scroll":
        return [
            ScrollAction(
                delta_x=int(step.get("delta_x", 0)),
                delta_y=int(step.get("delta_y", -120)),
                x_norm=float(step.get("x_norm", 500.0)),
                y_norm=float(step.get("y_norm", 500.0)),
            )
        ]
    return []


async def _emit_ripple(ipc: Any, act: InputAction) -> None:
    if isinstance(act, (ClickAction, ScrollAction)):
        await ipc.send_overlay(
            SetCursorRippleCmd(x_norm=act.x_norm, y_norm=act.y_norm, color_rgb=0x38BDF8, ttl_ms=600)
        )
    elif isinstance(act, StrokePathAction) and act.points:
        await ipc.send_overlay(
            SetCursorRippleCmd(
                x_norm=act.points[0][0], y_norm=act.points[0][1], color_rgb=0xF59E0B, ttl_ms=600
            )
        )
