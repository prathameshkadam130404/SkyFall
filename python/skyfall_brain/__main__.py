"""CLI entrypoint (`python -m skyfall_brain`) for self-check and live SkyFall execution."""

from __future__ import annotations

import _thread
import argparse
import asyncio
import contextlib
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path

from google import genai

from skyfall_brain import paths
from skyfall_brain.audio.duplex import AudioConfig, DuplexAudioEngine, list_audio_devices
from skyfall_brain.audio.smart_turn import turn_silence_ms
from skyfall_brain.audio.vad import FRAME_BYTES, VoiceActivityDetector
from skyfall_brain.config import SkyFallConfig, load_config
from skyfall_brain.ipc_client import SkyFallIpcClient
from skyfall_brain.orchestrator import LiveFactory, SkyFallOrchestrator
from skyfall_brain.os_control.app_launcher import AppCatalog
from skyfall_brain.os_control.user_languages import windows_user_languages
from skyfall_brain.proto import AgentRunState, RectPx, TypeTextAction, UpdateHudStatusCmd
from skyfall_brain.providers.cli_planners import SubscriptionPlannerBridge
from skyfall_brain.providers.freefall_guide import FreefallGuide
from skyfall_brain.providers.gemini_live import (
    DESKTOP_TOOL_NAMES,
    GeminiLiveSession,
    LiveResumptionState,
    ResolvedModels,
    create_fast_grounder_client,
    create_genai_client,
    create_tier2_safety_verifier,
    load_gemini_api_key,
    resolve_models,
    script_apps_summary,
)
from skyfall_brain.providers.local_grounder import LocalClickModel, find_model_files
from skyfall_brain.providers.model_router import CognitiveRouter
from skyfall_brain.providers.visual_grounder import VisualGrounder
from skyfall_brain.safety.policy_guard import PolicyGuard, PolicyVerdict


def select_daemon(target: Path = paths.ROOT / "target") -> Path:
    """The packaged daemon next to the app, else the latest native build (optimized when
    timestamps tie)."""
    packaged = target.parent / "skyfall-daemon.exe"
    if packaged.is_file():
        return packaged
    release = target / "release" / "skyfall-daemon.exe"
    debug = target / "debug" / "skyfall-daemon.exe"
    if debug.is_file() and (not release.is_file() or debug.stat().st_mtime_ns > release.stat().st_mtime_ns):
        return debug
    return release


DAEMON_EXE = select_daemon()


def build_live_session(
    cfg: SkyFallConfig,
    client: genai.Client,
    resolved: ResolvedModels,
    *,
    resumption: LiveResumptionState | None = None,
    text_replies: bool,
) -> GeminiLiveSession:
    """Create a Live session from config: modality, media resolution and compression window."""
    return GeminiLiveSession(
        client,
        model_id=resolved.live_model,
        fallback_models=resolved.available_bidi_models,
        media_resolution=cfg.models.live_media_resolution,
        text_replies=text_replies,
        context_trigger_tokens=cfg.models.live_context_trigger_tokens,
        context_target_tokens=cfg.models.live_context_target_tokens,
        resumption=resumption,
        async_tools=cfg.models.live_async_tools,
        endpoint_ms=turn_silence_ms(cfg.voice),
        executor=cfg.voice.screen_actions == "executor",
        speech_languages=cfg.voice.speech_languages or windows_user_languages(),
        script_apps="; ".join(
            [f"{s.label} ({s.language})" for s in cfg.creative.surfaces] + [script_apps_summary()]
        ),
    )


async def _run_phase3_self_check() -> int:
    cfg = load_config()
    client = create_genai_client()
    resolved = await resolve_models(
        client,
        preferred_live=cfg.models.live_stream_model,
        preferred_gate=cfg.models.fast_gate_model,
        fallback_gate=cfg.models.fast_gate_fallback,
        probe=True,
    )

    # Verify the real Live WebSocket handshake with the 9-tool set, compression and resumption.
    async with build_live_session(cfg, client, resolved, text_replies=False):
        ws_ok = True

    devices = list_audio_devices()
    vad = VoiceActivityDetector()
    vad_silent = vad.process_pcm16(b"\x00" * FRAME_BYTES)
    assert not vad_silent.is_speech

    guard = PolicyGuard(cfg.safety)
    risky = guard.evaluate_tier1(
        TypeTextAction(text="Remove-Item -Recurse C:\\temp"),
        uia_snapshot=None,
        virtual_screen=RectPx(x=0, y=0, width=1920, height=1080),
    )
    assert risky.verdict == PolicyVerdict.REQUIRE_CONFIRMATION

    catalog = AppCatalog()
    apps = await asyncio.to_thread(catalog.load_or_refresh, force_refresh=True)
    blender_match = catalog.resolve("blender")
    zen_match = catalog.resolve("zen")
    planner_bridge = SubscriptionPlannerBridge(
        client=client, gemini_planner_model=cfg.models.deep_planner_model
    )

    daemon_info = "daemon=skipped"
    if DAEMON_EXE.exists():
        tmp_dir = paths.TMP
        tmp_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=str(tmp_dir)) as td:
            td_path = Path(td)
            tok = td_path / "tok"
            rdy = td_path / "rdy"
            proc = subprocess.Popen(
                [str(DAEMON_EXE), "--port", "0", "--token-path", str(tok), "--ready-file", str(rdy)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            ipc = SkyFallIpcClient(cfg)
            try:
                deadline = time.monotonic() + 8.0
                while not rdy.exists() or not tok.exists():
                    if time.monotonic() > deadline:
                        raise TimeoutError("Timed out waiting for skyfall-daemon")
                    await asyncio.sleep(0.05)
                port = int(rdy.read_text(encoding="utf-8").strip())
                ack = await ipc.connect(host="127.0.0.1", port=port, token_path=tok)
                frame = await ipc.request_frame()
                windows = await ipc.list_windows()
                uia = await ipc.request_uia_snapshot(foreground_only=False)
                await ipc.send_overlay(
                    UpdateHudStatusCmd(state=AgentRunState.IDLE, headline="Whole-OS Check OK", latency_ms=1)
                )
                daemon_info = (
                    f"daemon=ok(profile={DAEMON_EXE.parent.name},screen={ack.virtual_screen.width}x{ack.virtual_screen.height},"
                    f"frame={len(frame.data)}B,windows={len(windows)},uia_nodes={len(uia.nodes)})"
                )
            finally:
                await ipc.close()
                with contextlib.suppress(Exception):
                    proc.terminate()
                    proc.wait(timeout=3)

    print(
        f"PHASE3_SELFCHECK_OK live_model={resolved.live_model} "
        f"gate_model={resolved.fast_gate_model} ws_handshake={ws_ok} "
        f"live_tools={len(DESKTOP_TOOL_NAMES)} "
        f"vad_backend={vad.backend_name} audio_ok={devices.get('ok')} "
        f"apps_indexed={len(apps)} blender={blender_match.target if blender_match else None} "
        f"zen={zen_match.target if zen_match else None} "
        f"planners={planner_bridge.available_planners} {daemon_info}"
    )
    return 0


async def _run_live_agent(
    *, spawn_daemon: bool, start_armed: bool, local: bool = False, freefall_guide: bool = False
) -> int:
    cfg = load_config()
    # The daemon (status dot, Ctrl+Space, Esc x2) starts first: model setup below waits on the
    # network and can take a while, and the dot should show and the hotkeys work meanwhile.
    proc: subprocess.Popen[bytes] | None = None
    spawn_port: int | None = None
    spawn_tok_path: Path | None = None
    ready_tmp_dir: tempfile.TemporaryDirectory[str] | None = None
    if spawn_daemon:
        if not DAEMON_EXE.exists():
            raise FileNotFoundError(f"Build skyfall-daemon first: missing {DAEMON_EXE}")
        print(f"Starting native daemon ({DAEMON_EXE.parent.name})")
        tmp_dir = paths.TMP
        tmp_dir.mkdir(parents=True, exist_ok=True)
        ready_tmp_dir = tempfile.TemporaryDirectory(dir=str(tmp_dir))
        rdy = Path(ready_tmp_dir.name) / "daemon.ready"
        tok_path = Path(cfg.ipc.token_path)
        proc = subprocess.Popen(
            [
                str(DAEMON_EXE),
                "--port",
                str(cfg.ipc.port),
                "--token-path",
                str(tok_path),
                "--ready-file",
                str(rdy),
            ]
        )
        deadline = time.monotonic() + 8.0
        while not rdy.exists() or not tok_path.exists():
            if proc.poll() is not None:
                ready_tmp_dir.cleanup()
                raise RuntimeError(f"skyfall-daemon exited early with code {proc.returncode}")
            if time.monotonic() > deadline:
                proc.terminate()
                ready_tmp_dir.cleanup()
                raise TimeoutError("Timed out waiting for spawned skyfall-daemon readiness file")
            await asyncio.sleep(0.05)
        spawn_port = int(rdy.read_text(encoding="utf-8").strip())
        spawn_tok_path = tok_path

    ipc = SkyFallIpcClient(cfg)
    try:
        await ipc.connect(port=spawn_port, token_path=spawn_tok_path)
        with contextlib.suppress(Exception):
            await ipc.send_overlay(
                UpdateHudStatusCmd(state=AgentRunState.IDLE, headline="Starting…", latency_ms=0)
            )
        catalog = AppCatalog()
        factory: LiveFactory | None = None
        grounder = None
        on_device: LocalClickModel | None = None
        guide = None
        if local or freefall_guide:
            cfg.voice.typed_only = True
            cfg.voice.voice_replies = False
            policy = PolicyGuard(cfg.safety)
            router = CognitiveRouter()
            if freefall_guide:
                guide = FreefallGuide(cfg.models.fast_gate_model, load_gemini_api_key())
                print(
                    f"Freefall Guide | Each typed request sends a desktop snapshot to {guide.model}. "
                    "No microphone or actions."
                )
            else:
                print("SkyFall Local | Typed only | No model, mic or screen uplink | Esc twice to kill")
        else:
            client = create_genai_client()
            resolved = await resolve_models(
                client,
                preferred_live=cfg.models.live_stream_model,
                preferred_gate=cfg.models.fast_gate_model,
                fallback_gate=cfg.models.fast_gate_fallback,
                probe=True,
            )
            # Installed-app scan in the background: on a PC with slow or network drives it can
            # take a while, and nothing needs it before the first "open ..." request.
            catalog_scan = asyncio.create_task(asyncio.to_thread(catalog.load_or_refresh))
            catalog_scan.add_done_callback(lambda t: t.cancelled() or t.exception())
            router = CognitiveRouter(client=client)
            fast_grounder_client = create_fast_grounder_client()
            grounder = VisualGrounder(
                client=fast_grounder_client, gemini_model=resolved.fast_gate_model, router=router
            )
            on_device = start_on_device_grounder(cfg, grounder)
            policy = PolicyGuard(
                cfg.safety,
                tier2_verifier=create_tier2_safety_verifier(
                    fast_grounder_client, model_id=resolved.fast_gate_model
                ),
            )
            resumption = LiveResumptionState()

            def _live_factory() -> GeminiLiveSession:
                return build_live_session(
                    cfg, client, resolved, resumption=resumption, text_replies=not cfg.voice.voice_replies
                )

            factory = _live_factory
            print(
                f"SkyFall ready | model={resolved.live_model} gate={resolved.fast_gate_model} "
                f"planners={router.available_backends} | Press Ctrl+Space to arm/disarm, Esc x2 to kill"
            )

        audio = DuplexAudioEngine(
            config=AudioConfig(
                enable_hardware=factory is not None,
                live_stream=True,
                local_previews=cfg.voice.local_previews and not cfg.voice.typed_only,
                input_enabled=not cfg.voice.typed_only,
                echo_gate=cfg.voice.echo_gate,
                echo_tail_ms=cfg.voice.echo_tail_ms,
                playback_enabled=cfg.voice.voice_replies,
            )
        )
        orchestrator = SkyFallOrchestrator(
            config=cfg,
            ipc=ipc,
            audio=audio,
            policy=policy,
            live_factory=factory,
            guide=guide,
            app_catalog=catalog,
            visual_grounder=grounder,
            tier_router=router,
            start_armed=start_armed,
            echo_console=True,
        )
        loop = asyncio.get_running_loop()

        def toggle() -> None:
            loop.call_soon_threadsafe(orchestrator.toggle_listening_from_app)

        _APP_TOGGLE.append(toggle)
        if factory is not None:
            # The optional Freefall guide is checked off the startup path: its git checks can
            # stall for a long time on Windows, and Live mode works without it.
            _check_freefall_guide_later(loop, orchestrator, resolved.fast_gate_model, load_gemini_api_key())
        try:
            final_state = await orchestrator.run()
        finally:
            _APP_TOGGLE.clear()
            if on_device is not None:
                await on_device.close()
        print(f"SkyFall stopped cleanly (state={final_state.value})")
    finally:
        await ipc.close()
        if proc is not None:
            with contextlib.suppress(Exception):
                proc.terminate()
                proc.wait(timeout=3)
        if ready_tmp_dir is not None:
            with contextlib.suppress(Exception):
                ready_tmp_dir.cleanup()
    return 0


def start_on_device_grounder(cfg: SkyFallConfig, grounder: VisualGrounder) -> LocalClickModel | None:
    """Start the on-device click model in the background when it is installed and enabled.

    It joins the click lane only after a timed warm-up shows it is fast on this PC; until then,
    and on PCs without it, clicks use the cloud lane as before."""
    if not cfg.grounding.on_device:
        return None
    files = find_model_files()
    if files is None:
        return None
    model = LocalClickModel(files, max_warm_ms=cfg.grounding.on_device_max_ms)

    async def warm_up() -> None:
        if await model.start():
            grounder.attach_on_device(model, wait_s=cfg.grounding.on_device_wait_ms / 1000)
            print(f"On-device click model ready: {model.name} ({model.warm_ms or 0:.0f} ms per lookup)")
        else:
            print(f"On-device click model off: {model.disabled_reason}")

    _BACKGROUND.add(task := asyncio.get_running_loop().create_task(warm_up()))
    task.add_done_callback(_BACKGROUND.discard)
    return model


_BACKGROUND: set[asyncio.Task[None]] = set()


def _check_freefall_guide_later(
    loop: asyncio.AbstractEventLoop, orchestrator: SkyFallOrchestrator, model: str, key: str
) -> None:
    """Check the optional Freefall guide on a background thread; attach it only if it is ready."""

    def work() -> None:
        try:
            guide = FreefallGuide(model, key)
        except (RuntimeError, ValueError, OSError, subprocess.SubprocessError):
            return
        with contextlib.suppress(RuntimeError):  # the loop already closed: SkyFall has stopped
            loop.call_soon_threadsafe(orchestrator.attach_guide, guide)
            print("Freefall guide ready for typed 'guide me' questions.")

    threading.Thread(target=work, name="skyfall-freefall-check", daemon=True).start()


# Set while the agent runs; the supervisor thread calls it for the app's Listen/Pause button.
_APP_TOGGLE: list[Callable[[], None]] = []


def _watch_supervisor_stdin() -> None:
    """Commands from the SkyFall app on stdin: `toggle` listening, or `stop` (like Ctrl+C).

    A closed stdin (the app went away) also stops SkyFall.
    """

    def watch() -> None:
        for line in sys.stdin:
            cmd = line.strip().casefold()
            if cmd == "stop":
                break
            if cmd == "toggle":
                for toggle in list(_APP_TOGGLE):
                    toggle()
        _thread.interrupt_main()

    threading.Thread(target=watch, name="skyfall-supervisor", daemon=True).start()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="SkyFall Cognitive Sidecar")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument(
        "--freefall-guide",
        action="store_true",
        help="Send a desktop frame per typed question to Gemini via Freefall Guide. No desktop actions.",
    )
    modes.add_argument(
        "--local",
        action="store_true",
        help="Run typed Freefall commands locally without microphone, model or streaming.",
    )
    modes.add_argument(
        "--self-check",
        action="store_true",
        help="Validate GEMINI_API_KEY, 9-tool Live WS handshake, AppCatalog, VAD, & IPC safely",
    )
    modes.add_argument(
        "--check",
        choices=("gemini", "claude", "mic"),
        help="Run one setup check for the SkyFall app and print a JSON line",
    )
    parser.add_argument(
        "--save", action="store_true", help="With --check gemini: save the piped key if it works"
    )
    parser.add_argument(
        "--supervised",
        action="store_true",
        help="Started by the SkyFall app: stop cleanly when stdin says 'stop' or closes",
    )
    parser.add_argument("--spawn-daemon", action="store_true", help="Launch skyfall-daemon automatically")
    parser.add_argument("--start-armed", action="store_true", help="Begin streaming immediately")
    args = parser.parse_args(argv)

    if args.check:
        from skyfall_brain.setup_checks import main_check

        return main_check(args.check, save=bool(args.save))
    if args.supervised:
        _watch_supervisor_stdin()
    if args.self_check:
        try:
            return asyncio.run(_run_phase3_self_check())
        except (KeyboardInterrupt, asyncio.CancelledError):
            print("SkyFall self-check cancelled by user.", flush=True)
            return 0
    try:
        return asyncio.run(
            _run_live_agent(
                spawn_daemon=bool(args.spawn_daemon),
                start_armed=bool(args.start_armed),
                local=args.local,
                freefall_guide=args.freefall_guide,
            )
        )
    except (KeyboardInterrupt, asyncio.CancelledError):
        print("SkyFall stopped by user (Ctrl+C).", flush=True)
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
