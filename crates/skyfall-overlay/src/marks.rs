//! Annotation marks (circle / box / arrow / label) in the Skydive style.
//!
//! Thin (2 DIP), anti-aliased strokes: a white core over a 1 DIP black outer outline so the
//! mark reads on any background. A colour that was explicitly provided (anything other than
//! "unset" `0x000000` and the legacy default accent `0x38BDF8`) is used for the core instead of
//! white. Labels use the note look (black pill, white text). Everything is drawn with Direct2D
//! into the annotation DIB; `alpha` carries the fade-in / fade-out opacity.

use skyfall_proto::{AnnotationItem, RectPx};

use crate::gdi::DibSurface;
use crate::gfx::{Canvas, Gfx, WEIGHT_REGULAR};
use crate::note_layout::{layout_note, line_height_px, NoteBox};

/// Fade-in duration of a mark set.
pub(crate) const FADE_IN_MS: u64 = 120;
/// Fade-out duration at TTL expiry.
pub(crate) const FADE_OUT_MS: u64 = 220;
/// Colour treated as "no explicit colour" (the legacy default accent).
const LEGACY_DEFAULT_RGB: u32 = 0x0038_BDF8;
/// Core stroke width in DIPs.
const CORE_DIP: f32 = 2.0;
/// Outer black outline thickness per side in DIPs.
const OUTLINE_DIP: f32 = 1.0;
const OUTLINE_ALPHA: f32 = 0.82;
const PILL_ALPHA: f32 = 0.92;
const LABEL_FONT_DIP: f32 = 16.0;

/// Core stroke colour for an item colour: white unless a colour was explicitly provided.
#[must_use]
pub(crate) fn core_color(rgb: u32) -> u32 {
    let rgb = rgb & 0x00FF_FFFF;
    if rgb == 0 || rgb == LEGACY_DEFAULT_RGB {
        0x00FF_FFFF
    } else {
        rgb
    }
}

/// Opacity of the mark set at `elapsed_ms` since it appeared and, once the TTL expired,
/// `dying_ms` since the fade-out began. Returns `(alpha, animating)`.
#[must_use]
pub(crate) fn fade_alpha(elapsed_ms: u64, dying_ms: Option<u64>) -> (f32, bool) {
    let fin = (elapsed_ms as f32 / FADE_IN_MS as f32).clamp(0.0, 1.0);
    let fin = 1.0 - (1.0 - fin).powi(3);
    match dying_ms {
        Some(d) => {
            let out = (d as f32 / FADE_OUT_MS as f32).clamp(0.0, 1.0);
            (fin * (1.0 - out), true)
        }
        None => (fin, elapsed_ms < FADE_IN_MS),
    }
}

/// Wings of an arrow head at `to` pointing away from `from`.
#[must_use]
pub(crate) fn arrow_head(
    from: (f32, f32),
    to: (f32, f32),
    head: f32,
    wing: f32,
) -> [(f32, f32); 2] {
    let dx = to.0 - from.0;
    let dy = to.1 - from.1;
    let len = dx.hypot(dy).max(1.0);
    let (ux, uy) = (dx / len, dy / len);
    let head = head.min(len * 0.45);
    [
        (to.0 - ux * head + uy * wing, to.1 - uy * head - ux * wing),
        (to.0 - ux * head - uy * wing, to.1 - uy * head + ux * wing),
    ]
}

/// Where the caption of a circle goes (below wide ellipses, right of narrow ones).
#[must_use]
pub(crate) fn circle_caption(cx: i32, cy: i32, rx: i32, rad: i32) -> (i32, i32) {
    if rx > 2 * rad {
        (cx - 85, cy + rad + 12)
    } else {
        (cx + rx + 12, cy - 16)
    }
}

#[cfg(test)]
fn union(rects: &[RectPx]) -> RectPx {
    let l = rects.iter().map(|r| r.x).min().unwrap_or(0);
    let t = rects.iter().map(|r| r.y).min().unwrap_or(0);
    let r = rects.iter().map(|r| r.x + r.width).max().unwrap_or(0);
    let b = rects.iter().map(|r| r.y + r.height).max().unwrap_or(0);
    RectPx::new(l, t, r - l, b - t)
}

struct Pen<'a> {
    canvas: &'a Canvas<'a>,
    scale: f32,
    alpha: f32,
    core: u32,
}

impl Pen<'_> {
    fn ellipse(&self, c: (f32, f32), r: (f32, f32)) {
        let s = self.scale;
        self.canvas.stroke_ellipse(
            c,
            r,
            (CORE_DIP + 2.0 * OUTLINE_DIP) * s,
            0,
            OUTLINE_ALPHA * self.alpha,
        );
        self.canvas
            .stroke_ellipse(c, r, CORE_DIP * s, self.core, self.alpha);
    }

    fn round_rect(&self, r: (f32, f32, f32, f32), radius: f32) {
        let s = self.scale;
        self.canvas.stroke_round_rect(
            r,
            radius,
            (CORE_DIP + 2.0 * OUTLINE_DIP) * s,
            0,
            OUTLINE_ALPHA * self.alpha,
        );
        self.canvas
            .stroke_round_rect(r, radius, CORE_DIP * s, self.core, self.alpha);
    }

    fn polyline(&self, pts: &[(f32, f32)]) {
        let s = self.scale;
        self.canvas.stroke_polyline(
            pts,
            (CORE_DIP + 2.0 * OUTLINE_DIP) * s,
            0,
            OUTLINE_ALPHA * self.alpha,
        );
        self.canvas
            .stroke_polyline(pts, CORE_DIP * s, self.core, self.alpha);
    }
}

/// Draw a note-style pill label with its top-left near `anchor` (local px). Returns the
/// screen rectangle it occupies.
#[allow(clippy::too_many_arguments)]
fn pill(
    gfx: &Gfx,
    canvas: &Canvas<'_>,
    surface_size: (i32, i32),
    origin: RectPx,
    anchor: (i32, i32),
    text: &str,
    font_scale: f32,
    scale: f32,
    alpha: f32,
    accent: Option<u32>,
) -> Option<RectPx> {
    let body = text.trim();
    if body.is_empty() {
        return None;
    }
    let font_px = LABEL_FONT_DIP * scale * skyfall_proto::clamp_panel_font_scale(font_scale);
    let lh = line_height_px(font_px);
    let mut measure = gfx.measurer(font_px, lh, WEIGHT_REGULAR);
    let b: NoteBox = layout_note(&mut measure, body, font_px, 1333.0 * scale, false);
    let x = (anchor.0 as f32).clamp(4.0, (surface_size.0 as f32 - b.width - 4.0).max(4.0));
    let y = (anchor.1 as f32).clamp(4.0, (surface_size.1 as f32 - b.height - 4.0).max(4.0));
    canvas.fill_round_rect(
        (x, y, x + b.width, y + b.height),
        b.radius,
        0,
        PILL_ALPHA * alpha,
    );
    if let Some(color) = accent {
        canvas.stroke_round_rect(
            (x + 0.75, y + 0.75, x + b.width - 0.75, y + b.height - 0.75),
            (b.radius - 0.75).max(1.0),
            1.5 * scale.max(1.0),
            color,
            alpha,
        );
    }
    if let Some(layout) = gfx.text_layout(body, font_px, lh, WEIGHT_REGULAR, b.text_max_width) {
        canvas.text(&layout, (x + b.pad_x, y + b.pad_y), 0x00FF_FFFF, alpha);
    }
    Some(RectPx::new(
        origin.x + x.floor() as i32,
        origin.y + y.floor() as i32,
        b.width.ceil() as i32,
        b.height.ceil() as i32,
    ))
}

/// Draw every mark except `skip` (the item currently replayed by the pen animation) into
/// `surface` (cleared first). Returns the screen-space bounding boxes of everything drawn.
pub(crate) fn draw_marks(
    gfx: &Gfx,
    surface: &DibSurface,
    items: &[AnnotationItem],
    skip: Option<usize>,
    vs: RectPx,
    dpi: u32,
    alpha: f32,
) -> Vec<RectPx> {
    let mut rects = Vec::new();
    let Some(canvas) = gfx.begin(surface) else {
        return rects;
    };
    let scale = dpi.max(48) as f32 / 96.0;
    let size = (surface.width, surface.height);
    let to_local = |xn: f64, yn: f64| -> (f32, f32) {
        let (px, py) = vs.norm_to_px(xn, yn);
        ((px - vs.x) as f32, (py - vs.y) as f32)
    };
    let to_screen = |l: f32, t: f32, r: f32, b: f32| {
        RectPx::new(
            vs.x + l.floor() as i32,
            vs.y + t.floor() as i32,
            (r.ceil() - l.floor()) as i32,
            (b.ceil() - t.floor()) as i32,
        )
    };
    for (index, item) in items.iter().enumerate() {
        if skip == Some(index) {
            continue;
        }
        match item {
            AnnotationItem::AssistantPointer { .. } | AnnotationItem::InkPath { .. } => {}
            AnnotationItem::CircleTarget {
                x_norm,
                y_norm,
                radius_px,
                radius_x_px,
                color_rgb,
                label,
            } => {
                let pen = Pen {
                    canvas: &canvas,
                    scale,
                    alpha,
                    core: core_color(*color_rgb),
                };
                let c = to_local(*x_norm, *y_norm);
                let ry = f32::from((*radius_px).clamp(16, 400));
                let rx = f32::from(radius_x_px.unwrap_or(*radius_px).clamp(16, 1000));
                pen.ellipse(c, (rx, ry));
                let pad = (CORE_DIP + 2.0 * OUTLINE_DIP) * scale;
                rects.push(to_screen(
                    c.0 - rx - pad,
                    c.1 - ry - pad,
                    c.0 + rx + pad,
                    c.1 + ry + pad,
                ));
                if let Some(text) = label {
                    let (ax, ay) = circle_caption(c.0 as i32, c.1 as i32, rx as i32, ry as i32);
                    let accent = (core_color(*color_rgb) != 0x00FF_FFFF).then_some(pen.core);
                    if let Some(r) = pill(
                        gfx,
                        &canvas,
                        size,
                        vs,
                        (ax, ay),
                        text,
                        1.0,
                        scale,
                        alpha,
                        accent,
                    ) {
                        rects.push(r);
                    }
                }
            }
            AnnotationItem::HighlightBox {
                x_norm,
                y_norm,
                w_norm,
                h_norm,
                color_rgb,
                label,
            } => {
                let pen = Pen {
                    canvas: &canvas,
                    scale,
                    alpha,
                    core: core_color(*color_rgb),
                };
                let (x0, y0) = to_local(*x_norm, *y_norm);
                let (x1, y1) = to_local(x_norm + w_norm, y_norm + h_norm);
                let rect = (x0, y0, x1.max(x0 + 16.0), y1.max(y0 + 16.0));
                pen.round_rect(rect, 8.0 * scale);
                let pad = (CORE_DIP + 2.0 * OUTLINE_DIP) * scale;
                rects.push(to_screen(
                    rect.0 - pad,
                    rect.1 - pad,
                    rect.2 + pad,
                    rect.3 + pad,
                ));
                if let Some(text) = label {
                    let accent = (core_color(*color_rgb) != 0x00FF_FFFF).then_some(pen.core);
                    let at = (x0 as i32, (y0 - 36.0 * scale) as i32);
                    if let Some(r) =
                        pill(gfx, &canvas, size, vs, at, text, 1.0, scale, alpha, accent)
                    {
                        rects.push(r);
                    }
                }
            }
            AnnotationItem::ArrowGuide {
                from_x_norm,
                from_y_norm,
                to_x_norm,
                to_y_norm,
                color_rgb,
            } => {
                let pen = Pen {
                    canvas: &canvas,
                    scale,
                    alpha,
                    core: core_color(*color_rgb),
                };
                let from = to_local(*from_x_norm, *from_y_norm);
                let to = to_local(*to_x_norm, *to_y_norm);
                let [w1, w2] = arrow_head(from, to, 16.0 * scale, 8.0 * scale);
                pen.polyline(&[from, to]);
                pen.polyline(&[w1, to, w2]);
                let pad = (CORE_DIP + 2.0 * OUTLINE_DIP) * scale;
                rects.push(to_screen(
                    from.0.min(to.0).min(w1.0).min(w2.0) - pad,
                    from.1.min(to.1).min(w1.1).min(w2.1) - pad,
                    from.0.max(to.0).max(w1.0).max(w2.0) + pad,
                    from.1.max(to.1).max(w1.1).max(w2.1) + pad,
                ));
            }
            AnnotationItem::FloatingLabel {
                font_scale,
                x_norm,
                y_norm,
                text,
                color_rgb,
            } => {
                let at = to_local(*x_norm, *y_norm);
                let core = core_color(*color_rgb);
                let accent = (core != 0x00FF_FFFF).then_some(core);
                if let Some(r) = pill(
                    gfx,
                    &canvas,
                    size,
                    vs,
                    (at.0 as i32, at.1 as i32),
                    text,
                    *font_scale,
                    scale,
                    alpha,
                    accent,
                ) {
                    rects.push(r);
                }
            }
        }
    }
    drop(canvas);
    rects
}

/// Bounding box of several rectangles (test helper).
#[cfg(test)]
#[must_use]
pub(crate) fn bounds(rects: &[RectPx]) -> Option<RectPx> {
    (!rects.is_empty()).then(|| union(rects))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn white_core_unless_a_colour_is_explicit() {
        assert_eq!(core_color(0), 0x00FF_FFFF);
        assert_eq!(core_color(0x0038_BDF8), 0x00FF_FFFF);
        assert_eq!(core_color(0xFF38_BDF8), 0x00FF_FFFF);
        assert_eq!(core_color(0x00F5_9E0B), 0x00F5_9E0B);
    }

    #[test]
    fn fade_in_120_ms_and_fade_out_220_ms() {
        let (a0, anim0) = fade_alpha(0, None);
        assert!(a0.abs() < 1e-4 && anim0);
        let (a_mid, _) = fade_alpha(60, None);
        assert!(a_mid > 0.5 && a_mid < 1.0);
        let (a1, anim1) = fade_alpha(120, None);
        assert!((a1 - 1.0).abs() < 1e-4 && !anim1);
        let (b0, d0) = fade_alpha(5_000, Some(0));
        assert!((b0 - 1.0).abs() < 1e-4 && d0);
        let (b1, _) = fade_alpha(5_000, Some(110));
        assert!(b1 > 0.0 && b1 < 1.0);
        let (b2, _) = fade_alpha(5_000, Some(220));
        assert!(b2.abs() < 1e-4);
    }

    #[test]
    fn arrow_head_wings_trail_behind_the_tip() {
        let [w1, w2] = arrow_head((0.0, 0.0), (100.0, 0.0), 16.0, 8.0);
        assert!((w1.0 - 84.0).abs() < 1e-3 && (w2.0 - 84.0).abs() < 1e-3);
        assert!((w1.1 + w2.1).abs() < 1e-3);
        assert!((w1.1.abs() - 8.0).abs() < 1e-3);
        // Short arrows shrink the head.
        let [s1, _] = arrow_head((0.0, 0.0), (10.0, 0.0), 16.0, 8.0);
        assert!((s1.0 - 5.5).abs() < 1e-3);
    }

    #[test]
    fn captions_sit_below_wide_and_right_of_round_circles() {
        assert_eq!(circle_caption(100, 100, 120, 40), (15, 152));
        assert_eq!(circle_caption(100, 100, 40, 40), (152, 84));
    }

    #[test]
    fn bounds_cover_all_rects_including_negative_origins() {
        assert!(bounds(&[]).is_none());
        let b = bounds(&[RectPx::new(-100, 10, 50, 20), RectPx::new(20, -5, 10, 10)]).unwrap();
        assert_eq!((b.x, b.y, b.width, b.height), (-100, -5, 130, 35));
    }
}
