# SkyFall Phase 7: Handover

*Written 2026-12-16, mid-build, because the previous agent ran out of budget. Read this first, then `docs/PHASE7_BUILD_SPEC.md` (the interface contract) and `docs/PHASE7_VERIFIED_PLAN.md` (why each change is being made). Follow AGENTS.md: dot-source `scripts/env_d_drive.ps1` before every cargo/uv command, write nothing to C:\, no placeholders, every `unsafe` gets a `// SAFETY:` comment, and tests must never inject real input.*

---

## 0. Project context (read this first)

### What SkyFall is
SkyFall is the user's personal **Windows 11 rebuild of OpenAI Skydive**, the voice and text computer-use agent OpenAI launched for the macOS ChatGPT app on 2026-12-14. It:
- watches a live video of the desktop;
- listens to the user's voice or reads what they type;
- answers mostly as **on-screen text in a floating, topmost panel** (the user calls this "SkyTag");
- circles, points at and annotates things on screen;
- drives the real mouse and keyboard across any app.

The user stays in control: moving the physical mouse takes over, **Esc twice within 1 s kills it**, and **Ctrl+Space** arms or disarms it and approves flagged actions. The user's complaints before Phase 7 were **repeated actions (infinite loops), 2–5 s of lag, and clicks landing in the wrong place**. Phase 7 fixes all three and adds the Skydive-style text panel.

### Architecture (two processes on localhost)
```
Python "brain" (python/skyfall_brain)  ──MsgPack over TCP 127.0.0.1:9477 (token auth)──►  Rust daemon (crates/skyfall-daemon)
  ├─ Gemini Live WebSocket (voice in, text/voice out, 1 FPS screen video, 9 tools)          ├─ skyfall-capture: DXGI Desktop Duplication (+GDI fallback), dirty-block gating, JPEG, WinRT OCR
  ├─ orchestrator.py: tool dispatch, ActionLoopGuard, confirmations, panel events           ├─ skyfall-input: SendInput mouse/keyboard (Bezier glides), LL hooks for takeover/Esc×2/Ctrl+Space
  ├─ grounding: fast_locator (UIA+OCR) → Set-of-Mark → Gemini pointing                      ├─ skyfall-uia: window list, UI Automation snapshot (CacheRequest), element_at_point, focus/snap
  ├─ audio: 16 kHz mic in / 24 kHz out, echo gate, Silero/energy VAD                        ├─ skyfall-overlay: click-through annotation window + SkyTag panel (WDA_EXCLUDEFROMCAPTURE)
  ├─ safety/policy_guard.py: Tier-1 rules + Tier-2 Gemini verifier                          └─ skyfall-proto: wire types (mirrored 1:1 by python/skyfall_brain/proto.py)
  └─ providers: model_router (cost tiers), cli_planners (claude/codex CLIs), creative_engine (Blender RPC :9488, Office COM)
```
- **Models** (from `config/skyfall.default.toml`; resolved at runtime with a fallback cascade in `providers/gemini_live.py`):
  - Live: `gemini-4-live`;
  - fast gate and grounder: `gemini-4-hydrogen` → `gemini-3.8-flash` → `gemini-2.5-flash`;
  - deep planner: `gemini-4-carbon`, or the user's Claude Pro (`claude` CLI) / ChatGPT (`codex` CLI).
- **Cost:** the user wants near-zero added cloud cost (Google AI Studio free tier plus existing subscriptions).
- The API key is in `D:\SKYFALL\.env` (`GEMINI_API_KEY`). Never print it or send it anywhere.
- **Coordinates:** everything on the wire uses **normalized 0–1000 virtual-desktop coordinates**. Multi-monitor setups with negative origins must work (AGENTS.md rule 3).

### Key files
| Path | Purpose |
|---|---|
| `AGENTS.md` | Binding engineering rules: D:\ only, no placeholders, `// SAFETY:` on unsafe, RAII Win32 handles, DPI, injected-input filtering, QA gate |
| `README.md` | Architecture overview and run commands |
| `docs/PHASE7_VERIFIED_PLAN.md` | Diagnosis of the old bugs with line references, Skydive feature research, the plan |
| `docs/PHASE7_BUILD_SPEC.md` | Interface contract for Phase 7 (wire messages, 9 tools, orchestrator, audio, grounding rules) |
| `python/skyfall_brain/__main__.py` | Entry point: `--spawn-daemon`, `--self-check` |
| `python/skyfall_brain/orchestrator.py` | Main loop: audio/video uplink, Live downlink, tool execution, confirmations, panel events |
| `python/skyfall_brain/providers/gemini_live.py` | Live session (tools, system prompt, resumption, compression, GoAway) and the Tier-2 verifier |
| `python/skyfall_brain/os_control/fast_locator.py`, `providers/visual_grounder.py` | Turning "click YouTube" into an exact point |
| `python/skyfall_brain/audio/` | Duplex audio engine and VAD |
| `python/skyfall_brain/safety/policy_guard.py` | Allow / confirm / deny decisions |
| `crates/*` | Native layer (see diagram) |
| `ops/tracker.py`, `ops/mission_state.json`, `ops/server.py` (dashboard at http://127.0.0.1:7878) | Telemetry. AGENTS.md requires `tracker.py` updates at task boundaries |
| `config/skyfall.default.toml` + `python/skyfall_brain/config.py` | Runtime config (strict pydantic, `extra="forbid"`) |
| `scripts/env_d_drive.ps1` | Points every cache and toolchain at `D:\SKYFALL\.toolchain`. **Dot-source it before every command** |
| `.agents/skills/` | Project skills: win32-rust-systems, gemini-token-routing, baseline-code-qa |

### How to run
```powershell
. D:\SKYFALL\scripts\env_d_drive.ps1; Set-Location D:\SKYFALL
uv run python -m skyfall_brain --self-check        # health check (needs daemon build + API key)
uv run python -m skyfall_brain --spawn-daemon      # live use: Ctrl+Space arm, Esc×2 kill
python ops/tracker.py status                        # progress telemetry
```

### History
- **Phases 1–6** (other agents): built the Rust daemon, IPC, capture, input, UIA, overlay, the Gemini Live adapter, the 21-tool orchestrator, creative/Blender engine, policy guard, and the dashboard.
- **Phase 7** (this session): an audit found the root causes of the loops, lag and misclicks (see the verified plan), and the build in §1 below fixed most of them.
- The environment is Windows 11 with the Claude Code desktop app. The C: drive is nearly full (about 10 GB free), which is why AGENTS.md insists on D:\ only.

### Working with this user
- They want Skydive parity and better: accurate, fast, never loops, text-first.
- They prefer research-backed decisions, and they want the other agents' claims re-verified, not trusted.
- Ask before installing new internet packages (for example WebRTC echo cancellation) and before git commits; the repo has no commits yet.

---

## 1. Where things stand

**Built and integrated.** At the integration checkpoint the full QA gate was green:

| Check | Result |
|---|---|
| `cargo fmt --all -- --check` | clean |
| `cargo clippy --workspace --all-targets -- -D warnings` | clean |
| `cargo test --workspace` | 61 passed |
| `uv run ruff check python tests ops` and `ruff format --check` | clean |
| `uv run mypy python tests ops` | clean, 36 files |
| `uv run pytest -q` | 101 passed |
| `uv run python -m skyfall_brain --self-check` | `PHASE3_SELFCHECK_OK … live_tools=9 … uia_nodes=107` |

**What was done:**
- **Contract:** proto additions on both the Rust and Python sides (`SetPanelStyle`, `PanelAnchor`, the `Panel*` interrupts, `RequestFrameEx`, `RequestElementAtPoint`/`ElementAtPoint`), the IPC client methods, and parity tests.
- **rust_core:**
  - downscaling in Rust with a single JPEG encode, and a frame flag that leaves out the cursor;
  - the UIA `CacheRequest` + `FindAllBuildCache` rewrite;
  - `element_at_point`;
  - `skyfall-input` `set_speed_multiplier`;
  - daemon routing, including the relay that forwards panel events.
- **overlay:** a new `panel.rs` with the SkyTag panel: typed input, Stop, Clear marks, `SetPanelStyle`, dragging, DPI handling. Fonts are cached, and the annotation window now hides when there is nothing to draw.
- **live_orch:**
  - the 9-tool set;
  - `[SCENE_DELTA]` removed;
  - `ActionLoopGuard` (`python/skyfall_brain/action_guard.py`);
  - a fresh frame is sent before each tool response;
  - session compression, resumption and GoAway reconnect (`LiveResumptionState`);
  - text-first replies (`voice_replies=false`);
  - the countdown/explicit `confirm_mode`;
  - panel interrupts.
- **audio:** the echo gate (`mic_uplink_open`, `set_playback_enabled`, a tail based on drain time plus output latency). Silero self-barge-in was removed.
- **grounding:**
  - containers are rejected, interactive controls get a bonus, matches need score 82 plus a margin of 15;
  - `candidates()` and `GroundingCandidate`;
  - `locate_with_som`;
  - `{"point":[y,x]}` pointing plus a zoomed refine pass;
  - the "hint counts as found" bug was removed.

**Backup of the original pre-Phase-7 tree:** `D:\SKYFALL\.toolchain\backups\pre_phase7_20261216.tar`. The repo has **no git commits**. Consider asking the user whether to make an initial commit before changing anything else.

**Workflow that was running:** `wf_ff45976c-145`, now at the Review stage. Two of the three reviewers (rust_win32 and safety_rules) had returned. The **python_behavior** review, the **Verify** stage and the **Fix** stage did **not** finish. Its journal is in `C:\Users\Prathamesh Kadam\.claude\projects\D--SKYFALL\f14b5b57-cf2f-468d-ba3f-1744e423d7e7\subagents\workflows\wf_ff45976c-145\journal.jsonl`.

---

## 2. Review findings that are not fixed yet

None of these has been adversarially verified yet. Confirm each against the code before fixing it.

### HIGH
1. **SkyFall's own clicks can land on the SkyTag panel** (`crates/skyfall-overlay/src/panel.rs` ~L1183). The panel is excluded from capture, so the model can't see it, but it still takes clicks. A grounded point can fall inside it.
   - *Fix:* while an `ExecuteInput` is running (`actuation_active`), make the panel click-through (`WS_EX_TRANSPARENT`) or hide it. Also report the panel rect to the brain and reject resolved points inside it.
2. **SkyFall's injected input can drive the panel** (`panel.rs` ~L857, L859). An injected click or Enter could submit fake "user text" (`PanelTextSubmitted`), press Stop, or keep focus so later keystrokes go into the panel. This breaks AGENTS.md rule 4: only physical human input may issue commands.
   - *Fix:* ignore activation, `WM_COMMAND` and Enter-submit when the input was injected (use `GetMessageExtraInfo` or a flag the LL hook sets on injected input), and drop panel events while `actuation_active`.
   - Also: after a submit, give foreground back to the window that had it before (save `GetForegroundWindow()` in `WM_MOUSEACTIVATE`).
3. **"Move mouse to cancel" never cancels the confirmation countdown** (`crates/skyfall-input/src/lib.rs` ~L134). The mouse hook only watches for takeover while `actuation_active` is set, and nothing is actuating during a countdown.
   - *Fix:* add `WireMessage::SetTakeoverWatch { active: bool }` in both the Rust and Python proto. It sets a `watch_active` atomic that the hook ORs with `actuation_active`. The orchestrator sends it at the start and end of `_run_countdown`. Add parity tests.
4. **Policy-flagged shell commands typed into a terminal auto-run after the countdown** (`python/skyfall_brain/orchestrator.py` ~L1277). They should need explicit Ctrl+Space.
   - *Fix:* in `type_text`/`press_keys`, when the target or foreground process is a terminal (powershell, pwsh, cmd, WindowsTerminal, wt, conhost, bash), also run `policy.evaluate_shell_command(text)`. Force explicit confirmation on REQUIRE_CONFIRMATION, and block on DENY. Add a test.

### MEDIUM
5. **One dirty detector is shared by the video, grounding and post-action frames, and `force_emit` is always true** (`crates/skyfall-daemon/src/main.rs` ~L324). As a result `dirty_ratio` and `screen_changed` are unreliable.
   - *Fix:* give each consumer stream its own detector (or its own `prev_luma`), and compute dirty blocks on the cursor-free buffer before the cursor marker is drawn.
6. **`actuation_active` is a bool, but `ExecuteInput` requests run concurrently** (`skyfall-input/src/lib.rs` ~L411). The first request to finish turns takeover detection off while others are still running.
   - *Fix:* use an `AtomicU32` in-flight counter, or better, run all `ExecuteInput` through one actuation mutex/thread.

### LOW
7. **A broadcast lag permanently drops safety interrupts, including Esc×2, for that client** (`daemon main.rs` ~L797). `while let Ok(ev) = interrupt_rx.recv().await` also exits on `Lagged`.
   - *Fix:* `continue` on `RecvError::Lagged` and break only on `Closed`. Also suppress Ctrl+Space key auto-repeat in the keyboard hook (emit only when the key goes down, not on repeats).
8. **`WM_DPICHANGED` during a user drag re-anchors the panel mid-drag** (`panel.rs` ~L906).
   - *Fix:* track `WM_ENTERSIZEMOVE` with a `dragging` flag, skip `anchor_position` while it is set, and set `user_moved = true` when the drag starts.
9. **No test that Esc×2 cancels a pending countdown** (`tests/test_phase7_live_orchestrator.py`).
   - *Add:* `Harness(countdown_s=3.0)`, a click on "Delete File", wait for PAUSED_BY_HUMAN, push `DoubleEscapeKillEvent`, then assert no click happened and the state is EMERGENCY_KILLED.

---

## 3. Other leftovers from the builder reports

- **The python_behavior review was never completed.** Re-run it. Its scope:
  - repeated actions or unprompted turns;
  - races and cancellation in concurrent tool calls;
  - misuse of the resumption handle;
  - coordinate math (y/x order, crop mapping back to global coordinates, negative virtual-screen origins on multi-monitor setups);
  - echo-gate logic;
  - countdown edge cases;
  - swallowed exceptions;
  - spec items missing silently.
- **`python/skyfall_brain/providers/cli_planners.py` ~L51:** the planner system prompt still names the old 21 tools (`get_ui_elements`, `visual_locate`, `click_element`, `drag_mouse`, …). Update it to the 9-tool names.
- **Action speed has no wire message.** `skyfall-input` has `set_speed_multiplier`, but Python cannot set it. Add `WireMessage::SetActionSpeed { multiplier: f64 }` (deliberate 1.6, balanced 1.0, fast 0.6) on both sides, plus parity tests, the daemon handler, and an orchestrator call from `set_panel_style(action_speed=…)`.
- **Audio TOML keys are probably not wired.** Check that `echo_gate`, `echo_tail_ms` and `playback_enabled` go from config/TOML into `AudioConfig` in `__main__.py` (the audio builder flagged this; the integrator may have fixed it). Also check that the old `barge_in_flushes_output` field is passed nowhere.
- **Check the grounding resolution order in the orchestrator** (spec §5.8): `resolve_fast` → `locate_with_som` with 2–40 candidates (on a cursor-free full-screen frame from `request_frame_ex(max_width=0, include_cursor=False)`) → `locate` → not found. Also check that the orchestrator no longer runs `snap_norm_to_salient_icon` on cloud results and no longer checks for `live_hint_pixel_snap`.
- **The panel window class should be excluded from window enumeration and UIA snapshots.** Check that `"SkyFallPanelWindowClass"` is in the exclusion `matches!` in `crates/skyfall-uia/src/lib.rs` (~L164).
- **`top_window_hwnd` meaning:** the daemon sends the root *owner* (`GA_ROOTOWNER`), as the spec says, while `node.window_hwnd` carries `GA_ROOT`. Keep it or change it, but make the spec, the Python docstring and the daemon agree.
- **Known limits that need the user's decision:**
  - `[overlay] hud_enabled=false` hides the whole panel, typed input included;
  - `uia.max_depth` is not applied to the foreground `FindAll`;
  - the old IPC race remains: a late UIA reply can arrive after a timeout.
- **Real echo cancellation is not done** (WebRTC APM, `livekit` or `pywebrtc-audio`). It needs a new internet package, so **ask the user before installing**. Today the default is text-only replies, and voice replies use the half-duplex echo gate.
- **README:** check that it describes the new behaviour: 1 FPS, 9 tools, no SCENE_DELTA, the panel, `confirm_mode`.

---

## 4. Finish line

1. Fix §2 (verify each item first) and §3, adding a test for each behaviour change.
2. Run the full gate, and keep `pytest` above 101 tests and cargo tests above 61:
   ```powershell
   . D:\SKYFALL\scripts\env_d_drive.ps1; Set-Location D:\SKYFALL
   cargo fmt --all -- --check; cargo clippy --workspace --all-targets -- -D warnings; cargo test --workspace
   uv run ruff check python tests ops; uv run mypy python tests ops; uv run pytest -q; uv run python -m skyfall_brain --self-check
   ```
3. A `code-qa-verifier` review for QA Gate 8 (required by AGENTS.md).
4. Update telemetry: `uv run python ops/tracker.py log-qa --gate "QA Gate 8" --verdict pass --summary "..."`, plus `set-check` for each gate and `update-milestone`.
5. **Manual live test by the user. Nobody has done this yet.** Run `uv run python -m skyfall_brain --spawn-daemon` and check:
   - the panel appears and can be dragged;
   - typing plus Enter reaches the model;
   - Stop and Clear marks work;
   - "make the text bigger" restyles the panel;
   - "click YouTube" lands on the button;
   - nothing repeats;
   - Esc×2 kills it;
   - moving the mouse cancels a countdown (needs §2 item 3).
