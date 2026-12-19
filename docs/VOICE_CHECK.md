# Windows voice and screen verification

17 December 2026 · [Start SkyFall](../README.md) · [Reference study](SKYDIVE_INTERACTION_STUDY.md) · [Model budget](SKYFALL_MODEL_BUDGET.md)

**The spoken search reached the correct results in the main Zen window while Little Zen remained open.** The recognizer heard “Varon Media”. SkyFall showed two names and waited. “Option one” selected Varun Mayya. YouTube returned the Skydive video and channel. The result was verified using both the page title and named links. No video was clicked.

## What appeared after each command

Times are single observations in seconds from the estimated end of speech, excluding connection setup. The first four rows use one connected Gemini Live session. The last two use a separate session starting on [YouTube Home](verification/home.jpg). The first four results measure the first successful Windows overlay update. The last two measure the panel command dispatch. The cloud columns measure the first output transcript and the end of the provider turn. The local panel can finish earlier and suppress a contradictory answer.

| Spoken request | First local result | First cloud text | Cloud turn end | Evidence |
| --- | ---: | ---: | ---: | --- |
| Circle the YouTube search box | 1.253 | 1.968 | 4.928 | [Screen](verification/command-1.jpg) · [Panel](verification/answer-1.png) |
| Move your pointer to the Sign in link. Do not click. | 1.295 | 1.709 | 4.761 | [Screen](verification/command-2.jpg) · [Panel](verification/answer-2.png) |
| Show the text “Type the channel name here” on screen | 1.134 | 2.723 | 6.096 | [Screen](verification/command-3.jpg) · [Panel](verification/answer-3.png) |
| Draw an arrow to the search button | 1.104 | 2.328 | 5.104 | [Screen](verification/command-4.jpg) · [Panel](verification/answer-4.png) |
| Open Zen Browser and search YouTube for Varun Mayya | 1.258 to choose | 1.702 | 7.369 | [Home unchanged](verification/home-5.jpg) · [Name choices](verification/home-answer-5.png) |
| Option one | 3.373 to verification | 1.030 | 4.947 | [Results](verification/home-6.jpg) · [Confirmation](verification/home-answer-6.png) |

![The verified YouTube result in Zen](verification/home-6.jpg)

The fresh query itself took **2.341 s** from local dispatch. The browser process was already running. Connection setup took 0.958 s for the visual session and 1.003 s for the fresh search. The test waited for provider completion between commands so the two rows do not measure uninterrupted back-to-back speech. When results were [already open](verification/command-5.jpg), [the same choice](verification/answer-5.png) took 1.326 s to [verify](verification/answer-6.png) against the [existing tab](verification/command-6.jpg).

## How the screenshots changed the build

- The [first circle](verification/before.jpg) was clipped and its label sat on the controls. SkyFall now fits an ellipse to wide fields. The [corrected view](verification/command-1.jpg) shows the field and the separate arrowhead.
- The model sometimes described a profile image instead of the requested link. Short visual requests preserve the spoken target. Positional qualifiers must match the located quadrant. The [pointer](verification/command-2.jpg) uses a 165 ms glide. Its tip arrived at 1.472 s in this run.
- The provider denied seeing Sign in even after a successful mark in an earlier trial. Short display-only commands now show the local result immediately. The model can still generate background replies and consume tokens. During choice handling the cloud may report a cancellation while the actual controller waits for the number. The panel owns that interaction.
- The recognizer produced multiple names across trials, including Varun Dhawan. A two-word search matching competing configured names pauses for a choice, even if transcription appears confident. Say the displayed number within 20 seconds. The setting is **voice.search_names**. Unlisted names and longer queries can still be misheard.
- Windows returned a nameless group for the magnifier icon. The native hit test now walks a bounded chain of anonymous decorations to its enclosing named button. It verified Search. Activation still rechecks focus, process, owner, role, bounds, name and automation ID.

## What was tested

The test streamed Windows synthesized 16 kHz speech to **gemini-4-live** at normal speed in 60 ms packets with trailing silence. It used the actual Live event handler, local UI Automation, native overlay, and dedicated Zen profile. A restricted test client allowed only the expected app, search URL and keys for navigation. Only a reviewed YouTube image from the test window was sent as visual context. Continuous desktop streaming, personal tabs, physical microphone capture, speaker echo, a live Guide provider answer and concurrent speech interruptions were outside this check. Estimating the last voiced sample from PCM amplitude introduces timing error.

The normal capture path hides SkyFall. For these local checks a temporary diagnostic build recorded the native overlay and panel paint buffers separately. The screen images combine the observed Zen crop with that overlay using its recorded opacity. Panel images show the backing surface, excluding child controls. The normal build contains no diagnostic image writer. These images show what the controller rendered, with no guarantee of compositor scan-out timing. The stored screenshots contain only public test content and the test panel.

The Windows pointer remained fixed during direct display checks and two native control actions. In Calculator, Seven changed 0 to 7 in 65 ms. In Zen, selecting the existing results tab was verified in 306 ms. Notepad File, Edit and View matched live accessibility hits in 140, 58 and 57 ms. The typed compound search from an empty full Zen workspace took 2.451 s. Focus was denied on some attempts with Calculator in front. SkyFall waits briefly and stops when the foreground cannot be confirmed.

Direct operations use Windows [Invoke](https://learn.microsoft.com/en-us/windows/win32/api/uiautomationclient/nf-uiautomationclient-iuiautomationinvokepattern-invoke) and [SelectionItem.Select](https://learn.microsoft.com/en-us/windows/win32/api/uiautomationclient/nf-uiautomationclient-iuiautomationselectionitempattern-select) for supported, verified controls. Drags, scrolling, modifier clicks and other unsupported interactions can still move the real mouse. The independent pointer is an approximation of the visible reference. Full independent desktop control and pixel parity remain open.

## Repeat the short check

Run **.\scripts\check_skyfall.ps1** in PowerShell from the project directory. The 25-case regression set and native visual preview took 6.2 s. The replay uses synthetic inputs and no model credits. The native preview checks command acceptance. It cannot establish voice latency or independently prove correct pixels. For full QA, 196 Python and 72 Rust tests passed along with strict mypy, Ruff, formatting and Clippy with warnings denied.

The cloud run reported several usage samples per command. For example, the first visual turn reported 2,949 and then 3,097 total tokens including prior context. These overlapping counters cannot be summed as a per-task bill. Local pointer interpolation, accessibility, exact typed commands in Local mode and the short replay use no model tokens.
