# Phase 7 verification and operator checks

16 December 2026 · Gate 8 passed with fixes · Operator acceptance failed on the Zen and YouTube workflow

This updates the [handover](PHASE7_HANDOVER.md) and [build spec](PHASE7_BUILD_SPEC.md). See the [speech and screen study](SKYDIVE_INTERACTION_STUDY.md) and [architecture plan](SKYDIVE_ARCHITECTURE_RESEARCH.md) for the follow-up. The reported small-window selection, missed search and name confusion remain open under ERR-015. The repository had no initial commit when work resumed. The prior handover describes an earlier checkout.

## What changed

| Area | Verified behavior and implementation |
| --- | --- |
| SkyTag | Reject covered input targets natively, filter synthetic panel commands, restore the prior app after submit and retain the user's position during a DPI change mid-drag. Both SkyFall window classes are excluded from UIA enumeration. |
| Physical controls | A per-client mouse watch covers countdowns and is released on completion, cancellation or disconnect. The client waits for an ordered ping reply before starting the timer. Slow movement accumulates against an anchor. Held hotkeys no longer repeat. Lagged broadcast receivers keep listening. |
| Input ownership | Native actuation is serialized. Stop, takeover, hotkey and disconnect invalidate queued input. SkyFall releases its own held buttons. Focus checks reject stale windows. A new user request is required after panel Stop. |
| Policy | Terminal text and chords go through the shell rules. Submission, newline and paste can require explicit approval even for otherwise ordinary text. Focus changes invalidate keyboard approval. Blender setup and generated or revised scripts require separate review. Declining a step blocks it. |
| Live orchestration | A shared lock orders mutating calls across batches. A failed sibling cancels outstanding work. Read-only responses can still complete first. Socket rotation keeps safety interrupts available during the grace period. Resumption handles stay with the issuing model. |
| IPC v2 | Both peers require version 2. UIA snapshots echo a request ID so late replies are ignored. The takeover watch, explicit resume and connection-loss handling are wired through. The point hit-test reports the root owner separately from the node's root window. |
| Capture and matching | Native grounding has independent dirty history. Live and post-action frames share a content revision and use cursor-free dirty detection. Scoped clicks must land inside the requested foreground window. Ambiguous local results go to numbered candidates, then pointing and crop refinement. Invalid points and negative refinements cannot become clicks. |
| Audio | Capture is gated at acquisition and during upload. Disarm clears queued microphone audio and partial batches. Voice replies use the playback drain time, device latency and echo tail. Text replies remain the default. |

Action speed, the nine-tool planner prompt, audio configuration, the grounding order and the root-owner contract were already present in the checkout. The review confirmed them. The current action-speed setting affects glides, drag timing and scrolling. Full typing cadence parity is a follow-up.

## Automated verification

- Rust formatting and strict workspace Clippy passed. All 65 Rust tests passed.
- Ruff lint and formatting passed. Strict mypy passed on 37 files. All 137 Python tests passed, including the release daemon loopback. Desktop actuation was mocked.
- The release diagnostic verified DXGI capture at 1920 × 1200, 125% scaling, 960 × 600 downscaling and capture exclusion. It read 271 foreground UIA nodes in 119 ms.
- The Python self-check connected to the release daemon, read 500 UIA nodes and completed the Gemini Live handshake with nine tools. This checks connectivity and tool registration. It does not test a conversation.
- The independent code-qa-verifier rechecked four high-priority findings after correction and reviewed the release launcher, grounding and audio changes. Windows asyncio required the ordinary desktop environment because the sandbox blocked local socket-pair creation.

### Local timings

Each row is one initial call followed by 12 warm samples per profile on this desktop. Values are milliseconds. Runs were sequential, with normal desktop changes between them. They include local IPC and omit cloud inference, network latency and physical actuation.

| Operation | Debug median | Release median | Release maximum |
| --- | ---: | ---: | ---: |
| Ping | 0.18 | 0.14 | 0.19 |
| Window list | 0.68 | 0.48 | 0.66 |
| 960 px Live frame | 709.51 | 41.24 | 48.96 |
| Native clean frame | 519.55 | 44.71 | 45.28 |
| UIA point query | 2.55 | 1.79 | 2.31 |
| Foreground UIA snapshot | 131.45 | 110.60 | 114.67 |

Reproduce with the same app foregrounded. The benchmark starts an isolated daemon and prints timing aggregates only.

```powershell
. D:\SKYFALL\scripts\env_d_drive.ps1
Set-Location D:\SKYFALL
cargo build -p skyfall-daemon
uv run python ops/benchmark_local.py --profile debug
cargo build --release -p skyfall-daemon
uv run python ops/benchmark_local.py --profile release
```

## Operator acceptance

Use a disposable document and a non-sensitive desktop. The live session streams screen content and microphone audio to the configured provider once armed. Submitting panel text also arms it. Run the launcher from the same D-drive environment as above.

```powershell
uv run python -m skyfall_brain --spawn-daemon
```

1. Confirm the launcher reports release. Drag SkyTag between displays with different scaling. Verify the panel stays under the pointer and the edit control accepts physical typing.
2. Type a request to enlarge the text and press Enter. Verify one response, restored app focus and no extra turn when switching windows.
3. Ask for a circle around a visible button without moving the pointer. Clear marks. Cover that button with SkyTag and verify an attempted click is refused. Move the panel aside and try a harmless navigation action once.
4. Use a harmless test control labeled Send in a mock page with no network handler. During review, move the mouse beyond the configured deadzone. Verify cancellation and deliberate re-arm. Repeat using Stop and double Escape within one second. Stop should leave the session armed. Double Escape should terminate it.
5. Verify microphone disarm, continuous-scroll cancellation and voice echo behavior in the actual speaker setup. Record any repeat, wrong target, missed interrupt or unwanted playback.

### Remaining limits

The half-duplex gate suppresses microphone upload while speaking. Full acoustic echo cancellation would require a separate dependency decision. Disabling the HUD still hides typed input and forces explicit approval. The UIA depth setting bounds the fallback walk. The foreground bulk query can still traverse a large subtree before the returned node cap applies. Physical acceptance, mixed-DPI accuracy and end-to-end interaction latency are unverified.
