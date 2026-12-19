# Phase 7 Build Spec (shared contract for every builder)

Background and rationale: `docs/PHASE7_VERIFIED_PLAN.md`. This file is the **binding interface contract**. Builders own disjoint files (§6). Do not edit files you do not own; if you need a change outside your files, report it in your final summary instead.

Global rules (from AGENTS.md):
- Dot-source `D:\SKYFALL\scripts\env_d_drive.ps1` before any cargo/uv/python command.
- No placeholders (`todo!()`, `unimplemented!()`, `# TODO`, bare `pass`, `...` bodies).
- Every `unsafe` block gets a `// SAFETY:` comment. All Win32 handles and COM objects go in RAII `Drop` guards.
- Tests never inject real mouse or keyboard input into the live desktop. Use mocks.
- The gates must stay green: `cargo clippy --workspace --all-targets -- -D warnings`, `cargo test --workspace`, `uv run ruff check python tests ops`, `uv run mypy python tests ops`, `uv run pytest`.

---

## 1. IPC contract additions (Rust `skyfall-proto` ⇄ Python `skyfall_brain/proto.py`, 1:1)

### 1.1 `PanelAnchor` (new enum, snake_case)
`top_center | top_left | top_right | bottom_center | bottom_left | bottom_right`

### 1.2 `OverlayCommand::SetPanelStyle` (cmd = `set_panel_style`)
```
font_scale: f32      // clamp 0.6..=2.5, 1.0 = default 17px body text
text_rgb:   u32      // 0xRRGGBB
bg_rgb:     u32      // 0xRRGGBB
opacity:    u8       // clamp 40..=255
anchor:     PanelAnchor
max_lines:  u8       // clamp 1..=12, transcript lines shown per bubble
```
Python: `SetPanelStyleCmd(cmd="set_panel_style", font_scale: float, text_rgb: int, bg_rgb: int, opacity: int, anchor: PanelAnchor, max_lines: int)`, added to the `OverlayCommand` union.

### 1.3 New `SafetyInterrupt` variants (event tag, snake_case)
- `PanelStop`: the user clicked the panel's Stop button. Python: `PanelStopEvent(event="panel_stop")`.
- `PanelTextSubmitted { text: String }`: the user typed in the panel and pressed Enter. Python: `PanelTextSubmittedEvent(event="panel_text_submitted", text: str)`.
- `PanelClearMarks`: the user clicked the panel's "Clear marks" button. Python: `PanelClearMarksEvent(event="panel_clear_marks")`.

All three are added to the Python `SafetyInterrupt` union.

### 1.4 New `WireMessage` variants (type tag, snake_case)
- `RequestFrameEx { max_width: u32, include_cursor: bool }`. `max_width = 0` means native resolution. The daemon replies with a normal `FramePacket` that has been downscaled in Rust (a single JPEG encode, aspect ratio preserved) and, if `include_cursor == false`, captured **without** the synthetic cursor composite. Python: `RequestFrameExMsg(type="request_frame_ex", payload=RequestFrameExPayload(max_width:int, include_cursor:bool))`.
- `RequestElementAtPoint { request_id: u64, x_norm: f64, y_norm: f64 }`, with normalized `[0..1000]` virtual-desktop coordinates.
- `ElementAtPoint { request_id: u64, node: Option<UiaNode>, top_window_hwnd: u64 }`. `node` is the UIA element under the point, with the same fields as snapshot nodes and `id = 0`. `top_window_hwnd` is the root owner of the top-level window at that point (0 if none).

Python models: `RequestElementAtPointMsg`, `RequestElementAtPointPayload`, `ElementAtPointMsg`, `ElementAtPointPayload`, added to the `WireMessage` union and decoded by `decode_frame`.

### 1.5 Python `SkyFallIpcClient` additions (`ipc_client.py`)
- `async def request_frame_ex(self, *, max_width: int, include_cursor: bool, timeout_s: float = 3.0) -> FramePacket`
- `async def element_at_point(self, x_norm: float, y_norm: float, *, timeout_s: float = 1.5) -> tuple[UiaNode | None, int]`
- The new interrupts are routed through the existing `iter_interrupts()` queue.

### 1.6 Overlay → daemon event sink (Rust)
`skyfall_overlay::OverlayHandle` (whatever the existing handle type is named) gains:
```rust
pub fn set_event_sink(&self, sink: std::sync::mpsc::Sender<skyfall_proto::SafetyInterrupt>)
```
The panel window thread sends `PanelStop`, `PanelTextSubmitted`, and `PanelClearMarks` through it. The daemon forwards them to the connected client exactly as it forwards hook interrupts.

---

## 2. Live session (`providers/gemini_live.py`)

1. **Session lifetime:** `LiveConnectConfig` adds:
   - `context_window_compression=types.ContextWindowCompressionConfig(sliding_window=types.SlidingWindow())`
   - `session_resumption=types.SessionResumptionConfig(handle=<saved handle or None>)`
2. **`LiveResumptionState`** (new dataclass, mutable, shared by the factory): `handle: str | None`. `GeminiLiveSession.__init__` takes an optional `resumption: LiveResumptionState`. `iter_events` stores `msg.session_resumption_update.new_handle` when `resumable` is true.
3. **New event `LiveGoAwayEvent(time_left_ms: int)`**, yielded when `msg.go_away` arrives. The orchestrator then closes and reconnects; the factory reuses the saved handle.
4. **No user text turns from background code.** Remove the `send_text_turn` method from `LiveSessionProtocol` and `GeminiLiveSession`. Add `send_user_text(text: str)`, which sends **typed user input only** (from the panel) via `send_realtime_input(text=...)`.
5. **Tool responses with scheduling:** the signature becomes `send_tool_responses(responses: list[tuple[str, str, dict[str, Any]]], *, scheduling: str | None = None)`. If `scheduling` is set (`"WHEN_IDLE"|"SILENT"|"INTERRUPT"`) **and** the session's `supports_async_tools` flag is true, set `FunctionResponse.scheduling`. Otherwise omit it (sending it to an unsupported model closes the socket with 1007). `supports_async_tools` defaults to False and is enabled by `GeminiLiveSession(..., async_tools=True)`. `NON_BLOCKING` behavior on `run_complex_task` is only declared when `async_tools=True`.
6. **`downscale_live_jpeg` default `max_width` = 960.** Kept as a fallback when the daemon does not support `request_frame_ex`.
7. **System instruction** rewritten for: text-first concise replies (1–2 short sentences), target descriptions instead of coordinates, "call each action once; never repeat a completed action unless the user asks again", and the panel-style tool.

### 2.1 Tool set (exactly these 9; replaces the 21)
All targets are natural-language descriptions; **no tool exposes raw coordinates to the model** except `drag.path_norm` for freehand canvas strokes.

| name | params (required in **bold**) | maps to |
|---|---|---|
| `click` | **target**, button(left/right/middle), count(1-3), modifiers[str], window_query | ground → ClickAction |
| `type_text` | **text**, target, press_enter(bool), clear_first(bool), window_query | optional ground+focus click → TypeTextAction |
| `press_keys` | **keys**[str], window_query | KeyChordAction |
| `scroll` | **direction**(up/down/left/right), amount(notches 1-30, default 5), target, continuous(bool), window_query | ScrollAction, or start the continuous runner; `direction="stop"` stops the runner |
| `drag` | from_target, to_target, path_norm[[x,y]...], button, modifiers, window_query | DragAction (two targets) or StrokePathAction (path) |
| `point_at` | **target**, kind(circle/arrow/box/note), label, move_cursor(bool, default true) | ground → overlay annotation (+ optional MoveNormalized) |
| `manage_app` | **operation**(open/focus/minimize/maximize/close/close_tab/snap_left/snap_right/show_desktop/dismiss_overlay/list), name | `open` = focus if running else launch; `list` = window summary |
| `set_panel_style` | font_scale, text_color, bg_color (CSS names or #RRGGBB), opacity(0-100%), position(anchor name), max_lines, voice_replies(bool), action_speed(deliberate/balanced/fast) | SetPanelStyleCmd + orchestrator settings |
| `run_complex_task` | **goal**, app_name | CreativeTaskEngine / planner (NON_BLOCKING when supported) |

---

## 3. Orchestrator (`orchestrator.py`)

1. **Remove scene-delta turns completely:** delete `_push_scene_banner`, `_format_scene_delta`, `_compute_scene_signature`, the 1 s poll in `_video_uplink_loop`, and every `send_text_turn` call.
2. **Video:** send at most `capture.live_fps` (new config, default 1.0) frames per second, and only when `seq` changed. Use `ipc.request_frame_ex(max_width=capture.live_max_width (960), include_cursor=True)` if the IPC object has it, otherwise `request_frame()` + `downscale_live_jpeg`. Keep the latest full-resolution cursor-free grounding frame separately and lazily (`request_frame_ex(max_width=0, include_cursor=False)` at grounding time).
3. **`ActionLoopGuard`** (new module `skyfall_brain/action_guard.py`):
   - `utterance_id` increments when a new user input starts: the first `LiveInputTranscriptEvent` after a `LiveTurnCompleteEvent`, or a `PanelTextSubmitted`.
   - A mutating call key is `(name, canonical_json(args))`. If the same key already **succeeded** under the same `utterance_id` within `window_s = 4.0`, return `{"ok": true, "already_executed": true, "instruction": "This exact action already completed for the current request. Do not repeat it; reply briefly."}` without acting.
   - Read-only tools (`manage_app` with `list`, `set_panel_style`) are exempt.
4. **Post-action sync:** after each mutating action, wait `post_action_settle_ms` (default 130), grab one live frame, `send_jpeg_frame` it, **then** send the tool response, including `screen_changed: bool` (frame `seq` / dirty change or foreground-hwnd change) and `foreground_window` (compact: process, title).
5. **Concurrency:** tool calls inside one `LiveToolCallEvent` batch run concurrently when they don't both mutate input (`asyncio.gather`); mutating calls stay ordered. Each response is sent as soon as it is ready. `run_complex_task` replies with `scheduling="WHEN_IDLE"`.
6. **Fewer per-action round trips:** no per-click full UIA snapshot. The policy check uses windows plus `element_at_point` (when available) for the target. Refresh windows once per action, not 3 times.
7. **Pointing:** `point_at` with an unresolved target returns `{"ok": false, "found": false, "error": "Could not locate '<target>' on screen"}`. **Never** draw at (500, 500).
8. **Text-first output:** new config `[voice] voice_replies = false` (default). When false, `LiveAudioEvent` audio is **not** enqueued for playback, and the transcript shows in the panel. When true, playback happens and the duplex engine's echo gate is active (§4).
9. **Panel interrupts:**
   - `PanelStop` = stop the continuous action, flush playback, cancel active tool tasks, and set the HUD to "Stopped". It stays armed.
   - `PanelTextSubmitted` = new utterance id, show the text as the user bubble, and `live.send_user_text(text)`. If disarmed, arm first.
   - `PanelClearMarks` = `ClearAnnotationsCmd`.
10. **Confirmation UX:** replace the 20 s Ctrl+Space wait with a visible countdown of `confirm_countdown_s` (default 4). The HUD headline shows "Sending in 3… (Stop/Esc/move mouse to cancel)", updated every 250 ms. The action proceeds when the countdown ends **unless** cancelled by PanelStop, Esc×2, HumanMouseTakeover, or Ctrl+Space (Ctrl+Space during a countdown = approve immediately). `PolicyVerdict.DENY` still blocks outright. Shell commands flagged by policy and script paths keep the **explicit** Ctrl+Space approval (no auto-proceed).
11. **Action speed:** `set_panel_style(action_speed=...)` is stored. Pass it as `glide_ms` on hover and move actions where the proto supports a duration. Otherwise store it and use it for the continuous-scroll interval multiplier (deliberate 1.6×, balanced 1.0×, fast 0.6×).

---

## 4. Audio (`audio/duplex.py`, `audio/vad.py`)
1. `AudioConfig` adds `echo_gate: bool = True`, `echo_tail_ms: int = 320`, and `playback_enabled: bool = True`.
2. Track the **real** end of playback: `_playback_drained_at` = monotonic time when the ring emptied, **plus** the output stream's reported latency (`self._out_stream.latency`, seconds), when hardware is on.
3. `def mic_uplink_open(self) -> bool`: returns False while `is_playing`, or within `echo_tail_ms + output_latency` after drain, when `echo_gate` is on. Otherwise True.
4. **Remove local Silero barge-in flushing during playback** (it self-triggers on echo). Barge-in during voice replies comes only from the hotkey, PanelStop, or server `interrupted`.
5. The orchestrator's audio uplink drops frames while `mic_uplink_open()` is False, and sends `audio_stream_end` once when the gate closes mid-utterance.
6. `set_playback_enabled(False)` flushes and makes `enqueue_playback` a no-op.

---

## 5. Grounding (`os_control/fast_locator.py`, `providers/visual_grounder.py`)
1. **Container rejection:** ignore UIA nodes whose `control_type` ∈ {Window, Pane, Document, Group, Custom, TitleBar, ToolBar, MenuBar, Tab, List, Tree, DataGrid, Table} **and** whose area > 18 % of the virtual screen, or width > 900 px and height > 400 px.
2. **Interactive preference:** +12 for Button, ListItem, TabItem, MenuItem, Hyperlink, CheckBox, RadioButton, Edit, ComboBox, SplitButton, TreeItem.
3. **Length penalty:** for substring matches, multiply by `max(0.45, len(needle)/len(cand))`.
4. **Acceptance:** best score ≥ 82 **and** (best − runner-up ≥ 15, or runner-up is the same element by bounds). Otherwise return `None` with the top candidates available via a new method `candidates(target, ..., limit=40) -> list[GroundingCandidate]`. `GroundingCandidate` (frozen dataclass) holds `label`, `control_type`, `bounds: RectPx`, `source ("uia"|"ocr")`, and `score`.
5. **Remove the Tier 0C "hint counts as found" path.** `resolve_fast` never returns `found=True` from a model hint alone.
6. **`VisualGrounder.locate_with_som(frame_jpeg, target, candidates) -> VisualTargetResult`:**
   - Draw numbered badges `#1..#N` (N ≤ 40) at each candidate box's top-left corner on a **clean** (cursor-free) frame resized to ≤ 1280 px.
   - The prompt lists `[#k] ControlType "label"` and asks for strict JSON `{"element_id": int|null, "confidence": 0..1}`.
   - `thinking_budget=0`, temperature 0.
   - The returned coordinates are the exact centre of candidate *k*'s bounds.
7. **`VisualGrounder.locate`** (no candidates): **no grid overlay**. Use Gemini's native pointing format and ask for `{"point": [y, x]}` normalized 0–1000 on the clean frame. Then **refine once**: crop a region of interest of 2.5× zoom (≥ 240 px square) around the point, ask again within the crop, and map back to global coordinates. The hedged model race and the Claude/local-VLM fallbacks are kept.
8. **Resolution order in the orchestrator:** fast locator (accepted) → SoM (if 2–40 candidates) → `locate` (pointing + refine) → not found.

---

## 6. File ownership

| Builder | Owns |
|---|---|
| **contract** (runs first, alone) | `crates/skyfall-proto/**`, `python/skyfall_brain/proto.py`, `python/skyfall_brain/ipc_client.py`, `tests/test_proto_parity.py` |
| **rust_core** | `crates/skyfall-daemon/**`, `crates/skyfall-capture/**`, `crates/skyfall-uia/**`, `crates/skyfall-input/**` |
| **overlay** | `crates/skyfall-overlay/**` |
| **live_orch** | `python/skyfall_brain/orchestrator.py`, `python/skyfall_brain/providers/gemini_live.py`, `python/skyfall_brain/action_guard.py` (new), `python/skyfall_brain/config.py`, `config/skyfall.default.toml`, `python/skyfall_brain/__main__.py`, `tests/test_orchestrator_phase3.py`, `tests/test_autonomous_scene_and_resilience.py`, `tests/test_whole_os_control.py`, `tests/test_phase5_creative_and_resilience.py`, new `tests/test_phase7_live_orchestrator.py` |
| **audio** | `python/skyfall_brain/audio/**`, `tests/test_vad_and_duplex.py`, new `tests/test_phase7_echo_gate.py` |
| **grounding** | `python/skyfall_brain/os_control/fast_locator.py`, `python/skyfall_brain/providers/visual_grounder.py`, `tests/test_realtime_fast_locator.py`, new `tests/test_phase7_grounding.py` |

**Cross-builder interfaces** that `live_orch` consumes and must code against exactly as written here: `ActionLoopGuard` (its own), `DuplexAudioEngine.mic_uplink_open()` / `set_playback_enabled()` (audio), `FastVisualLocator.candidates()` / `GroundingCandidate` / `VisualGrounder.locate_with_som()` (grounding), and the IPC client methods from the contract. While the other builders run concurrently, `live_orch` must call these through `getattr`/`hasattr`-free typed Protocols declared in `orchestrator.py`. Mocks in tests implement those Protocols.
