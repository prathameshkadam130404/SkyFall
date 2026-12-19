# SkyFall Engineering Rules (`D:\SKYFALL`)

1. **Strict `D:\` Drive Isolation:**
   - NEVER store source files, virtual environments, Cargo crates/targets, HuggingFace weights, caches, or temporary files on `C:\`.
   - Every build, lint, test, or Python execution MUST dot-source `D:\SKYFALL\scripts\env_d_drive.ps1` first.

2. **Absolute Code Completeness:**
   - Zero placeholders (`todo!()`, `unimplemented!()`, `// TODO`, `pass`, `...`).
   - Every `unsafe` Rust block MUST have an inline `// SAFETY:` comment proving pointer validity, thread affinity, and lifetime guarantees.
   - All Win32 handles and COM objects (`HDC`, `HBITMAP`, `HGDIOBJ`, `HHOOK`, `HWND`, `CoInitializeEx`) MUST be wrapped in RAII `Drop` guards.

3. **Multi-Monitor & High-DPI Correctness:**
   - Always normalize virtual desktop coordinates across `SM_XVIRTUALSCREEN..SM_XVIRTUALSCREEN + SM_CXVIRTUALSCREEN` (handles negative left/top coordinates on secondary displays).
   - Enable `DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2` at process entry.

4. **Safety First:**
   - Hardware hooks (`WH_MOUSE_LL` / `WH_KEYBOARD_LL`) MUST filter out injected events (`LLMHF_INJECTED` / `LLKHF_INJECTED`) so only physical human input triggers takeover or emergency kill (`Escape` × 2 within 1,000 ms).
   - Automated test suites MUST NEVER fire unprompted physical mouse clicks or destructive keyboard chords into the user's live desktop.

5. **Continuous Telemetry & Baseline QA Gate:**
   - Update `D:\SKYFALL\ops\tracker.py` at every task boundary, build/test failure, resolution, and plan adjustment.
   - Every phase milestone MUST pass `code-qa-verifier` review plus `cargo clippy -- -D warnings`, `cargo test`, `ruff check`, `mypy --strict`, and `pytest`.
