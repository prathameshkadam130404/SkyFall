# Layer free providers around Gemini, don't replace it

As of 18 December 2026, no single free provider matches SkyFall's Gemini setup across all six roles. But a layered stack of free providers can beat it on availability in four roles and roughly match it in a fifth. Gemini Live stays the best voice-plus-screen front end at $0, and free open models still write worse Blender code than Gemini Flash. Most of the 429s are not bad luck. They come from documented free-tier limits:

- `gemini-3.7-flash` now routes to 3.8 Flash, which free keys reportedly get at **5 RPM / 20 requests per day**.
- **Image output and Google Search grounding on Gemini 3.x/4.x are "Not available" on the free tier at all.**

Retrying will never fix those two roles; they need other providers. The recommended pattern for the voice and reasoning roles is to keep Gemini where it is still free and generous, which means Live and 3.x Flash-Lite at a reported 15 RPM / 500 RPD. Everywhere else, give Gemini free backups:

- **Reasoning fallbacks:** OpenRouter `:free` vision models (Nemotron 3.5 Super VL, Gemma 4).
- **Image generation:** Cloudflare Workers AI FLUX.2 [klein].
- **Web search:** keyless DuckDuckGo (`ddgs`) plus Jina Reader, with optional per-user Tavily or Exa keys.
- **Grounding:** UI-Venus-1.5-2B or Holo2-4B on device, with Cloudflare Moondream `point` and GLM-4.6V-Flash as cloud lanes for machines without a GPU.

To ship this to other users, each user has to bring their own keys. Every free quota found is per account or per Google Cloud project, so one shared key would run out within minutes, and the free tiers' terms bind the account holder. Almost every free lane may also keep or train on what it receives, and for SkyFall that means screenshots of the user's desktop. The product needs a visible privacy notice and an opt-in paid "private mode". These recommendations are advisory only, and no code was changed. Every limit below should be checked in each provider's console before any code depends on it, because free tiers changed at least four times in 2026.

## Recommended free stack at a glance

| Role | Today | Recommended free primary | Ordered fallbacks | Versus Gemini |
|---|---|---|---|---|
| 1. Voice + screen front end | `gemini-4-live` | **Keep `gemini-4-live`** (free, 65k TPM, 5 concurrent sessions per project) | (a) Pipecat/LiveKit cascade: Silero VAD → Groq or Cloudflare Whisper → free tool-calling LLM → edge-tts / Cloudflare MeloTTS; (b) local CPU STT/TTS (Nemotron Streaming int4 or Moonshine v2, Piper/Kokoro); (c) Qwen3.8-Omni-Flash-Realtime for testing only (1M tokens once) | Nothing free is the same or better. Cascades are slower (~1.5–3 s) and lose native video. |
| 2. Vision task agent (JSON) | 3.7-flash / 3.1-flash-lite / 3.5-flash | **Gemini 3.5 or 3.1 Flash-Lite** (15 RPM / 500 RPD) | OpenRouter `nvidia/nemotron-3.5-super-vl:free` → `google/gemma-4-31b-it:free` → Cloudflare Gemma 4 26B / Llama 4 Scout → Gemini 3.8 Flash only for hard steps (20 RPD) | Flash-Lite equals today's speed. Fallbacks are about the same in capability but less reliable, and their latency is unmeasured. |
| 3. Click grounding | MAI-UI-2B local + Gemini cross-check | **GPU machines:** UI-Venus-1.5-2B (or Holo2-4B if the licence must be Apache-2.0). **No GPU:** Windows UI Automation (UIA) first, then cloud | Cloudflare Moondream 3.1 `point` → GLM-4.6V-Flash → Gemini Flash-Lite `box_2d` cross-check → MAI-UI-2B on CPU (slow) | UI-Venus-1.5-2B is **better** than MAI-UI-2B. The free cloud lanes are untested on GUI screenshots and probably worse on dense pro-app toolbars. |
| 4. bpy / ExtendScript writing | Gemini model race | **Gemini 3.8 Flash for the first and hardest steps** (scarce) | Race pool: Groq gpt-oss-120b / qwen3.8-27b, AI Studio Gemma 4 31B, OpenRouter GLM 5.3:free / Nemotron 3 Ultra:free. Use Blender 5 API-drift notes in the prompt and keep the screenshot review/fix loop. | Free open models are **clearly worse** on bpy (gpt-oss-120b 61% of scripts run vs Gemini 3.8 Flash 92%). |
| 5. Image generation / edit | Gemini image API (always 429) | **Cloudflare `flux-2-klein-4b`** (~96 images or ~79 edits/day) | Cloudflare `flux-1-schnell` → Hugging Face ZeroGPU Space (Z-Image Turbo / Qwen-Image-Edit) → user's own ChatGPT/Gemini web session → Pollinations Classic → FastSD CPU | **Better** on availability (the Gemini API gives 0 free images). Worse on quality than Nano Banana or GPT Image. |
| 6. Web research | Gemini Search grounding (429) | **Keyless `ddgs` text/images + Jina Reader**, summarised by the agent's own LLM | Per-user Tavily (1,000/month) → Exa ($10/month ≈ 2,500 searches) → Gemini 2.5 Flash-Lite grounding if the key still has it → open the browser. Images: Openverse, Pexels, Pixabay. | **Better** on availability and image results. Worse on one-call convenience, and `ddgs` is an unofficial scraper. |

## The 429s come from the free tier itself, not from bad luck

The current Gemini stack makes four separate calls on a quota that has shrunk all year. Google no longer prints free-tier numbers for Flash, Flash-Lite or Gemma on its rate-limits page. That page only says limits apply **per project, not per API key**, reset at midnight Pacific, and "are not guaranteed" ([Google AI Studio rate limits](https://aistudio.google.com/docs/rate-limits)). Readings that users took from AI Studio consoles in September–October 2026 show the following ([aifreeapi.com](https://www.aifreeapi.com/en/posts/google-gemini-api-free-tier)):

- `gemini-3.8-flash`, 3.6 Flash and 3 Flash preview: **5 RPM / 250k TPM / 20 RPD**.
- 3.5 Flash-Lite and 3.1 Flash-Lite: **15 RPM / 500 RPD**.
- All Pro and Gemini 4 models: 0.
- Gemini 3.7 Flash and 3.5 Flash have no quota of their own. Their requests are routed to 3.8 Flash and 3.6 Flash.

So SkyFall's `gemini-3.7-flash` lane has about 20 calls a day, which is roughly one 10–30-round task. The `gemini-3.5-flash` lane, with thinking switched on, burns the same tiny pool at about 26 s a call (your own measurement).

The other two failures are structural, not rate limits. Google's official pricing page lists image output as **"Not available" on the free tier for every Gemini image model**, from Nano Banana through Nano Banana 3 ([Google AI Studio pricing](https://aistudio.google.com/docs/pricing)). The same page lists **Grounding with Google Search as "Not available" on the free tier for every Gemini 3.x and 4.x model**. The only free grounding left is Gemini 2.5 Flash-Lite, at 500 RPD shared with Flash RPD ([Google AI Studio pricing](https://aistudio.google.com/docs/pricing)). Developer-forum threads trace 429 RESOURCE_EXHAUSTED errors specifically to the search tool on keys without billing ([Google AI Dev Forum](https://discuss.ai.google.dev/t/rate-limit-429-resource-exhausted-error-caused-by-google-search-grounding/173899)).

Since roughly 1 December 2026, 2.5 Flash requests route to 3.5 Flash-Lite, and new projects reportedly get 404 on 2.5 models ([aifreeapi.com](https://www.aifreeapi.com/en/posts/google-gemini-api-free-tier)). The one remaining free grounding route may therefore not exist for a new user's key. Enabling billing would unlock 5,000 grounded requests a month at no charge, but it requires a card on a Cloud billing account ([Google AI Studio pricing](https://aistudio.google.com/docs/pricing)).

The way out is to send each role to whichever provider still has free capacity for it. Moving everything off Google would throw away the two Google lanes that are still good: Live and Flash-Lite.

## Role 1: Gemini Live has no free equal, so keep it and build a slower safety net

**Gemini Live is still the best $0 real-time voice and screen front end, and nothing found matches it.** `gemini-4-live` on a free AI Studio key has **no published RPM or RPD cap, 65,000 TPM, and a shared limit of 5 concurrent Live sessions per project on the free tier** ([Google AI Studio rate limits](https://aistudio.google.com/docs/rate-limits)). Session limits matter for SkyFall:

- Without compression, audio-only sessions end at 15 minutes and **audio-plus-video sessions end at 2 minutes**. Sliding-window `contextWindowCompression` can extend them indefinitely. One WebSocket connection lasts about 60 minutes, with a GoAway warning near 57 minutes. `gemini-4-live` resumption handles stay valid for 2 hours ([AI Studio Live session management](https://aistudio.google.com/docs/live-api/session-management)).
- SkyFall's existing compression and resumption design is therefore required, not optional.
- The binding limits are the 65k TPM (continuous 1 fps frames plus audio can approach it in heavy use) and the 5-session cap. Neither is a problem for one user on their own key. Both become a problem as soon as users share a key.

**Terms are the weak point.** On unpaid services Google uses prompts and responses "to provide, improve, and develop Google products", human reviewers may read them, and **apps offered to users in the EEA, Switzerland or the UK must use the paid service** ([Gemini API Additional Terms](https://ai.google.dev/terms); [Gemini logs policy](https://ai.google.dev/gemini-api/docs/logs-policy)). For SkyFall this means live screen video of the user's desktop may be seen by Google reviewers.

**Every alternative that speaks and sees is paid, one-time, or gone.** The closest functional twin is **Alibaba's Qwen3.8-Omni-Flash-Realtime**:

- It takes streaming audio plus video as ~1 fps JPEG frames, supports custom function calling, remote MCP tools, server and semantic voice detection, and interruption. It recognises 113 languages and dialects ([Alibaba Model Studio realtime](https://www.alibabacloud.com/help/en/model-studio/realtime)).
- Its free quota is **1,000,000 tokens, Singapore region only, valid 90 days**, at 60 RPM and 2M TPM. Video history is capped at 240 s ([Qwen3.8-Omni-Flash-Realtime](https://alibabacloud.com/help/en/model-studio/qwen3-8-omni-flash-realtime)). The free quota requires identity verification ([Alibaba free quota](https://help.aliyun.com/en/model-studio/new-free-quota)).
- A Qwen3.5-Omni-Realtime preview is "temporarily free" to call, but tool calls are billed ([Qwen3.5-Omni-Flash-Realtime](https://www.alibabacloud.com/help/en/model-studio/qwen3-5-omni-flash-realtime)).
- OpenAI `gpt-realtime-2.1` ($32/$64 per 1M audio tokens) and xAI `grok-voice-3.0` (~$0.08/min) have no free tier ([getstream.io](https://getstream.io/blog/speech-apis/)). Neither does Amazon Nova 2 Sonic ([AWS blog](https://aws.amazon.com/blogs/aws/introducing-amazon-nova-2-sonic-next-generation-speech-to-speech-model-for-conversational-ai)).
- **Hume's EVI API shut down on 13 November 2026** ([Developers Digest](https://www.developersdigest.tech/voice-agents/hume-evi)).

**A free cascade is the only $0 fallback, and it is slower.** Pipecat or LiveKit Agents (both open source) can chain these free parts:

- **STT:** Groq Whisper, or Cloudflare Workers AI `whisper-large-v3-turbo` at **about 214 free minutes a day** from Cloudflare's 10,000 daily neurons ([Cloudflare Workers AI pricing](https://developers.cloudflare.com/workers-ai/platform/pricing/)). Groq's free Whisper quota is disputed: the official page shows 100 RPD / 7,200 audio-seconds a day, while third-party guides say 2,000 RPD ([Groq rate limits](https://console.groq.com/docs/rate-limits); [dev.to comparison](https://dev.to/build996/free-whisper-api-groq-deepgram-assemblyai-compared-562m)).
- **TTS:** Cloudflare MeloTTS at **about 536 free minutes a day** ([Cloudflare Workers AI pricing](https://developers.cloudflare.com/workers-ai/platform/pricing/)), or edge-tts. edge-tts is still maintained (7.4.2, 30 Nov 2026), but it is an unofficial Microsoft endpoint with no clear commercial-use permission ([edge-tts PyPI](https://pypi.org/project/edge-tts/); [Microsoft Q&A](https://learn.microsoft.com/answers/a/12839267)).

The cost is latency and lost video. In one measured study, median time to the content response was **Pipecat 2,616 ms, LiveKit 3,090 ms, and a speech-to-speech model 2,445 ms**, and **each tool call added about 0.9–1.1 s** in every architecture ([arXiv 2611.19118](https://arxiv.org/pdf/2611.19118)). Secondary guides put cascaded time-to-first-audio at about 600–1,200 ms, versus 300–500 ms for speech-to-speech ([futureagi](https://futureagi.com/blog/cascaded-voice-ai-vs-speech-to-speech-2026/)). A cascade cannot stream screen video. It has to send a screenshot to the vision lane on demand instead.

**Local CPU parts work for speech, not for the model itself.**

- **STT:** Microsoft Research benchmarked more than 50 on-device streaming ASR setups and found **NVIDIA Nemotron Speech Streaming int4 runs faster than real time on CPU**, with 0.56 s algorithmic latency ([arXiv 2604.14493](https://arxiv.org/abs/2604.14493v2)). Moonshine v2 is built for streaming at the edge ([arXiv 2602.12241](https://arxiv.org/abs/2602.12241)). Both are English-focused, so a multilingual Whisper-family model is the safer pick for Hindi–English code-mixing. That is an inference; it was not measured.
- **TTS:** Piper's first sentence arrives in **about 390 ms** on CPU, Kokoro's in 0.9–1.3 s ([micdrop](https://micdrop.dev/docs/ai-integration/local-models/performance)).
- **End-to-end models:** Moshi needs about 24 GB of GPU memory and is English-only ([getstream.io](https://getstream.io/blog/speech-apis/)), so it is not an option on laptops without a GPU.

**Verdict:** Gemini Live is better than every free alternative on latency, native video, barge-in and tools. The recommended order is:

1. `gemini-4-live` on the user's own key.
2. A Pipecat cascade: Cloudflare or Groq Whisper → the Role 2 LLM lane → Cloudflare MeloTTS or edge-tts, with screenshots on demand.
3. Local Nemotron or Moonshine STT plus Piper as the offline, private mode.

Use Qwen-Omni Realtime's one-time 1M tokens only to prototype a paid backup adapter.

## Role 2: Flash-Lite plus OpenRouter's free vision models replace the 20-a-day Flash lane

**For the task agent, the best free primary is already in SkyFall: Gemini 3.5 or 3.1 Flash-Lite.** At a reported 15 RPM / 500 RPD ([aifreeapi.com](https://www.aifreeapi.com/en/posts/google-gemini-api-free-tier)) and the 1–2 s you measured, it covers about 12–30 tasks a day. That is twenty-five times the 3.7/3.8 Flash allowance. Demoting 3.7 Flash from routine use to "hard step only" and turning off thinking on 3.5 Flash removes most of today's 429s without adding a vendor. Gemma 4 on the same key may add a large separate pool, but reports conflict:

- One listing gives 30 RPM / 14,400 RPD; several 2026 guides say 15 RPM / 1,500 RPD.
- TPM may be as low as 15,000 ([tilnote summary](https://tilnote.io/en/pages/6a51b3398d9a59d14c1c174c); [Google AI forum](https://discuss.ai.google.dev/t/gemma-token-limits-change/174816)). At 15k TPM, a 10k-token screenshot prompt allows only about one call a minute.

**The strongest non-Google free lane is OpenRouter `:free`.** Limits are **20 RPM and 50 requests a day, rising to 1,000 a day after a one-time $10 credit purchase** that free calls never spend. Daily counters reset at UTC midnight, and `GET /api/v1/key` reports how many free calls remain ([OpenRouter limits](https://openrouter.ai/docs/api-reference/limits)). Two free vision models fit SkyFall's prompts:

- **`nvidia/nemotron-3.5-super-vl:free`**: 120B MoE with 12B active, 1M context, image and video input, `tools`, `tool_choice` and `response_format` ([OpenRouter Nemotron 3.5 Super VL](https://openrouter.ai/nvidia/nemotron-3.5-super-vl:free)). It scores CharXiv 80.8% per NVIDIA ([NVIDIA blog](https://developer.nvidia.com/blog/nvidia-nemotron-3-5-super-vl-powers-specialized-agents-with-multimodal-reasoning)) and about 51 on OSWorld-Verified per third parties ([DataLearner](https://www.datalearner.com/en/ai-models/pretrained-models/nemotron-3-5-super-vl/analysis)).
- **`google/gemma-4-31b-it:free`**: 262K context, tools and `response_format` ([OpenRouter Gemma 4 31B](https://openrouter.ai/google/gemma-4-31b-it:free)), MMMU Pro 76.9% per Google ([Gemma 4 model card](https://ai.google.dev/gemma/docs/core/model_card_4.md)).

Free OpenRouter capacity is shared, so expect upstream 429 or 502 errors at peak times. Some free endpoints may also train on inputs. OpenRouter offers per-account training toggles and zero-data-retention-only routing ([OpenRouter privacy](https://openrouter.ai/docs/guides/features/privacy-and-logging)).

**Groq's Qwen3.8-27B looks best on paper but cannot take SkyFall's prompt.** Groq documents vision for `qwen/qwen3.8-27b`: up to 3 images at 2,048 tokens each, with JSON mode and tools working alongside images ([Groq vision](https://console.groq.com/docs/vision)). The model card self-reports **OSWorld-Verified 84.3**, which is unverified and comes from repost-looking cards ([Hugging Face](https://huggingface.co/Qwen/Qwen3.8-27B)). But the free limits are **10 RPM, 100 RPD, 8K TPM and 200K tokens a day** ([Groq rate limits](https://console.groq.com/docs/rate-limits)). A 6–10k-token prompt plus a 2k-token image is larger than one minute's quota. Groq is useful only as a trimmed-prompt verifier under about 5k tokens. Its older free vision model, Llama 4 Scout, was shut down on 17 July 2026 ([Groq changelog](https://console.groq.com/docs/changelog)).

**Several popular "free" routes are gone or not usable for this.**

- **GitHub Models** was fully retired on 30 July 2026 ([GitHub changelog](https://github.blog/changelog/2026-07-30-github-models-is-now-retired/)).
- **Mistral's** free mode now includes "no API usage" and returns HTTP 402 ([Mistral tier docs](https://docs.mistral.ai/deployment/ai-studio/tier)). Older "Experiment plan, 1B tokens/month" figures are stale.
- **Cerebras** has no renewing free tier, only a $5 credit that expires in 30 days ([Cerebras rate limits](https://inference-docs.cerebras.ai/support/rate-limits)).
- **NVIDIA build.nvidia.com** gives about 40 RPM, but users describe it as trial and prototyping use only ([NVIDIA forum](https://forums.developer.nvidia.com/t/api-rate-limit-increase-is-not-granted-by-requesting-it-here/368420)).

Two smaller free routes remain:

- **Cloudflare Workers AI's 10,000 daily neurons.** These buy about 35 Llama 4 Scout calls or about 95 Gemma 4 26B calls a day at SkyFall's prompt size. These counts come from Cloudflare's per-token neuron prices, and whether Gemma 4 on Workers AI accepts images is unverified ([Cloudflare pricing](https://developers.cloudflare.com/workers-ai/platform/pricing/)).
- **Z.ai's free GLM-4.6V-Flash.** It is a 9B vision model with native tool calling ([VentureBeat](https://venturebeat.com/ai/z-ai-debuts-open-source-glm-4-6v-a-native-tool-calling-vision-model-for)). Trackers report about 1 request per second, about 1,000 a day, and 1 concurrent request ([developersdigest](https://www.developersdigest.tech/models/free-api/zai)).

**Latency hinges on turning reasoning off.** For Gemma 4 31B, time to first answer token in reasoning mode is **1.46 s on Cerebras but 11.9–13.4 s on other hosts** ([Artificial Analysis](https://artificialanalysis.ai/models/gemma-4-31b/providers)). In non-reasoning mode it falls to 0.6–1.4 s across fast hosts ([Artificial Analysis](https://artificialanalysis.ai/models/gemma-4-31b-non-reasoning/providers)). No latency data exists for the OpenRouter `:free` variants. Plan on 2–5 s and measure it.

**Verdict:**

- Flash-Lite stays the **same** as today and remains primary.
- Nemotron 3.5 Super VL and Gemma 4 31B are **roughly equal in capability but worse in reliability and unknown in latency**. They work as fallbacks, not replacements.
- No free model has published ScreenSpot or JSON-adherence numbers against Flash-Lite. A 30–50-screenshot in-house eval should decide the order.

The recommended order is:

1. Flash-Lite.
2. OpenRouter Nemotron 3.5 Super VL, reasoning off, `response_format` on.
3. OpenRouter Gemma 4 31B or 26B A4B.
4. Cloudflare Gemma 4 26B or Llama 4 Scout.
5. Gemini 3.8 Flash, kept for escalation only.

The single best upgrade is a one-time $10 OpenRouter credit purchase, which lifts that lane from 50 to 1,000 requests a day.

## Role 3: a newer 2B grounder beats MAI-UI, but free cloud grounding is generalist-only

**UI-Venus-1.5-2B is a direct upgrade over MAI-UI-2B at the same size.** In the UI-Venus-1.5 technical report's single-pass table, it beats MAI-UI-2B on every benchmark, by the widest margins on the desktop-heavy ones ([UI-Venus-1.5 report](https://arxiv.org/html/2602.09082)):

| Model | ScreenSpot-Pro | OSWorld-G | UI-Vision |
|---|---|---|---|
| MAI-UI-2B | 57.4 | 52.0 | 30.3 |
| UI-Venus-1.5-2B | 57.7 | **59.4** | **44.8** |

At 8B, UI-Venus-1.5-8B reaches 68.4 on ScreenSpot-Pro and MAI-UI-8B reaches 70.9 with zoom-in ([MAI-UI blog](https://tongyi-mai.github.io/MAI-UI-blog/)). That is close to Gemini 3 Pro's 72.7 ([Cua](https://cua.ai/example-usecases/gemini-complex-ui-navigation)), so open 8B models with a zoom-in pass are about on par with Gemini-class grounding on a GPU.

Licensing is the catch. **Holo2-4B (ScreenSpot-Pro 57.2) and Holo2-8B are Apache-2.0** ([H Company](https://lp.hcompany.ai/blog/holo2); [Holo2-4B card](https://huggingface.co/Hcompany/Holo2-4B)). The licences for MAI-UI and UI-Venus-1.5, and whether GGUF builds exist for SkyFall's llama-server path, were not confirmed. Both need checking before SkyFall ships to others. Generalist VLMs of the same size are far weaker: Qwen3-VL-2B scores 40.6 on ScreenSpot-Pro and 13.1 on UI-Vision ([UI-Venus-1.5 report](https://arxiv.org/html/2602.09082)).

**No GUI-specialised grounding model has a free hosted endpoint.** That leaves users without a GPU on generalist cloud models with pointing output:

- **Cloudflare Workers AI `@cf/moondream/moondream3.1-9B-A2B`** has dedicated `point` and `detect` tasks that return `points[]` or boxes for a text target. Cloudflare lists it with **zero data retention** at $0.30/$1.00 per M tokens, drawn from the 10k daily neurons ([Cloudflare Moondream](https://developers.cloudflare.com/ai/models/%40cf/moondream/moondream3.1-9B-A2B/)).
- **Moondream Cloud** gives $5 a month in credits at 2 requests per second ([Moondream pricing](https://docs.moondream.ai/pricing)).
- **GLM-4.6V-Flash** is free and returns normalised `[[xmin,ymin,xmax,ymax]]` boxes ([BigModel docs](https://docs.bigmodel.cn/cn/guide/models/free/glm-4.6v-flash)).
- **NVIDIA's trial endpoint for Qwen3.5-397B** is probably the strongest of these, but trial terms, a 40 RPM cap and reports of persistent 429s rule it out as a default ([NVIDIA forum](https://forums.developer.nvidia.com/t/persistent-429-across-all-models-on-integrate-api-nvidia-com-free-tier-quota-or-account-provisioning/382942)).

None of these has published ScreenSpot-Pro or OSWorld-G scores. Expect them to be weaker than specialised models on dense Blender and Photoshop toolbars until SkyFall's own screenshots show otherwise.

**On CPU, nobody has published per-image grounding latency.** OmniParser v2 takes about 0.6 s per frame on an A100 and 0.8 s on an RTX 4090. Its `icon_detect_v3` and `icon_caption` pipeline is fully MIT-licensed, while the original `icon_detect` is AGPL ([OmniParser v2](https://huggingface.co/microsoft/omniparser-v2.0)). A 2B Q4 model running on a cropped region is likely to take single-digit seconds per lookup on a modern laptop CPU. That is an estimate that needs `llama-bench`. For laptops without a GPU, the cheapest first tier is Windows UI Automation (UIA) names plus OCR, which needs no machine learning. Vision grounding is then reserved for canvas-heavy apps where the UIA tree is sparse.

Every new backend needs a coordinate adapter, because formats differ:

- Qwen3-VL-derived models use relative 0–1000 `[x1,y1,x2,y2]`.
- Gemma 4 uses `[y1,x1,y2,x2]` ([arXiv 2612.03683](https://arxiv.org/pdf/2612.03683)).
- GLM wraps normalised boxes in special tokens ([GLM-V README](https://raw.githubusercontent.com/zai-org/GLM-V/main/README.md)).

**Verdict:**

- On GPU machines, UI-Venus-1.5-2B is **better** than today's local lane. Holo2-4B is **about the same** with a cleaner licence.
- On machines without a GPU, the cloud chain is **probably worse** than MAI-UI plus Gemini, so keep Gemini Flash-Lite's `box_2d` cross-check in it.

Recommended order:

1. UIA and OCR.
2. Local UI-Venus-1.5-2B or Holo2-4B when a GPU exists.
3. Cloudflare Moondream `point`.
4. GLM-4.6V-Flash.
5. Gemini Flash-Lite `box_2d` as the arbiter.
6. MAI-UI-2B on CPU as the slow offline fallback.

## Role 4: free code models write worse bpy, so ration Gemini Flash instead of replacing it

**Role 4 is the one where switching away from Gemini costs quality.** The only direct bpy benchmark, bpy-drift-bench (30 tasks run headless in Blender 3.6, 4.2, 4.5 and 5.0), scores models on two measures ([bpy-drift-bench](https://github.com/Rustam335/bpy-drift-bench)):

| Model | Scripts that run | Aware of API changes |
|---|---|---|
| gemini-3.8-flash | **92%** | **77%** |
| gemini-3.7-flash | 89% | 73% |
| qwen3-coder-480b | 70% | 29% |
| gpt-oss-120b (Groq's free flagship) | 61% | 29% |

gpt-oss-120b manages only **43% on Blender 5.0**. The usual breakages are `Action.fcurves`, `Scene.node_tree`, `SequenceEditor.sequences`, the `FAST` boolean solver and `new_effect(length=)`. That list can go straight into a "Blender 5 API changes" block in the prompt. No ExtendScript benchmark exists. Adobe community reports say LLMs handle classic ExtendScript "fairly well" but occasionally invent one API member that breaks the script ([Adobe community](https://community.adobe.com/questions-712/photoshop-scripting-with-ai-1177586)). Scripts can also run cleanly and still produce the wrong result, so the screenshot review loop matters more than the choice of model ([yage.ai survey](https://yage.ai/share/creative-ai-automation-survey-en-20260428.md)).

**The free racers are fast but small-quota.**

- **Groq** serves gpt-oss-120b, gpt-oss-20b and qwen3.8-27b at **10 RPM / 100 RPD / 8K TPM each** ([Groq rate limits](https://console.groq.com/docs/rate-limits)). Speed is about **476–500 tokens/s**. First answer token is about 1.1 s at low reasoning effort, but 4.9 s on a 10K-token input ([deai.org](https://www.deai.org/news/cerebras-vs-groq); [Grizzly Peak](https://www.grizzlypeaksoftware.com/articles/p/groq-free-tier-in-2027-whats-left-after-a-year-of-cuts-veoij16h)). Cached prompt tokens reportedly do not count toward Groq's limits, so a stable system-prompt prefix saves both quota and latency (same source).
- **AI Studio Gemma 4 31B** reports LiveCodeBench v6 80.0% and accepts images ([Gemma 4 model card](https://ai.google.dev/gemma/docs/core/model_card_4.md)).
- **OpenRouter `:free`** now includes GLM 5.3 and Nemotron 3 Ultra ([OpenRouter free models](https://openrouter.ai/models?max_price=0)). Nemotron 3 Ultra reports 71.9 on SWE-bench Verified and has a commercial-use licence ([NVIDIA model card](https://build.nvidia.com/nvidia/nemotron-3-ultra-550b-a55b/modelcard)).
- **Cerebras** is the fastest at about 1,750 tokens/s on gpt-oss-120b ([Artificial Analysis](https://artificialanalysis.ai/models/gpt-oss-120b/providers/prompt-options/single/medium)), but only as a 30-day, $5, card-required trial.
- Qwen3-Coder and Kimi K2 are no longer free anywhere SkyFall could use them.

**Verdict:** the free models are **worse** than Gemini Flash on bpy correctness and **better** on speed and volume. Keep the race, but change who is in it:

- Spend the scarce Gemini 3.8 Flash calls on the first step and on fixes after a failed run.
- Let Groq gpt-oss-120b, Groq qwen3.8-27b, AI Studio Gemma 4 31B and OpenRouter GLM 5.3 or Nemotron 3 Ultra race the routine steps, with the drift list and retrieved API docs in the prompt.
- Use Gemma 4 31B (image input) as the high-volume screenshot reviewer that judges whether the result looks right.

## Role 5: Gemini gives zero free images, while Cloudflare gives about a hundred a day

**The Gemini image API is paid-only, so the free key will always fail.** Paid Nano Banana 3 starts at **$0.0336 per 1K image** ([Google AI Studio pricing](https://aistudio.google.com/docs/pricing)). Guides promising "500 free images/day" are out of date.

The only recurring free, no-card, key-based route with real volume is **Cloudflare Workers AI**, at 10,000 neurons a day on both Free and Paid plans ([Cloudflare pricing](https://developers.cloudflare.com/workers-ai/platform/pricing/)). Converted to images a day at the published rates:

| Cloudflare model | Images per day | Open-weights Elo | Notes |
|---|---|---|---|
| FLUX.2 [klein] 4B, 1024² | **~96** (~79 edits with one 1024² input) | 835 | Does generation and editing in one model, zero data retention ([Cloudflare FLUX.2 klein](https://developers.cloudflare.com/workers-ai/models/flux-2-klein-4b/)) |
| FLUX.1 [schnell] | ~173 at 1024², ~231 at 512² | 743 | An independent test confirmed about 230 a day at 512² ([byoklist](https://byoklist.com/guides/free-ai-image-api)) |
| FLUX.2 [klein] 9B | ~7 | 929 | |
| FLUX.2 [dev] | ~3 | 1000 | |

Elo figures are from Artificial Analysis's open-weights board ([Artificial Analysis](https://artificialanalysis.ai/image/leaderboard/text-to-image/open-weights)). The paid leaders, GPT Image 2.6 at 1264 and the Nano Banana family, are free only inside the consumer ChatGPT and Gemini apps ([AA T2I](https://artificialanalysis.ai/image/leaderboard/text-to-image)). Third-party calculators say the 10k neurons are shared across all Workers AI models, so Whisper, Moondream and image calls on one account compete for the same pool ([xndr.io](https://xndr.io/blog/cloudflare-workers-ai-free-tier-neurons)).

**The rest of the free image landscape shrank in 2026:**

- **Hugging Face ZeroGPU Spaces** remain free, with 5 GPU-minutes a day for a free account and 2 minutes anonymous ([HF ZeroGPU](https://huggingface.co/docs/hub/spaces-zerogpu)). That is enough for a few dozen Z-Image Turbo, Qwen-Image or Qwen-Image-Edit runs, though Spaces are fragile.
- **Pollinations Classic** needs no key but gives one image per 45 s per IP, capped at 768², with a logo and a small model ([Pollinations APIDOCS](https://raw.githubusercontent.com/pollinations/pollinations/master/APIDOCS.md)).
- **Gone:** Together's free FLUX endpoint, Hugging Face's free `hf-inference` FLUX, and Alibaba's image free quotas, removed 29 October 2026 ([Together deprecations](https://docs.together.ai/docs/deprecations.md); [Alibaba free quota](https://www.alibabacloud.com/help/en/model-studio/new-free-quota)).
- **NVIDIA's** hosted image models returned 404 and 500 errors through 2026 and are trial-only ([NVIDIA forum](https://forums.developer.nvidia.com/t/hosted-image-gen-nims-sdxl-qwen-return-404-function-not-found-for-account-on-free-tier-june-2026/374508)).
- **On CPU**, FastSD CPU with OpenVINO makes a 512² SDXS image in 0.82 s, or an SDXL-Turbo image in 2.5 s, on a desktop Core i7-12700. Quality is far below FLUX.2 ([FastSD CPU](https://github.com/rupeshs/fastsdcpu)).

**Verdict:** Cloudflare is **far better than Gemini on availability** (96 versus 0 images a day) and **clearly worse on quality** than Nano Banana or GPT Image. Recommended order:

1. Cloudflare FLUX.2 klein 4B.
2. Cloudflare FLUX.1 schnell.
3. A Hugging Face Space (Z-Image Turbo, or Qwen-Image-Edit for edits).
4. Typing the prompt into the user's own ChatGPT or Gemini web session, for top quality.
5. Pollinations Classic.
6. FastSD CPU offline.
7. The Gemini image API only if the user has billing.

You also asked about "take the image I generated in ChatGPT and paste it into Photoshop". That task needs no image API at all. It is a download or clipboard handoff from the browser into Photoshop, which is desktop automation and outside this report's scope.

## Role 6: free search is now keyless scraping plus monthly no-card keys

**No free LLM-with-built-in-search remains, so search and synthesis should be split.**

- Groq's Compound systems were decommissioned on 21 September 2026 ([Groq changelog](https://console.groq.com/docs/changelog)).
- Perplexity Sonar has no free tier ([perkstack](https://perkstack.co/blog/perplexity-api-free-credits)).
- Mistral's web search costs $30 per 1,000 calls ([Mistral pricing](https://mistral.ai/pricing/api/)).
- OpenRouter's search tool costs $0.005 per request ([OpenRouter web search](https://openrouter.ai/docs/guides/features/server-tools/web-search)).
- Google's Custom Search JSON API is closed to new customers and shuts down on 1 January 2027 ([Google CSE](https://developers.google.com/custom-search/v1/overview?hl=en)).
- The Bing Search API died on 11 August 2025 ([Microsoft](https://learn.microsoft.com/en-us/lifecycle/announcements/bing-search-api-retirement)).

**Keyless routes need no setup but are unofficial.**

- The `ddgs` library (formerly `duckduckgo_search`, v9.16.1, October 2026) returns web text and image results with no key. It scrapes DuckDuckGo and Bing pages and raises an exception when rate-limited ([PyPI ddgs](https://pypi.org/project/ddgs)).
- **Jina Reader** (`r.jina.ai/<url>`) turns a page into markdown with **no key at 20 RPM per IP** ([Jina rate limit](https://jina.ai/en-US/api-dashboard/rate-limit/)).
- Public SearXNG instances almost all refuse JSON output with a 403 ([SearXNG docs](https://docs.searxng.org/_sources/dev/search_api.rst.txt)).

**Per-user keys give the best free monthly allowances.**

- **Tavily:** 1,000 credits a month, no card ([Tavily pricing](https://www.tavily.com/pricing)).
- **Exa:** $10 a month, which buys up to about 2,500 Lite searches, no card, resetting on the 1st ([Exa pricing](https://exa.ai/pricing)).
- **Firecrawl:** 1,000 credits, or about 500 searches ([Exa blog](https://exa.ai/blog/best-free-web-search-apis)).
- **Brave:** moved to $5 a month in credits with a card required ([Brave Search API](https://brave.com/search/api/)).

**For "inspiration" and reference images:**

- **Pexels:** 200 requests an hour and 20,000 a month per free key ([Pexels help](https://help.pexels.com/hc/en-us/articles/900005852323)).
- **Pixabay:** 100 requests per 60 s, and results must be cached for 24 h ([Pixabay API](https://pixabay.com/api/docs/)).
- **Openverse:** works anonymously ([Make Openverse](https://make.wordpress.org/openverse/tag/api/)).

These return licensed images that SkyFall can paste into Photoshop or load as a Blender reference. They cover the "take inspiration from the web and make it like that" flow you asked about better than Gemini grounding, which returns text, not images.

**Verdict:** a decoupled pipeline (`ddgs` → Jina Reader → the Role 2 LLM summarises) is **better** than today's setup on availability and image results. It is **worse** on single-call convenience and citation quality, and `ddgs` can break whenever DuckDuckGo changes its HTML. Recommended order:

1. Keyless `ddgs` with Jina Reader.
2. The user's own Tavily key.
3. The user's own Exa key.
4. Gemini 2.5 Flash-Lite grounding, if the user's project still serves it.
5. The existing "open the browser" fallback.

For images, use Openverse and `ddgs.images()` keyless, with Pexels or Pixabay keys as an upgrade. Cache every result.

## Shipping to other users means each user brings their own key and is told about privacy

**Free quotas belong to the account, so SkyFall cannot share one key.** Gemini quotas are per Cloud project ([Google AI Studio rate limits](https://aistudio.google.com/docs/rate-limits)). The free Live tier caps a project at 5 concurrent sessions, so a shared key would serve five users at once. OpenRouter's 50 or 1,000 free requests a day, Cloudflare's 10k neurons, Groq's 100 RPD and Tavily's 1,000 credits are all per account. The only viable design is bring-your-own-key (BYOK).

That has an onboarding cost. A fully featured free user would need:

- **Required:** an AI Studio key, which covers Live, Flash-Lite and Gemma.
- **Strongly recommended:** a Cloudflare account ID and API token, which covers images, STT/TTS and Moondream grounding.
- **Optional:** OpenRouter, Groq, and Tavily or Exa.

SkyFall should run with only the AI Studio key and keyless search, then light up each extra lane as keys are added. On machines without a GPU, the local lanes (MAI-UI or UI-Venus via llama-server) should switch off automatically in favour of UIA plus the cloud grounding chain.

**Terms decide where SkyFall can legally ship and what it must disclose.**

- **Google:** free-tier content may be used for training and read by human reviewers, and apps offered in the **EEA, UK and Switzerland must use paid Gemini** ([Gemini API Additional Terms](https://ai.google.dev/terms)). A free-only build is not compliant there.
- **OpenRouter:** one guide counted 10 of 16 free endpoints as possibly training on prompts ([BULDRR](https://buldrr.com/best-free-openrouter-models-for-coding-2026)).
- **NVIDIA:** trial use only, not production ([aliteq](https://aliteq.com/nvidia-build-free-hosted-models)).
- **Cloudflare:** lists zero data retention for Moondream and FLUX.2 klein. That makes it the cleanest lane for screenshots and images.
- **Region:** no source showed an India-specific block for any recommended provider. Z.ai is China-based, and Alibaba's free quotas need identity verification.

SkyFall sends screenshots of users' desktops, so it should show which lane is active, warn when a training-eligible free lane is in use, and offer a "private mode" that uses paid Gemini (paid prompts are not used for training) or local-only lanes.

## Conclusion

Free AI in late 2026 is spread thin across many providers, and the free tiers keep shrinking. In the past year Google cut Flash to about 20 calls a day and removed free image and search access, Groq cut its free limits to 100 requests a day, and GitHub Models, Mistral's free API, Cerebras's free tier and Hume EVI disappeared. In that environment, the real competitive advantage is not any one model. It is a config-driven router that knows each lane's quota, data terms and coordinate format, and that handles 429 and 402 errors by falling through to the next lane. For SkyFall, "same or better than Gemini" is achievable through orchestration in roles 2, 3, 5 and 6. In role 1 Gemini Live has no free rival, and in role 4 Gemini Flash still writes measurably better Blender code.

Three cheap moves change the picture the most. First, stop spending the 20-a-day Flash quota on routine steps and make Flash-Lite the default. Second, add Cloudflare as a second required-in-practice key, because one free token unlocks images, speech and grounding. Third, encourage power users to make a one-time $10 OpenRouter purchase, which raises their free vision fallback twentyfold. Before any code changes, run a 30–50-screenshot eval of Nemotron 3.5 Super VL, Gemma 4 31B, Moondream `point` and UI-Venus-1.5-2B against SkyFall's own Blender and Photoshop screens. None of these models has a published benchmark that predicts how it will do on those screens.
