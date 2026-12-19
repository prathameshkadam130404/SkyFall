# SkyFall architecture review: what limits it and the path past it

18 Dec 2026. Based on 13 run logs from December (260 spoken commands, 310 tool calls), a read of the brain's code, and published work on computer-use agents. Numbers marked *measured* come from your logs; numbers from papers are as their authors report them.

## 1. The short answer

Bugs are not the main reason it feels slow and imprecise. Neither the model nor the hard-coding is the main reason on its own. Three structural problems are:

1. **The wrong model drives the mouse.** Simple actions are planned by the Gemini Live voice model. It is built for conversation, and it sees the screen at low resolution at one frame a second. It decides what to click by name, and a separate grounding step then has to find that name on screen.
2. **Actions are mostly blind.** 71 of 99 clicks ended as "dispatched": sent, never confirmed (*measured*). The model then guesses whether it worked. That produces the false "I deleted it" claims, the retries, and the 20 blocked repeats (*measured*).
3. **Every fix has been a new rule.** The Live instruction, the task agent's rules and about 107 hand-written error and reason strings keep growing with each bug. A small model follows a long rule list worse, so each patch fixes one case and slightly weakens the rest. That includes the rules I added this week.

The model does matter. Your free quota for the better models ran out, so all task reasoning ran on gemini-3.1-flash-lite. It scored 7 of 8 on my drawn-screen test, but that test is small. A stronger model would hide some of the three problems above; it would not remove them. Skydive's reported advantage also comes from its pipeline, not only its model: continuous perception, and the computer-control layer rebuilt together with the model.

## 2. Where the time goes (measured)

| Stage | Median | Slowest 10% |
|---|---|---|
| End of your speech → transcript (Gemini Live) | 1.77 s | 3.13 s |
| Transcript → tool call | 1.12 s | 7.8 s |
| Find target: accessibility tree (UIA) | 0.26 s | 0.40 s |
| Find target: on-device MAI-UI-2B | 1.27 s | 1.85 s |
| Whole click, find plus act | 1.49 s | 5.4 s |
| One task-agent round (look, think, act) | 4.9 s | 7.9 s |

What this means:
- **A one-click command takes about 4–5 s**, and a third of that is waiting for the transcript.
- **A 6-step task takes about 30 s** at roughly 5 s a round.
- **Grounding with the vision model costs about 5× more than UIA.** It ran 52 times against 22 for UIA, even though most targets in these runs were standard Windows or browser controls that UIA can see.
- **The Live model's context grows large.** Its input reached 108k tokens on one turn, even though compression is set to trim at 24k. The Usage log lines mix Live and task-agent calls, so I have not confirmed this. If it is real, it slows every Live turn and blurs its reasoning, and it is worth checking first.

## 3. Hard-coding audit

- **App-specific code is small.** Lists of browsers (zen, chrome, msedge, brave, firefox) and a "Little Zen" special case appear about 20 times in `orchestrator.py`. Instant commands in `freefall_instant.py` name YouTube and Zen. Prompts use Blender, Photoshop and ChatGPT as examples. None of this blocks other apps. The browser lists should come from the installed-apps registry instead.
- **Instruction hard-coding is the real problem.**
  - The rule lists are long: the Live instruction is 3.6k characters of rules, and the task agent has a long RULES and TOOLS_HELP block.
  - Error strings tell the model what to do ("never open it again", "List windows before retrying"). Each one is right locally. Together they form a policy written in English that a lite model has to hold in its head.
- **Routing is a prompt rule.** Whether the voice model acts itself or calls do_task is decided by a sentence in its instruction, not by the system. When it guesses wrong, a multi-step job is done badly as single clicks. That happened with the Blender settings, the desktop delete and the YouTube search.

## 4. What the strongest systems do differently (research)

- **Ref-bound actions on the accessibility tree.** Grounding is the fallback, not the default. This is the approach of Microsoft's UFO2 and Hybrid Computer Use, and of UltraCUA. HCU acts on element references, in batches of up to 64 actions, each batch reporting what changed. UFO2 argues that agents ignoring the OS accessibility layer and app APIs lose speed and accuracy.
- **Fewer steps and faster planning calls are the two main levers on latency.** This comes from OSWorld-Human's study of Agent S2. A11y-Compressor cut input tokens to 22% and raised success by about 5 points.
- **A big planner plus a small grounder.** Jedi-style designs use this split, and SkyFall already has it.
- **Agents get faster on repeated tasks.** PreAct compiles a verified run into a script that replays without any model call, and falls back to the agent when the screen differs. CUA-Skill builds a skill library for Windows apps. A later study finds such libraries help in some domains but not all, so this has to be measured, not assumed.
- **Creative apps through their own APIs.** There are working MCP servers for Ableton Live (LivePilot, through Live's official object model, about 104 tools) and for REAPER (about 172 tools, through a Lua bridge). Vision-clicking a DAW's piano roll will lose to these. SkyFall already does this for Blender and Photoshop with `app_script`.
- **Gemini's built-in computer-use tool.** Google's docs say Gemini 3 Flash models support computer use directly. SkyFall's task agent uses its own JSON action format instead. Whether the built-in tool does better on your free models is untested and worth one benchmark.
- **The top OSWorld results** are around 86% for a general model and 90% for agent frameworks, against a 72% human baseline. They rely on strong models plus heavy harnesses. Our edge has to come from the harness, because we cannot buy the model.

## 5. Proposed architecture (ordered by evidence and payoff)

**A. One executor; the voice model only listens and talks.**
- Gemini Live keeps the ears, the voice and intent. It hands every screen action to one executor that sees the screen properly: full-resolution screenshot plus the accessibility tree.
- The instant parser (`freefall_instant`) stays as a zero-model fast path for common commands.
- This removes the prompt-based routing guess and the low-resolution clicking.
- Risk: a one-click command gains one model call. Mitigations: the fast path, and starting the executor on the partial transcript, before the voice model replies.

**B. Ref-bound actions first, vision second.**
- The executor sees a compact list of elements, each with an id. It acts with `click #17`, which needs no grounding call and can be checked against the element afterwards.
- Vision grounding (MAI-UI or Gemini) runs only when the element isn't in the tree: canvases, DAW timelines, Blender viewports, games.
- Expected gain: about 1 s per click where UIA covers the target. Measured cost is 0.26 s against 1.27 s.

**C. Every action reports its effect.**
- Use UIA events, title and focus changes, and a pixel diff of the target area.
- The model sees "effect: menu opened" or "no visible change". It never has to guess "dispatched".
- This replaces most of the hand-written "don't repeat" and "don't claim" rules with facts, so the rule lists can shrink.

**D. Plan in batches with checkpoints.**
- The executor returns several steps with an expected result for each. They run until one result doesn't match, and only then does it look again.
- This cuts round trips. For example, four windows in four corners is one batch, not 15 rounds.

**E. Learned routines.**
- A task that succeeded and was checked is saved as a replayable routine with its checks. The next time it runs with no model call, falling back to the executor on any mismatch.
- SkyFall gets faster for each user over time, which a fixed cloud model cannot do. This is our clearest way to beat a stronger model on everyday tasks.

**F. App adapters as a plug-in layer.**
- `app_script` becomes a general adapter interface: Blender and Photoshop now, plus a bridge to existing MCP servers such as Ableton and REAPER.
- When an adapter exists, the executor uses it. When none exists, it falls back to the screen.
- "Make music" works through an adapter, not through clicks on a piano roll.

**G. Trim the rules after A–C land.** Each rule whose job is now done by a verified fact gets deleted, and the evaluation (section 6) must not drop when it goes.

## 6. Unbiased checks: build this before any of A–G

Without fixed measurements, every change is judged by one run, and that is how the patch spiral started. Proposed:

1. **Offline suite.**
   - About 60 saved screens from your logs and test apps, each with the correct next action.
   - It runs in a minute and scores the model and prompt only.
   - It extends the `reasoning_bench.py` I wrote; 8 cases is too small to trust.
2. **Live suite in Windows Sandbox or a VM.**
   - About 30 real tasks: windows, browser, files, settings, one creative app.
   - It scores success, steps, time and wrong claims.
   - It never touches your desktop, which keeps to the AGENTS.md rule.
3. **Gate.** Each architecture step has to beat the current numbers on both suites before it replaces the old path. Both paths stay switchable in config until it does.
4. **Fix the quota side effect first.** Benchmarks must use a separate usage ledger, so they never pause models for the app. This week's benchmark did pause them.

## 7. What I could not establish

- **Skydive's internals.** Public sources are secondary and conflict: some say video stream, some say accessibility tree. The model is reported as GPT-6.1 Terra.
- **Which of A–G gives the biggest real gain.** Only the suites in section 6 can show that.
- **Paper results are from their authors.** I read summaries, not every full paper.

## Sources
- [OpenAI Skydive architecture, safety stack (AgentsPulse)](https://agentspulse.github.io/tutorials/openai-skydive/)
- [OpenAI Skydive explained (Scaler)](https://www.scaler.com/topics/open-ai-skydive-explained/)
- [OpenAI Skydive guide (AI Agents Kit)](https://aiagentskit.com/blog/openai-skydive-computer-use-guide/)
- [OSWorld leaderboard (Steel)](https://leaderboard.steel.dev/leaderboards/osworld/)
- [OSWorld-Human: efficiency of computer-use agents](https://arxiv.org/html/2506.16042v1)
- [UFO2: The Desktop AgentOS](https://arxiv.org/html/2504.14603v2)
- [Hybrid Computer Use (Microsoft)](https://microsoft.github.io/Hybrid-Computer-Use/)
- [UltraCUA](https://arxiv.org/abs/2510.17790)
- [A11y-Compressor (ACL 2026 SRW)](https://aclanthology.org/2026.acl-srw.50.pdf)
- [PreAct: agents that get faster on repeated tasks](https://arxiv.org/pdf/2606.17929)
- [CUA-Skill](https://arxiv.org/html/2601.21123)
- [Online skill evolution for computer-use agents](https://arxiv.org/pdf/2609.04869)
- [Gemini computer use (Google AI docs)](https://ai.google.dev/gemini-api/docs/models/gemini-2.5-computer-use-preview-10-2025)
- [Music production MCP servers overview](https://dev.to/grove_chatforest/music-audio-production-mcp-servers-ableton-live-reaper-fl-studio-supercollider-spotify-4ig7)
- [REAPER MCP](https://github.com/xDarkzx/Reaper-MCP)
