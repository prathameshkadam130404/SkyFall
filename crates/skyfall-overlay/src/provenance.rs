//! Input provenance for overlay windows (`AGENTS.md` rule 4).
//!
//! The low-level hooks in `skyfall-input` drop `LLMHF_INJECTED` / `LLKHF_INJECTED` events before
//! they can trigger a takeover or kill. The overlay windows' own interactive surfaces apply the
//! same rule at the window level with `GetCurrentInputMessageSource`, which reports whether the
//! message being dispatched on this thread came from hardware or from `SendInput`-style
//! injection. Only [`IMO_HARDWARE`] is accepted, so `SkyFall`'s own synthetic clicks and keys can
//! never press the capsule, the panel's Stop button or submit text.

use windows::Win32::UI::Input::{
    GetCurrentInputMessageSource, IMO_HARDWARE, IMO_INJECTED, INPUT_MESSAGE_SOURCE,
};

/// Origin of the input message currently being dispatched on this thread.
#[must_use]
pub(crate) fn input_origin() -> INPUT_MESSAGE_SOURCE {
    let mut source = INPUT_MESSAGE_SOURCE::default();
    // SAFETY: Reads this GUI thread's current input-message metadata into a live local value;
    // the call has no other side effects and is only meaningful inside a window procedure.
    let _ = unsafe { GetCurrentInputMessageSource(&raw mut source) };
    source
}

/// `true` when the message being handled was produced by physical hardware.
#[must_use]
pub(crate) fn is_physical() -> bool {
    input_origin().originId == IMO_HARDWARE
}

/// `true` when the message being handled was injected by software.
#[must_use]
pub(crate) fn is_injected() -> bool {
    input_origin().originId == IMO_INJECTED
}
