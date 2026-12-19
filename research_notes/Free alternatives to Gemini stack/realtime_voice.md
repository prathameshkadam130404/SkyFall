# Free real-time voice (and screen-video) front ends to replace or back up Gemini Live — as of 2026-12-18

Scope: SkyFall today uses `gemini-4-live` over WebSocket (16 kHz PCM in, audio out, ~1 fps JPEG screen frames, 13 tools, session resumption, sliding-window compression, barge-in) on a free AI Studio key. "Free" below = $0 recurring; one-time credits are labelled **ONE-TIME**. Research done 2026-12-18 with ~20 search/fetch calls; where only third-party aggregators were found, that is flagged.

---

## 1. Gemini Live itself — free-tier limits, session limits, data terms

### Takeaway
Gemini Live is still free on AI Studio in Dec 2026, with **no published RPM/RPD cap for `gemini-4-live` and 65,000 TPM**, and a **shared cap of 5 concurrent Live sessions per project**. Without compression, audio-only sessions last 15 min and audio+video sessions 2 min, so the current sliding-window compression is required. On the free tier your audio, screen frames and responses may be used to improve Google products, and human reviewers may see them. Nothing else found gives equal quality, vision and tools at $0 recurring.

### Cited Findings
- Official free-tier Live table: `gemini-live-1` 5 RPM / 65,000 TPM / 20 RPD; `gemini-live-duplex-1` 5 RPM / 65,000 TPM / 5 RPD / **1 concurrent session**; `gemini-4-live` RPM "Not set" / **65,000 TPM** / RPD "Not set"; `gemini-4-live-translate` 20,000 TPM; `gemini-transcribe-live-1` 50,000 TPM — [Google AI Studio rate limits](https://aistudio.google.com/docs/rate-limits)
- The same page mentions "shared concurrent-session caps of 5 on the Free tier". Limits apply **per project, not per API key**. RPD resets at midnight Pacific. Google says "specified limits are not guaranteed", and paid tiers need billing — [Google AI Studio rate limits](https://aistudio.google.com/docs/rate-limits)
- Third-party sites agree on 65k TPM free and 250k TPM on Tier 1 for `gemini-4-live`. Treat them as secondary sources — [agentdeals](https://agentdeals.dev/vendor/google-gemini-api); [toolcolumn](https://www.toolcolumn.com/learn/gemini-4-live-api-pricing-and-limits); [relishapp](https://relishapp.com/articles/gemini-api-free-tier)
- Without compression: audio-only sessions on `gemini-live-1` / `gemini-4-live` = **15 min**; audio+video sessions = **2 min**; one WebSocket connection lasts ~60 min, with GoAway at ~57 min. `contextWindowCompression` (sliding window) "can extend them to an unlimited duration". `gemini-4-live` resumption handles stay valid **2 h** after the session ends. `gemini-live-1` state is kept up to 24 h while active but evicted after 1 h with no client — [AI Studio Live session management](https://aistudio.google.com/docs/live-api/session-management)
- Current Live model IDs: `gemini-live-1`, `gemini-4-live`, `gemini-live-duplex-1` (Live Interactions API), `gemini-4-live-translate` — [AI Studio Live session management](https://aistudio.google.com/docs/live-api/session-management)
- Paid list price for reference (secondary source): ~$0.005/min audio in and ~$0.018/min audio out, with function calling supported — [getstream.io speech APIs 2026](https://getstream.io/blog/speech-apis/). A different site headlines $0.023/min — [toolcolumn](https://www.toolcolumn.com/learn/gemini-4-live-api-pricing-and-limits)
- Data terms (current terms dated 23 Mar 2026): free AI Studio and unpaid API quota are "Unpaid Services". Google does **not** use prompts or responses to improve products **for paid services**. A project counts as paid only if its Cloud project has an active billing account. In the EEA, Switzerland and UK, apps for end users may use only Paid Services — [Gemini API Additional Terms](https://ai.google.dev/terms)
- On Unpaid Services, content is used "to provide, improve, and develop Google products", and an earlier version says human reviewers may read it. The "Contributor Tier" gives discounted tokens in exchange for data use, even on billing-enabled projects — [terms archive 2025-09-25](https://ai.google.dev/gemini-api/terms-archive/terms_09_25_25); [Gemini logs policy](https://ai.google.dev/gemini-api/docs/logs-policy); [Simon Willison on Gemini ToS](https://simonwillison.net/2024/Oct/17/gemini-terms-of-service/)
- A secondary source says an older native-audio preview runs on the Gemini API until 31 Mar (year not stated) and retired on Vertex on 13 Dec. This was not confirmed on Google's deprecations page — [relishapp](https://relishapp.com/articles/gemini-api-free-tier)

### Inferences
- The binding free-tier constraints for SkyFall are (a) **65k TPM per project**, which continuous 1 fps video plus audio can approach in heavy use, and (b) **5 concurrent sessions per project**. If every end user brings their own AI Studio key/project, the per-project limits are effectively per user. One shared key across many users would hit the 5-session cap quickly.
- Video at ~1 fps means the 2-minute audio+video limit applies, so compression has to be enabled. SkyFall already does this.
- For users in the EEA/UK/CH, a free-tier-only distribution is not permitted by the terms. This is a product/legal constraint and should be flagged to the user.
- "Not set" RPM/RPD for `gemini-4-live` is generous today but undocumented and "not guaranteed". A fallback path is prudent.

### Gaps
- No official numeric context-window size for `gemini-4-live` and no default compression trigger was found.
- The page does not say whether `gemini-4-live` shares the "5 concurrent" cap or has its own limit. The wording only ties it to `gemini-live-1`.
- No official free-tier minutes/day figure exists. Because RPD is "not set", the effective cap is TPM-based.

---

## 2. Other end-to-end speech-to-speech realtime APIs with free tiers or credits

### Takeaway
Among end-to-end realtime models, only **Alibaba Qwen-Omni Realtime** comes close to Gemini Live's feature set (audio + image/video frames + function calling + server VAD). Its free allowance is **ONE-TIME**: 1M tokens for 90 days in the Singapore region, which needs identity verification. The newest Qwen3.5-Omni-Realtime preview is listed as "temporarily free" for invocation, but tool calls are billed. OpenAI Realtime, xAI Grok Voice and Amazon Nova 2 Sonic have **no free tier**. Hume EVI's API **shut down on 13 Nov 2026**. Ultravox offers only ~30 free minutes. No other recurring-free S2S API with vision and tools was found.

### Cited Findings
**Alibaba Qwen-Omni Realtime (DashScope / Model Studio International)**
- The recommended model is now **Qwen3.8-Omni-Flash-Realtime**; Qwen3.5-Omni-Plus-Realtime is also listed. Inputs are text, images, streaming audio and **video (as image frames, ~1 image/s, JPG ≤256 KB base64, 480P/720P recommended)**; outputs are text and audio. It supports **custom function calling, remote MCP tools, web search**, and `server_vad`, `semantic_vad` (filters backchannels/noise) and manual turn modes. Sample code cancels the response on user speech, i.e. barge-in. ASR covers **113 languages/dialects**; speech generation covers **36** — [Alibaba Model Studio realtime](https://www.alibabacloud.com/help/en/model-studio/realtime)
- Qwen3.8-Omni-Flash-Realtime free quota: **1,000,000 tokens, Singapore region only, valid 90 days** from activation, model release or approval (ONE-TIME). Singapore prices per 1M tokens: audio in $0.93, audio out $1.87, text/image/video in $0.23, text out $0.70. Rate limits are **60 RPM, 2,000,000 TPM**. Max input is 196,608 tokens; audio history is capped at 100 turns / 600 s and video history at 50 turns / 240 s — [Qwen3.8-Omni-Flash-Realtime page](https://alibabacloud.com/help/en/model-studio/qwen3-8-omni-flash-realtime)
- Free quota requires **identity verification** and does not roll over to other models. API keys are region-specific. The intl WebSocket is `wss://dashscope-intl.aliyuncs.com/api-ws/v1/realtime` — [Alibaba free quota for new users](https://help.aliyun.com/en/model-studio/new-free-quota); [Alibaba realtime](https://www.alibabacloud.com/help/en/model-studio/realtime)
- Qwen3.5-Omni-Realtime (preview): "model invocation is temporarily free, but tool calling still incurs fees". Qwen-Omni-Turbo-Realtime is no longer updated — [Qwen3.5-Omni-Flash-Realtime page](https://www.alibabacloud.com/help/en/model-studio/qwen3-5-omni-flash-realtime) (via search summary); [wavespeed pricing blog](https://wavespeed.ai/blog/posts/qwen3-5-omni-api-pricing-2026)
- Conflict: Alibaba's general pricing page says some free quotas apply "only in China (Beijing)", while the model page says the Singapore-only quota is 1M tokens. The model-specific page is more specific — [Model Studio billing](https://help.aliyun.com/en/model-studio/billing-for-model-studio)

**OpenAI Realtime**
- Current models are `gpt-realtime-2.1` and a mini, priced at $32 / $64 per 1M audio tokens in/out (mini $10 / $20). Transports are WebRTC, WebSocket and SIP. **No free tier was found** — [poly.ai S2S 2026](https://poly.ai/blog/best-speech-to-speech-api); [getstream.io](https://getstream.io/blog/speech-apis/)

**xAI Grok Voice Agent API**
- `grok-voice-3.0` costs ~$0.08/min over an OpenAI-Realtime-compatible WebSocket. **No free tier was found** — [getstream.io](https://getstream.io/blog/speech-apis/)

**Amazon Nova 2 Sonic (Bedrock)**
- Model ID `amazon.nova-2-sonic-v1:0`; launched Dec 2025. Speech costs $3 / $12 per 1M tokens in/out and text $0.33 / $2.75. Its bidirectional streaming API is the same as the original Nova Sonic's — [AWS blog](https://aws.amazon.com/blogs/aws/introducing-amazon-nova-2-sonic-next-generation-speech-to-speech-model-for-conversational-ai); [DeepLearning.AI The Batch](https://www.deeplearning.ai/the-batch/nova-2-family-boosts-cost-effective-performance-adds-new-agentic-features)
- Free tier/credits are "Not stated" on the Nova pricing page — [Developers Digest Nova Sonic](https://www.developersdigest.tech/voice-agents/amazon-nova-sonic). A "Nova 2.5 Sonic" listing also exists — [cloudprice](https://cloudprice.net/models/amazon-nova-2-5-sonic)

**Hume EVI**
- Hume is **sunsetting its TTS and EVI APIs; access ended 13 Nov 2026**. The earlier free tier (5 EVI min + 10k TTS chars/month) ended with it — [Developers Digest Hume EVI](https://www.developersdigest.tech/voice-agents/hume-evi); [versusref](https://www.versusref.com/voice-ai/tools/hume-evi/)

**Ultravox (Fixie)**
- "First 30 minutes free, $0.05/min after" (ONE-TIME). Ultravox was reportedly **acquired by Inworld**. Sources disagree, and the official page was not fetched (the Developers Digest Ultravox URL returned 404 on fetch) — [aitools.flocci.in](https://aitools.flocci.in/tool/ultravox); [voiceagentsguide](https://voiceagentsguide.com/compare/hume-evi-vs-ultravox/)

**Deepgram Voice Agent API (managed cascade)**
- $0.075/min, or $0.050 with your own LLM/TTS, drawing on the **$200 ONE-TIME** signup credit — [getstream.io](https://getstream.io/blog/speech-apis/)

**Kyutai Moshi (open weights)**
- Free weights, self-hosted, **English-only**, needs ~24 GB of GPU memory for the PyTorch build — [getstream.io](https://getstream.io/blog/speech-apis/)

### Inferences
- **Best realtime-S2S backup: Qwen-Omni Realtime (Singapore).** It is architecturally closest to SkyFall's current Gemini Live session (event-based WebSocket, ~1 fps JPEG frames, tools, server/semantic VAD). The 1M free tokens are one-time. At list prices, paid use costs cents per hour, but that is not $0. Before relying on it, verify Hindi/Indian-English quality: 113 ASR languages very likely include Hindi, but the list was not checked.
- The OpenAI-Realtime-compatible protocols (OpenAI, xAI Grok, Qwen's "realtime" API shape) share an event schema. One adapter could target several of them, but none is free.
- Nova 2 Sonic, OpenAI and xAI cost money, and AWS free-tier credits for new accounts are generic and one-time.

### Gaps
- **StepFun Step-Audio, Mistral Voxtral realtime and Kyutai Unmute hosted demo:** no free hosted API with a quota or terms was found. Voxtral appeared only as an open-weight model in comparison tables.
- Not found: whether OpenAI Realtime or xAI Grok Voice accept image/video frames in the realtime session, and what their current free-trial credit policies are.
- Azure OpenAI realtime: not researched (call budget). It is generally pay-as-you-go plus generic Azure signup credits.
- Not verified: training-on-data terms for Qwen intl free quota and Ultravox free minutes.

---

## 3. Cascaded pipelines with free components (Pipecat / LiveKit + free STT/TTS)

### Takeaway
A cascade (VAD → streaming STT → tool-calling LLM → streaming TTS) on Pipecat or LiveKit Agents (both open source) can be fully $0 recurring by combining **Groq Whisper** (free, rate-limited), **Cloudflare Workers AI** (10k neurons/day ≈ 214–243 Whisper minutes/day or ~536 MeloTTS minutes/day), and **edge-tts** (free but unofficial). It loses native screen-video and natural prosody. A vision LLM is needed for screenshots, and real-world latency is ~1.5–3 s versus sub-second for S2S. Premium TTS (ElevenLabs, Cartesia) free tiers are tiny and non-commercial. Deepgram and AssemblyAI give one-time credits only.

### Cited Findings
**Free STT**
- **Groq Whisper**, as shown on the official page today: `whisper-large-v3` and `whisper-large-v3-turbo` at 10 RPM / 100 RPD / **1.8K audio-seconds/hour / 7.2K audio-seconds/day**, labelled "Developer plan base limits". The free column could not be extracted — [Groq rate limits](https://console.groq.com/docs/rate-limits)
- **Conflict:** several third-party guides list the free plan as 20 RPM / 2,000 RPD / 7,200 audio-s/hour / 28,800 audio-s/day, with 25 MB files on free and 100 MB on dev — [dev.to comparison](https://dev.to/build996/free-whisper-api-groq-deepgram-assemblyai-compared-562m); [Spokenly](https://spokenly.app/blog/free-speech-to-text-apis); [Groq STT docs](https://console.groq.com/docs/speech-to-text). Groq bills a **minimum of 10 s per request**. Paid rates are $0.04/h (turbo) and $0.111/h (v3) — [developersdigest](https://www.developersdigest.tech/rate-limits/groq)
- Groq Whisper is a **batch/file API, not streaming**, so it needs VAD-segmented utterances. With 100 RPD (official figure shown), that is only ~100 utterances/day; with 2,000 RPD (third-party figure), it is enough for a personal assistant.
- **Cloudflare Workers AI**: **10,000 free neurons/day**, reset 00:00 UTC. `@cf/openai/whisper` = 41.14 neurons/min (**≈243 free min/day**); `whisper-large-v3-turbo` = 46.63 neurons/min (**≈214 min/day**); `@cf/deepgram/nova-3` = 472.73/min (≈21 min/day), or 836.36/min (≈11 min/day) over WebSocket streaming; `@cf/deepgram/flux` WebSocket = 700/min (≈14 min/day); `@cf/pipecat-ai/smart-turn-v2` (turn detection) = 0.51 neurons/min. Paid use costs $0.011 per 1,000 neurons — [Cloudflare Workers AI pricing](https://developers.cloudflare.com/workers-ai/platform/pricing/)
- **Deepgram**: $200 credit, **ONE-TIME**, no expiry per one source; another says $50–$200 — [dev.to comparison](https://dev.to/build996/free-whisper-api-groq-deepgram-assemblyai-compared-562m); [tryagi free tier comparison](https://tryagi.github.io/docs/generative-media)
- **AssemblyAI**: $50 credits (~185 h), **ONE-TIME**. The free tier does include streaming STT, but not the LLM Gateway — [dev.to comparison](https://dev.to/build996/free-whisper-api-groq-deepgram-assemblyai-compared-562m); [AssemblyAI FAQ](https://assemblyai.com/docs/faq/can-i-sign-up-for-free)

**Free TTS**
- **Groq TTS**: `canopylabs/orpheus-v1-english` at 10 RPM / 100 RPD / 1.2K TPM / 3.6K TPD (base limits). PlayAI TTS models are no longer listed — [Groq rate limits](https://console.groq.com/docs/rate-limits)
- **Cloudflare**: `@cf/myshell-ai/melotts` = 18.63 neurons/min (**≈536 free min/day**). `@cf/deepgram/aura-1` ≈ 7,333 free chars/day and `aura-2-en` ≈ 3,666 free chars/day — [Cloudflare Workers AI pricing](https://developers.cloudflare.com/workers-ai/platform/pricing/)
- **Cartesia**: ~20K credits (characters)/month free, concurrency 2, **commercial license starts at Pro** — [dev.to free TTS](https://dev.to/build996/which-free-text-to-speech-api-should-you-use-in-2026-20dj) (secondary)
- **ElevenLabs**: 10,000 credits/month free, no card; commercial rights need an upgrade — [dev.to free TTS](https://dev.to/build996/which-free-text-to-speech-api-should-you-use-in-2026-20dj) (secondary)
- **Deepgram Aura**: one-time credit only; Aura-2 is $30/1M chars — same source
- **Google Cloud TTS**: permanent monthly free tier of 4M standard, 1M WaveNet, 1M Neural2 and 1M Chirp 3 HD characters. It needs a GCP billing account — same source (secondary; verify on cloud.google.com)
- **edge-tts** (unofficial Microsoft Edge Read-Aloud): `edge-tts` 7.4.2 was released on PyPI on 30 Nov 2026, so it is still maintained. Custom SSML has been removed. A third-party add-on reported Microsoft blocked *its* method on 17 Dec 2025, while the rany2 Python package kept working. Community reports say datacenter IPs are unreliable. A June 2026 Microsoft Q&A gave **no clear commercial-use permission** — [edge-tts PyPI](https://pypi.org/project/edge-tts/); [rany2/edge-tts](https://github.com/rany2/edge-tts); [Firefox add-on note](https://addons.mozilla.org/firefox/addon/edge-tts/); [Microsoft Q&A](https://learn.microsoft.com/answers/a/12839267); [HF forum relay](https://huggingface.co/datasets/John6666/forum2/blob/main/edge_tts_hf_colab_1.md)

**Latency of cascades vs S2S**
- In an external measurement (Spanish phone negotiation, arXiv 2611.19118), median latency to the content response was **Pipecat 2,616 ms, LiveKit 3,090 ms, GPT-Live (S2S) 2,445 ms**; the S2S advantage over Pipecat was not statistically significant. **A tool call adds ~0.9–1.1 s** in every architecture. Default settings interrupted on nearly every backchannel — [arXiv 2611.19118](https://arxiv.org/pdf/2611.19118)
- Stream (a vendor benchmark) reports LiveKit Agents' p50 time-to-first-audio at ~1.9–2.1 s, with Stream 281–481 ms faster — [getstream benchmarks](https://getstream.io/agents/docs/benchmarks/)
- Typical ranges from a secondary guide: cascaded TTFA ~600–1,200 ms, S2S ~300–500 ms. A Pipecat co-creator targets ~800 ms median voice-to-voice and considers 1,500 ms acceptable for a proof of concept — [futureagi](https://futureagi.com/blog/cascaded-voice-ai-vs-speech-to-speech-2026/); [justcall](https://justcall.io/blog/speech-to-speech-vs-cascaded-voice-agents.html)

### Inferences
- Most robust $0-recurring cascade for CPU-only laptops:
  - **Silero VAD + smart-turn locally**
  - **STT:** Groq `whisper-large-v3-turbo`, failing over to Cloudflare `whisper-large-v3-turbo`, which gives ~214 min/day
  - **LLM:** free tool-calling model, covered by the LLM researcher
  - **TTS:** edge-tts, failing over to Cloudflare MeloTTS (~536 min/day) or local Kokoro/Piper
  - **Vision:** send a screenshot on demand to a vision LLM instead of streaming frames
- Expect ~1.5–3 s turn latency including tools, versus Gemini Live's single-hop S2S. Barge-in and turn-taking must be built in Pipecat or LiveKit; both provide interruption handling, but it needs tuning for backchannels.
- Premium-voice free tiers (ElevenLabs 10k, Cartesia 20k chars/month) last about 10–20 minutes of speech per month, and are non-commercial, so they are unsuitable as a default.

### Gaps
- The exact Groq **free** column could not be extracted (JS-rendered). Official page shows 10 RPM / 100 RPD / 1.8K ASH / 7.2K ASD as "Developer plan base"; third parties say 20 / 2,000 / 7,200 / 28,800. Verify in console.groq.com/settings/limits.
- Not researched: Speechmatics and Gladia free tiers (call budget).
- Cloudflare Workers AI MeloTTS/Whisper quality for Indian-English and Hindi was not evaluated.
- No benchmark specific to Pipecat with Groq, Cloudflare and edge-tts was found.

---

## 4. Local CPU-only options (no GPU)

### Takeaway
On a CPU-only laptop, the realistic local building blocks are:
- **STT:** Moonshine v2 streaming, NVIDIA Nemotron Speech Streaming int4, or Parakeet/faster-whisper with chunking
- **TTS:** Piper (~390 ms to first sentence) or Kokoro (~0.9–1.3 s to first sentence)
- **Turn detection:** Silero VAD

These make a decent offline fallback, but end-to-end S2S models (Moshi/Unmute, Qwen-Omni) need ~24 GB of GPU memory, so they are **not viable on CPU**.

### Cited Findings
- **Moonshine v2** (Feb 2026) is a streaming ASR built for latency-critical edge use, measured by time-to-first-token — [arXiv 2602.12241](https://arxiv.org/abs/2602.12241). One aggregator reports a 245M streaming model at ~107 ms per chunk on CPU on a MacBook Pro (unverified) — [mixpeek](https://mixpeek.com/model/usefulsensors/moonshine-streaming-medium.md)
- Microsoft Research (Apr 2026) benchmarked 50+ on-device streaming ASR configurations and named **NVIDIA Nemotron Speech Streaming** the strongest for real-time English. Its int4 variant runs "comfortably faster than real-time on CPU" with 0.56 s algorithmic latency — [arXiv 2604.14493](https://arxiv.org/abs/2604.14493v2)
- sherpa-onnx ships `nemo-parakeet-tdt-0.6b-v2-int8` and Moonshine tiny as **offline (non-streaming)** models; its streaming models are mainly Zipformer and Paraformer. Parakeet on a CPU laptop works per anecdotes — [sherpa_onnx docs](https://pub.dev/documentation/sherpa_onnx/latest/); [HN thread](https://news.ycombinator.com/item?id=47143755) (via mirror)
- TTS on CPU: Kokoro's first sentence takes **900–1,300 ms** and Piper's **~390 ms**. Kokoro uses ~80 MB of memory while generating versus 600 MB for Kyutai Pocket TTS — [micdrop local-model performance](https://micdrop.dev/docs/ai-integration/local-models/performance)
- **Kyutai Pocket TTS** (100M parameters, Jan 2026) runs entirely on CPU — [Medium](https://medium.com/@cooksusan482/kyutai-pocket-tts-100m-parameter-that-runs-on-your-cpu-6cae1fd812bf) (secondary)
- **Kyutai Unmute** is GPU-oriented: STT alone takes ~2.5 GB of GPU memory; the public deployment serves 32 concurrent TTS on one L40S at ~350 ms — [Unmute docs (mintlify)](https://www.mintlify.com/kyutai-labs/unmute); [Kyutai TTS](https://kyutai.org/next/tts). **Moshi** needs ~24 GB of GPU memory (PyTorch) and is English-only — [getstream.io](https://getstream.io/blog/speech-apis/)

### Inferences
- A local CPU fallback (Silero VAD → Moonshine/Nemotron streaming STT → [cloud or local LLM] → Piper/Kokoro) can reach roughly 1–2 s plus LLM time on a modern laptop. The LLM is the bottleneck on CPU, so in practice the LLM should still be a free cloud API.
- Local STT and TTS remove per-day quota risk and keep audio private, which addresses the free-tier training concern from section 1.
- Indian-accented English and Hindi words: English-only streaming models (Moonshine and Nemotron English) are likely to fail on Hindi words. Whisper-family models (faster-whisper small/medium on CPU, or Groq/Cloudflare Whisper in the cloud) are multilingual and a safer bet for code-mixed speech. This is an inference and was not measured.

### Gaps
- No measured faster-whisper or whisper.cpp CPU latency figures from 2026 were retrieved. From prior knowledge (not re-verified): faster-whisper `small` int8 runs faster than real time on a modern 4–8 core CPU.
- Licences were not re-verified this session. From prior knowledge: Kokoro-82M is Apache-2.0; Silero VAD is MIT; original Piper is MIT but development moved to OHF-Voice/piper1-gpl (GPL-3.0). Verify before shipping.
- Qwen2.5-Omni and Qwen3-Omni local hardware needs were not found. They are multi-billion-parameter models and assumed GPU-only (inference).

---

## Cross-cutting summary table (all figures from the sections above)

| Option | Type | $0 recurring? | Free amount | Vision/video | Tools | Notes |
|---|---|---|---|---|---|---|
| Gemini Live `gemini-4-live` (AI Studio) | S2S cloud | **Yes** | 65k TPM, RPM/RPD not set, 5 concurrent/project | Yes (frames) | Yes | Free-tier data used for product improvement; 2-min A/V limit without compression; EEA/UK/CH need paid |
| Qwen3.8-Omni-Flash-Realtime (Singapore) | S2S cloud | No (ONE-TIME) | 1M tokens / 90 days; 60 RPM | Yes (~1 fps JPEG) | Yes + MCP | Closest functional twin; needs ID verification |
| Qwen3.5-Omni-Realtime preview | S2S cloud | Temporarily free (preview) | Invocation free, tools billed | Yes | Yes (billed) | Preview; can end anytime |
| OpenAI Realtime 2.1 | S2S cloud | No | — | ? | Yes | $32/$64 per 1M audio tokens |
| xAI Grok Voice 3.0 | S2S cloud | No | — | ? | ? | ~$0.08/min, OpenAI-compatible |
| Amazon Nova 2 Sonic | S2S cloud | No | — | No (speech) | Yes | $3/$12 per 1M speech tokens |
| Ultravox | S2S cloud | No | ~30 min ONE-TIME | ? | Yes | Reported acquired by Inworld |
| Hume EVI | S2S cloud | **Discontinued** | — | — | — | API shut down 13 Nov 2026 |
| Groq Whisper v3/turbo | STT cloud | Yes | Disputed: 100 RPD/7.2K s/day (official page, "Developer base") vs 2,000 RPD/28.8K s/day (3rd-party) | — | — | Batch, not streaming; 10 s minimum billing |
| Cloudflare Workers AI | STT/TTS cloud | Yes | 10k neurons/day ≈ 214–243 Whisper min or ≈536 MeloTTS min | — | — | Resets 00:00 UTC |
| edge-tts | TTS cloud (unofficial) | Yes | Unmetered | — | — | No commercial permission; datacenter IPs flaky |
| ElevenLabs / Cartesia | TTS cloud | Yes (tiny) | 10k / ~20k chars per month | — | — | Non-commercial on free |
| Deepgram / AssemblyAI | STT (+TTS/agent) | No (ONE-TIME) | $200 / $50 | — | Deepgram Agent: yes | Streaming STT included |
| Moonshine v2 / Nemotron int4 / Piper / Kokoro / Silero | Local CPU | Yes | Unlimited | — | — | English-focused STT; Piper ~390 ms, Kokoro ~0.9–1.3 s first audio |
| Moshi / Unmute | Local GPU | Yes | — | No | Unmute: via LLM | ~24 GB GPU memory; English-only; not viable on CPU |
