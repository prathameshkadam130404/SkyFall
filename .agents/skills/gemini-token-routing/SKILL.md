---
name: gemini-token-routing
description: >-
  Token-optimized Gemini 4 routing and multimodal streaming specification for
  SkyFall: model selection per task tier, media_resolution scaling, dirty-block
  frame gating, VAD-gated audio, and implicit context caching.
---

# Gemini 4 Model Selection & Token Optimization Strategy

## 1. Model Assignment by Cognitive Tier

| Tier | Model ID | When Used | Cost / Quota |
| :--- | :--- | :--- | :--- |
| **Tier 0 (Hot Path, 0 Cloud Tokens)** | Win32 `IUIAutomation` + Local Q4 `GUI-Actor-3B` / `ShowUI-2B` (RTX 4050, `<= 3.5 GB` VRAM) | ~80% of standard UI clicks via OS accessibility tree; local GPU grounding for custom canvases | `$0` (Local) |
| **Tier 1 (Real-Time Stream)** | `gemini-4-live` (WebSocket Multimodal Live API) | Continuous voice interaction (`16 kHz` PCM in, `24 kHz` PCM out) + dirty-gated screen understanding + live tool calling & overlay annotations | Google AI Studio Free Tier |
| **Tier 2 (Fast Gate & Filter)** | `gemini-4-hydrogen` (fallback: `gemini-3.8-flash`) | Tier-2 destructive-action safety verification, UIA JSON element disambiguation, OCR cleanup | Google AI Studio Free Tier |
| **Tier 3 (Deep Planner)** | `gemini-4-carbon` OR ChatGPT Plus (`codex` OAuth) / Claude Pro (`claude` OAuth) | Multi-step workflow decomposition, PowerShell/script generation, recovery after `>= 2` failed grounding attempts | `$0` incremental (existing subscriptions) |

## 2. Four Mechanisms for Minimum Token Burn & Maximum Speed

1. **Perceptual Dirty-Block Frame Gating (`skyfall-capture`):**
   - Never stream unchanged desktop frames. `skyfall-capture` hashes `16x16` luma blocks in Rust and drops frames below the dirty threshold (`default: 0.005` or `0.5%` screen change), capping idle streaming to `<= 0.5 FPS` and bursting to `2-4 FPS` only during active UI transitions or immediately after `SendInput`.
2. **Dynamic `media_resolution` Selection:**
   - `low`: Passive monitoring, window-switch detection, and coarse layout orientation (~75% fewer visual tokens).
   - `medium`: Active multi-step GUI navigation on standard desktop apps.
   - `high` (cropped ROI only): Dense small-font text, spreadsheets, or terminal errors—crop to the active window or `dirty_bbox` before requesting `high`.
3. **UIA-First Over Pixels:**
   - When `skyfall-uia` returns `< 250` structured nodes for the foreground window, send compact minified UIA JSON (`~200-500` tokens) to `gemini-4-hydrogen` rather than full-screen high-res images (`~1,200+` tokens).
4. **Implicit Context Caching (`>= 4,096` Prefix Tokens):**
   - Keep immutable system instructions, tool schemas, Windows shortcut tables, and safety policies at the exact static prefix of non-Live requests so Gemini 4 automatically applies the **95% cached input token discount**.
