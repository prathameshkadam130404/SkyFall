//! Pure geometry for notes: font sizing, box shape, side-by-side placement, overlap avoidance.
//!
//! Text measurement is abstracted behind [`TextMeasure`] so the layout can be tested with a
//! deterministic fake; the live overlay plugs DirectWrite in.

use skyfall_proto::{NormRect, RectPx, NOTE_TEXT_MAX_CHARS};

/// Default font size as a fraction of the target monitor height.
pub(crate) const FONT_FRACTION_OF_MONITOR_H: f32 = 0.028;
/// Lower clamp of the default font size in DIPs.
pub(crate) const FONT_MIN_DIP: f32 = 14.0;
/// Upper clamp of the default font size in DIPs.
pub(crate) const FONT_MAX_DIP: f32 = 22.0;
/// Line height as a multiple of the font size.
pub(crate) const LINE_HEIGHT_FACTOR: f32 = 1.3;
/// Horizontal padding as a multiple of the line height.
pub(crate) const PAD_X_FACTOR: f32 = 0.5;
/// Vertical padding as a multiple of the line height.
pub(crate) const PAD_Y_FACTOR: f32 = 0.35;
/// Maximum note width as a fraction of the monitor width.
pub(crate) const MAX_WIDTH_FRACTION: f32 = 0.27;
/// Gap between target and note as a multiple of the line height.
pub(crate) const TARGET_GAP_FACTOR: f32 = 0.9;
/// Maximum number of wrapped lines shown (the tail of longer text is shown).
pub(crate) const MAX_VISIBLE_LINES: u32 = 12;
/// Maximum live notes; the oldest is dismissed first.
pub(crate) const MAX_LIVE_NOTES: usize = 6;
/// Cursor offset for notes without a target, in DIPs.
pub(crate) const CURSOR_OFFSET_DIP: f32 = 18.0;
/// Number of NBSP characters reserved after the last glyph for the streaming dot.
pub(crate) const DOT_RESERVE_CHARS: usize = 3;
/// Streaming dot diameter as a multiple of the line height.
pub(crate) const DOT_DIAMETER_FACTOR: f32 = 0.38;

/// Axis-aligned rectangle in physical pixels (`right`/`bottom` exclusive).
#[derive(Debug, Clone, Copy, PartialEq)]
pub(crate) struct FRect {
    pub(crate) left: f32,
    pub(crate) top: f32,
    pub(crate) right: f32,
    pub(crate) bottom: f32,
}

impl FRect {
    pub(crate) const fn new(left: f32, top: f32, right: f32, bottom: f32) -> Self {
        Self {
            left,
            top,
            right,
            bottom,
        }
    }

    pub(crate) fn from_xywh(x: f32, y: f32, w: f32, h: f32) -> Self {
        Self::new(x, y, x + w, y + h)
    }

    pub(crate) fn width(&self) -> f32 {
        self.right - self.left
    }

    pub(crate) fn height(&self) -> f32 {
        self.bottom - self.top
    }

    pub(crate) fn center(&self) -> (f32, f32) {
        (
            (self.left + self.right) / 2.0,
            (self.top + self.bottom) / 2.0,
        )
    }

    pub(crate) fn contains_rect(&self, other: &Self) -> bool {
        other.left >= self.left - 0.5
            && other.top >= self.top - 0.5
            && other.right <= self.right + 0.5
            && other.bottom <= self.bottom + 0.5
    }

    pub(crate) fn intersects(&self, other: &Self) -> bool {
        self.left < other.right
            && other.left < self.right
            && self.top < other.bottom
            && other.top < self.bottom
    }

    /// Round outwards into a [`RectPx`].
    pub(crate) fn to_px(self) -> RectPx {
        let l = self.left.floor() as i32;
        let t = self.top.floor() as i32;
        let r = self.right.ceil() as i32;
        let b = self.bottom.ceil() as i32;
        RectPx::new(l, t, r - l, b - t)
    }
}

/// Size metrics returned by a [`TextMeasure`] implementation.
#[derive(Debug, Clone, Copy, PartialEq)]
pub(crate) struct TextMetrics {
    /// Width of the widest laid-out line (without trailing whitespace) in px.
    pub(crate) width: f32,
    /// Number of laid-out lines.
    pub(crate) lines: u32,
}

/// Measures wrapped text. Implemented with DirectWrite at runtime and a fake in tests.
pub(crate) trait TextMeasure {
    /// Lay `text` out in a column at most `max_width` px wide, wrapping on word boundaries.
    fn measure(&mut self, text: &str, max_width: f32) -> TextMetrics;
}

/// Default note font size in physical pixels.
///
/// `2.8 %` of the monitor height, clamped to `14..=22` DIPs (times the DPI scale), then
/// multiplied by `font_scale` (clamped to `0.6..=2.5`; non-finite maps to `1.0`).
#[must_use]
pub(crate) fn note_font_px(monitor_height_px: f32, dpi: u32, font_scale: f32) -> f32 {
    let scale = dpi.max(1) as f32 / 96.0;
    let base = (monitor_height_px * FONT_FRACTION_OF_MONITOR_H)
        .clamp(FONT_MIN_DIP * scale, FONT_MAX_DIP * scale);
    base * skyfall_proto::clamp_panel_font_scale(font_scale)
}

/// Line height in px for a font size.
#[must_use]
pub(crate) fn line_height_px(font_px: f32) -> f32 {
    font_px * LINE_HEIGHT_FACTOR
}

/// Final geometry of one note box.
#[derive(Debug, Clone, Copy, PartialEq)]
pub(crate) struct NoteBox {
    pub(crate) width: f32,
    pub(crate) height: f32,
    pub(crate) pad_x: f32,
    pub(crate) pad_y: f32,
    pub(crate) radius: f32,
    pub(crate) line_height: f32,
    /// Total laid-out lines.
    pub(crate) total_lines: u32,
    /// Lines that fit in the box (`<= MAX_VISIBLE_LINES`).
    pub(crate) visible_lines: u32,
    /// Maximum width available to text inside the box.
    pub(crate) text_max_width: f32,
}

impl NoteBox {
    /// Vertical scroll (px) that hides the lines above the visible tail.
    #[must_use]
    pub(crate) fn scroll_y(&self) -> f32 {
        (self.total_lines - self.visible_lines) as f32 * self.line_height
    }
}

/// Clamp note text to [`NOTE_TEXT_MAX_CHARS`] characters.
#[must_use]
pub(crate) fn clamp_note_text(text: &str) -> String {
    text.chars().take(NOTE_TEXT_MAX_CHARS).collect()
}

/// Text used for layout when the streaming dot must be reserved after the last glyph.
#[must_use]
pub(crate) fn layout_text(text: &str, reserve_dot: bool) -> String {
    if reserve_dot {
        let mut s = String::with_capacity(text.len() + DOT_RESERVE_CHARS * 2);
        s.push_str(text);
        for _ in 0..DOT_RESERVE_CHARS {
            s.push('\u{00A0}');
        }
        s
    } else {
        text.to_owned()
    }
}

/// Compute the box for `text`: grows in width along line 1 up to the max width, then wraps.
pub(crate) fn layout_note(
    measure: &mut dyn TextMeasure,
    text: &str,
    font_px: f32,
    monitor_width_px: f32,
    reserve_dot: bool,
) -> NoteBox {
    let lh = line_height_px(font_px);
    let pad_x = PAD_X_FACTOR * lh;
    let pad_y = PAD_Y_FACTOR * lh;
    let max_w = (monitor_width_px * MAX_WIDTH_FRACTION).max(lh * 6.0);
    let text_max = (max_w - 2.0 * pad_x).max(lh);
    let laid = layout_text(text, reserve_dot);
    let m = measure.measure(&laid, text_max);
    let lines = m.lines.max(1);
    let visible = lines.min(MAX_VISIBLE_LINES);
    let text_w = m.width.clamp(0.0, text_max).max(lh * 0.5);
    let width = (text_w + 2.0 * pad_x).ceil();
    let height = (visible as f32 * lh + 2.0 * pad_y).ceil();
    let radius = if lines == 1 {
        height / 2.0
    } else {
        (height / 2.0).min(0.9 * lh)
    };
    NoteBox {
        width,
        height,
        pad_x,
        pad_y,
        radius,
        line_height: lh,
        total_lines: lines,
        visible_lines: visible,
        text_max_width: text_max,
    }
}

/// Which side of the target a note was placed on.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum Side {
    Right,
    Left,
    Below,
    Above,
}

/// Convert a normalized target into a physical rectangle on the virtual desktop.
#[must_use]
pub(crate) fn target_to_px(target: &NormRect, virtual_screen: RectPx) -> FRect {
    let (x0, y0) = virtual_screen.norm_to_px(target.x_norm, target.y_norm);
    let (x1, y1) = virtual_screen.norm_to_px(
        target.x_norm + target.w_norm.max(0.0),
        target.y_norm + target.h_norm.max(0.0),
    );
    FRect::new(
        x0 as f32,
        y0 as f32,
        (x1.max(x0)) as f32,
        (y1.max(y0)) as f32,
    )
}

fn clamp_into(x: f32, y: f32, w: f32, h: f32, work: &FRect) -> (f32, f32) {
    let max_x = (work.right - w).max(work.left);
    let max_y = (work.bottom - h).max(work.top);
    (x.clamp(work.left, max_x), y.clamp(work.top, max_y))
}

/// Shift `rect` downwards until it no longer overlaps any of `others`; returns `None` if the
/// shifted rectangle would leave `work`.
fn shift_down_clear(rect: FRect, others: &[FRect], gap: f32, work: &FRect) -> Option<FRect> {
    let mut r = rect;
    // Each iteration strictly increases `top`, and there are finitely many obstacles.
    for _ in 0..=others.len() {
        let Some(hit) = others.iter().find(|o| o.intersects(&r)) else {
            return work.contains_rect(&r).then_some(r);
        };
        let dy = hit.bottom - r.top + gap;
        r = FRect::new(r.left, r.top + dy, r.right, r.bottom + dy);
    }
    (!others.iter().any(|o| o.intersects(&r)) && work.contains_rect(&r)).then_some(r)
}

/// Placement result.
#[derive(Debug, Clone, Copy, PartialEq)]
pub(crate) struct Placement {
    pub(crate) rect: FRect,
    /// The side used (`None` when anchored at the cursor).
    pub(crate) side: Option<Side>,
}

/// Inputs shared by both placement modes.
#[derive(Debug, Clone, Copy)]
pub(crate) struct PlaceCtx<'a> {
    /// Work area of the monitor containing the target centre (or the cursor).
    pub(crate) work: FRect,
    /// Rectangles of other visible notes (and similar obstacles).
    pub(crate) others: &'a [FRect],
    pub(crate) line_height: f32,
    pub(crate) dpi: u32,
}

/// Place a note of `size` beside `target`: right, then left, then below, then above.
///
/// Overlaps with other notes are resolved by shifting the candidate down by (overlap + gap),
/// or moving on to the next side. If nothing fits cleanly the first side is clamped into the
/// work area and pushed below any overlapping note as far as the work area allows.
#[must_use]
pub(crate) fn place_beside_target(
    size: (f32, f32),
    target: &FRect,
    ctx: &PlaceCtx<'_>,
) -> Placement {
    let (w, h) = size;
    let gap = TARGET_GAP_FACTOR * ctx.line_height;
    let stack_gap = 0.4 * ctx.line_height;
    let (cx, cy) = target.center();
    let candidates = [
        (Side::Right, target.right + gap, cy - h / 2.0),
        (Side::Left, target.left - gap - w, cy - h / 2.0),
        (Side::Below, target.left, target.bottom + gap),
        (Side::Above, target.left, target.top - gap - h),
    ];
    let _ = cx;
    for (side, x, y) in candidates {
        let rect = FRect::from_xywh(x, y, w, h);
        if !ctx.work.contains_rect(&rect) {
            continue;
        }
        if let Some(r) = shift_down_clear(rect, ctx.others, stack_gap, &ctx.work) {
            return Placement {
                rect: r,
                side: Some(side),
            };
        }
    }
    // Nothing fits cleanly: clamp the preferred side into the work area, then push down.
    let (side, x, y) = candidates[0];
    let (x, y) = clamp_into(x, y, w, h, &ctx.work);
    let mut rect = FRect::from_xywh(x, y, w, h);
    for _ in 0..=ctx.others.len() {
        let Some(hit) = ctx.others.iter().find(|o| o.intersects(&rect)) else {
            break;
        };
        let dy = hit.bottom - rect.top + stack_gap;
        let (nx, ny) = clamp_into(rect.left, rect.top + dy, w, h, &ctx.work);
        let moved = FRect::from_xywh(nx, ny, w, h);
        if (moved.top - rect.top).abs() < 0.5 {
            break;
        }
        rect = moved;
    }
    Placement {
        rect,
        side: Some(side),
    }
}

/// Where a note is pinned. Updates keep the anchor; growth extends away from the fixed edges.
#[derive(Debug, Clone, Copy, PartialEq)]
pub(crate) struct Anchor {
    pub(crate) x: f32,
    pub(crate) y: f32,
    /// `true` pins the left edge at `x`; `false` pins the right edge at `x`.
    pub(crate) left_fixed: bool,
    /// `true` pins the top edge at `y`; `false` pins the bottom edge at `y`.
    pub(crate) top_fixed: bool,
}

impl Anchor {
    /// Anchor derived from a target-relative placement.
    #[must_use]
    pub(crate) fn from_placement(rect: &FRect, side: Option<Side>) -> Self {
        match side {
            Some(Side::Left) => Self {
                x: rect.right,
                y: rect.top,
                left_fixed: false,
                top_fixed: true,
            },
            Some(Side::Above) => Self {
                x: rect.left,
                y: rect.bottom,
                left_fixed: true,
                top_fixed: false,
            },
            _ => Self {
                x: rect.left,
                y: rect.top,
                left_fixed: true,
                top_fixed: true,
            },
        }
    }

    /// Anchor for a note placed beside the cursor (it grows away from the cursor).
    #[must_use]
    pub(crate) fn from_cursor_placement(rect: &FRect, cursor: (f32, f32)) -> Self {
        let left_fixed = rect.left >= cursor.0;
        let top_fixed = rect.top >= cursor.1;
        Self {
            x: if left_fixed { rect.left } else { rect.right },
            y: if top_fixed { rect.top } else { rect.bottom },
            left_fixed,
            top_fixed,
        }
    }

    /// Rectangle of a `w x h` box at this anchor, clamped into `work`.
    #[must_use]
    pub(crate) fn rect(&self, w: f32, h: f32, work: &FRect) -> FRect {
        let x = if self.left_fixed { self.x } else { self.x - w };
        let y = if self.top_fixed { self.y } else { self.y - h };
        let (x, y) = clamp_into(x, y, w, h, work);
        FRect::from_xywh(x, y, w, h)
    }
}

/// Font scale for a note: the note's own scale times the panel scale, clamped to `0.6..=2.5`.
#[must_use]
pub(crate) fn effective_font_scale(note_scale: f32, panel_scale: f32) -> f32 {
    skyfall_proto::clamp_panel_font_scale(
        skyfall_proto::clamp_panel_font_scale(note_scale)
            * skyfall_proto::clamp_panel_font_scale(panel_scale),
    )
}

/// Place a note beside the cursor (offset `+18, +18` DIPs, flipping left/up near the edges).
#[must_use]
pub(crate) fn place_at_cursor(
    size: (f32, f32),
    cursor: (f32, f32),
    ctx: &PlaceCtx<'_>,
) -> Placement {
    let (w, h) = size;
    let off = CURSOR_OFFSET_DIP * ctx.dpi.max(1) as f32 / 96.0;
    let mut x = cursor.0 + off;
    let mut y = cursor.1 + off;
    if x + w > ctx.work.right {
        x = cursor.0 - off - w;
    }
    if y + h > ctx.work.bottom {
        y = cursor.1 - off - h;
    }
    let (x, y) = clamp_into(x, y, w, h, &ctx.work);
    let rect = FRect::from_xywh(x, y, w, h);
    let stack_gap = 0.4 * ctx.line_height;
    let rect = shift_down_clear(rect, ctx.others, stack_gap, &ctx.work).unwrap_or(rect);
    Placement { rect, side: None }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Deterministic fake: every char is `char_w` wide, wrapping on spaces.
    struct FakeMeasure {
        char_w: f32,
    }

    impl TextMeasure for FakeMeasure {
        fn measure(&mut self, text: &str, max_width: f32) -> TextMetrics {
            let mut lines = 1u32;
            let mut cur = 0.0f32;
            let mut widest = 0.0f32;
            for (i, word) in text.split(' ').enumerate() {
                let ww = word.chars().count() as f32 * self.char_w;
                let space = if i == 0 { 0.0 } else { self.char_w };
                if cur > 0.0 && cur + space + ww > max_width {
                    lines += 1;
                    widest = widest.max(cur);
                    cur = ww;
                } else {
                    cur += space + ww;
                }
            }
            widest = widest.max(cur);
            TextMetrics {
                width: widest.min(max_width),
                lines,
            }
        }
    }

    fn work() -> FRect {
        FRect::new(0.0, 0.0, 1920.0, 1040.0)
    }

    #[test]
    fn font_is_2_8_percent_of_monitor_height_clamped_in_dips() {
        // 1080p @100 %: 30.24 px, clamped to 22 px.
        assert!((note_font_px(1080.0, 96, 1.0) - 22.0).abs() < 1e-3);
        // 500 px tall @100 %: 14 px (2.8 % = 14.0).
        assert!((note_font_px(500.0, 96, 1.0) - 14.0).abs() < 1e-3);
        // Tiny monitor: clamps up to 14 DIP.
        assert!((note_font_px(300.0, 96, 1.0) - 14.0).abs() < 1e-3);
        // 150 % DPI scales the clamp window: 14*1.5=21 .. 22*1.5=33.
        assert!((note_font_px(1200.0, 144, 1.0) - 33.0).abs() < 1e-3);
        assert!((note_font_px(300.0, 144, 1.0) - 21.0).abs() < 1e-3);
        // font_scale multiplies after the clamp and is itself clamped 0.6..2.5.
        assert!((note_font_px(1080.0, 96, 2.0) - 44.0).abs() < 1e-3);
        assert!((note_font_px(1080.0, 96, 9.0) - 55.0).abs() < 1e-3);
        assert!((note_font_px(1080.0, 96, 0.1) - 13.2).abs() < 1e-3);
        assert!((note_font_px(1080.0, 96, f32::NAN) - 22.0).abs() < 1e-3);
    }

    #[test]
    fn single_line_is_a_full_pill_with_specified_padding() {
        let mut m = FakeMeasure { char_w: 10.0 };
        let b = layout_note(&mut m, "Hello", 20.0, 1920.0, false);
        let lh = 26.0;
        assert_eq!(b.total_lines, 1);
        assert!((b.pad_x - 0.5 * lh).abs() < 1e-4);
        assert!((b.pad_y - 0.35 * lh).abs() < 1e-4);
        assert!((b.height - (lh + 2.0 * 0.35 * lh).ceil()).abs() < 1e-3);
        assert!(
            (b.radius - b.height / 2.0).abs() < 1e-3,
            "pill radius = h/2"
        );
        assert!((b.width - (50.0 + 2.0 * 0.5 * lh)).abs() <= 1.0);
    }

    #[test]
    fn wraps_at_27_percent_of_monitor_width_then_becomes_rounded_rect() {
        let mut m = FakeMeasure { char_w: 10.0 };
        let text = "alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu nu xi";
        let b = layout_note(&mut m, text, 20.0, 1000.0, false);
        let max_w = 270.0;
        assert!(b.width <= max_w + 1.0, "{} > {}", b.width, max_w);
        assert!(b.total_lines > 1);
        let lh = 26.0;
        assert!((b.radius - (b.height / 2.0).min(0.9 * lh)).abs() < 1e-3);
        assert!(b.radius < b.height / 2.0);
        assert!((b.height - (b.visible_lines as f32 * lh + 2.0 * 0.35 * lh).ceil()).abs() < 1e-3);
    }

    #[test]
    fn box_grows_in_width_before_adding_lines() {
        let mut m = FakeMeasure { char_w: 10.0 };
        let mut last_w = 0.0;
        for n in 1..=20 {
            let text = "x".repeat(n);
            let b = layout_note(&mut m, &text, 20.0, 1920.0, false);
            assert_eq!(b.total_lines, 1);
            assert!(b.width >= last_w);
            last_w = b.width;
        }
    }

    #[test]
    fn tail_of_very_long_text_is_shown_after_12_lines() {
        let mut m = FakeMeasure { char_w: 10.0 };
        let text = vec!["word"; 400].join(" ");
        let b = layout_note(&mut m, &text, 20.0, 1920.0, false);
        assert!(b.total_lines > 12);
        assert_eq!(b.visible_lines, 12);
        let lh = 26.0;
        assert!((b.scroll_y() - (b.total_lines - 12) as f32 * lh).abs() < 1e-3);
        assert!((b.height - (12.0 * lh + 2.0 * 0.35 * lh).ceil()).abs() < 1e-3);
    }

    #[test]
    fn dot_reserve_adds_non_breaking_spaces_and_widens_the_box() {
        let mut m = FakeMeasure { char_w: 10.0 };
        let plain = layout_note(&mut m, "Hi", 20.0, 1920.0, false);
        let dotted = layout_note(&mut m, "Hi", 20.0, 1920.0, true);
        assert!(dotted.width > plain.width);
        assert!(layout_text("Hi", true).ends_with("\u{00A0}\u{00A0}\u{00A0}"));
        assert_eq!(layout_text("Hi", false), "Hi");
    }

    #[test]
    fn text_is_clamped_to_the_protocol_limit() {
        let long = "a".repeat(NOTE_TEXT_MAX_CHARS + 500);
        assert_eq!(clamp_note_text(&long).chars().count(), NOTE_TEXT_MAX_CHARS);
        assert_eq!(clamp_note_text("short"), "short");
    }

    fn ctx(work: FRect, others: &[FRect]) -> PlaceCtx<'_> {
        PlaceCtx {
            work,
            others,
            line_height: 26.0,
            dpi: 96,
        }
    }

    #[test]
    fn prefers_right_of_target_centred_vertically_with_gap() {
        let target = FRect::new(400.0, 500.0, 600.0, 540.0);
        let p = place_beside_target((200.0, 50.0), &target, &ctx(work(), &[]));
        assert_eq!(p.side, Some(Side::Right));
        let gap = 0.9 * 26.0;
        assert!((p.rect.left - (600.0 + gap)).abs() < 1e-3);
        assert!((p.rect.center().1 - 520.0).abs() < 1e-3);
    }

    #[test]
    fn falls_back_left_then_below_then_above() {
        let w = work();
        // Right overflows the work area, left fits.
        let t_right = FRect::new(1500.0, 500.0, 1900.0, 540.0);
        let p = place_beside_target((200.0, 50.0), &t_right, &ctx(w, &[]));
        assert_eq!(p.side, Some(Side::Left));
        assert!((p.rect.right - (1500.0 - 0.9 * 26.0)).abs() < 1e-3);
        // A huge target spanning the width: only below fits.
        let t_wide = FRect::new(10.0, 100.0, 1910.0, 200.0);
        let p = place_beside_target((200.0, 50.0), &t_wide, &ctx(w, &[]));
        assert_eq!(p.side, Some(Side::Below));
        assert!((p.rect.left - 10.0).abs() < 1e-3);
        assert!((p.rect.top - (200.0 + 0.9 * 26.0)).abs() < 1e-3);
        // Same but at the bottom: below overflows, above fits.
        let t_bottom = FRect::new(10.0, 900.0, 1910.0, 1030.0);
        let p = place_beside_target((200.0, 50.0), &t_bottom, &ctx(w, &[]));
        assert_eq!(p.side, Some(Side::Above));
        assert!((p.rect.bottom - (900.0 - 0.9 * 26.0)).abs() < 1e-3);
    }

    #[test]
    fn clamps_into_the_work_area_when_nothing_fits() {
        let w = FRect::new(0.0, 0.0, 300.0, 200.0);
        let target = FRect::new(0.0, 0.0, 300.0, 200.0);
        let p = place_beside_target((250.0, 120.0), &target, &ctx(w, &[]));
        assert!(w.contains_rect(&p.rect));
    }

    #[test]
    fn negative_origin_secondary_monitor_is_clamped_to_its_own_work_area() {
        // Secondary monitor to the left of the primary: x in -1920..0.
        let work = FRect::new(-1920.0, 0.0, 0.0, 1040.0);
        // Target hugging the right edge of the secondary: right overflows into the primary, so
        // the note must go left and stay inside the secondary monitor.
        let target = FRect::new(-300.0, 400.0, -20.0, 440.0);
        let p = place_beside_target((240.0, 60.0), &target, &ctx(work, &[]));
        assert_eq!(p.side, Some(Side::Left));
        assert!(work.contains_rect(&p.rect));
        assert!(p.rect.right <= -300.0);
        // Target at the far left edge: right fits.
        let target = FRect::new(-1900.0, 400.0, -1700.0, 440.0);
        let p = place_beside_target((240.0, 60.0), &target, &ctx(work, &[]));
        assert_eq!(p.side, Some(Side::Right));
        assert!(p.rect.left > -1700.0);
        // Cursor notes clamp too.
        let p = place_at_cursor((240.0, 60.0), (-5.0, 1030.0), &ctx(work, &[]));
        assert!(work.contains_rect(&p.rect));
        assert!(p.rect.right <= -5.0 && p.rect.bottom <= 1030.0);
    }

    #[test]
    fn overlapping_notes_are_shifted_down_by_overlap_plus_gap() {
        let target = FRect::new(400.0, 500.0, 600.0, 540.0);
        let first = place_beside_target((200.0, 50.0), &target, &ctx(work(), &[]));
        let others = [first.rect];
        let second = place_beside_target((200.0, 50.0), &target, &ctx(work(), &others));
        assert_eq!(second.side, Some(Side::Right));
        assert!(!second.rect.intersects(&first.rect));
        let stack_gap = 0.4 * 26.0;
        assert!((second.rect.top - (first.rect.bottom + stack_gap)).abs() < 1e-3);
        assert!((second.rect.left - first.rect.left).abs() < 1e-3);
    }

    #[test]
    fn overlap_that_cannot_shift_picks_the_next_side() {
        // The work area ends right below the first note, so shifting down is impossible.
        let w = FRect::new(0.0, 0.0, 1000.0, 560.0);
        let target = FRect::new(400.0, 480.0, 500.0, 520.0);
        let blocker = FRect::new(520.0, 470.0, 760.0, 540.0);
        let p = place_beside_target((200.0, 50.0), &target, &ctx(w, &[blocker]));
        assert_eq!(p.side, Some(Side::Left));
    }

    #[test]
    fn cursor_note_offsets_flips_and_stacks() {
        let w = work();
        let p = place_at_cursor((200.0, 50.0), (100.0, 100.0), &ctx(w, &[]));
        assert!((p.rect.left - 118.0).abs() < 1e-3 && (p.rect.top - 118.0).abs() < 1e-3);
        assert_eq!(p.side, None);
        // Near the right edge: flips to the left of the cursor.
        let p = place_at_cursor((200.0, 50.0), (1900.0, 100.0), &ctx(w, &[]));
        assert!((p.rect.right - (1900.0 - 18.0)).abs() < 1e-3);
        // Near the bottom edge: flips above.
        let p = place_at_cursor((200.0, 50.0), (100.0, 1030.0), &ctx(w, &[]));
        assert!((p.rect.bottom - (1030.0 - 18.0)).abs() < 1e-3);
        // DPI scales the offset.
        let c = PlaceCtx {
            dpi: 192,
            ..ctx(w, &[])
        };
        let p = place_at_cursor((200.0, 50.0), (100.0, 100.0), &c);
        assert!((p.rect.left - 136.0).abs() < 1e-3);
        // Stacks below an existing note.
        let others = [FRect::from_xywh(118.0, 118.0, 200.0, 50.0)];
        let p = place_at_cursor((200.0, 50.0), (100.0, 100.0), &ctx(w, &others));
        assert!(!p.rect.intersects(&others[0]));
    }

    #[test]
    fn target_conversion_uses_the_virtual_desktop_with_negative_origin() {
        let vs = RectPx::new(-1920, -100, 3840, 1081);
        let t = NormRect {
            x_norm: 0.0,
            y_norm: 0.0,
            w_norm: 500.0,
            h_norm: 1000.0,
        };
        let r = target_to_px(&t, vs);
        assert!((r.left - (-1920.0)).abs() < 1e-3);
        assert!((r.top - (-100.0)).abs() < 1e-3);
        assert!(r.right.abs() <= 1.0);
        assert!((r.bottom - 980.0).abs() < 1e-3);
        // Degenerate negative extents never invert the rectangle.
        let bad = NormRect {
            x_norm: 900.0,
            y_norm: 900.0,
            w_norm: -50.0,
            h_norm: -50.0,
        };
        let r = target_to_px(&bad, vs);
        assert!(r.right >= r.left && r.bottom >= r.top);
    }

    #[test]
    fn anchors_keep_their_fixed_edges_while_the_box_grows() {
        let w = work();
        let right = Anchor::from_placement(
            &FRect::from_xywh(300.0, 200.0, 100.0, 40.0),
            Some(Side::Right),
        );
        let a = right.rect(100.0, 40.0, &w);
        let b = right.rect(180.0, 90.0, &w);
        assert!((a.left - b.left).abs() < 1e-3 && (a.top - b.top).abs() < 1e-3);
        let left = Anchor::from_placement(
            &FRect::from_xywh(300.0, 200.0, 100.0, 40.0),
            Some(Side::Left),
        );
        let a = left.rect(100.0, 40.0, &w);
        let b = left.rect(180.0, 90.0, &w);
        assert!((a.right - b.right).abs() < 1e-3 && (a.top - b.top).abs() < 1e-3);
        let above = Anchor::from_placement(
            &FRect::from_xywh(300.0, 200.0, 100.0, 40.0),
            Some(Side::Above),
        );
        let a = above.rect(100.0, 40.0, &w);
        let b = above.rect(180.0, 90.0, &w);
        assert!((a.bottom - b.bottom).abs() < 1e-3 && (a.left - b.left).abs() < 1e-3);
        // Growth past the work area is clamped back in.
        let edge = Anchor::from_placement(
            &FRect::from_xywh(1800.0, 200.0, 100.0, 40.0),
            Some(Side::Right),
        );
        assert!(w.contains_rect(&edge.rect(300.0, 40.0, &w)));
        // Cursor notes flipped left/up grow away from the cursor.
        let r = FRect::from_xywh(1682.0, 982.0, 200.0, 50.0);
        let c = Anchor::from_cursor_placement(&r, (1900.0, 1000.0));
        assert!(!c.left_fixed && !c.top_fixed);
        let grown = c.rect(260.0, 80.0, &w);
        assert!((grown.right - r.right).abs() < 1e-3 && (grown.bottom - r.bottom).abs() < 1e-3);
    }

    #[test]
    fn panel_font_scale_also_scales_notes() {
        assert!((effective_font_scale(1.0, 1.5) - 1.5).abs() < 1e-4);
        assert!((effective_font_scale(2.0, 2.0) - 2.5).abs() < 1e-4);
        assert!((effective_font_scale(f32::NAN, 1.0) - 1.0).abs() < 1e-4);
        assert!((effective_font_scale(0.6, 0.6) - 0.6).abs() < 1e-4);
    }

    #[test]
    fn rect_helpers_round_outwards() {
        let r = FRect::new(1.2, 2.7, 10.1, 20.0).to_px();
        assert_eq!((r.x, r.y, r.width, r.height), (1, 2, 10, 18));
        assert!(FRect::new(0.0, 0.0, 10.0, 10.0).intersects(&FRect::new(9.0, 9.0, 20.0, 20.0)));
        assert!(!FRect::new(0.0, 0.0, 10.0, 10.0).intersects(&FRect::new(10.0, 0.0, 20.0, 10.0)));
    }
}
