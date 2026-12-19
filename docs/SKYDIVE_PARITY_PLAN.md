# SkyFall interaction design backlog

16 December 2026 · [Phase 7 results](PHASE7_COMPLETION.md)

**The [architecture decision](SKYDIVE_ARCHITECTURE_RESEARCH.md) supersedes the original ordering.** Start with the shared controller and effect verification across applications. The sections below retain the original visual observations and UI acceptance details. See the [speech and screen study](SKYDIVE_INTERACTION_STUDY.md) for the later review with narration and the [model budget](SKYFALL_MODEL_BUDGET.md) for provider comparisons.

**Keep control of the session in one small, predictable place. Put answers beside the work.** At [01:55](https://www.youtube.com/watch?v=nZ7w6HxRoNU&t=115s), a compact control stays at the top center while two distinct black notes sit over the right half of a four-window desktop. The user can still read the route and weather on the left. SkyFall currently puts status, transcript, input, buttons and replies together in a panel with a baseline width of 440 DIPs. Splitting those jobs is the highest-value visible change.

## How to get Skydive

OpenAI currently offers Skydive through the ChatGPT Mac desktop app on macOS 26 or later. Pro 100, 200 and 500 qualify outside the EEA, UK and Switzerland. Business Premium qualifies wherever ChatGPT is offered. Plus and Business Standard do not include it. Upgrading on Windows alone will not enable it. [OpenAI setup and eligibility](https://help.openai.com/en/articles/20001745-using-skydive-on-your-mac)

On an eligible Mac, update and reopen ChatGPT, choose Skydive beside the profile in the sidebar, grant screen and interaction permissions, then select a shortcut. Microphone access is optional. Background listening uses allowance. Mute it when typing. Stop ends the task, while the close control minimizes the interface. [OpenAI usage and controls](https://help.openai.com/en/articles/20001745-using-skydive-on-your-mac)

OpenAI describes a continuous audiovisual session that spans multiple actions. The public guides reviewed expose [Realtime voice sessions and tools](https://developers.openai.com/api/docs/guides/realtime) and [computer-use actions with an application-provided driver](https://developers.openai.com/api/docs/guides/tools-computer-use). I found no documented public endpoint that activates the complete Skydive product on Windows. Retain the current provider while measuring the native and interaction changes. A provider experiment should have its own usage budget and replay tests. [OpenAI product architecture and availability](https://openai.com/index/meet-skydive/)

## Evidence from Varun Mayya's demonstration

I inspected sampled frames of the supplied 19:15.32 MP4 at 1280 × 720, 25 fps, including full-size settings and tiled-desktop frames. Links point to the corresponding [YouTube demonstration](https://www.youtube.com/watch?v=nZ7w6HxRoNU). The presenter's inset and subtitles below the captured Mac desktop were excluded from the interface analysis. Editing cuts make elapsed demo time unsuitable for model latency measurements. These observations describe visible states. They do not establish which internal tool made a change.

| Video time | Visible evidence | SkyFall requirement |
| --- | --- | --- |
| [00:48–01:41](https://www.youtube.com/watch?v=nZ7w6HxRoNU&t=48s) | A Chrome menu, a maximized browser and then a 2 × 2 arrangement. Maps and weather update separately. A verification challenge remains in a third window. | Track individual windows, including several windows from the same app. Add four-way placement and check each final rectangle. |
| [01:55](https://www.youtube.com/watch?v=nZ7w6HxRoNU&t=115s) | A large white-on-black weather summary and a separate human-check request coexist. Each has rounded corners, with the small top control still visible. | Give notes separate identities, wrap them independently and keep human verification under user control. |
| [03:44](https://www.youtube.com/watch?v=nZ7w6HxRoNU&t=224s) | A short two-line answer sits alongside train search results. | Keep the source row readable and associate answers with the relevant window. |
| [04:14–05:01](https://www.youtube.com/watch?v=nZ7w6HxRoNU&t=254s) | Photo Booth is visible over a canvas. A small conversational note changes into a much larger single-word cue. | Make size and lifetime per-note properties. Screen visibility of a camera app does not establish direct camera access. |
| [08:49–10:58](https://www.youtube.com/watch?v=nZ7w6HxRoNU&t=529s) | A generated asset and Photoshop share the screen. A font menu, save sheet, nested color chooser and later a selected cape layer appear. | Treat dialogs as separate targets, re-check focus after each transition and verify the selected layer before moving an asset. |
| [13:51–15:22](https://www.youtube.com/watch?v=nZ7w6HxRoNU&t=831s) | Resolve shows a processing dialog, many small cuts, then a zoomed timeline with a different visible video track. | Wait for processing to finish, identify track state, zoom before precision edits and check the result before continuing. |
| [16:15–16:44](https://www.youtube.com/watch?v=nZ7w6HxRoNU&t=975s) | Settings show a shortcut conflict, custom instructions, model speed, mouse speed, focus behavior and memory reset. At 16:25 model choices are Default and Fastest. At 16:40 mouse choices are Deliberate, Balanced and Fast. | Keep inference policy separate from input timing. Make microphone state, focus behavior and reset semantics explicit. |
| [16:48–16:52](https://www.youtube.com/watch?v=nZ7w6HxRoNU&t=1008s) | Meet expands while the small top control changes from Listening to Working and retains its stop affordance. | Keep Stop reachable across window changes. Truncate task text without shifting the control. |

The documented hover-to-dismiss control for drawings, voice/typing switch and review pauses come from [OpenAI's help page](https://help.openai.com/en/articles/20001745-using-skydive-on-your-mac) and [launch article](https://openai.com/index/meet-skydive/). The sampled footage did not establish their exact timing or animation.

## Design details and acceptance tests

### 1. Compact SkyTag and independent notes

Use the existing panel thread and annotation renderer. Add collapsed, composing and review layouts in `panel_layout.rs`. Keep a visible status, mic state and physical Stop in the compact layout. Expand on deliberate typing or review. Preserve the draft, previous foreground app and monitor anchor. Keep the existing transcript available on demand.

Extend the Rust and Python overlay contract with add/update/remove by note ID, an optional window and target rectangle, and per-note style and expiry. Prefer empty space beside the anchor. Score candidate positions against other notes, the active edit field, taskbar and SkyTag. Clip to the monitor work area. Keep note bodies click-through and capture-excluded. Only a visible dismiss affordance accepts physical input. Clear marks removes all notes.

**Acceptance** — Reproduce the 01:55 arrangement in a synthetic four-window fixture. Two notes remain visible without covering the verification control. Closing one leaves the other intact. Reposition at 100%, 125%, 150% and 200% DPI, including negative origins. Verify input cannot trigger panel or note commands.

### 2. Give the user separate control over listening and acting

Add a persistent mic mute and a typed-only start option. Sending text while muted must leave capture disabled. Distinguish mute, stop task, minimize, disarm and quit. Offer a guidance-only mode that prohibits input, app launch and scripts. Detect shortcut conflicts. Keep SkyFall's stronger double-Escape termination and explicit re-arm after takeover. Provide a task review showing destination and proposed change, including a readable script preview when relevant.

**Acceptance** — No microphone bytes during typed-only use, across reconnect or after Stop while muted. Guidance-only sends zero input requests. A mid-task correction cancels obsolete steps. User takeover stays latched until explicit re-arm.

### 3. Verify desktop state before the next step

Add quadrant placement using monitor work areas and stable window handles. Extend focus checks to modal owners. Correlate late frame, OCR and window-list replies as already done for UIA. Track a target-region change and relevant UIA state separately from unrelated desktop motion. Wait for a meaningful state transition with a deadline. On ambiguity, re-observe once and ask for help. Never retry a completed send, deletion or purchase automatically.

**Acceptance** — Replay the tiled desktop, a blocked page, an unrelated animated window and a delayed modal. A blocked page requests human attention once. No blind second click follows a delayed render. Record request-to-first-feedback, grounding, native input and verification times separately, reporting median and p95 across at least 30 trials.

### 4. Test creative work on disposable projects

Start with a layered document and a copy of a short timeline. Use application-specific readback where available. Require observable preconditions for dragging, selecting layers or changing track visibility. Pause after a dialog or user correction. Keep generated scripts behind review. Compare mixed-language commands using the same target descriptions and expected outcomes.

**Acceptance** — Move a selected layer behind a subject and verify the order. Zoom a test timeline, select the intended track and verify the playhead. Preserve originals. Demonstrate recovery after a wrong selection without repeating the last edit.

### 5. Evaluate provider changes only after the baseline is repeatable

Keep local policy enforcement and compare the existing nine tools against intent-level operations. Compare the current Live adapter with an optional Realtime adapter on the same recorded scenarios. Count successful tasks, wrong targets, interruptions, duplicate actions, billed use and latency. Keep secrets and raw desktop captures out of telemetry. A full-duplex echo-cancellation dependency needs its own evaluation and approval.

Run the existing Gate 8 checks after each milestone. Automated tests use mocked input. Human-operated checks belong in a disposable workspace.
