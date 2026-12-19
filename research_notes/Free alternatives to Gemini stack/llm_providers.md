# Free ($0) cloud vision-LLM providers for the SkyFall task agent — December 2026

Scope: replacements or fallbacks for the Google AI Studio free tier (gemini flash / flash-lite) for a task agent that sends one screenshot (~1600 px JPEG) plus a 6–10k-token prompt each round, wants JSON back (tool calling a plus) in under 3–5 s, and runs 10–30 rounds per task plus verification calls. Researched 2026-12-18. Many free tiers changed in 2026, and the numbers drift. **Every limit below needs a live check in each provider's console before code relies on it.**

Workload rule of thumb used for the inferences: one round ≈ 8–12k input tokens (text plus image) and ~300–800 output tokens. One task ≈ 15–40 requests, counting verification calls.

## Master table (all realistic $0 options found)

| Provider / model | Recurring free limits | Vision | JSON / tools | Speed signal | Status / caveats |
|---|---|---|---|---|---|
| Google AI Studio `gemini-3.8-flash` (`gemini-3.7-flash` now routes here) | 5 RPM, 250k TPM, **20 RPD** (reader-reported) | Yes | Yes | ~4–5 s (user's own measurement) | ~1 task/day. Explains the user's 429s. |
| Google AI Studio `gemini-3.5-flash-lite` / `gemini-3.1-flash-lite` | **15 RPM, 250k TPM, 500 RPD** (reader-reported) | Yes | Yes | 1–2 s (user's own measurement for 3.1) | Best Google free workhorse. Free tier trains on data. |
| Google AI Studio Gemma 4 (26B A4B / 31B) | Conflicting: 30 RPM / 14,400 RPD, or 15 RPM / 1,500 RPD. TPM may be as low as 15k. | Model is multimodal. Free-API image input not confirmed. | JSON via prompt | n/a | Low TPM would cap 10k-token prompts at ~1/min. |
| Google AI Studio Pro / Gemini 4 family | 0 (not on free tier) | — | — | — | Paid only |
| OpenRouter `:free` (Nemotron 3.5 Super VL, Gemma 4 31B / 26B A4B, Nemotron 3 Nano Omni) | **20 RPM; 50 RPD** (1,000 RPD after a one-time $10 credit purchase) | Yes | `tools` and `response_format` listed | Upstream-dependent; shared free capacity | Some free endpoints may train or log. Turn off the training toggles. |
| Groq `qwen/qwen3.8-27b` | 10 RPM, 100 RPD, **8K TPM**, 200K TPD | Yes (≤3 images, 2,048 tokens each) | JSON mode and tools with images | Groq LPU (fast) | 8K TPM is smaller than one SkyFall request. Llama 4 Scout retired July 17, 2026. |
| Cloudflare Workers AI | 10,000 neurons/day | Llama 4 Scout, Llama 3.2 11B Vision, Mistral Small 3.1, Gemma 3 12B (Gemma 4 26B image input unconfirmed) | Model-dependent | n/a | ~30–120 calls/day depending on model (computed below) |
| NVIDIA build.nvidia.com (NIM API) | ~40 RPM default, no published RPD | Vision models in catalog not verified for Dec 2026 | OpenAI-compatible | n/a | ToS says prototyping only. Increases not granted via forum. |
| Mistral La Plateforme "Experiment" | ~1 req/s, ~500k TPM, ~1B tokens/month per model (third-party figures) | Ministral 3 (3B/8B/14B), hosted GLM-5.4, GLM-5.3 Flash, DeepSeek V4.1 Flash | Yes (Mistral API) | n/a | **Requires opting into training.** Phone verification. |
| Z.ai `glm-4.6v-flash` (9B) | "Free" (rate limits not found) | Yes, 128K context | Native tool calling | n/a | Small model. China-based provider. |
| Vercel AI Gateway | Monthly free credit (reported as $5 / 30 days), subset of models, per-model rate limits | Depends on the free-tier model list | Yes | Provider-dependent | Buying credits ends the monthly free credit. |
| Hugging Face Inference Providers | $0.10/month free (PRO: $2/month) | Many | Provider-dependent | — | Too small to matter |
| SambaNova Cloud | Conflicting: 20 RPM / 20 RPD / 200K TPD, or 30 RPM | Free models found are text-only | — | — | Not useful for vision |
| **One-time credits (not recurring)** | | | | | |
| Alibaba Model Studio (Intl / Singapore) | New-user quota, 90 days. Qwen3-VL-Flash and Qwen3-VL-Plus: 1M tokens each (marketing page) | Yes | Yes | n/a | ~80–100 SkyFall calls per model, once |
| Cerebras | No recurring free tier. $5 credit after adding a card, expires in 30 days | Unclear | — | Fastest Gemma 4 31B host (0.6 s TTFT, ~1,800 t/s) | Free tier reportedly closed July 2026 |
| **Gone** | | | | | |
| GitHub Models | Retired July 30, 2026 | — | — | — | Dead |

---

## 1. Google AI Studio free tier today: exact limits and data-use terms

### Takeaway
Google no longer prints free-tier numbers for Gemini Flash, Flash-Lite, Pro or Gemma on its rate-limits page. The best available readings, reported from AI Studio consoles in Sept–Oct 2026, are:
- Gemini Flash (3.8, 3.6, and the 3.7 alias): **5 RPM / 20 RPD**.
- Flash-Lite (3.5 and 3.1): **15 RPM / 500 RPD**.
- Pro and Gemini 4: **0**, not on the free tier.

`gemini-3.7-flash` reportedly routes to 3.8 Flash, so its 20 RPD explains the user's 429s after "a handful" of calls. Flash-Lite is the only Google model with enough daily headroom for a 10–30-round agent: about 12–30 tasks a day.

### Cited Findings
- Google's official rate-limits page (ai.google.dev now redirects to aistudio.google.com/docs/rate-limits) lists free-tier figures only for Transcribe, Live, Decision 1/2 and similar models. It points users to the AI Studio rate-limit page for their active limits. Other facts on the page:
  - Limits are per project, not per API key.
  - RPD resets at midnight Pacific time.
  - Free tier requires an "Active project or free trial"; some projects need verification.
  - Free tier has no spend-based limit.
  - Source: [Google AI Studio rate limits](https://aistudio.google.com/docs/rate-limits)
- Reader-reported free-tier readings, from two projects dated Sept 2 and Oct 21, 2026 (article updated Nov 11, 2026):

  | Model | RPM | TPM | RPD |
  |---|---|---|---|
  | gemini-3.8-flash | 5 | 250k | 20 |
  | gemini-3.6-flash | 5 | 250k | 20 |
  | gemini-3-flash-preview | 5 | 250k | 20 |
  | gemini-3.5-flash-lite | 15 | 250k | 500 |
  | gemini-3.1-flash-lite | 15 | 250k | 500 |
  | gemini-2.5-flash | 5 | 250k | 20 |
  | gemini-2.5-pro, gemini-4-argon, gemini-3.1-pro-preview | 0 | 0 | 0 |
  | Gemma 4 | 30 | not reported | 14,400 |

  — [aifreeapi.com: Gemini API free tier](https://www.aifreeapi.com/en/posts/google-gemini-api-free-tier)
- **Gemini 3.7 Flash and 3.5 Flash have no limits of their own.** Requests route to 3.8 Flash and 3.6 Flash respectively. — [aifreeapi.com](https://www.aifreeapi.com/en/posts/google-gemini-api-free-tier)
- 2026 changes listed by the same source:
  - Dec 1: 2.5 Pro routes to 3.8 Flash, and 2.5 Flash routes to 3.5 Flash-Lite.
  - Shut down: gemini-2.0-flash, 2.0-flash-lite, 3.1-flash-lite-preview and 3-pro-preview.
  - New projects get 404 on 2.5 models.
  - The $300 Google Cloud welcome credit cannot pay for Gemini API usage on billing accounts opened after Mar 2, 2026.
  - Source: [aifreeapi.com](https://www.aifreeapi.com/en/posts/google-gemini-api-free-tier)
- Not on the free API tier: Gemini 4 Carbon/Argon, Gemini Omni 1.2 Flash and Gemini 3.1 Pro. Batch API and Search grounding on Gemini 3+ are also unavailable on free. — [web search summary of activepieces, relishapp and others](https://www.activepieces.com/blog/gemini-api-rate-limits-for-every-tier-in-2026). Another tracker reports 3.8 Flash at 5 RPM / 20 RPD (AI Studio readings, Oct 2026); a community figure of ~10 RPM / 1,500 RPD for 3.x Flash is unconfirmed. — [aifreeapi.com per-tier](https://www.aifreeapi.com/en/posts/gemini-api-rate-limits-per-tier)
- Gemma limits conflict:
  - The Gemma 3-era listing gives all Gemma models 30 RPM, 15,000 TPM, 14,400 RPD.
  - Several 2026 guides give Gemma 4 26B/31B 15 RPM and 1,500 RPD.
  - A Google forum thread titled "Gemma token limits change" exists.
  - Sources: [developersdigest / tilnote search summary](https://tilnote.io/en/pages/6a51b3398d9a59d14c1c174c); [Google AI forum: Gemma token limits change](https://discuss.ai.google.dev/t/gemma-token-limits-change/174816)
- Data use on the free tier: content sent to unpaid services, and the generated responses, is used to "provide, improve, and develop" Google products and ML. Human reviewers may read it. Paid-tier prompts are not used. — [aifreeapi.com summary of Gemini API terms](https://www.aifreeapi.com/en/posts/google-gemini-api-free-tier)
- EEA/UK/Switzerland: the terms require the paid service when an API client is made available to users there. India is not called out as restricted. — [aifreeapi.com](https://www.aifreeapi.com/en/posts/google-gemini-api-free-tier). OpenRouter's comparison says Google allows commercial use outside the EU/UK/EEA. — [OpenRouter blog](https://openrouter.ai/blog/tutorials/free-llm-apis-compared/)

### Inferences
- 20 RPD on 3.7/3.8 Flash covers roughly one SkyFall task a day. It cannot be the primary.
- Flash-Lite (15 RPM, 500 RPD) supports about 12–30 tasks a day. 15 RPM is well above a round-trip-bound agent loop: at 1–2 s per call that is at most ~30 rounds/min theoretically, but real tool execution between rounds keeps it under 15. Flash-Lite should stay the primary Google lane.
- Quotas are **per Google Cloud project**. Each end user bringing their own AI Studio key gets their own 500 RPD.
- Because Pro and Flash are not free, a "smarter" escalation tier at $0 has to come from another provider (see OpenRouter and Groq).

### Gaps
- No Google-published free-tier numbers for Flash, Flash-Lite or Gemma 4. All figures are reader-reported.
- Gemma 4 free-tier TPM is unknown, as is whether Gemma 4 accepts images through the Gemini API on the free tier. If TPM is 15k, a 10k-token request leaves room for about one request a minute.

---

## 2. Per-provider details

### Takeaway
Only a few providers now offer **recurring** free access to a capable vision model:
- **Google AI Studio** (Flash-Lite)
- **OpenRouter `:free`**: NVIDIA Nemotron 3.5 Super VL and Gemma 4 31B / 26B A4B, all with tools and response_format. Limited to 50 RPD, or 1,000 RPD after a one-time $10 purchase.
- **Groq** `qwen3.8-27b`: vision plus JSON plus tools, but its 8K TPM free cap is smaller than one SkyFall request.
- **Cloudflare Workers AI**: 10k neurons/day ≈ 30–120 vision calls.
- **NVIDIA build.nvidia.com**: 40 RPM, prototyping only.
- **Mistral Experiment**: generous, but you must opt into training.
- **Z.ai GLM-4.6V-Flash**: a small free model.

GitHub Models is dead. Cerebras and (effectively) SambaNova are gone or trial-only. Hugging Face's free credit is negligible.

### Cited Findings

**OpenRouter**
- `:free` model limits are 20 RPM, plus a daily cap based on all-time credits purchased:
  - Under 10 credits: 50 RPD.
  - At least 10 credits: 1,000 RPD (the threshold currently triggers at 9).
  - The daily counter resets per UTC day. `GET /api/v1/key` returns `free_model_daily_requests` (used, limit, remaining).
  - Over-limit requests return 429 with `X-RateLimit-*` headers.
  - A negative balance can cause 402 even on free models.
  - Source: [OpenRouter limits docs](https://openrouter.ai/docs/api-reference/limits)
- As of Dec 2026, OpenRouter lists 11 free models with image input:
  - `nvidia/nemotron-3.5-super-vl:free`: 120B MoE, 12B active, 1M context; text, image and video input; also accepts documents and GUI screenshots.
  - `nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free`: 256K context.
  - `google/gemma-4-31b-it:free`: 30.7B dense, 262K context, configurable thinking.
  - `google/gemma-4-26b-a4b-it:free`: MoE, 3.8B active, 262K context.
  - Perplexity Decider V1.3 / Flash, Nemotron rerank and Nemotron embed models: these output decisions, scores or embeddings, not chat, so they don't fit SkyFall.
  - Source: [OpenRouter models, free plus image filter](https://openrouter.ai/models?max_price=0&input_modalities=image)
- Nemotron 3.5 Super VL `:free` accepts `tools`, `tool_choice`, `response_format`, `reasoning`, `seed`, `temperature` and `max_tokens`. The page doesn't say which provider serves the free variant, and it gives no data policy. — [OpenRouter: Nemotron 3.5 Super VL free](https://openrouter.ai/nvidia/nemotron-3.5-super-vl:free)
- Gemma 4 31B `:free` accepts `tools`, `tool_choice`, `response_format` and `reasoning`. — [OpenRouter: Gemma 4 31B free](https://openrouter.ai/google/gemma-4-31b-it:free)
- `z-ai/glm-5.3-flash:free` has an OpenRouter page, but it did **not** appear in the free plus image-input filter. Its free status is contradictory: one source says the free "Ox Alpha" week ended at launch, after which list price applied (about $0.12/M input). — [OpenRouter glm-5.3-flash:free](https://openrouter.ai/z-ai/glm-5.3-flash:free); [apidog: GLM-5.3-Flash](https://apidog.com/blog/glm-5-3-flash-what-is/)
- Privacy: OpenRouter has separate privacy settings for free and paid models. Some free endpoints "may train" on inputs; a third-party mirror lists Google AI Studio (free) as 55-day retention, may train. OpenRouter itself doesn't store prompts unless you opt in, and a ZDR-only routing setting exists. — [OpenRouter privacy and logging](https://openrouter.ai/docs/guides/features/privacy-and-logging); [OpenRouter provider logging](https://openrouter.ai/docs/guides/privacy/provider-logging)

**Groq**
- Published base limits (the page calls them base limits for the Developer plan; in practice they look like free-plan values):
  - `openai/gpt-oss-120b`: 10 RPM, 100 RPD, 8K TPM, 200K TPD.
  - `openai/gpt-oss-20b`: same.
  - `qwen/qwen3.8-27b`: same.
  - whisper: 10 RPM, 100 RPD.
  - Source: [Groq rate limits](https://console.groq.com/docs/rate-limits)
- Vision models on Groq:
  - `qwen/qwen3.8-27b`: images up to 20 MB, **at most 3 images, 2,048 input tokens per image**, supports tool use and JSON mode with images.
  - `meta-models/muse-spark-open`: limited preview, contact Groq for access.
  - Source: [Groq vision docs](https://console.groq.com/docs/vision)
- Llama 4 Scout was deprecated June 17, 2026 and shut down **July 17, 2026**; Groq points to gpt-oss-120b as the replacement. Third-party guides still listing Scout at 30 RPM / 1,000 RPD are stale. An unconfirmed blog report says an email announced tighter free limits from Dec 14, 2026 (10 RPM, 100 RPD per model); this matches the current docs table. — [web search summary of Groq changelog and blogs](https://console.groq.com/docs/changelog); [grizzlypeaksoftware](https://www.grizzlypeaksoftware.com/articles/p/groq-api-free-tier-limits-in-2026-what-you-actually-get-uwysd6mb)
- Qwen3.8-27B is described on (mostly re-uploaded) Hugging Face model cards as:
  - A dense 27B native vision-language model (images and video), 262K context, thinking on by default but disableable, tunable `reasoning_effort`.
  - Self-reported **OSWorld-Verified 84.3** (vs Qwen3.6-27B 63.9) and AndroidWorld 81.9.
  - These are self-reported numbers from cards that look like reposts, not verified against an official Qwen blog.
  - Source: [Qwen/Qwen3.8-27B on Hugging Face](https://huggingface.co/Qwen/Qwen3.8-27B)

**Cerebras**
- Secondary sources say:
  - Cerebras closed its no-card free tier (one source dates this July 21, 2026).
  - New accounts get a one-time $5 credit after adding a payment method; it expires 30 days after it is granted.
  - The official wording reportedly says Cerebras "doesn't currently offer a no-cost tier that renews."
  - Free-trial limit for gpt-oss-120b: 5 RPM.
  - Older "1M tokens/day free" listings are outdated.
  - Sources: [claudelog: Is Cerebras free?](https://claudelog.com/faqs/is-cerebras-free/); [developersdigest: Cerebras rate limits](https://www.developersdigest.tech/rate-limits/cerebras); [benchlm: Cerebras free tier](https://benchlm.ai/free-tier/cerebras)
- This contradicts the OpenRouter blog (data verified Mar/Apr 2026), which lists Cerebras at 30 RPM and ~1M tokens/day, and Requesty (Nov 2026), which still says 1M tokens/day. — [OpenRouter blog](https://openrouter.ai/blog/tutorials/free-llm-apis-compared/); [Requesty](https://www.requesty.ai/blog/free-llm-apis)

**SambaNova**
- The free tier applies when no payment method is linked. Reported limits conflict: 20 RPM / 20 RPD / 200K TPD in one tracker, 30 RPM with no total cap in another. Free models named are DeepSeek-V3.1 and MiniMax-M2.7, both text. — [web search summary: costbench, yangmao.ai, freellm.net](https://costbench.com/software/llm-api-providers/sambanova-cloud/free-plan/)

**Mistral La Plateforme**
- Third-party figures (not confirmed in Mistral's docs):
  - Experiment tier: about 1 request/s, ~500k TPM, ~1B tokens/month, **per model**.
  - Requires phone verification and **opting into data training**.
  - Official docs only point to the admin console for live limits.
  - Sources: [Mistral usage limits docs](https://docs.mistral.ai/admin/user-management-finops/tier); [aicreditmart guide](https://aicreditmart.com/ai-credits-providers/mistral-ai-free-tier-la-plateforme-access-guide-2026/); [yangmao.ai](https://yangmao.ai/en/deals/mistral-free-api-tier/)
- The current Mistral models page describes these as image-capable:
  - Ministral 3 (3B / 8B / 14B), "best-in-class text and vision capabilities".
  - Hosted third-party models: GLM-5.4 ("agents can work from UI screenshots"), GLM 5.3 Flash and DeepSeek V4.1 Flash.
  - The page does not say which are free on Experiment.
  - Source: [Mistral models](https://docs.mistral.ai/getting-started/models)
- Image limits: 20 MB per image; PNG, JPG, JPEG, GIF, WEBP. — [Mistral known limitations (FR)](https://docs.mistral.ai/fr/resources/known-limitations)

**GitHub Models**
- Closed to new customers in June 2026 and **fully retired July 30, 2026**. The playground, catalog, inference API and BYOK are all gone. — [GitHub changelog: GitHub Models is now retired](https://github.blog/changelog/2026-07-30-github-models-is-now-retired/); [GitHub changelog: retirement on July 30](https://github.blog/changelog/2026-07-01-github-models-is-being-fully-retired-on-july-30-2026). The OpenRouter blog's table (15 RPM, 150–1,000 RPD) is stale. — [OpenRouter blog](https://openrouter.ai/blog/tutorials/free-llm-apis-compared/)

**Cloudflare Workers AI**
- 10,000 neurons/day free on both the Free and Paid Workers plans; resets 00:00 UTC; $0.011 per 1,000 neurons beyond that on Paid. Costs per million tokens:

  | Model | Neurons per M input / output tokens |
  |---|---|
  | `@cf/meta/llama-4-scout-17b-16e-instruct` | 24,545 / 77,273 |
  | `@cf/google/gemma-4-26b-a4b-it` | 9,091 / 27,273 |
  | `@cf/google/gemma-3-12b-it` | 31,371 / 50,560 |
  | `@cf/meta/llama-3.2-11b-vision-instruct` | 4,410 / 61,493 |
  | `@cf/mistralai/mistral-small-3.1-24b-instruct` | 31,876 / 50,488 |

  `@cf/moonshotai/kimi-k2.6` (vision plus agentic tool calling) **requires Workers Paid or prepaid credits** and is not covered by the free allocation.
  — [Cloudflare Workers AI pricing](https://developers.cloudflare.com/workers-ai/platform/pricing/); [Cloudflare: Llama 4 on Workers AI](https://blog.cloudflare.com/meta-llama-4-is-now-available-on-workers-ai/)

**NVIDIA build.nvidia.com (NIM API)**
- Many forum users report free keys capped at **40 RPM**; dozens of threads ask for 200 RPM. NVIDIA staff say limits depend on model, use case and overall traffic, and the forum is not the place to request increases. — [NVIDIA forum: API rate limit increase is NOT granted by requesting it here](https://forums.developer.nvidia.com/t/api-rate-limit-increase-is-not-granted-by-requesting-it-here/368420); [example 40 → 200 RPM request](https://forums.developer.nvidia.com/t/request-for-nvidia-build-api-rate-limit-increase-40-rpm-200-rpm/373495)
- Requesty lists NVIDIA at 40 RPM default, ongoing for prototyping. — [Requesty](https://www.requesty.ai/blog/free-llm-apis)
- NVIDIA's Oct 15, 2026 Nemotron 3.5 Super VL blog lists hosted access via OpenRouter, Baseten, Fireworks, Together and DeepInfra, and NIM via NGC. It does **not** mention a free build.nvidia.com endpoint. — [NVIDIA blog: Nemotron 3.5 Super VL](https://developer.nvidia.com/blog/nvidia-nemotron-3-5-super-vl-powers-specialized-agents-with-multimodal-reasoning)

**Hugging Face Inference Providers**
- Monthly credits: free users $0.10 (subject to change), PRO $2.00 with pay-as-you-go allowed, Team/Enterprise $2.00 per seat. — [HF Inference Providers pricing](https://huggingface.co/docs/inference-providers/pricing)

**Alibaba Cloud Model Studio (international)**
- New users get a free quota valid **90 days** (from first activation, Sept 8 rule). Rules:
  - Only Singapore-region models with International deployment scope are eligible.
  - The Beijing region has no free quota.
  - Re-registering grants nothing new.
  - Some models' quotas have been removed.
  - A "Free Quota Only" mode (off by default) stops service when the quota runs out.
  - Sources: [Alibaba Model Studio new-user free quota](https://www.alibabacloud.com/help/en/model-studio/new-free-quota); [validity adjustment notice](https://help.aliyun.com/en/model-studio/new-free-quota-validity-adjustment)
- A campaign page lists Qwen3-VL-Flash and Qwen3-VL-Plus at 1M free tokens each per 90 days. This is a marketing source, not billing docs. — [web search summary of Alibaba campaign page](https://www.alibabacloud.com/tr/campaign/ai-landing-page-token)

**Z.ai (Zhipu)**
- GLM-4.6V-Flash (9B vision-language model, 128K context, images, documents, charts, video frames) is listed as **free**; GLM-4.6V is $0.30/$0.90 per M tokens. OpenAI-compatible endpoint `api.z.ai/api/paas/v4/`. The GLM-4.6V family has native tool calling. — [apidog: GLM-4.6V API](https://apidog.com/blog/glm-4-6v-api/); [VentureBeat: GLM-4.6V](https://venturebeat.com/ai/z-ai-debuts-open-source-glm-4-6v-a-native-tool-calling-vision-model-for); [Z.ai GLM-4.6V docs](https://docs.z.ai/guides/vlm/glm-4.6v.md)
- GLM-5.3-Flash (320B-A18B, MIT license, native image input, 1M context): the free period ended. A 50% discount ran through Sept 9, 2026, then list price applied. — [apidog: GLM-5.3-Flash](https://apidog.com/blog/glm-5-3-flash-what-is/)

**Vercel AI Gateway**
- Every team gets a free tier covering **a subset of models**, rate limited per model (lower than paid). Free credits start at the first request; **once you purchase credits, the monthly free credit no longer applies**. ZDR is not available on free credits. Docs last updated 2026-12-16. — [Vercel AI Gateway pricing](https://vercel.com/docs/ai-gateway/pricing)
- A Vercel model page (via search) says free users (no payment made) get **$5 of credits every 30 days**. The pricing page itself does not state the amount. — [Vercel AI Gateway: GLM-4.6V Flash](https://vercel.com/ai-gateway/models/glm-4.6v-flash)

**Cohere**
- Trial key: 1,000 calls/month, not for production. — [Requesty](https://www.requesty.ai/blog/free-llm-apis). OpenRouter's table says "strictly non-commercial". — [OpenRouter blog](https://openrouter.ai/blog/tutorials/free-llm-apis-compared/)

### Inferences
Estimated SkyFall capacity per provider at ~10k input and ~500 output tokens per call (my arithmetic from the cited limits):
- **Cloudflare Gemma 4 26B A4B:** 10k × 9,091/1M ≈ 91 neurons in, plus 500 × 27,273/1M ≈ 14 out, ≈ 105 neurons/call → **~95 calls/day**, about 3–6 tasks. Assumes Gemma 4 on Workers AI accepts images, which is not verified.
- **Cloudflare Llama 4 Scout:** ≈ 245 + 39 ≈ 285 neurons → **~35 calls/day**.
- **Cloudflare Mistral Small 3.1:** ≈ 345 neurons → ~29 calls/day.
- **Cloudflare Llama 3.2 11B Vision:** ≈ 75 neurons → ~130 calls/day, but it is a weak model.
- **Groq qwen3.8-27b:** one SkyFall request (6–10k text plus 2,048 image tokens) is **at or above the 8K TPM cap**. Groq usually rejects such a request outright (413/429) or allows at most about one per minute, and 200K TPD ≈ 16–20 calls/day. It only works if the prompt is cut to ~5k tokens, for example as a fast "verifier" lane with a trimmed prompt.
- **OpenRouter:** 50 RPD = 1–3 tasks/day. With a one-time $10 credit purchase (not recurring; the credit stays spendable), 1,000 RPD ≈ 25–60 tasks/day at 20 RPM. That is the cheapest large step-up. Free variants are shared capacity, so expect upstream 429/502s at peak times. Keep a fallback chain.
- **Vercel:** $5/month on a model like Gemma 4 26B (~$0.10/M input on Cloudflare-equivalent pricing) would be about 4,000 calls/month, if such a model is in Vercel's free-tier subset. Not verified.
- **Mistral Experiment:** volume is the most generous found (1 req/s, ~1B tokens/month), but the vision models confirmed on the models page are Ministral 3 (small) and third-party GLM / DeepSeek. Opting into training is mandatory.
- **NVIDIA:** 40 RPM is plenty of rate, but the ToS restricts it to prototyping, and no current free vision model was verified.

### Gaps
- Could not get the full machine-readable OpenRouter `:free` list. The API fetch returned unrelated data, so the list above is the UI filter: free plus image input.
- Which upstream serves each OpenRouter `:free` vision model, and whether it logs or trains.
- NVIDIA build.nvidia.com current vision model catalog and any per-day cap.
- Z.ai GLM-4.6V-Flash rate limits and concurrency.
- Whether Gemma 4 26B on Cloudflare accepts images.
- Exact Vercel free-tier model list.
- Chutes, SiliconFlow, Together, Fireworks and Azure AI Foundry: no 2026 free-tier or free-vision evidence found. Treat them as paid or one-time-credit only until checked.
- Mistral Experiment per-model limits in the console.

---

## 3. Which free vision models are strong at screenshots / UI, and reliable at JSON?

### Takeaway
On paper, the strongest free-accessible screenshot or GUI models are:
- **Qwen3.8-27B** on Groq: self-reported OSWorld-Verified 84.3, unverified.
- **Nemotron 3.5 Super VL** on OpenRouter free: OSWorld-Verified ~51 per third parties; CharXiv 80.8 per NVIDIA.
- **Gemma 4 31B** on OpenRouter free (and AI Studio).

All three advertise tool calling and structured output. None has published ScreenSpot numbers in what I found. A small in-house screenshot eval is needed before choosing.

### Cited Findings
- Nemotron 3.5 Super VL (released Oct 15, 2026):
  - 120B total / 12B active MoE.
  - CharXiv 80.8% (84% with Python); Hermes Bench 63.44; LangChain Evals 87.05.
  - Over 600 output tokens/s on a Baseten endpoint.
  - Trained for "vision tool use"; no GUI or computer-use claims, and no ScreenSpot, OSWorld or MMMU in the NVIDIA post.
  - Source: [NVIDIA blog](https://developer.nvidia.com/blog/nvidia-nemotron-3-5-super-vl-powers-specialized-agents-with-multimodal-reasoning)
- Third-party aggregators list Nemotron 3.5 Super VL at **OSWorld-Verified 51.14** (mode unknown, tools enabled). — [web search summary: benchmarklist, DataLearner](https://www.datalearner.com/en/ai-models/pretrained-models/nemotron-3-5-super-vl/analysis)
- Nemotron 3 Nano Omni: ScreenSpot-Pro 57.8, OSWorld 47.4. — [HF blog: Nemotron 3 Nano Omni](https://huggingface.co/blog/nvidia/nemotron-3-nano-omni-multimodal-intelligence)
- Qwen3.8-27B self-reported: OSWorld-Verified 84.3, AndroidWorld 81.9, MathVision 90.0. These come from Hugging Face cards, many of them re-uploads, and are not confirmed by an official Qwen blog. — [Qwen/Qwen3.8-27B](https://huggingface.co/Qwen/Qwen3.8-27B)
- GLM-5.4 (hosted on Mistral): "agents can work from UI screenshots and architecture diagrams." — [Mistral models](https://docs.mistral.ai/getting-started/models)
- Groq documents JSON mode **with images** for qwen3.8-27b. — [Groq vision docs](https://console.groq.com/docs/vision)
- OpenRouter lists `response_format` and `tools` as supported for Nemotron 3.5 Super VL and Gemma 4 31B. The pages don't describe real-world reliability. — [OpenRouter Nemotron](https://openrouter.ai/nvidia/nemotron-3.5-super-vl:free); [OpenRouter Gemma 4 31B](https://openrouter.ai/google/gemma-4-31b-it:free)

### Inferences
- If the self-reported Qwen3.8-27B OSWorld figure holds even partly, it is the best free GUI-agent brain found. But Groq's 8K TPM free cap makes it unusable at SkyFall's prompt size unless the prompt is cut down hard.
- Nemotron 3.5 Super VL is the strongest free **unrestricted-prompt-size** option: 1M context, tools, `response_format`, OpenRouter `:free`. It is the leading non-Google primary or fallback candidate.
- Gemma 4 31B or 26B A4B is a reasonable third option. It is available on several free routes (OpenRouter, AI Studio, Cloudflare for 26B A4B), so it suits a "last resort" lane.
- For JSON reliability, prefer providers that enforce schemas server-side (`response_format` json_schema) over prompt-only JSON. Keep SkyFall's existing JSON repair and validation regardless.

### Gaps
- No ScreenSpot or ScreenSpot-Pro or MMMU numbers found for Nemotron 3.5 Super VL, Gemma 4 or Qwen3.8-27B.
- No independent JSON-validity or schema-adherence measurements for the free variants.
- Gemini 3.x Flash-Lite GUI benchmarks were not researched, so there is no head-to-head comparison.

---

## 4. Latency and throughput (third-party)

### Takeaway
Artificial Analysis shows the following for Gemma 4 31B on Cerebras:

| Mode | Time to first token | Output speed |
|---|---|---|
| Non-reasoning | ~0.6 s | ~1,200–1,800 t/s |
| Reasoning | ~1.5–2.2 s | ~1,500–2,000 t/s |

Most other hosts show 11–13 s time to first answer token in reasoning mode. Cerebras is no longer free, though.

Free OpenRouter routes have no published latency. Expect them to be slower and more variable than paid. **Disable thinking/reasoning** on any of these models to stay under 3–5 s.

### Cited Findings
- Gemma 4 31B (Reasoning), time to first answer token: Cerebras 1.46 s, SambaNova 11.94 s, Lightning AI 13.40 s. Output speed: Cerebras ~1,990 t/s, SambaNova ~195 t/s. Snapshots vary; another shows Cerebras at 2.16 s and 1,489 t/s. — [Artificial Analysis: Gemma 4 31B providers](https://artificialanalysis.ai/models/gemma-4-31b/providers)
- Gemma 4 31B (Non-reasoning), latency: Cerebras ~0.60 s, Together (FP8) 1.16 s, FriendliAI 1.41 s. Speed: Cerebras ~1,212–1,813 t/s. — [Artificial Analysis: Gemma 4 31B non-reasoning providers](https://artificialanalysis.ai/models/gemma-4-31b-non-reasoning/providers)
- Nemotron 3.5 Super VL: over 600 output t/s on Baseten (paid). — [NVIDIA blog](https://developer.nvidia.com/blog/nvidia-nemotron-3-5-super-vl-powers-specialized-agents-with-multimodal-reasoning)
- User's own measurement (from the task brief, not a citation): gemini-3.1-flash-lite 1–2 s; 3.7-flash 4–5 s; 3.5-flash with thinking ~26 s.

### Inferences
- The reasoning-mode TTFT gap (1.5 s on Cerebras vs ~12 s elsewhere) shows that thinking dominates latency. SkyFall should call these models non-reasoning: `reasoning` off or low, or Qwen's disable-thinking flag.
- Groq hardware is typically very fast, but its free TPM cap is the binding limit for SkyFall, not speed.

### Gaps
- No Artificial Analysis data found for Qwen3.8-27B on Groq, Nemotron 3.5 Super VL (besides the NVIDIA claim), Gemini 3.x Flash-Lite, or any `:free` OpenRouter variant.
- Image-input latency (vision encoder prefill for a 1600 px screenshot) is not covered by Artificial Analysis text-latency numbers.

---

## 5. Terms: commercial use, logging and training, regional restrictions (India)

### Takeaway
Free tiers commonly use your data for training:
- **Google AI Studio free:** trains, and human reviewers may read prompts.
- **Mistral Experiment:** opting into training is required.
- **Some OpenRouter free endpoints:** may train, though you can exclude them.
- **NVIDIA and Cohere:** free use is for prototyping or non-production only.

No India-specific restriction was found for any provider. EEA/UK users must use paid Gemini for apps served to them.

Screenshots of an end user's desktop are sensitive, so this matters for SkyFall.

### Cited Findings
- Google free tier: content is used to improve products, human reviewers may read it, and paid prompts are not used. EEA/UK/CH apps require the paid service. — [aifreeapi.com](https://www.aifreeapi.com/en/posts/google-gemini-api-free-tier)
- Mistral Experiment requires opting into data training. — [yangmao.ai](https://yangmao.ai/en/deals/mistral-free-api-tier/); [OpenRouter blog table: "Trains on data: Yes (Experiment tier)"](https://openrouter.ai/blog/tutorials/free-llm-apis-compared/)
- OpenRouter: separate training toggles for free models, ZDR-only routing available, OpenRouter itself doesn't store prompts by default, and some free providers "may train". — [OpenRouter privacy and logging](https://openrouter.ai/docs/guides/features/privacy-and-logging)
- NVIDIA: a forum user says production use is restricted by the ToS. This is an unofficial claim. Requesty describes the tier as for prototyping. — [NVIDIA forum](https://forums.developer.nvidia.com/t/api-rate-limit-increase-is-not-granted-by-requesting-it-here/368420); [Requesty](https://www.requesty.ai/blog/free-llm-apis)
- Cohere trial is "not for production use" / "strictly non-commercial". — [Requesty](https://www.requesty.ai/blog/free-llm-apis); [OpenRouter blog](https://openrouter.ai/blog/tutorials/free-llm-apis-compared/)
- Vercel: ZDR cannot be used with free credits. — [Vercel AI Gateway pricing](https://vercel.com/docs/ai-gateway/pricing)
- Alibaba free quota applies to the Singapore / International deployment only. — [Alibaba new free quota](https://www.alibabacloud.com/help/en/model-studio/new-free-quota)

### Inferences
- For a product shipped to end users, the cleanest $0 architecture is **bring-your-own-key**: each user pastes their own free AI Studio, OpenRouter, Groq or Cloudflare key. Per-user quotas then apply, and the terms bind the user rather than the developer. With a single shared developer key, the 20–500 RPD caps vanish within minutes across users.
- SkyFall should show a privacy notice when a free (training) lane is active, since screenshots may contain personal data.
- Suggested $0 chain, to validate with a live eval:
  1. **Primary:** Gemini 3.5 or 3.1 Flash-Lite (15 RPM / 500 RPD, 1–2 s).
  2. **Fallback 1:** OpenRouter `nvidia/nemotron-3.5-super-vl:free`, reasoning off, `response_format` on.
  3. **Fallback 2:** OpenRouter `google/gemma-4-31b-it:free` or `gemma-4-26b-a4b-it:free`.
  4. **Fallback 3:** Cloudflare Workers AI (Gemma 4 26B if images work, otherwise Llama 4 Scout), ~35–95 calls/day.
  5. **Escalation:** Gemini 3.8 Flash for hard steps only (20 RPD).
  6. **Optional:** Groq qwen3.8-27b as a trimmed-prompt verifier under 8K tokens.
  7. **Cheapest big upgrade:** a one-time $10 OpenRouter credit purchase, 50 → 1,000 free RPD.

### Gaps
- Exact NVIDIA API Trial ToS text and Groq free-plan commercial-use clause were not fetched.
- Whether OpenRouter's upstreams for `nemotron-3.5-super-vl:free` and `gemma-4-*:free` retain or train on data.
- No source mentioned India-specific blocks. Absence of evidence is not proof; confirm sign-up from India for Z.ai and Alibaba International.
