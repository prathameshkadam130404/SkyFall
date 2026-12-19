# SkyFall Windows interaction report

17 December 2026 · [Reference footage and commands](SKYDIVE_INTERACTION_STUDY.md) · [Previous Live measurements](VOICE_CHECK.md) · [Model and cost study](SKYFALL_MODEL_BUDGET.md)

## What changed

The Windows client sends microphone audio to Gemini Live in 20 ms packets. A separate queue receives 10 ms blocks and detects speech onset. An optional CPU decoder can start drawing before a cloud tool arrives. If audio is lost the preview discards incomplete context. A preview can mark the screen but cannot run input, create or edit notes, or switch apps. Disarming clears queued audio. Live still receives audio and screen context when armed. Local previews do not make Live offline or reduce its per-second audio charges.

Short display commands use local accessibility data. The active window, title and bounds are checked again before a preview appears. “Circle that” re-resolves a recent named target in the same window. For richer tasks the existing Live model handles conversation and tools, Guide handles explanations, and the existing visual resolver handles uncertain targets. The local decoder uses no model API tokens. There is no measured post-change reduction in cloud token cost or cloud reply latency yet.

A native overlay draws the pointer and ink at physical desktop coordinates. Each stroke progresses by distance on a 16 ms timer with a 110–340 ms animation budget. Offline geometry covers negative desktop coordinates and pen lifts. The compact panel expands for typing, confirmations and longer replies. Short tags use dark rounded backgrounds, longer reading notes use a light card. A click on the status text opens the editor. The left orb is a drag handle. The right stop button remains available.

| Try saying or typing | Intended result |
| --- | --- |
| Draw a blue star | Trace the star inside the foreground window. |
| Draw a heart around Search | Resolve Search and fit the shape to that control. |
| Underline Review agenda | Trace below the named control. |
| Draw brackets around the search box | Lift the pen between sides. |
| What is written on the screen? | Show the first confirmed visible static label. For a broader interpretation use Guide. |
| Resize this window to the right half of the screen | Snap the foreground app and read back its placement. |
| Play video OpenAI Just Showed Me a Real-Life JARVIS | Find one matching visible YouTube title and request accessibility activation. Playback is unconfirmed. |

Custom drawings use point_at with kind ink. The strokes field contains up to 12 lists of coordinate pairs with at most 256 points in total. The coordinate range is 0–1000 inside the target area. The screen target uses the active window with an inset. These shapes stay on the overlay. Drawing into an application still uses the separate canvas tool.

## What the combined run showed

The following captures predate the final animated ink, new note styling and title-parent fixes. SkyFall excludes its overlay from system screenshots. A diagnostic build recorded the overlay buffer and the captured application from the same command. The linked images combine those layers. They show the app and annotations only. The user’s screen recorder may also omit capture-excluded windows.

| Command | Result | Time |
| --- | --- | --- |
| [Circle the YouTube search box](verification/win-voice-circle.jpg) | Recorded synthetic speech fed in real time to the production audio callback in isolated Zen. The red ellipse covers the correct search field. | First energy at 110 ms, hearing status dispatched at 122 ms, first overlay presentation at 2,186 ms from clip start. |
| [Play the named video](verification/win-video-link.jpg) | The pointer reached the title. The nested title control failed identity verification. No physical click followed. | Blocked after 99 ms. |
| [Snap right](verification/win-snap.jpg) | A disposable Windows Forms app moved from 780 × 490 to 960 × 1140 at x=960. | 12 ms |
| [Circle Review agenda](verification/win-agenda.jpg) | The correct button was marked. | 20 ms |
| [Read the screen](verification/win-readback.jpg) | The bubble reproduced “The design review begins at 3 PM.” Its placement covered part of the adjacent button. The final build moves the note to the right when there is room. | 26 ms |

Only the first command used recorded audio. Other rows measure local command parsing and dispatch from text including the foreground check. They exclude recognition, final paint and animation. No direct microphone or network latency is inferred. The physical pointer position matched before and after. An earlier scoped check also confirmed the [arrow on Search](verification/win-arrow.jpg) and a [changed scroll position](verification/win-wheel.jpg) with a 33 ms dispatch. The check used a directly launched YouTube results page in Little Zen. It did not test opening a main Zen tab or a fresh voice search.

The follow-up fix permits climbing from title text or a group to a containing, enabled hyperlink with the identical name. The candidate must belong to a single visible YouTube document and sit within the window bounds. PID, owner, role and bounds comparisons still apply. This change passed static review. Playback still needs evidence that the player clock advances. The final overlay changes have build and offline checks only.

## Why the architecture changed

[DeskDive speech code](https://github.com/lymvista/DeskDive/blob/fb6b50b8513f6c109d0523ce69429b7c7c8104f4/src/control/owner/dialogue.rs) tracks noise in 160-sample windows. I ran its 16 isolated Rust onset tests successfully. Its 4,800-sample onset criterion would delay immediate UI feedback. [DeskDive Windows input](https://github.com/lymvista/DeskDive/blob/fb6b50b8513f6c109d0523ce69429b7c7c8104f4/src/desktop/win32/input.rs) still uses the physical cursor. This review did not validate its whole executable.

[Freefall’s Windows input source](https://github.com/walidboulanouar/freefall/blob/e92774592e0f7502c630040acdf3fe2df6da1872/clients/windows/src/win/input.rs) informed targeted wheel delivery. SkyFall checks the foreground root, process and child at the hit point. A posted message does not guarantee the app consumed it. Unsupported controls, drags and canvas tools can still require the system mouse.

[LocalDive speech code](https://github.com/EschatiaLabs/localdive/blob/2b671e44d0fc857ce9d7d6db547f62b660780bf5/src/localdive/voice/stt.py) illustrates the cost of decoding a growing buffer with offline recognition. SkyFall uses streaming [Vosk small US English](https://alphacephei.com/vosk/models) for local preview and [Gemini Live activity detection](https://ai.google.dev/gemini-api/docs/live-guide) with a 220 ms end-of-utterance silence setting. Fast visual feedback and complete spoken reasoning have different latency budgets. The current measurements do not establish universal 10–20 ms response times.
