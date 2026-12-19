# Free web search / web research APIs for SkyFall (status as of 18 Dec 2026)

Scope: a $0 route for SkyFall (Windows 11 desktop assistant) to get web facts, how-tos and reference images now that Gemini Google Search grounding returns 429 on a free AI Studio key. "Free" means $0 recurring; one-time credits are marked as such. Research was done 18 Dec 2026. Most pricing figures were checked on the vendor's own page; where only a third-party blog was available this is stated.

## 1. Why the free Gemini key gets 429 on Search grounding, and the real free allowance

### Takeaway
Google's own pricing page now lists Grounding with Google Search as **"Not available" on the free tier for every Gemini 3.x / 4.x model**. The only free-tier grounding is **Gemini 2.5 Flash-Lite: 500 requests/day, shared with Flash RPD**, plus the Live models. A free key calling `google_search` on a 3.x/4.x model gets 429/RESOURCE_EXHAUSTED by design. This is not a bug and will not clear by waiting.

### Cited Findings
- Free tier: Gemini 2.5 Flash-Lite (Standard/Priority) grounding is "Free of charge, up to 500 RPD (limit shared with Flash RPD)". Batch/Flex: "Not available". — [Gemini API pricing (aistudio.google.com/docs/pricing)](https://aistudio.google.com/docs/pricing)
- Free tier: grounding is "Not available" for Gemini 4 Carbon/Neon/Hydrogen, 3.8 Flash, 3.6 Flash, 3.5 Flash-Lite, 3.1 Flash-Lite, 3.1 Pro Preview, 3 Flash Preview and the image models. Some say "Can be tested in Google AI Studio" (the UI, not the API). Live models are listed as Supported. — [Gemini API pricing](https://aistudio.google.com/docs/pricing)
- Paid tier (billing enabled): "5,000 free search requests per month (shared across all Gemini 3 and newer models), then $14 per 1,000 requests", with a "daily cap of 1,500 requests per day". 2.5 Flash-Lite paid: 1,500 RPD free, then $35 per 1,000 grounded prompts. — [Gemini API pricing](https://aistudio.google.com/docs/pricing)
- Developer forum threads report 429 RESOURCE_EXHAUSTED caused specifically by the search grounding tool. Staff and other users point to the key not belonging to a billed project. — [Google AI Dev Forum: 429 caused by google search grounding](https://discuss.ai.google.dev/t/rate-limit-429-resource-exhausted-error-caused-by-google-search-grounding/173899); [Forum: Tier 3 429 after monthly free tier exhausted](https://discuss.ai.google.dev/t/429-resource-exhausted-on-gemini-3-standard-api-search-grounding-after-monthly-free-tier-exhausted-pay-as-you-go-billing-not-activating-tier-3/167290)
- Users complain that the grounding pricing structure is confusing. — [Forum: confusing grounding pricing](https://discuss.ai.google.dev/t/google-search-grounding/191945)
- The pricing page carries no "last updated" date. It mentions changes effective 1 Jan 2027 and 12 Jan 2027, so it is current as of Dec 2026. — [Gemini API pricing](https://aistudio.google.com/docs/pricing)

### Inferences
- Cheapest possible fix with zero new vendors: route only the search step through `gemini-2.5-flash-lite` with the `google_search` tool (500 RPD free). Keep the main model for reasoning and pass it the grounded text. This needs a live test on the user's key. The quota is shared with "Flash RPD", so heavy Flash use eats into it, and 2.5 Flash-Lite may be deprecated in 2027.
- Enabling billing gives 5,000 free grounded requests per month on 3.x+ models. It is still $0 at the user's volume, but it needs a card on a Cloud billing account. That is real setup pain and fails the "any user, no setup" goal.

### Gaps
- Whether 2.5 Flash-Lite grounding actually returns 200 on this user's free key was not tested (no code changes were allowed).
- No published deprecation date for Gemini 2.5 Flash-Lite was found.

## 2. Keyed search APIs: free tiers, what they return, terms

### Takeaway
As of Dec 2026, the best **recurring, no-card** free tiers are **Exa ($10/month ≈ 2,500 Lite searches)**, **Tavily (1,000 credits/month)** and **Firecrawl (1,000 credits/month ≈ 500 searches)**. **Brave** became $5/month in credits and needs a card. **Serper** is a one-time 2,500. **SerpApi** is 250/month. **Google CSE JSON** is closed to new customers and shuts down 1 Jan 2027. **Bing Search API** has been dead since 11 Aug 2025.

### Cited Findings

**Exa** (neural/semantic search plus contents)
- Starter plan: $10 in credits, "enough for up to 2,500 Lite searches". The free balance resets to $10 on the 1st of each month. A one-time $10 bonus is added after dashboard onboarding. No payment method needed. — [Exa pricing](https://exa.ai/pricing)
- Prices: Search lite $4/1k; auto/fast $7/1k; deep-lite/deep $12/1k; deep-reasoning $15/1k. Contents $1/1k pages per content type (text, highlights, summary). Answer $5/1k. Results beyond 10 cost $1/1k. — [Exa pricing](https://exa.ai/pricing)
- Returns ranked results with page text or highlights, up to 10 results. Exa's own blog (vendor-biased) verified this on 23 Nov 2026. — [Exa blog: best free web search APIs (Nov 2026)](https://exa.ai/blog/best-free-web-search-apis)
- The pricing page does not mention image results or a default QPS (Growth plan = 50 QPS). — [Exa pricing](https://exa.ai/pricing)
- A conflicting third-party claim of "20,000 free searches/month" appeared in search snippets. The official page says $10/month, so use the official figure. — [Parallel: Free search APIs 2026](https://parallel.ai/articles/best-free-web-search-api) (secondary)

**Tavily** (LLM-oriented search plus extract)
- Researcher (free) plan: 1,000 API credits/month, "No credit card required". Pay-as-you-go is $0.008/credit. The pricing page does not list per-call credit costs or free-plan rate limits. — [Tavily pricing](https://www.tavily.com/pricing)
- 1,000 credits = 1,000 basic or 500 advanced searches. Returns ranked results with extracted content. — [Exa blog (Nov 2026)](https://exa.ai/blog/best-free-web-search-apis)
- Credits reset on the 1st of the month. — [wetheflywheel free search APIs guide](https://wetheflywheel.com/en/guides/free-search-apis-for-ai-agents/) (secondary)

**Brave Search API** (independent index; web, images, news, videos, LLM Context)
- **Changed:** on 12 Feb 2026 the old free plan (2,000–5,000 queries/month at 1 QPS) was replaced by Search/Answers plans, each including $5/month in auto-applied credits. Most blogs call this "free tier killed". AgentDeals argues it was a cut, not a removal. — [implicator.ai](https://www.implicator.ai/brave-drops-free-search-api-tier-puts-all-developers-on-metered-billing/); [AgentDeals PR #2220](https://github.com/robhunter/agentdeals/pull/2220); [AgentDeals vendor page](https://agentdeals.dev/vendor/brave-search-api)
- Official page: Search plan $5/1,000 requests, $5 free credits/month, 50 QPS. The endpoints cover web results, news, images, videos, Places/POI and "LLM Context". The Answers plan costs $4/1k plus $5/M tokens, at 2 QPS. Storing results or using them for training requires a custom plan. The FAQ says a card is requested "to prevent abuse". — [Brave Search API](https://brave.com/search/api/)
- **Conflict:** the page header says "Up to $20 in free calls every month", but the plan cards say $5/month. A secondary source cites a Nov 11 Brave post about "$10/month in combined free credits". — [Brave Search API](https://brave.com/search/api/); [Brave search Mini AI Tools](https://miniaitools.com/news/brave-search-api-free-credit-2026/) (secondary)
- One secondary source says the free credit requires attributing Brave Search on the project's site or about page. The official page states no attribution requirement. — [Mini AI Tools](https://miniaitools.com/news/brave-search-api-free-credit-2026/); [Brave Search API](https://brave.com/search/api/)
- Card required for the free credit. — [Exa blog (Nov 2026)](https://exa.ai/blog/best-free-web-search-apis)

**Firecrawl** (search plus scrape)
- 1,000 credits/month, no card. Search costs 2 credits per 10 results, so about 500 searches. 2 concurrent requests. — [Exa blog (Nov 2026)](https://exa.ai/blog/best-free-web-search-apis); [agentdeals best free web search API](https://agentdeals.dev/best/free-web-search-api) (secondary)

**Serper** (Google SERP as JSON)
- 2,500 queries one-time, does not renew, no card. Returns titles, links and snippets. — [Exa blog (Nov 2026)](https://exa.ai/blog/best-free-web-search-apis)

**SerpApi**
- Free plan: 250 searches/month at 50 searches/hour. — [agentdeals / Parallel comparisons](https://parallel.ai/articles/best-free-web-search-api) (secondary)

**Linkup**
- $20 credit when signing up with a professional (work) email, topped back up to $20 monthly (about 4,000 standard searches). Another source lists it as one-time, so the terms are unclear. — [agentdeals best free web search API](https://agentdeals.dev/best/free-web-search-api) (secondary)

**Parallel**
- $5/month in credits plus up to $80 at signup. Card required. Returns ranked URLs with excerpts. — [Exa blog (Nov 2026)](https://exa.ai/blog/best-free-web-search-apis)

**You.com API**
- Offers conflict: "$10 at signup + $90 on verification" vs "100 queries/day via its MCP server" vs "up to $100 signup credit". Unverified. — [dupple comparison](https://dupple.com/learn/best-search-apis-for-ai-agents) (secondary)

**Jina** (s.jina.ai search, r.jina.ai reader)
- New keys get a one-time 10M-token grant (about 1,000 searches), at about 100 RPM. — [Tavily/Exa/Jina comparison results](https://wetheflywheel.com/en/guides/free-search-apis-for-ai-agents/) (secondary)
- Jina's pricing table lists s.jina.ai as **blocked without a key**, and 100 RPM with a free key. — [Jina pricing](https://jina.ai/zh-CN/api-dashboard/pricing/)
- r.jina.ai (Reader) works **without a key at 20 RPM** and at 500 RPM with a key. Rate limits apply per key, or per IP when no key is sent. — [IPRoyal Jina guide](https://iproyal.com/blog/jina-ai/); [Jina rate limit](https://jina.ai/en-US/api-dashboard/rate-limit/)

**Google Programmable Search / Custom Search JSON API**
- "Not available to new customers"; discontinued **1 Jan 2027**. Vertex AI Search is the suggested replacement, but it covers only up to 50 domains and cannot search the full web. — [Google Custom Search JSON API overview](https://developers.google.com/custom-search/v1/overview?hl=en); [Google dev forum](https://discuss.google.dev/t/custom-search-json-api-returns-403-permission-denied-on-new-org-new-account-restriction/347093); [SerpApi blog](https://serpapi.com/blog/google-custom-search-json-api-alternatives/)

**Bing Search API**
- Retired **11 Aug 2025** and "decommissioned completely". The replacement is Grounding with Bing Search in Azure AI Agents, which does not expose raw results. — [Microsoft lifecycle announcement](https://learn.microsoft.com/en-us/lifecycle/announcements/bing-search-api-retirement); [The Register](https://www.theregister.com/2025/05/15/bing_search_apis_retired/)

**Mojeek / Marginalia**: nothing reliable was found (see Gaps).

### Inferences
- For "any user, no setup", every keyed API still needs each user to sign up and paste a key. SkyFall can't ship a shared key under a free tier: it would be one quota for all users, and probably against the ToS. So keyed APIs work best as an **optional BYO-key upgrade**, with a keyless default (section 3).
- The best BYO-key pick is **Tavily**: no card, monthly reset, search plus extract in one call, and an `include_images` option per its docs (credit cost not on the pricing page). **Exa** is a strong second (largest no-card monthly allowance, good for "inspiration"/semantic queries). Brave gives the best images and independent index, but the card requirement means friction.

### Gaps
- Tavily per-call credit costs (basic=1, advanced=2 is the commonly cited figure) and free-plan RPM were not on the pricing page.
- Brave's real monthly free credit ($5 vs $10 vs "up to $20") is unresolved, and so is the attribution condition.
- No latency figures from primary sources for any API. The Exa blog explicitly gives none.
- India availability: no source said any of these geo-block India. None was confirmed either.
- Mojeek and Marginalia API free terms: no 2026 sources found. Marginalia historically had a public "public" key, but that is unverified for 2026.
- Commercial-use and caching terms: Brave forbids storage without a custom plan. Tavily, Exa and Serper ToS were not reviewed.

## 3. Keyless / no-signup routes: DuckDuckGo (ddgs), SearXNG, Jina Reader, Wikipedia

### Takeaway
The only truly zero-setup options are the **unofficial DuckDuckGo scraper library `ddgs`** (text plus images, best-effort, rate-limited, against DDG's spirit if not letter), **Jina Reader** (keyless page→markdown at 20 RPM, but not search), and **Wikipedia/Wikimedia** APIs. **Public SearXNG instances almost all disable JSON** (403). SearXNG is only reliable if self-hosted, which is not zero-setup on a user's PC.

### Cited Findings
- `duckduckgo_search` was renamed to **`ddgs`** (`pip install ddgs`). The latest version is 9.16.1, released 23 Oct 2026, maintained by deedy5. `images()` supports `bing` and `duckduckgo` backends, with `backend="auto"` by default. It raises a dedicated RatelimitException. — [PyPI ddgs](https://pypi.org/project/ddgs); [CERN mirror ddgs 9.16.1](https://simple-repository.app.cern.ch/project/ddgs)
- Older versions treated HTTP 202 from DDG as a rate limit. The CLI supports proxies (e.g. Tor) as a workaround. — [PyPI duckduckgo-search](https://pypi.org/project/duckduckgo-search)
- SearXNG enables only HTML output by default. Requesting `format=json` on an instance without it returns **403 Forbidden**, and "many public instances have these formats disabled". — [SearXNG search API docs](https://docs.searxng.org/_sources/dev/search_api.rst.txt); [publicapis.dev SearXNG](https://publicapis.dev/resource/searxng/l9u2q3i3)
- An MCP-server author notes JSON mode "will make it fail on virtually all public servers since they don't expose the JSON format". Their workaround is HTML parsing. — [mcp-searxng-public](https://github.com/pwilkin/mcp-searxng-public)
- searx.space refreshes the instance list every 24 h. — [publicapis.dev SearXNG](https://publicapis.dev/resource/searxng/l9u2q3i3)
- Jina Reader `https://r.jina.ai/<url>` works without a key at 20 RPM (per IP). — [IPRoyal Jina guide](https://iproyal.com/blog/jina-ai/); [Jina rate limit](https://jina.ai/en-US/api-dashboard/rate-limit/)

### Inferences
- A practical keyless chain for SkyFall: `ddgs.text()` / `ddgs.images()` for discovery, then `r.jina.ai` (or a local readability extractor) for page content, then the LLM summarizes. Expect intermittent rate-limit errors, so cache results, back off, and fall back to the current "open Google Images in browser" behaviour.
- ddgs scrapes DDG/Bing HTML endpoints, not a licensed API. It is fine for a personal tool, but there is a ToS/reliability risk for distribution, and breakage happens whenever the upstream HTML changes (the package releases often, 9.16.1 in Oct 2026).
- Self-hosted SearXNG (Docker) is the most robust free option for a power user. It is not viable as a default on machines without Docker.

### Gaps
- DuckDuckGo's own ToS stance on ddgs was not fetched, and no 2026 measured ddgs rate limits were found.
- Wikipedia REST / MediaWiki API limits and terms were not fetched this session. From general knowledge they are keyless and free, with a required descriptive User-Agent and CC BY-SA content. Verify before citing.
- Wikimedia Commons API was not researched this session.

## 4. Free reference-image APIs (design inspiration)

### Takeaway
For licensed reference images: **Pexels (200/h, 20k/month, free key)**, **Pixabay (100 per 60 s, free key, must cache 24 h)**, **Unsplash (50/h demo, 5,000/h approved)**, and **Openverse (CC-licensed aggregator, works anonymously)**. All return image URLs plus metadata that SkyFall can download and paste into Photoshop or use as a Blender reference. Web-wide "inspiration" images (Pinterest/Behance style) only come from search APIs with image endpoints (Brave images, ddgs images, Tavily include_images).

### Cited Findings
- Pexels: default 200 requests/hour and 20,000/month per key. Limit increases are "currently paused". — [Pexels help](https://help.pexels.com/hc/en-us/articles/900005852323); [Pexels: is the API free](https://help.pexels.com/hc/en-us/articles/47677890260761-Is-the-Pexels-API-free-to-use)
- Unsplash: demo 50 requests/hour, raised to 5,000/hour after production approval. One 2026 summary says 1,000/h, so sources conflict. — [Unsplash help](https://help.unsplash.com/en/articles/3887917-when-should-i-apply-for-a-higher-rate-limit)
- Pixabay: 100 requests per 60 s. Requests "must be cached for 24 hours". — [Pixabay API docs](https://pixabay.com/api/docs/)
- Openverse: anonymous requests are "sufficient for most users", and registered clients get higher limits. A third party reports 20 req/min, 200/day and the first 240 results per search anonymously (unverified). — [Make Openverse](https://make.wordpress.org/openverse/tag/api/); [Apify Openverse scraper listing](https://apify.com/logiover/openverse-scraper) (secondary)
- ddgs `images()` returns image results via DDG/Bing backends without a key. — [PyPI ddgs](https://pypi.org/project/ddgs)
- Brave Search plan includes image results ($5 credit/month, card). — [Brave Search API](https://brave.com/search/api/)

### Inferences
- Openverse (no key) plus ddgs images (no key) give zero-setup image search. Pexels/Pixabay/Unsplash are good optional keys with clean licenses for anything pasted into a user's work.
- For "I generated an image in ChatGPT, paste it in Photoshop", no search API is needed. The image is a local download or on the clipboard, so this is a separate desktop-automation problem.

### Gaps
- Openverse's official numeric limits were not confirmed on api.openverse.org.
- Unsplash/Pexels attribution and hotlinking rules were not re-read this session (both historically require attribution/hotlinking for Unsplash).

## 5. LLMs with built-in web search: is any free?

### Takeaway
**None of the LLM-with-search routes is reliably free in Dec 2026.** Groq Compound / compound-mini were **decommissioned 21 Sep 2026**. Perplexity Sonar has no free tier. Mistral web search is $30/1k calls. OpenRouter web search is $0.005–0.007/request. Gemini 2.5 Flash-Lite grounding (500 RPD) is the only free LLM-native search left.

### Cited Findings
- Groq changelog: Compound and Compound Mini went GA on 4 Sep 2025. The `browser_automation` tool was retired on 10 Aug 2026. "Both systems were decommissioned on September 21, 2026, and requests to these model IDs now return errors" (deprecation announced 24 Aug 2026). — [Groq changelog](https://console.groq.com/docs/changelog)
- Groq GPT-OSS 20B/120B had built-in "browser search" from 5 Aug 2025. Its current free-tier status was not confirmed. — [Groq changelog](https://console.groq.com/docs/changelog)
- OpenRouter: the web plugin is deprecated in favour of the `openrouter:web_search` server tool. Exa-backed search costs $0.005/request (server tool), and the plugin costs $0.007 (auto) to $0.015 (deep reasoning), plus $0.001 per extra result. `engine: "native"` uses the provider's own search. — [OpenRouter web search docs](https://openrouter.ai/docs/guides/features/server-tools/web-search); [OpenRouter blog: agentic web tools (May 2026)](https://openrouter.ai/blog/announcements/agentic-web-tools/)
- Mistral: the web search connector is $30 per 1,000 calls (`web_search` and `web_search_premium` tools in the Agents API). No free API search allowance was found. — [Mistral API pricing](https://mistral.ai/pricing/api/); [Mistral websearch docs](https://docs.mistral.ai/studio/agents/agent-tools/websearch)
- Perplexity: no free Sonar API tier. The Pro $5/month API credit ended Feb 2026. Sonar Chat Completions support ended 27 Sep 2026. — [perkstack: Perplexity API free credits](https://perkstack.co/blog/perplexity-api-free-credits); [mentionsapi: Perplexity API in 2026](https://mentionsapi.com/blog/perplexity-api) (secondary)
- Z.ai: GLM-4.7-Flash, GLM-4.5-Flash and GLM-4.6V-Flash are priced at $0. No web-search quota was found. — [Z.ai pricing breakdown (Dec 2026)](https://developer.puter.com/tutorials/zai-glm-api-pricing/) (secondary)

### Inferences
- Rather than look for a free "LLM+search" product, decouple the two: a free search source (ddgs/Tavily/Exa) plus whatever free LLM SkyFall already uses for synthesis. This also avoids vendor removals like Groq Compound.

### Gaps
- Cohere (web-search connector) and GitHub Models web search: no 2026 sources found this session.
- Z.ai's dedicated Web Search API pricing/free quota was not found.
- Groq GPT-OSS `browser_search` free-tier availability in Dec 2026 is unverified.

## 6. Recommended $0 design for SkyFall (synthesis)

### Takeaway
A tiered fallback: **(1) keyless ddgs text/images + Jina Reader / local extraction**, **(2) optional free BYO keys: Tavily → Exa → Brave/Pexels/Pixabay**, **(3) Gemini 2.5 Flash-Lite grounding (500 RPD free) if the user's key allows it**, **(4) the existing "open Google Images in browser" fallback**. Cache everything. Pixabay requires 24 h caching anyway.

### Cited Findings
- No-card monthly free tiers: Exa $10/month, Tavily 1,000 credits/month, Firecrawl 1,000 credits/month. — [Exa pricing](https://exa.ai/pricing); [Tavily pricing](https://www.tavily.com/pricing); [Exa blog (Nov 2026)](https://exa.ai/blog/best-free-web-search-apis)
- Keyless: ddgs (unofficial), Jina Reader 20 RPM, Openverse anonymous. — [PyPI ddgs](https://pypi.org/project/ddgs); [IPRoyal Jina guide](https://iproyal.com/blog/jina-ai/); [Make Openverse](https://make.wordpress.org/openverse/tag/api/)
- Gemini 2.5 Flash-Lite free grounding: 500 RPD. — [Gemini API pricing](https://aistudio.google.com/docs/pricing)

### Inferences
- Don't build on anything announced as dead or dying: Google CSE JSON (1 Jan 2027), Bing Search API (gone), Groq Compound (gone), Perplexity Sonar free credits (gone).
- Keep providers behind one `search(query, want_images)` interface, because free tiers changed at least 4 times in 2026 (Brave Feb, Groq Sep, Perplexity Feb/Sep, Google CSE Jan).

### Gaps
- No hands-on latency or quality benchmarks were run (code changes were not permitted).
