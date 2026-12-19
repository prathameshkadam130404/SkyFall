# SkyFall Phase 8: Real-time plan

*17 December 2026. Evidence: the 5 min 10 s demo recording (`Videos\2026-12-17 20-31-37.mp4`, recording t ≈ log time − 20:31:37.5), the terminal log from the same run, the Skydive demo video, and `.toolchain/freefall-0.2.0`. Status: proposal, waiting for the user's go-ahead.*

## 1. What the run shows

### Scorecard (22 requests)

| Outcome | Requests |
|---|---|
| Worked | open Zen + YouTube (≈6 s end to end), describe the DUNE video, scroll, minimize, show desktop, open WhatsApp, close WhatsApp, close ChatGPT, focus Zen |
| Failed: target on screen, locator gave up | circle DUNE video (×4), close mini-player (×2), WhatsApp search box (×2), Gmail tab (×2), "New tab" |
| Failed: guard too strict | "Open YouTube" with no browser open (×3), "Go to my Gmail" ("Expose the tab strip…" ×2: Zen hides it) |
| Failed: missing capability | "Arrange the folders", "create a box and type Prathamesh" (point_at and type_text need a focused window, and there is no free text-note tool) |
| Wrong answer | "37 folders" was not counted from any desktop data (a guess from a 960-px frame) |
| Bug | `type_text` failed with an empty error message (×2) |

### Root causes, in order of impact

1. **Grounding always times out.** Every `Locate miss` took 2802–2818 ms. That is the hard `asyncio.timeout(2.8)` in `_resolve_target` (`orchestrator.py:2134`), not a real miss. The DUNE tile, the mini-player ✕ and the WhatsApp search box are all plainly visible in the recording at those moments. The cloud pointing step (Set-of-Mark, then Gemini pointing plus a zoom refine) cannot finish inside 2.8 s, so the budget kills it every time. Then:
   - the miss is cached in `_grounding_misses`, so retries run local-only;
   - the Live model rephrases the target and retries (3–4 × 2.8 s = **10.7 s** of silence before it gives up);
   - the user sees nothing during that time.

   **The disconnect you noticed is literal.** The Live model *does* see the target (it read out "DUNE 3 IN IMAX WITH LASER!", 744 views), but it can only hand a *text description* to a second, slower pipeline, which then fails.
2. **Text replies are paced by audio generation.** The Live session always uses `response_modalities=["AUDIO"]` (`gemini_live.py:642`). Panel text comes from the *output audio transcription*, about one 2–3-word chunk per second ("The video by" … "KDCloudy is" … "titled DUNE" …), even though `voice_replies=false` and the audio is thrown away. A 30-word answer takes about 10 s to appear. We pay for audio output tokens that nobody hears.
3. **Every tool round trip re-bills the whole context.** Input tokens climb from 8.6 k to about 34 k on the main session, with periodic 37–54 k spikes (a fresh full frame plus history). After a blocked or failed tool, the model makes 2–4 unprompted follow-up turns (for example four `Usage` lines after "Open YouTube" and no user speech). `SlidingWindow()` uses the default trigger, so history is almost never trimmed.
4. **The overlay is invisible in recordings and hard to read in use.**
   - The panel and marks are `WDA_EXCLUDEFROMCAPTURE`, so OBS (and any screen share) shows none of SkyFall's UI. That is why this recording has no visuals at all.
   - The panel is corner-anchored (`PanelAnchor` has only six screen-edge positions). Nothing follows the cursor or the target, which is the opposite of Skydive.
5. **Over-strict pre-checks block easy wins.** "No open browser" should launch the default browser. "Expose the tab strip" breaks on Zen and other compact or vertical-tab browsers; Ctrl+L / Ctrl+T works without seeing tabs. `point_at` should not need a focused window to draw on the desktop.
6. **Speech endpointing is uneven.** "First transcript" ranges from 41 ms to 5270 ms (median ≈ 1.5 s). Five utterances took over 2.9 s, and fragments ("Go to" / "Sakshi's chat", "And", "Um") were taken as separate turns.

Measured action latency is fine where nothing is grounded: transcript to tool call is 0.5–1.9 s, and window operations take 100–760 ms. **The slowness is grounding plus audio-paced text, not the native layer.**

## 2. Target architecture

```
mic ──► Live session (TEXT out, LOW media res, 1 FPS change-gated)
          │  tool call carries: verb + target text + the model's own box_2d guess
          ▼
   Fast lane (local, ≤150 ms)
     1. instant grammar (scroll, minimize, open X, press keys, "again") → no model
     2. UIA/OCR search scoped to the model's box_2d ±margin   ◄── NEW: the box is a search hint, not a click point
     3. element_at_point on the box centre, verified by name/role/OCR text
          │ hit → act immediately, show the companion cursor gliding there
          │ miss ↓
   Slow lane (cloud, 2–6 s, VISIBLE "looking…" chip at the cursor)
     4. Gemini grounding on a cursor-free full-res crop around box_2d (not the whole screen)
     5. Set-of-Mark over the full screen only if 4 fails
          ▼
   Executor (Rust) ──► fresh crop of the changed region ──► Live (only if dirty)
```

Key changes:
- **Box-hinted grounding (closes the understand→act gap).** Add `box_2d` (0–1000, y-x order like Gemini's native pointing) to `click`, `point_at`, `type_text` and `scroll`. Locally it narrows UIA and OCR to that region, so the search is about 10× smaller and almost always resolves in under 150 ms. A hint is never clicked blindly: it must be confirmed by a UIA name/role match, an OCR text match, or the slow lane. That keeps the Phase-7 fix for "hint counts as found".
- **Budgets per lane.** Fast lane 150 ms, slow lane 6 s with a visible progress chip and Stop. Remove the shared 2.8 s budget and the local-only retry trap. Cache misses per *screen state* (dirty hash), not per string.
- **Retry policy.** After one slow-lane miss, the tool returns `candidates` (the top 3 with labels and boxes, drawn on screen as numbered tags) so the model or user says "the second one". No blind rephrase loop. `ActionLoopGuard` keys on target *region*, not wording.
- **TEXT modality for the Live session** when `voice_replies=false`, so panel text streams at token speed. If the model refuses TEXT on bidi, fall back to an `AUDIO+transcription` session with a separate fast text answer path. Verify this on `gemini-4-live` first.
- **Instant command grammar** (free-fall's idea, which runs in about 1 ms): scroll, page, tabs, minimize/maximize/close/focus by app name, open site in the default browser, "again", "a little more". These skip the model's tool round trip.
- **Browser navigation** via Ctrl+L (or Ctrl+T) and type URL, verified by the window title or the address-bar OCR. Drop the tab-strip requirement and auto-launch the default browser when none is open.
- **Endpointing.** Merge fragments that arrive within 600 ms. Treat fillers ("um", "and") as non-turns. Start acting on a partial transcript only when the instant grammar fully matches.

## 3. Visual layer (Skydive-style)

Exact measurements come from the Skydive visual study (Section 7). Direction:
- **Cursor-anchored reply bubble.** Replies appear in a rounded, translucent bubble next to the pointer (or next to the target while acting), not in a corner panel. It grows in width up to a maximum, then wraps; long answers scroll or fold to a "more" chip. Several notes can coexist.
- **Companion cursor.** A distinct agent cursor glides (Bezier) to each target *before* the real input fires, with a short label ("Close mini-player"). This is the visible "it understood" moment, and it appears within 150 ms even when grounding then takes longer.
- **Target marks sized to the element.** Use the UIA/OCR bounds (word- or element-level), with a stroke and soft glow, fade in/out, and a TTL. Circles for "show me", rectangles for regions, numbered tags for candidates.
- **Free annotations.** A `note` tool: "create a box and type Prathamesh" draws a text box anywhere, with no focused window needed.
- **Recording visibility switch.** `[overlay] capture_visible = true` drops `WDA_EXCLUDEFROMCAPTURE` so demos and screen shares show SkyFall. The grounding frames still exclude the overlay: they are rendered with the overlay hidden for one frame, or through a capture that filters the overlay HWND.
- **State chip at the cursor.** listening (pulse) · thinking · looking… · acting · needs you.

## 4. Token and cost plan (runtime)

| Change | Expected effect |
|---|---|
| TEXT output instead of AUDIO (when voice is off) | Removes all audio output tokens. Replies appear 3–5× faster. |
| `media_resolution=LOW` for the 1 FPS stream; high-res crops only on demand | About 4× fewer image tokens per frame |
| Send frames only when dirty, and none with a tool response unless the action changed the screen | Removes the 37–54 k spikes |
| `SlidingWindow(target_tokens≈12k)` with `trigger_tokens≈24k` | Caps the per-turn re-bill (today it grows to 34 k+) |
| Instant grammar plus a fast lane that answers inside one tool call | Fewer model round trips per request (today 2–4) |
| No unprompted continuation after a blocked or failed tool: return `needs_user` and end the turn | Removes the 2–4 extra turns after failures |

Target: under 15 k input tokens per turn on average, and under 1 s from end of speech to first visible reaction.

## 5. Build order and who does what (development tokens)

The orchestrator (Opus, this session) owns the contract, the cross-cutting design, the reviews and the final verification. Mechanical work, once the contract is fixed, goes to Sonnet subagents with tight briefs. At most four agents run at once, and they never share files.

| # | Milestone | Owner | Done when |
|---|---|---|---|
| 0 | Initial git commit and tracker update (the repo has no commits yet) | Opus | Clean baseline you can diff against |
| 1 | Contract: `box_2d` on tools, `note` tool, `SetCursorBubble` / `CompanionCursor` / `StateChip` wire messages, `capture_visible` config; Python and Rust proto parity tests | Opus | Spec doc plus proto parity green |
| 2a | Grounding lanes: scoped fast lane, slow-lane crop grounding, per-lane budgets, region-keyed miss cache, candidate fallback | Sonnet (Python) | Replay test: the 11 failed targets from this run's frames resolve; p95 fast lane under 150 ms |
| 2b | Live session: TEXT modality, LOW media res, sliding window, no tool-response frame unless dirty, end the turn on `needs_user` | Sonnet (Python, providers only) | Token test on recorded traffic; first text chunk under 700 ms after turn start |
| 2c | Overlay: cursor bubble with auto-size and wrap, companion cursor glide, marks from bounds, state chip, capture-visible switch | Sonnet (Rust overlay) | Visual snapshot tests (offscreen DIB), clippy clean |
| 2d | Instant grammar, browser navigation without a visible tab strip, endpoint merging, `type_text` error surfacing | Sonnet (Python os_control/audio) | Unit tests for each phrase in this log |
| 3 | Integration plus the open Phase-7 HIGH items (panel click-through during actuation, injected-input filter on the panel, countdown takeover watch, terminal command confirmation) | Opus | Full QA gate green |
| 4 | `code-qa-verifier` review, then a live re-run of this same script by you, with recording | Sonnet review, Opus fixes | Scorecard: at least 20 of 22 requests pass |

Replay harness (part of 2a): frames extracted from this recording at the failed moments become fixtures. Every grounding change is measured against them offline, with no live clicks (AGENTS.md rule 4).

## 6. Questions for you

- **Voice replies.** Stay text-only (fastest, cheapest), or keep spoken replies as an option? This decides whether TEXT modality can be the default.
- **Overlay visibility.** Should the overlay be visible in recordings and screen shares by default?
- **Initial commit.** May I make an initial git commit before Phase 8 starts?

## 7. Skydive visual reference

Source: a frame study of the Skydive demo (full report: `.governor/subagents/skydive_visual_overlay_spec.md`, zoomed frames in `.toolchain/tmp/video_analysis/skydive_zoom/`). The video is edited, so latency cannot be measured from it.

- **Placement.** Answers are "notes" placed in free space *beside the evidence*:
  - examples: right of a YouTube result (02:48), right of a train listing (03:41), inside empty quadrants (01:55);
  - the gap is about 10–20 px, centred on the target row;
  - preference order: right, then left, then below; clamped to the monitor;
  - a note does not follow the cursor once placed, and several can coexist.

  SkyFall rule: anchor to the grounded target if there is one; otherwise near the cursor or the focused window's free area. Never in a screen corner.
- **Style.** Solid black fill, white sans text, no shadow, no tail:
  - one line is a full pill; several lines make a rounded rectangle (radius ≈ min(h/2, 14–18 dp));
  - padding ≈ 0.5 × line pitch;
  - default font ≈ 2.8% of screen height (about 15–16 dp);
  - max width ≈ 27% of screen width (22–30 characters per line), then wrap; no scrolling seen.
- **Growth.** Text streams in word by word:
  - the box starts as a tiny pill, widens along line 1, then adds lines, with the size eased;
  - a small dot trails the text while it streams;
  - "Make it bigger" re-lays the same note in place at about 1.7–2×.
- **Lifetime.** A note fades about 3–5 s after streaming ends.
- **Marks.** No circles or boxes around targets appeared in the sampled frames. Skydive mostly shows rather than circles. SkyFall keeps its marks (you asked for them) but styles them to match: thin, monochrome, and short-lived.
- **Cursor.** Skydive appears to drive the real system arrow (medium confidence), with no coloured second cursor. SkyFall's companion-cursor glide is therefore optional and **off by default**. A 150 ms glide of the real cursor is the "it understood" cue.
- **Status.** A small orb plus a frosted capsule sits **fixed at the top centre** of the display:
  - it shows a label ("Listening", "Working", or the task name such as "Open Varun Mayya's channel") and a round Stop button;
  - it replaces SkyFall's corner panel; typed input is reached by clicking the capsule.

Corrections to Section 3 that follow from this:
- replies anchor to the target or evidence (falling back to the cursor), not strictly at the cursor;
- the status chip is fixed at the top centre;
- the companion cursor is off by default.

## 8. Build status (2026-12-17) and how to test

Built (not committed):
- **Answers as notes.** A new `reply` tool shows the answer at once. Tool arguments arrive as one burst, while the spoken transcript arrives at speech pace. No Live model on this key accepts TEXT output (error 1007 on every model).
- **Note placement.** Notes are black rounded boxes that grow with the text and fade after 4.5 s. Each sits beside the evidence (right, then left, then below) or beside the cursor.
- **Status capsule.** Top-centre: Listening / Thinking / Looking / Acting / Needs you, with a Stop button. The panel opens below it.
- **Grounding lanes.** A `box_2d` hint drives a local UIA/OCR lane (450 ms), then a cropped cloud lane (6 s). The old 2.8 s timeout is gone. When a target is ambiguous, numbered candidates are shown and the user is asked. A hint is never clicked blindly.
- **Grounder quota.** A model that returns 429 sits out for 10 minutes.
- **Browser fallbacks.** With no browser open, `open site` uses the default browser. Tab navigation falls back to Ctrl+T when the tab strip is not readable.
- **Live session cost.** Context compression (trigger 24k, target 12k tokens) and low media resolution.
- **Capture visibility.** `overlay.capture_visible` (default false). Overlay pixels are masked out of frames SkyFall sends to the model.

Gate (after code-qa-verifier review, 0 blockers, 8 findings fixed): clippy clean, 126 cargo tests, ruff, mypy, 265/266 pytest, `--self-check` OK. The status capsule now ticks at 15 Hz while listening (was 60 Hz). The one failure is `test_real_freefall_guide_uses_skyfall_overlay_only`. It refuses to run because agent journals (`.governor/`) sit inside the pinned Freefall checkout; there is no code fault.

Manual test checklist:
1. Run `.\scripts\start_skyfall.ps1` and press Ctrl+Space. The capsule shows "Listening".
2. "What is this video about?" on YouTube: a note appears beside the video within about a second of the model answering, and only one note per answer.
3. "Click the DUNE tile" / "close the mini-player": the capsule shows "Looking", then the click lands. Check the `[Locate]` log for lane and ms.
4. "Point at the search box": a circle plus a note beside it.
5. Clear marks in the panel removes notes and marks. Stop clears everything.
6. To record a demo in OBS, set `overlay.capture_visible = true` in the config.

### 8.1 Live-test fixes (2026-12-17, evening)

- **Claude as planner.** `claude -p` gets its prompt on stdin (the `--tools` flag swallowed it before). Complex tasks run a look → act → check loop (up to 8 rounds of 10 steps); a one-shot `{"steps": [...]}` plan still works. Login problems are reported as "Claude login expired".
- **Blender.** `skyfall_bridge.py` is written into `<blender>/5.3/scripts/startup` when SkyFall starts, so Blender opened afterwards accepts scripts with no console setup. The planner no longer aborts when Blender's title changes.
- **Daemon lanes.** Capture, UIA and window listing run on separate threads; UIA calls time out (1.5 s connect, 2.5 s call). The release daemon must be rebuilt for this to take effect.
- **Approvals.** Say "yes" / "no" (or Ctrl+Space); explicit approvals wait 30 s.
- **Dropped connection.** A non-resumed new Live session gets the last 16 conversation lines; the next 2 requests need an explicit yes for risky actions such as Send.
- **Small fixes.** Leaked "thought" text is hidden; desktop icons get a double click; "this window" / no name means the front window (minimize, maximize, restore, snap, close); one app with several windows (WhatsApp) uses the front or main window; the model is told to open apps with `manage_app open` and never to claim progress that isn't happening.

Manual checks: "minimize this window", "close the current window", "open Blender from the desktop", "make a house in Blender" (after reopening Blender once), WhatsApp "type Sakshi in the search", and say "yes" at a confirmation.
