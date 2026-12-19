# Agent-owned cursor, background input on Windows 11, and OpenSky-style local fast path

Research date: 2026-12-19. 16 web lookups. Primary sources preferred; vendor claims and secondhand reports are labeled. Facts in the Inferences sections are engineering judgement or general Win32 knowledge that I did not re-verify against a source this session.

---

## Q0. How do Skydive and other agents let the user keep the mouse? (objective a)

### Takeaway
No shipping agent has a general way to click in the background on Windows. What works is: (1) prefer semantic actions (UIA patterns, app APIs, MCP connectors) that need no pointer; (2) draw a separate *visual* agent cursor; (3) fall back to the real input path (foreground + SendInput) for apps that need it, or (4) run the agent in a separate session (RDP-loopback PiP / Agent Workspace) so the two sets of input never compete. Cua Driver and OpenSky use (1)+(2)+(3). UFO² and Windows Agent Workspace use (4).

### Cited Findings
- **OpenSky (Electron, MIT):** "On Mac and Windows, Opensky shows its own blue pointer, and moving your mouse doesn't stop it." "For supported buttons, it can perform a requested click without moving your mouse." Typing pauses or stops it ("Typing does, and so does Stop"). Esc stops a task, and Esc again within a second hides the bar. It "checks the active window locally first" and can point without sending a new screenshot. Linux uses xdotool on X11, a portal on GNOME Wayland, and Hyprland/niri/Sway backends. — [OpenSky README](https://github.com/saadkamal/opensky)
  - The README does **not** describe how it clicks (accessibility invoke vs. borrowing the mouse). The phrase "borrows the mouse for a few hundredths of a second then puts it back" comes from the coordinator's brief and is not in the README text I fetched, so treat it as unverified.
- **OpenAI Skydive on Windows:** shipped in the ChatGPT Windows app on **Dec 18, 2026**, four days after the Mac launch. It requires Windows 10 2004+. It "clicks and types through your apps while you watch", and a setting slows mouse movement so you can follow it. Moving the mouse or typing in another app can pause it, but "some actions may continue". Stop is Esc twice within 1 s. It sees live video of the whole screen. On OSWorld 2.1 with the same model, Skydive took ~2 min/task vs ~11 min for Computer Use, with similar accuracy. — [ContextBolt summary of OpenAI pages, read 2026-12-18](https://contextbolt.com/blog/chatgpt-skydive-windows/) (vendor blog quoting OpenAI; primary OpenAI page not fetched)
  - Whether Skydive draws a separate agent cursor on **Windows** is not documented there. DataCamp and an ayautomate teardown describe a separate Skydive cursor on **Mac**. — [DataCamp](https://www.datacamp.com/blog/openai-skydive), [ayautomate](https://www.ayautomate.com/blog/openai-skydive) (secondary)
  - Conflict: one search summary said Skydive was Mac-only with Windows "soon". ContextBolt's Dec 18, 2026 update says the Windows app is live. The newer source is more likely correct.
- **OpenAI Computer Use (ChatGPT/Codex) on Windows:** OpenAI's docs say to "expect ChatGPT to move the pointer, type, and take over the foreground while the task runs". It "can't work in the background", and OpenAI suggests a Windows VM if you want your desktop back. — [ContextBolt quoting OpenAI docs](https://contextbolt.com/blog/chatgpt-skydive-windows/). Codex Computer Use got Windows support on May 29, 2026. — [WindowsForum](https://windowsforum.com/threads/openai-codex-computer-use-brings-agent-control-to-windows-desktop.421107/) (forum, secondary)
- **Anthropic computer use:** a screenshot→model→action loop run in an environment the developer controls. The docs recommend "a dedicated virtual machine or container with minimal privileges". The reference implementation is a Docker container with a virtual display. The docs warn that latency "may be too slow compared to regular human-directed computer actions". The current toolset `computer_toolset_20260801` exposes 17 member tools, including zoom. — [Anthropic computer use docs](https://platform.claude.com/docs/en/agents-and-tools/tool-use/computer-use-tool) (via search snippet). There is no agent-cursor or background-input concept: the developer's harness decides.
- **Microsoft UFO² "Picture-in-Picture":** built on "Windows' native Remote Desktop Protocol loopback, which creates a separate virtual session on the same machine". Input is isolated through "separate input queues and device contexts". Cross-session IPC uses Named Pipes with per-session credentials. **The paper gives no PiP latency or overhead numbers.** — [UFO² paper, arXiv 2504.14603v2](https://arxiv.org/html/2504.14603v2); [UFO docs](https://microsoft.github.io/UFO/ufo2/overview). An older Gitee mirror and Product Hunt listed PiP as "coming soon". The paper and current docs say it is implemented.
- **Windows 11 Agent Workspace / Copilot Actions:** each agent runs under its own **agent account** in a **separate Windows session with its own desktop**, "in the background while you continue to use your device". It is off by default (Settings > System > AI components > Agent tools > Experimental agentic features). In preview it can reach the known folders (Documents, Downloads, Desktop, Pictures). Copilot Actions began rolling out to Insiders around Nov 17, 2025. — [Microsoft Support: Experimental agentic features](https://support.microsoft.com/en-us/windows/ai/ai-features/experimental-agentic-features); [Windows blog, Oct 16 2025](https://blogs.windows.com/windowsexperience/2025/10/16/securing-ai-agents-on-windows/). Learn's security book now groups this under "Agent identity", "Agent governance" and "Microsoft Execution Containers (MXC)" (page updated 2025-12-15). — [Learn: Application and agent security](https://learn.microsoft.com/en-us/windows/security/book/operating-system-agentic-security)
- **Cua Driver (trycua/cua):** the default `background` dispatch uses UIA + PostMessage, and the driver "will refuse to steal the user's foreground silently". If a target drops PostMessage clicks it returns `background_unavailable`, and the caller may opt into `dispatch:"foreground"` (SendInput) for that one action. It draws a synthetic per-agent cursor (`cursor_id`) as a "visual trace, separate from the action". — [Cua blog: Inside Windows computer use](https://cua.ai/blog/inside-windows-computer-use). Cua calls it "background-first, not background-at-any-cost". — [trycua/cua](https://github.com/trycua/cua)
  - Conflict: a DEV/gentic.news write-up says Cua on Windows uses Desktop Duplication + **SendInput** and runs as a system service. — [DEV](https://dev.to/gentic_news/cua-driver-brings-background-computer-use-to-windows-35pf). Cua's own blog says UIA/PostMessage by default and a daemon in the **interactive** session, because Session 0 sees no desktop. Prefer Cua's primary blog. The DEV piece also carries Cua's unbenchmarked claim of "sub-second latency".
- Manus and Perplexity Comet: I found no primary source on their Windows desktop cursor mechanics. Comet is a browser, so it acts inside its own Chromium (DOM/CDP) rather than on OS input. That last point is an inference and was not checked this session.

### Inferences
- SkyFall should copy the Cua/OpenSky **ladder**: UIA pattern → app API/MCP connector → PostMessage (for whitelisted window classes only) → brief foreground SendInput with cursor save/restore, with the visual cursor drawn in every case. A heavier "PiP/Agent Workspace" mode is an option for long unattended tasks, but it cannot act on apps the user already has open in their own session.
- The ~5× Skydive speedup over Computer Use (2 min vs 11 min) is consistent with live video and a persistent session replacing a per-step screenshot round trip. It supports SkyFall's streaming design over a screenshot loop.

### Gaps
- No primary OpenAI doc confirms how Skydive-Windows dispatches clicks (agent cursor vs real cursor). ContextBolt only says it moves visibly.
- OpenSky's click internals on Windows were not verified. Reading `app/` source would settle it.
- No latency figures for UFO² PiP or Agent Workspace session startup or per-action cost.

---

## Q1. Which UIA patterns cover which clicks, and what fails?

### Takeaway
UIA patterns (Invoke, Toggle, Value, RangeValue, ExpandCollapse, SelectionItem, Scroll, Text, plus LegacyIAccessible/MSAA DoDefaultAction) handle standard controls in Win32, WPF, WinUI and Office. They fail on custom-drawn canvases (Blender, DaVinci, games, WebGL, video) and on apps with poor accessibility (LibreOffice is cited). No published source gives a per-app "% of clicks" figure. The nearest proxy is UFO²'s result that **>62% of its baseline failures were control-detection failures** tied to weak UIA coverage.

### Cited Findings
- Cua Driver tries UIA patterns in this order: **Invoke, Toggle, Value, RangeValue, ExpandCollapse**. For pixel clicks it runs a UIA hit-test and uses the invoke action if the deepest control has one. "Canvas, video, WebGL, or custom-rendered areas fall through to Win32 input." — [Cua blog](https://cua.ai/blog/inside-windows-computer-use)
- VCL/SAL apps (LibreOffice) hang on UIA subtree cache calls, so Cua uses **MSAA via oleacc.dll**, which keeps roles like `ROLE_SYSTEM_BUTTONDROPDOWN` so split-button dropdown halves can be clicked. For some CoreWindow/UWP apps, `ElementFromHandle` returns an empty wrapper, so Cua walks from the desktop root and filters by PID. Use **UIA cache requests** to avoid cross-process round trips. — [Cua blog](https://cua.ai/blog/inside-windows-computer-use)
- UFO²: more than 62% of UFO2-base failures on WindowsAgentArena were control-detection failures, attributed to apps like LibreOffice that "do not strictly adhere to accessibility standards". Hybrid UIA + OmniParser-v2 vision (YOLO-v8 + Florence-2 0.23B; detections with IoU > 10% vs a UIA control are dropped) recovered 9.9% (WAA) and 25.0% (OSWorld-W) of controls. 27.9% / 56.7% of OmniParser detections overlapped UIA and were dropped. — [UFO² paper](https://arxiv.org/html/2504.14603v2)
- UFO² puppeteer prefers native APIs over GUI actions "for reliability and atomicity". With o1, GUI+API raised SR from 16.3% to 24.5% and cut steps by 58.5% (16.0→6.6). — [UFO² paper](https://arxiv.org/html/2504.14603v2)
- UFO² success (Table 1): Operator 20.8% WAA / 14.3% OSWorld-W. UFO² GPT-4o 27.9% / 28.6%. UFO² o1 30.5% / 32.7%. — [UFO² paper](https://arxiv.org/html/2504.14603v2)
- **Chromium:** "Chromium implements the UI Automation provider APIs". The doc emphasizes TextPattern, which Narrator relies on heavily. The doc revision fetched still calls it "under development" and enabled with `--enable-features=UiaProvider`. — [Chromium uiautomation.md](https://chromium.googlesource.com/chromium/src/+/HEAD/docs/accessibility/browser/uiautomation.md) (the doc may lag the shipping default; not verified)
- **Qt:** used MSAA only until Qt 5.10, then added a UIA bridge. A Qt dev-list post notes that some properties (e.g., HeadingLevel) are not handled yet, so coverage is partial. — [Qt code/UIA plugin log](https://code.qt.io/cgit/qt/qtbase.git/log/src/plugins/platforms/windows/uiautomation), [Qt dev list](https://mail-archive.com/development@qt-project.org/msg45546.html)
- Blender / DaVinci Resolve: no source found on their UIA exposure (search returned nothing specific).

### Inferences
- Rough expectation, not measured: in Office, Explorer, Settings and WinUI/WPF line-of-business apps, most discrete clicks (buttons, menus, tabs, checkboxes, list items) map to Invoke/Toggle/SelectionItem/ExpandCollapse. Text entry maps to ValuePattern.SetValue, which is atomic and needs no keystrokes. Scrolling maps to ScrollPattern. Sliders map to RangeValue.
- Where it fails: drag-and-drop (no pattern), canvas or timeline editing (Blender viewport, Resolve timeline, Figma/Miro, games), right-click context menus in some apps, hover-only UI, and web content until Chromium's accessibility tree is active.
- **Blender:** the better route is its Python API. Blender ships an official MCP server, which this environment already exposes as `mcp__Blender__*`. Do not click its custom UI.
- **DaVinci Resolve:** use its scripting API, or keyboard shortcuts through foreground SendInput.
- SkyFall should log the dispatch tier for every action so it can measure its own coverage. No external figure exists.

### Gaps
- No published percentage of real-world clicks covered by each UIA pattern for any app set.
- Chromium's current default UIA-provider state and lazy-enable behavior were not confirmed. Electron apps may need `--force-renderer-accessibility` or an AT signal; this is general knowledge, not verified here.

---

## Q2. Can background PostMessage clicks work on modern apps? What is the least intrusive fallback?

### Takeaway
PostMessage clicks work on some classic Win32 controls and fail or misbehave on Chromium coordinate clicks, GTK, WPF drags and VCL accelerators. They also skip input hooks and keyboard state. Microsoft's guidance is UIA or the app's object model first, then SendInput. The least intrusive real fallback is a short foreground SendInput burst with cursor save/restore, shown by the visual agent cursor. The fully non-intrusive option is a separate session (PiP / Agent Workspace).

### Cited Findings
- Cua: "Chromium accepts some synthetic messages and drops others". **Chromium coordinate clicks, GTK buttons, VCL accelerator keys, and WPF drags need the foreground path.** — [Cua blog](https://cua.ai/blog/inside-windows-computer-use)
- Raymond Chen (2025): "You can't simulate keyboard input with PostMessage" perfectly. Posted messages come from the posted-message queue, not the input queue, so WH_KEYBOARD hooks don't fire, and they are processed ahead of real input. He recommends UI Automation or the program's object model, and SendInput for input. — [Old New Thing, 2025-03-19](https://devblogs.microsoft.com/oldnewthing/20250319-00/?p=110979); [2016](https://devblogs.microsoft.com/oldnewthing/?p=93885); [2015](https://devblogs.microsoft.com/oldnewthing/20150925-00/?p=91511)
- Chromium's `Chrome_RenderWidgetHostHWND` child needs client-relative coordinates. Some embedders need a WM_MOUSEACTIVATE/WM_PARENTNOTIFY sequence, otherwise the click is rejected. Some reports say the window still takes focus. — [SO archive](https://kiwix.lema.org/stackoverflow.com_en_all_2023-11/questions/67371813/how-align-mouse-clicks-x-y-with-a-specific-window-handle), [cplusplus.com](https://cplusplus.com/forum/windows/259514) (community sources)
- **SendInput and UIPI:** "Applications are permitted to inject input only into applications that are at an equal or lesser integrity level." UIPI blocking is silent: "neither GetLastError nor the return value will indicate the failure was caused by UIPI blocking." SendInput "does not reset the keyboard's current state", so check GetAsyncKeyState first. — [Learn: SendInput](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-sendinput)
- Session-0 pitfall: from SSH or a service, EnumWindows, GetForegroundWindow, PrintWindow, UIA and BitBlt "see no real desktop". The fix is a daemon in the interactive session behind a named pipe. — [Cua blog](https://cua.ai/blog/inside-windows-computer-use)
- **Capture while covered:** PrintWindow/GDI first. For black surfaces (UWP, WinUI, DirectComposition), use Windows.Graphics.Capture, which reads the window's own composited frame even when covered. BitBlt of the screen region is the last resort. Use DWM extended frame bounds to avoid shadow trim. — [Cua blog](https://cua.ai/blog/inside-windows-computer-use)

### Inferences
- The SkyFall dispatch ladder, from least to most intrusive:
  1. UIA pattern on a cached element. No pointer, no focus change, works on a covered window.
  2. App API or MCP connector (ODR, Blender MCP, Office COM).
  3. `BM_CLICK` / `WM_COMMAND` / PostMessage for classic Win32 window classes on an allow-list (Button, SysListView32, etc.), verified by re-reading UIA state afterwards.
  4. "Borrow the mouse": save cursor position, a single SendInput batch (move, down, up), restore the position. The flicker lasts one input batch, typically a few ms to tens of ms; I found no measured number. Abort if a physical input arrives during it, as reported by the LL hook without the `LLMHF_INJECTED` flag. SkyFall's AGENTS.md already requires this filter.
  5. Separate session (PiP) for long unattended jobs.
- Elevated targets such as Task Manager or admin consoles are invisible to a medium-IL SkyFall daemon. Detect them (via the token integrity of the target process) and tell the user, instead of failing silently.
- Multiple input devices: Windows merges all mice into one system cursor. A true second hardware cursor is not available to desktop apps. Multi-pointer exists only in pen/touch pointer APIs. This is general knowledge and was not sourced this session, which is why everyone draws a fake cursor.

### Gaps
- No measured latency or flicker duration for SendInput cursor save/restore.
- No systematic per-framework PostMessage compatibility table beyond Cua's list. WinUI 3 and UWP behavior with PostMessage is not documented. Expect failure, because CoreWindow input goes through its own pipeline.

---

## Q3. What does Microsoft's own agent-on-Windows work offer that SkyFall could reuse?

### Takeaway
Three reusable layers: **(1) MCP on Windows / On-device Agent Registry (ODR)**, which discovers app-provided "agent connectors" (MCP servers), with File Explorer and System Settings connectors built in; **(2) App Actions / Agent Launchers**, a declarative per-app action surface; **(3) Agent Workspace**, a separate agent account and session for background execution. UFO² adds design patterns SkyFall can copy: hybrid UIA + vision detection, API-first puppeteer, and speculative multi-action batches.

### Cited Findings
- ODR is "a secure, manageable interface to discover and use agent connectors from local apps and remote servers". Agent connectors are MCP servers packaged by app developers. MCP servers accessed through ODR run "in an agent session, securely contained in a separate environment". Agent ID gives each agent an identity distinct from the user for auditing. `odr.exe` lists and manages servers. File Explorer and System Settings connectors were in public preview in late 2025. — [Learn: MCP on Windows](https://learn.microsoft.com/en-us/windows/ai/mcp/overview), [Learn: MCP server overview](https://learn.microsoft.com/en-us/windows/ai/mcp/servers/mcp-server-overview), [Windows Dev blog, Ignite 2025](https://blogs.windows.com/windowsdeveloper/2025/11/18/ignite-2025-furthering-windows-as-the-premier-platform-for-developers-governed-by-security)
- Agent Launchers are built on the **App Actions** framework (an agent definition manifest, an app extension declaration, and an App Action with required entities). They can be registered statically or dynamically through ODR. — [Learn: Agent launchers](https://learn.microsoft.com/windows/ai/agent-launchers)
- Agent Workspace: details in Q0. — [Microsoft Support](https://support.microsoft.com/en-us/windows/ai/ai-features/experimental-agentic-features)
- UFO² **speculative multi-action**: one LLM call predicts k actions. Each is checked with UIA `is_enabled()`/`is_visible()` before execution, and execution stops early on a failed check. Steps fell 51.5% on OSWorld-W (o1: 6.80→3.30) and ~11% on WAA, with no loss in success rate. — [UFO² paper](https://arxiv.org/html/2504.14603v2)
- Most of these sources are Microsoft's own late-2025 material. Preview vs GA status as of Dec 2026 should be re-checked.

### Inferences
- SkyFall's Python brain could act as an **MCP client of ODR**. "Change display brightness" or "find the PDF I downloaded" would then call the Settings or File Explorer connectors directly: no pointer, no screenshot, and the action is already declared.
- Adopt speculative batching. The model emits 2–5 numbered-control actions per turn, and the Rust daemon checks each against the live UIA state before dispatch. This fits SkyFall's numbered-controls design well.
- Agent Workspace is aimed at Microsoft and partner agents. Whether third-party apps can request an agent account or session on Home editions was not established.

### Gaps
- Public API for third-party agents to use Agent Workspace sessions: not found.
- ODR availability on Windows 11 Home builds (the user is on build 26300 Home) not confirmed.

---

## Q4. How should a local fast path be built, and how much can it cover? (objective d)

### Takeaway
OpenSky matches a fixed command set on the local Whisper transcript. It starts transcribing during the pause and executes immediately, which gives ~266 ms end-to-end for "scroll down" and sub-10 ms overlay labels. Multilingual phrases ("Desplázate hacia abajo", "向下滚动") map to the same commands. Everything else goes to the model. Grammar-constrained speech-to-intent engines (e.g., Picovoice Rhino) skip the transcript entirely and report ~97–99% command accuracy in-domain. No source quantifies what share of real voice commands such a path covers.

### Cited Findings
- OpenSky local commands include: `open calculator/files/browser/downloads`, `scroll down`, `scroll up 400`, `click`, `click 2`, `double click`, `type Hello`, `press primary+a`, `label Look here`, `screenshot`, `record 3` (1–15 s WebM), `next tab`, `zoom in`, `bold the selection`, `show numbers`. Follow-ups such as "a little more" work within 15 s of "scroll down a bit". — [OpenSky README](https://github.com/saadkamal/opensky)
- **Latency:** "Scroll down" took **266 ms** (Mac, local Whisper, measured to the first changed pixels). 20 warm scrolls took **262–271 ms**, with a median of **267 ms** using only Whisper. Label overlay: median **7.7 ms**, p95 **10.1 ms**. Early transcription runs during the pause: "If you keep talking, Opensky throws away that early transcript." — [OpenSky README](https://github.com/saadkamal/opensky)
- **Multilingual:** in Automatic mode, Spanish, Arabic, Swahili and Chinese "scroll down" phrasings all trigger the local scroll. The UI is in English, Korean, and Simplified/Traditional Chinese. — [OpenSky README](https://github.com/saadkamal/opensky)
- Model actions are read only from `message.tool_calls`, not free text. Live mode with Gemini Live "streams speech and checks for screen changes about once a second". — [OpenSky README](https://github.com/saadkamal/opensky)
- Models OpenSky lists (as of its README, Dec 2026): ChatGPT sign-in (GPT-6.3 Astra, GPT-6.1 Terra), an OpenAI key (`gpt-6.1-terra`, `gpt-realtime-2.1`), Gemini 4 Live / `gemini-4-neon`, OpenRouter, Vercel AI Gateway, DeepSeek, TrustedRouter (`anthropic/claude-haiku-5.5`), local Qwen3-VL 2B/4B/8B, Gemma 3 4B, Qwen4 35B-A3B and MiniCPM Live, or any OpenAI-compatible server. — [OpenSky README](https://github.com/saadkamal/opensky) (names reproduced as written there and not verified against vendor pages)
- **Picovoice Rhino** (speech-to-intent, Apache-2.0, runtime + context < 2.5 MB): maps audio directly to intent and slots within a grammar ("context"), so there are no compounding ASR errors. It reports 97.3% command acceptance averaged over 6–24 dB SNR, against 84.3% for Lex and 77.3% for Dialogflow, and >99% in clean audio. It gives no published latency number and is "best for specific (limited) domains". — [Picovoice Rhino](https://picovoice.ai/products/voice/speech-to-intent/), [Rhino benchmark](https://picovoice.ai/docs/benchmark/nlu-picovoice-rhino/), [FAQ](https://picovoice.ai/docs/faq/rhino/) (vendor claims)

### Inferences
- Recommended SkyFall fast path, a tiered design that runs while the user is still speaking:
  1. Streaming partial transcripts from local Whisper/Parakeet go to a **prefix-trie grammar** of verbs × slots (scroll {up|down} [N|a bit], click/press {number|label}, open/close/switch-to {app}, type {text}, undo/redo/copy/paste/select all, zoom, next/previous tab, minimize/maximize/snap, volume/brightness, "stop", "more/again").
  2. Slot resolution against **live context**: the numbered controls from UIA, the running-app list, Start-menu shortcuts. Use RapidFuzz token-set or Jaro-Winkler matching with a threshold (≈0.85), so "open spotify" or "click submit" resolve with no model call.
  3. **Multilingual** handling: either (a) a small per-language phrase table that normalizes to canonical intents (OpenSky's approach), or (b) a tiny multilingual sentence-embedding classifier (e.g., a MiniLM/E5-small class model, ~5–15 ms on CPU) with a high-confidence gate. Anything below the gate goes to the LLM.
  4. Commit only on end-of-utterance or a stable partial. Cancel and hand off if the speaker continues (OpenSky's "throw away the early transcript").
  5. Each fast-path intent carries a fixed declared effect (Q6), so consent stays consistent.
- Coverage estimate, unsourced: simple navigation commands (scroll, click N, open/switch app, keys, undo) are plausibly the majority of short utterances in a dictation-style voice-control session. Open-ended creative requests ("make this look more cinematic") never hit the fast path. SkyFall should measure the hit rate in telemetry rather than assume it.

### Gaps
- No public dataset gives the share of desktop voice commands that are "simple". Windows Voice Access and Dragon have command grammars, but no published coverage statistics were found.
- OpenSky's matcher implementation (exact vs fuzzy, how it handles languages) is not documented beyond the README examples. Reading the source would settle it.

---

## Q5. How to render and animate the agent cursor overlay (objective c)

### Takeaway
Use one transparent, click-through, non-activating, topmost layered window spanning the virtual screen (Cua's design). Draw a distinct pointer per agent, animate it along an eased path to the target before acting, and treat it purely as a visual trace, separate from the dispatch mechanism.

### Cited Findings
- Cua: "transparent, click-through layered window spanning the virtual screen across monitors". It doesn't activate and stays near the target in z-order. Each agent has its own `cursor_id`. The cursor shows where the agent will act and where it clicked, separate from how the action is dispatched (UIA, MSAA, PostMessage or SendInput). Animation is not described. — [Cua blog](https://cua.ai/blog/inside-windows-computer-use)
- OpenSky: a blue agent pointer, and label overlays at 7.7 ms median / 10.1 ms p95 from submission to overlay update. — [OpenSky README](https://github.com/saadkamal/opensky)
- Skydive-Windows has a setting to slow mouse movement "so you can follow along". — [ContextBolt](https://contextbolt.com/blog/chatgpt-skydive-windows/)

### Inferences
- Win32 recipe (general knowledge, consistent with SkyFall's existing `skyfall-overlay` crate):
  - Window styles: `WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TOPMOST`.
  - Size the window to `SM_XVIRTUALSCREEN…`, with per-monitor-v2 DPI.
  - Render with `UpdateLayeredWindow` (premultiplied BGRA) or DirectComposition / Direct2D for vsync-locked animation.
  - Call `SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE)` so SkyFall's own screen capture doesn't see its cursor and overlays.
  - Animate with a minimum-jerk or ease-out cubic path of 150–300 ms (Fitts-like scaling with distance), then a click ripple. Optionally show intent (target highlight) before the action, which lets the user veto.
  - When dispatch falls to tier 4 ("borrow the mouse"), the agent cursor is already at the target, so the real cursor jump is less surprising.

### Gaps
- No public numbers on the animation timings that users find trustworthy vs slow. Skydive's slow-motion setting suggests it varies by user.

---

## Q6. Per-step declared effects / consent models (objective e)

### Takeaway
OpenSky has the model declare effect classes per step and gates the risky ones (pay, delete) on an explicit click or key. Skydive and Computer Use gate by app and by usage. Windows gates through agent identity, a separate account and limited folders. Combining a declared effect with **local verification** (the daemon re-classifies the target element's name/role, e.g., "Delete", "Send", "Buy") is the robust pattern.

### Cited Findings
- OpenSky: "Before it sends, buys, deletes, moves or records something, Opensky shows exactly what it's about to do." "Paying and deleting need a click or a key." The Ask-before setting has three levels: "only when it matters, every click and keystroke, or never". — [OpenSky README](https://github.com/saadkamal/opensky). The exact enum from the brief (pay/delete/send/move/run/agree/none) is not spelled out in the README; "run" and "agree" are not mentioned there.
- OpenAI Computer Use: the user approves each app. Skydive pauses and asks to continue at 50% of the usage allowance. — [ContextBolt](https://contextbolt.com/blog/chatgpt-skydive-windows/)
- Windows: Agent ID gives each agent an identity distinct from the user for auditing. Agents run under separate agent accounts with access limited to known folders. — [Learn MCP server overview](https://learn.microsoft.com/en-us/windows/ai/mcp/servers/mcp-server-overview), [Microsoft Support](https://support.microsoft.com/en-us/windows/ai/ai-features/experimental-agentic-features)
- UFO² validates each speculative action with UIA `is_enabled`/`is_visible` before execution. The same hook can carry a consent check. — [UFO² paper](https://arxiv.org/html/2504.14603v2)

### Inferences
- SkyFall schema: every tool call carries `effect ∈ {none, navigate, edit, send, pay, delete, move, run, agree, record}` plus a `reversible` flag.
- The Rust daemon independently classifies the target. It matches the UIA Name/AutomationId against a multilingual keyword list (send/buy/delete/pay/install/accept…), and the stricter of the two classifications wins.
- `pay`, `delete`, `agree` and `run` (executing a program or script) require a physical confirm key. It is detected by the LL hook *without* the injected flag, so the agent cannot confirm its own action.
- Fast-path commands have fixed effects, mostly `none` or `navigate`, so they never prompt.

### Gaps
- No primary documentation found for Manus, Comet, or Copilot Actions per-step consent UI on Windows.
