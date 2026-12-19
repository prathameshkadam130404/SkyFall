---
name: baseline-code-qa
description: >-
  Baseline continuous code review checklist for SkyFall Rust Win32 crates and
  Python async modules. Used by the code-qa-verifier subagent at every phase gate.
---

# SkyFall Baseline Code QA Checklist

## 1. D:\ Drive Isolation & Security Audit
- Scan all Rust, Python, TOML, and PowerShell files for any hardcoded `C:\` write paths, `C:\Users`, `C:\Temp`, or unredirected cache directories.
- Confirm `ops/runtime_token` is never logged or committed (`.gitignore` excludes it) and IPC binds strictly to `127.0.0.1` with constant-time token comparison.

## 2. Rust Win32 & Systems Safety Audit
- Every `unsafe` block MUST have a clear `// SAFETY:` justification.
- Zero leaked Win32 GDI/Kernel/User/COM resources: verify `Drop` implementations on `HDC`, `HBITMAP`, `HGDIOBJ`, `HHOOK`, `HWND`, and `CoInitializeEx` guards.
- Low-level hook callbacks (`WH_MOUSE_LL`, `WH_KEYBOARD_LL`) must never block, allocate heavily, or acquire mutexes; check `LLMHF_INJECTED` and `LLKHF_INJECTED`.
- Verify negative multi-monitor coordinates (`SM_XVIRTUALSCREEN < 0` or `SM_YVIRTUALSCREEN < 0`) do not underflow unsigned types or misalign `SendInput` / overlay rendering.
- Zero `unwrap()` / `expect()` in production runtime paths (allowed only in `#[cfg(test)]` tests); zero `todo!()` / `unimplemented!()`.

## 3. Cross-Language Protocol & Python Strictness
- Verify exact field names, integer widths, enum tags, and MessagePack binary compatibility between `crates/skyfall-proto/src/lib.rs` and `python/skyfall_brain/proto.py`.
- Verify strict Python typing (`mypy --strict`), zero `Any` leaks in public APIs, `ruff` compliance, and complete docstrings.
- Confirm automated tests NEVER dispatch physical `SendInput` clicks into the user's live desktop.
