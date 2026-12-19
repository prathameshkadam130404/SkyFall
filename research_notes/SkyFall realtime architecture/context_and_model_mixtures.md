# Context tracking for vague commands and mixtures of models for desktop agents (as of Dec 2026)

Scope: how a Windows voice desktop agent (SkyFall: Gemini Live front end + gemini-3.1-flash-lite task agent acting on numbered UIA controls, learned routines, per-app guidebook) can resolve deictic or vague commands ("close it", "add two more", "do this", unspecified creative-app work), and whether planner/executor, router or cascade designs make it faster and more accurate. This note had a budget of about 14 search and fetch calls. Anything not checked in this session is marked UNVERIFIED or listed under Gaps.

## Q1 — Which context signals most improve resolution of vague commands, and how should they be represented compactly?

### Takeaway
The best-evidenced compact representation is text: parse the screen into tagged entities, keep their relative spatial layout, and feed that to the model. Apple's ReALM showed that small fine-tuned models do about as well as GPT-4 on on-screen references this way. On Windows, a hybrid of UIA controls plus vision detection beats either source alone. Two things cut the other way: full accessibility trees are costly (3–26 s and thousands of tokens per step), and long history makes every step slower. So context should be a compact, rolling state summary, not a raw tree or screenshot history.

### Cited Findings
- **ReALM (Apple, SIGDIAL 2024; older work):** treats reference resolution as language modelling. The screen is rebuilt from parsed entities and their locations into a purely textual layout that keeps relative positions. Entities are tagged so the model knows where they sit and what text surrounds them. The smallest ReALM model gained more than 5% absolute on on-screen references over the prior system. The approach performs roughly as well as GPT-4 on on-screen references with far fewer parameters. Stated limits: queries that depend on fine positional nuance, and non-textual on-screen entities. — [ReALM arXiv 2403.20329](https://arxiv.org/abs/2403.20329); [ACL Anthology](https://aclanthology.org/2024.sigdial-1.5)
- ReALM covers three reference types: on-screen, conversational and background entities (for example a playing alarm or music). That maps directly onto SkyFall's "it" (focused window), "that" (last thing mentioned or acted on) and background processes. — [ReALM arXiv](https://arxiv.org/html/2403.20329v2)
- **UFO2 (Microsoft, 2025; Windows, closest to SkyFall's design):** hybrid UIA + OmniParser-v2 control detection beat UIA alone with o1 (WAA 25.3% → 27.9%; OSWorld-W 24.5% → 28.6%). Vision-only OmniParser was worse than UIA (o1 WAA 20.8%). Between 27.9% and 56.7% of OmniParser detections were dropped because they overlapped UIA controls. — [UFO2 arXiv 2504.14603](https://arxiv.org/html/2504.14603v2)
- In UFO2, HostAgent decomposes the request, maps each subtask to the best-suited app, checks through UIA whether that app is running (launching it if not), and passes task context and memory to a per-app AppAgent. Ambiguity beyond that is handled through a PENDING state that asks the user. — [UFO2](https://arxiv.org/html/2504.14603v2)
- **Knowledge as context (UFO2):** one help document per task raised success rate (SR) from 23.4% to 26.6% on WAA (GPT-4o) and from 24.5% to 28.5% on OSWorld-W (o1). Self-experience (up to 3 retrieved past execution logs) gave mixed results; one case fell (o1 WAA 25.3% → 20.8%) and the paper does not explain it. — [UFO2 Table 6](https://arxiv.org/html/2504.14603v2)
- **Context cost (OSWorld-Human, 2025):** generating an accessibility tree added 3–26 s per step plus thousands of prompt tokens. The effect on step count varied: LibreOffice Calc rose from 14 to 50 steps, while OS, GIMP and Chrome used fewer. Later steps are about 3× slower than early ones because prompts carry the full history of screenshots and reflections. Planning and reflection calls are prefill-dominated. — [OSWorld-Human arXiv 2506.16042](https://arxiv.org/html/2506.16042v1)
- **Ambiguity behaviour of frontier computer-use agents (CUAs):** BLIND-ACT (ICLR 2026; 90 OSWorld-based tasks, including "assumptions under ambiguity") found that CUAs, including Claude Sonnet/Opus 4 and GPT-5, "consistently lean toward pursuing goals regardless of ambiguity". DeskCraft (EMNLP 2026, 538 desktop tasks) tests agent-initiated clarification and user interruptions. LHAW (Scale, Feb 2026) classes ambiguity as outcome-critical, divergent or benign. On SWE-Bench Pro, clarification fully recovered GPT-5.2's baseline under ambiguity. — [BLIND-ACT arXiv 2603.00187](https://arxiv.org/html/2603.00187); [DeskCraft EMNLP 2026](https://aclanthology.org/2026.emnlp-main.602.pdf); [LHAW](https://arxiv.org/html/2602.10525v1); [Scale Labs blog](https://labs.scale.com/blog/LHAW)

### Inferences
- For SkyFall, the most useful "it / that / this" signals, in priority order:
  1. The foreground window plus the focused UIA element.
  2. The last object acted on or created by the agent (recency of agent actions).
  3. The last entity named in the conversation.
  4. The cursor position and the element under the pointer ("this one" while pointing).
  5. Z-order and recently-focused window history (last 3–5).
  6. The current selection (selected text, files, layers or objects in the creative app).

  ReALM's taxonomy (on-screen / conversational / background) is a good schema. Each entry should be a short tagged line such as `[E3 window:"Blender – scene.blend" focused 2s ago]`, not raw trees. This ordering is inferred from the cited systems; no paper ranks these signals head-to-head for desktop.
- Keep a rolling "world state" block of about 300–800 tokens that SkyFall updates itself (window focus events through SetWinEventHook, UIA focus-changed events, an agent action log). It replaces screenshot or tree history in prompts, which addresses the 3× per-step slowdown from growing history in OSWorld-Human.
- Use the LHAW three-way classification as SkyFall's ask-vs-infer policy. If the referent is ambiguous and the action is outcome-critical (close an unsaved doc, delete, send), ask, or show candidate highlights and say "this one?". If the ambiguity is benign, infer and act. BLIND-ACT suggests off-the-shelf models will not do this on their own, so it has to be harness policy.
- UFO2's per-app AppAgent plus help-doc retrieval is the closest validated analogue of SkyFall's per-app guidebook. The +3–4 point SR gain from a single help doc suggests the guidebook is worth retrieving per app rather than embedding globally.

### Gaps
- Ferret-UI, ScreenAI and MM-ReAct were not fetched in this session. Their screen-understanding results are UNVERIFIED here.
- No source found that measures deictic resolution ("close it") on Windows desktops specifically, or that compares context signals (focus history vs cursor vs conversation) by ablation.
- No source found on "world-state models for desktops" with measured gains in this session.

## Q2 — Does a planner+executor split or a cascade beat a single model on accuracy and latency?

### Takeaway
The evidence is mixed but consistent. Splitting grounding (a small specialist model) from reasoning helps. Deep manager/worker hierarchies hurt both accuracy and latency once the reasoning model is strong: Agent S3 dropped S2's hierarchy and gained 13.8 points while cutting time per task by 62%. The largest accuracy gains come from three sources: code-as-action (CoAct-1 reached 60.8% in about 10 steps vs 15), parallel rollouts with a judge (Agent S3 bBoN, 72.6%, at the human level of 72.36%), and speculation (UFO2 multi-action cut steps by up to 51.5% with no SR loss). Latency is dominated by large-model planning and reflection calls, which take 75–94% of task time; grounding takes only 3–6%. A cascade should therefore keep the big model off the per-step path.

### Cited Findings
- **Hierarchy ablation (Agent S3 paper, Oct 2025; GPT-5 on OSWorld):**

  | Config | SR | LLM calls/task | Time/task |
  |---|---|---|---|
  | Agent S2 (manager/worker hierarchy) | 48.8% | 73.6 | 2,367 s |
  | S2 with no hierarchy | 57.9% | 41.4 | 1,133 s |
  | Agent S3 (flat policy that replans at any time, plus a coding agent in the action space) | 62.6% | 35.1 | 891 s |

  Average time per task for S3 is about 891 s (median 626 s) at about $0.72. — [Agent S3 arXiv 2510.02250](https://arxiv.org/html/2510.02250v2)
- **Behavior Best-of-N (bBoN):** 10 rollouts, each summarized as a behaviour narrative, then a judge picks one. Results: 69.9% with GPT-5; 72.6% with GPT-5 + Claude Opus 4.5 (Opus writes the narratives, GPT-5 selects); human level is 72.36%. Mixing different models' rollouts helps. Costs: narratives take about 433 s per task and judging about 226 s, and the full N=10 run took about 17.5 h wall-clock. WindowsAgentArena: S3 alone 50.2%, bBoN N=3 56.6%. AndroidWorld: 68.1% → 71.6%. A cheaper backbone (GPT-5 Mini) only went from 49.8% to 60.2%. — [Agent S3](https://arxiv.org/html/2510.02250v2); [repo README](https://raw.githubusercontent.com/simular-ai/Agent-S/main/README.md)
- **Agent S2 Mixture of Grounding (2025; older):** the reasoning model writes subgoals and routes each action to a grounding expert (visual, textual or structural), with proactive replanning after each subtask. With Claude-3.7-Sonnet it scored 27.0% at 15 steps and 34.5% at 50 steps on OSWorld. That is 18.9% and 32.7% relative over Claude Computer Use and UI-TARS. — [Agent S2 arXiv 2504.00906](https://arxiv.org/html/2504.00906v1)
- **Code-as-action (CoAct-1, Salesforce/USC, ICLR 2026):** an Orchestrator delegates to either a GUI Operator or a Programmer agent. It reached 60.76% on OSWorld vs GTA-1 53.07% and Agent S2.5 55.98%, and 52.5% on WindowsAgentArena. It averages 10.15 steps vs about 15 for GTA-1. Gains were largest in LibreOffice Calc and multi-app workflows. — [CoAct-1 arXiv 2508.03923](https://arxiv.org/html/2508.03923v3); [VentureBeat](https://venturebeat.com/ai/salesforces-new-coact-1-agents-dont-just-point-and-click-they-write-code-to-accomplish-tasks-faster-and-with-greater-success-rates)
- **UFO2 GUI+API actions (Office tasks, OSWorld-W):** SR rose from 16.3% to 24.5% (o1) and the average number of steps fell from 16.0 to 6.6 (−58.5%). — [UFO2 Table 5](https://arxiv.org/html/2504.14603v2)
- **UFO2 speculative multi-action** (predicts several actions and validates them with lightweight UIA control-state checks):
  - OSWorld-W, o1: 6.80 → 3.30 steps, SR 24.5% → 26.5%.
  - OSWorld-W, GPT-4o: 13.3 → 7.4 steps.
  - WAA: about 10% fewer steps.

  — [UFO2 Table 7](https://arxiv.org/html/2504.14603v2)
- **UFO3 Galaxy (Nov 2025):** DAG orchestration across devices cut end-to-end latency by 31% vs a sequential baseline, with 70.9% task success on its 55-task NebulaBench. — [UFO3 arXiv 2511.11332](https://arxiv.org/abs/2511.11332v2)
- **Where latency goes (OSWorld-Human):**
  - Planning takes 49–59% of task time and reflection 16–45% (together 75–94%). Grounding takes 3–6%, with a fixed 12-token output.
  - Top agents take 1.4–2.7× more steps than needed. Agent S2 took 12 min on a task a human does in under 30 s.
  - Grouping actions that share one screenshot cut steps, e.g. Calc 13.6 → 5.9 and Impress 8.5 → 4.5.

  — [OSWorld-Human](https://arxiv.org/html/2506.16042v1)
- **Speculative Actions (Columbia, ICLR 2026 oral):**
  - Method: a fast model guesses the agent's next actions and runs them early; a result is kept only if it matches what the agent actually chooses. Side effects are limited to idempotent, reversible or sandboxed actions.
  - Results: next-action prediction up to 55% accurate, with "meaningful" end-to-end latency cuts. A lossy variant was tested in an OS setting.
  - Follow-ups: "Speculate with Memory" (Salesforce, Jul 2026) reports +19–39% relative accuracy in action prediction; AOSpec (arXiv 2608.00881) co-speculates actions and observations.

  — [Speculative Actions arXiv 2510.04371](https://arxiv.org/abs/2510.04371); [Speculate with Memory 2607.12236](https://arxiv.org/abs/2607.12236); [AOSpec](https://arxiv.org/pdf/2608.00881)
- **General LLM routing and cascades (not agent-specific; older):** FrugalGPT reports up to 98% cost savings while matching the best single LLM's performance, but on specific benchmarks; a secondary source says 50–73% on others. RouteLLM is reported at more than 85% cost reduction on MT-Bench at 95% of GPT-4 quality, with about 14% of queries sent to the strong model. Lower savings are reported on MMLU (45%) and GSM8K (35%); those figures come from secondary sources and were not confirmed against the paper. — [FrugalGPT TMLR](https://lchen001.github.io/papers/2024_FrugalGPT_TMLR.pdf); [RouteLLM arXiv 2406.18665](https://arxiv.org/html/2406.18665v4); [LMSYS blog](https://lmsys.org/blog/2024-07-01-routellm/)

### Inferences
- For SkyFall, "mixture of models" should mean the following, not a deep manager→worker→grounder chain, which S3 showed is slower and less accurate:
  - A single flat, strong reasoning model that replans each step and can call code tools.
  - A cheap or local grounding and execution path.
  - Speculation or prediction to hide latency.
  - Escalation to a bigger model only on failure, uncertainty or a creative-app procedure.
- SkyFall already acts on numbered UIA controls, which is textual and structural grounding. That puts it in the cheap 3–6% grounding regime, so the latency to fight is the reasoning call. Concretely:
  - Keep the fast model (flash-lite) per step.
  - Send multi-action batches per observation (UFO2 and OSWorld-Human grouping both show about 2× fewer steps).
  - Call the big model (Gemini 3.x Pro, GPT-5.x or Claude through their APIs) only to plan or rewrite the plan for vague or multi-app goals, and on verification failures.
- Code-as-action is the biggest lever for creative apps: bpy for Blender, the DaVinci Resolve Python API, ExtendScript/UXP for Photoshop, ReaScript for Reaper. CoAct-1 and UFO2 API actions both cut steps by about 30–58% while raising SR. "Add two more cubes" is one bpy call, not 20 clicks.
- bBoN-style parallel rollouts give the highest accuracy, but at minutes per task they cannot run in real time. They suit offline learning of routines, the guidebook and self-experience, not live voice turns.
- Speculative Actions fits voice. While the user is still speaking, a small model can pre-compute likely next actions or pre-fetch context (open menus are not safe; reading UIA, pre-planning and warming the big model's prompt cache are). Only reversible or read-only steps should run speculatively, which matches the AGENTS.md safety rules.

### Gaps
- GTA1, Jedi and OpenCUA were not fetched in this session. GTA1's number appears only indirectly (OSWorld 53.07% as cited by CoAct-1; 63.4% with GPT-5 as cited by the Agent S3 paper). Numbers for OpenCUA, Jedi, Cradle and OS-Copilot/FRIDAY are UNVERIFIED here.
- No paper found that measures per-step latency for a planner+grounder split against a single native CUA model on the same hardware. The Speculative Actions paper gives "up to 55%" prediction accuracy but the exact latency reductions were not extracted.
- RouteLLM- or FrugalGPT-style routing has not been evaluated on GUI agent benchmarks in anything found.

## Q3 — What is the best realistic laptop + cloud stack as of Dec 2026, and what do the benchmarks say?

### Takeaway
Frontier single models now sit at or above human level on OSWorld-Verified (about 85–86% from multiple aggregators; one claim of 90.2% is unverified), against a human baseline of about 72.36%. Open frameworks with GPT-5-class backbones reach about 63–73%. Windows-specific results are much lower: WindowsAgentArena peaks around 50–57% in published papers. Grounding on professional high-resolution apps (ScreenSpot-Pro) is still the weak spot, at about 60–68% for open methods. Wall-clock per task is still minutes, not milliseconds. For a laptop the realistic stack is:
- Gemini 3.5 Flash with built-in computer use, or flash-lite, as the per-step actor.
- UIA-first grounding with vision fallback.
- Code/API actions for creative apps.
- A stronger cloud model for planning only.

### Cited Findings
- **OSWorld-Verified top (sources disagree):**
  - Developers Digest (as of Oct 17, 2026): Claude Fable 5 [1m] at 86.0%.
  - BenchLM (Oct 29, 2026): Qwen3.8 Max at 86.1%, Claude Fable 5 at 85%. It notes the top models cluster within 1.1 points (near saturation).
  - Yutori and Presenc (Aug 2026): "Intelligence-Indeed Agent" at 90.2%, not verified.
  - The leaderboard lists the same model at different max-step limits (15/50/100), so entries are not directly comparable. Human baseline is about 72.36%.

  — [Developers Digest](https://www.developersdigest.tech/benchmarks/osworld); [BenchLM](https://www.benchlm.ai/benchmarks/osworld-verified); [Presenc](https://presenc.ai/research/osworld-computer-use-leaderboard-2026); [AgentMarketCap on April 2026 open/closed gap](https://agentmarketcap.ai/blog/2026/07/13/osworld-verified-april-2026-claude-mythos-holo3-closed-open-weight-gap)
- **Open frameworks:** Agent S3 + GPT-5 at 62.6%; bBoN at 72.6%; CoAct-1 at 60.8%. — [Agent S3](https://arxiv.org/html/2510.02250v2); [CoAct-1](https://arxiv.org/html/2508.03923v3)
- **WindowsAgentArena:**
  - Agent S3 (GPT-5): 50.2%; bBoN N=3: 56.6%.
  - CoAct-1: 52.5%.
  - UI-TARS-1.5: 42.1%.
  - UFO2 + o1: 30.5% (early 2025; older).
  - Operator alone: 20.8%.

  — [Agent S3](https://arxiv.org/html/2510.02250v2); [UFO2](https://arxiv.org/html/2504.14603v2)
- **AndroidWorld:** Agent S3 + bBoN at 71.6%. — [Agent S3](https://arxiv.org/html/2510.02250v2)
- **ScreenSpot-Pro:**
  - Original best was 18.9% (2025).
  - Chain-of-Ground (Dec 2025, training-free) reports 68.4%, +4.1 over the prior best, GTA1-32B.
  - POINTS-GUI-G-8B (Feb 2026) reports 59.9%.
  - llm-stats lists GPT-5.2 at 86.3%, self-reported and unverified.

  — [ScreenSpot-Pro arXiv](https://arxiv.org/html/2504.07981v1); [Chain-of-Ground arXiv 2512.01979](https://arxiv.org/pdf/2512.01979v1); [POINTS-GUI-G arXiv 2602.06391](https://arxiv.org/html/2602.06391); [llm-stats](https://llm-stats.com/benchmarks/screenspot-pro)
- **Gemini:**
  - Gemini 2.5 Computer Use (Oct 2025; older) was reported at 70%+ accuracy and about 225 s latency on browser tasks, and was not optimized for desktop OS control.
  - Gemini 3.5 Flash (Jun 24, 2026) has computer use built in as a tool, covers browser, mobile and desktop, and is Google's "best performance yet". No public scores or latency were in the text. It offers optional Confirmation (asks before sensitive or irreversible actions) and Auto-stop (on detected prompt injection) safeguards. Reference implementation: google-gemini/computer-use-preview. The API docs show model names such as gemini-3.6-flash and 3.8-flash, so the exact model ID should be checked.

  — [Gemini 2.5 CU blog](https://blog.google/technology/google-deepmind/gemini-computer-use-model/); [Gemini 3.5 Flash CU blog](https://blog.google/innovation-and-ai/models-and-research/gemini-models/introducing-computer-use-gemini-3-5-flash/); [Gemini API computer-use docs](https://ai.google.dev/gemini-api/docs/computer-use.md.txt)
- **OpenAI Operator/CUA (2025; older):** asks for confirmation before state-changing actions such as purchases and emails. It is trained to proactively hand control back to the user for logins, payments and CAPTCHAs. A prompt-injection pause ("Mark safe and resume") has been observed. No documented policy for ambiguous instructions was found. — [o3 CUA system card](https://cdn.openai.com/pdf/4375e605-f9a6-438d-bcc8-190599c183a6/o3_cua_system_card.pdf); [Operator system card](https://openai.com/index/operator-system-card); [Introducing Operator](https://openai.com/index/introducing-operator/); [Simon Willison](https://simonwillison.net/b/8444)

### Inferences
- **Recommended SkyFall stack, Dec 2026** (inferred from the evidence above):
  1. **Ears/voice:** Gemini Live, as now. Emit a streaming partial transcript to a speculation lane that resolves referents and pre-fetches UIA and app state before end-of-utterance.
  2. **Per-step actor:** keep flash-lite or Gemini 3.5 Flash on the numbered-UIA action space. Allow multi-action batches per observation and verify with UIA state checks (UFO2-style).
  3. **Planner/escalation:** a stronger model, called only for vague or multi-app goals, creative procedures or repeated failures. Options are Gemini 3.x Pro via the Gemini API, GPT-5.x, or Claude. Note that consumer chat subscriptions (ChatGPT Plus, Gemini Pro, Claude Pro) generally do not include API access. Using them programmatically needs separate API keys or vendor CLIs/SDKs that accept subscription login; this needs checking per vendor and was not verified here.
  4. **Creative apps:** code-as-action adapters (bpy, Resolve scripting, UXP/ExtendScript, ReaScript), plus guidebook and help-doc retrieval. Fall back to GUI only where no API exists.
  5. **Ask-vs-infer:** a harness policy following LHAW's outcome-critical / benign split, plus confirmation for irreversible actions, as Operator and Gemini do.
- "Within milliseconds" is not achievable for full tasks with any published system; even the best agents take minutes per OSWorld task. Sub-second feel can come from:
  - Speculation during speech.
  - Pre-computed routines that skip the LLM entirely.
  - API or code actions instead of click chains.
  - Keeping the big model off the per-step loop.

### Gaps
- Anthropic computer-use and Microsoft Copilot Actions documents on ask-vs-infer were not fetched in this session.
- The "OpenAI Skydive" product was not found in this session's searches. Its existence and architecture are UNVERIFIED.
- No per-step latency figures were found for Gemini 3.5 Flash computer use or for the Fable 5 / Qwen3.8 OSWorld entries.
- The official os-world.github.io results tab and the Windows Agent Arena leaderboard were not fetched directly. The 90.2% vs 86% discrepancy is unresolved.
