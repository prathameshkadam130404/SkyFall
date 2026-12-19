# Product

<!-- impeccable:product-schema 1 -->

## Platform

windows (native Win32 desktop app; not one of web / ios / android / adaptive)

## Stack

Native Win32 window in Rust, drawn with Direct2D and DirectWrite through the existing `skyfall-overlay` graphics code (`gfx.rs`, Segoe UI Variable). Chosen by the user over a local web page in an Edge window.

## Users

People installing and running SkyFall on their own Windows 11 PC, including people who have never seen it. The owner uses it daily; others set it up on their own machines. First-run setup must work without the terminal and without assuming they know what a Gemini API key, the Claude CLI or a daemon is.

## Product Purpose

SkyFall is a real-time desktop agent for Windows 11. It watches the screen, listens when armed (Ctrl+Space), answers with notes placed beside what it talks about, and operates apps with real mouse and keyboard input. This window exists so nobody has to open a terminal: it walks a new user through setup, starts and stops SkyFall, and holds the handful of settings worth changing. Success: a new user goes from install to a working first command without help, and the owner never opens PowerShell to run SkyFall again.

## Positioning

The agent itself lives on the desktop as an overlay (status capsule at the top of the screen, notes beside targets, marks); this window is only the setup and control room for it. It must never compete with or duplicate the overlay.

## Operating Context

- Opened rarely after setup: to start/stop SkyFall, check that it is running, read what it just did, or change a setting.
- Runs next to whatever app the user is about to control (WhatsApp, Blender, a browser).
- Hotkeys: Ctrl+Space arms/disarms voice and screen sharing; Escape twice kills any action.
- SkyFall needs: a Gemini API key (free tier works with limits; billing unlocks stronger models), optionally the Claude Code CLI signed in (`claude` → `/login`) for hard tasks, a microphone unless typed-only.

## Capabilities and Constraints

- Settings in scope: voice replies on/off, typed-only (mic off), confirmation mode (countdown vs explicit) and countdown length, watch-only mode (guidance only, no desktop control), overlay visible to screen recorders, start SkyFall with Windows, start listening immediately.
- Setup in scope: Gemini key entry (stored in `D:\SKYFALL\.env`, never displayed back in full), Claude sign-in check, microphone check.
- All files stay on `D:\SKYFALL`. The key is never logged.
- Per-monitor DPI v2; must look right at 100–200% scaling and on secondary monitors.

## Brand Commitments

- Name: SkyFall.
- **User-chosen direction (2026-12-18):** minimal, premium, standard settings-panel layout that is easy to navigate. No themed visual world (stations, tickets, posters). Accent colours come only from the status dot: blue `#4F8CFF` (listening / thinking / working), cyan `#22C3E6` (looking), amber `#F5A524` (needs you). Must not copy Skydive. Apple-style refinements approved on top (2026-12-18): inset grouped lists with separators inset to the text, tinted sidebar with filled selection and small icon tiles (dot blue / cyan / grey only), iOS-style switches with a white shadowed knob, raised sliding segmented control, bold large titles with tight tracking.
- Existing overlay language (binding as a sibling, not to be copied blindly): Segoe UI Variable, a small round status dot/capsule at the top of the screen, short motion (140–260 ms fades). The user confirmed the overlay, notes and capsule are correct and must stay as they are.

## Evidence on Hand

No logo or icon exists yet. No testimonials, metrics or user counts; none may be invented.

## Product Principles

1. The overlay is the product; this window is backstage.
2. A newcomer finishes setup without knowing the internals.
3. Never show secrets; show whether they are set.
4. State over decoration: running, listening, stopped, needs attention must be unmistakable.
5. Few settings, each with a plain-language effect.

## Accessibility & Inclusion

Keyboard operable throughout; text contrast WCAG AA; respects Windows dark/light mode and text scaling.
