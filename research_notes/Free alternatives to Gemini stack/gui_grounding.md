# Free GUI Grounding Models & Endpoints (state as of 2026-12-18)

Scope: "where do I click for X on this screenshot" models — open-weight and closed — and where each can be called for $0, plus CPU-only local options. Context: SkyFall today = on-device MAI-UI-2B (Q8 GGUF, llama-server, GPU) + cloud Gemini `box_2d` cross-check.

Research budget note: ~22 searches/fetches. Many 2026 numbers come from aggregators or secondary papers; each is flagged. Several provider pages did not state rate limits; those are listed as gaps rather than guessed.

---

## 1. State-of-the-art open grounding models and their benchmark scores

### Takeaway
At the 2B size, **UI-Venus-1.5-2B (Feb 2026) now matches or beats MAI-UI-2B on every grounding benchmark** (ScreenSpot-Pro 57.7 vs 57.4, OSWorld-G 59.4 vs 52.0, UI-Vision 44.8 vs 30.3). At 8B, UI-Venus-1.5-8B (68.4 SS-Pro) and MAI-UI-8B (65.8; 70.9 with zoom-in) lead. Mid-2026 leaderboard tops (KV-Ground ~80.5–80.9, Indeed-UI-32B 82.7) come from aggregators and use zoom-in/multi-pass, so they are not directly comparable with single-pass scores.

### Cited Findings

**Consolidated single-pass table** (UI-Venus-1.5 tech report, arXiv 2602.09082v2, 24 Feb 2026; `*` = values the report itself flags as possibly needing verification) — [UI-Venus-1.5 report](https://arxiv.org/html/2602.09082)

| Model | SS-v2 | SS-Pro | OSWorld-G | UI-Vision | VenusBench-GD | MMBench-GUI L2 |
|---|---|---|---|---|---|---|
| UI-Venus-1.5-2B | 92.8 | 57.7 | 59.4 | 44.8 | 67.3 | 80.3 |
| UI-Venus-1.5-8B | 95.9 | 68.4 | 69.7 | 46.5 | 72.3 | 88.1 |
| UI-Venus-1.5-30B-A3B | 96.2 | 69.6 | 70.6 | 54.7 | 75.0 | 88.6 |
| Holo2-8B | 93.2 | 58.9 | 63.5* | 35.1* | 56.4* | 84.5* |
| Holo2-30B-A3B | 94.9 | 66.1 | 65.2* | 40.9* | 59.5* | 86.8* |
| MAI-UI-2B | 92.5 | 57.4 | 52.0 | 30.3 | 55.4* | 82.6 |
| MAI-UI-8B | 95.2 | 65.8 | 60.1 | 40.7 | 65.2* | 88.8 |
| MAI-UI-32B | 96.5 | 67.9 | 67.6 | 47.1 | – | 91.3 |
| GTA1-7B | 92.4 | 50.1 | 60.1 | – | 46.4 | – |
| GTA1-32B | 95.2 | 63.6 | 65.2 | – | 58.8 | – |
| Qwen3-VL-2B | 85.6 | 40.6 | 47.7 | 13.1 | 45.2 | 69.5 |
| Qwen3-VL-8B | 92.1 | 52.7 | 57.5 | 21.9 | 55.1 | 81.4 |
| Qwen3-VL-30B-A3B | 91.7 | 53.7 | 61.2 | 25.6 | 52.4 | 83.7 |
| UI-TARS-1.5-7B | 91.6 | 35.7 | 52.8 | 22.3 | 40.7 | 64.3 |
| GUI-Owl-7B | 92.8 | 54.9 | 55.9 | – | – | 80.5 |
| GUI-Owl-32B | 93.1 | 58.0 | 58.0 | – | – | 83.0 |
| OpenCUA-7B | 92.3 | 50.0 | 55.3 | 29.7 | 48.2 | – |
| OpenCUA-32B | 93.4 | 55.3 | 59.6 | 33.3 | 50.1 | – |
| OpenCUA-72B | 92.9 | 60.8 | – | 37.3 | – | – |
| Seed1.8 (ByteDance, closed) | – | 64.3 | – | – | – | – |

- MAI-UI (Tongyi/Alibaba "MAI-UI", arXiv 2512.22047) zoom-in scores: MAI-UI-2B SS-Pro 62.8, OSWorld-G 55.9, UI-Vision 31.9; MAI-UI-8B SS-Pro 70.9, OSWorld-G 64.2; MAI-UI-32B SS-Pro 73.5, OSWorld-G 70.9. Family spans 2B–235B-A22B but **only 2B and 8B are open-sourced**. — [MAI-UI blog](https://tongyi-mai.github.io/MAI-UI-blog/), [arXiv 2512.22047](https://arxiv.org/abs/2512.22047v1)
- MAI-UI blog baseline table also gives: Gemini-3-Pro SS-Pro 72.7, Seed1.8 73.1 (note: conflicts with UI-Venus report's 64.3 for Seed1.8), UI-Venus-72B (v1) SS-Pro 61.9 / OSWorld-G 70.4 / UI-Vision 36.8, Phi-Ground SS-v2 83.8 / UI-Vision 27.2, InfiGUI-G1-7B UI-Vision 26.1 / MMBench-GUI 80.8, UI-TARS-72B UI-Vision 25.5, OS-Atlas-7B SS-v2 85.1. — [MAI-UI blog](https://tongyi-mai.github.io/MAI-UI-blog/)
- UI-TARS-1.5 SS-Pro: GitHub README reports 61.6 (likely the larger/unreleased UI-TARS-1.5, not the open 7B), vs 35.7 for UI-TARS-1.5-7B in third-party eval. No UI-TARS-2 grounding numbers found; UI-TARS-2 report is arXiv 2509.02544. — [UI-TARS-2 arXiv](https://arxiv.org/abs/2509.02544); [UI-Venus-1.5 report](https://arxiv.org/html/2602.09082)
- Holo2 (H Company) self-reported SS-Pro: Holo2-4B 57.2, Holo2-8B 58.9, Holo2-30B-A3B 66.1; **Holo2-235B-A22B Preview 70.6 single-step, 78.5 with 3-step agentic localization**. — [HF blog: Holo2-235B](https://huggingface.co/blog/Hcompany/introducing-holo2-235b-a22b), [Holo2-4B card](https://huggingface.co/Hcompany/Holo2-4B)
- Holo2-30B-A3B: VenusBench-GD 71.6, UI-Vision 83.0 per UI-Venus GitHub table (these conflict sharply with the 59.5/40.9 in the UI-Venus-1.5 paper — likely different eval settings or a table error; treat as unverified). — [UI-Venus GitHub](https://github.com/inclusionAI/UI-Venus)
- **Holo3-35B-A3B** (H Company, 2026, Apache-2.0) exists; card claims "top-tier" SS-Pro/OSWorld-G (numbers only in an image) and OSWorld-Verified 77.8%. Not deployed on HF Inference Providers. — [Holo3-35B-A3B card](https://huggingface.co/HCompany/Holo3-35B-A3B)
- Qwen3-VL 8B SS-Pro 62.0 as measured in GUI-Owl-1.5 paper (conflicts with 52.7 in UI-Venus-1.5 report — eval prompts/resolution matter a lot). — [GUI-Owl-1.5 arXiv 2602.16855](https://arxiv.org/pdf/2602.16855); official Qwen3-VL table at [arXiv 2511.21631](https://arxiv.org/pdf/2511.21631) (column extraction garbled; per-size mapping not verified)
- Mid/late-2026 leaderboard claims (aggregators, unverified against official ScreenSpot-Pro site): KV-Ground-GuiOwl1.5-8B + ZoomIn 80.5%, KV-Ground top-two 80.9/80.5 surpassing Gemini 3 Pro's 72.7; Indeed-UI-32B 82.7 and Indeed-UI-8B 81.0 (Sept 2026); VISTA (≥30B, multi-view) 74.1 (June 2026); "GPT-6 Astra" 92.7% (Oct 2026, appears only on aggregator sites). — [Vectoring AI](https://vectoringai.com/posts/benchmark/ScreenSpot-Pro.html), [Baidu wiki](https://baike.baidu.com/en/item/ScreenSpot-Pro/4972148), [SOTA2](https://www.sota2.com/research/sota/gui-grounding-on-screenspot-pro-test), [llm-stats](https://llm-stats.com/benchmarks/screenspot-pro), [benchmarklist](https://benchmarklist.com/benchmarks/screenspot_pro/)
- NVIDIA **LocateAnything-3B** (≈May 2026): claims ~10× Qwen3-VL grounding throughput via "Parallel Box Decoding" (all boxes in one forward pass); weights/code open on HF/GitHub; batch-1 latency not reported; SS-Pro mean F1 60.3 listed by Papers-with-Code (rank 19). — [AI Weekly](https://aiweekly.co/alerts/nvidia-locateanything-ships-open-at-10x-rival-speed), [Papers with Code](https://paperswithcode.co/benchmark/screenspot-pro?eval=5370), [HF discussion (llama.cpp build)](https://huggingface.co/nvidia/LocateAnything-3B/discussions/12)
- InnerZoom (2026 paper, "One Forward Beats Two") targets accurate+efficient grounding without a second zoom pass — relevant to SkyFall's crop-based approach; numbers not extracted. — [HF papers 2606.30084](https://huggingface.co/papers/2606.30084.md)

**Closed models (reference)**
- Gemini 3 Pro SS-Pro 72.7; Claude Sonnet 4.5 SS-Pro 36.2 (both as cited by Cua, attributed to Google's announcement). — [Cua](https://cua.ai/example-usecases/gemini-complex-ui-navigation)
- Gemini 3.5 Flash (June 2026) ships built-in computer use; OSWorld-Verified 78.4% vs Gemini 3 Flash 65.1% (secondhand). No SS-Pro number for Gemini 3/3.5 Flash found. — [Google blog](https://blog.google/innovation-and-ai/models-and-research/gemini-models/introducing-computer-use-gemini-3-5-flash/), [The Decoder](https://the-decoder.com/google-bakes-computer-control-directly-into-gemini-3-5-flash-letting-the-model-see-and-operate-your-screen/), [Cua eval of 3.5 Flash](https://cua.ai/blog/evaluating-gemini-3.5-flash-on-computer-use)
- A Google developer-forum thread reports "Visual grounding capabilities of Gemini 3 Flash degraded" (single community report, unverified). — [Google AI forum](https://discuss.ai.google.dev/t/visual-grounding-capabilities-of-gemini-3-flash-degraded/114529)

### Inferences
- UI-Venus-1.5-2B is the most obvious like-for-like upgrade candidate to MAI-UI-2B (same size class, notably better on OSWorld-G and UI-Vision, which are desktop-heavy — SkyFall's domain). Needs license + GGUF availability check (see gaps).
- MAI-UI's own zoom-in mode adds ~5 points SS-Pro at 2B — SkyFall's crop-based lookups already approximate this.
- Gemini 3 Pro-class (72.7) is still above every open ≤8B model single-pass; an 8B open model with zoom-in (MAI-UI-8B 70.9) is roughly at parity, so "same or better than Gemini" in grounding is achievable with open 8B+zoom or open 30B-A3B class models — but those need a GPU or a hosted endpoint.
- Generalist free VLMs (Qwen3-VL-2B SS-Pro 40.6, UI-Vision 13.1) are far weaker than GUI-specialised models at equal size; a free hosted *generalist* endpoint must be much bigger to compete.

### Gaps
- No verified SS-Pro/OSWorld-G for: UI-TARS-2, GUI-Actor, SE-GUI, Jedi, InfiGUI-G1 (SS-Pro), Phi-Ground (SS-Pro), Holo3, GPT computer-use models, Claude 4.x/5.x, Gemini 3/3.5 Flash (SS-Pro). Not reached in budget.
- KV-Ground / Indeed-UI / "GPT-6 Astra" scores could not be confirmed against a primary paper or the official ScreenSpot-Pro leaderboard.
- Licenses for MAI-UI-2B/8B and UI-Venus-1.5 weights not confirmed (MAI-UI blog's License link was a placeholder).

---

## 2. Where each can be called for $0 (cloud), with rate limits and latency

### Takeaway
There is **no free hosted endpoint for a GUI-specialised grounding model** (MAI-UI, UI-Venus, Holo, UI-TARS, GTA1) that I could confirm. Free recurring options are generalist VLMs with grounding: **Zhipu GLM-4.6V-Flash** (free, returns boxes), **Cloudflare Workers AI Moondream 3.1 `point`/`detect`** (daily free neuron allowance), **Moondream Cloud** ($5/month credits), **NVIDIA build.nvidia.com** (free trial endpoints, ~40 RPM, trial ToS), and **OpenRouter `:free` VLMs** (20 RPM, 50 or 1,000 req/day). Alibaba's Qwen3-VL-Flash quota is a one-time 90-day credit.

### Cited Findings

**Recurring $0**
- **OpenRouter `:free` models**: 20 requests/min; 50 requests/day if <10 credits ever purchased, 1,000/day if ≥10 credits purchased (one-time $10 unlocks it). — [OpenRouter limits](https://openrouter.ai/docs/api/reference/limits)
  - No free Qwen3-VL listing found (Qwen3-VL-30B-A3B paid $0.13/$0.52 per M; 32B $0.104/$0.416). Free vision-input models found: `qwen/qwen3.8-27b:free` (text+image+video in) and `inclusionai/ling-3.0-flash-vl:free` (released 2026-09-10). Grounding quality of these is not benchmarked in sources found. Qwen2.5-VL-3B free endpoint gone since 2025-10-23. — [qwen3.8-27b:free](https://openrouter.ai/qwen/qwen3.8-27b%3Afree), [ling-3.0-flash-vl:free](https://openrouter.ai/models/inclusionai/ling-3.0-flash-vl:free), [qwen3-vl-30b-a3b](https://openrouter.ai/models/qwen/qwen3-vl-30b-a3b-instruct), [qwen2.5-vl-3b:free](https://openrouter.ai/qwen/qwen2.5-vl-3b-instruct:free)
- **Zhipu (BigModel / Z.ai) GLM-4.6V-Flash** — model ID `glm-4.6v-flash`, "the free version of GLM-4.6V", 128K context, 9B, OpenAI-compatible; docs show object-location prompts returning `[[xmin,ymin,xmax,ymax]]`. Free-tier rate/concurrency limits not stated on the page. — [BigModel docs](https://docs.bigmodel.cn/cn/guide/models/free/glm-4.6v-flash), [VentureBeat](https://venturebeat.com/ai/z-ai-debuts-open-source-glm-4-6v-a-native-tool-calling-vision-model-for)
  - GLM-V README: GLM-4.5V/4.6V/4.1V "equip precise grounding"; boxes wrapped in `<|begin_of_box|>…<|end_of_box|>`, top-left/bottom-right, coordinates normalized to the image. — [GLM-V README](https://raw.githubusercontent.com/zai-org/GLM-V/main/README.md)
- **Cloudflare Workers AI — `@cf/moondream/moondream3.1-9B-A2B`**: 9B MoE / 2B active; tasks `query`, `caption`, **`point`** (returns `points[]` for a `target` description) and **`detect`** (`objects[]` boxes, max_objects default 150); image via HTTPS URL or base64 data URI; zero data retention; $0.30/M in, $1.00/M out. — [Cloudflare model page](https://developers.cloudflare.com/ai/models/%40cf/moondream/moondream3.1-9B-A2B/)
  - Workers AI free allocation: 10,000 Neurons/day (per third-party listing referencing Cloudflare pricing). — [ayautomate listing](https://www.ayautomate.com/free-models/cloudflare-workers-ai-cf-moondream-moondream3-1-9b-a2b), [Cloudflare pricing](https://developers.cloudflare.com/workers-ai/platform/pricing/)
- **Moondream Cloud** (moondream.ai): Free plan = **$5/month usage credits**, 2 requests/sec (10 rps with ≥$10 paid balance); Moondream 3 Preview $0.30/M in, $2.50/M out. Older Dec-2024 "5,000 requests/day" free tier appears superseded. — [Moondream pricing](https://docs.moondream.ai/pricing), [rate limits](https://docs.moondream.ai/rate-limits), [2024 cloud blog](https://moondream.ai/blog/introducing-moondream-cloud)
- **NVIDIA build.nvidia.com / integrate.api.nvidia.com**: free trial endpoints incl. `qwen/qwen3.5-397b-a17b` (a Qwen 3.5 VLM). Users widely report a **40 RPM** cap with no official increase path; governed by "NVIDIA API Trial Terms of Service" (trial, not production). Some users report persistent 429s. No Qwen3-VL or LocateAnything hosted endpoint confirmed. — [build.nvidia.com Qwen3.5](https://build.nvidia.com/qwen/qwen3.5-397b-a17b), [NVIDIA forum 40→200 RPM](https://forums.developer.nvidia.com/t/request-for-nvidia-build-api-rate-limit-increase-40-rpm-200-rpm/373495), [forum: no increase](https://forums.developer.nvidia.com/t/api-rate-limit-increase-is-not-granted-by-requesting-it-here/368420), [forum 429s](https://forums.developer.nvidia.com/t/persistent-429-across-all-models-on-integrate-api-nvidia-com-free-tier-quota-or-account-provisioning/382942)
- **Hugging Face Inference Providers**: official docs list $0.10/month included credits for free users ($2 for PRO) — tiny; one third-party snapshot claims free monthly credits were **removed on 2026-10-15** (unverified; forum threads show users seeing $0.00). ZeroGPU Spaces: ~5 min GPU/day free vs ~40 min PRO (explainer, not official). — [HF pricing docs](https://huggingface.co/docs/inference-providers/pricing), [UsagePricing snapshot](https://www.usagepricing.com/blueprint/activity/hugging-face-2026-10-15-free-inference-credits-removed), [HF forum](https://discuss.huggingface.co/t/do-you-think-removing-the-0-10-monthly-free-inference-credits-is-the-right-decision/190220), [eesel explainer](https://www.eesel.ai/en/blog/hugging-face-pricing)
- **Gemini API free tier** (current baseline): Google's docs only say limits are per-project, reset midnight PT, view in AI Studio. Third-party figures range 20–1,500 RPD for Flash; a forum post reports Flash free tier cut from 250 to 20 RPD (date unclear). — [Gemini rate limits](https://ai.google.dev/gemini-api/docs/rate-limits), [forum: 92% cut](https://discuss.ai.google.dev/t/do-they-really-think-we-wouldnt-notice-a-92-free-tier-quota/111262), [fast.io](https://fast.io/resources/gemini-daily-limit/)

**One-time credits / trials (not recurring)**
- **Alibaba Cloud Model Studio**: Qwen3-VL-Flash listed with **1M tokens free / 90 days** for new users; only Singapore region / International scope eligible (one index page says Beijing — conflicting); voided after expiry; only pay-as-you-go keys draw from it. — [Alibaba free quota](https://www.alibabacloud.com/help/en/model-studio/new-free-quota), [landing page](https://www.alibabacloud.com/en/campaign/ai-landing-page-token?_p_lc=1), [validity notice](https://help.aliyun.com/en/model-studio/new-free-quota-validity-adjustment)
- **ByteDance Seed 1.8** on Vercel AI Gateway: $0.25/M in, $2/M out, eligible for Vercel "Free AI Gateway Credit" (amount not stated). Volcengine/BytePlus free UI-TARS quota: **not found**. — [Vercel Seed 1.8](https://vercel.com/ai-gateway/models/seed-1.8)
- **H Company Models API**: OpenAI-compatible at `https://api.hcompany.ai/v1`, keys from platform.hcompany.ai; quickstart lists no free tier, pricing or limits (free product is the HoloTab Chrome extension, not the API). SourceForge mentions a Holo2 "free trial" without details. — [H quickstart](https://hub.hcompany.ai/quickstart), [SourceForge](https://sourceforge.net/software/product/Holo2/)

**Paid-but-cheap reference**: Moondream 3.1 on Cloudflare at $0.30/$1.00 per M tokens; Qwen3-VL-32B on OpenRouter $0.104/$0.416 per M. (Sources above.)

### Inferences
- Best $0 cloud chain for no-GPU users, by fit: (1) **Cloudflare Moondream `point`** — purpose-built single-call pointing, ZDR, daily free allowance; (2) **GLM-4.6V-Flash** — free, explicit box output, generalist 9B; (3) **NVIDIA build Qwen3.5-397B** — strongest model likely, but trial ToS + 40 RPM + 429 reports make it unsuitable as a shipped default; (4) **OpenRouter `:free` VLMs** — 50/day without credits is too low for end users unless each user brings their own key.
- None of these generalist endpoints has published ScreenSpot-Pro/OSWorld-G numbers, so accuracy vs Gemini must be measured on SkyFall's own screenshots before switching. Expect them to be weaker than GUI-specialised models on dense pro apps (Blender/Photoshop toolbars).
- Per-user API keys (BYOK) are the realistic path: every free tier above is per-account/per-project, so a shared SkyFall key would exhaust quickly.

### Gaps
- No measured latency for any free endpoint found (Cloudflare Moondream point, GLM-4.6V-Flash, NVIDIA build). Must be benchmarked.
- GLM-4.6V-Flash free-tier RPM/concurrency not published on the page fetched; whether the international Z.ai endpoint also offers it free not confirmed.
- Cloudflare: how many Neurons one Moondream `point` call costs (i.e. calls/day within 10k) not found; `points[]` coordinate normalization (0–1 vs pixels) not stated on the page.
- Groq, SambaNova: not researched within budget (to my knowledge they host generalist VLMs, not GUI grounders — unverified).
- Volcengine/BytePlus free UI-TARS/Doubao-Seed quota: not found.
- No HF Space or ZeroGPU host for MAI-UI/UI-Venus/Holo confirmed (and ZeroGPU ~5 min/day is unusable as a product backend anyway).

---

## 3. Output formats, prompt formats, resolution handling

### Takeaway
Formats differ per model and are a common source of bugs: Qwen3-VL family (and derivatives such as MAI-UI/UI-Venus that are Qwen-VL based) default to **relative 0–1000** coordinates; Qwen2.5-VL used **absolute pixels of the resized image**; GLM-4.6V returns normalized `[[xmin,ymin,xmax,ymax]]` inside box tokens; Gemini uses `box_2d` as `[ymin,xmin,ymax,xmax]` 0–1000 (SkyFall already handles); Moondream returns `points[]`.

### Cited Findings
- Qwen3-VL default changed from absolute coordinates (Qwen2.5-VL) to **relative 0–1000**; boxes `bbox_2d: [x_min,y_min,x_max,y_max]`, points `point_2d: [x,y]`, pixel = coord/1000 × image dim; one legacy notebook uses 999 as denominator for backward compatibility. — [DeepWiki Qwen3-VL grounding](https://deepwiki.com/QwenLM/Qwen3-VL/5.2-spatial-understanding-and-2d-grounding), [LM Studio runner](https://lmstudio.ai/ceveyne/analyse-image/files/src/fastvlm_server/qwen3_vl_runner.py), [Qwen3-VL issue #1616](https://github.com/QwenLM/Qwen3-VL/issues/1616)
- Axis order differs between families: Qwen3-VL / InternVL3.5 `[x1,y1,x2,y2]` on 0–1000 vs Gemma-4 `[y1,x1,y2,x2]`. — [arXiv 2612.03683](https://arxiv.org/pdf/2612.03683)
- GLM-4.6V: `<|begin_of_box|>[x1,y1,x2,y2]<|end_of_box|>`, normalized; BigModel docs prompt for `[[xmin,ymin,xmax,ymax]]`. — [GLM-V README](https://raw.githubusercontent.com/zai-org/GLM-V/main/README.md), [BigModel docs](https://docs.bigmodel.cn/cn/guide/models/free/glm-4.6v-flash)
- Moondream point/detect: `target` string in, `points[]` / `objects[]` out (schema in linked JSON, not read). — [Cloudflare model page](https://developers.cloudflare.com/ai/models/%40cf/moondream/moondream3.1-9B-A2B/)
- OmniParser v2: outputs detected interactable-element boxes + icon captions (no text query); an LLM then selects an element. — [OmniParser v2 card](https://huggingface.co/microsoft/omniparser-v2.0)

### Inferences
- Any new backend should go through a per-provider coordinate adapter with an explicit `(format, axis_order, denominator)` triple; test with a synthetic screenshot where the target is in a known quadrant to catch x/y swaps.
- 0–1000 relative output makes models robust to SkyFall's crop resizing (map back via crop rect), whereas absolute-pixel models (Qwen2.5-VL, UI-TARS-1.5 legacy) require knowing the model-side resize (smart_resize) exactly.

### Gaps
- MAI-UI, UI-Venus-1.5, Holo2/3 exact prompt templates and coordinate conventions not read from model cards within budget (Holo3 card gives only an `apply_chat_template` example).
- Max input resolution / image-token budget per free endpoint not documented in sources found.

---

## 4. CPU-only local options

### Takeaway
**No credible published per-image CPU latency exists for any GUI grounding VLM** (MAI-UI-2B, Qwen3-VL-2B, UI-TARS, Moondream) on a laptop CPU in the sources found; only GPU numbers are published. OmniParser v2 itself is ~0.6 s/frame on an A100 and 0.8 s on an RTX 4090 — so CPU will be several times slower. For no-GPU users, cloud (section 2) or non-ML (UIA/OCR) paths are the realistic primary; local CPU VLM is a slow fallback that must be benchmarked on target hardware.

### Cited Findings
- OmniParser v2: avg ~0.6 s/frame on A100, 0.8 s on single RTX 4090 (60% faster than v1). **License**: original `icon_detect` (YOLOv8 finetune) is **AGPL-3.0**; newer `icon_detect_v3` (YOLOv9-E) is **MIT**; `icon_caption` MIT → icon_detect_v3 + icon_caption is a fully MIT pipeline. — [OmniParser v2 card](https://huggingface.co/microsoft/omniparser-v2.0), [OmniParser GitHub README](https://raw.githubusercontent.com/microsoft/OmniParser/HEAD/README.md), [MSR article](https://www.microsoft.com/en-us/research/articles/omniparser-v2-turning-any-llm-into-a-computer-use-agent)
- Qwen3-VL-2B Q4_K_M GGUF is published by Arm as an optimized on-device (Android/llama.cpp) build — shows 2B Q4 VLMs are a supported llama.cpp target, but no timing given. — [Arm AI portal](https://developer.arm.com/ai/models/hugging-face/Arm/qwen3-vl-2b-instruct-q4-k-m-ggml-llama-cpp-vivo-x300/qwen3-vl-2b-instruct-q4_k_m-gguf?targetName=vivo+X300)
- llama.cpp/GGUF is the de-facto standard for CPU VLM inference (energy-scaling study; no grounding timings extracted). — [arXiv 2512.16531](https://arxiv.org/html/2512.16531)
- CPU-only llama.cpp benchmarking exists for a Ryzen 9 7940HS (16 threads, DDR5-5600) but no 2B-VLM per-image numbers in the snippet. — [dev.to CPU-only](https://dev.to/ikkun1222/cpu-only-llm-inference-16-threads-46gb-1j7a)
- LocateAnything-3B has a community thread on building llama.cpp for it (Apple M1–M3 testers), no timings captured. — [HF discussion](https://huggingface.co/nvidia/LocateAnything-3B/discussions/12)
- Moondream 3.1 is MoE 9B total / **2B active** — compute per token like a 2B model but needs ~9B weights in RAM. — [Cloudflare model page](https://developers.cloudflare.com/ai/models/%40cf/moondream/moondream3.1-9B-A2B/)
- ZonUI-3B: competitive GUI grounding with a 3B VLM trained on a single consumer GPU (small-model alternative). — [arXiv 2506.23491](https://arxiv.org/html/2506.23491v3)

### Inferences (not sourced numbers — estimates to be verified)
- For a 2B Qwen-VL-style model on CPU, the cost is dominated by vision-encoder + prefill of the image tokens; a cropped region (e.g. ~512–768 px) keeps image tokens in the low hundreds. Expect **single-digit seconds** per lookup on a modern 8-core laptop CPU at Q4 — usable as a fallback, not for interactive hover. Must be measured on target machines with `llama-bench`/`llama-mtmd-cli`.
- Moondream 3.1 (2B active) is attractive on CPU compute-wise but its ~9B total weights (~5–6 GB at Q4) strain 8 GB machines; Moondream 2 (smaller, older) remains the lighter CPU pointer but with weaker UI accuracy (no benchmark found).
- OmniParser-style detection (YOLO) + OCR is cheaper on CPU than a VLM per query because detection runs once per screen and text matching is instant; the expensive caption model can be skipped when Windows UI Automation (UIA) already supplies names. On Windows, UIA (and Windows' built-in OCR) is the zero-cost, zero-ML first tier for standard Win32/WinUI/Electron apps; vision grounding is mainly needed for canvas-heavy apps (Blender viewport/toolbars, Photoshop panels, games) where UIA trees are sparse.

### Gaps
- No measured CPU latencies for MAI-UI-2B, UI-Venus-1.5-2B, Qwen3-VL-2B, UI-TARS-2B, Holo2-4B, Florence-2, Moondream 2/3 on x86 laptop CPUs (llama.cpp, ONNX, OpenVINO). OpenVINO VLM benchmarks not reached in budget.
- Whether GGUF builds exist for UI-Venus-1.5-2B and Holo2-4B (needed to reuse SkyFall's llama-server path) not verified.

---

## 5. Licenses / commercial use

### Takeaway
Clearly commercial-friendly: **Holo2-4B / Holo2-8B (Apache-2.0)**, **Holo3-35B-A3B (Apache-2.0)**, **OmniParser v2 with icon_detect_v3 + icon_caption (MIT)**. Non-commercial: **Holo2-30B-A3B and Holo2-235B** (research/CC-BY-NC, contact H Company). MAI-UI, UI-Venus-1.5, GLM-4.6V-Flash weights, Moondream 3.x license terms not confirmed here.

### Cited Findings
- Holo2-4B and 8B Apache-2.0; Holo2-30B-A3B non-commercial (contact for commercial). — [H Company blog](https://lp.hcompany.ai/blog/holo2), [StartupHub](https://www.startuphub.ai/news/holo2-foundational-models-next-gen-ai-agents-for-digital-interaction)
- Holo2-235B-A22B listed as CC-BY-NC-4.0 (third-party listing). — [llmreference](https://www.llmreference.com/model/holo-2-235b-a22b)
- Holo3-35B-A3B: Apache-2.0. — [HF card](https://huggingface.co/HCompany/Holo3-35B-A3B)
- OmniParser v2: AGPL (icon_detect, YOLOv8) vs MIT (icon_detect_v3, icon_caption). — [OmniParser v2 card](https://huggingface.co/microsoft/omniparser-v2.0)
- Moondream 3.1 governed by Moondream model license 1.0 (terms not summarized on Cloudflare page). — [Cloudflare model page](https://developers.cloudflare.com/ai/models/%40cf/moondream/moondream3.1-9B-A2B/)
- NVIDIA build.nvidia.com endpoints: NVIDIA API Trial Terms of Service (trial use). — [build.nvidia.com](https://build.nvidia.com/qwen/qwen3.5-397b-a17b)
- Alibaba free quota restricted to real-time inference via pay-as-you-go keys. — [Alibaba free quota](https://www.alibabacloud.com/help/en/model-studio/new-free-quota)

### Inferences
- If SkyFall is distributed commercially, Holo2-4B (Apache-2.0, SS-Pro 57.2) is the safest-licensed small specialised grounder, roughly equal to MAI-UI-2B on SS-Pro; UI-Venus-1.5-2B is stronger but its license must be checked first.
- Free cloud tiers are generally licensed to the account holder, so shipping SkyFall with a bundled key would likely violate ToS — BYOK per user.

### Gaps
- MAI-UI-2B/8B license (needed since SkyFall already ships it) — check HF model card `license:` field.
- UI-Venus-1.5, LocateAnything-3B, GLM-4.6V-Flash (weights), Moondream license 1.0 commercial terms, Qwen3-VL (believed Apache-2.0 but not verified here), UI-TARS-1.5 (believed Apache-2.0, not verified here).
