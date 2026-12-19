# Free ($0) cloud models for live app-automation code (bpy, ExtendScript, Resolve Python), December 2026

Scope: $0 recurring cloud endpoints that can race against or replace the Gemini AI Studio key in SkyFall's "first usable step wins" streaming race. Research date 2026-12-18. Most free-tier numbers below come from provider docs fetched today where possible; numbers taken from third-party trackers are labelled as such. Free tiers changed a lot in 2026 (Cerebras, Groq, Mistral and Gemini were all cut), so most guides written before mid-2026 are out of date.

## Q1. Which free endpoints offer strong coding models at very high speed, and what are their limits?

### Takeaway
By December 2026 no provider gives a generous, permanent free tier with a frontier coding model. The workable $0 options are **Groq** (gpt-oss-120b/20b and qwen3.8-27b, now about 10 RPM and 100 RPD per model), **Google AI Studio Gemma 4 31B/26B** (reported 30 RPM and 14,400 RPD, with image input; a separate quota from Gemini Flash), **OpenRouter `:free`** (20 RPM, 50 RPD, or 1,000 RPD after a one-time $10 credit purchase; lineup includes GLM 5.x, Nemotron 3 and Gemma 4), **GitHub Models** (about 150 RPD for low-tier models) and **NVIDIA build.nvidia.com** (about 40 RPM). **Cerebras** is fastest but is now a 30-day trial with $5 in credits and a card required. **Mistral's free mode no longer allows API calls.**

### Cited Findings

**Cerebras (fastest; no longer free)**
- Official docs: Cerebras "doesn't currently offer a no-cost tier that renews automatically." The Free Trial gives $5 in credits that expire 30 days after they are granted. — [Cerebras rate-limits docs](https://inference-docs.cerebras.ai/support/rate-limits)
- Trial limits: gpt-oss-120b 5 RPM, 30K uncached TPM, 90K total TPM, 1M TPH, 1M TPD. qwen-3.8-27b 300 RPM, 150K uncached TPM, 750K total TPM (a temporary increase from 450K). inkling-2-small 15 RPM, 30K/150K TPM, 1M TPD. The public catalog has only these three models; others are "Dedicated Inference" only. — [Cerebras rate-limits docs](https://inference-docs.cerebras.ai/support/rate-limits)
- Conflict: a September 2026 article gives qwen3.8-27b free-tier limits of 5 RPM, 30K uncached TPM and 90K total TPM, with 64k context on free and 128k on paid. — [Ground Truth, 2026-09-03](https://groundtruth.day/news/cerebras-serves-an-open-27b-model-at-1500-tokens-a-second.html). The official page (above) supersedes it.
- The old permanent free tier (1M tokens/day, no card) ended around July 21, 2026. New trial accounts need a verified payment method. — [freellmapi.co](https://freellmapi.co/free-cerebras-api); [pricepertoken](https://pricepertoken.com/endpoints/cerebras/free) (aggregators)
- **Stale:** Qwen3-Coder-480B, GLM-4.6/4.7 and Llama are no longer in Cerebras's public shared catalog. — [Cerebras rate-limits docs](https://inference-docs.cerebras.ai/support/rate-limits)

**Groq (free, no card, but cut sharply in 2026)**
- The official rate-limits page now shows openai/gpt-oss-120b, openai/gpt-oss-20b and qwen/qwen3.8-27b at **10 RPM, 100 RPD, 8K TPM, 200K TPD**. The page is ambiguous about whether the table is the Free or the Developer plan. — [Groq rate-limits docs](https://console.groq.com/docs/rate-limits)
- This matches reports of a 14 Dec 2026 email cutting the free tier to 10 RPM and 100 RPD per model. The earlier free limits were 30 RPM, 1,000 RPD, 8K TPM and 200K TPD. — [Grizzly Peak Software](https://www.grizzlypeaksoftware.com/articles/p/groq-free-tier-in-2027-whats-left-after-a-year-of-cuts-veoij16h)
- Retired from the free and Developer tiers: Llama 4 Maverick (Mar 9), **Kimi K2 0905 (Apr 15)**, Llama 4 Scout and **Qwen3-32B** (Jul 17), Llama 3.1 8B and 3.3 70B (Aug 16), qwen3.6-27b (Sep 14, replaced by qwen3.8-27b), groq/compound (Sep 21). The article reports speeds of roughly 500 tok/s for gpt-oss-120b and roughly 1,000 tok/s for gpt-oss-20b. No free vision model remains. — [Grizzly Peak Software](https://www.grizzlypeaksoftware.com/articles/p/groq-free-tier-in-2027-whats-left-after-a-year-of-cuts-veoij16h)
- **Stale:** guides listing Kimi K2, Llama 4 or Qwen3-32B as free on Groq are out of date.

**Google AI Studio (the current key)**
- Reported free-tier readings for Oct 2026, which Google does not publish: gemini-3.8-flash, 3.6-flash and 3-flash-preview at **5 RPM, 20 RPD**, 250K TPM. gemini-3.5-flash-lite and 3.1-flash-lite at **15 RPM, 500 RPD**. **Gemma 4 at 30 RPM, 14,400 RPD.** Pro models at 0. — [aifreeapi.com](https://www.aifreeapi.com/en/posts/google-gemini-api-free-tier)
- Pro models reportedly left the free tier in April 2026. gemini-2.5-flash reportedly routes to gemini-3.5-flash-lite from 1 Dec 2026. Quotas apply per Cloud project, not per key. — [search summary of scriptbyai / aifreeapi](https://www.aifreeapi.com/en/posts/gemini-api-rate-limits-per-tier)
- The official AI Studio rate-limits page now lists only Live, Transcribe and Decision models. It points to the per-project dashboard for everything else and says limits "are not guaranteed." — [AI Studio rate-limits](https://aistudio.google.com/docs/rate-limits)

**OpenRouter `:free`**
- Official limits: **20 RPM**. **50 RPD** if less than $10 of credits has ever been purchased, **1,000 RPD** if $10 or more has been purchased (a one-time purchase that is not consumed by free calls). BYOK requests are not subject to these caps. — [OpenRouter limits docs](https://openrouter.ai/docs/api/reference/limits)
- Current `:free` text and code models: **GLM 5.3 (Z.ai, 1M ctx)**, **Nemotron 3 Ultra (1M ctx)**, Nemotron 3.5 Super VL (image and video input), Nemotron 3.5 Lightning, Nemotron 3 Nano Omni, **Gemma 4 31B** and **Gemma 4 26B A4B** (image input), Recursive Flint 1.1, ScaleDown Toolcall, LFM3-1.7B. — [OpenRouter models, max_price=0](https://openrouter.ai/models?max_price=0)
- **Stale:** Qwen3-Coder is no longer free on OpenRouter. Poolside Laguna S 2.1 was free only until Oct 31, 2026. Cohere North Mini Code was listed as free in October but is absent from today's list. — [BULDRR](https://buldrr.com/best-free-openrouter-models-for-coding-2026); [OpenRouter models](https://openrouter.ai/models?max_price=0)

**Other providers**
- **GitHub Models:** on Copilot Free, low-tier models get 15 RPM and 150 RPD, and high-tier models get 10 RPM and 50 RPD. One docs snippet lists gpt-5-mini at only 12 RPD on Copilot Free, which is unresolved. — [GitHub docs, prototyping](https://docs.github.com/en/github-models/use-github-models/prototyping-with-ai-models) (via search snippet)
- **NVIDIA build.nvidia.com:** forum users report about 40 RPM and 1,000 credits by default. Moderators say limits depend on model and traffic, and free accounts cannot get increases. The terms reportedly do not cover production use. — [NVIDIA forums](https://forums.developer.nvidia.com/t/request-for-nvidia-build-api-rate-limit-increase-40-200-rpm-personal-development/379068); [NVIDIA forums](https://forums.developer.nvidia.com/t/api-rate-limit-increase-is-not-granted-by-requesting-it-here/368420)
- **SambaNova:** trackers report a free catalog of DeepSeek-V3.1, V3.2 Preview, MiniMax-M2.7 and Gemma 4 31B preview at about **20 RPM, 20 RPD, 200K TPD**, with no card. Another tracker says 30 RPM. These are unverified. — [toolfreebie](https://toolfreebie.com/sambanova-cloud-free-api/); [yangmao.ai](https://yangmao.ai/en/providers/sambanova/free-tier/)
- **Z.ai:** GLM-4.7-Flash, GLM-4.5-Flash and GLM-4.6V-Flash (vision) are free on Z.ai's own API. Limits are visible only in the logged-in console; trackers report about 1 request/second, about 1,000/day and 1 concurrent request. GLM-5.3-Flash is paid on Z.ai. — [developersdigest](https://www.developersdigest.tech/models/free-api/zai); [free-llm.com](https://free-llm.com/api/z-ai)
- **Mistral: removed.** The official docs say Free mode includes "no API usage." Chat completions return HTTP 402 (code 2314) unless pay-as-you-go credits or Pro/Team are enabled. — [Mistral tier docs](https://docs.mistral.ai/deployment/ai-studio/tier). **Stale:** older "Experiment plan, 1 RPS, 1B tokens/month" figures and the free Codestral endpoint (30 RPM/2,000 RPD) are no longer valid. — [mintlify mirror](https://www.mintlify.com/cheahjs/free-llm-api-resources/providers/free/mistral-codestral)

### Inferences
- The free Gemini Flash quota (about 20 RPD) explains SkyFall's 429s. A race that fires several Flash calls per step plus review calls uses up a day's quota in a few tasks.
- The highest-volume free option is **Gemma 4 31B on the same AI Studio key** (about 14,400 RPD, image input). It runs on a separate quota from Flash, so it is an easy extra racer, though it is slower than Cerebras or Groq.
- A realistic $0 race pool would be Groq gpt-oss-120b, Groq qwen3.8-27b, AI Studio Gemma 4 31B, OpenRouter GLM 5.3:free or Nemotron 3 Ultra:free, and a Gemini Flash call kept for hard steps. Combined that is roughly 100+100+14,400+50/1,000+20 requests a day, and each pool has its own 429 handling.
- Cerebras is worth wiring in as an optional "bring your own trial or paid key" racer, because its time-to-first-token and throughput are the best, but it cannot be the $0 default.

### Gaps
- Groq's page doesn't label whether the 10 RPM/100 RPD table is Free or Developer. Confirm in the console.
- Google publishes no free-tier numbers; all Flash and Gemma figures are reported readings.
- No official SambaNova, Z.ai or NVIDIA free limits could be fetched.
- The rate limits of individual OpenRouter `:free` models also depend on the upstream provider's capacity (shared-pool 429s), which is not documented.

## Q2. Measured time-to-first-token and output speed

### Takeaway
Cerebras is clearly fastest: about 1,750 tok/s on gpt-oss-120b, with a first answer token in about 0.6–1.6 s depending on reasoning effort. Groq is about 475–500 tok/s, with 1.1–4.9 s to the first answer token. Both comfortably meet a 2–3 s first-step target at low reasoning effort. No independent speed data was found for the free Gemma 4, GLM 5.3 or Nemotron endpoints.

### Cited Findings
- Artificial Analysis gpt-oss-120b provider page: Cerebras 1,753 tok/s output, SambaNova 759 tok/s, Azure 506 tok/s. Cerebras time to first answer token is 1.33 s. — [Artificial Analysis](https://artificialanalysis.ai/models/gpt-oss-120b/providers/prompt-options/single/medium) (via search snippet)
- Artificial Analysis 72-hour medians, as reported by a third party: Cerebras 1,782.6 vs Groq 476.2 tok/s. First answer token 1.59 s vs 4.93 s on a 10K-token input. — [deai.org](https://www.deai.org/news/cerebras-vs-groq)
- At low reasoning effort, first-answer latency is Cerebras 0.60 s, Baseten 0.64 s, Groq 1.12 s and Google Vertex 16.27 s. — [search summary citing iadecider / digitalapplied](https://iadecider.com/articles/inference-latency-reference-2026)
- Qwen3.8-27B on Cerebras runs at about 1,500 output tok/s, roughly 10x typical GPU serving. No TTFT figure is given. — [Ground Truth](https://groundtruth.day/news/cerebras-serves-an-open-27b-model-at-1500-tokens-a-second.html)
- Groq reports about 500 tok/s for gpt-oss-120b and about 1,000 tok/s for gpt-oss-20b. — [Grizzly Peak Software](https://www.grizzlypeaksoftware.com/articles/p/groq-free-tier-in-2027-whats-left-after-a-year-of-cuts-veoij16h)

### Inferences
- gpt-oss models are reasoning models. Long input context (system prompt, API docs, scene state) dominates first-token time: Groq's 4.9 s on 10K input versus 1.1 s on low effort. Low reasoning effort and short, cached prompts are needed to reach a first step under 2–3 s.
- Groq caches tokens, and cached tokens don't count toward rate limits ([Grizzly Peak](https://www.grizzlypeaksoftware.com/articles/p/groq-free-tier-in-2027-whats-left-after-a-year-of-cuts-veoij16h)). Keeping the system prompt prefix stable therefore saves quota and latency.

### Gaps
- No Artificial Analysis TTFT or speed numbers were found for qwen3.8-27b on Groq, Gemma 4 on AI Studio, or OpenRouter free GLM 5.3 and Nemotron 3 Ultra. These should be measured in-app.

## Q3. Code quality evidence, especially Blender bpy and ExtendScript

### Takeaway
The only direct bpy benchmark found (bpy-drift-bench, run headless in Blender 3.6/4.2/4.5/5.0) puts **Gemini 3.x Flash at the top for knowing about API changes (77%) and near the top for scripts that run (92%)**. The free-tier open models score much lower: Qwen3-Coder-480B ran 70%, **gpt-oss-120b ran 61% and only 43% on Blender 5.0**. Replacing Gemini Flash with free open models will likely cost bpy correctness unless retrieval from the API docs and the screenshot review/fix loop make up for it. No ExtendScript benchmark exists.

### Cited Findings
- bpy-drift-bench (30 tasks × 4 Blender versions, 119 prompts per model). Share of scripts that run / share aware of API changes: gpt-5.5 95%/71%, claude-sonnet-5 94%/53%, **gemini-3.8-flash 92%/77%**, gemini-3.1-pro 92%/76%, gemini-3.7-flash 89%/73%, grok-4.20 82%/29%, claude-haiku-4-5 72%/31%, **qwen3-coder-480b 70%/29%**, deepseek-r1-0528 67%/39%, **gpt-oss-120b 61%/29%**. — [bpy-drift-bench](https://github.com/Rustam335/bpy-drift-bench)
- On Blender 5.0, every model scores worst. gpt-oss-120b runs 93% on 3.6 but 53/57/43% on 4.2/4.5/5.0. Recurring breakages: `Action.fcurves`, `Scene.node_tree`, `SequenceEditor.sequences`, the `FAST` boolean solver and `new_effect(length=)`. Differences of 1–4 points are noise. — [bpy-drift-bench](https://github.com/Rustam335/bpy-drift-bench)
- Other Blender code-generation benchmarks exist but don't cover today's free models: CodeGen-3D (error rate, CLIP score, LLM judge; o4-mini best among general models), BlenderGym (VLM-judged graphics editing), BlenderLLM/CADBench, 3DCodeEdit (Blender 5.1.0). — [CodeGen-3D](https://scholarworks.sjsu.edu/cgi/viewcontent.cgi?article=7835&context=faculty_rsca); [BlenderGym](https://arxiv.org/pdf/2504.01786); [BlenderLLM](https://arxiv.org/pdf/2412.14203); [3DCodeEdit](https://arxiv.org/pdf/2610.38231)
- Gemma 4 31B (vendor-reported): LiveCodeBench v6 80.0%, Codeforces ELO 2150, MMMU Pro 76.9%, image input, 256K context. — [Gemma 4 model card](https://ai.google.dev/gemma/docs/core/model_card_4.md); [HF](https://huggingface.co/google/gemma-4-31B)
- Nemotron 3 Ultra (550B-A55B, vendor-reported): SWE-bench Verified 71.9 (BF16), 65–70.4% across agent harnesses; Terminal-Bench 2.0 54% vs GLM 5.1 64% and Kimi K2.6 67%. — [NVIDIA model card](https://build.nvidia.com/nvidia/nemotron-3-ultra-550b-a55b/modelcard); [NVIDIA blog](https://developer.nvidia.com/blog/?p=117924)
- ExtendScript: no benchmark was found. Adobe community reports say LLMs do ExtendScript "fairly well" but struggle with UXP and sometimes invent a single API entry that breaks the script. One user prefers Claude for Photoshop scripting (anecdotal). — [Adobe community](https://community.adobe.com/questions-712/photoshop-scripting-with-ai-1177586); [Fred Miranda forum](https://www.fredmiranda.com/forum/topic/1949366)
- Scripts can run without errors while the rendered result is wrong, so verifying the output visually is essential. — [yage.ai survey](https://yage.ai/share/creative-ai-automation-survey-en-20260428.md)

### Inferences
- For bpy, use **Gemini Flash (scarce) for the first step and hard steps**, and let free fast models (gpt-oss/qwen3.8 on Groq, Gemma 4) race on simpler steps and fix-ups. Ground all of them with Blender 5.x API change notes in the prompt (the drift-bench failure list is a ready-made "watch out" list) or retrieved docs.
- GLM 5.x and Nemotron 3 Ultra have strong agentic coding scores but no bpy-specific data; test them in-app.
- For ExtendScript, prefer generating classic ExtendScript (ES3) rather than UXP, and validate on execution, because invented API members are the typical failure.

### Gaps
- No bpy benchmark covers qwen3.8-27b, Gemma 4, GLM 5.x or Nemotron 3.
- No ExtendScript or DaVinci Resolve scripting benchmark exists for any model.

## Q4. Which free endpoints accept image input (for screenshot review)?

### Takeaway
Free image input is available on **Gemma 4 31B/26B** (AI Studio and OpenRouter `:free`), **Nemotron 3.5 Super VL** and **Nemotron 3 Nano Omni** (OpenRouter `:free`), **GLM-4.6V-Flash** (Z.ai free), and Gemini Flash/Flash-Lite (AI Studio, tight quotas). **Groq's free tier has no vision model.** Cerebras's shared catalog has no vision model either.

### Cited Findings
- OpenRouter `:free` with image input: Nemotron 3.5 Super VL (text+image+video), Nemotron 3 Nano Omni, Gemma 4 26B A4B, Gemma 4 31B. — [OpenRouter models](https://openrouter.ai/models?max_price=0)
- Gemma 4 31B takes text and image input (about 550M-parameter vision encoder). — [HF Gemma 4](https://huggingface.co/google/gemma-4-31B)
- GLM-4.6V-Flash is free on Z.ai. — [developersdigest](https://www.developersdigest.tech/models/free-api/zai)
- No free vision models on Groq. — [Grizzly Peak Software](https://www.grizzlypeaksoftware.com/articles/p/groq-free-tier-in-2027-whats-left-after-a-year-of-cuts-veoij16h); [Groq rate-limits](https://console.groq.com/docs/rate-limits)
- Cerebras public catalog: inkling-2-small, gpt-oss-120b, qwen-3.8-27b; no vision model is indicated. — [Cerebras docs](https://inference-docs.cerebras.ai/support/rate-limits)

### Inferences
- Gemma 4 31B on the AI Studio key is the best free screenshot reviewer for volume (about 14,400 RPD reported). OpenRouter Nemotron 3.5 Super VL is the backup.

### Gaps
- No free comparison of VLMs judging 3D or Photoshop results was found.

## Q5. Terms: commercial use, training on prompts, India availability

### Takeaway
Free tiers generally allow your prompts to be used for training or human review: Google's unpaid Gemini API does, Mistral's former free tier required opting in, and many OpenRouter free endpoints log prompts. Several providers frame free tiers as for prototyping or evaluation only. No source found addresses India-specific restrictions.

### Cited Findings
- Gemini API unpaid services: content and responses are used to "provide, improve, and develop Google products," human reviewers may read them, and Google says not to submit sensitive information. In the EEA, UK and CH, apps offered to users there must use paid service. — [aifreeapi summarising Gemini API Additional Terms](https://www.aifreeapi.com/en/posts/google-gemini-api-free-tier)
- OpenRouter free endpoints: one guide reports 10 of 16 free endpoints may use prompts for training. — [BULDRR via search](https://buldrr.com/best-free-openrouter-models-for-coding-2026)
- Mistral's former free tier required opting into data training. Its help docs frame the free tier as for evaluation and prototyping. — [mintlify mirror](https://mintlify.com/cheahjs/free-llm-api-resources/providers/free/mistral-plateforme); [Mistral help](https://help.mistral.ai/en/articles/225174-what-are-the-limits-of-the-free-tier)
- NVIDIA build: production use is reportedly not covered by the free terms (forum opinion). — [NVIDIA forums](https://forums.developer.nvidia.com/t/is-nim-free/369368)
- Groq states that preview models "may be discontinued at short notice." — [Grizzly Peak Software](https://www.grizzlypeaksoftware.com/articles/p/groq-free-tier-in-2027-whats-left-after-a-year-of-cuts-veoij16h)
- Open weights: Nemotron 3 Ultra is licensed for commercial use (OpenMDW-1.1). Gemma 4 uses Google's Gemma terms. — [NVIDIA search summary](https://build.nvidia.com/nvidia/nemotron-3-ultra-550b-a55b/modelcard)

### Inferences
- SkyFall sends screenshots of the user's desktop. On free tiers these may be retained, read by humans and used for training. This should be disclosed to users, or users should be told to bring their own paid key for privacy.
- Because free tiers can be cut or removed at any time (as happened to Cerebras, Groq, Mistral and Gemini Pro in 2026), the model roster should be config-driven, with per-provider 429/402 fallbacks.

### Gaps
- India availability was not confirmed for any provider. Google's availability page, Groq, OpenRouter, Z.ai (a China-based company) and NVIDIA build were not checked for India-specific restrictions.
- Commercial-use clauses for the Groq, OpenRouter `:free` and GitHub Models free tiers were not verified from primary terms.
