# Freefall on Windows with SkyFall

17 December 2026 · [Speech and screen study](SKYDIVE_INTERACTION_STUDY.md) · [Model budget](SKYFALL_MODEL_BUDGET.md) · [Architecture](SKYDIVE_ARCHITECTURE_RESEARCH.md)

The Windows build uses SkyFall’s SkyTag panel and native daemon. Freefall contributes its instant command grammar and, in Guide mode, its actual Python planner. The separate original Windows client is also built for comparison. The [Freefall v0.2.0 release](https://github.com/walidboulanouar/freefall/releases/tag/v0.2.0) describes the Windows MSI as an unsigned preview. No MSI, system service or startup item was installed.

## One Windows session

From PowerShell in D:\SKYFALL run `.\scripts\start_skyfall.ps1`. The launcher loads the D-drive environment. The default connects to Gemini Live. A Gemini key, internet access and the installed Freefall runtime are needed for all three paths. If Freefall is absent, the assistant can still use Live and local commands.

| Request | What SkyFall does |
| --- | --- |
| Type a recognized command such as **circle the search box** | Uses the local controller first. Online mode can also use visual grounding or policy checks. |
| Type **Where is Search?** | Freefall Guide plans marks and an answer. Each question shares a snapshot of the **whole virtual desktop** up to 1280 px wide with Gemini, potentially including previous context for that window. |
| Type another task or press **Ctrl+Space** | While disarmed, a typed Live request sends a current frame and the request. The hotkey starts continuous voice and changed-screen sharing. Press again to disarm when no approval is pending. |

Hide sensitive material on every display before using online mode. The assistant can act on the desktop. Use **-Local** for typed commands without cloud or microphone, **-Guide** for a display-only planner, or **-Live** as an alias for the default. Opening a website still contacts that website.

Run `.\scripts\check_skyfall.ps1` for fast local verification. It runs mocked session regressions, then briefly shows two native pointer targets. It skips the preview if the daemon is running. **-NoPreview** runs only the replay. No key, desktop input or data upload is involved. This quick check does not measure recognition or network delay.

Guide and Live use GEMINI_API_KEY from the project environment or .env. Provider charges and availability depend on the account. Guide shares a frame only on request. It can reuse the frame or inspect a crop in a second model turn. Enable voice.typed_only in [the settings](../config/skyfall.default.toml) to prevent Live from opening the microphone. Disabling spoken replies alone only affects playback. The separate safety.guidance_only setting blocks desktop input in SkyFall’s tools.

**Stop** cancels the current work. It leaves Live armed. Ctrl+Space toggles arming or approves an active prompt. Physical takeover interrupts actuation. Escape twice within one second kills the session. Stopping cannot retract data already sent or undo an action already delivered. Guide aborts its helper on cancellation and drops late replies.

## Try the local panel

1. Type `list windows`. Each observed window has a temporary ID such as `win-2`. IDs expire when the window disappears.
2. Type `Open Zen Browser and search YouTube for Varun Mayya`. The controller checks for a running window first. If needed it requests one launch and waits for a normal window. An owned popup alone cannot stand in for a main window.
3. If two normal windows match, use an ID from the current list. For example, `in win-2, list tabs`, then `in win-2, search YouTube for Varun Mayya`. A selected tab is marked with an asterisk. Expand hidden browser controls if needed.
4. For the short typed query `Varun Maya` inside a YouTube search, the default names list prompts for a spelling. Reply with `Varun Mayya` or `Varun Dhawan` within 20 seconds. The selection keeps the original window scope. A new question, Stop or disarm clears the pending choice. This resolves a limited set of names. A speech recognizer can still confidently return the wrong name.
5. Other examples include `next tab`, `previous tab`, `select tab Maps`, `zoom in`, `scroll down half a page`, `a little more`, `open Notepad` and `circle Refresh`. A repeated scroll expires after 15 seconds, and a change of focus blocks it. The app list is deliberately bounded in [the matcher](../python/skyfall_brain/freefall_instant.py).

Try `Where do I search on this screen?` in Guide. The response can include a pointer, arrow, labeled rectangle and answer near the evidence. Freefall’s text survives in the panel. SkyFall approximates ellipses with bounding boxes and lines with arrows. Freehand drawing and rich macOS cards are incomplete. Guide answers are advisory. A window can change contents without changing title or geometry.

## How the reference shaped the build

| Video evidence | Windows behavior and remaining gap |
| --- | --- |
| [00:41](https://www.youtube.com/watch?v=nZ7w6HxRoNU&t=41s) App launch followed by placement correction | Task revisions invalidate previous work. Window identity includes process, handle and class. Quadrant placement uses monitor work areas. Profile choice and arbitrary display transfer still need testing. |
| [01:55](https://www.youtube.com/watch?v=nZ7w6HxRoNU&t=115s) Two different answers remain on screen | Live can create up to four notes with independent IDs, expiry, resize and dismissal. Note updates cannot erase an approval. Independent background task branches remain future work. |
| [02:18](https://www.youtube.com/watch?v=nZ7w6HxRoNU&t=138s) Maps stays open while YouTube loads beside it | An accessible tab selection and focused location field are required. The adapter submits an encoded search URL and checks the page title and links. It does not reproduce autocomplete or prove the channel opened. A result that lacks evidence stays unconfirmed. |
| [03:41](https://www.youtube.com/watch?v=nZ7w6HxRoNU&t=221s) A small answer grows while the page stays put | Live note size is independent of page zoom. The Guide adapter uses the same placement code for an answer near a source. Guide sessions do not yet edit arbitrary prior drawings in place. |

The earlier [22-case replay](SKYDIVE_REPLAY.html) pairs the supplied recording with command context. The video shows interaction behavior. It cannot establish OpenAI’s private implementation or unedited latency.

## Architecture and provenance

The pinned source is [walidboulanouar/freefall at e9277459](https://github.com/walidboulanouar/freefall/tree/e92774592e0f7502c630040acdf3fe2df6da1872). The [MIT license](../third_party/freefall/LICENSE) covers the adapted [instant grammar](https://github.com/walidboulanouar/freefall/blob/v0.2.0/src/freefall/instant.py). SkyFall converts it into ordinary guarded tool calls. It excludes arbitrary chords, blind pointer clicks and unbounded application names from its instant path. Live supplies audio transcription. The controller handles configured name choices at tool or response boundaries and displays confirmed visual results locally.

The [Guide worker](../scripts/freefall_guide.py) calls Freefall’s [Brain](https://github.com/walidboulanouar/freefall/blob/v0.2.0/src/freefall/brain/loop.py) with the Windows prompt and a display-only command sink. The [adapter](../python/skyfall_brain/providers/freefall_guide.py) checks the checkout, uses the isolated Freefall interpreter and pipes a JPEG in memory. The native panel receives only display items and text. Foreground identity, title and bounds are checked before upload and before rendering. They do not restrict capture to one window. No Guide results become control actions.

SkyFall keeps its Rust capture, accessibility, approvals, physical takeover and overlay. IPC v4 adds the visual pointer, fitted circles and verified UI Automation activation. The [original CLI](https://github.com/walidboulanouar/freefall/blob/v0.2.0/clients/windows/README.md) has a separate protocol, app-private capture and background controls. Its drive refusal remains intact. Those backends are separate from SkyFall’s Live control path. The comparison CLI never needs to run alongside the panel.

## Reproduce the build

The native client is at `target\freefall\release\freefall-windows.exe`. The SkyFall daemon is at `target\release\skyfall-daemon.exe`. Both are built in this workspace. The isolated runtime and checkout are under .toolchain and excluded from Git. On a fresh project checkout prepare SkyFall first, then run the pinned build.

```powershell
Set-Location D:\SKYFALL
. .\scripts\env_d_drive.ps1
uv sync --frozen
cargo build --locked --release -p skyfall-daemon
.\scripts\freefall_windows.ps1 -Build -Verify
```

The build needs Git, uv, the Rust MSVC toolchain and Windows build tools. It uses a separate minimal Rust 1.92.0 under D: because Freefall’s declared 1.85 failed on let chains. The Python environment uses the Windows-compatible pinned dependencies in upstream pyproject.toml. The macOS brain lock contains Apple-only frameworks. Freefall’s CLI test uses a loopback port, synthetic screen and scripted provider. Run `.\scripts\freefall_windows.ps1 -Verify` to repeat without installing. Keep the tagged checkout clean.

## Measurements and acceptance

Automated checks passed on this machine. See [the Windows voice verification](VOICE_CHECK.md) for current results. The upstream client passed **64 library tests and one brain integration**. Its fake CLI handled zoom, half-page scroll and next tab. Static review gates 9 and 10 passed after fixes.

Two release-daemon checks used a blank JPEG and a scripted Freefall provider. The actual planner rejected a click and app launch, returned an answer and visual marks, and the native daemon responded to a subsequent ping. Controller times were 261 and 248 ms. These are synthetic IPC observations. They omit network latency, model generation and real user input. These synthetic checks make no model calls. The separate spoken tests used Gemini Live.

| Local operation | First sample (ms) | Median of 12 warm samples (ms) | Warm maximum (ms) |
| --- | ---: | ---: | ---: |
| IPC ping | 0.19 | 0.13 | 0.18 |
| Window list | 0.74 | 0.33 | 0.52 |
| Point hit test | 10.87 | 2.02 | 2.46 |
| Foreground accessibility scan | 124.02 | 118.57 | 120.21 |
| 960 px live frame | 124.48 | 120.35 | 128.38 |
| Native clean frame | 132.08 | 126.99 | 129.47 |

The controller removed the fixed post-action wait and caps shared Live video at one changed frame per second. Target checks can still require several accessibility scans. The benchmark measures individual operations. It cannot establish an end-to-end speedup.

**Token routing.** Local commands use zero model calls in Local mode. Guide defaults to the configured fast model, one desktop snapshot and at most two planner turns requesting 480 output tokens each. This setting does not cap input, internal reasoning or retries. Guide records final-turn input and output counts when returned. Live keeps a bounded history of provider-reported usage counters including modalities when available. These samples are incomplete for per-task billing. The deeper planner remains for complex Live workflows. No measured cloud savings or quality comparison is claimed.

**Live verification.** See [voice timings and post-command screenshots](VOICE_CHECK.md). The tested Zen startup had a full blank window and an independent Little Zen window. The main workspace received Ctrl+L, followed by the encoded YouTube results URL only after confirming the focused browser field. For existing tabs, Zen may create a new tab only after Enter. Compact Mode, multiple profiles, physical microphone noise and other display layouts still need broader coverage.
