# SkyFall

A voice assistant for Windows that sees your screen and uses your apps for you. Talk to it the
way you'd talk to someone sitting next to you: "snap this to the left", "fill in this form",
"open the second result", "what does this error mean?". It answers out loud, points at what
it means, and does the clicking and typing while you watch. Move your mouse at any time and it
stops.

**[Download for Windows](../../releases/latest)** · **[Install guide](docs/INSTALL.md)** · [Developer notes](docs/DEVELOPMENT.md)

## What it does

- **Controls windows instantly.** Opening, closing, minimizing, snapping, switching and
  scrolling are handled on your PC in under 0.3 s.
- **Works through apps and websites.** It fills whole forms in one step, follows menus, and
  searches and opens results. It asks before anything that sends, submits, buys or deletes.
- **Reads and explains your screen.** It answers questions about what's showing, and circles,
  underlines or points at things as it talks.
- **Learns.** It remembers how it got things done in each app, so repeat jobs take fewer steps.
- **Leaves your mouse alone where it can.** It clicks through Windows accessibility where
  possible, and its own pointer shows what it's doing.

## Get started

1. Download `SkyFall-<version>-win-x64.zip` from [Releases](../../releases/latest) and unzip it.
2. Run `SkyFall.exe`.
3. Paste a free Gemini API key from https://aistudio.google.com/apikey into Setup.
4. Press **Ctrl+Space** and talk.

The [install guide](docs/INSTALL.md) has the details, the privacy notes and fixes for common
problems.

## How it's built

| Part | Language | Job |
| --- | --- | --- |
| `crates/skyfall-app` | Rust | Tray app, setup window and launcher |
| `crates/skyfall-daemon` | Rust | Screen capture, UI Automation, input, overlay (pointer, marks, panel) |
| `python/skyfall_brain` | Python | Voice session (Gemini Live), task planner, safety policy, learning |

- **How the parts talk.** The brain and the daemon exchange MessagePack messages over
  localhost.
- **Voice.** Speech is streamed to Gemini Live.
- **Multi-step jobs.** These go to a task planner. It reads the numbered list of controls in the
  front window (from Windows UI Automation) and a screenshot, then answers with a batch of steps.

## Build from source

You need Rust (stable), [uv](https://docs.astral.sh/uv/) and Windows 10/11.

```powershell
uv sync                                     # Python environment in .venv
cargo build --release --workspace           # app and daemon
.\target\release\SkyFall.exe                # run from the checkout
.\scripts\build_release.ps1                 # make dist\SkyFall-<version>-win-x64.zip
```

Run the checks with:

```powershell
uv run pytest
cargo test --workspace
```

`python -m skyfall_brain.evals` runs a 30-task test set against a running SkyFall. See
`python/skyfall_brain/evals/runner.py`.

Pushing a tag such as `v0.2.0` makes GitHub Actions build the zip and attach it to a release.
The workflow is `.github/workflows/release.yml`.

## Safety

- **Your mouse wins.** Physical mouse or keyboard input always takes control back.
- **Emergency stop.** Esc twice within a second stops everything.
- **Risky steps wait for you.** Sending, submitting, deleting and paying need your OK.
- **What leaves your PC.** Only your voice and screenshots, sent to Google under your own key,
  while SkyFall is listening.
