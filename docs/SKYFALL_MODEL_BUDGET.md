# Model routing and token budget

16 December 2026 · [Architecture decision](SKYDIVE_ARCHITECTURE_RESEARCH.md) · [Interaction cases](SKYDIVE_INTERACTION_STUDY.md)

**Start with one conversation and a local executor.** Additional model calls must resolve a specific uncertainty. Only the executor changes desktop state. The application needs to remember what happened even when a provider drops context.

## Proposed assignment

| Role | First route | Escalate when | Proposed limit per decision |
| --- | --- | --- | --- |
| Stop, takeover, mic, feedback, state and policy enforcement | Local Rust and Python | Never delegate authority | Zero cloud calls |
| Window, tab, field, note, layer, track and result readback | Local adapter, UIA, bounded OCR | Structured evidence is missing or contradictory | Zero additional model calls on the usual path |
| Conversation and correction | Existing Gemini 4 Live, minimal reasoning, one active session | Compare GPT-Live for interruption and GPT-Realtime for multimodal tool use after baseline | One active voice provider. Keep only relevant state changes |
| Typed-only work | Deterministic local operations, then a compact text request for ambiguous intent | Need visual context or planning | No microphone and no persistent audio session. Target 600 input and 120 output tokens for a simple decision |
| Name resolution | Explicit corrections, session vocabulary and current candidates | Compare local quantized speech recognition on an ambiguous phrase, then ask on a genuine tie | One short local retry, no standing second transcription service |
| Ambiguous controls | Short candidate list with roles, labels and IDs. Compare Gemini 3.8 Flash and 4 Hydrogen | One targeted crop if structured evidence fails | One resolver up to 600 input and 80 output, then one crop with its own measured image cost |
| High-consequence action | Local policy plus explicit human review as required | Retain the proven verifier during shadow evaluation | No automatic switch to a weaker policy. If unavailable or uncertain, pause |
| Deep planning | Typed workflow templates and existing app capabilities | Gemini 4 Carbon only for complex novel work with a budget, or an authorized existing planner | One proposal with a starting cap of 2,000 input and 500 output. Revalidate each step locally |

The limits are experimental targets, not measurements or provider limits. If accuracy suffers, improve the evidence or increase the budget for that class. Do not silently truncate names, important constraints, safety instructions or a partially completed plan. Keep a deterministic compact task summary outside the provider. UI text, documents and browser content provide evidence and cannot authorize an operation.

## What is actually known about this project

I measured local strings and compact schema serialization. The [Google token guide](https://ai.google.dev/gemini-api/docs/tokens) gives about four characters per token as a rough reference. The table shows sensitivity at four and three characters per token, rounded up. JSON, Unicode and provider serialization can differ materially. These values are **not billed counts**.

| Local item | Characters | Approximate tokens | Interpretation |
| --- | ---: | ---: | --- |
| [Live instruction](../python/skyfall_brain/providers/gemini_live.py) | 1,914 | 479–638 | Session configuration |
| Nine compact tool declarations | 5,982 | 1,496–1,994 | Local serialization, actual wire size can differ |
| [Tier 2 policy prefix](../python/skyfall_brain/safety/policy_guard.py) | 19,918 | 4,980–6,640 | Applies only when the verifier is called |
| Core policy within that prefix | 1,685 | 422–562 | Candidate for an equivalence test |
| Example compact browser state | 166 | 42–56 | Synthetic illustration, no real profile contents |

The policy prefix includes 74 nearly identical checklist entries. The difference between the full prefix and core is 18,233 characters, or 91.54% of the prefix. Preserve the actual rules and unique checklist meaning. Compare the two versions on identical allow, confirm and deny cases before replacing anything. The verifier can also send 25 UIA nodes. Restrict context to relevant evidence and avoid private field contents.

At the four-character estimate, 4,980 Hydrogen input tokens cost about $0.00747 uncached or $0.000374 on a full discounted read. A 422-token uncached core costs $0.000633. The padded prefix only beats the short one on input price above roughly **96.3%** fully discounted reads under these simplified rates. Partial hits, write costs, prompt processing latency and safety quality change that decision. [Google’s caching documentation](https://ai.google.dev/gemini-api/docs/caching) explains the 4,096-token threshold and upcoming January 12, 2027 changes. Verify hits in usage metadata. The threshold alone does not establish a discount.

The [visual grounder](../python/skyfall_brain/providers/visual_grounder.py) can start an additional model after 550 ms. Four models across candidate, coarse and refinement calls can yield up to 12 request starts on one hard target along that path. This is a structural upper bound for those three stages, not evidence of twelve charges. Cancellation may occur after a provider starts processing. Instrument attempts, cancelled requests and usage separately. Avoid always racing several models and invoking a CLI on the interactive path.

## Pricing scenarios

Standard paid rates in USD per million tokens unless marked per minute. Prices are from [Google’s rate card](https://ai.google.dev/gemini-api/docs/pricing) and [OpenAI’s rate card](https://developers.openai.com/api/docs/pricing) as reviewed on 16 December. Check eligibility and quotas separately. Subscription entitlement is not an API budget.

| Model | Input | Output | Implication |
| --- | --- | --- | --- |
| Gemini 4 Live | Text $0.75, audio $3, image/video $1 | Text $4.50, audio $12 | Account for retained context, generated speech and transcripts |
| Gemini 3.8 Flash | $0.75 | $3.75 | Promotional through 31 December 2026, then $1.50 and $7.50 |
| Gemini 4 Hydrogen | $1.50 | $7.50 | $0.075 for eligible cached reads |
| Gemini 4 Carbon | $4 | $20 | Paid only. Keep out of routine targeting |
| GPT-Realtime 2.1 mini | Text $0.60, audio $10, image $0.80 | Text $2.40, audio $20 | Compare whole tasks including modality tokenization |
| GPT-Realtime 2.1 | Text $4, audio $32, image $5 | Text $24, audio $64 | Quality comparison if the mini model misses corrections |
| GPT-Live 1.1 | $0.05/min active, $0.02/min standby | Backend extra | Full-duplex conversation with client delegation |

[GPT-Live](https://developers.openai.com/api/docs/guides/live) is particularly relevant to the demo. The voice interaction can continue while a separate backend works. SkyFall can own that backend and decide what to cancel when a correction arrives. This is a candidate for the speech layer alone. A five-minute session with three active and two standby minutes costs $0.19 before backend work. [Realtime](https://developers.openai.com/api/docs/guides/realtime) is a separate comparison. No provider trial or migration was performed here.

- A hypothetical 600-input, 80-output text decision costs $0.00075 on Flash today, $0.00150 on Hydrogen and $0.00400 on Carbon. For 100 such decisions that is $0.075, $0.15 and $0.40 before retries. In January Flash loses this price advantage at the published rates.
- A 2,000-input, 500-output Carbon plan is $0.018. Paying that once for a complex task can be reasonable. Replanning every mouse step multiplies it.
- Six ten-second microphone intervals produce about 1,500 unique input audio tokens at 25 tokens per second. With six turns retaining all earlier audio, the input total is 250 × (1+2+3+4+5+6) = 5,250, or $0.01575. Three transmitted seconds per turn yields 1,575 tokens or $0.004725 under the same assumptions. These are audio-input-only scenarios. They exclude tools, video, transcript text, model output and compression. Do not clip short names or interruptions to reach that number.

[Live billing guidance](https://ai.google.dev/gemini-api/docs/live-api/best-practices) describes retained-context rebilling, charged silence and separate transcription output. The [adapter](../python/skyfall_brain/providers/gemini_live.py) requests audio by default plus both transcriptions and uses sliding compression without explicit thresholds. Muting local playback does not establish savings. Test a typed-only text route and compare the current compression defaults against a 25,000-token trigger with an 8,000-token retained window. Verify retained names, approvals and pending goals with long sessions. Discard stale approvals locally regardless of model memory.

One paced uploader should enforce the [one-frame-per-second Live limit](https://ai.google.dev/gemini-api/docs/live-api/capabilities). Prefer small structured results and changed relevant regions for a specialist. Never estimate image spend from JPEG bytes. [Live tools](https://ai.google.dev/gemini-api/docs/live-api/tools) default to non-blocking on Gemini 4 Live. Omitting the behavior field does not force blocking. In minimal mode compare explicit blocking for tightly dependent steps with non-blocking operation IDs. Higher reasoning levels require non-blocking tools. Keep the single-writer and cancellation rules in either case.

## How to verify cost without sacrificing quality

1. For every session, task, turn and request, record opaque IDs, provider, model, role, reason for escalation, attempt number, outcome, elapsed stages and usage availability. Do not persist raw microphone audio, images, document text, personal tab titles, keys or full user prompts.
2. Read the installed SDK’s Live usage metadata. Collect prompt and response token counts and modality details, cached content, thoughts, tool prompt and total counts where present. Distinguish per-event snapshots from deltas using a controlled short session and reconcile with provider totals. Avoid adding fields already included in totals. Treat missing usage as unknown. Track standby and active seconds for time-priced products.
3. Replay the same scenes with fixed typed intent, then recorded speech with consent, then full interaction. Compare voice recognition, entity choice, target selection, execution and readback separately. Vary one feature at a time. Include long pauses, interruptions, a hidden tab, the Photoshop retake, multiple notes and Resolve undo.
4. Report **all billed costs including failed attempts divided by independently verified successes**, plus per-family success, unsafe actions, incorrect names, unnecessary questions, correction recovery, p50/p95 latency and missing usage. Compare paired outcomes. Reject cheaper routes that regress safety or quality. If evidence is inconclusive, retain the stronger baseline.

**Measurement limits.** Existing logs do not provide historical per-turn token counts for the failed session. Automatic approval review rejected sending internal instructions and tool schemas to an external countTokens endpoint without authorization. That request was not sent. Local measurements and published prices replace it. Research used the approved 25 vidIQ credits once, short separate research assignments for browser and model evidence, and targeted checks against the local recording. Exact token consumption for this research conversation and its workers is unavailable.
