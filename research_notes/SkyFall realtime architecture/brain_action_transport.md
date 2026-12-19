# Brain ↔ Action Transport: Where Latency Goes and How to Act in Real Time (SkyFall, Dec 2026)

Scope: SkyFall = Python brain + Rust daemon, MsgPack over TCP 127.0.0.1, Windows 11. SkyFall's own measurements (from the task brief, not a web source): Gemini Live tool call ≈ 1.1 s; task-agent round ≈ 4.9 s with flash-lite; UIA grounding ≈ 0.26 s.
Research covers web sources found Dec 2026; older items are marked with their date.

## Q1. What fraction of a step is IPC vs model? Is replacing TCP MsgPack worthwhile?

### Takeaway
No. Model calls (prefill of growing prompts, then decode) take 75–94% of the time in measured computer-use agents. Serialization and loopback IPC cost nanoseconds to a few hundred microseconds per message. That is about 0.01–0.03% of SkyFall's 1.1 s tool call and under 0.01% of a 4.9 s agent round. Swapping TCP+MsgPack for named pipes, shared memory, FlatBuffers or Cap'n Proto would save under 1 ms per step. The real gains come from fewer model calls, fewer output tokens, smaller prompts, and executing while the model streams.

### Cited Findings
- OSWorld-Human (Abhyankar, Qi, Zhang, arXiv 2506.16042, June 2025; MLSys 2026) is the first study of computer-use-agent latency. For Agent S2 (GPT-4.1 planner and reflector, UI-TARS-7B grounder on an A6000), the share of task time was:
  - planning 48.9–59.2%
  - reflection 15.9–45.2%
  - planning plus reflection 75–94%
  - grounding 3.1–6.1%
  - screenshot 1.0–3.6%
  - action execution 0.9–2.3%
  — [OSWorld-Human](https://arxiv.org/html/2506.16042v1)
- In the same study, planning and reflection calls are dominated by prefill, because each call re-sends the history (earlier screenshots, plans, reflections). Later steps can take about 3× longer than early ones. Grounding outputs a fixed 12 tokens on one screenshot. — [OSWorld-Human](https://arxiv.org/html/2506.16042v1)
- The same study's examples: one task took Agent S2 over 40 minutes, and changing line spacing in two paragraphs took 12 minutes against under 30 s for a human. Leading agents take 1.4–2.7× more steps than needed (the PDF conclusion says 2.7–4.3×, so the paper is inconsistent on this). — [OSWorld-Human](https://arxiv.org/html/2506.16042v1); [search summary of PDF](https://arxiv.org/pdf/2506.16042)
- Accessibility-tree generation in OSWorld took about 3–26 s per step depending on the app (Linux AT-SPI, not Windows UIA) and adds thousands of prompt tokens. — [OSWorld-Human](https://arxiv.org/html/2506.16042v1)
- Typical reported end-to-end step times:
  - V-Droid: 0.7 s per decision, but 4.3 s per step end to end.
  - 8B-class GUI agents: 2.6–10.6 s per step on live devices.
  - An optimized browser agent (browser-use data): about 3 s per step.
  - An efficiency survey: typical agents above 20 s per step.
  — [GUI-JEPA, arXiv 2610.36877](https://arxiv.org/pdf/2610.36877); [TalkAct RELATED_WORK](https://github.com/19PINE-AI/TalkAct/blob/main/RELATED_WORK.md); [Efficient GUI Agents survey, arXiv 2609.02309](https://arxiv.org/pdf/2609.02309)
- Model speed (Artificial Analysis snapshots):
  - Gemini 3.1 Flash-Lite: about 377 output tokens/s, TTFT about 4.46 s on Google's API.
  - Gemini 3.5 Flash-Lite: about 456 tokens/s (no TTFT found).
  - Gemini 2.5 Flash-Lite non-reasoning (older): about 223–267 tokens/s, TTFT about 0.28–0.36 s.
  — [AA 3.1 Flash-Lite](https://artificialanalysis.ai/models/releases/gemini-3-1-flash-lite); [AA 3.5 Flash-Lite](https://artificialanalysis.ai/models/releases/gemini-3-5-flash-lite); [AA 2.5 FL vs Flash](https://artificialanalysis.ai/models/comparisons/gemini-2-5-flash-lite-vs-gemini-2-5-flash)
- Serialization cost for small structs:
  - MsgPack (Rust): serialize about 82–240 ns, deserialize about 262 ns ([Apache Fory Rust report, 2026-05-08](https://fory.apache.org/docs/benchmarks/rust); [Criterion gist](https://gist.github.com/zamazan4ik/292d71316488e3e09bcb56f4e499f42e)).
  - FlatBuffers and Cap'n Proto serialize in single to tens of nanoseconds because they build the buffer in place ([djkoloski rust_serialization_benchmark](https://github.com/djkoloski/rust_serialization_benchmark); snippet table was garbled).
- Windows IPC latency:
  - One unverified microbenchmark measured about 158 µs one-way for named pipes against about 287 µs for TCP loopback ([selcux/ipc-benchmark](https://github.com/selcux/ipc-benchmark)). No hardware or method was given.
  - Microsoft's TCP Loopback Fast Path (Windows Server 2012 / Windows 8 era, old) reduced loopback latency and jitter, a gain of about 37% over 2008 R2 ([Microsoft wincat blog](https://learn.microsoft.com/en-us/archive/blogs/wincat/fast-tcp-loopback-performance-and-low-latency-with-windows-server-2012-tcp-loopback-fast-path)).
  - Stack Overflow answers conflict on whether named pipes beat TCP (one says 5–6× faster for small packets, another disputes it; old NT4/XP-era evidence) ([SO archive](https://kaweah.freedombox.rocks/kiwix/stackoverflow.com_en_all_2023-11/questions/10872557/how-slow-are-tcp-sockets-compared-to-named-pipes-on-windows-for-localhost-ipc)).

### Inferences
- Worst-case IPC budget per action: about 0.3 ms (TCP) + about 0.5 µs (MsgPack round trip). Against 1,100 ms that is about 0.03%. Even a 10× IPC speed-up saves about 0.25 ms, far below human perception (about 100 ms) and below one decoded token on Flash-Lite (about 2.2–2.7 ms per token at 377–456 tokens/s).
- Change the transport only for reasons other than latency:
  - A named pipe with a DACL is more secure than an open TCP port, because no other local user or process can connect.
  - Shared memory suits screen-frame handoff (multi-MB BGRA buffers), where copying through a socket costs milliseconds.
- For frame or screenshot transfer only: move pixels via shared memory (a `CreateFileMapping` section plus an event) and send only a handle or sequence number over the existing channel. Keep MsgPack for control messages.
- Per OSWorld-Human, the real per-step budget is prefill (prompt size including image tokens), decode (output tokens), and the number of model calls. Those are where the user's "different language" idea pays off. It applies to the language between model and executor (token encoding), not the wire protocol.
- SkyFall's 4.9 s flash-lite round fits the profile above: TTFT/prefill likely dominates. AA measures about 4.46 s TTFT for 3.1 Flash-Lite, likely including thinking. Disabling or limiting thinking, or choosing a lower-TTFT model, will matter far more than IPC. This is an inference: SkyFall's exact model version and thinking config were not checked here.

### Gaps
- No rigorous, recent Windows 11 microbenchmark found for named pipes vs TCP loopback vs AF_UNIX vs shared memory. Recommended: a 30-line Rust ping-pong bench on the target laptop to confirm it is under 100 µs.
- The efficiency survey (arXiv 2609.02309) has per-system tables that were not extracted (only the abstract loaded).

## Q2. Which action encoding minimizes tokens and decode time while staying reliable?

### Takeaway
The biggest win is fewer model calls per task. Approaches that do this:
- Grouping several actions per observation
- Code-as-action with loops
- Native or app API calls instead of GUI clicks

Shrinking each action from JSON to opcodes is a smaller, secondary win. An action is typically 20–80 tokens, which is only about 50–200 ms of decode at Flash-Lite speeds. Recommended encoding: a terse, schema-constrained batch of actions that reference element IDs (UIA/Set-of-Mark indices rather than pixel coordinates), with API or "semantic" verbs first and GUI fallback.

### Cited Findings
- OSWorld-Human recommends grouping actions that can run on one screenshot, so one LLM call covers several actions. Average steps per task, single-action vs grouped:
  - LibreOffice Calc: 13.6 vs 5.9
  - Impress: 8.5 vs 4.5
  - OS: 4.9 vs 3.8
  
  Set-of-Mark overlays reduced steps in several apps. — [OSWorld-Human](https://arxiv.org/html/2506.16042v1)
- CodeAct (Wang et al., ICML 2024, older) uses Python code as the action language. It gains up to 20% absolute success and needs up to 30% fewer actions than JSON/text actions, because loops and control flow collapse many calls into one. — [CodeAct, arXiv 2402.01030](https://arxiv.org/html/2402.01030v4)
- UFO² (Microsoft, arXiv 2504.14603, Apr 2025, Windows) uses hybrid GUI+API actions: it prefers native Windows or app APIs and falls back to GUI. Its Speculative Multi-Action predicts several steps in one LLM call, validates them against live UIA state, and falls back to single-step mode if validation fails. It claims up to 51% fewer inference requests (self-reported). — [UFO2 paper](https://arxiv.org/html/2504.14603v2); [UFO docs: Speculative Multi-Action](https://microsoft.github.io/UFO/ufo2/core_features/multi_action)
- OSWorld-Human found that adding a full a11y tree to the prompt can increase or decrease step count depending on the app (Calc 14 → 50 steps, GIMP 49 → 17). — [OSWorld-Human](https://arxiv.org/html/2506.16042v1)

### Inferences
- SkyFall already has UIA grounding at 0.26 s, so the cheapest reliable encoding is:
  - The model emits `[{op:"click", id:17}, {op:"type", id:17, text:"..."}, {op:"key", k:"ctrl+s"}]` against a numbered UIA element list. It never emits coordinates for standard controls.
  - Opcode names stay short but readable. Very cryptic single-letter opcodes risk accuracy loss with no measurable gain.
  - A constrained JSON schema (structured output or function-calling schema) keeps it parseable.
- At about 400 tokens/s, cutting a 60-token action to 20 tokens saves about 100 ms. Avoiding one extra model round (TTFT about 0.3–4.5 s) saves seconds. So prioritize the following, in order:
  1. Batching
  2. Macro and API verbs ("open_app", "set_cell", "menu_path", app COM or PowerShell)
  3. Opcode compression
- Code-as-action (Python or a restricted DSL interpreted by the Rust daemon) is attractive for creative or vague commands ("do this to every layer"). Use a sandboxed, restricted DSL rather than arbitrary Python, to keep AGENTS.md safety guarantees (no unprompted destructive chords).

### Gaps
- No found source directly measured decode-time savings of opcode vs JSON action formats for GUI agents.
- OpenAI CUA action format and Anthropic computer-use tool schemas were not re-fetched this session. Both are pixel-coordinate, one-action-per-call designs (from general knowledge, unverified here).
- Agent S3 action encoding and latency were not retrieved.

## Q3. Which APIs stream partial tool arguments, and how can SkyFall act on them early, safely?

### Takeaway
OpenAI (Responses and Realtime) and Anthropic (fine-grained tool streaming) stream tool-call arguments as JSON deltas. The Gemini Interactions API does too, via `arguments_delta`. Gemini Live appears to deliver whole `tool_call` messages, but it does support non-blocking (async) function calls so speech continues while tools run. Safe early execution means:
- Use an incremental JSON parser over a batch array.
- Dispatch each action element the moment its object closes.
- Only auto-dispatch actions that are reversible or idempotent.
- Hold side-effectful ones until the call completes.

### Cited Findings
- OpenAI Realtime emits `response.function_call_arguments.delta` (fragments of the JSON arguments string) and `.done` when finalized. The Responses API has a same-named streaming event with a different field set (sequence_number). — [OpenAI Responses streaming events](https://developers.openai.com/api/reference/resources/responses/streaming-events); [openai-java Realtime delta event](https://javadoc.io/static/com.openai/openai-java/4.42.0/com/openai/models/realtime/ResponseFunctionCallArgumentsDeltaEvent.html)
- Anthropic fine-grained tool streaming, enabled with `eager_input_streaming: true` per tool:
  - It streams tool input as generated, skipping server buffering and JSON validation, so partial or invalid JSON is possible.
  - The older beta header `fine-grained-tool-streaming-2025-05-14` reportedly can't be combined with computer-use or browser-use tools.
  - It is described as GA on all models.
  — [Claude docs: fine-grained tool streaming](https://platform.claude.com/docs/en/agents-and-tools/tool-use/fine-grained-tool-streaming)
- The Gemini Interactions API streams function-call args as partial JSON in `step.delta` `arguments_delta` events that must be accumulated. — [Gemini streaming interactions](https://ai.google.dev/gemini-api/docs/interactions/streaming)
- Gemini Live sends `tool_call` events in the realtime stream; no documentation of incremental args was found. A community forum post says Google lacked streamed tool args (unofficial). — [Vertex Live API reference](https://docs.cloud.google.com/vertex-ai/generative-ai/docs/model-reference/multimodal-live); [Google AI forum](https://discuss.ai.google.dev/t/streaming-tool-call-arguments/139129)
- Gemini Live asynchronous function calling:
  - Functions marked `behavior: NON_BLOCKING` run while the conversation continues.
  - A `scheduling` field (SILENT / WHEN_IDLE / INTERRUPT) controls how results are voiced. WHEN_IDLE is the default.
  - Sources conflict on model support. The Cloud docs list it for "Gemini 3.8 Live", but the AI-dev tool-use page lists 3.1 Flash Live Preview as synchronous only. One preview model closes the socket with error 1007 if `scheduling` is sent.
  — [Vertex: async function calling](https://docs.cloud.google.com/gemini-enterprise-agent-platform/models/live-api/asynchronous-function-calling); [Gemini API Live tools](https://ai.google.dev/gemini-api/docs/live-tools); [Google Dev blog ADK guide](https://developers.googleblog.com/step-by-step-guide-build-a-voice-agent-that-never-goes-silent-using-adk/)

### Inferences
- For SkyFall's voice front end (Gemini Live), there is no partial-args stream to exploit. Use these instead:
  - NON_BLOCKING tools, so Live keeps talking while the daemon acts.
  - A short, flat tool schema, so the whole call decodes quickly.
  - Dispatch inside the same Python event loop tick that receives `tool_call` (zero queueing).
- For the task-agent "brain": switch to a streamed-args API (OpenAI Responses or Anthropic `eager_input_streaming`, or the Gemini Interactions API) and emit actions as a JSON array. A streaming JSON parser (e.g. `ijson`, `partial-json-parser`, or a hand-rolled bracket counter) can dispatch action *k* while the model is still decoding action *k+1*. This overlaps execution (UIA 0.26 s) with decode.
- Safety gate for early dispatch:
  - Auto-dispatch: idempotent or reversible verbs (focus, hover, highlight/overlay draw, scroll, open read-only).
  - Hold until `.done` or user confirmation: destructive verbs (send, delete, close-without-save, key chords).
  - Abort remaining queued actions if a later delta or validation contradicts them.
  
  This mirrors UFO²'s validate-against-live-state fallback.

### Gaps
- No verified doc found for Gemini 3.x/4 Live (Dec 2026) streaming partial function-call arguments. Re-check the Live API reference for "toolCall" partial or delta fields before building.
- OpenAI Realtime GA field names should be verified against the official reference (third-party SDK typings were used).

## Q4. Which speculative or parallel execution techniques have proven speedups, and how large?

### Takeaway
Proven gains are moderate:
- About 20% lossless end-to-end speedup from speculative actions
- 1.8–3.7× from parallel DAG tool execution versus sequential ReAct (only 1.35× versus native parallel function calling)
- Up to about 51% fewer LLM requests from UFO²-style multi-action prediction
- Up to about 2× fewer steps from grouped actions

The most radical approach, pre-compiling a policy tree during idle time so no decoding sits on the critical path, is the closest match to the user's "act as I speak" goal.

### Cited Findings
- Speculative Actions (Columbia, arXiv 2510.04371, ICLR 2026): a fast model predicts the next actions, executes them in parallel, and commits only if they match the slow model. It reports up to 55% next-action prediction accuracy and up to 20% lossless end-to-end latency reduction (games, e-commerce, web search), plus a lossy OS extension. Breadth vs cost is managed with selective branch launching. — [arXiv 2510.04371](https://arxiv.org/abs/2510.04371)
- Follow-ups (dates unverified):
  - Speculate with Memory (Salesforce, arXiv 2607.12236): 19–39% relative gains in prediction accuracy.
  - AOSpec: co-speculates actions and observations.
  - Speculate Wide, Answer Narrow: lossless speculative tool execution.
  - SpecRUA: speculation for robot-use agents.
  — [Speculate with Memory](https://arxiv.org/pdf/2607.12236); [AOSpec](https://arxiv.org/pdf/2608.00881); [Speculate Wide](https://arxiv.org/pdf/2612.00940); [SpecRUA](https://arxiv.org/pdf/2612.14929)
- LLMCompiler (Kim et al., ICML 2024, older): a planner emits a DAG of tool calls and a task-fetching unit runs independent ones in parallel. Results vs ReAct:
  - 1.80× speedup on HotpotQA and 3.74× on Movie Recommendation
  - 2.27× on ParallelQA
  - Cost reduction up to 6.7×
  - Only 1.35× over OpenAI's native parallel function calling
  - An outlier 101.7× on WebShop
  — [LLMCompiler, arXiv 2312.04511](https://arxiv.org/abs/2312.04511)
- "Why Are GUI Agents Correct but Late?" (arXiv 2607.28399) names autoregressive decoding on the decision-time critical path as the failure mode. Its method, Adaptive Anticipatory Policy Trees (AAPT), works like this:
  - During idle screen time, the model pre-builds a bounded conditional policy tree (guards, pre-authorized actions, deadlines).
  - A lightweight observer matches change-gated frames to a branch and executes it without generating text.
  - Success in time-critical windows rose from 0.50 to 0.79 (p = 1.8e-3), with no incorrect actions. Branch routing was the main bottleneck.
  — [arXiv 2607.28399](https://arxiv.org/abs/2607.28399)
- UFO² Speculative Multi-Action: up to 51% fewer inference calls (self-reported, no independent wall-clock benchmark). — [UFO docs](https://microsoft.github.io/UFO/ufo2/core_features/multi_action)
- V-Droid shows that scoring a small candidate action set, rather than generating free text, gets decision time to 0.7 s per step. End-to-end time is still 4.3 s. — [GUI-JEPA citing V-Droid](https://arxiv.org/pdf/2610.36877)
- Milli-Agent (GitHub) claims sub-15 ms non-autoregressive decisions at 60 Hz perception. The claim is self-reported, not peer-reviewed, and inconsistent with the literature; treat it as unproven. — [milli-agent](https://github.com/Abdullah-Al-Raju/milli-agent)

### Inferences
- Map to SkyFall's "act while I speak" goal:
  1. Streaming partial transcripts feed a fast intent model (or Gemini Live itself) that speculatively pre-fetches. These pre-fetch steps are reversible and invisible:
     - Resolve the target window
     - Run UIA enumeration of the likely app
     - Warm the prompt cache
     - Pre-draw overlay highlights
  2. When the utterance ends, the strong model commits or corrects. This is Speculative Actions applied to perception and pre-fetch, not to irreversible clicks.
  3. For known flows, cache plans as AAPT-like trees or macros (plan caching) so repeats need no decoding.
- Expected gains from cited evidence:
  - About 20% from speculation
  - About 1.3–2× from batching or grouped actions
  - Fewer rounds from API/macro verbs
  
  Combined (not multiplicative with certainty), these plausibly take the 4.9 s round toward about 2–3 s. Sub-second end-to-end for novel multi-step tasks is not demonstrated in any found peer-reviewed system.
- A mixture of models (fast speculator plus strong verifier) is the proven pattern (Speculative Actions, Speculate with Memory). It only pays off when speculated steps are safe to run or discard.

### Gaps
- No found paper reports end-to-end sub-second steps for a Windows desktop voice agent.
- The Speculative Actions OS-extension results and reversibility or safety rules were not in the abstract; the full PDF is needed ([Columbia PDF](https://www.cs.columbia.edu/~kkaffes/papers/speculative-actions-iclr26.pdf)).
- PreAct and "plan caching" papers were not retrieved this session.

## Q5. How can image and prompt tokens (prefill) be reduced?

### Takeaway
Prefill dominates planning latency (OSWorld-Human). Ways to reduce it:
- Send UIA element lists instead of screenshots when possible.
- Downscale or crop screenshots, setting Gemini `media_resolution` per image (280 vs 1,120 tokens on Gemini 3).
- Keep a stable prompt prefix so Gemini implicit caching hits (≥4,096-token prefix on 3.x).
- Replace raw history replay with compact summaries.

### Cited Findings
- Gemini 3 tokens per image by media resolution: low 280, medium 560, high 1,120 (the default), ultra-high 2,240. Resolution can be set per image in one request. Gemini 2.5 (older): 256 default, 64 low. — [Gemini media resolution docs](https://ai.google.dev/gemini-api/docs/media-resolution)
- Gemini implicit caching:
  - On by default for 2.5+ models.
  - Minimum prefix is 4,096 tokens for Gemini 3.x and 2,048 for 2.5.
  - Put large stable content first and check `usage.total_cached_tokens`.
  - Vertex lists 90% discount (95% for Gemini 4+). The 2025 launch post said 75%.
  — [Gemini caching docs](https://ai.google.dev/gemini-api/docs/caching); [Vertex context cache](https://docs.cloud.google.com/vertex-ai/generative-ai/docs/context-cache/context-cache-overview); [Google blog May 2025](https://developers.googleblog.com/en/gemini-2-5-models-now-support-implicit-caching/)
- OSWorld-Human: prompts grow with every step because full history (screenshots, plans, reflections) is replayed, making later steps about 3× slower. — [OSWorld-Human](https://arxiv.org/html/2506.16042v1)
- The efficiency survey highlights these techniques: selective reading, global-to-local visual allocation, recoverable memory instead of raw history replay, and hybrid GUI/non-GUI runtimes. GUI-Geass (arXiv 2612.08556) uses region-of-interest observation to cut cost. — [arXiv 2609.02309](https://arxiv.org/abs/2609.02309); [GUI-Geass](https://arxiv.org/pdf/2612.08556)

### Inferences
- For SkyFall:
  - Default to UIA text observation, which is already 0.26 s.
  - Attach a screenshot at LOW (280 tokens) only when UIA is insufficient (canvas or creative apps).
  - Crop at higher resolution around the target region.
  - Send only the newest image; summarize older steps as text.
  - Keep the system prompt, tool schema and app catalog as a fixed prefix of at least 4,096 tokens, so implicit caching cuts TTFT and cost.
- Caching mainly cuts cost. The TTFT reduction is plausible but not quantified in the sources found.

### Gaps
- No source quantified the TTFT reduction from Gemini implicit cache hits.
- Screen-diff observations (sending only changed regions) for GUI agents: no specific paper retrieved beyond GUI-Geass ROI.

## Q6. Which papers or systems report sub-second GUI agent steps?

### Takeaway
None of the peer-reviewed sources found shows sub-second full observe-decide-act loops for general desktop tasks. Sub-second figures exist only for the decision portion:
- V-Droid, 0.7 s, by scoring candidate actions
- Pre-compiled policy trees (AAPT), with no decode at event time
- Fixed-length grounding calls (about 12 output tokens)

Practical end-to-end figures are about 1–5 s per step for the fastest agents.

### Cited Findings
- V-Droid: 0.7 s per decision vs 4.3 s per step end to end. 8B GUI agents: 2.6–10.6 s per step. — [GUI-JEPA, arXiv 2610.36877](https://arxiv.org/pdf/2610.36877)
- Browser-use's optimized agent is about 3 s per step; the fastest agents land at about 1–5 s per step (secondary summary). — [TalkAct RELATED_WORK](https://github.com/19PINE-AI/TalkAct/blob/main/RELATED_WORK.md)
- AAPT executes pre-authorized branches without generating text at event time. — [arXiv 2607.28399](https://arxiv.org/abs/2607.28399)
- GUI-PRA on AndroidWorld: about 18.3 s per decision (vs 11.6 s baseline), showing that verification adds latency. — [GUI-PRA, arXiv 2509.23263](https://arxiv.org/pdf/2509.23263)

### Inferences
- SkyFall's 1.1 s Live tool call is already near the state of the art for a single voice-triggered action. Getting simple commands under 1 s needs:
  - Local intent routing for common verbs (no LLM on the critical path)
  - Pre-resolved UIA targets
  - NON_BLOCKING Live tools
  - Speculative pre-fetch during speech
- Multi-step creative tasks will remain multi-second. Mask that with streaming execution (act on action 1 while action 2 decodes) and immediate overlay feedback.

### Gaps
- The Agent S3 latency figures and the OSWorld-Verified per-step timing leaderboards were not retrieved.
