//! Pure (window-free) layout math for the "`SkyTag`" conversation panel.
//!
//! Everything here is deterministic and unit-tested without creating any window:
//! DPI / font-scale pixel conversion, anchor placement inside a monitor work area,
//! greedy word wrapping with `max_lines` ellipsis truncation, the vertical panel
//! layout (header, bubbles, input row), and small colour helpers.

use skyfall_proto::{clamp_panel_font_scale, AgentRunState, PanelAnchor};

/// Baseline (96 DPI, `font_scale = 1.0`) body text height in pixels.
pub(crate) const BODY_FONT_DIP: f32 = 17.0;
/// Baseline tag / badge / button text height in pixels.
pub(crate) const TAG_FONT_DIP: f32 = 13.0;
/// Baseline panel width in DIPs at `font_scale = 1.0`.
pub(crate) const PANEL_WIDTH_DIP: f32 = 352.0;
/// Gap between the panel and the work-area edge it is anchored to, in DIPs.
pub(crate) const ANCHOR_MARGIN_DIP: f32 = 14.0;
/// Ellipsis appended to truncated lines.
pub(crate) const ELLIPSIS: &str = "\u{2026}";

/// Simple integer rectangle (`right`/`bottom` exclusive) in either screen or client pixels.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub(crate) struct PxRect {
    pub left: i32,
    pub top: i32,
    pub right: i32,
    pub bottom: i32,
}

impl PxRect {
    #[must_use]
    pub(crate) const fn new(left: i32, top: i32, right: i32, bottom: i32) -> Self {
        Self {
            left,
            top,
            right,
            bottom,
        }
    }

    #[must_use]
    pub(crate) const fn width(&self) -> i32 {
        self.right - self.left
    }

    #[must_use]
    pub(crate) const fn height(&self) -> i32 {
        self.bottom - self.top
    }

    #[must_use]
    pub(crate) const fn contains(&self, x: i32, y: i32) -> bool {
        x >= self.left && x < self.right && y >= self.top && y < self.bottom
    }
}

/// Convert a 96-DPI design value into device pixels for `dpi` (0 is treated as 96).
#[must_use]
pub(crate) fn dip_to_px(dip: f32, dpi: u32) -> i32 {
    let dpi = if dpi == 0 { 96 } else { dpi };
    let px = (dip * dpi as f32 / 96.0).round();
    if px.is_finite() {
        (px as i32).max(1)
    } else {
        1
    }
}

/// Font pixel height for a design size, the (re-clamped) user `font_scale`, and the window DPI.
#[must_use]
pub(crate) fn scaled_font_px(base_dip: f32, font_scale: f32, dpi: u32) -> i32 {
    dip_to_px(base_dip * clamp_panel_font_scale(font_scale), dpi)
}

/// Panel width for a font scale, clamped to the available work-area width minus margins.
///
/// Width grows sub-linearly with font scale so large text wraps more instead of
/// producing a panel that covers the whole screen.
#[must_use]
pub(crate) fn panel_width_px(font_scale: f32, dpi: u32, work_width: i32) -> i32 {
    let fs = clamp_panel_font_scale(font_scale);
    let wanted = dip_to_px(PANEL_WIDTH_DIP * (0.55 + 0.45 * fs), dpi);
    let margin = dip_to_px(ANCHOR_MARGIN_DIP, dpi);
    let cap = (work_width - 2 * margin).max(dip_to_px(200.0, dpi));
    wanted.min(cap).max(1)
}

/// Top-left screen position of a `w`×`h` panel anchored inside `work`.
///
/// The result is always clamped so the panel stays fully inside the work area when it
/// fits (when it is larger than the work area, it is pinned to the left/top edge).
#[must_use]
pub(crate) fn anchor_position(
    anchor: PanelAnchor,
    work: PxRect,
    w: i32,
    h: i32,
    margin: i32,
) -> (i32, i32) {
    let center_x = work.left + (work.width() - w) / 2;
    let left_x = work.left + margin;
    let right_x = work.right - margin - w;
    let top_y = work.top + margin;
    let bottom_y = work.bottom - margin - h;
    let (x, y) = match anchor {
        PanelAnchor::TopCenter => (center_x, top_y),
        PanelAnchor::TopLeft => (left_x, top_y),
        PanelAnchor::TopRight => (right_x, top_y),
        PanelAnchor::BottomCenter => (center_x, bottom_y),
        PanelAnchor::BottomLeft => (left_x, bottom_y),
        PanelAnchor::BottomRight => (right_x, bottom_y),
    };
    clamp_into_work(x, y, w, h, work)
}

/// Clamp a `w`×`h` rectangle at `(x, y)` so it lies inside `work` (left/top win on overflow).
#[must_use]
pub(crate) fn clamp_into_work(x: i32, y: i32, w: i32, h: i32, work: PxRect) -> (i32, i32) {
    let max_x = (work.right - w).max(work.left);
    let max_y = (work.bottom - h).max(work.top);
    (x.clamp(work.left, max_x), y.clamp(work.top, max_y))
}

/// Truncate `line` (trailing whitespace removed) and append `…` so the result fits `max_w`.
pub(crate) fn ellipsize(line: &str, max_w: i32, measure: &mut dyn FnMut(&str) -> i32) -> String {
    let mut base: String = line.trim_end().to_owned();
    loop {
        let candidate = format!("{base}{ELLIPSIS}");
        if base.is_empty() || measure(&candidate) <= max_w {
            return candidate;
        }
        base.pop();
        let trimmed_len = base.trim_end().len();
        base.truncate(trimmed_len);
    }
}

/// Split a single word that is wider than `max_w` into chunks that each fit.
fn hard_break(word: &str, max_w: i32, measure: &mut dyn FnMut(&str) -> i32) -> Vec<String> {
    let mut chunks = Vec::new();
    let mut cur = String::new();
    for ch in word.chars() {
        let mut next = cur.clone();
        next.push(ch);
        if !cur.is_empty() && measure(&next) > max_w {
            chunks.push(std::mem::take(&mut cur));
            cur.push(ch);
        } else {
            cur = next;
        }
    }
    if !cur.is_empty() {
        chunks.push(cur);
    }
    chunks
}

/// Greedy word-wrap `text` into lines no wider than `max_w`, keeping at most `max_lines`.
///
/// Explicit newlines start new lines. Words longer than a line are hard-broken.
/// When more than `max_lines` lines would be produced, the last kept line is ellipsized.
/// `max_lines == 0` is treated as 1. Returns an empty vector for blank text.
pub(crate) fn wrap_text(
    text: &str,
    max_w: i32,
    max_lines: usize,
    measure: &mut dyn FnMut(&str) -> i32,
) -> Vec<String> {
    let max_lines = max_lines.max(1);
    let max_w = max_w.max(1);
    let mut lines: Vec<String> = Vec::new();
    let mut overflow = false;

    'paragraphs: for paragraph in text.trim().lines() {
        let mut cur = String::new();
        for word in paragraph.split_whitespace() {
            let candidate = if cur.is_empty() {
                word.to_owned()
            } else {
                format!("{cur} {word}")
            };
            if measure(&candidate) <= max_w {
                cur = candidate;
                continue;
            }
            if !cur.is_empty() {
                lines.push(std::mem::take(&mut cur));
                if lines.len() > max_lines {
                    overflow = true;
                    break 'paragraphs;
                }
            }
            if measure(word) <= max_w {
                word.clone_into(&mut cur);
            } else {
                let mut chunks = hard_break(word, max_w, measure);
                cur = chunks.pop().unwrap_or_default();
                lines.extend(chunks);
                if lines.len() > max_lines {
                    overflow = true;
                    break 'paragraphs;
                }
            }
        }
        if !cur.is_empty() {
            lines.push(cur);
        }
        if lines.len() > max_lines {
            overflow = true;
            break;
        }
    }

    if overflow || lines.len() > max_lines {
        lines.truncate(max_lines);
        if let Some(last) = lines.last_mut() {
            *last = ellipsize(last, max_w, measure);
        }
    }
    lines
}

/// Pixel metrics that drive [`compute_panel_layout`] (all already DPI/font scaled).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) struct LayoutMetrics {
    /// Total panel width.
    pub width: i32,
    /// Outer padding and bubble inner padding.
    pub pad: i32,
    /// Vertical gap between stacked sections.
    pub gap: i32,
    /// Line height of the body font.
    pub body_line_h: i32,
    /// Line height of the tag/badge font.
    pub tag_line_h: i32,
    /// Width of the "Stop" button.
    pub stop_w: i32,
    /// Width of the "Clear marks" button.
    pub clear_w: i32,
}

/// Placement of one transcript bubble.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) struct BubbleLayout {
    /// Outer card rectangle.
    pub card: PxRect,
    /// Body text area (first line top-left; one body line per wrapped line).
    pub text: PxRect,
    /// Number of wrapped lines drawn.
    pub lines: usize,
}

/// Full client-area layout of the panel.
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub(crate) struct PanelLayout {
    pub width: i32,
    pub height: i32,
    /// Drag handle / HUD header row.
    pub header: PxRect,
    /// Bubbles that fit (in order); bubbles that do not fit are dropped.
    pub bubbles: Vec<BubbleLayout>,
    /// Painted field frame around the edit control.
    pub field: PxRect,
    /// Edit child window rectangle.
    pub edit: PxRect,
    /// Stop button rectangle.
    pub stop: PxRect,
    /// Clear-marks button rectangle.
    pub clear: PxRect,
}

/// Inner text width available to bubble body text for a panel of `m.width`.
#[must_use]
pub(crate) const fn bubble_text_width(m: &LayoutMetrics) -> i32 {
    let w = m.width - 4 * m.pad;
    if w < 1 {
        1
    } else {
        w
    }
}

/// Lay the panel out top-to-bottom: header, bubbles (`bubble_lines[i]` wrapped lines each,
/// zero-line bubbles skipped), then the input row. Total height never exceeds `max_height`
/// unless the fixed header + input row alone are taller; bubbles that would not fit are dropped.
#[must_use]
pub(crate) fn compute_panel_layout(
    m: &LayoutMetrics,
    bubble_lines: &[usize],
    max_height: i32,
) -> PanelLayout {
    let pad = m.pad.max(1);
    let gap = m.gap.max(0);
    let width = m.width.max(1);
    let header_h = m.tag_line_h.max(m.body_line_h) + pad / 2;
    let header = PxRect::new(0, 0, width, header_h + pad / 2);
    let field_h = m.body_line_h + pad;
    let input_block = gap + field_h + pad;

    let mut y = header.bottom + gap;
    let mut bubbles = Vec::new();
    for &n in bubble_lines {
        if n == 0 {
            continue;
        }
        let n_i = i32::try_from(n).unwrap_or(i32::MAX / 4);
        let card_h = pad + n_i.saturating_mul(m.body_line_h);
        if y + card_h + input_block > max_height {
            break;
        }
        let card = PxRect::new(pad, y, width - pad, y + card_h);
        let text = PxRect::new(
            card.left + pad,
            card.top + pad / 2,
            card.right - pad,
            card.top + pad / 2 + n_i.saturating_mul(m.body_line_h),
        );
        bubbles.push(BubbleLayout {
            card,
            text,
            lines: n,
        });
        y = card.bottom + gap;
    }
    if bubbles.is_empty() {
        y = header.bottom;
    } else {
        y -= gap;
    }

    let row_top = y + gap;
    let clear = PxRect::new(
        width - pad - m.clear_w,
        row_top,
        width - pad,
        row_top + field_h,
    );
    let stop = PxRect::new(
        clear.left - gap - m.stop_w,
        row_top,
        clear.left - gap,
        row_top + field_h,
    );
    let field = PxRect::new(
        pad,
        row_top,
        (stop.left - gap).max(pad + 1),
        row_top + field_h,
    );
    let inset = (pad / 2).max(1);
    let edit_top = field.top + (field_h - m.body_line_h) / 2;
    let edit = PxRect::new(
        field.left + inset,
        edit_top,
        (field.right - inset).max(field.left + inset + 1),
        edit_top + m.body_line_h,
    );
    let height = field.bottom + pad;
    PanelLayout {
        width,
        height,
        header,
        bubbles,
        field,
        edit,
        stop,
        clear,
    }
}

/// Linear blend of two `0xRRGGBB` colours; `t = 0` → `a`, `t = 1` → `b`.
#[must_use]
pub(crate) fn mix_rgb(a: u32, b: u32, t: f32) -> u32 {
    let t = if t.is_finite() {
        t.clamp(0.0, 1.0)
    } else {
        0.0
    };
    let chan = |shift: u32| -> u32 {
        let ca = ((a >> shift) & 0xFF) as f32;
        let cb = ((b >> shift) & 0xFF) as f32;
        ((ca + (cb - ca) * t).round() as u32).min(255) << shift
    };
    chan(16) | chan(8) | chan(0)
}

/// Rec. 601 luma (0..=255) of a `0xRRGGBB` colour.
#[must_use]
pub(crate) fn luma(rgb: u32) -> u32 {
    let r = (rgb >> 16) & 0xFF;
    let g = (rgb >> 8) & 0xFF;
    let b = rgb & 0xFF;
    (r * 299 + g * 587 + b * 114) / 1000
}

/// Black or white, whichever reads better on `bg`.
#[must_use]
pub(crate) fn readable_text_on(bg: u32) -> u32 {
    if luma(bg) > 150 {
        0x0011_1827
    } else {
        0x00FF_FFFF
    }
}

/// Accent colour for the HUD status dot and border.
#[must_use]
pub(crate) const fn accent_for_state(state: AgentRunState) -> u32 {
    match state {
        AgentRunState::Idle => 0x0038_BDF8,
        AgentRunState::Listening => 0x0022_C55E,
        AgentRunState::Acting => 0x00F5_9E0B,
        AgentRunState::PausedByHuman => 0x00A8_55F7,
        AgentRunState::EmergencyKilled => 0x00EF_4444,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Monospace fake: every char is 10 px wide.
    fn mono(s: &str) -> i32 {
        i32::try_from(s.chars().count()).unwrap_or(i32::MAX) * 10
    }

    const WORK: PxRect = PxRect::new(0, 0, 1920, 1040);

    #[test]
    fn dip_and_font_scaling() {
        assert_eq!(dip_to_px(17.0, 96), 17);
        assert_eq!(dip_to_px(17.0, 0), 17);
        assert_eq!(dip_to_px(17.0, 144), 26);
        assert_eq!(scaled_font_px(BODY_FONT_DIP, 2.0, 96), 34);
        // Out-of-range and non-finite font scales are clamped / defaulted.
        assert_eq!(scaled_font_px(BODY_FONT_DIP, 9.0, 96), 43);
        assert_eq!(scaled_font_px(BODY_FONT_DIP, 0.1, 96), 10);
        assert_eq!(scaled_font_px(BODY_FONT_DIP, f32::NAN, 96), 17);
        assert_eq!(scaled_font_px(BODY_FONT_DIP, f32::INFINITY, 192), 34);
    }

    #[test]
    fn panel_width_respects_work_area() {
        assert_eq!(panel_width_px(1.0, 96, 1920), 352);
        assert!(panel_width_px(2.5, 96, 1920) > 352);
        // Narrow monitor: width capped to work width minus both margins.
        assert_eq!(panel_width_px(2.5, 96, 500), 500 - 28);
    }

    #[test]
    fn anchor_placement_all_corners() {
        let (w, h, m) = (400, 200, 10);
        assert_eq!(
            anchor_position(PanelAnchor::TopCenter, WORK, w, h, m),
            (760, 10)
        );
        assert_eq!(
            anchor_position(PanelAnchor::TopLeft, WORK, w, h, m),
            (10, 10)
        );
        assert_eq!(
            anchor_position(PanelAnchor::TopRight, WORK, w, h, m),
            (1510, 10)
        );
        assert_eq!(
            anchor_position(PanelAnchor::BottomCenter, WORK, w, h, m),
            (760, 830)
        );
        assert_eq!(
            anchor_position(PanelAnchor::BottomLeft, WORK, w, h, m),
            (10, 830)
        );
        assert_eq!(
            anchor_position(PanelAnchor::BottomRight, WORK, w, h, m),
            (1510, 830)
        );
    }

    #[test]
    fn anchor_placement_on_negative_secondary_monitor() {
        // Secondary monitor left of and above the primary.
        let work = PxRect::new(-1280, -200, 0, 824);
        assert_eq!(
            anchor_position(PanelAnchor::TopCenter, work, 400, 100, 10),
            (-840, -190)
        );
        assert_eq!(
            anchor_position(PanelAnchor::BottomRight, work, 400, 100, 10),
            (-410, 714)
        );
    }

    #[test]
    fn anchor_placement_clamps_oversized_panel() {
        let small = PxRect::new(100, 50, 400, 250);
        assert_eq!(
            anchor_position(PanelAnchor::BottomRight, small, 600, 500, 10),
            (100, 50)
        );
        assert_eq!(clamp_into_work(5000, -5000, 100, 100, WORK), (1820, 0));
    }

    #[test]
    fn wrap_basic_and_newlines() {
        let lines = wrap_text("hello world foo bar", 100, 12, &mut mono);
        assert_eq!(lines, vec!["hello", "world foo", "bar"]);
        let lines = wrap_text("a b\nc", 1000, 12, &mut mono);
        assert_eq!(lines, vec!["a b", "c"]);
        assert!(wrap_text("   \n  ", 100, 3, &mut mono).is_empty());
    }

    #[test]
    fn wrap_hard_breaks_long_words() {
        let lines = wrap_text("abcdefghijkl", 50, 12, &mut mono);
        assert_eq!(lines, vec!["abcde", "fghij", "kl"]);
        for l in &lines {
            assert!(mono(l) <= 50);
        }
    }

    #[test]
    fn wrap_truncates_to_max_lines_with_ellipsis() {
        let text = "one two three four five six seven eight nine ten";
        let lines = wrap_text(text, 100, 2, &mut mono);
        assert_eq!(lines.len(), 2);
        assert_eq!(lines[0], "one two");
        assert!(lines[1].ends_with(ELLIPSIS));
        assert!(mono(&lines[1]) <= 100);
        // max_lines 0 behaves like 1.
        let one = wrap_text(text, 100, 0, &mut mono);
        assert_eq!(one.len(), 1);
        assert!(one[0].ends_with(ELLIPSIS));
        // Exactly fitting text is not ellipsized.
        let exact = wrap_text("one two three", 100, 2, &mut mono);
        assert_eq!(exact, vec!["one two", "three"]);
    }

    #[test]
    fn wrap_truncation_from_hard_broken_word() {
        let lines = wrap_text(&"x".repeat(100), 50, 3, &mut mono);
        assert_eq!(lines.len(), 3);
        assert!(lines[2].ends_with(ELLIPSIS));
        assert!(mono(&lines[2]) <= 50);
    }

    #[test]
    fn ellipsize_fits_width() {
        let s = ellipsize("abcdefghij", 50, &mut mono);
        assert_eq!(s, "abcd\u{2026}");
        assert_eq!(ellipsize("ab  ", 10, &mut mono), ELLIPSIS);
    }

    fn metrics() -> LayoutMetrics {
        LayoutMetrics {
            width: 440,
            pad: 10,
            gap: 6,
            body_line_h: 20,
            tag_line_h: 16,
            stop_w: 60,
            clear_w: 100,
        }
    }

    #[test]
    fn layout_without_bubbles() {
        let m = metrics();
        let l = compute_panel_layout(&m, &[], 1000);
        assert_eq!(l.width, 440);
        assert!(l.bubbles.is_empty());
        assert!(l.field.top > l.header.bottom);
        assert_eq!(l.clear.right, 430);
        assert!(l.stop.right < l.clear.left);
        assert!(l.field.right < l.stop.left);
        assert!(l.field.contains(l.edit.left, l.edit.top));
        assert_eq!(l.height, l.field.bottom + 10);
    }

    #[test]
    fn layout_stacks_bubbles_and_skips_empty() {
        let m = metrics();
        let l = compute_panel_layout(&m, &[2, 0, 3], 1000);
        assert_eq!(l.bubbles.len(), 2);
        assert_eq!(l.bubbles[0].lines, 2);
        assert_eq!(l.bubbles[1].lines, 3);
        assert_eq!(l.bubbles[0].text.height(), 40);
        assert_eq!(l.bubbles[1].text.height(), 60);
        assert!(l.bubbles[1].card.top > l.bubbles[0].card.bottom);
        assert!(l.field.top > l.bubbles[1].card.bottom);
        assert!(l.bubbles[0]
            .card
            .contains(l.bubbles[0].text.left, l.bubbles[0].text.top));
        assert!(l.bubbles[1].text.bottom <= l.bubbles[1].card.bottom);
    }

    #[test]
    fn layout_drops_bubbles_that_do_not_fit() {
        let m = metrics();
        let l = compute_panel_layout(&m, &[3, 12, 12], 260);
        assert_eq!(l.bubbles.len(), 1);
        assert!(l.height <= 260);
        let none = compute_panel_layout(&m, &[12], 120);
        assert!(none.bubbles.is_empty());
    }

    #[test]
    fn colour_helpers() {
        assert_eq!(mix_rgb(0x0000_0000, 0x00FF_FFFF, 0.0), 0);
        assert_eq!(mix_rgb(0x0000_0000, 0x00FF_FFFF, 1.0), 0x00FF_FFFF);
        assert_eq!(mix_rgb(0x0000_0000, 0x00FF_FFFF, 0.5), 0x0080_8080);
        assert_eq!(mix_rgb(0x0012_3456, 0x00FF_FFFF, f32::NAN), 0x0012_3456);
        assert_eq!(readable_text_on(0x00FF_FFFF), 0x0011_1827);
        assert_eq!(readable_text_on(0x000D_1321), 0x00FF_FFFF);
        assert_eq!(
            accent_for_state(AgentRunState::EmergencyKilled),
            0x00EF_4444
        );
    }

    #[test]
    fn rect_helpers() {
        let r = PxRect::new(10, 20, 30, 60);
        assert_eq!((r.width(), r.height()), (20, 40));
        assert!(r.contains(10, 20));
        assert!(!r.contains(30, 20));
    }
}
