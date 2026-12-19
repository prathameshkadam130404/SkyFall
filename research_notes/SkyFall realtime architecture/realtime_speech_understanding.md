# Real-time incremental speech understanding for SkyFall (as of 2026-12-19)

Scope: Can the "brain" follow speech live, predict intent, and start working before the user stops talking? Covers streaming ASR, incremental NLU/early intent, end-of-turn detection, full-duplex models, speculative tool calls, and shipped products.
SkyFall baseline for comparison: it waits for end of speech. Gemini Live transcript median is 1.77 s, then a tool call takes about 1.1 s, then the task agent acts.
Method note: 15 tool calls (searches and fetches). Most latency figures are vendor-reported. Items I could not verify this session are listed under Gaps rather than stated as fact.

---

## Q1. How early can intent be reliably predicted, and with what error rate?

### Takeaway
On short, single-intent commands, intent can often be guessed from roughly half to three-quarters of the utterance. Two things undercut this in practice. Accuracy on prefixes is inflated by dataset artifacts. Real speech contains self-corrections, which all current systems handle badly: the best production model still fails over 40% of them. Early prediction is worth using for **preparation** (read-only work). It is not reliable enough to **commit** irreversible actions before the user has finished.

### Cited Findings
- **Incremental SLU (pre-LLM, older 2019–2021):** an RNN intent model was run on a continuous word stream from ATIS/Snips with no utterance boundaries. Intent accuracy at its first confident firing was "high and close to the accuracy at Oracle EOS". Detections came statistically significantly earlier than an offline system (p<0.005). — [Shivakumar et al., SLT 2021 / arXiv 1910.10287](https://arxiv.org/pdf/1910.10287)
- **Streaming end-to-end SLU:** this model predicts intents "as soon as enough evidence accumulates" and reaches about 97% intent accuracy on multi-intent Fluent Speech Commands. That is a narrow command dataset. — [Potdar et al., IJCAI 2021](https://www.ijcai.org/proceedings/2021/0538.pdf)
- **Caveat on prefix accuracy:** "Not So Fast, Classifier" argues that scoring partial-utterance intent against the *final* label is problematic. A classifier that is right very early may be overfitting dataset artifacts. — [NLP4ConvAI 2021](https://aclweb.org/anthology/2021.nlp4convai-1.6.pdf)
- **On-device speculative voice agent (2026):** a rule-based predictor first fires after seeing **50.6%** of the utterance (word-prefix variant) or **70.6%** (clause-prefix variant). Tool-request F1 rose from 44.8% (cascaded baseline) to 60.6% with speculation. 47.7% of needed tool results were already cached ("ready rate"). The paper does not give F1 for the prefix variants alone. — [Hiding Tool Latency… arXiv 2610.07641](https://arxiv.org/html/2610.07641)
- **Heartbeat Thinking (2026):** the correct tool call is started on average **4.37 s before speech end** on FDBench, up from 2.74 s for a windowed baseline. In **4.0%** of recordings the final answer used erroneous or outdated speculative results even though the tool-call arguments were correct. — [arXiv 2610.26233](https://arxiv.org/html/2610.26233)
- **Production models on disfluent speech (Full-Duplex-Bench v3, Apr 2026):** pass@1 on self-correction scenarios was GPT-Realtime 0.588, Gemini Live 2.5 0.471, Gemini Live 3.1 0.353, Ultravox 0.353, Grok 0.294, and a cascaded pipeline 0.176. The authors write that "Even GPT-Realtime… fails on over 40% of self-correction scenarios." — [arXiv 2604.04847](https://arxiv.org/html/2604.04847v1)
- **Same benchmark, pre-emptive tool calls** (calls fired before the user finished): GPT-Realtime 10.8%, Gemini 2.5 17.9%, Gemini 3.1 16.9%, Grok 41.6%, Ultravox 23.2%. In one case study, Gemini Live 3.1 fired a call at −2.27 s and locked in a stale destination. — [arXiv 2604.04847](https://arxiv.org/html/2604.04847v1)
- **LLMs on incomplete prompts:** LiveMind reports 59–84% lower response latency on MMLU/MMLU-Pro by running inference while the input streams in. The figures differ between paper versions. The authors also warn that LLMs fine-tuned on complete dialogues degrade when given incomplete input. — [LiveMind arXiv 2406.14319](https://arxiv.org/html/2406.14319v2)

### Inferences
- For SkyFall commands like "close the Chrome window with the PDF", the verb and app are usually known around 50–70% through the utterance. That is enough to start focusing, screenshotting, and building the UIA tree. It is not enough to click.
- Self-corrections ("open Word… no, Excel") are the dominant failure mode. A design that can **revise or cancel** speculative work is mandatory.
- Treat "predicted intent" as a probability that gates *preparation*. Gate *commit* on end of turn plus confirmation of the final transcript.

### Gaps
- No found study measures early intent accuracy on **desktop-control commands** or **Indian-English / Hindi-Marathi code-switched** speech. SkyFall would have to build its own eval from logged sessions.
- The PredGen paper (arXiv 2506.15556) is cited by the 2026 papers but I did not read it. No numbers are given here.

---

## Q2. Which streaming ASR gives the best partial-transcript latency and accuracy, cloud and local (incl. Indian English and Hindi/Marathi code-switching)?

### Takeaway
In the cloud, the leaders on partial latency are ElevenLabs Scribe v2 Realtime, Cartesia Ink-2, AssemblyAI Universal-Streaming / U3 and Deepgram Flux, all at roughly 70–500 ms. For Indic code-switching, Sarvam Saaras (v3/v4) is the specialist (vendor claims). Gemini now has a dedicated streaming transcriber with interim hypotheses and code-switching. Locally on a 16 GB Windows laptop, Kyutai STT-1B (fixed 0.5 s delay) and Moonshine v2 are the realistic open options, but neither covers Hindi or Marathi.

### Cited Findings
**Cloud**
- **Artificial Analysis AA-WER Streaming (June 2026, independent)**, measured as WER against time to the first partial after end of speech:
  - ElevenLabs Scribe v2 Realtime: 3.65% WER, **0.13 s**
  - Cartesia Ink-2: 4.33%, **0.07 s**
  - AssemblyAI U3 Realtime Pro: 4.46%, 0.47 s

  — [Artificial Analysis](https://artificialanalysis.ai/de/articles/new-streaming-speech-to-text-benchmark-aa-wer-streaming)
- **Pipecat open STT benchmark:** AssemblyAI universal-streaming-english at 3.49% WER and **256 ms median time-to-first-speech**. — [pipecat-ai/stt-benchmark](https://github.com/pipecat-ai/stt-benchmark)
- **AssemblyAI's guidance on metrics:** measure partial speed as *emission latency*, and agent responsiveness as *time-to-complete-turn*. TTFT is not a good metric for streaming STT. — [AssemblyAI docs](https://assemblyai.com/docs/streaming/benchmarks)
- **Deepgram Flux** is an ASR model with built-in end-of-turn detection:
  - ~260 ms end-of-turn detection; p90 1 s and p95 1.5 s (vendor figures, percentiles inconsistently defined)
  - `eot_threshold` defaults to 0.7
  - The *Eager EoT* mode starts LLM work on medium-confidence transcripts. It saves 100–200 ms at the cost of **50–70% more LLM calls**.
  - Vendor claims 200–600 ms faster agent response and about 30% fewer false interruptions.

  — [Deepgram Flux launch](https://deepgram.com/learn/introducing-flux-conversational-speech-recognition), [Eager EoT docs](https://developers.deepgram.com/docs/flux/voice-agent-eager-eot), [Flux quickstart](https://developers.deepgram.com/docs/flux/quickstart)
- **Gemini streaming transcription:**
  - The Gemini docs describe a speech-to-text-only Live model that emits `interim_input_transcription` ("low-latency, speculative partial hypotheses") while the user speaks, then a final `input_transcription`.
  - It auto-detects 88 languages, **including code-switching**, and Hindi (`hi-IN`).
  - VAD modes: automatic, **hybrid** (client signals end of speech via `audio_stream_end` for "zero-latency turn finalization"), and manual.
  - No numeric latency is published.

  — [Gemini Live transcribe docs](https://aistudio.google.com/docs/live-api/live-transcribe?hl=en)
  - **Naming conflict:** the docs page names the model `gemini-transcribe-live-1`. A search summary of the Vertex docs called it `gemini-3.5-transcribe-live` (preview). Check before use.
- **Gemini Live default server VAD:** community reports say it ends a turn after a few hundred ms of silence and splits pause-heavy speech into new turns. The workaround is manual or hybrid activity signalling, which Google's guide also recommends for 3.1 Flash Live. — [Google AI forum](https://discuss.ai.google.dev/t/live-api-realtime-audio/172306), [Live API guide](https://ai.google.dev/gemini-api/docs/live-guide?authuser=2)
- **Sarvam Saaras v3 (Indic):**
  - Under 150 ms time-to-first-token in Fast mode (under 250 ms on the Hindi page), with WebSocket streaming modes.
  - Handles Hindi/English/regional switching mid-sentence and has a `codemix` output mode.
  - Sarvam claims it beats GPT-4o Transcribe, Gemini 3 Pro, Deepgram Nova-3 and Scribe v2 on IndicVoices (19.31% WER). Vendor claim.

  — [Sarvam ASR](https://www.sarvam.ai/speech-to-text), [Sarvam streaming docs](https://docs.sarvam.ai/api/api-guides-tutorials/speech-to-text/streaming-api)
- **Sarvam Saaras v4:** a 3B hybrid state-space decoder covering all 22 Indian languages, with streaming partials. Reported noisy-audio error is under half that of Nova-3 and GPT-4o Transcribe (secondary source). — [AlphaSignal](https://alphasignal.ai/news/sarvam-s-saaras-v4-brings-all-22-indian-languages-into-one-asr-model), [Sarvam blog](https://www.sarvam.ai/blogs/introducing-saaras-v4)

**Local / on-device**
- **Kyutai STT (delayed streams modeling):**
  - `stt-1b-en_fr` transcribes each word a fixed **500 ms** after it is spoken and includes a semantic VAD, but only in the Rust server.
  - `stt-2.6b-en` has a 2.5 s delay.
  - The Rust server requires CUDA.
  - English and French only.

  — [kyutai.org/stt](https://kyutai.org/stt), [delayed-streams-modeling repo](https://github.com/kyutai-labs/delayed-streams-modeling)
- **Kyutai STT 2.6B offline accuracy:** 6.40 average WER on the Open ASR Leaderboard. This is a batch figure, not streaming. — [Open ASR Leaderboard arXiv 2510.06961](https://arxiv.org/html/2510.06961v1)
- **Moonshine v2:** an "ergodic streaming encoder" with sliding-window attention for bounded low-latency inference. It targets a 250 ms voice-delay limit for interactivity. — [arXiv 2602.12241](https://arxiv.org/html/2602.12241)
- **NVIDIA:** Parakeet is offered in CTC and RNN-T variants for streaming. An on-device study (Parakeet TDT, Canary, Conformer-T, Qwen3-ASR) found **Nemotron Speech Streaming** strongest for real-time use. — [NVIDIA FAQ](https://perspectives.nvidia.com/nemotron-speech/task/faq/asr-models-streaming-transcription-real-time-agent-response/), [arXiv 2604.14493](https://arxiv.org/html/2604.14493v2)

### Inferences
- **Best fit for SkyFall today:** keep Gemini but switch to the streaming transcriber with **hybrid VAD**. The local Rust endpointer sends `audio_stream_end`, and interim hypotheses feed the speculative planner. This removes most of the 1.77 s wait without changing vendor. If Hindi or Marathi mixing matters a lot, A/B test against Sarvam Saaras streaming.
- **A Deepgram Flux-style "eager EoT" signal** is the cleanest proven primitive for "start thinking before the user is done". The trade is a 50–70% overhead in LLM calls.
- **Local ASR is fine for English partials as a "fast lane"** (Kyutai 1B on CUDA, or Moonshine). It cannot be the only lane for Indic code-switching.

### Gaps
- No independent head-to-head of partial latency for Kyutai, Parakeet, Moonshine and sherpa-onnx on Windows was found. sherpa-onnx Windows support was not covered by results.
- No numbers found for OpenAI gpt-realtime / gpt-4o-transcribe delta latency (not fetched this session).
- No independent benchmark for Indian-English or Marathi streaming. Sarvam's claims are vendor-only.

---

## Q3. Semantic turn detection / end-of-turn prediction: what exists and how fast is it?

### Takeaway
Small audio-native turn classifiers now run in about 3–65 ms. Pipecat Smart Turn v3 is ~8M parameters (Whisper-Tiny base, int8) at 12 ms on CPU. Deepgram Flux builds end-of-turn into the ASR. A semantic end-of-turn detector replaces SkyFall's fixed silence timeout and is the cheapest proven latency win.

### Cited Findings
- **Pipecat Smart Turn v3:**
  - About 8M parameters, Whisper-Tiny base with a linear head, int8 CPU build (~8 MB).
  - **12 ms CPU inference** (vendor headline); 3.3 ms on L40S and 6.6 ms on T4; ~65 ms end-to-end in Pipecat Cloud.
  - Multilingual, open-source. v3.1 improved accuracy.

  — [Daily blog](https://www.daily.co/blog/announcing-smart-turn-v3-with-cpu-inference-in-just-12ms/), [smart-turn repo](https://github.com/pipecat-ai/smart-turn), [v3.1 blog](https://www.daily.co/blog/improved-accuracy-in-smart-turn-v3-1/)
- **LiveKit end-of-turn detector, independent Spanish phone study:** in 31.2% of responses the detector decided the speaker wasn't finished and waited its 2.5 s maximum. Median response latency was 474 ms behind Pipecat. One language and one setup only. — [arXiv 2611.19118](https://arxiv.org/pdf/2611.19118)
- **Deepgram Flux end-of-turn:** see Q2 (~260 ms, p95 1.5 s, configurable threshold, eager EoT). — [Deepgram](https://deepgram.com/learn/introducing-flux-conversational-speech-recognition)
- **Talon Voice:** the default silence timeout is 0.3 s (earlier 0.15 s). Commands are processed only after VAD detects that silence. — [Talon wiki](https://talon-wiki-refactor.netlify.app/Quickstart/Speech%20Engines)
- **Heartbeat Thinking** uses plain VAD with an 800 ms minimum silence as its handoff trigger. — [arXiv 2610.26233](https://arxiv.org/html/2610.26233)

### Inferences
- Smart Turn v3 can be bundled as ONNX in the SkyFall daemon, which matches the D:\-isolated Rust/Python stack. It gives "user is done" in tens of ms after a short pause, instead of a fixed silence wait.
- Use two thresholds. A **low / eager** threshold triggers speculative planning. A **high / final** threshold triggers commit.

### Gaps
- Voice Activity Projection (VAP) model latencies were not retrieved this session.
- No accuracy numbers for Smart Turn on Indian-English were found.

---

## Q4. Full-duplex speech models: can they call tools mid-utterance?

### Takeaway
Commercial realtime models (GPT-Realtime, Gemini Live 3.1, Grok) already fire some tool calls before the user finishes, at 11–42% of tool calls on FDB-v3. Their argument accuracy is only about 51–68%, and they mishandle self-corrections. Open full-duplex models with native tool channels exist in research (DuplexSLA, NemotronLabs VoiceChat, DuplexOmni). None is a proven, safe desktop-control brain yet.

### Cited Findings
- **FDB-v3 results (100 real recordings, 12 speakers):**

  | Model | Tool selection F1 | Argument accuracy | Pass@1 | Task completion |
  |---|---|---|---|---|
  | GPT-Realtime | 0.876 | 0.680 | 0.600 | 6.89 s |
  | Gemini Live 3.1 | 0.817 | 0.588 | 0.540 | **4.25 s** (fastest) |
  | Grok | — | — | — | 0.63 s mean tool-call latency, but 41.6% pre-emptive calls |
  | Cascaded Whisper→GPT-4o→TTS | — | — | 0.450 | 10.12 s |

  — [arXiv 2604.04847](https://arxiv.org/html/2604.04847v1)
- **DuplexSLA:** a native full-duplex model that emits planning text and JSON tool calls on a separate *action channel* while speech continues. — [arXiv 2605.20755](https://arxiv.org/pdf/2605.20755)
- **NemotronLabs VoiceChat:** an open full-duplex speech-to-speech model with native general tool calling. The authors note that tool use under full-duplex constraints "remains much less explored". — [arXiv 2609.21967](https://arxiv.org/pdf/2609.21967)
- **DuplexOmni:** splits an interaction layer from an asynchronous thinking layer, so the model can keep talking while reasoning or using tools. — [HF papers 2606.09186](https://huggingface.co/papers/2606.09186.md)
- **Google "Gemini Live Duplex 1" (reported 16 Dec 2026):** "keeps watching and listening while speaking". Only a secondary aggregator reports this, and it says it has not verified Google's claims. **Unconfirmed.** — [Digg aggregator](https://digg.com/ai/q3k7lyl4)
- **OpenAI new voice models (July 2026):** the prior stack was STT→LLM→TTS. The new models are aimed at more natural live conversation. Tool-call timing details were not in the snippet. — [TechCrunch](https://techcrunch.com/2026/07/08/openai-releases-new-voice-models-for-more-natural-live-conversations/)

### Inferences
- Do not let an end-to-end realtime model directly drive irreversible desktop actions mid-utterance. Its pre-emptive calls show measurable stale-argument errors.
- Use realtime models as the **listener / interim-transcript and intent stream** only. Route actions through SkyFall's own speculate→commit layer (Q5).

### Gaps
- I could not verify current details of Moshi tool calling, Kyutai Unmute, Sesame, Freeze-Omni, MiniCPM-o, Qwen-Omni, or Gemini "proactive audio" this session. From general knowledge (unverified here), Moshi/Unmute are conversational and not tool-centric, but confirm before relying on it.

---

## Q5. What architecture lets an agent speculatively prepare during speech and commit only after confirmation? What is proven?

### Takeaway
Three 2026 papers converge on the same pattern:
1. A periodic or incremental **Thinker** runs on partial transcripts.
2. Speculation is limited to **read-only / safe tools**. **Unsafe (state-changing) calls are held until a commit point.**
3. Pending calls can be **revised (same ID) or removed**.
4. At end of turn, a **Responder reconciles** the speculative results against the final transcript.

Measured gains are about 1.2–3 s, or 1.3–2.2× faster, with a 0–3.5 point accuracy cost. This is research-proven at the seconds scale, not the milliseconds scale.

### Cited Findings
- **Heartbeat Thinking:**
  - **Design:**
    - The Thinker runs every **Δ = 500 ms** on the cumulative partial ASR, with at most K = 2 concurrent invocations.
    - Each run outputs noop, think, or think plus tool requests. Tools are dispatched asynchronously.
    - Duplicate calls are suppressed.
    - At VAD handoff (800 ms silence), all unfinished speculative tasks are cancelled. Only *completed* preparation goes to a ReAct Responder, which rejects interpretations the final transcript contradicts.
  - **Results:**
    - Mean final-response latency 6.90 s → **4.39 s (−36.4%)**, which is 45.7% below Pipecat.
    - FDBench pass@1 57% → 65%.
    - Small accuracy drops on SpeechFCEval (67.95% → 66.85%) and AudioCRAG.
    - Models: Qwen3.6-35B-A3B as Thinker, DeepSeek-V4-Flash as Responder.
  - **Known failure:** a speculative cart addition could not be undone. There is no dedicated irreversible-tool policy.

  — [arXiv 2610.26233](https://arxiv.org/html/2610.26233)
- **Speculative Interaction Agents (SIA):**
  - **Design:**
    - Tools are labelled **safe (read-only)** or **unsafe**. Safe tools run speculatively. Unsafe tools are **held until a commit point**: the final user update has arrived *and* the model either emits a pause or moves on to a higher call ID.
    - Reasoning and argument filling still happen during the wait.
    - Revision works by reissuing a call with the same ID. A `REMOVE` command cancels it, and dependent calls are cascade-cancelled.
    - Calls are organised as an LLMCompiler-style dependency graph.
  - **Results:**

    | Setup | Task | Latency | Accuracy |
    |---|---|---|---|
    | OpenAI Realtime | HotpotQA | 4.5 → 3.6 s | 71.6 → 71.0 |
    | OpenAI Realtime | TinyAgent | 7.6 → 4.4 s | 54.9 → 53.2 |
    | Qwen2.5-3B / Llama-3.2-3B with SI-SFT | — | 2.0–2.2× faster | −1.6 to −3.5 points |

  - On naturalistic human instructions, the edge models got *slower and less accurate* because they repeated actions.

  — [arXiv 2605.13360](https://arxiv.org/html/2605.13360v2)
- **On-device cascaded agent (Snapdragon phone, Llama-3.2-3B on the NPU):**
  - **Design:**
    - The predictor checks partials after 6 words, then every 5 words, or after a pause over 300 ms.
    - Speculation is **read-only tools only**.
    - Results are injected into a cache, and the normal tool path is kept as a fallback, so worst case equals the baseline.
  - **Results:**
    - Median time-to-first-audio 5.79 → 4.60 s (−1.19 s); p99 19.76 → 15.10 s.
    - Wasted speculative calls fell to 5 with cache injection plus verified fallback, versus 47 for naive prefetch.
    - 21 wasted calls on adversarial inputs.

  — [arXiv 2610.07641](https://arxiv.org/html/2610.07641)
- **Deepgram Eager EoT (production pattern):** start the LLM on a medium-confidence turn end, and cancel if the user keeps talking. Saves 100–200 ms for 50–70% more LLM calls. — [Deepgram docs](https://developers.deepgram.com/docs/flux/voice-agent-eager-eot)
- **Related lineage** (cited by the above, not read in full here): LiveMind 2406.14319, PredGen 2506.15556, LTS-VoiceAgent 2601.19952, AsyncLM 2412.07017, PASTE 2603.18897, StreamRAG (ACL), SHANKS. — [as cited in arXiv 2610.26233](https://arxiv.org/html/2610.26233)

### Inferences: a proposed SkyFall pipeline
1. **Audio:** 20 ms frames go to the streaming ASR (Gemini transcriber, hybrid VAD), giving interim hypotheses every ~100–300 ms.
2. **Thinker (fast model)** runs on each delta, or every ~500 ms. It does three things:
   - updates an intent hypothesis (app, verb, target, confidence);
   - fires **safe preparation**: capture/focus the screenshot, walk the UIA tree for the likely app, OCR, locate candidate elements, pre-render the highlight/overlay *as a ghost*, warm the task-agent prompt cache;
   - pre-plans action steps.
3. **Unsafe actions** (click, type, close, delete, send) are held in a **pending queue** with IDs that can be revised or removed. Each pending action may be shown as a translucent overlay preview, which matches SkyFall's ink/marks crate.
4. **Commit gate:** the semantic end-of-turn signal (Smart Turn / Flux EoT) fires, the final transcript arrives, the Responder reconciles it against the pending plan, and the queue executes. For destructive verbs, require explicit confirmation or a short cancellable countdown. Physical Escape ×2 stays the kill switch.
5. **Self-correction handling:** if a later partial contradicts the hypothesis ("no, Excel"), cascade-cancel the dependent pending actions and discard their speculative results. This is the SIA REMOVE semantics.

Two related conclusions:
- **Realistic latency target:** most observe/plan work is hidden inside speech, so action can start about 200–600 ms after end of turn instead of about 2.9 s. Milliseconds-level *commit* mid-sentence is not supported by evidence for anything beyond trivial, reversible actions.
- **Reversible "visual" actions** (highlight, pointing, bubbles) are low-risk. They could be committed mid-utterance with live refinement, which matches the user's "highlight as I speak" wish.

### Gaps
- No paper evaluates this speculate/commit pattern on **GUI desktop control** specifically. All three cover QA, function calling, or mobile assistant tools.
- Rollback for GUI actions has no published technique. The papers either restrict speculation to read-only tools or note the failure.

---

## Q6. Existing products and projects that act mid-utterance or very fast, with measured latencies

### Takeaway
Shipped tools are fast because they *wait for a short silence and then act*, not because they act mid-utterance. Talon uses a 0.3 s silence timeout and local Conformer recognition. Wispr Flow reports about 500 ms average and 700 ms p99 from end of speech to cleaned text. No mainstream product was found that commits desktop actions mid-utterance.

### Cited Findings
- **Talon Voice:** local Conformer engine. Commands run after a 0.3 s VAD silence timeout (0.15 s in older versions). No published per-command latency measurement was found. — [Talon wiki](https://talon-wiki-refactor.netlify.app/Quickstart/Speech%20Engines), [Talon changelog](https://talonvoice.com/dl/latest/changelog.html)
- **Wispr Flow:**
  - Targets finishing transcription plus LLM cleanup within **700 ms (p99)** of the end of speech (Baseten case study).
  - Reported average about 500 ms (third party).
  - A competitor measured a 534 ms median, and latency grew with clip length.

  — [Baseten case study](https://baseten.co/customers/wispr-flow), [WhisperTyping](https://whispertyping.com/wispr-flow-vs-whispertyping/), [Morph](https://www.morphllm.com/blog/speech-to-text)
- **Pipecat vs LiveKit vs GPT-Live (Spanish phone):** externally measured end-to-end turn latencies. Pipecat was 474 ms faster at the median than LiveKit, a gap driven by LiveKit's EoT waits. — [arXiv 2611.19118](https://arxiv.org/pdf/2611.19118)

### Inferences
- SkyFall's target should be Talon-class: a 150–300 ms semantic end-of-turn, then immediate commit of an action that was *already planned and grounded* during speech. That beats the "act mid-sentence" framing on safety and is achievable now.

### Gaps
- No measured data was found for game voice-control tools or voice-coding tools (Cursor voice, Serenade, etc.) acting mid-utterance.
- Wispr Flow's Canto-1 research results (Sep 2026) were not read.
