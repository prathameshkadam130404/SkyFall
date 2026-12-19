//! Pure animation primitives and the per-note / capsule state machines.
//!
//! Nothing here touches Win32: every function takes an explicit `now_ms` (a monotonic clock
//! owned by the caller), so the whole module is unit-testable without sleeping.

use std::f32::consts::TAU;

/// Appear animation (fade + scale) duration.
pub(crate) const APPEAR_MS: u32 = 140;
/// Starting scale of the appear animation.
pub(crate) const APPEAR_SCALE_FROM: f32 = 0.96;
/// Box width/height easing duration on text updates.
pub(crate) const RESIZE_MS: u32 = 160;
/// Fade-out duration after the time-to-live expires.
pub(crate) const TTL_FADE_MS: u32 = 260;
/// Fade-out duration for an explicit dismiss.
pub(crate) const DISMISS_FADE_MS: u32 = 200;
/// Fade-out duration of the streaming dot once streaming ends.
pub(crate) const DOT_FADE_MS: u32 = 200;
/// Period of the streaming-dot opacity pulse.
pub(crate) const DOT_PULSE_MS: u32 = 900;
/// Pulse opacity range of the streaming dot.
pub(crate) const DOT_PULSE_MIN: f32 = 0.45;
/// Capsule width easing duration.
pub(crate) const CAPSULE_WIDTH_MS: u32 = 160;
/// Capsule orb colour cross-fade duration.
pub(crate) const ORB_FADE_MS: u32 = 200;
/// Capsule timer period during transitions (about 60 Hz).
pub(crate) const CAPSULE_FRAME_FAST_MS: u32 = 16;
/// Capsule timer period for the steady spinner and ripple (about 30 Hz).
pub(crate) const CAPSULE_FRAME_SPIN_MS: u32 = 33;
/// Capsule timer period for the steady breathing and amber pulses (about 15 Hz).
pub(crate) const CAPSULE_FRAME_PULSE_MS: u32 = 66;
/// Capsule fade-out duration when hidden.
pub(crate) const CAPSULE_HIDE_MS: u32 = 180;
/// Capsule fade-in duration when shown.
pub(crate) const CAPSULE_SHOW_MS: u32 = 140;

/// Cubic ease-out (`t` is clamped into `0..=1`).
#[must_use]
pub(crate) fn ease_out_cubic(t: f32) -> f32 {
    let t = if t.is_finite() {
        t.clamp(0.0, 1.0)
    } else {
        1.0
    };
    let inv = 1.0 - t;
    1.0 - inv * inv * inv
}

/// Linear interpolation.
#[must_use]
pub(crate) fn lerp(a: f32, b: f32, t: f32) -> f32 {
    a + (b - a) * t
}

/// Normalized progress of `[start, start + dur]` at `now` (`dur == 0` completes instantly).
#[must_use]
pub(crate) fn progress(now_ms: u64, start_ms: u64, dur_ms: u32) -> f32 {
    if dur_ms == 0 {
        return 1.0;
    }
    let elapsed = now_ms.saturating_sub(start_ms) as f32;
    (elapsed / dur_ms as f32).clamp(0.0, 1.0)
}

/// An eased scalar that can be retargeted mid-flight without a visual jump.
#[derive(Debug, Clone, Copy, PartialEq)]
pub(crate) struct Tween {
    from: f32,
    to: f32,
    start_ms: u64,
    dur_ms: u32,
}

impl Tween {
    /// A tween resting at `value`.
    #[must_use]
    pub(crate) const fn settled(value: f32) -> Self {
        Self {
            from: value,
            to: value,
            start_ms: 0,
            dur_ms: 0,
        }
    }

    /// Current eased value (ease-out-cubic).
    #[must_use]
    pub(crate) fn value(&self, now_ms: u64) -> f32 {
        lerp(
            self.from,
            self.to,
            ease_out_cubic(progress(now_ms, self.start_ms, self.dur_ms)),
        )
    }

    /// Retarget starting from the current value.
    pub(crate) fn retarget(&mut self, now_ms: u64, to: f32, dur_ms: u32) {
        if (to - self.to).abs() < f32::EPSILON && self.is_settled(now_ms) {
            return;
        }
        self.from = self.value(now_ms);
        self.to = to;
        self.start_ms = now_ms;
        self.dur_ms = dur_ms;
    }

    /// Jump to `value` with no animation.
    pub(crate) fn snap(&mut self, value: f32) {
        *self = Self::settled(value);
    }

    /// The value the tween is heading to.
    #[must_use]
    pub(crate) const fn target(&self) -> f32 {
        self.to
    }

    /// `true` once the animation reached its target.
    #[must_use]
    pub(crate) fn is_settled(&self, now_ms: u64) -> bool {
        progress(now_ms, self.start_ms, self.dur_ms) >= 1.0
    }
}

/// Opacity of the streaming dot's pulse at `now_ms` (`0.45..=1.0`, 900 ms period).
#[must_use]
pub(crate) fn dot_pulse(now_ms: u64) -> f32 {
    let phase = (now_ms % u64::from(DOT_PULSE_MS)) as f32 / DOT_PULSE_MS as f32;
    let wave = 0.5 + 0.5 * (phase * TAU).sin();
    lerp(DOT_PULSE_MIN, 1.0, wave)
}

/// Visual snapshot of one note at an instant.
#[derive(Debug, Clone, Copy, PartialEq)]
pub(crate) struct NoteFrame {
    /// Overall opacity multiplier (appear fade-in × fade-out).
    pub(crate) alpha: f32,
    /// Uniform scale around the box centre (`0.96..=1.0`).
    pub(crate) scale: f32,
    /// Eased box width in px.
    pub(crate) width: f32,
    /// Eased box height in px.
    pub(crate) height: f32,
    /// Streaming dot opacity (`0` = not drawn).
    pub(crate) dot_alpha: f32,
}

#[derive(Debug, Clone, Copy)]
struct FadeOut {
    start_ms: u64,
    dur_ms: u32,
}

/// Animation state of one note.
#[derive(Debug, Clone)]
pub(crate) struct NoteAnim {
    born_ms: u64,
    width: Tween,
    height: Tween,
    streaming: bool,
    ttl_ms: u32,
    /// When the time-to-live fade begins (set once streaming ends and `ttl_ms > 0`).
    ttl_deadline_ms: Option<u64>,
    fade_out: Option<FadeOut>,
    /// Dot opacity ramp (1 while streaming, easing to 0 afterwards).
    dot: Tween,
    dot_since_ms: u64,
    last_text_chars: usize,
}

impl NoteAnim {
    /// Create a note that appears now at its final size.
    #[must_use]
    pub(crate) fn new(
        now_ms: u64,
        size: (f32, f32),
        streaming: bool,
        ttl_ms: u32,
        text_chars: usize,
    ) -> Self {
        let mut anim = Self {
            born_ms: now_ms,
            width: Tween::settled(size.0),
            height: Tween::settled(size.1),
            streaming,
            ttl_ms,
            ttl_deadline_ms: None,
            fade_out: None,
            dot: Tween::settled(if streaming { 1.0 } else { 0.0 }),
            dot_since_ms: now_ms,
            last_text_chars: text_chars,
        };
        if !streaming && ttl_ms > 0 {
            anim.ttl_deadline_ms = Some(now_ms.saturating_add(u64::from(ttl_ms)));
        }
        anim
    }

    /// Apply a text/streaming update (the same `note_id` re-sent).
    ///
    /// While streaming the box never shrinks unless the text itself got shorter.
    pub(crate) fn update(
        &mut self,
        now_ms: u64,
        size: (f32, f32),
        streaming: bool,
        ttl_ms: u32,
        text_chars: usize,
    ) {
        // Re-sending a note revives it, even while it is fading out.
        self.fade_out = None;
        let shrank = text_chars < self.last_text_chars;
        self.last_text_chars = text_chars;
        let (mut w, mut h) = size;
        if streaming && !shrank {
            w = w.max(self.width.target());
            h = h.max(self.height.target());
        }
        self.resize(now_ms, (w, h));
        self.ttl_ms = ttl_ms;
        if streaming {
            self.ttl_deadline_ms = None;
            if !self.streaming {
                self.dot.retarget(now_ms, 1.0, DOT_FADE_MS);
                self.dot_since_ms = now_ms;
            }
        } else {
            if self.streaming {
                self.dot.retarget(now_ms, 0.0, DOT_FADE_MS);
                self.dot_since_ms = now_ms;
            }
            self.ttl_deadline_ms = (ttl_ms > 0).then(|| now_ms.saturating_add(u64::from(ttl_ms)));
        }
        self.streaming = streaming;
    }

    /// Ease the box to a new size (160 ms) without touching streaming/TTL state.
    pub(crate) fn resize(&mut self, now_ms: u64, size: (f32, f32)) {
        self.width.retarget(now_ms, size.0, RESIZE_MS);
        self.height.retarget(now_ms, size.1, RESIZE_MS);
    }

    /// Begin an explicit dismiss fade (200 ms).
    pub(crate) fn dismiss(&mut self, now_ms: u64) {
        if self.fade_out.is_none() {
            self.fade_out = Some(FadeOut {
                start_ms: now_ms,
                dur_ms: DISMISS_FADE_MS,
            });
        }
        self.ttl_deadline_ms = None;
    }

    /// Advance deadline-driven transitions (start the TTL fade when due).
    pub(crate) fn tick(&mut self, now_ms: u64) {
        if let Some(deadline) = self.ttl_deadline_ms {
            if now_ms >= deadline && self.fade_out.is_none() {
                self.fade_out = Some(FadeOut {
                    start_ms: deadline,
                    dur_ms: TTL_FADE_MS,
                });
                self.ttl_deadline_ms = None;
            }
        }
    }

    /// `true` while the layout must still reserve room for the streaming dot.
    #[must_use]
    pub(crate) fn dot_reserved(&self, now_ms: u64) -> bool {
        self.streaming || !self.dot.is_settled(now_ms) || self.dot.value(now_ms) > 0.0
    }

    /// Target size currently animated towards (test helper).
    #[cfg(test)]
    pub(crate) const fn target_size(&self) -> (f32, f32) {
        (self.width.target(), self.height.target())
    }

    /// `true` once the note has fully faded out and can be destroyed.
    #[must_use]
    pub(crate) fn is_dead(&self, now_ms: u64) -> bool {
        self.fade_out
            .is_some_and(|f| progress(now_ms, f.start_ms, f.dur_ms) >= 1.0)
    }

    /// `true` if a dismiss/TTL fade is running or pending to start.
    #[must_use]
    pub(crate) const fn is_fading(&self) -> bool {
        self.fade_out.is_some()
    }

    /// Whether a 60 Hz timer is required to keep this note correct.
    #[must_use]
    pub(crate) fn needs_frames(&self, now_ms: u64) -> bool {
        self.streaming
            || self.fade_out.is_some()
            || !self.width.is_settled(now_ms)
            || !self.height.is_settled(now_ms)
            || progress(now_ms, self.born_ms, APPEAR_MS) < 1.0
            || !self.dot.is_settled(now_ms)
    }

    /// Absolute time at which the next deadline-driven transition happens, if any.
    #[must_use]
    pub(crate) const fn next_deadline(&self) -> Option<u64> {
        self.ttl_deadline_ms
    }

    /// Evaluate the visual state at `now_ms`.
    #[must_use]
    pub(crate) fn frame(&self, now_ms: u64) -> NoteFrame {
        let appear = ease_out_cubic(progress(now_ms, self.born_ms, APPEAR_MS));
        let out = self.fade_out.map_or(1.0, |f| {
            1.0 - ease_out_cubic(progress(now_ms, f.start_ms, f.dur_ms))
        });
        let dot_ramp = self.dot.value(now_ms);
        let dot_alpha = if self.streaming {
            dot_pulse(now_ms) * dot_ramp.max(0.0)
        } else {
            // Fading out: freeze the pulse at its value when streaming ended.
            dot_pulse(self.dot_since_ms) * dot_ramp.max(0.0)
        };
        NoteFrame {
            alpha: appear * out,
            scale: lerp(APPEAR_SCALE_FROM, 1.0, appear),
            width: self.width.value(now_ms),
            height: self.height.value(now_ms),
            dot_alpha,
        }
    }
}

// ----------------------------------------------------------------------------------------------
// Capsule
// ----------------------------------------------------------------------------------------------

pub(crate) use skyfall_proto::StatusPhase;

/// Orb base colour per phase (`0xRRGGBB`).
#[must_use]
pub(crate) const fn phase_color(phase: StatusPhase) -> u32 {
    match phase {
        StatusPhase::Hidden
        | StatusPhase::Listening
        | StatusPhase::Thinking
        | StatusPhase::Acting => 0x004F_8CFF,
        StatusPhase::Looking => 0x0022_C3E6,
        StatusPhase::NeedsYou => 0x00F5_A524,
    }
}

/// Default capsule label for a phase when the brain sent an empty label.
#[must_use]
pub(crate) const fn default_label(phase: StatusPhase) -> &'static str {
    match phase {
        StatusPhase::Hidden => "",
        StatusPhase::Listening => "Listening",
        StatusPhase::Thinking => "Thinking",
        StatusPhase::Looking => "Looking",
        StatusPhase::Acting => "Working",
        StatusPhase::NeedsYou => "Needs you",
    }
}

/// Mix two `0xRRGGBB` colours (`t = 0` -> `a`, `t = 1` -> `b`) per channel.
#[must_use]
pub(crate) fn mix_rgb_f(a: u32, b: u32, t: f32) -> (f32, f32, f32) {
    let ch = |shift: u32| {
        let ca = ((a >> shift) & 0xFF) as f32;
        let cb = ((b >> shift) & 0xFF) as f32;
        lerp(ca, cb, t.clamp(0.0, 1.0)) / 255.0
    };
    (ch(16), ch(8), ch(0))
}

/// What the orb should look like at an instant.
#[derive(Debug, Clone, Copy, PartialEq)]
pub(crate) struct OrbFrame {
    /// Cross-faded colour, each channel `0..=1`.
    pub(crate) rgb: (f32, f32, f32),
    /// Body scale (`1.0` = full orb diameter).
    pub(crate) scale: f32,
    /// Body opacity (steady pulse for `needs_you`).
    pub(crate) alpha: f32,
    /// Start angle (radians) of the rotating highlight arc, if the phase has one.
    pub(crate) arc_angle: Option<f32>,
    /// Ripple ring `(radius as fraction of the orb radius, alpha)`, if active.
    pub(crate) ripple: Option<(f32, f32)>,
}

/// Capsule animation state: phase, label width, visibility and orb cross-fade.
#[derive(Debug, Clone)]
pub(crate) struct CapsuleAnim {
    phase: StatusPhase,
    phase_since_ms: u64,
    color_from: u32,
    color_to: u32,
    color_start_ms: u64,
    width: Tween,
    visibility: Tween,
}

impl Default for CapsuleAnim {
    fn default() -> Self {
        Self {
            phase: StatusPhase::Hidden,
            phase_since_ms: 0,
            color_from: phase_color(StatusPhase::Listening),
            color_to: phase_color(StatusPhase::Listening),
            color_start_ms: 0,
            width: Tween::settled(0.0),
            visibility: Tween::settled(0.0),
        }
    }
}

impl CapsuleAnim {
    /// Apply `SetStatusCapsule`: change phase and ease the width to `target_width`.
    pub(crate) fn set(&mut self, now_ms: u64, phase: StatusPhase, target_width: f32) {
        let was_hidden = self.phase == StatusPhase::Hidden && self.visibility.value(now_ms) <= 0.0;
        if phase == StatusPhase::Hidden {
            self.visibility.retarget(now_ms, 0.0, CAPSULE_HIDE_MS);
        } else {
            self.visibility.retarget(now_ms, 1.0, CAPSULE_SHOW_MS);
            if was_hidden || self.width.target() <= 0.0 {
                self.width.snap(target_width);
            } else {
                self.width.retarget(now_ms, target_width, CAPSULE_WIDTH_MS);
            }
            if phase != self.phase {
                let current = self.current_color(now_ms);
                self.color_from = current;
                self.color_to = phase_color(phase);
                self.color_start_ms = if was_hidden {
                    now_ms.saturating_sub(u64::from(ORB_FADE_MS))
                } else {
                    now_ms
                };
                self.phase_since_ms = now_ms;
            }
        }
        if phase != StatusPhase::Hidden || self.phase != StatusPhase::Hidden {
            self.phase = phase;
        }
    }

    fn current_color(&self, now_ms: u64) -> u32 {
        let t = ease_out_cubic(progress(now_ms, self.color_start_ms, ORB_FADE_MS));
        let (r, g, b) = mix_rgb_f(self.color_from, self.color_to, t);
        let q = |v: f32| (v * 255.0).round().clamp(0.0, 255.0) as u32;
        (q(r) << 16) | (q(g) << 8) | q(b)
    }

    /// Current phase.
    #[must_use]
    pub(crate) const fn phase(&self) -> StatusPhase {
        self.phase
    }

    /// Eased capsule width in px.
    #[must_use]
    pub(crate) fn width(&self, now_ms: u64) -> f32 {
        self.width.value(now_ms)
    }

    /// Overall opacity (fade-in / fade-out).
    #[must_use]
    pub(crate) fn opacity(&self, now_ms: u64) -> f32 {
        self.visibility.value(now_ms).clamp(0.0, 1.0)
    }

    /// `true` while the capsule is invisible and fully faded (window may be hidden).
    #[must_use]
    pub(crate) fn is_gone(&self, now_ms: u64) -> bool {
        self.phase == StatusPhase::Hidden
            && self.visibility.is_settled(now_ms)
            && self.opacity(now_ms) <= 0.0
    }

    /// Timer period for the next frame, or `None` when nothing moves.
    ///
    /// Transitions (fade, resize, colour change) run at 60 Hz. A steady phase only animates the
    /// orb, so it runs slower: 30 Hz for the spinner/ripple, 15 Hz for the slow pulses. The
    /// capsule stays up for the whole armed session, so this keeps its idle cost low.
    #[must_use]
    pub(crate) fn frame_interval_ms(&self, now_ms: u64) -> Option<u32> {
        let transitioning = !self.visibility.is_settled(now_ms)
            || !self.width.is_settled(now_ms)
            || (self.phase != StatusPhase::Hidden
                && progress(now_ms, self.color_start_ms, ORB_FADE_MS) < 1.0);
        if transitioning {
            return Some(CAPSULE_FRAME_FAST_MS);
        }
        match self.phase {
            StatusPhase::Hidden => None,
            StatusPhase::Thinking | StatusPhase::Looking | StatusPhase::Acting => {
                Some(CAPSULE_FRAME_SPIN_MS)
            }
            StatusPhase::Listening | StatusPhase::NeedsYou => Some(CAPSULE_FRAME_PULSE_MS),
        }
    }

    /// Orb visuals at `now_ms`.
    #[must_use]
    pub(crate) fn orb(&self, now_ms: u64) -> OrbFrame {
        let t_phase = now_ms.saturating_sub(self.phase_since_ms) as f32 / 1000.0;
        let fade = ease_out_cubic(progress(now_ms, self.color_start_ms, ORB_FADE_MS));
        let rgb = mix_rgb_f(self.color_from, self.color_to, fade);
        let wall = now_ms as f32 / 1000.0;
        let (scale, alpha, arc_angle, ripple) = match self.phase {
            StatusPhase::Listening => {
                // Breathing pulse, scale 0.9..1.0 with a 1.6 s period.
                let wave = 0.5 + 0.5 * (wall / 1.6 * TAU).sin();
                (lerp(0.9, 1.0, wave), 1.0, None, None)
            }
            StatusPhase::Thinking | StatusPhase::Looking => {
                // One revolution per second.
                (1.0, 1.0, Some((wall % 1.0) * TAU), None)
            }
            StatusPhase::Acting => {
                // A quick ripple every 1.2 s: ring grows 1.0 -> 1.9 radius while fading out.
                let cycle = (wall % 1.2) / 0.6;
                let ripple =
                    (cycle < 1.0).then(|| (lerp(1.0, 1.55, ease_out_cubic(cycle)), 1.0 - cycle));
                (1.0, 1.0, None, ripple)
            }
            StatusPhase::NeedsYou => {
                // Steady amber pulse (opacity), 1.2 s period.
                let wave = 0.5 + 0.5 * (wall / 1.2 * TAU).sin();
                (1.0, lerp(0.65, 1.0, wave), None, None)
            }
            StatusPhase::Hidden => (1.0, 1.0, None, None),
        };
        let _ = t_phase;
        OrbFrame {
            rgb,
            scale,
            alpha,
            arc_angle,
            ripple,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn near(a: f32, b: f32) -> bool {
        (a - b).abs() < 1e-4
    }

    #[test]
    fn easing_endpoints_and_monotonic() {
        assert!(near(ease_out_cubic(0.0), 0.0));
        assert!(near(ease_out_cubic(1.0), 1.0));
        assert!(near(ease_out_cubic(2.0), 1.0));
        assert!(near(ease_out_cubic(-1.0), 0.0));
        assert!(near(ease_out_cubic(f32::NAN), 1.0));
        let mut last = 0.0;
        for i in 0..=20 {
            let v = ease_out_cubic(i as f32 / 20.0);
            assert!(v >= last);
            last = v;
        }
        // Ease-out: more than half way at the half-time mark.
        assert!(ease_out_cubic(0.5) > 0.8);
    }

    #[test]
    fn tween_retargets_from_current_value_without_a_jump() {
        let mut t = Tween::settled(100.0);
        t.retarget(1_000, 200.0, 160);
        assert!(near(t.value(1_000), 100.0));
        let mid = t.value(1_080);
        assert!(mid > 100.0 && mid < 200.0);
        // Retarget half way: starts exactly from the mid value.
        t.retarget(1_080, 150.0, 160);
        assert!(near(t.value(1_080), mid));
        assert!(near(t.value(1_240), 150.0));
        assert!(t.is_settled(1_240));
    }

    #[test]
    fn note_appears_with_fade_and_scale_over_140_ms() {
        let n = NoteAnim::new(10_000, (200.0, 40.0), false, 0, 5);
        let f0 = n.frame(10_000);
        assert!(near(f0.alpha, 0.0));
        assert!(near(f0.scale, 0.96));
        let f1 = n.frame(10_070);
        assert!(f1.alpha > 0.5 && f1.alpha < 1.0);
        assert!(f1.scale > 0.96 && f1.scale < 1.0);
        let f2 = n.frame(10_140);
        assert!(near(f2.alpha, 1.0));
        assert!(near(f2.scale, 1.0));
        assert!(n.needs_frames(10_100));
        assert!(!n.needs_frames(10_141), "idle note must not request frames");
    }

    #[test]
    fn text_update_eases_box_over_160_ms() {
        let mut n = NoteAnim::new(0, (100.0, 30.0), false, 0, 3);
        n.update(1_000, (200.0, 60.0), false, 0, 10);
        assert!(near(n.frame(1_000).width, 100.0));
        let mid = n.frame(1_080);
        assert!(mid.width > 100.0 && mid.width < 200.0);
        assert!(mid.height > 30.0 && mid.height < 60.0);
        let end = n.frame(1_160);
        assert!(near(end.width, 200.0) && near(end.height, 60.0));
        assert!(n.needs_frames(1_100));
        assert!(!n.needs_frames(1_161));
    }

    #[test]
    fn streaming_never_shrinks_unless_text_shrank() {
        let mut n = NoteAnim::new(0, (300.0, 80.0), true, 0, 40);
        // Same/longer text re-measured smaller (e.g. a re-wrap): keep the larger box.
        n.update(500, (260.0, 60.0), true, 0, 41);
        assert!(near(n.target_size().0, 300.0) && near(n.target_size().1, 80.0));
        // The text really shrank: allowed.
        n.update(900, (120.0, 40.0), true, 0, 12);
        assert!(near(n.target_size().0, 120.0) && near(n.target_size().1, 40.0));
        // After streaming ends the box may shrink to the measured size.
        n.update(1_500, (260.0, 60.0), false, 0, 41);
        assert!(near(n.target_size().0, 260.0));
    }

    #[test]
    fn dot_pulses_in_range_while_streaming_and_fades_after() {
        let n = NoteAnim::new(0, (100.0, 30.0), true, 3_000, 4);
        for t in (0..2_000).step_by(37) {
            let f = n.frame(t);
            assert!(
                f.dot_alpha >= DOT_PULSE_MIN - 1e-4 && f.dot_alpha <= 1.0 + 1e-4,
                "{f:?}"
            );
        }
        assert!(near(dot_pulse(0), lerp(DOT_PULSE_MIN, 1.0, 0.5)));
        let mut n = n;
        n.update(2_000, (100.0, 30.0), false, 3_000, 4);
        assert!(n.frame(2_000).dot_alpha > 0.4);
        assert!(near(n.frame(2_200).dot_alpha, 0.0));
        assert!(n.dot_reserved(2_100));
        assert!(!n.dot_reserved(2_300));
    }

    #[test]
    fn ttl_fade_starts_after_streaming_stops_and_lasts_260_ms() {
        let mut n = NoteAnim::new(0, (100.0, 30.0), true, 2_000, 4);
        n.tick(5_000);
        assert!(!n.is_fading(), "streaming notes never fade");
        n.update(5_000, (100.0, 30.0), false, 2_000, 4);
        assert_eq!(n.next_deadline(), Some(7_000));
        n.tick(6_999);
        assert!(!n.is_fading());
        n.tick(7_000);
        assert!(n.is_fading());
        assert!(near(n.frame(7_000).alpha, 1.0));
        let mid = n.frame(7_130).alpha;
        assert!(mid > 0.0 && mid < 1.0);
        assert!(!n.is_dead(7_259));
        assert!(n.is_dead(7_260));
    }

    #[test]
    fn ttl_zero_stays_until_dismissed_and_dismiss_fades_in_200_ms() {
        let mut n = NoteAnim::new(0, (100.0, 30.0), false, 0, 4);
        n.tick(1_000_000);
        assert!(!n.is_fading() && n.next_deadline().is_none());
        n.dismiss(500);
        assert!(!n.is_dead(699));
        assert!(n.is_dead(700));
        assert!(near(n.frame(500).alpha, 1.0));
    }

    #[test]
    fn resending_a_fading_note_revives_it() {
        let mut n = NoteAnim::new(0, (100.0, 30.0), false, 0, 4);
        n.dismiss(1_000);
        assert!(n.is_fading());
        n.update(1_050, (100.0, 30.0), true, 0, 5);
        assert!(!n.is_fading());
    }

    #[test]
    fn capsule_phase_transitions_and_width_ease() {
        let mut c = CapsuleAnim::default();
        assert!(c.is_gone(0));
        c.set(1_000, StatusPhase::Listening, 150.0);
        // First show snaps the width.
        assert!(near(c.width(1_000), 150.0));
        assert!(c.opacity(1_000) < 0.01);
        assert!(near(c.opacity(1_140), 1.0));
        c.set(2_000, StatusPhase::Thinking, 220.0);
        assert!(near(c.width(2_000), 150.0));
        assert!(c.width(2_080) > 150.0 && c.width(2_080) < 220.0);
        assert!(near(c.width(2_160), 220.0));
        assert_eq!(c.phase(), StatusPhase::Thinking);
        // Colour cross-fade from blue to cyan over 200 ms.
        c.set(3_000, StatusPhase::Looking, 220.0);
        let start = c.orb(3_000).rgb;
        let end = c.orb(3_200).rgb;
        let (r, g, b) = mix_rgb_f(phase_color(StatusPhase::Looking), 0, 0.0);
        assert!(near(end.0, r) && near(end.1, g) && near(end.2, b));
        assert!(start.0 > end.0);
        // Hide fades over 180 ms.
        c.set(4_000, StatusPhase::Hidden, 220.0);
        assert!(c.opacity(4_000) > 0.99);
        assert!(!c.is_gone(4_100));
        assert!(c.is_gone(4_180));
        assert_eq!(c.frame_interval_ms(4_181), None);
    }

    #[test]
    fn orb_visuals_follow_the_phase_table() {
        let mut c = CapsuleAnim::default();
        c.set(0, StatusPhase::Listening, 150.0);
        for t in (0..3_200).step_by(100) {
            let o = c.orb(t);
            assert!(o.scale >= 0.9 - 1e-4 && o.scale <= 1.0 + 1e-4);
            assert!(o.arc_angle.is_none() && o.ripple.is_none());
        }
        c.set(10_000, StatusPhase::Thinking, 150.0);
        let a0 = c.orb(10_000).arc_angle.expect("thinking has an arc");
        let a1 = c.orb(10_500).arc_angle.expect("thinking has an arc");
        assert!(near((a1 - a0).abs(), std::f32::consts::PI));
        // One revolution per second: identical angle one second later.
        assert!(near(
            c.orb(10_000).arc_angle.unwrap(),
            c.orb(11_000).arc_angle.unwrap()
        ));
        c.set(20_000, StatusPhase::Looking, 150.0);
        assert!(c.orb(20_300).arc_angle.is_some());
        c.set(30_000, StatusPhase::Acting, 150.0);
        let early = c.orb(30_000); // wall % 1.2 == 0 -> ripple just started
        assert!(early.ripple.is_some() || c.orb(30_100).ripple.is_some());
        assert!(c.orb(30_000).arc_angle.is_none());
        c.set(40_000, StatusPhase::NeedsYou, 150.0);
        let amber = c.orb(40_000 + 400).rgb;
        let (r, _, _) = mix_rgb_f(0x00F5_A524, 0, 0.0);
        assert!(near(amber.0, r));
        let mut lo = f32::MAX;
        let mut hi = f32::MIN;
        for t in (40_400..42_000).step_by(20) {
            let a = c.orb(t).alpha;
            lo = lo.min(a);
            hi = hi.max(a);
        }
        assert!(lo < 0.75 && hi > 0.95);
    }

    #[test]
    fn steady_capsule_phases_throttle_the_frame_timer() {
        let mut a = CapsuleAnim::default();
        assert_eq!(a.frame_interval_ms(0), None);
        a.set(0, StatusPhase::Listening, 120.0);
        assert_eq!(a.frame_interval_ms(1), Some(CAPSULE_FRAME_FAST_MS));
        let later = 10_000;
        assert_eq!(a.frame_interval_ms(later), Some(CAPSULE_FRAME_PULSE_MS));
        a.set(later, StatusPhase::Thinking, 120.0);
        assert_eq!(
            a.frame_interval_ms(later + 5_000),
            Some(CAPSULE_FRAME_SPIN_MS)
        );
        a.set(later + 5_000, StatusPhase::Hidden, 120.0);
        assert_eq!(a.frame_interval_ms(later + 60_000), None);
    }
}
