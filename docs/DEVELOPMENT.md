# SkyFall

Real-time, low-latency Windows 11 desktop control & screen-understanding engine inspired by OpenAI Skydive, built strictly on `D:\SKYFALL` with local-first grounding. Cloud usage depends on your provider account and quotas.

[Offline demo viewer](docs/SKYDIVE_REPLAY.html) · [Skydive speech and screen study](docs/SKYDIVE_INTERACTION_STUDY.md) · [Architecture and build order](docs/SKYDIVE_ARCHITECTURE_RESEARCH.md) · [Model routing and cost](docs/SKYFALL_MODEL_BUDGET.md) · [Phase 7 verification](docs/PHASE7_COMPLETION.md)

## Voice and drawing

See [the Windows interaction report](docs/WINDOWS_REALTIME.md) for measured timings, command examples and known limits. Press the text in the top-center capsule to type, drag the blue orb to move it, or use the black stop control. Try **Draw a blue star**, **Underline Search**, **Circle the search box**, **What is written on the screen?** or **Resize this window to the right half of the screen**.

On a new checkout, run **.\scripts\install_speech.ps1** once after installing dependencies to add the optional English model. Visual previews use local recognition alongside the Live audio stream. The model stays under D:\SKYFALL\.toolchain. If it is unavailable, Live transcription can still trigger previews.

## One Windows session

From PowerShell in D:\SKYFALL run `.\scripts\start_skyfall.ps1`. The launcher loads the D-drive environment. The default connects to Gemini Live. A Gemini key, internet access and the installed Freefall runtime are needed for all three paths. If Freefall is absent, the assistant can still use Live and local commands.

| Request | What SkyFall does |
| --- | --- |
| Type a recognized command such as **circle the search box** | Uses the local controller first. Online mode can also use visual grounding or policy checks. |
| Type **Where is Search?** | Freefall Guide plans marks and an answer. Each question shares a snapshot of the **whole virtual desktop** up to 1280 px wide with Gemini, potentially including previous context for that window. |
| Type another task or press **Ctrl+Space** | While disarmed, a typed Live request sends a current frame and the request. The hotkey starts continuous voice and changed-screen sharing. Press again to disarm when no approval is pending. |

Hide sensitive material on every display before using online mode. The assistant can act on the desktop. Use **-Local** for typed commands without cloud or microphone, **-Guide** for a display-only planner, or **-Live** as an alias for the default. Opening a website still contacts that website.

Run `.\scripts\check_skyfall.ps1` for fast local verification. It runs mocked session regressions, then briefly shows two native pointer targets. It skips the preview if the daemon is running. **-NoPreview** runs only the replay. No key, desktop input or data upload is involved. This quick check does not measure recognition or network delay.

[Freefall integration, examples, benchmark and limitations](docs/FREEFALL_WINDOWS.md)

Guide and Live require Gemini access. Stop cancels current work. Live stays armed until disarmed with Ctrl+Space. Escape twice within one second kills the session.

SkyFall requires **IPC version 6** for ink, the independent pointer and scoped wheel delivery. Rebuild the daemon when moving from an older checkout. The launcher selects the newest build and prefers release on a tie. See [voice timings and screenshots](docs/VOICE_CHECK.md).

## Architecture

SkyFall splits real-time OS systems work from cognitive streaming:

- **Native Rust Core (`crates/`)**:
  - `skyfall-proto`: Bidirectional `MessagePack` IPC protocol (`4-byte BE length + named MsgPack`) with multi-monitor virtual desktop coordinate normalization (`SM_XVIRTUALSCREEN..SM_CYVIRTUALSCREEN`).
  - `skyfall-capture`: Optimus-safe `DXGI` Desktop Duplication with automatic `GDI BitBlt` fallback + `2s` DXGI self-healing, `16x16` perceptual luma dirty-block gating, optional synthetic cursor compositing (restored before OCR), `RequestFrameEx` in-Rust downscale (single JPEG encode, aspect preserved; `960px` cursor-on frames for Live, native cursor-free frames for grounding), and **in-process Rust WinRT `OcrEngine` hardware OCR** (`RequestOcrSnapshot` / `OcrSnapshot` with `350ms` raw BGRA reuse & automatic stride scaling).
  - `skyfall-input`: `Per-Monitor V2` DPI-aware Fitts's-Law cubic-Bezier human mouse actuator (`glide_cursor_to` with a global action-speed multiplier set via `SetActionSpeed`, `Hover` with settle/dwell, `MouseButtonState` hold/release, `StrokePath` continuous drawing strokes, modifier-clicks/drags, paced newline-aware typing, hotkeys) and dedicated `WH_MOUSE_LL` / `WH_KEYBOARD_LL` physical takeover hooks (`LLMHF_INJECTED` filtered; physical mouse move pauses, `Escape` x 2 kills, `Ctrl+Space` toggles).
  - `skyfall-uia`: `EnumWindows` multi-window + visible popup/overlay/flyout enumerator (`is_topmost`, `is_overlay`, `owner_hwnd`), `ShowDesktop`/`DismissOverlay` + `AttachThreadInput` + work-area `MonitorFromWindow` focus/snap switcher, and COM-guarded `IUIAutomation` inspector using one `CacheRequest` + `FindAllBuildCache` per root (foreground-first node budget, full control-type names), plus a single-element `ElementFromPointBuildCache` hit-test (`RequestElementAtPoint`) used by the policy gate.
  - `skyfall-overlay`: Two windows on one GUI thread, both hidden from capture with `WDA_EXCLUDEFROMCAPTURE`: a click-through per-pixel-alpha (`UpdateLayeredWindow`) annotation layer (circles, arrows, boxes, notes, click/hover ripples; hidden when empty) and the interactive, draggable **SkyTag panel** (compact status and stop control, expanded editor, single response and confirmation view). Panel events (`PanelTextSubmitted`, `PanelStop`, `PanelClearMarks`) are relayed to the sidecar like hook interrupts; `SetPanelStyle` controls font scale, colours, opacity, anchor and lines per bubble.
  - `skyfall-daemon`: Authenticated `127.0.0.1:9477` local IPC server and `--self-test` hardware diagnostic runner.
- **Cognitive Sidecar (`python/skyfall_brain/`)**:
  - `config.py`, `proto.py`, `ipc_client.py`: Strictly typed Python 3.13 (`uv` + `pydantic` + `asyncio`) client matching `skyfall-proto` 1:1.
  - `providers/model_router.py`: Cost-aware `CognitiveRouter` keeping simple UI navigation, clicking, typing, and circling on Free Tier (`Tier 0/1`) while routing creative/3D/complex workflows to **Claude Pro OAuth (`claude.exe` `--no-session-persistence`)** / `gemini-4-carbon`, plus `503`/`429` cascade fallback.
  - `os_control/app_launcher.py`, `blender_live_server.py`, `creative_engine.py`: Universal `AppCatalog` discovery (`D:\`-first, auto-attaching Blender `127.0.0.1:9488` main-thread `bpy` RPC), and `CreativeTaskEngine` supporting live Blender 3D construction + viewport mouse orbit, scriptable creative/Office COM apps, and a universal vision-guided canvas sequencer (`click`, `drag`, `stroke_path`, `type`, `hotkey`, `scroll`, `annotate`) across all desktop apps.
  - `os_control/fast_locator.py`: Local grounding engine (`FastVisualLocator`) fusing pre-warmed UIA + in-process Rust WinRT OCR with large-container rejection, interactive-control preference and a length penalty. It only accepts a match with score >= 82 and a 15-point margin; otherwise `candidates()` returns up to 40 `GroundingCandidate`s for Set-of-Mark. A model coordinate hint never counts as "found".
  - `providers/visual_grounder.py`: Zero-thinking (`thinking_budget=0`, temperature 0) hedged visual grounder (`Local VLM -> gemini-4-hydrogen hedged against gemini-3.8-flash / gemini-2.5-flash / lite -> Claude Pro Read ROI`) with `locate_with_som` (numbered badges on a clean `<=1280px` frame, answer = exact candidate centre) and `locate` (native `{"point": [y, x]}` pointing on the clean frame, then one zoomed ROI refine pass). No grid overlay.
  - `providers/cli_planners.py`: `SubscriptionPlannerBridge` delegating complex multi-step planning to authenticated local `claude` (Claude Pro OAuth), `codex`, or `gemini-4-carbon`.
  - `audio/`: Continuous unclipped `16 kHz` uplink + NumPy/Silero VAD, `24 kHz` speaker out, and an **echo gate** (`mic_uplink_open()`): no mic audio is uploaded while replies play or for `echo_tail_ms` + device latency afterwards. Local VAD never flushes playback; barge-in comes only from the hotkey, the panel Stop button, or the server `interrupted` event.
  - `safety/`: Target-window-aware `PolicyGuard` (`evaluate_async` checks the window under `(x_norm, y_norm)` + `evaluate_shell_command`, escalating only when the actual target is high-risk, with `>= 4,096`-token Tier-2 prefix caching).
  - `providers/gemini_live.py`: Lock-serialized `google-genai` Multimodal Live WebSocket adapter (`gemini-4-live` with Live model cascade) exposing **9 target-description tools** (`click`, `type_text`, `press_keys`, `scroll`, `drag`, `point_at`, `manage_app`, `set_panel_style`, `run_complex_task`; input coordinates are restricted to canvas strokes and visual ink is display-only), sliding-window context compression, session resumption across `GoAway`/reconnects, unmatched typed panel input via `send_user_text`, and optional async tool scheduling (`[models] live_async_tools`).
  - `orchestrator.py`, `action_guard.py` & `__main__.py`: No background text turns (window changes never prompt the model). Live video at `capture.live_fps` (default 1 FPS) only when the screen changed; shared frame budget and local destination readback before tool responses (`screen_changed`, `foreground_window`); `ActionLoopGuard` dedupes repeated actions within one user request; target resolution fast locator -> Set-of-Mark -> pointing+refine -> structured not-found; text-first replies (`[voice] voice_replies = false`); send/delete-like actions use a cancellable 4 s countdown (`[safety] confirm_mode`), while flagged shell commands and scripts always need explicit `Ctrl+Space`; automatic reconnect on `1011`/`GoAway`.

## Strict `D:\` Drive Isolation

Every Cargo, `uv`, pip, Ruff, MyPy, HuggingFace, and temp directory is redirected onto `D:\SKYFALL\.toolchain\` via `scripts/env_d_drive.ps1` and `.cargo/config.toml` so `C:\` is never filled:

```powershell
. D:\SKYFALL\scripts\env_d_drive.ps1
```

## Live Progress & Telemetry (SkyFall Mission Control)

- **Web Dashboard:** `http://127.0.0.1:7878` (`python D:\SKYFALL\ops\server.py`)
- **CLI Status:** `python D:\SKYFALL\ops\tracker.py status`
- **Live CLI Watch:** `python D:\SKYFALL\ops\tracker.py watch`

## Gemini 4 Token Optimization Matrix

| Tier | Model | Role | Optimization | Cost |
| :--- | :--- | :--- | :--- | :--- |
| **Tier 0** | Win32 `IUIAutomation` (Desktop/Taskbar/Apps) + WinRT `OcrEngine` + optional Local VLM | Hot-path UI grounding | `0` cloud tokens when a UIA/OCR match is unambiguous (score >= 82, margin >= 15) | `$0` (Local) |
| **Tier 1** | `gemini-4-live` (`WSS`) | Real-time voice/text + screen stream | <= 1 FPS `960px` frames sent only on change + context-window compression + echo-gated VAD audio | Provider account pricing |
| **Tier 2** | `gemini-4-hydrogen` (`gemini-3.8-flash` fallback) | Safety gate & UIA filter | Compact UIA JSON over images + `>=4,096` static prefix implicit caching when available | Provider account pricing |
| **Tier 3** | `gemini-4-carbon` / ChatGPT Plus (`codex`) / Claude Pro (`claude`) | Deep planning & recovery | Invoked asynchronously only on complex decomposition or recovery | Provider or subscription limits |

## Verification Commands

```powershell
. D:\SKYFALL\scripts\env_d_drive.ps1
Set-Location D:\SKYFALL
cargo fmt --all -- --check
cargo clippy --workspace --all-targets -- -D warnings
cargo test --workspace
cargo build --release -p skyfall-daemon
cargo run --release -p skyfall-daemon -- --self-test
uv run python ops/benchmark_local.py --profile release
uv run ruff check python tests ops
uv run mypy --strict python tests ops
uv run pytest -v
uv run python -m skyfall_brain --self-check
```

## The SkyFall app (no terminal needed)

`target\release\SkyFall.exe` is the setup and settings window. Opening it starts SkyFall
(idle until Ctrl+Space). Closing the window keeps SkyFall running in the notification area;
right-click the tray dot and choose **Quit SkyFall** to stop everything.

- **Home**: start, stop, listen or pause, and recent activity (problems keep an amber dot).
- **Setup**: microphone check, Gemini key (saved only to `D:\SKYFALL\.env`), Claude check.
- **Settings**: microphone, spoken replies, confirmation (countdown or ask me), watch only,
  start with Windows, listen on start, visibility to screen recorders. Settings are written
  to `config\skyfall.user.toml` (only changed values) and apply on the next start.

Options: `--background` (start hidden, used by "Start with Windows"), `--no-start` (window
only), `--page setup|settings|about`.

## Running SkyFall Live

Ensure `GEMINI_API_KEY` is saved in `D:\SKYFALL\.env`, then launch both the native daemon and cognitive sidecar locally:

```powershell
. D:\SKYFALL\scripts\env_d_drive.ps1
Set-Location D:\SKYFALL
cargo build --release -p skyfall-daemon
uv run python -m skyfall_brain --spawn-daemon
```

The launcher starts disarmed. Sending a typed request arms the session, including screen and microphone streaming. Text-first replies control speaker output only. Stop cancels the task and stays armed. Physical takeover pauses input until you re-arm. A flagged terminal operation or generated script requires explicit approval. New terminal paste and submission actions can require approval even for short commands.

Press `Ctrl+Space` to arm/disarm voice & screen streaming (or approve a flagged action immediately), type requests into the SkyTag panel, click **Stop** or move your physical mouse to take over / cancel a confirmation countdown, or press `Escape` twice within 1 second to emergency-kill.
