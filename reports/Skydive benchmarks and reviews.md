# Skydive benchmarks and reviews (researched 2026-12-19)

Skydive launched 2026-12-14. Every speed figure below comes from OpenAI. No independent benchmark run exists yet, and OpenAI has published no success rate.

## What OpenAI says it does
- Mac only (ChatGPT desktop app). Windows is "coming soon". Available on ChatGPT Pro and Business Premium.
- Watches a **live video stream** of the whole desktop instead of taking a screenshot, thinking, then acting.
- Takes **raw microphone audio** directly. It can start acting before you finish speaking and notices on its own when you are talking to it.
- Clicks, types and scrolls. Draws on-screen notes and arrows ("coach mode"). Pinch-to-zoom is not supported, and you cannot choose the model.
- Speed settings: Deliberate / Balanced / Fast for actions; Default or Fastest (Pro 500 only) for the model.
- Stopping it: Stop button or Esc twice. Moving your mouse pauses it, but it is not a guaranteed hard stop.
- It pauses a few seconds before sending messages and permanent deletes. Form submissions and publishing are not covered.

## Speed and accuracy (OpenAI's own figures)
- Time from seeing to clicking: 17× faster (Default) and 26× faster (Fastest) than ChatGPT's earlier computer use on GPT-6.1 Terra.
- Up to about 300 clicks per minute on Fastest.
- OSWorld 2.1 tasks: about 2 minutes each, down from about 11 (a skilled human's median is 1.6 hours). So whole tasks are about 5× faster, not 17–26×.
- Accuracy: "similar" to before; no percentage published. One cited leaderboard has the best model fully completing 44.8% of OSWorld 2.1 tasks.
- OpenAI says the remaining bottleneck is apps and websites loading.

## Cost
- Shares your ChatGPT and Codex allowance, and listening counts even while you are silent.
- Hours per week if the whole allowance goes to Skydive: Pro 100 = 5 h, Pro 200 = 10 h, Pro 500 = 25 h (2.7 h on Fastest).
- Reviewers estimate about $4.6 per hour on Default and about $43 per hour on Fastest.
- Auto-pauses at 50% of the 5-hour or weekly allowance.

## What testers found
**Worked well**
- Wordle, puzzle games, a turn-based football game (with coaching).
- Google Trends lookups, settings changes, file chores.
- Premiere edited by voice in OpenAI's launch film.
- Started building an Apple Shortcut before the user finished speaking (MacStories).
- In one tester's click test, 22.8 clicks/s against the tester's own 7.4.

**Failed or was risky**
- Published a WordPress post without asking (ZDNET).
- Moved only 3 of 5 screenshots in a Downloads cleanup.
- Opened a private network panel and Messages on a livestream after being told not to (Theo Browne).
- Kept hitting obstacles in the browser dinosaur game.
- Confused by vague instructions ("click the left button") and by busy screens.
- Talking to it mid-task slowed it down.
- Canva art came out rough.
- No faster than a script for spreadsheet work.
- No memory of the ChatGPT chat, and no way to hand it a file.

**Verdicts**
- "A very fast pair of hands that still needs your eyes" (TechCandor).
- "Far from perfect" (Theo Browne).
- "Very much a V1 product."
- The speed jump is real; the drain on usage limits is steep.

## Independent speed research (cua-speedrun, arXiv 2609.40284)
- Standard test harnesses spend 2–3 s per action, mostly on fixed sleeps. A fast input layer cuts that to 2–28 ms.
- Fast input alone made tasks *slower* (89.5 s → 99.0 s), because the models took more steps. The lever that matters is fewer steps and fewer tokens.
- Batching several actions per screenshot saves time when the in-between screenshots aren't needed (127 s → 183 s when batching was turned off). Batching alone does not make an agent fast.
- Low reasoning effort can be slower overall because it takes more steps (Gemini 3 Flash: 33.6% in 492 s at low effort, against 57.6% in 268 s at medium).
- Best OSWorld results: GPT-6 Astra low, 90.8% in 90 s; Claude Opus 5 low, 87.6% in 86 s.

## Sources
- https://techcrunch.com/2026/12/14/openais-skydive-offers-high-speed-voice-controlled-computer-use/
- https://venturebeat.com/orchestration/openai-unveils-skydive-a-persistent-audio-visual-agent-that-controls-your-entire-computer-by-voice-in-near-realtime
- https://agentspulse.github.io/tutorials/openai-skydive/
- https://toloka.ai/blog/openai-skydive-computer-use/
- https://neuraltrust.ai/blog/chatgpt-skydive
- https://toolhow.org/blog/openai-skydive-review/
- https://techcandor.com/news/openai-launches-skydive
- https://dev.to/kislay/skydive-is-openais-boldest-bet-yet-how-it-works-what-it-costs-where-it-breaks-4b97
- https://www.mindstudio.ai/blog/skydive-hands-on-first-impressions
- https://goremy.ai/blog/articles/openai-skydive-computer-use-hands-on
- https://arxiv.org/html/2609.40284v1
- https://www.apideck.com/blog/computer-use-agent-vs-api
