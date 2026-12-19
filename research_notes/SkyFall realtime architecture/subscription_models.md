# Using consumer AI subscriptions (ChatGPT, Google AI Pro, Claude Pro) to power SkyFall

Research date: 2026-12-19. Sources fetched on that date unless marked. Model names below (e.g. "GPT-6.3 Astra") are copied verbatim from the fetched pages.

## Q1. Which of the three subscriptions can legitimately power a personal desktop agent, and how?

### Takeaway
**ChatGPT is the only one with an official, sanctioned path for third-party or self-built apps.** OpenAI's "Sign in with ChatGPT" (SIWC) program lets apps use a user's plan quota, and it lists open-source integrations such as OpenClaw and OpenCode. Codex app-server also gives a local stdio JSON-RPC route, which is the one OpenSky uses.

For Claude Pro and Google AI Pro, the only ToS-safe way is to run the vendor's own unmodified harness: Claude Code / `claude -p`, or the Antigravity CLI via ACP, subagent or headless mode. Both vendors explicitly forbid third-party apps from using subscription OAuth. For anything you build yourself, both point you to API keys.

### Cited Findings

**OpenAI / ChatGPT**
- OpenAI help center: Sign in with ChatGPT lets you sign in to participating apps and "let those apps use your plan for AI requests, without creating or sharing an API key." In commercial apps, plan usage is available on Go, Plus, Pro and Business. — [OpenAI Help: Using your ChatGPT plan in other apps](https://help.openai.com/en/articles/20001542-using-your-chatgpt-plan-in-other-apps-and-sites)
- Plan-based app requests "count toward the usage allowance your plan includes for Codex and eligible tasks in ChatGPT." Users can set a per-app weekly cap, and "an app limit is a cap, not a separate allowance." Signing in and using the plan are separate permissions. — [learn.chatgpt.com: Sign in with ChatGPT](https://learn.chatgpt.com/docs/sign-in-with-chatgpt.md)
- Participating apps listed:
  - Plan usage: Amp Code, Conductor, Devin, Kilo Code, Notion, Vercel, Warp and others.
  - Open-source integrations: **OpenClaw, OpenCode, Pi, T3**.
  - Source: [learn.chatgpt.com: Sign in with ChatGPT](https://learn.chatgpt.com/docs/sign-in-with-chatgpt.md)
- The developer page (developers.openai.com/siwc) has a "Request a client ID" step and an "Open-source app" integration type ("Let eligible users use their ChatGPT plan for AI requests in your app"). It also has a sidebar page titled "Preview limitations". It does not say whether approval is open to everyone, and it doesn't mention desktop apps (iOS and Android only). — [OpenAI SIWC developer docs](https://developers.openai.com/siwc)
- A secondary blog says SIWC was announced at DevDay on 2026-09-29 with 16 launch partners. I did not verify this against an OpenAI primary source. — [flaviocopes.com](https://flaviocopes.com/sign-in-with-chatgpt/)
- **Codex app-server** is "the interface Codex uses to power rich clients (for example, the Codex VS Code extension)". It runs JSON-RPC 2.0 over stdio (default), WebSocket (experimental) or Unix sockets. — [Codex app-server docs](https://learn.chatgpt.com/docs/app-server)
- App-server login modes: `apiKey`, `chatgpt`, `chatgptDeviceCode`, plus an experimental `chatgptAuthTokens` mode "intended for host apps that already own the user's ChatGPT auth lifecycle". `account/rateLimits/read` returns ChatGPT rate limits. — [Codex app-server docs](https://learn.chatgpt.com/docs/app-server)
- **Key restriction, verbatim from the app-server docs:** "App-server authentication has never been permitted for commercial or hosted services." The docs also say clients should set `clientInfo.name` to identify themselves for the OpenAI Compliance Logs Platform. — [Codex app-server docs](https://learn.chatgpt.com/docs/app-server)
- App-server `turn/start` accepts `image` and `localImage` (file path) inputs, so it supports vision via screenshots. `dynamicTools` on `thread/start` and the `item/tool/call` flow, where the client runs the tool, are marked experimental. — [Codex app-server docs](https://learn.chatgpt.com/docs/app-server)

**How OpenSky does it (source read on GitHub)**
- `app/codex.js` locates a `codex` binary on PATH, in `~/.local/bin`, `~/.codex/packages/standalone/current/bin` or Homebrew. It spawns it as `app-server --stdio -c model_provider="openai"` with `web_search="disabled"`, `features.shell_tool=false` and `features.apps=false`. — [opensky app/codex.js](https://github.com/saadkamal/opensky/blob/main/app/codex.js)
- Its JSON-RPC sequence:
  1. `initialize` / `initialized`
  2. `account/read` (it requires `account.type === "chatgpt"`)
  3. `model/list` (it checks `model.audio` for voice input and `model.tiers` for the speed tier)
  4. `thread/start` with `sandbox: "read-only"` and `approvalPolicy: "never"`
  5. `turn/start` with `effort: "low"`, plus `turn/interrupt`
  6. It consumes `item/tool/call`, `item/agentMessage/delta` and `turn/completed`.
  - Source: [opensky app/codex.js](https://github.com/saadkamal/opensky/blob/main/app/codex.js)
- OpenSky never reads `~/.codex/auth.json`, never calls `chatgpt.com/backend-api` directly and holds no OAuth client ID. Authentication is entirely delegated to the official Codex CLI. Its error text: "Sign in with ChatGPT in Settings first. Opensky adds the Codex CLI for you." — [opensky app/codex.js](https://github.com/saadkamal/opensky/blob/main/app/codex.js)
- `app/login.js` only handles launch-at-OS-login (autostart) and has nothing to do with auth. `app/connections.js` validates API keys for OpenAI, Gemini (`x-goog-api-key`), OpenRouter, Vercel, DeepSeek and custom OpenAI-compatible servers, including a two-color vision self-test. It has no Claude subscription or Gemini OAuth login. — [opensky app/login.js](https://github.com/saadkamal/opensky/blob/main/app/login.js), [opensky app/connections.js](https://github.com/saadkamal/opensky/blob/main/app/connections.js)

**Anthropic / Claude**
- Claude Code docs, verbatim: "OAuth authentication is intended exclusively for purchasers of Claude Free, Pro, Max, Ultra, Team, and Enterprise subscription plans and is designed to support ordinary use of Claude Code and other native Anthropic applications." — [Claude Code: Legal and compliance](https://code.claude.com/docs/en/legal-and-compliance)
- Same page, verbatim: "Developers building products or services that interact with Claude's capabilities, including those using the Agent SDK, should use API key authentication… Anthropic does not permit third-party developers to offer Claude.ai login into their own applications, or to route requests through Free, Pro, Max, or Ultra plan credentials on behalf of their users… developers may not collect, store, or intermediate Claude.ai credentials or session tokens." — [Claude Code: Legal and compliance](https://code.claude.com/docs/en/legal-and-compliance)
- The same page also says this "does not … prevent an end user from signing in to the unmodified Claude Code binary with their own Claude subscription". It adds: "Advertised usage limits for Pro, Max, and Ultra plans assume ordinary, individual usage of Claude Code and the Agent SDK." — [Claude Code: Legal and compliance](https://code.claude.com/docs/en/legal-and-compliance)
- "Anthropic reserves the right to take measures to enforce these restrictions and may do so without prior notice." — [Claude Code: Legal and compliance](https://code.claude.com/docs/en/legal-and-compliance)

**Google / Gemini**
- Gemini CLI "was replaced by Antigravity CLI on June 18th, 2026" (page last updated 2026-06-18). — [Gemini CLI quotas and pricing](https://geminicli.com/docs/resources/quota-and-pricing)
- InfoWorld's summary of Antigravity Terms Section 6, reported revised around 2026-12-02:
  - Allowed: running the **unmodified harness through a third-party interface built on the agent client protocol (ACP)**, calling it as a **subagent** from another harness, running the **CLI headless**, and extending it with MCP servers, skills, hooks and plugins.
  - Banned: using "entitlements or credentials (such as OAuth tokens) provided by the Antigravity service" in third-party software, modifying or bypassing the runtime, **using the harness as a raw model proxy for an outside agent loop**, and sharing or reselling entitlements.
  - Source: [InfoWorld](https://www.infoworld.com/article/4255695)
- A forum reply dated 2026-10-19 to the question "can a third-party desktop app run the official Antigravity CLI with the user's own AI Pro subscription" says: "no, this is not permitted under consumer plans… Headless CLI mode (`agy -p`) is only for a user's own direct scripting and CI workflows". For third-party apps it recommends an AI Studio API key (`GEMINI_API_KEY`) or Gemini Enterprise. The forum page does not show the replier's role, so I can't confirm they are Google staff. — [Google AI Dev forum](https://discuss.ai.google.dev/t/can-a-third-party-desktop-app-run-the-official-antigravity-cli-with-the-user-s-own-google-ai-pro-ultra-subscription/190447)

### Inferences
- **ChatGPT plan:** SkyFall is personal and non-commercial, and it isn't hosted. The OpenSky pattern fits OpenAI's published rules for this case: spawn the official `codex app-server --stdio` locally, let the CLI own login (`codex login` / account/login/start `chatgpt`), and send screenshots via `localImage` and SkyFall's actions as `dynamicTools`. App-server's "never permitted for commercial or hosted services" line applies if SkyFall is ever distributed commercially. Registering a SIWC client ID would be the formal route for that.
- **Claude Pro:** Using SkyFall as a thin front end that shells out to `claude -p` as the "brain" is a grey area. The user is signing in to the unmodified binary, which is allowed, and "Agent SDK" usage is mentioned as ordinary individual usage. But Anthropic's enforcement history (below) targets exactly this "third-party harness" pattern. Reading `~/.claude` tokens and calling the API directly is clearly prohibited.
- **Google AI Pro:** Wrapping `agy -p` inside SkyFall's agent loop resembles "using the harness as a raw model proxy for an outside agent loop", which is listed as banned. Google AI Pro is not a safe brain for SkyFall. Keep Gemini on AI Studio API keys.

### Gaps
- I could not open the SIWC "Preview limitations" and "Models and inference" sub-pages. So it's unconfirmed whether an individual can self-register a client ID for a personal desktop app, and which endpoint SIWC requests use.
- I did not get the primary Antigravity Terms Section 6 text, only the InfoWorld summary and a forum reply.

## Q2. Realistic per-step latencies and quotas through each path

### Takeaway
Quotas are documented. Latency is not documented anywhere I found: no vendor publishes per-call overhead for CLI or app-server paths. The only reasonable design is a **persistent** process (app-server over stdio) rather than spawning a CLI per step.

### Cited Findings
- **Codex quotas (Plus / Business), estimated local messages per 5 hours:**

  | Model | Messages / 5 h |
  |---|---|
  | GPT-6.3 Astra | 18–150 |
  | GPT-6.2 Sol | 17–180 |
  | GPT-6.1 Terra | 35–285 |
  | GPT-6 Luna | 350–3,000 |

  - Weekly limits "may apply".
  - Pro plans ($100 / $200 / $500) "currently have no five-hour limit".
  - Go ($8) gets GPT-6 Luna only.
  - Usage is shared with ChatGPT, and credits can extend it.
  - Source: [Codex pricing](https://learn.chatgpt.com/docs/pricing)
- **Gemini CLI daily quotas** (page dated 2026-06-18; the CLI has since been replaced by Antigravity CLI):
  - Google AI Pro: 1,500 requests/day
  - Ultra: 2,000/day
  - Code Assist Individual (free Google login): 1,000/day
  - Free Gemini API key: 250/day, Flash only
  - Per-minute limits are unpublished.
  - Source: [Gemini CLI quotas](https://geminicli.com/docs/resources/quota-and-pricing)
- **Antigravity quotas:** Google describes Pro quota as refreshing every 5 hours up to a weekly limit. Many 2026 forum threads report Pro quotas as "functionally unusable", with multi-day lockouts. Android Authority reported Google tripled paid-tier Antigravity limits after backlash (date not found). — [Google AI Dev forum thread](https://discuss.ai.google.dev/t/pro-subscription-quotas-are-functionally-unusable/144418), [Android Authority](https://androidauthority.com/gemini-antigravity-limits-increased-3670209), [Google blog](https://blog.google/feed/new-antigravity-rate-limits-pro-ultra-subsribers/)
- **Claude:** advertised Pro limits "assume ordinary, individual usage of Claude Code and the Agent SDK." No numeric figures were found in this pass. — [Claude Code: Legal and compliance](https://code.claude.com/docs/en/legal-and-compliance)

### Inferences
- **Per-step overhead:** A persistent app-server child process, as OpenSky uses it, avoids spawn and auth cost per step. Each turn is a JSON-RPC message plus the model's streaming time-to-first-token. Spawning `claude -p` or `agy -p` per step adds process start-up, config and auth load on every call. On Windows with Node-based CLIs that is plausibly hundreds of ms to seconds. This is unmeasured and should be benchmarked on the target laptop.
- **Agent tax:** Codex turns run an agent (thread/turn with reasoning effort). OpenSky deliberately sets `effort: "low"` and disables shell and web search to cut latency. Expect higher latency than a raw flash-lite API call.
- **Quota budget:** A screen-driving voice agent uses many model calls per spoken command. On Plus, the frontier Codex models (18–180 messages per 5 h) would run out quickly. The light model (GPT-6 Luna, 350–3,000) is the realistic per-step model, with the frontier model reserved for planning.

### Gaps
- I found no published latency or time-to-first-token figures for Codex app-server, `claude -p` or `agy -p`. These need a local benchmark.
- No current numeric Claude Pro 5-hour or weekly limits were found.
- I found no source saying whether Google AI Pro raises Gemini API (AI Studio) rate limits. No evidence suggests it does: the quota pages list API-key tiers separately from subscription tiers.

## Q3. Ban and ToS risks: concrete policy text and incidents

### Takeaway
Anthropic and Google have both enforced against subscription OAuth in third-party tools during 2026, with technical blocks and account suspensions. OpenAI has gone the other way and sanctioned it through SIWC, but it excludes commercial or hosted use of app-server auth.

### Cited Findings
- **Anthropic timeline:**
  - **2026-01-09:** Technical blocks on third-party clients spoofing the Claude Code harness. An Anthropic engineer is quoted on "spoofing the Claude Code harness."
  - **2026-02-19:** Docs updated to state that consumer-plan OAuth tokens in third-party tools violate the terms.
  - **2026-04-04:** Subscriptions stopped covering third-party harnesses such as OpenClaw, which now draw on separate usage billing, with a one-time credit offered.
  - Sources (secondary): [VentureBeat](https://venturebeat.com/technology/anthropic-cracks-down-on-unauthorized-claude-usage-by-third-party-harnesses), [The Register](https://www.theregister.com/2026/02/20/anthropic_clarifies_ban_third_party_claude_access), [Computerworld](https://www.computerworld.com/article/4154440/anthropic-cuts-openclaw-access-from-claude-subscriptions-offers-credits-to-ease-transition-2.html), [WinBuzzer](https://winbuzzer.com/2026/02/19/anthropic-bans-claude-subscription-oauth-in-third-party-apps-xcxwbn/)
- A secondhand report says first-party harness calls that reference third-party contexts were getting 400 errors. This is unverified. — [DEV Community](https://dev.to/purpledoubled/anthropic-is-tightening-the-screws-first-party-harness-access-now-blocked-too-574n)
- **Google timeline:**
  - **February 2026:** Mass "403 ToS" suspensions of paid Pro and Ultra users who used Gemini / Antigravity OAuth via OpenClaw, OpenCode and proxies.
  - **2026-03-12:** Google lifted the first wave of bans, but third-party tools with an Antigravity login stayed off-limits.
  - **2026-11-17:** Google said each account gets "only a single appeal remediation".
  - **~2026-12-02:** Revised Section 6: violations now suspend only Antigravity access, "This will have no impact on your broader Google account."
  - Sources: [InfoWorld](https://www.infoworld.com/article/4255695), [Google forum: mass 403 bans](https://discuss.ai.google.dev/t/urgent-mass-403-tos-bans-on-gemini-api-antigravity-for-open-source-cli-users-paid-tier/124508), [Google forum: Pro subscriber banned for testing OpenCode OAuth](https://discuss.ai.google.dev/t/paid-pro-subscriber-banned-instantly-for-testing-opencode-oauth/124403)
- **OpenAI:** I found no reports of bans for using Codex or ChatGPT sign-in in open-source clients. OpenAI lists OpenClaw and OpenCode as sanctioned integrations. — [learn.chatgpt.com: Sign in with ChatGPT](https://learn.chatgpt.com/docs/sign-in-with-chatgpt.md)
- **Data-use note:** Google AI Pro and Ultra use falls under consumer terms, which allow Google to review and learn from submitted content unless the user opts out. — [InfoWorld](https://www.infoworld.com/article/4255695)

### Inferences
- Before the December 2026 revision, a Google violation could hit the whole Google account (Gmail, Drive). The revision reportedly limits it to Antigravity access, but there is only one appeal per account. The risk-to-benefit ratio for SkyFall is poor.
- For Claude, the risk is a blocked session or account action under "without prior notice". Running `claude -p` unmodified as a personal script is the least risky Claude pattern. Making it SkyFall's high-frequency real-time brain looks like third-party-harness usage.

### Gaps
- The Anthropic timeline relies on secondary press. I did not re-fetch the primary Anthropic email or post.

## Q4. Models and capabilities via plans, including realtime voice

### Takeaway
Through the Codex path you get the frontier GPT models with image input and client-executed tools. OpenSky's code checks for a `model.audio` flag, so some Codex models may accept audio input. I found no documented way to get ChatGPT Advanced Voice, Gemini Live or Claude voice as a realtime API through any consumer plan. Realtime voice still requires API keys (OpenAI Realtime / Gemini Live API).

### Cited Findings
- **Codex models on Plus and Pro:** GPT-6.3 Astra, GPT-6.2 Sol, GPT-6 Luna, GPT-6.1 Terra. — [Codex pricing](https://learn.chatgpt.com/docs/pricing)
- **Vision:** `localImage` input. **Tools:** experimental `dynamicTools` / `item/tool/call`. — [Codex app-server docs](https://learn.chatgpt.com/docs/app-server)
- OpenSky reads `model.audio` from `model/list` to decide whether voice input is supported. Local transcription is done separately. — [opensky app/codex.js](https://github.com/saadkamal/opensky/blob/main/app/codex.js)
- The SIWC user doc says "Some ChatGPT features may be unsupported in other apps." — [OpenAI Help](https://help.openai.com/en/articles/20001542-using-your-chatgpt-plan-in-other-apps-and-sites)

### Gaps
- It's unconfirmed which Codex models report `audio: true`, and whether app-server supports streaming realtime speech in or out. The portion of the app-server page I read didn't cover it.
- I found no evidence that any of the three consumer plans exposes a realtime voice API to third-party apps.

## Q5. Recommendation: safest way to get a smarter model into SkyFall

### Takeaway
1. **Adopt the OpenSky pattern for ChatGPT.** Add a `CodexBrain` lane that spawns the user-installed, unmodified `codex app-server --stdio` once and keeps it alive. Auth happens via the CLI's own ChatGPT login, and SkyFall never touches tokens.
   - Pass screenshots as `localImage` and SkyFall actions as `dynamicTools`.
   - Use `effort: "low"` and sandbox read-only, and disable shell, web and apps.
   - Use the light model (GPT-6 Luna) for per-step grounding and a frontier model for planning.
   - Show `account/rateLimits/read` in the UI.
   - Set `clientInfo.name` honestly (e.g. "skyfall").
   - Keep it personal and non-commercial, per "never permitted for commercial or hosted services".
2. **Keep Gemini on AI Studio API keys.** Do not use Google AI Pro OAuth or wrap `agy` in the agent loop. Note: a paid-tier API key with billing is the real fix for quota pain, not the subscription.
3. **Claude:** for SkyFall's runtime brain, use an Anthropic API key (Console). Optionally allow an opt-in, low-frequency "ask Claude Code" escalation via unmodified `claude -p` for user-initiated long tasks only. Never read `~/.claude` credentials.

### Cited Findings
- Basis: the Q1–Q3 sources above ([app-server](https://learn.chatgpt.com/docs/app-server), [SIWC](https://learn.chatgpt.com/docs/sign-in-with-chatgpt.md), [Claude Code legal](https://code.claude.com/docs/en/legal-and-compliance), [InfoWorld on Antigravity terms](https://www.infoworld.com/article/4255695), [Google forum reply](https://discuss.ai.google.dev/t/can-a-third-party-desktop-app-run-the-official-antigravity-cli-with-the-user-s-own-google-ai-pro-ultra-subscription/190447)).

### Inferences
- Architecture fit for SkyFall (Rust daemon plus Python): app-server is a stdio JSON-RPC child process. A Rust `tokio::process` or Python `asyncio` subprocess bridge with line-delimited JSON works, and wrapping it in a RAII guard satisfies the AGENTS.md handle-ownership rule.
- The Codex lane will not be real-time voice. It should sit behind SkyFall's fast local/flash lane, used as a planner or escalator, not per-audio-frame.

### Gaps
- A local benchmark of app-server time-to-first-token on the target laptop is needed before deciding which lane is primary.
