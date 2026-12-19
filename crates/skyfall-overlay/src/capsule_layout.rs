//! Pure geometry, theming and hit-testing of the top-centre status capsule.

use skyfall_proto::{StatusPhase, CAPSULE_LABEL_MAX_CHARS};

use crate::anim::default_label;
use crate::note_layout::FRect;

/// Capsule height in DIPs.
pub(crate) const HEIGHT_DIP: f32 = 36.0;
/// Horizontal inner padding in DIPs.
pub(crate) const PAD_DIP: f32 = 7.0;
/// Orb diameter in DIPs.
pub(crate) const ORB_DIP: f32 = 22.0;
/// Stop button diameter in DIPs.
pub(crate) const STOP_DIP: f32 = 22.0;
/// Gap between orb / label / stop in DIPs.
pub(crate) const GAP_DIP: f32 = 8.0;
/// Label font size in DIPs.
pub(crate) const LABEL_FONT_DIP: f32 = 13.0;
/// Distance between the work-area top and the capsule in DIPs.
pub(crate) const TOP_MARGIN_DIP: f32 = 10.0;
/// Widest label in DIPs before it is ellipsized.
pub(crate) const MAX_LABEL_DIP: f32 = 420.0;
/// Gap between the capsule and the panel opened below it, in DIPs.
pub(crate) const PANEL_GAP_DIP: f32 = 8.0;

/// Light or dark capsule palette.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum Theme {
    Light,
    Dark,
}

/// Colours of one theme as `(rgb, alpha)` pairs.
#[derive(Debug, Clone, Copy, PartialEq)]
pub(crate) struct Palette {
    pub(crate) fill: (u32, f32),
    pub(crate) border: (u32, f32),
    pub(crate) text: u32,
    pub(crate) stop_fill: u32,
    pub(crate) stop_fill_hot: u32,
    pub(crate) stop_glyph: u32,
}

impl Theme {
    /// The frosted look: light translucent `#F2F2F2 @ 0.86` with dark text, or the dark
    /// variant `#2A2A2A @ 0.88` with light text.
    #[must_use]
    pub(crate) const fn palette(self) -> Palette {
        match self {
            Self::Light => Palette {
                fill: (0x00F2_F2F2, 0.86),
                border: (0x0000_0000, 0.10),
                text: 0x0018_181B,
                stop_fill: 0x0018_181B,
                stop_fill_hot: 0x0043_4348,
                stop_glyph: 0x00FF_FFFF,
            },
            Self::Dark => Palette {
                fill: (0x002A_2A2A, 0.88),
                border: (0x00FF_FFFF, 0.14),
                text: 0x00F4_F4F5,
                stop_fill: 0x000A_0A0A,
                stop_fill_hot: 0x0036_3638,
                stop_glyph: 0x00FF_FFFF,
            },
        }
    }

    /// Pick the theme from the system "apps use light theme" setting.
    #[must_use]
    pub(crate) const fn from_apps_use_light_theme(light: bool) -> Self {
        if light {
            Self::Light
        } else {
            Self::Dark
        }
    }
}

/// Capsule label to show: the brain's label, or the phase default when empty; clamped to
/// [`CAPSULE_LABEL_MAX_CHARS`] and with control characters flattened.
#[must_use]
pub(crate) fn effective_label(phase: StatusPhase, label: &str) -> String {
    let cleaned: String = label
        .chars()
        .map(|c| if c.is_control() { ' ' } else { c })
        .collect();
    let cleaned = cleaned.split_whitespace().collect::<Vec<_>>().join(" ");
    if cleaned.is_empty() {
        default_label(phase).to_owned()
    } else {
        cleaned.chars().take(CAPSULE_LABEL_MAX_CHARS).collect()
    }
}

/// Shorten `text` with an ellipsis so that `measure(result) <= max_width`.
#[must_use]
pub(crate) fn ellipsize(
    text: &str,
    max_width: f32,
    measure: &mut dyn FnMut(&str) -> f32,
) -> String {
    if measure(text) <= max_width {
        return text.to_owned();
    }
    let chars: Vec<char> = text.chars().collect();
    let (mut lo, mut hi) = (0usize, chars.len());
    // Largest prefix length whose "prefix + …" fits (monotonic in length).
    while lo < hi {
        let mid = (lo + hi).div_ceil(2);
        let candidate: String = chars[..mid].iter().collect::<String>() + "\u{2026}";
        if measure(&candidate) <= max_width {
            lo = mid;
        } else {
            hi = mid - 1;
        }
    }
    let kept: String = chars[..lo].iter().collect();
    format!("{}\u{2026}", kept.trim_end())
}

/// Capsule width in px for a label that is `label_w` px wide.
#[must_use]
pub(crate) fn capsule_width(label_w: f32, scale: f32) -> f32 {
    let s = scale;
    let label_part = if label_w > 0.0 {
        label_w + GAP_DIP * s
    } else {
        0.0
    };
    ((PAD_DIP + ORB_DIP + GAP_DIP + STOP_DIP + PAD_DIP) * s + label_part).ceil()
}

/// Positions of the capsule parts relative to the capsule's top-left corner.
#[derive(Debug, Clone, Copy, PartialEq)]
pub(crate) struct CapsuleGeom {
    pub(crate) width: f32,
    pub(crate) height: f32,
    pub(crate) orb_center: (f32, f32),
    pub(crate) orb_radius: f32,
    pub(crate) label: FRect,
    pub(crate) stop_center: (f32, f32),
    pub(crate) stop_radius: f32,
}

/// Lay the capsule parts out for a given (possibly mid-animation) `width`.
#[must_use]
pub(crate) fn geometry(width: f32, scale: f32) -> CapsuleGeom {
    let s = scale;
    let height = (HEIGHT_DIP * s).round();
    let pad = PAD_DIP * s;
    let orb_r = ORB_DIP * s / 2.0;
    let stop_r = STOP_DIP * s / 2.0;
    let orb_center = (pad + orb_r, height / 2.0);
    let stop_center = (width - pad - stop_r, height / 2.0);
    let label_left = orb_center.0 + orb_r + GAP_DIP * s;
    let label_right = stop_center.0 - stop_r - GAP_DIP * s;
    CapsuleGeom {
        width,
        height,
        orb_center,
        orb_radius: orb_r,
        label: FRect::new(label_left, 0.0, label_right.max(label_left), height),
        stop_center,
        stop_radius: stop_r,
    }
}

/// What the pointer is over inside the capsule.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum Hit {
    /// Outside the capsule.
    None,
    /// The orb or the label: toggles the typed-input panel.
    Toggle,
    /// The round Stop button.
    Stop,
}

/// Hit-test client coordinates against `g`.
#[must_use]
pub(crate) fn hit_test(g: &CapsuleGeom, x: f32, y: f32) -> Hit {
    if x < 0.0 || y < 0.0 || x >= g.width || y >= g.height {
        return Hit::None;
    }
    // The Stop target gets a slightly generous radius so it is easy to hit.
    let dx = x - g.stop_center.0;
    let dy = y - g.stop_center.1;
    let r = g.stop_radius + 3.0;
    if dx * dx + dy * dy <= r * r {
        Hit::Stop
    } else {
        Hit::Toggle
    }
}

/// Top-centre origin of a capsule of `width x height` on the primary monitor's work area.
#[must_use]
pub(crate) fn top_center_origin(work: &FRect, width: f32, scale: f32) -> (f32, f32) {
    let x = ((work.left + work.right - width) / 2.0).round();
    let y = (work.top + TOP_MARGIN_DIP * scale).round();
    (x, y)
}

/// Where the typed-input panel opens: directly below the capsule, centred, clamped to `work`.
#[must_use]
pub(crate) fn panel_origin_below(
    capsule: &FRect,
    panel_w: f32,
    panel_h: f32,
    scale: f32,
    work: &FRect,
) -> (f32, f32) {
    let cx = (capsule.left + capsule.right) / 2.0;
    let x = (cx - panel_w / 2.0).clamp(work.left, (work.right - panel_w).max(work.left));
    let y = (capsule.bottom + PANEL_GAP_DIP * scale)
        .min((work.bottom - panel_h).max(work.top))
        .max(work.top);
    (x.round(), y.round())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn width_grows_with_the_label_and_hit_zones_do_not_overlap() {
        let empty = capsule_width(0.0, 1.0);
        let short = capsule_width(50.0, 1.0);
        let long = capsule_width(200.0, 1.0);
        assert!(empty < short && short < long);
        assert!((long - short - 150.0).abs() <= 1.0);
        // 150 % DPI scales everything.
        assert!(capsule_width(75.0, 1.5) > capsule_width(50.0, 1.0));

        let g = geometry(short, 1.0);
        assert!((g.height - 36.0).abs() < 1e-3);
        assert!((g.orb_radius * 2.0 - 22.0).abs() < 1e-3);
        assert!((g.stop_radius * 2.0 - 22.0).abs() < 1e-3);
        assert!(g.orb_center.0 < g.label.left && g.label.right < g.stop_center.0);
        assert_eq!(hit_test(&g, g.orb_center.0, g.orb_center.1), Hit::Toggle);
        assert_eq!(
            hit_test(&g, (g.label.left + g.label.right) / 2.0, 18.0),
            Hit::Toggle
        );
        assert_eq!(hit_test(&g, g.stop_center.0, g.stop_center.1), Hit::Stop);
        assert_eq!(hit_test(&g, -1.0, 5.0), Hit::None);
        assert_eq!(hit_test(&g, g.width, 5.0), Hit::None);
        assert_eq!(hit_test(&g, 5.0, g.height + 1.0), Hit::None);
    }

    #[test]
    fn labels_default_per_phase_and_are_clamped_and_flattened() {
        assert_eq!(effective_label(StatusPhase::Listening, ""), "Listening");
        assert_eq!(effective_label(StatusPhase::Acting, "  \n "), "Working");
        assert_eq!(effective_label(StatusPhase::NeedsYou, ""), "Needs you");
        assert_eq!(effective_label(StatusPhase::Thinking, "a\nb\tc"), "a b c");
        let long = "x".repeat(CAPSULE_LABEL_MAX_CHARS + 30);
        assert_eq!(
            effective_label(StatusPhase::Acting, &long).chars().count(),
            CAPSULE_LABEL_MAX_CHARS
        );
    }

    #[test]
    fn ellipsize_fits_the_budget() {
        let mut measure = |s: &str| s.chars().count() as f32 * 10.0;
        assert_eq!(ellipsize("short", 100.0, &mut measure), "short");
        let out = ellipsize("this label is far too long", 100.0, &mut measure);
        assert!(out.ends_with('\u{2026}'));
        assert!(out.chars().count() as f32 * 10.0 <= 100.0);
        assert_eq!(ellipsize("abcdef", 5.0, &mut measure), "\u{2026}");
    }

    #[test]
    fn sits_at_top_centre_10_dips_below_the_work_area_top() {
        let work = FRect::new(0.0, 40.0, 1920.0, 1080.0);
        let (x, y) = top_center_origin(&work, 200.0, 1.0);
        assert!((x - 860.0).abs() < 1e-3 && (y - 50.0).abs() < 1e-3);
        let (x, y) = top_center_origin(&work, 201.0, 1.5);
        assert!((y - 55.0).abs() < 1e-3);
        assert!((x - 859.0).abs() <= 1.0);
        // Negative-origin primary-adjacent layouts keep the centre of the *primary* work area.
        let work = FRect::new(-1920.0, 0.0, 0.0, 1040.0);
        let (x, _) = top_center_origin(&work, 200.0, 1.0);
        assert!((x - (-1060.0)).abs() < 1e-3);
    }

    #[test]
    fn panel_opens_directly_below_the_capsule_and_stays_on_screen() {
        let work = FRect::new(0.0, 0.0, 1920.0, 1080.0);
        let capsule = FRect::from_xywh(860.0, 10.0, 200.0, 36.0);
        let (x, y) = panel_origin_below(&capsule, 352.0, 120.0, 1.0, &work);
        assert!((x - 784.0).abs() < 1e-3);
        assert!((y - (46.0 + 8.0)).abs() < 1e-3);
        // Narrow work area clamps horizontally.
        let narrow = FRect::new(0.0, 0.0, 300.0, 600.0);
        let (x, _) = panel_origin_below(&capsule, 352.0, 120.0, 1.0, &narrow);
        assert!(x >= 0.0);
        // Never below the bottom edge.
        let short = FRect::new(0.0, 0.0, 1920.0, 100.0);
        let (_, y) = panel_origin_below(&capsule, 352.0, 120.0, 1.0, &short);
        assert!((0.0..=100.0).contains(&y));
    }

    #[test]
    fn theme_palettes_match_the_spec() {
        let light = Theme::Light.palette();
        assert_eq!(light.fill, (0x00F2_F2F2, 0.86));
        let dark = Theme::Dark.palette();
        assert_eq!(dark.fill, (0x002A_2A2A, 0.88));
        assert_eq!(Theme::from_apps_use_light_theme(true), Theme::Light);
        assert_eq!(Theme::from_apps_use_light_theme(false), Theme::Dark);
    }
}
