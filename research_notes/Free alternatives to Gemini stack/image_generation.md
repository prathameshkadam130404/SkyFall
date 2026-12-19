# Free Image Generation & Simple Image Editing Routes for SkyFall (as of 18 Dec 2026)

Scope: $0 routes a Windows 11 desktop app can call to make or edit pictures, today served by the Gemini image API (often 429, no free image quota) or by typing into ChatGPT or Gemini web. Cloud first (users may have no GPU), CPU-local second. "Free" means $0 every month; one-time credits are marked separately. Model names such as "Nano Banana 3", "gpt-image-2.6" and "FLUX 3 Image Klein" are written as the sources write them.

---

## 1. Google AI Studio / Gemini API: is any image generation free in late 2026?

### Takeaway
No. Google's own pricing page lists image output as "Not available" on the Free tier for every Gemini image model, from Nano Banana (2.5 Flash Image) through Nano Banana 3. The free AI Studio key cannot generate images, so the 429s SkyFall sees are expected, not a bug. Images are free only in Google's consumer apps (the Gemini app and the AI Studio web UI).

### Cited Findings
- On the official pricing page, the Free Tier column says "Not available" for image output on every Gemini image model. Some text and audio models are "Free of charge"; no image model is. — [Google AI Studio pricing](https://aistudio.google.com/docs/pricing) (ai.google.dev/gemini-api/docs/pricing now 301-redirects here)
- Paid prices per image (standard / batch):
  - Nano Banana 3: 1K $0.0336, 2K $0.0504, 4K $0.113, 8K $0.3402 (batch is half)
  - Nano Banana 2.1: 1K $0.0336
  - Gemini 3.1 Flash Image (Nano Banana 2): 1K $0.067
  - 3.1 Flash Lite Image (Nano Banana 2 Lite): 1K $0.0336
  - Gemini 3 Pro Image (Nano Banana Pro): 1K/2K $0.134, 4K $0.24
  - Gemini 2.5 Flash Image: $0.039
  - Source: [Google AI Studio pricing](https://aistudio.google.com/docs/pricing)
- The page also lists pricing changes effective 1 Jan 2027. Imagen 4 rows were past the part of the page I could read. — [Google AI Studio pricing](https://aistudio.google.com/docs/pricing)
- A tester on 2026-12-11 recorded no free API tier for Nano Banana 2 Lite, Nano Banana 3, Nano Banana 2 or Nano Banana Pro ("free only in AI Studio web app"). — [byoklist free image API guide](https://byoklist.com/guides/free-ai-image-api)
- Secondary 2026 blogs agree: free in the Gemini app, paid-only in the API. Reported paid Tier 1 limits are 100 RPM and 1,000 RPD. — [DEV Community](https://dev.to/alanwest/is-nano-banana-3-free-yes-in-the-gemini-app-no-in-the-api-paid-tier-only-43k4); [scriptbyai](https://www.scriptbyai.com/gemini-api-rate-limits/)
- **Stale info flag:** older guides claim "Nano Banana (Gemini 2.5 Flash Image) offers up to 500 free images/day". That is outdated. — [aifreeapi guide (stale)](https://www.aifreeapi.com/en/posts/gemini-image-generation-free-api), contradicted by the [official pricing page](https://aistudio.google.com/docs/pricing)
- Gemini app (consumer) free image limits: Google used to say "up to 100 image generations/day", then cut Nano Banana Pro to 2/day for free users in late 2025. The help page now says only "basic access" with no number. — [tech-insider comparison](https://tech-insider.org/free-ai-image-generator-app-gemini-bing-leonardo-krea-chatgpt-compared/); [news24online](https://news24online.com/tech/google-gemini-nano-banana-ai-daily-limit-free-vs-pro-ultra-how-many-images-can-you-generate-full-guide/633496/); [Tom's Guide](https://www.tomsguide.com/ai/google-and-openai-are-cutting-back-free-usage-for-gemini-3-pro-and-sora-2-here-are-the-new-limits)

### Inferences
- With a free key, SkyFall should treat the Gemini image API as paid-only and stop calling it first. Calling it with a free key will always fail (429 or no quota). Keep it only as an opt-in "user has billing" route.
- Typing the prompt into the Gemini or ChatGPT web app still works at $0 under each user's own app quota. It is the only free way to reach Gemini- or GPT-class image quality.

### Gaps
- I could not read the Imagen 4 rows on the official pricing page, so whether Imagen 4 has any free API quota is unconfirmed. Every secondary source says paid only.
- The current Gemini app free image count per day is unpublished.

---

## 2. Free cloud image APIs, provider by provider

### Takeaway
In December 2026 the only real $0-every-month, key-based, no-card cloud route with good volume is **Cloudflare Workers AI**: 10,000 neurons per day, enough for about 170–230 FLUX.1 [schnell] images or about 95 FLUX.2 [klein] 4B 1024² images a day. Next come **Hugging Face ZeroGPU Spaces** (5 GPU-min/day for a free account, 2 min anonymous), **Pollinations' keyless "Classic" endpoint** (1 image per 45 s per IP, 768², logo, small model) and **NVIDIA build.nvidia.com** (trial, evaluation only, flaky image models). Several 2025-era free routes are gone: Together FLUX.1-schnell-Free, HF free monthly Inference credits, Alibaba image free quotas, and Pollinations' free key tiers.

### Cited Findings

**Cloudflare Workers AI (best $0 recurring option)**
- 10,000 neurons per day at no charge on both the Free and Paid Workers plans. Overage is $0.011 per 1,000 neurons, and only on Workers Paid. The pricing page was modified 2026-12-14. — [Cloudflare Workers AI pricing](https://developers.cloudflare.com/workers-ai/platform/pricing/)
- Image model rates:

  | Model | Rate |
  |---|---|
  | `@cf/black-forest-labs/flux-1-schnell` | 4.80 neurons per 512×512 tile + 9.60 neurons per step |
  | `@cf/black-forest-labs/flux-2-klein-4b` | 5.37 neurons per input tile, 26.05 neurons per output tile |
  | `@cf/black-forest-labs/flux-2-klein-9b` | 1,363.64 neurons for the first MP, 181.82 per extra MP, 181.82 per input-image MP |
  | `@cf/black-forest-labs/flux-2-dev` | 18.75 per input tile per step, 37.50 per output tile per step |
  | `@cf/leonardo/lucid-origin` | 636 per tile + 12 per step |
  | `@cf/leonardo/phoenix-1.0` | 530 per tile + 10 per step |

  SDXL-Lightning and SD models are no longer on the pricing page. — [Cloudflare Workers AI pricing](https://developers.cloudflare.com/workers-ai/platform/pricing/)
- Independent test (2026-12-11): about 230 FLUX.1 [schnell] 512² images per day on the free allocation (about 43 neurons each at the default 4 steps). Needs an account ID and an API token. — [byoklist](https://byoklist.com/guides/free-ai-image-api)
- Third-party calculators say the 10k neurons are shared across all Workers AI models, so LLM calls on the same account reduce the image budget. — [Cloudflare free-tier search summary / xndr.io](https://xndr.io/blog/cloudflare-workers-ai-free-tier-neurons)
- FLUX.2 [klein] 4B on Workers AI "unifies image generation and editing in a single model". Input is a `multipart` object, output is base64, the model is under BFL terms, and Cloudflare lists zero data retention. — [Cloudflare model page](https://developers.cloudflare.com/workers-ai/models/flux-2-klein-4b/)

**Hugging Face**
- Free users now get **no** monthly Inference Providers credits; PRO gets $2 a month. The 2025-era "$0.10/month free" no longer exists. — [HF Inference Providers pricing](https://huggingface.co/docs/inference-providers/pricing)
- `hf-inference` removed FLUX.1-schnell on 15–16 July 2026 (HTTP 410). — [HF forum](https://discuss.huggingface.co/t/urgent-help-unusable-inference-credits-after-flux-1-schnell-removal/177901)
- ZeroGPU Spaces are free to use. Daily GPU quota: unauthenticated 2 min, free account 5 min, PRO 40 min. Quota resets 24 h after first use. Hardware is half an RTX Pro 6000 Blackwell (48 GB). The default `@spaces.GPU` duration is 60 s, and "remaining quota directly impacts priority in ZeroGPU queues". — [HF ZeroGPU docs](https://huggingface.co/docs/hub/spaces-zerogpu)
- **Stale info flag:** older docs and forum posts say 3.5 min free / 25 min PRO. A forum post also claims a "3 requests/day" limit for free accounts, which I could not verify officially. — [HF forum](https://discuss.huggingface.co/t/what-is-the-free-zerogpu-quota-for-1-space/178610)

**Pollinations.ai**
- The current API (gen.pollinations.ai) needs a secret `sk_` key. `pk_` app keys are now OAuth client IDs and return 401 on generation endpoints. Prepaid x402 keys (USDC) also exist. — [Pollinations docs](https://gen.pollinations.ai/docs/description/introduction)
- **Free API Classic (no key):** `https://image.pollinations.ai/prompt/{prompt}`. One image per 45 s per IP, scaled to fit within 768×768 area, served by the `sana` model. Over the limit it returns 402 with Retry-After (429 on HEAD). — [Pollinations docs](https://gen.pollinations.ai/docs/description/introduction); [APIDOCS.md](https://raw.githubusercontent.com/pollinations/pollinations/master/APIDOCS.md)
- Classic free images are JPEGs with "a small Pollinations logo in the corner". Logo-free images need enter.pollinations.ai. The docs warn that "limits, models and behaviour can change". — [APIDOCS.md](https://raw.githubusercontent.com/pollinations/pollinations/master/APIDOCS.md)
- On 2026-12-11 the legacy image.pollinations.ai worked without a key but no longer appears in the main docs. — [byoklist](https://byoklist.com/guides/free-ai-image-api)
- Zero-price models still need a positive Quest or paid balance, at 20 RPM and 2,000 requests per rolling 24 h per account. — [Pollinations docs](https://gen.pollinations.ai/docs/description/introduction)
- The live image catalog has **no** $0 image model. Cheapest per image: flux.1-schnell $0.002, z-image-turbo $0.004, flux.2-klein-4b $0.005, p-image $0.005. — [Pollinations image models](https://gen.pollinations.ai/image/models)
- Quest rewards for first key creation and first app login are about 0.25 pollen (USD) each, roughly 60 Z-Image Turbo images. These are one-time credits. — [byoklist](https://byoklist.com/guides/free-ai-image-api)
- **Stale info flag:** 2025 SDKs and DeepWiki describe `pk_` keys at "1 pollen/IP/hour" and unlimited `sk_` keys. The current docs contradict this. — [PyPI SDK](https://pypi.org/project/PollinationAI-SDK/); [DeepWiki](https://deepwiki.com/pollinations/pollinations/7-api-reference) vs [Pollinations docs](https://gen.pollinations.ai/docs/description/introduction)

**Together AI**
- `FLUX.1-schnell-free` was removed on 2025-12-23 and `FLUX.1-schnell` on 2026-08-19. FLUX.1-Kontext-dev was removed 2026-02-25; Kontext-pro and Kontext-max are due for removal 2026-12-18. — [Together deprecations](https://docs.together.ai/docs/deprecations.md)
- Image models need a positive credit balance. — [byoklist](https://byoklist.com/guides/free-ai-image-api)
- **Stale info flag:** 2026 blogs still advertise the free endpoint. — [dev.to (stale)](https://dev.to/build996/together-ai-free-api-run-llama-33-deepseek-r1-and-flux-image-generation-for-free-in-2026-19of)

**NVIDIA build.nvidia.com**
- Credits were replaced by per-model rate limits that NVIDIA does not publish. Trial terms limit use to "internal testing and evaluation… not in production". — [NVIDIA forum](https://forums.developer.nvidia.com/t/api-credits-for-build-nvidia-com/306633/2); [aliteq write-up](https://aliteq.com/nvidia-build-free-hosted-models)
- A tester on 2026-12-11 saw "up to 40 requests/minute for most models", with FLUX.1-schnell and others hosted. — [byoklist](https://byoklist.com/guides/free-ai-image-api)
- Reliability: in June 2026, hosted image NIMs (SDXL, Qwen-Image) returned 404 "Function not found for account" on the free tier, with no fix confirmed. In October 2026 a FLUX.1-dev thread reported 500 errors and timeouts. — [NVIDIA forum June 2026](https://forums.developer.nvidia.com/t/hosted-image-gen-nims-sdxl-qwen-return-404-function-not-found-for-account-on-free-tier-june-2026/374508); [NVIDIA forum FLUX dev 500s](https://forums.developer.nvidia.com/t/flux-1-dev-returning-500-retries-exhausted-3-3-timeouts-since-oct-2/384929)

**Alibaba Cloud Model Studio**
- On 2026-10-29 the platform removed new-user free quotas for the qwen-image family, the qwen-image-edit family and Wan image models (wan2.2/2.5/2.6 t2i, wan2.6-image). Quota already granted stays usable until it expires. Free quotas exist only in the Singapore region, last 90 days, and are limited to one per person. Page updated 2026-12-11. — [Alibaba free quota page](https://www.alibabacloud.com/help/en/model-studio/new-free-quota)
- **Conflict:** promotional pages still show "50 images / 90d" (Qwen-Image-3.0-Pro), "10 images / 90d" (Wan2.7-Image-Pro) and "100 images / 90d" (Qwen-Image-2.0). Even where real, these are one-time credits. — [Alibaba search summary / campaign pages](https://www.alibabacloud.com/en/campaign/ai-landing-page-token?_p_lc=1) vs [free quota page](https://www.alibabacloud.com/help/en/model-studio/new-free-quota)

**SiliconFlow**
- Qwen-Image is paid at $0.042 per image. A third-party listing says Kolors (`Kwai-Kolors/Kolors`) is free on siliconflow.cn (China site) with unpublished limits and may be charged on the international site. New accounts reportedly get about $1 (international) or ¥14 (China) once. — [SiliconFlow blog](https://www.siliconflow.com/blog/qwen-image-is-here-on-siliconflow-superior-text-rendering-precise-image-editing); [ayautomate listing](https://www.ayautomate.com/free-models/siliconflow-kwai-kolors-kolors); [yangmao.ai](https://yangmao-ai.pages.dev/en/providers/siliconflow/free-api/)

**Paid-only, with no recurring free image tier (tested 2026-12-11)**
- Replicate FLUX.1 schnell costs $3 per 1,000 images. fal charges $0.003/MP for FLUX schnell and $0.005/MP for Z-Image Turbo. xAI image starts at $0.02 per image. OpenAI gpt-image-2.6 costs $30 per 1M output tokens. OpenRouter has 78 image-output models and none are free. — [byoklist](https://byoklist.com/guides/free-ai-image-api)

**Microsoft**
- Bing Image Creator is consumer-only with no API. It gives 15 fast creations a day and then slows to standard speed. Models are MAI-Image-2.5-Flash and MAI-Image-2e, and editing uploaded images works only with MAI-Image-2.5-Flash. Several sources call free output non-commercial. — [Bing Image Creator](https://www.microsoft.com/en-us/bing/features/bing-image-creator); [morphed.app](https://morphed.app/blog/bing-image-creator-limits); [tech-insider](https://tech-insider.org/bing-image-creator-setup-2026/)
- Azure DALL-E 3 deployments were retired on 4 March 2026. — [tech-insider (secondary)](https://tech-insider.org/bing-image-creator-setup-2026/)

**Puter.js ("user-pays")**
- The developer pays nothing. Each end user signs in with their own Puter account and covers their own AI cost through `puter.ai.txt2img()`. Models listed include gpt-image-2.6, nano-banana (gemini-3.1-flash-image), imagen-4.0, flux-2-klein-4b/9b, flux-schnell, lucid-origin, qwen-image and SD3.5-medium. Page updated 13 Nov 2026. It is marketed as "Free, Unlimited", but the page gives no per-user free allowance. — [Puter tutorial](https://developer.puter.com/tutorials/free-unlimited-image-generation-api/)

**ChatGPT web (fallback through the browser)**
- OpenAI does not publish a fixed daily image quota for free ChatGPT users. Older figures of 2–3 per day are outdated. — [tech-insider comparison](https://tech-insider.org/free-ai-image-generator-app-gemini-bing-leonardo-krea-chatgpt-compared/); [MacRumors 2024 (stale)](https://www.macrumors.com/2024/08/09/chatgpt-two-images-per-day-for-free/)

### Inferences
- These daily counts are computed from Cloudflare's published formula (assuming steps are billed once per image, as the page states) and the 10,000 neurons per day:

  | Model and size | Neurons per image | Images per day |
  |---|---|---|
  | FLUX.1 schnell 1024², 4 steps | 4×4.8 + 4×9.6 = 57.6 | ~173 |
  | FLUX.1 schnell 512² | 43.2 | ~231 |
  | FLUX.2 klein 4B 1024² | 4×26.05 ≈ 104 | ~96 |
  | FLUX.2 klein 4B 1024² edit with one 1024² input | ≈ 126 | ~79 |
  | FLUX.2 klein 9B 1 MP | 1,364 | ~7 |
  | Lucid Origin 1024² | 2,544 + steps | ~3 |
  | FLUX.2 dev 1024², 20 steps | ≈ 3,000 | ~3 |

  Cloudflare is the only no-card route with enough daily volume for a desktop assistant.
- Free volume is per Cloudflare account. If SkyFall ships one shared token, every user drains the same 10k. The scalable design is "bring your own free Cloudflare token", the same pattern as the user's own AI Studio key.
- Pollinations Classic needs no key and works as a last-resort fallback for low-stakes images. It brings a logo, a 768² cap, a 45 s per-IP throttle, a weak model and no stability promise.
- ZeroGPU Spaces through `gradio_client` give strong open models (Qwen-Image, FLUX.2, Z-Image) for free. 5 min a day of 48 GB GPU is roughly 20–60 images at 5–15 s each, but queues, Space churn and changing endpoint names make this a fallback, not the primary route.
- NVIDIA's trial terms forbid production use and its image endpoints have been flaky, so it suits only the developer's own testing.

### Gaps
- I did not research Ideogram, Leonardo or Recraft developer API free credits, or Stability's free tier. byoklist does not list them as free, but I have no primary confirmation.
- I could not confirm a per-user free allowance for Puter.js, or whether it works outside a browser in a Windows desktop context.
- I could not confirm whether Cloudflare's 10k neurons are shared across all models on an account from the official page; only third-party calculators say so.
- I did not find a free API for Z-Image-Turbo beyond Pollinations (paid $0.004), fal (paid) and HF Spaces.

---

## 3. Quality ranking and speed of the models you can get free

### Takeaway
Measured by Artificial Analysis open-weights Elo, the best models with a $0 route are:
- FLUX.2 [dev], 1000 (Cloudflare, about 3 a day)
- Z-Image Turbo, 935 (HF Spaces)
- FLUX.2 [klein] 9B, 929 (Cloudflare, about 7 a day)
- Qwen-Image, 911 (HF Spaces)
- FLUX.2 [klein] 4B, 835 (Cloudflare, about 96 a day)
- FLUX.1 [schnell], 743, last of the 24 listed (Cloudflare, about 173–231 a day)

The overall leaders (GPT Image 2.6 at 1264 on v2.1, Nano Banana family) are paid-API only. You reach them free only through the ChatGPT or Gemini consumer apps.

### Cited Findings
- AA-Image-T2I v2.1 open-weights board (FLUX.2 [dev] = 1000 anchor):

  | Rank | Model | Elo | Released |
  |---|---|---|---|
  | 1 | Ming-Image-0.2-Design | 1093 | — |
  | 2 | H3-Image | 1064 | — |
  | 3–5 | Qwen-Image-2.1 | 1045 | — |
  | 3–5 | FLUX 3 Image Klein | 1038 | — |
  | 9 | FLUX.2 [dev] | 1000 | — |
  | 12–17 | HiDream-O1-Image | 979 | — |
  | 19–20 | Z-Image Turbo | 935 | — |
  | 19–20 | FLUX.2 [klein] 9B | 929 | — |
  | 21 | Qwen Image | 911 | Aug 2025 |
  | 22 | FLUX.2 [klein] 4B | 835 | — |
  | 22–23 | FLUX.1 [dev] | 812 | — |
  | 24 | FLUX.1 [schnell] | 743 | Aug 2024 |

  Source: [Artificial Analysis open-weights leaderboard](https://artificialanalysis.ai/image/leaderboard/text-to-image/open-weights)
- Overall v2.1 leader: GPT Image 2.6 Sunburst (max) at 1264, then GPT Image 2.6 Flare (max) 1228 and GPT Image 2.5 Sunburst 1227. Snapshot scraped 2026-12-14. — [AA T2I v2.1](https://artificialanalysis.ai/image/leaderboard/text-to-image); [benchmarklist](https://benchmarklist.com/arenas/artificial_analysis_text_to_image/)
- **Stale info flag:** pre-rebuild AA scores (e.g. GPT Image 2 (high) at 1369) use a different scale and are not comparable. — [AA rebuild news](https://alphasignal.ai/news/artificial-analysis-rebuilds-its-image-arena-to-rank-models-by-real-work)
- SD 3.5, SDXL, Lucid Origin and Hunyuan Image were not on the open-weights v2.1 page I fetched. — [AA open-weights](https://artificialanalysis.ai/image/leaderboard/text-to-image/open-weights)

### Inferences
- **Practical free quality ladder for SkyFall:**
  1. ChatGPT or Gemini web through the user's own session (best quality, slow, needs a UI flow)
  2. Cloudflare FLUX.2 klein 4B (good, ~96 a day, also edits)
  3. HF Space with Z-Image Turbo or Qwen-Image (good, small quota)
  4. Cloudflare FLUX.1 schnell (fast, weakest of the FLUX options, highest volume)
  5. Pollinations Classic (low quality)
- Typical latency: FLUX.1 schnell and klein are 1–4-step distilled models and usually finish in a few seconds on hosted GPUs. Lucid Origin and FLUX.2 dev are many-step and slower and costlier.

### Gaps
- No source I found gives published per-image latency for Cloudflare Workers AI image models; the latency above is my estimate.
- I found no LMArena image leaderboard snapshot for December 2026.

---

## 4. Free image editing / image-to-image

### Takeaway
The best $0 editing routes are:
- **Cloudflare FLUX.2 [klein] 4B/9B**: these are generation-plus-editing models with input-image pricing, about 79 one-image edits a day at 1024².
- **Qwen-Image-Edit HF ZeroGPU Spaces**: the official Space plus 8-step "Fast" community variants, limited by the 5 min/day quota.
- **The Gemini or ChatGPT consumer apps** through the browser.

Paid-API editors (Nano Banana, gpt-image, Kontext) have no free API tier. Alibaba's free qwen-image-edit quota was removed 2026-10-29, and Together's Kontext models are being removed.

### Cited Findings
- FLUX.2 klein 4B on Workers AI "unifies image generation and editing in a single model", billed at 5.37 neurons per input tile. Klein 9B is billed at 181.82 neurons per input-image MP. — [Cloudflare model page](https://developers.cloudflare.com/workers-ai/models/flux-2-klein-4b/); [Cloudflare pricing](https://developers.cloudflare.com/workers-ai/platform/pricing/)
- ZeroGPU Spaces for Qwen-Image-Edit:
  - official `Qwen/Qwen-Image-Edit`
  - `multimodalart/Qwen-Image-Edit-Fast` and `LLMhacker/Qwen-Image-Edit-Fast` (8-step, Lightning LoRA)
  - `zerogpu-aoti/Qwen-Image-Edit-Multi-Image`
  - Relight and Outpaint variants

  Sources: [Qwen Space](https://huggingface.co/spaces/Qwen/Qwen-Image-Edit/tree/main); [Qwen-Image-Edit-Fast](https://huggingface.co/spaces/multimodalart/Qwen-Image-Edit-Fast); [LLMhacker README](https://huggingface.co/spaces/LLMhacker/Qwen-Image-Edit-Fast/blob/main/README.md?code=true)
- ZeroGPU quotas: anonymous 2 min a day, free account 5 min. — [HF ZeroGPU docs](https://huggingface.co/docs/hub/spaces-zerogpu)
- Pollinations has `POST /v1/images/edits` (multipart or base64), but every edit-capable model in the catalog is paid (e.g. p-image-edit $0.01, flux.2-klein not edit-priced, gpt-image, nano-banana). — [Pollinations docs](https://gen.pollinations.ai/docs/description/introduction); [Pollinations image models](https://gen.pollinations.ai/image/models)
- Alibaba removed new-user free quota for qwen-image-edit, qwen-image-edit-plus and qwen-image-edit-max on 2026-10-29. — [Alibaba free quota page](https://www.alibabacloud.com/help/en/model-studio/new-free-quota)
- Together removed FLUX.1-Kontext-dev (2026-02-25); Kontext pro and max are due for removal 2026-12-18. — [Together deprecations](https://docs.together.ai/docs/deprecations.md)
- Bing Image Creator can edit uploaded images with MAI-Image-2.5-Flash, in the consumer UI only. — [morphed.app / Microsoft summary](https://morphed.app/blog/bing-image-creator-limits)

### Inferences
- **Primary free edit route:** Cloudflare FLUX.2 klein 4B (same token as generation, ~79 edits a day).
- **Higher-fidelity instruction edits:** fall back to a Qwen-Image-Edit Space, then to the user's ChatGPT or Gemini web session.
- For "paste the image I made in ChatGPT into Photoshop", no image API is needed. It is a clipboard or download handoff, which is outside this note's scope.

### Gaps
- I did not verify the exact `gradio_client` endpoint names or parameters for the Qwen-Image-Edit Spaces. They also change when Space authors update.
- I did not confirm the exact multipart field names for reference images on Cloudflare FLUX.2 klein; they are in the linked JSON schema I did not fetch.
- I did not research FLUX.1 Kontext [dev] or FLUX.2 editing Spaces on HF.

---

## 5. CPU-only local options

### Takeaway
On CPU, the only practical local route is FastSD CPU (OpenVINO) with 1-step distilled models:
- About 0.8 s per 512² image with SDXS-512 on a desktop Core i7-12700.
- About 2.5–5.6 s per image with SDXL-Turbo 1-step on OpenVINO (2.5 s with the TAESDXL decoder).
- Roughly 10–30 s per image on older or low-end laptop CPUs with LCM models.

Quality is far below FLUX.2 or Z-Image. Large modern models (Z-Image Turbo 6B, FLUX) are impractical on CPU.

### Cited Findings
- FastSD CPU README:
  - 0.82 s for one 512×512 image on a Core i7-12700 using OpenVINO with SDXS-512-0.9
  - 1-step SD Turbo is a built-in mode (LCM, OpenVINO, 512²)

  Source: [FastSD CPU GitHub](https://github.com/rupeshs/fastsdcpu)
- SDXL-Turbo 1 step at 512² on a Core i7-12700: PyTorch 10 s, OpenVINO 5.6 s, OpenVINO + TAESDXL 2.5 s. — [FastSD CPU GitHub](https://github.com/rupeshs/fastsdcpu)
- Laptop reports (older, unversioned):
  - LCM-dreamshaper-v7-openvino, 4 steps: about 20 s
  - Core i5-7200U laptop: about 30 s

  Sources: [DEV Community](https://dev.to/webdeveloperhyper/image-generative-ai-on-pc-without-gpu-free-and-fast-fastsd-cpu-1jio); [DEV Community 2](https://dev.to/besworks/diffusing-images-on-a-laptop-with-no-gpu-31dn)
- Z-Image Turbo is 6B parameters, about 13 GB in FP8. Ollama's image models are macOS-only as of 2026-12-11. ComfyUI runs locally at 127.0.0.1:8188. — [byoklist](https://byoklist.com/guides/free-ai-image-api)
- Z-Image Turbo has a stable-diffusion.cpp path, but nobody publishes CPU timings. One M3 Metal report showed 600 s per iteration in sd.cpp versus 19 s/it in ComfyUI. — [localaimaster (secondary)](https://localaimaster.com/blog/image-generation-without-gpu); [sd.cpp issue #1030](https://github.com/leejet/stable-diffusion.cpp/issues/1030)

### Inferences
- A CPU-local tier is worth having only as an offline "always works" fallback: FastSD CPU / OpenVINO with SDXS-512 or SD-Turbo at 512², a few seconds per image on a modern laptop, with clearly lower quality. On a 16 GB laptop, SDXL-Turbo through OpenVINO fits; Z-Image or FLUX on CPU does not.

### Gaps
- I found no 2026-dated SD-Turbo or SDXL-Turbo benchmark on a mobile CPU (e.g. Core Ultra or Ryzen 7040/8040 laptops). The CPU-local timings come from a desktop i7-12700 or from older laptops.
- I found no stable-diffusion.cpp CPU-only timings on x86.

---

## 6. Terms: commercial use, content rules, prompt privacy, India availability

### Takeaway
- Cloudflare: FLUX models under BFL terms, zero data retention, available globally. It is the cleanest free option.
- NVIDIA trial: evaluation only, not production.
- Bing free: reportedly non-commercial.
- Pollinations Classic: adds a logo, and behavior "can change".
- Alibaba free quota: Singapore region only, one per person.
- HF Spaces: each Space carries its model's license.

I found no India-specific blocks for the recommended routes.

### Cited Findings
- Cloudflare FLUX.2 klein is governed by Black Forest Labs terms (bfl.ai/legal/terms-of-service) and Cloudflare lists zero data retention. — [Cloudflare model page](https://developers.cloudflare.com/workers-ai/models/flux-2-klein-4b/)
- NVIDIA trial terms cover "internal testing and evaluation purposes, not in production". — [aliteq](https://aliteq.com/nvidia-build-free-hosted-models); [byoklist](https://byoklist.com/guides/free-ai-image-api)
- Pollinations:
  - Classic free images carry a corner logo, and `safe=true` turns on stricter filtering (default false).
  - Community models send "prompts, input media and other request content" to the upstream owner's infrastructure.

  Sources: [APIDOCS.md](https://raw.githubusercontent.com/pollinations/pollinations/master/APIDOCS.md); [Pollinations docs](https://gen.pollinations.ai/docs/description/introduction)
- Bing Image Creator free output is reportedly not permitted for commercial use. — [tech-insider (secondary)](https://tech-insider.org/bing-image-creator-setup-2026/)
- Alibaba free quota: Singapore region and international deployment only, one per person (linked by ID, phone or email), with account information completed before activation. — [Alibaba free quota page](https://www.alibabacloud.com/help/en/model-studio/new-free-quota)
- HF ZeroGPU: hosting needs an account in good standing that is at least 30 days old with a verified email; using public Spaces is free for all. — [HF ZeroGPU docs](https://huggingface.co/docs/hub/spaces-zerogpu)

### Inferences
- FLUX.1 [schnell] weights are Apache-2.0 (general knowledge, not re-verified here), so its outputs are the safest for commercial use. FLUX.2 klein and dev outputs fall under BFL's terms and should be checked before commercial promises.
- Pollinations Classic sends prompts to a third party with unclear retention. SkyFall should not send private screen-derived text there without telling the user.

### Gaps
- I did not verify current public-feed or prompt-visibility behavior for Pollinations; the old `private=true` / feed is not mentioned in the current docs.
- I did not verify that Cloudflare Workers AI, HF Spaces or Pollinations are reachable from India. I found nothing about blocks.
- I did not read the BFL FLUX.2 klein license text to see whether commercial output is allowed on Cloudflare.

---

## Recommended routing (synthesis, inference only)

| Order | Route | Cost / auth | Daily free volume | Quality (AA Elo) | Edit? |
|---|---|---|---|---|---|
| 1 | Cloudflare Workers AI `flux-2-klein-4b` (user's own free CF token) | $0 recurring, no card | ~96 gens or ~79 edits at 1024² | 835 | Yes |
| 1b | Cloudflare `flux-1-schnell` (same token, when klein budget runs out or speed is the priority) | same 10k pool | ~173 at 1024² | 743 | No |
| 2 | HF ZeroGPU Space (Z-Image Turbo / Qwen-Image / Qwen-Image-Edit) via `gradio_client` + user's HF token | $0, 5 GPU-min/day (2 anon) | ~20–60 (est.) | 911–935 | Yes (Qwen-Image-Edit) |
| 3 | Existing chat-app route (ChatGPT / Gemini web in the user's browser) | user's free app quota (unpublished) | small | top tier (GPT Image / Nano Banana) | Yes |
| 4 | Pollinations Classic `image.pollinations.ai/prompt/...` | no key | 1 per 45 s per IP, 768², logo | low (sana) | No |
| 5 | CPU local: FastSD CPU / OpenVINO SDXS or SD-Turbo | offline | unlimited | low | img2img only |
| opt-in | Gemini API (Nano Banana 2 Lite / 3) | paid only, $0.0336 per 1K image | — | high | Yes |
