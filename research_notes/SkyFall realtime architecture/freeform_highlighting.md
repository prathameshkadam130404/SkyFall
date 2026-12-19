# Free-form, content-following on-screen highlighting for SkyFall (as of 2026-12-19)

Scope: how a Windows voice agent with a Rust layered click-through overlay, UIA, OCR, screenshots and an on-device MAI-UI-2B (llama.cpp) can turn "highlight this paragraph / circle the peak / underline the third sentence / outline the person" into shapes that follow the actual content. Older sources (pre-2025) are marked **[older]**. Every number not tied to a source is in Inferences or Gaps.

---

## Q1. What is the fastest accurate path for each target type (text, UI control, object in image, chart element, arbitrary region)?

### Takeaway
Do not use a vision model for things the OS already knows. Text gets exact per-line geometry from UIA TextPattern (`GetBoundingRectangles`, one rectangle per visible line) or, if there is no text provider, from OCR word boxes. UI controls get exact geometry from the UIA `BoundingRectangle`. Vision models are only needed for pixels with no semantics: objects in photos, chart marks and "that region". For those, use a point or box from a grounding VLM, then refine it with a promptable segmenter (SAM-family) into a mask and contour.

### Cited Findings

**(b) Text geometry: exact sentences, words and lines**
- `IUIAutomationTextRange::GetBoundingRectangles` returns an array of bounding rectangles, one per fully or partially visible line of text in the range. A multi-line sentence therefore yields one rectangle per line, which is exactly what a marker-style highlight or a per-line underline needs. — [Microsoft Learn](https://learn.microsoft.com/en-us/windows/win32/api/uiautomationclient/nf-uiautomationclient-iuiautomationtextrange-getboundingrectangles)
- It returns an empty array for a degenerate range or a range that is off-screen, scrolled out of view or obscured by an overlapping window. That is useful as a "scroll first" signal. — [Microsoft Learn](https://learn.microsoft.com/en-us/windows/win32/api/uiautomationclient/nf-uiautomationclient-iuiautomationtextrange-getboundingrectangles)
- The provider side (`ITextRangeProvider::GetBoundingRectangles`) is implemented per app. Firefox only implemented a line-by-line walk in bug 1901462 (fixed in Firefox 132), so coverage and quality vary by app and version. — [Bugzilla 1901462](https://bugzilla.mozilla.org/show_bug.cgi?id=1901462); [ITextRangeProvider docs](https://learn.microsoft.com/en-us/windows/win32/api/uiautomationcore/nf-uiautomationcore-itextrangeprovider-getboundingrectangles)
- The deprecated flat `TextRange_GetBoundingRectangles` should not be used. Use the COM interfaces instead. `IUIAutomation::SafeArrayToRectNativeArray` converts the SAFEARRAY to native RECTs. — [Microsoft Learn (deprecated fn)](https://learn.microsoft.com/en-us/windows/win32/api/uiautomationcoreapi/nf-uiautomationcoreapi-textrange_getboundingrectangles)
- Windows.Media.Ocr `OcrWord.BoundingRect` gives each word's pixel rect relative to the image's top-left. It is valid when `TextAngle` is 0, and the API requires package identity for desktop apps. — [OcrWord](https://learn.microsoft.com/en-us/uwp/api/Windows.Media.Ocr.OcrWord); [OcrWord.BoundingRect](https://learn.microsoft.com/uwp/api/windows.media.ocr.ocrword.boundingrect?view=winrt-22621); windows-rs bindings exist: [docs.rs windows::Media::Ocr](https://docs.rs/crate/windows/0.62.2/source/src/Windows/Media/Ocr/mod.rs)
- The newer Windows App SDK `TextRecognizer` (Windows AI APIs) is described by Microsoft as faster and more accurate than legacy `OcrEngine`. It is NPU-accelerated on Copilot+ PCs, has a "get word bounds and confidence" sample, needs package identity, and gets its models through Windows Update. — [Windows AI text recognition](https://learn.microsoft.com/windows/ai/apis/text-recognition)
- I found no published latency numbers for either Windows OCR API. Microsoft's speed claim is qualitative. — same sources

**UI controls**
- UIA gives every element a `BoundingRectangle`. The SkyFall overlay spec notes that OpenAI Skydive's demo showed no rectangles, circles, arrows or underlines on targets. Its only "highlight" was the app's own Find bar, which Skydive drove with Cmd+F. — local: `D:\SKYFALL\.governor\subagents\skydive_visual_overlay_spec.md` §3

**(a) Objects and regions in images: referring and reasoning segmentation**
- **SAM 3** (Meta, Nov 2025) does Promptable Concept Segmentation. It is a DETR-style detector conditioned on text, geometry and image exemplars, sharing a vision encoder with a tracker. It runs in 30 ms per image with 100+ objects on an H200, and the paper's interactive-image table lists 43.5 FPS. On SA-Co/Gold it scores cgF1 54.1, versus 24.6 for OWLv2 and an estimated human 72.8. Zero-shot LVIS mask AP is 48.8. — [SAM 3 paper, arXiv 2511.16719](https://arxiv.org/html/2511.16719v2)
- SAM 3 limitation: text prompts are short noun phrases. It "is not designed for long referring expressions or queries requiring reasoning", so these are delegated to an MLLM ("SAM 3 Agent"). — [arXiv 2511.16719](https://arxiv.org/html/2511.16719v2)
- SAM 3 Agent on ReasonSeg (gIoU): with Gemini 2.5 Pro, 77.0 val and 74.0 test. With Qwen2.5-VL-72B, 74.6 val and 70.8 test. The paper says this surpasses prior zero-shot RefCOCO+/g results. — [arXiv 2511.16719](https://arxiv.org/html/2511.16719v2)
- Consumer GPU: a community fork reports SAM 3 at about 117–183 ms per image on an RTX 5060 Ti 16 GB, depending on backend and fp16. Qualcomm AI Hub lists the SAM 3 backbone export at 128 MB float, 1008×1008 input, and says it is not supported on mobile chipsets. — [fastforks/sam3 HF](https://huggingface.co/fastforks/sam3); [Qualcomm AI Hub](https://aihub.qualcomm.com/compute/models/sam3) (community figure, unverified)
- **SAM 2.1**: ONNX packages are about 111 MB for Hiera-T and 136 MB for Hiera-S. The encoder takes 1024×1024 input, and preprocessing must squash rather than pad, or masks shift. A browser WASM run of the Hiera-T encoder took 2.7 s on Apple Silicon, so CPU-only WASM is too slow. An MLX port reports Tiny at 71 ms and Small at 85 ms whole-model on Apple Silicon. — [vietanhdev ONNX](https://huggingface.co/vietanhdev/segment-anything-2.1-onnx-models); [Cr7z676 ONNX](https://huggingface.co/Cr7z676/sam2.1-hiera-tiny-onnx); [MLX port](https://huggingface.co/avbiswas/sam2.1-hiera-tiny-mlx)
- **Efficient SAM variants** [older, 2023–24]: EdgeSAM runs about 37× faster than the original SAM on a 2080 Ti and about 7× faster than MobileSAM/EfficientSAM on edge devices, with image encoding at 26 ms on an iPhone 14 (pure CNN backbone). EfficientSAM has the same architecture and speed as MobileSAM. — [EdgeSAM arXiv 2312.06660](https://arxiv.org/html/2312.06660v3); survey of efficient SAMs: [arXiv 2410.04960](https://arxiv.org/html/2410.04960v4)
- **Grounded-SAM-2**: a cascade where an open-vocabulary detector (Grounding DINO / Florence-2 / DINO-X) turns text into boxes and SAM 2 turns boxes into masks. The only timing found was Grounding DINO at 165 ms on an NVIDIA L4 with batch size 1 (variant unspecified). — [IDEA-Research/Grounded-SAM-2](https://github.com/IDEA-Research/Grounded-SAM-2); [Roboflow Grounding DINO](https://docs.roboflow.com/models/supported-models/grounding-dino)
- **Sa2VA** (ByteDance, SAM2 + LLaVA-style MLLM) comes in 1B, 4B, 8B and 26B. The model card gives RefCOCO / + / g cIoU of 79.6/73.6/77.7 for 1B, 82.4/77.6/79.7 for 4B and 82.6/78.0/80.3 for 8B. The paper reports lower numbers in a different table (4B: 80.4/74.3/76.7), so the evaluation setups differ. Sa2VA-i (Sep 2025) claims improvements. — [HF ByteDance/Sa2VA-26B](https://huggingface.co/ByteDance/Sa2VA-26B); [arXiv 2501.04001](https://arxiv.org/html/2501.04001v1); [Sa2VA-i arXiv 2509.19082](https://arxiv.org/pdf/2509.19082)
- **LISA / reasoning-seg lineage**: LISA-7B scores 53.6/48.7 gIoU on ReasonSeg val/test zero-shot and 61.3/55.6 fine-tuned [older, 2023]. 7B RL methods reach 60–64 val gIoU: SAM-R1-7B scores 64.0/60.2 and Seg-Zero-7B 62.0/58.3. ReasonSeg itself is criticised as small and ill-defined. — [DR²Seg arXiv 2601.09981](https://arxiv.org/pdf/2601.09981); [LISA++](https://arxiv.org/pdf/2312.17240); [arXiv 2610.41618](https://arxiv.org/pdf/2610.41618); [benchmark critique arXiv 2603.14382](https://arxiv.org/html/2603.14382v1)
- **Florence-2** (Microsoft, base and large) supports referring-expression segmentation as a task, and its paper claims SOTA on RefCOCO/+/g after fine-tuning [older, CVPR 2024]. I could not confirm the parameter counts or polygon output format from fetched sources (commonly cited as about 0.23B and 0.77B; unverified here). — [Florence-2 CVPR 2024](https://openaccess.thecvf.com/content/CVPR2024/papers/Xiao_Florence-2_Advancing_a_Unified_Representation_for_a_Variety_of_Vision_CVPR_2024_paper.pdf); [NVIDIA NIM Florence-2](https://docs.api.nvidia.com/nim/reference/microsoft-florence-2)
- **Qwen3-VL** emits boxes as [x1,y1,x2,y2] on a normalized 0–1000 grid. Qwen2.5-VL used absolute pixels, and a 0–999 legacy variant appears in the mobile-agent cookbook. RefCOCO Acc@0.5 is about 91.7 for 4B, 91.8 for 8B, 92.2 for 30B-A3B and 93.6 for 32B. Qwen pretraining includes RefCOCO data, so the scores may be inflated. — [DeepWiki Qwen3-VL grounding](https://deepwiki.com/QwenLM/Qwen3-VL/5.2-spatial-understanding-and-2d-grounding); [arXiv 2612.03683](https://arxiv.org/pdf/2612.03683); [LOCUS arXiv 2610.35053](https://arxiv.org/pdf/2610.35053)
- **Gemini 2.5** conversational segmentation: you prompt for a JSON list with `box_2d`, `mask` (base64 PNG probability map 0–255 inside the box) and `label`. Google recommends gemini-2.5-flash with thinking off. A Google developer-forum thread cites release notes saying image segmentation is NOT supported in Gemini 3.x, and recommends 2.5 Flash or Gemini Robotics-ER instead. Users also report inconsistent mask strings. — [Google Developers Blog](https://developers.googleblog.com/en/conversational-image-segmentation-gemini-2-5/); [Simon Willison](https://simonwillison.net/2025/Apr/18/gemini-image-segmentation/); [Google AI forum](https://discuss.ai.google.dev/t/image-understanding-and-segmentation-mask-support/146559)
- **Gemini Robotics-ER** (`gemini-robotics-er-2-preview` in the docs) returns points as JSON `{point:[y,x], label}` normalized to 0–1000, plus 2D boxes and per-frame video tracking. — [Gemini API spatial reasoning docs](https://ai.google.dev/gemini-api/docs/robotics-spatial?hl=en)
- **Moondream 3 / 3.1** (9B total, about 2B active MoE) has point, detect and segment skills. Segment returns an SVG path outlining the object plus a bbox, accepts a point hint (`spatial_refs`), and handles grounding and segmentation in one model. Cloudflare Workers AI reports p50 of about 145 ms for point and about 160 ms for detect (cloud, not local). No segment latency was published. — [Moondream segment docs](https://docs.moondream.ai/skills/segment); [Moondream segmenting update 2026-03](https://moondream.ai/blog/segmenting-update-2026-03-10); [Cloudflare changelog 2026-07-08](https://developers.cloudflare.com/changelog/post/2026-07-08-moondream3.1-workers-ai/); [model page](https://moondream.ai/models/moondream_3-1_9B_A2B)

**(c) Chart elements: "circle the peak"**
- MLLMs ground chart elements and proportional relationships poorly. ChartPoint/PointCoT (ICCV 2025) has models emit boxes and check their reasoning against them, and releases ChartPoint-SFT-62k. — [arXiv 2512.00305](https://arxiv.org/html/2512.00305v1)
- RefChartQA extends ChartQA with answer-grounding boxes. Before it, PlotQA was the only source of limited chart box labels. — [arXiv 2503.23131](https://arxiv.org/html/2503.23131v2)
- CS-Bench (START paper) measures chart element localization by recall at IoU 0.3, a loose threshold that signals how weak current models are. The authors say prior grounding covers only simple cases such as points on a line or bars. — [arXiv 2512.07186](https://arxiv.org/pdf/2512.07186)
- ChartAnchor treats chart grounding as data and structure recovery (chart→table→code) across 30 chart types. — [arXiv 2512.01017](https://arxiv.org/html/2512.01017v2)

### Inferences
- **Recommended path per target type, fastest accurate first:**
  1. **Text (sentence, word, line, paragraph):**
     - The LLM resolves the text span from the UIA text, e.g. "third sentence" becomes a character offset.
     - `TextPattern.RangeFromPoint`/`DocumentRange` → `Move`/`FindText` → `GetBoundingRectangles` gives per-line rects.
     - Draw a marker highlight, or an underline per rect.
     - Expected cost: a few ms to tens of ms of COM calls, with no model inference.
     - Fallback for apps without TextPattern (Electron/Chromium without an a11y tree, images, PDFs rendered as bitmaps, games): OCR the window crop with Windows OCR, group words into lines and sentences, and match the phrase with fuzzy alignment.
     - Chromium/Edge and Office expose TextPattern well. Many Electron apps need accessibility enabled.
  2. **UI control:** match the UIA element (name, role, ancestors), then use its BoundingRectangle with a rounded-rect or ellipse stroke. If UIA is empty (custom-drawn or canvas UIs), point with MAI-UI-2B and snap to the nearest UIA rect or OCR line.
  3. **Object in a photo or video frame:**
     - Get a point or box from a VLM: MAI-UI-2B locally, or Qwen3-VL-4B/8B or Gemini Robotics-ER/2.5 Flash in the cloud.
     - Feed it to SAM 2.1-T/S or EdgeSAM to get a mask, then extract the contour (Q3).
     - Use SAM 3 directly when the request is a simple noun phrase ("the dog") and the GPU has ≥8 GB free.
     - For reasoning phrases ("the person who looks tired"), the VLM must disambiguate first, as in the SAM 3 Agent pattern.
  4. **Chart element ("peak", "the red bar for 2023"):**
     - Do not trust a VLM's direct box.
     - Better: extract the data, from UIA (Excel/PowerBI expose chart parts poorly) or from the source table in Excel/Sheets, or by chart-to-table derendering with a VLM.
     - Compute the argmax, then map it back to pixels. Use axis calibration from OCR'd tick labels, then find the mark near the computed (x, y) by colour or edge search.
     - A VLM box is the fallback, verified by a crop re-query.
  5. **Arbitrary region ("this area", "the empty space on the right"):**
     - Use a VLM box or polygon directly, rendered as a loose freehand ellipse.
     - Precision matters less, and a hand-drawn style hides imprecision.
     - "This" with no referent should resolve against the cursor position or gaze, or the last-mentioned element, in the context buffer.
- Most "highlight X" requests on a desktop are text or UI controls. A semantics-first router would avoid model inference entirely in that majority case.

### Gaps
- No published latency for UIA `GetBoundingRectangles` or for Windows OCR / TextRecognizer on a typical window. SkyFall must benchmark these itself.
- Florence-2 parameter counts and RES output format were not verified from primary sources in this pass.
- No public benchmark measures "grounded highlight correctness" for desktop text and UI. ScreenSpot-style benchmarks measure click points, not shapes.
- No reliable source found for how Gemini 3 / 3.x handles boxes. Only a forum claim that segmentation is unsupported.

---

## Q2. Which models run on a 16 GB laptop in <300 ms, and which need cloud?

### Takeaway
Locally under 300 ms is realistic for SAM-family segmenters given a point or box: EdgeSAM, MobileSAM, SAM 2.1-T/S, and SAM 3 on a decent GPU (about 120–180 ms on an RTX 5060 Ti). The same holds for Windows OCR, UIA, and the existing 2B grounding VLM if prefill is kept small. Reasoning segmentation over long, contextual phrases at high accuracy is currently a cloud job (Gemini 2.5 Flash masks, Robotics-ER points, or a big MLLM plus SAM 3). Sa2VA-1B/4B is the best single local reasoning-plus-mask option but competes for VRAM with MAI-UI-2B.

### Cited Findings
- SAM 3 is about 117–183 ms per image on an RTX 5060 Ti 16 GB (community) and 30 ms on an H200 (Meta). — [fastforks/sam3](https://huggingface.co/fastforks/sam3); [arXiv 2511.16719](https://arxiv.org/html/2511.16719v2)
- SAM 2.1 Tiny is about 71–97 ms whole-model on Apple Silicon (MLX/MPS). The WASM-CPU encoder took about 2.7 s. — [MLX port](https://huggingface.co/avbiswas/sam2.1-hiera-tiny-mlx); [Cr7z676](https://huggingface.co/Cr7z676/sam2.1-hiera-tiny-onnx)
- EdgeSAM encodes in 26 ms on an iPhone 14 [older]. — [arXiv 2312.06660](https://arxiv.org/html/2312.06660v3)
- Moondream 3.1 point is about 145 ms and detect about 160 ms at p50 on Cloudflare (cloud GPU). It is 9B total / 2B active, and Moondream documents running locally. — [Cloudflare](https://developers.cloudflare.com/changelog/post/2026-07-08-moondream3.1-workers-ai/); [Run locally](https://docs.moondream.ai/running-locally)
- Grounding DINO took 165 ms on an L4 (cloud GPU, variant unspecified). — [Roboflow](https://docs.roboflow.com/models/supported-models/grounding-dino)
- Gemini 2.5 Flash segmentation needs thinking off for speed. Masks come back as base64 PNG per box. — [Google Developers Blog](https://developers.googleblog.com/en/conversational-image-segmentation-gemini-2-5/)
- Windows AI TextRecognizer can use the NPU on supported hardware. — [Microsoft Learn](https://learn.microsoft.com/windows/ai/apis/text-recognition)

### Inferences
- **Local tier (<300 ms, 16 GB RAM laptop with consumer GPU):**

  | Component | Est. latency | VRAM | Notes |
  |---|---|---|---|
  | UIA element/text rects | ~1–30 ms | 0 | exact; first choice |
  | Windows OCR (window crop) | tens–low hundreds ms | 0/NPU | benchmark; cache per frame hash |
  | MAI-UI-2B point (llama.cpp, quantized) | depends on image tokens; keep screenshot crop small | ~2–3 GB | already in SkyFall |
  | EdgeSAM / MobileSAM (ONNX + DirectML/CUDA) | likely tens of ms on GPU | <0.5 GB | best mask refiner for budget |
  | SAM 2.1-T/S (ONNX) | ~70–150 ms GPU class (extrapolated from MLX numbers) | ~0.5–1 GB | squash-resize to 1024² |
  | SAM 3 (text noun phrase → masks) | ~120–180 ms on RTX 5060 Ti class | several GB | loading it alongside the VLM may pressure 16 GB system RAM |
  | Sa2VA-1B / 4B | not measured; likely >300 ms at 4B | 3–9 GB | local reasoning+mask, one model |

  The latencies for EdgeSAM on a desktop GPU and SAM 2.1 under ONNX/DirectML are extrapolations, not measured. Benchmark them.
- **Cloud tier (300 ms – 2 s):** Gemini 2.5 Flash (thinking off) for box plus mask in one call; Gemini Robotics-ER for points; Qwen3-VL-8B/32B hosted for boxes; Moondream API for point, detect and SVG segment.
- The user's GPT, Gemini and Claude subscription plans are consumer plans, not API keys. Gemini mask output requires the Gemini API. A consumer Gemini Pro plan does not by itself grant API calls.
- **Mixture-of-models answer:** use a two-stage cascade. Stage 1 is a cheap reasoner that resolves the referent and picks the primitive. Stage 2 is a specialist that produces geometry (UIA / OCR / SAM). This is both faster and more accurate than one big model drawing everything, because exact OS geometry beats any VLM regression. The SAM 3 Agent result (ReasonSeg 74–77 gIoU with Gemini or Qwen plus SAM 3, versus about 60 for end-to-end 7B models) supports the cascade pattern for accuracy.
- Under the 2-cargo-job, 16 GB RAM constraint, keep only one large vision model resident. MAI-UI-2B plus EdgeSAM or SAM 2.1-T is the safe local pair. SAM 3 or Sa2VA should load on demand or go to cloud.

### Gaps
- No primary benchmark found for SAM-family models under ONNX Runtime + DirectML on Windows laptop GPUs.
- The Sa2VA inference latency on consumer GPUs was not found.
- The MAI-UI-2B llama.cpp per-query latency on the user's GPU was not researched here; it sits with the SkyFall team's own telemetry.
- I could not verify SAM 3's total parameter count. The fetched portion of the paper did not state it.

---

## Q3. How do others turn masks into natural, hand-drawn-looking highlights, and what do existing products do?

### Takeaway
No major product publicly documents free-form, mask-following annotations. Copilot Vision "Highlights" highlights UI elements, and Skydive's own demo showed no target annotations. The hand-drawn look comes from a standard vector pipeline: mask → contour (marching squares, OpenCV `findContours`, or potrace) → simplify (Douglas–Peucker / Visvalingam) → smooth (Catmull-Rom / Chaikin) → "sketchify" (rough.js-style jitter and double stroke, or perfect-freehand variable-width outline) → animate stroke-dash reveal. rough-notation is the reference design for highlight, underline, circle, box and bracket primitives.

### Cited Findings

**(e) Products**
- **OpenAI Skydive** (ChatGPT macOS, the successor to acquired Sky): the press says it can "overlay graphics" on the screen to describe what it is doing, draw simple visuals and annotate apps. It needs Screen Recording plus separate click/type permission. — [MediaPost](https://www.mediapost.com/publications/article/420110/openai-voice-vision-app-can-run-a-marketers-mac.html); [OpenAI Help](https://help.openai.com/id-id/articles/20001745-using-skydive-on-your-mac); [MacStories](https://www.macstories.net/stories/openais-skydive-redefines-computer-use-again/); [OpenAI acquisition](https://openai.com/index/openai-acquires-software-applications-incorporated/)
- SkyFall's own frame-by-frame analysis of the Skydive demo found no rectangles, circles, arrows or underlines on targets. Annotations were game-canvas drawings only, and "highlighting" was done by driving the app's native Find. — local `skydive_visual_overlay_spec.md` §3
- **Microsoft Copilot Vision "Highlights"** ("show me how"): it gives real-time highlights of buttons, menus and other UI components needed for a task, works within a single shared app, and has a Stop button. Windows Central found it correct in Settings ("Check for updates") but wrong in Notepad's font task. — [Windows blog 2025-05-12](https://blogs.windows.com/blog/2025/05/12/copilot-on-windows-windows-insiders-can-now-use-vision-with-2-apps-and-new-highlights-feature-with-1-app/); [Neowin](https://www.neowin.net/news/copilot-vision-can-now-show-you-how-to-do-stuff-in-windows-11/); [Windows Central](https://www.windowscentral.com/software-apps/windows-11/ive-tried-copilot-vision-it-felt-creepy-yet-somewhat-useful-heres-my-take)
- **Moondream** returns an SVG path for segment, a ready-made vector contour. — [Moondream docs](https://docs.moondream.ai/skills/segment)

**(d) Rendering natural annotations**
- **Rough.js** draws sketchy, hand-drawn shapes (lines, curves, ellipses, polygons, paths) to canvas or SVG. Its `roughness` parameter goes down to 0 for a perfect shape, and fill styles are configurable. — [rough README](https://raw.githubusercontent.com/rough-stuff/rough/master/README.md)
- **Rough Notation** is built on Rough.js to annotate existing elements (underline, box, circle, highlight, strike-through, crossed-off, bracket), with animation, at 3.83 kB gzipped. — [rough-notation (bestofjs)](https://bestofjs.org/projects/rough-notation); [npm fork](https://www.npmjs.com/package/@alexs7/rough-notation)
- **perfect-freehand** `getStroke(points, options)` returns an outline polygon for a pressure-sensitive stroke. Pressure is simulated from velocity by default, or real pressure is passed as the third coordinate with `simulatePressure:false`. It was written for tldraw, and Excalidraw's freedraw uses velocity-based simulated pressure. A Rust crate `freedraw` exists on docs.rs, and Dart ports exist. — [perfect-freehand README](https://cdn.jsdelivr.net/gh/steveruizok/perfect-freehand@main/README.md); [Excalidraw commit mirror (secondary)](https://gitea.maison43.duckdns.org/gilles/excalidraw/commit/660d21fe4690c68bc2490ad475c537c995f40aa7); [freedraw crate](https://docs.rs/crate/freedraw/latest)

### Inferences

**(d) Mask → natural stroke recipe for the Rust overlay**
1. Contour: run marching squares on the mask, or take the Moondream SVG path or the Gemini mask PNG thresholded at 127. Keep the largest outer contour and drop holes for "outline".
2. Simplify with Ramer–Douglas–Peucker (ε ≈ 1–2 px at DPI scale) to about 30–80 points.
3. Dilate outward by 6–10 px, so the line surrounds rather than covers the object, then smooth with Chaikin or a Catmull-Rom→Bézier conversion.
4. Choose the primitive from the shape:
   - "circle" → fit an ellipse to the contour (least-squares or min-area rect), inflate 15%, and draw as an open loop overshooting about 20–30° past start, which is the hand-drawn signature.
   - "outline" → the smoothed contour.
   - "underline" → a slightly wavy polyline under each text-line rect.
   - "highlight" → translucent marker rects per line, with ±1–2 px jitter and rounded ends.
5. Sketchify: perturb vertices with low-frequency noise (rough.js approach: 2 passes with offsets of about 1–2 px), then generate a variable-width outline with perfect-freehand-style velocity pressure (`freedraw` crate) and fill it with D2D (`ID2D1PathGeometry`).
6. Animate: reveal the stroke over 250–450 ms with ease-out, using path length parameterization equivalent to a stroke-dash offset in D2D, and fade it after N seconds or on the next utterance.
- These are standard computational-geometry and graphics techniques. Specific parameter values (ε, offsets, timings) are design suggestions, not sourced figures.

**(f) Pipeline design with latency budget**
```
voice → (streaming ASR partials) → Referent resolver (LLM, small, context buffer of UIA tree + focused app + cursor + recent mentions)
   emits JSON: {primitive: text_range|ui_element|object_mask|chart_point|region,
                style: highlight|underline|circle|outline|arrow|box,
                target: {...}, source: uia|ocr|vlm_point|vlm_box|chart_data}
   → Geometry provider:
        text_range  → UIA TextPattern rects (fallback OCR word boxes)
        ui_element  → UIA BoundingRectangle (fallback MAI-UI-2B point → snap)
        object_mask → VLM point/box → EdgeSAM/SAM2.1-T mask (or SAM3 if noun phrase; cloud Gemini if reasoning-heavy)
        chart_point → data extraction + axis calibration → pixel (fallback VLM box + crop verify)
        region      → VLM box/polygon
   → Shape synthesizer (contour→simplify→fit primitive→sketchify)
   → Overlay renderer (D2D on layered click-through window, per-monitor DPI, virtual-desktop coords)
```
Estimated end-to-end time after the utterance ends (inference, not measured):
- Text or UI case: resolver 100–300 ms (local small LLM) + geometry <50 ms + render <16 ms ≈ **0.15–0.4 s**.
- Object case, local: resolver + MAI-UI-2B point (~150–400 ms) + EdgeSAM/SAM 2.1-T (~50–150 ms) + shape (~5 ms) ≈ **0.3–0.8 s**.
- Cloud Gemini mask: ≈ **0.8–2 s**.

Speed-ups:
- Run the resolver on ASR partials and prefetch UIA and OCR for the focused window.
- Start drawing a coarse ellipse from the VLM box first, then morph it to the refined contour when the mask arrives. This is progressive refinement, which hides segmenter latency.
- Verify loop: crop the highlighted region and ask the VLM yes/no ("does this circle the peak?") only for chart and region primitives, where error rates are high per CS-Bench and ChartPoint.

### Gaps
- No primary source found describing how Google Gemini Live / Project Astra screen guidance, Apple Intelligence, Kimi, Clicky or OpenSky decide annotation shapes. OpenSky's repo was not inspected in this pass. Their shape logic is unknown here.
- No public source documents Skydive's annotation rendering internals. The press mentions only drawings and annotations.
- I found no source specifying potrace or Visvalingam use in any AI-annotation product. These are recommended techniques, not evidenced product choices.
