# SkyFall Phase 7: Verified Diagnosis and Improvement Plan

*Audit date: 2026-12-16. Each claim below was checked against the current source, and file and line references are given. Research sources are listed at the end.*

---

## 1. What OpenAI Skydive actually is (what we are copying)

OpenAI launched Skydive on **December 14, 2026**. It is part of the ChatGPT macOS app, and Windows support is "coming soon". The verified feature set:

| Skydive feature | Source | SkyFall today | Gap |
|---|---|---|---|
| **Live video of the whole desktop**, watched continuously, including while actions run | OpenAI | DXGI stream at 4–8 FPS | Rate is wrong (see §2.4) |
| **Voice goes straight in** as audio tokens; you can also **type** and switch between the two in one session (Cmd+D) | OpenAI, DataCamp | Voice only. The overlay is `WS_EX_TRANSPARENT`, so you can't type into it | **Missing typed input** |
| **Answers mainly with on-screen text, drawings and annotations** on an overlay. No source says it speaks aloud | OpenAI | Speaks through the speakers *and* shows bubbles | Speaker audio causes the echo loop (§2.2) |
| **Small panel at the top centre** of the screen | DataCamp | Top-centre HUD pill plus toast bubbles | Close match |
| **Background and text colour changed by asking** ("change the colour of the text") | OpenAI | Hard-coded colours and a fixed 17 px font | **Missing.** Add size, colour and opacity too, as you asked |
| **Circles where to click, points, draws, leaves notes**. Each mark has an **X to close it** | OpenAI, DataCamp | Circle, arrow, box and label exist, but marks are click-through and have no X | Marks can't be closed |
| **Two modes**: take over the cursor, or just draw guidance so *you* do it | DataCamp | Both exist (`annotate_screen` vs `click_element`) | OK |
| **Moving your mouse takes control back**; **Esc twice** (within 1 s) stops; an **on-screen Stop button** | OpenAI, DataCamp | Mouse takeover and Esc×2 exist | No Stop button |
| **Action speed setting**: Deliberate / Balanced / Fast. Mouse speed is configurable | DataCamp, OpenAI | Fixed 105–240 ms glide | Missing |
| **Pauses a few seconds with review before send or delete** | OpenAI | Blocks up to 20 s waiting for Ctrl+Space | Use a visible countdown that you can cancel instead |
| **Two-tier safety**: fast probes, then a low-latency reasoning monitor | DataCamp (system card) | `PolicyGuard` Tier 1 + Tier 2 | Close match |

**About "SkyTag":** none of the four sources (OpenAI's announcement, DataCamp, daily.dev, Interesting Engineering) uses that name. The closest documented things are the **top-centre text panel** and the **closable notes and annotations**. Your description fits them: text in a bubble, topmost, can move, no speech. I have treated "SkyTag" as that text-first panel.

**Architecture facts OpenAI states:** it streams real-time audio and images to the model. It is fast because it removed the screenshot→send→act→screenshot loop, not because the model is magic. Whether it reads the accessibility tree is **speculation** (one tester's guess). It does need Accessibility permission.

---

## 2. Checking the other agent's diagnosis

### 2.1 Infinite loop from `[SCENE_DELTA]` text turns: **CONFIRMED**
- [orchestrator.py:541-547](../python/skyfall_brain/orchestrator.py#L541-L547) calls `live.send_text_turn(...)` every time the window signature changes, at most once per second. It also does so on every arm ([L493](../python/skyfall_brain/orchestrator.py#L493)) and on every reconnect ([L331](../python/skyfall_brain/orchestrator.py#L331)).
- [gemini_live.py:689-693](../python/skyfall_brain/providers/gemini_live.py#L689-L693) sends this as `send_realtime_input(text=...)`. That is a **user turn**, so the model answers it.
- So every click that changes the foreground window produces a new "user message" about 1 s later. **Fix agreed: delete it.** If the model needs window state, put it in the `FunctionResponse`. On newer Live models (3.8 Live), `send_client_content(turns=..., turn_complete=False)` can add context without starting a turn. Note that `turn_complete=True` always interrupts generation.

### 2.2 Echo feedback: **CONFIRMED, but the proposed fix is flawed**
- [orchestrator.py:499-516](../python/skyfall_brain/orchestrator.py#L499-L516) uploads every mic frame while armed. Nothing gates it.
- `is_playing` ([duplex.py:89-92](../python/skyfall_brain/audio/duplex.py#L89-L92)) only checks the Python ring buffer. The PortAudio buffer and the speaker are still playing tens to hundreds of ms after it reads empty.
- **What's wrong with the other agent's fix:** it lets the mic through during playback when Silero VAD sees speech above `barge_in_threshold` (0.68). SkyFall's own voice coming back through the mic **is speech**, and Silero scores it high. SkyFall would then barge in on itself and cut its own audio. The same flaw already exists today in [duplex.py:120-124](../python/skyfall_brain/audio/duplex.py#L120-L124): local barge-in flushes playback whenever echoed speech crosses 0.68.
- **Correct fix, three options in order of preference:**
  1. **Text-first output, the Skydive way.** Don't play model audio by default. Show `output_transcription` in the panel. No speaker output means no echo. Keep "voice replies" as an option.
  2. **Real AEC.** Run the mic through WebRTC APM (`livekit.rtc.AudioProcessingModule(echo_cancellation=True)` or `pywebrtc-audio`) with the speaker PCM fed in as the reverse stream, in 10 ms frames. It keeps working only if the playback delay stays under about 500 ms.
  3. **Fallback half-duplex gate.** Drop mic upload while playing plus a 300 ms tail. Barge-in then needs the Ctrl+Space hotkey or a headset.

### 2.3 Stale pre-click frame: **CONFIRMED**
After an action, [orchestrator.py:976-990](../python/skyfall_brain/orchestrator.py#L976-L990) sleeps 120 ms and returns. No fresh frame is sent before the `FunctionResponse`, so the model judges the result from an old frame. **Fix agreed:** capture one frame after the action, send it, then send the tool response with `screen_changed`.

### 2.4 Video FPS flooding: **CONFIRMED, and worse than stated**
- Google's Live API guide says video frames are sent **at most 1 frame per second**. SkyFall sends 4 FPS idle and 8 FPS burst ([skyfall.default.toml](../config/skyfall.default.toml)).
- Video costs about **258 tokens/s** of a **128k context**.
- **Missed by the other agent:** with no context-window compression, **audio+video sessions are capped at 2 minutes**. [gemini_live.py:623-635](../python/skyfall_brain/providers/gemini_live.py#L623-L635) sets neither `context_window_compression` nor `session_resumption`. That most likely explains the "1011" disconnects that [orchestrator.py:369-384](../python/skyfall_brain/orchestrator.py#L369-L384) hides by reconnecting. Each reconnect opens a **fresh session with no memory**, then sends a new `[SCENE_DELTA]` user turn. The model can then redo the last task.
- **Fix:** 1 FPS, sent only when the screen changed. Add `ContextWindowCompressionConfig(sliding_window=...)` and `SessionResumptionConfig(handle=...)`. Handle `GoAway` by reconnecting with the saved handle.

### 2.5 21 tools are too many: **PLAUSIBLE, not proven**
There's no benchmark in this repo. Shrinking the set makes sense, but packing everything into one `interact_with_ui(action, target, text, keys, button, window_query, x_norm, y_norm)` with 10 action values just moves the confusion into an enum. **Suggest about 9 clear tools** (§4, Step 5).
- **Missed bug:** `annotate_screen` **requires** `x_norm` and `y_norm` ([gemini_live.py:505](../python/skyfall_brain/providers/gemini_live.py#L505)). That forces the model to guess coordinates on every circle. When no target resolves, [orchestrator.py:755-756](../python/skyfall_brain/orchestrator.py#L755-L756) and [_build_annotation_items](../python/skyfall_brain/orchestrator.py#L1453-L1454) fall back to **(500, 500), the centre of the screen**. Make `target` required and let the grounder find the coordinates.

### 2.6 Giant container matches in `FastVisualLocator`: **CONFIRMED**
- [fast_locator.py:105-106](../python/skyfall_brain/os_control/fast_locator.py#L105-L106): `needle in cand` scores 66 and the threshold is 50 ([L280](../python/skyfall_brain/os_control/fast_locator.py#L280)). There is no `control_type` or size filter. So "YouTube" matches the `Pane` or `Document` named "YouTube - Zen Browser" and clicks the middle of the window.
- **Also missed:** Tier 0C ([L330-345](../python/skyfall_brain/os_control/fast_locator.py#L330-L345)) returns `found=True` with confidence 0.85 for **the model's own guessed hint**, snapped to whatever high-contrast spot is nearby. A guess is reported as a hit.

### 2.7 Set-of-Mark grounding: **RIGHT DIRECTION, needs adjustment**
SoM (number the candidates, let the model pick an ID) is a well-established accuracy gain. Three adjustments:
- The current grounder draws a **10×10 grid with yellow labels over the screenshot** ([visual_grounder.py:72-82](../python/skyfall_brain/providers/visual_grounder.py#L72-L82)). Those lines cover small icons. Send the **clean** image, plus a SoM version only when there are candidates.
- Gemini 3.5 Flash (June 2026) has **built-in computer use** and returns `click(x,y)` on a normalized 1000×1000 grid. Use that as the Stage-B grounder rather than a custom JSON prompt. Keep the SoM pick-an-ID path when UIA or OCR candidates exist.
- Ground on a **cursor-free** frame. Capture composites the synthetic cursor into frames (README, `skyfall-capture`), so the cursor can hide the target.

---

## 3. Root causes the other agent missed

| # | Problem | Evidence | Effect |
|---|---|---|---|
| **N1** | **UIA reads each property with a separate cross-process call.** There is no `CacheRequest`: 6 `Current*()` calls plus walker calls per node | [skyfall-uia/src/lib.rs:927-948](../crates/skyfall-uia/src/lib.rs#L927-L948), no `CacheRequest` anywhere | A 500-node snapshot is about 4,000 COM round trips. In browsers that's **hundreds of ms to seconds**, not the "<8 ms" in the README |
| **N2** | **UIA node budget is spread thin.** One third goes to shell and taskbar, the rest is split over 10 windows, so about 30 nodes per window, collected depth-first | [lib.rs:648-669](../crates/skyfall-uia/src/lib.rs#L648-L669) | Browser web content (buttons, links) rarely makes the cut, so the locator falls back to OCR or a guess |
| **N3** | **A fresh UIA snapshot and 2–3 window lists before every click**, only for the policy check | [orchestrator.py:929-933, 977](../python/skyfall_brain/orchestrator.py#L929-L933) | Adds N1's cost to every action |
| **N4** | **Tool calls run one after another, and responses go out only when the whole batch finishes.** There's no `NON_BLOCKING` or `scheduling` | [orchestrator.py:552-566](../python/skyfall_brain/orchestrator.py#L552-L566) | A slow grounder call stalls the whole turn |
| **N5** | **No session resumption or compression** | §2.4 | 2-minute sessions, memory lost on every reconnect |
| **N6** | **The overlay redraws a full virtual-desktop DIB and creates 2 fonts on every present** | [skyfall-overlay/src/lib.rs:586-600](../crates/skyfall-overlay/src/lib.rs#L586-L600) | On 2 monitors that's about 25 MB per frame through `UpdateLayeredWindow`. Animations stutter |
| **N7** | **Two JPEG encodes per frame**: Rust encodes full resolution, then Python decodes and re-encodes | [gemini_live.py:756-771](../python/skyfall_brain/providers/gemini_live.py#L756-L771) | CPU cost and added latency |
| **N8** | **The overlay can't take input at all** (`WS_EX_TRANSPARENT` on one window) | [lib.rs:405](../crates/skyfall-overlay/src/lib.rs#L405) | No typing, no X on notes, no Stop button, no dragging the panel |

---

## 4. Implementation plan, in order of impact

### Step 1: Stop the loops (about 1 day)
1. Delete `_push_scene_banner` and the scene-delta block in `_video_uplink_loop`. Window state goes only into `FunctionResponse`.
2. `ActionLoopGuard`: key = (utterance id, tool name, normalized args). If an identical mutating call comes within 4 s and no new input transcript has arrived, return `{"ok": true, "already_executed": true}`. The utterance id goes up on each new `LiveInputTranscriptEvent` after a `TurnComplete`.
3. Post-action sync: wait 110–150 ms, capture 1 frame, `send_jpeg_frame`, then `send_tool_response` with `screen_changed` and `foreground_window`.
4. Fix the circle fallback: no target and no coordinates means return `found: false`, not a circle at the centre of the screen.

### Step 2: Fix latency and session lifetime (about 1 day)
1. Change `idle_fps` from 4 to 1 and `burst_fps` from 8 to 1, sent only when the screen changed. Do the 960 px resize **in Rust** (one encode) and keep the full-resolution BGRA locally for grounding.
2. `LiveConnectConfig`: add `context_window_compression=SlidingWindow`, `session_resumption=SessionResumptionConfig(handle=saved)`, and handle `GoAway` to reconnect with the handle.
3. Mark the slow tools (`run_complex_task`, grounding-heavy ones) `NON_BLOCKING`. Reply with `scheduling=WHEN_IDLE`, and `SILENT` for background state. **Check model support first:** sending `scheduling` to an unsupported model closes the socket with 1007.
4. Run independent tool calls in a batch concurrently.

### Step 3: Text-first "SkyTag" panel and echo (2–3 days)
1. **Default to text output.** Keep the native-audio Live model for listening, but put `output_transcription` in the panel and don't play the audio. A config switch `voice_replies = false|true` controls this.
2. When `voice_replies = true`: run the WebRTC APM AEC (`livekit` or `pywebrtc-audio`) with the speaker reference. If no AEC is available, fall back to a half-duplex gate.
3. **Redesign the overlay** as several small windows instead of one full-screen surface:
   - **Panel window** (top centre, topmost, *not* click-through): transcript, a typed-input box, a mic toggle, a Stop button, and dragging to move it.
   - **Mark windows**: one small layered window per note or circle, each with an X hit-region.
   - **Click-through ink window** only for transient strokes and ripples.
   - Cache fonts, and redraw only the window that changed.
4. New tool `set_panel_style(font_scale, text_rgb, bg_rgb, opacity, position, max_lines)` so you can say "make the text bigger", "smaller", "less text", "move it bottom-right", or "change the colour". `max_lines` and a "concise" flag in the system prompt control how much text appears.
5. Action-speed setting (Deliberate / Balanced / Fast) as a multiplier on `adaptive_glide_duration_ms`.
6. Replace the 20 s Ctrl+Space approval with Skydive's pattern: a **3–5 s visible countdown** on send or delete, cancelled by Stop, Esc, or moving the mouse.

### Step 4: Accurate grounding (3–4 days)
1. **UIA (Rust):** build one `IUIAutomationCacheRequest` (Name, AutomationId, ControlType, BoundingRectangle, IsEnabled, IsOffscreen, IsKeyboardFocusable, IsInvokePatternAvailable). Use `FindAllBuildCache(TreeScope_Descendants, IsControlElement && !IsOffscreen)` on the **foreground window only**, plus taskbar and desktop. Expect 10–50× fewer round trips. Add `ElementFromPoint` to verify what is under the cursor before clicking.
2. **Locator scoring:**
   - Reject `Window`, `Pane`, `Document`, `Group`, `Custom` containers larger than 18% of the screen.
   - Prefer interactive types: Button, ListItem, TabItem, MenuItem, Hyperlink, CheckBox, Edit.
   - Add a length-ratio penalty.
   - Raise the auto-accept threshold to 82 **and** require a margin of 15 or more over the runner-up. Otherwise escalate.
   - Remove the Tier 0C "hint counts as found" path.
3. **Stage B:**
   - If 2–40 candidates exist, draw SoM `#ID` badges on a clean, cursor-free 1280 px frame. Ask Flash with thinking off for `{"element_id": k}` and click the centre of box *k*.
   - If there are no candidates (canvas or custom UI), use the Gemini 3.5 Flash built-in computer-use grounding on the clean frame. Then crop a 2.5× zoom region of interest around that point and run it once more for precision.
4. **Verify after click:** compare the region-of-interest diff and the foreground/`ElementFromPoint` before and after, and return that as `screen_changed`.

### Step 5: Tool set for the Live router (about 9 tools)
`click(target, button?, count?, modifiers?)` · `type_text(text, target?, press_enter?, clear_first?)` · `press_keys(keys)` · `scroll(direction, amount?, target?, continuous?)` · `drag(from_target, to_target | path)` · `point_at(target, kind=circle|arrow|note, label?)` · `manage_app(operation, name)` (open focuses the app if it's running, otherwise launches it) · `set_panel_style(...)` · `run_complex_task(goal, app?)`.

Every tool takes a **target description, never raw coordinates**. Coordinates exist only inside the grounder.

### Step 6: QA Gate 8 tests
- No unprompted turns: a window change never calls `send_text_turn` or `send_realtime_input(text=)`.
- Loop guard: an identical second click in the same utterance is blocked; after a new utterance it's allowed.
- Echo: with `voice_replies=false`, nothing is played. With the AEC on, synthetic speaker audio mixed into the mic gets past VAD at less than X%.
- Locator: "YouTube" ignores a 1920×1080 `Pane` named "YouTube - Zen" and picks the leaf `ListItem`. Ambiguous ties escalate to SoM.
- Session: a `GoAway` reconnects with the resumption handle; there's no new session and no repeated action.
- `manage_app(open)` on a running app focuses it and launches nothing.
- Then the full gate in AGENTS.md: `cargo fmt/clippy -D warnings/test`, `ruff`, `mypy --strict`, `pytest`, `--self-check`, and `code-qa-verifier`.

---

## Sources
- [Meet Skydive (OpenAI)](https://openai.com/index/meet-skydive/)
- [What Is OpenAI Skydive? (DataCamp)](https://www.datacamp.com/blog/openai-skydive)
- [Skydive tested early (daily.dev)](https://daily.dev/posts/openai-s-skydive-a-fast-computer-use-agent-tested-early-luzhy90tg)
- [Interesting Engineering on Skydive](https://interestingengineering.com/ai-robotics/openai-skydive-chatgpt-desktop-control)
- [CNBC: OpenAI rolls out Skydive](https://www.cnbc.com/2026/12/14/openai-rolls-out-skydive-lets-users-control-computer-by-talking-to-it.html)
- [Gemini Live API: session management](https://ai.google.dev/gemini-api/docs/live-session)
- [Gemini Live API: capabilities guide](https://ai.google.dev/gemini-api/docs/live-api/capabilities)
- [Gemini Live API: tool use](https://ai.google.dev/gemini-api/docs/live-api/tools)
- [Asynchronous function calling (Vertex)](https://docs.cloud.google.com/gemini-enterprise-agent-platform/models/live-api/asynchronous-function-calling)
- [Introducing computer use in Gemini 3.5 Flash](https://blog.google/innovation-and-ai/models-and-research/gemini-models/introducing-computer-use-gemini-3-5-flash/)
- [Gemini API computer use docs](https://ai.google.dev/gemini-api/docs/computer-use)
- [LiveKit Python APM](https://docs.livekit.io/reference/python/livekit/rtc/apm.html)
- [PyWebRTC Audio](https://strandsagents.com/docs/labs/pywebrtc-audio/)
- [LiveKit AEC delay discussion](https://community.livekit.io/t/server-side-echo-cancellation-on-pstn-audio-advice-delay-limits-and-recommended-config/1789)
