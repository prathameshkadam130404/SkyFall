//! Pure-Rust premultiplied BGRA alpha compositing, SDF glass panels,
//! thick contrast-halo arrows, and hand-sketched circles for `skyfall-overlay`.

#![allow(
    clippy::cast_possible_truncation,
    clippy::cast_sign_loss,
    clippy::cast_precision_loss
)]

#[inline]
#[must_use]
pub const fn unpack_rgb(rgb: u32) -> (u8, u8, u8) {
    (
        ((rgb >> 16) & 0xFF) as u8,
        ((rgb >> 8) & 0xFF) as u8,
        (rgb & 0xFF) as u8,
    )
}

#[inline]
#[must_use]
pub fn clean_bubble_text(opt: Option<String>) -> Option<String> {
    opt.and_then(|s| {
        let trimmed = s.trim();
        if trimmed.is_empty() {
            None
        } else {
            Some(trimmed.to_owned())
        }
    })
}

#[inline]
#[must_use]
pub fn truncate_chars(text: &str, max_chars: usize) -> String {
    let trimmed = text.trim();
    if trimmed.chars().count() <= max_chars {
        return trimmed.to_owned();
    }
    let prefix: String = trimmed.chars().take(max_chars.saturating_sub(1)).collect();
    format!("{prefix}…")
}

#[inline]
#[must_use]
pub fn smoothstep(edge0: f32, edge1: f32, x: f32) -> f32 {
    if (edge1 - edge0).abs() < 1e-6 {
        return if x >= edge1 { 1.0 } else { 0.0 };
    }
    let t = ((x - edge0) / (edge1 - edge0)).clamp(0.0, 1.0);
    t * t * (3.0 - 2.0 * t)
}

/// Premultiplied `src_over` alpha blend onto little-endian `0xAARRGGBB` pixel.
#[inline]
pub fn blend_premul(dst: &mut u32, src_r: u8, src_g: u8, src_b: u8, src_a: u8) {
    if src_a == 0 {
        return;
    }
    let a = u32::from(src_a);
    let sr = (u32::from(src_r) * a + 127) / 255;
    let sg = (u32::from(src_g) * a + 127) / 255;
    let sb = (u32::from(src_b) * a + 127) / 255;

    if src_a == 255 {
        *dst = (255u32 << 24) | (sr << 16) | (sg << 8) | sb;
        return;
    }

    let d = *dst;
    let da = (d >> 24) & 0xFF;
    let dr = (d >> 16) & 0xFF;
    let dg = (d >> 8) & 0xFF;
    let db = d & 0xFF;
    let inv = 255 - a;

    let out_a = (a + (da * inv + 127) / 255).min(255);
    let out_r = (sr + (dr * inv + 127) / 255).min(out_a);
    let out_g = (sg + (dg * inv + 127) / 255).min(out_a);
    let out_b = (sb + (db * inv + 127) / 255).min(out_a);
    *dst = (out_a << 24) | (out_r << 16) | (out_g << 8) | out_b;
}

/// Shared stroke styling parameters for anti-aliased rings and segments.
#[derive(Clone, Copy)]
pub struct StrokeStyle {
    pub thickness: f32,
    pub rgb: u32,
    pub alpha: u8,
}

/// Draw a solid anti-aliased circle stroke (`thickness` px).
pub fn draw_aa_ring(
    buf: &mut [u32],
    cw: i32,
    ch: i32,
    center: (f32, f32),
    radius: f32,
    stroke: &StrokeStyle,
) {
    let (cx, cy) = center;
    let pad = (radius + stroke.thickness + 3.0).ceil() as i32;
    let x0 = ((cx as i32) - pad).clamp(0, cw);
    let y0 = ((cy as i32) - pad).clamp(0, ch);
    let x1 = ((cx as i32) + pad + 1).clamp(0, cw);
    let y1 = ((cy as i32) + pad + 1).clamp(0, ch);
    let (r, g, b) = unpack_rgb(stroke.rgb);
    let half_t = stroke.thickness * 0.5;

    for py in y0..y1 {
        let row = (py as usize) * (cw as usize);
        let dy = (py as f32) + 0.5 - cy;
        for px in x0..x1 {
            let dx = (px as f32) + 0.5 - cx;
            let dist = (dx.hypot(dy) - radius).abs();
            if dist < half_t + 1.1 {
                let cov = 1.0 - smoothstep(half_t - 0.5, half_t + 1.0, dist);
                let pa = ((f32::from(stroke.alpha)) * cov).round() as u8;
                if pa > 0 {
                    blend_premul(&mut buf[row + (px as usize)], r, g, b, pa);
                }
            }
        }
    }
}

/// Draw a thick anti-aliased line segment (`thickness` px) with rounded endcaps.
pub fn draw_aa_segment(
    buf: &mut [u32],
    cw: i32,
    ch: i32,
    p0: (f32, f32),
    p1: (f32, f32),
    stroke: &StrokeStyle,
) {
    let half_t = stroke.thickness * 0.5;
    let pad = half_t + 2.5;
    let x0 = (p0.0.min(p1.0) - pad).floor() as i32;
    let y0 = (p0.1.min(p1.1) - pad).floor() as i32;
    let x1 = (p0.0.max(p1.0) + pad).ceil() as i32;
    let y1 = (p0.1.max(p1.1) + pad).ceil() as i32;
    let min_x = x0.clamp(0, cw);
    let min_y = y0.clamp(0, ch);
    let max_x = x1.clamp(0, cw);
    let max_y = y1.clamp(0, ch);

    let delta_horiz = p1.0 - p0.0;
    let delta_vert = p1.1 - p0.1;
    let ab_len2 = (delta_horiz * delta_horiz + delta_vert * delta_vert).max(1e-4);
    let (red, grn, blu) = unpack_rgb(stroke.rgb);

    for py in min_y..max_y {
        let row = (py as usize) * (cw as usize);
        let fy = (py as f32) + 0.5;
        for px in min_x..max_x {
            let fx = (px as f32) + 0.5;
            let proj_t =
                (((fx - p0.0) * delta_horiz + (fy - p0.1) * delta_vert) / ab_len2).clamp(0.0, 1.0);
            let qx = p0.0 + delta_horiz * proj_t;
            let qy = p0.1 + delta_vert * proj_t;
            let dist = (fx - qx).hypot(fy - qy);
            if dist < half_t + 1.0 {
                let cov = 1.0 - smoothstep(half_t - 0.5, half_t + 1.0, dist);
                let pa = ((f32::from(stroke.alpha)) * cov).round() as u8;
                if pa > 0 {
                    blend_premul(&mut buf[row + (px as usize)], red, grn, blu, pa);
                }
            }
        }
    }
}

/// Independent, tip-anchored pointer. All motion stays on the overlay thread.
type Flight = ((i32, i32), (i32, i32), std::time::Instant);

#[derive(Default)]
pub(crate) struct PointerMotion {
    flight: Option<Flight>,
}

impl PointerMotion {
    pub(crate) fn sample(
        &mut self,
        target: Option<(i32, i32)>,
        now: std::time::Instant,
        offset: i32,
    ) -> Option<((i32, i32), bool)> {
        let Some(goal) = target else {
            self.flight = None;
            return None;
        };
        let at = |(a, b, start): Flight| {
            let t = smoothstep(
                0.,
                0.165,
                now.saturating_duration_since(start).as_secs_f32(),
            );
            let mix = |x: i32, y: i32| (x as f32 + (y - x) as f32 * t).round() as i32;
            ((mix(a.0, b.0), mix(a.1, b.1)), t < 1.)
        };
        let flight = match self.flight {
            Some(f) if f.1 == goal => f,
            Some(f) => (at(f).0, goal, now),
            None => ((goal.0 + offset, goal.1 + offset), goal, now),
        };
        self.flight = Some(flight);
        Some(at(flight))
    }
}

/// Signed distance to the broad, rounded arrowhead, symmetric about the diagonal.
/// Render in DIPs, with a white keyline for dark content and a short soft shadow.
pub(crate) fn draw_pointer(buf: &mut [u32], width: i32, height: i32, tip: (i32, i32), dpi: u32) {
    let scale = (dpi as f32 / 96.).clamp(1., 5.);
    let distance = |x: f32, y: f32| {
        let (u, v) = (x.max(y), x.min(y));
        let edge = |a: f32, b: f32, c: f32, d: f32| {
            let (dx, dy) = (c - a, d - b);
            let t = (((u - a) * dx + (v - b) * dy) / (dx * dx + dy * dy)).clamp(0., 1.);
            (u - a - t * dx).hypot(v - b - t * dy)
        };
        let dist = edge(1.6, 1.6, 18., 6.5).min(edge(18., 6.5, 10., 10.));
        let inside = (v - 1.6) * 16.4 >= (u - 1.6) * 4.9 && (v - 6.5) * 8. <= (18. - u) * 3.5;
        (if inside { -dist } else { dist }) - 1.45
    };
    let margin = (6. * scale) as i32;
    let extent = (27. * scale) as i32;
    for y in (tip.1 - margin).max(0)..(tip.1 + extent).min(height) {
        for x in (tip.0 - margin).max(0)..(tip.0 + extent).min(width) {
            let dest = &mut buf[(y * width + x) as usize];
            let (u, v) = (
                ((x - tip.0) as f32 + 0.5) / scale,
                ((y - tip.1) as f32 + 0.5) / scale,
            );
            let d = distance(u, v);
            let aa = |r: f32| ((0.5 + (r - d) * scale).clamp(0., 1.) * 255.) as u8;
            blend_premul(
                dest,
                0,
                0,
                0,
                (78. * (1. - smoothstep(-1., 4., distance(u, v - 1.8)))) as u8,
            );
            blend_premul(dest, 255, 255, 255, aa(1.3));
            blend_premul(dest, 5, 5, 7, aa(0.));
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn premul_blend_opaque_and_translucent() {
        let mut px = 0u32;
        blend_premul(&mut px, 56, 189, 248, 255);
        assert_eq!(px >> 24, 255);
        assert_eq!((px >> 16) & 0xFF, 56);
        assert_eq!((px >> 8) & 0xFF, 189);
        assert_eq!(px & 0xFF, 248);

        let mut dst = pack_zero_check();
        blend_premul(&mut dst, 255, 255, 255, 128);
        assert!((dst >> 24) >= 128);
    }

    fn pack_zero_check() -> u32 {
        0u32
    }

    #[test]
    fn pointer_redirects_and_clears_without_a_jump() {
        let mut p = PointerMotion::default();
        let start = std::time::Instant::now();
        let later = |ms| start + std::time::Duration::from_millis(ms);
        assert_eq!(p.sample(Some((50, 10)), start, 40), Some(((90, 50), true)));
        let midway = p.sample(Some((50, 10)), later(80), 40).unwrap().0;
        assert!(midway.0 > 50 && midway.0 < 90);
        assert_eq!(p.sample(Some((0, 50)), later(80), 40), Some((midway, true)));
        assert_eq!(
            p.sample(Some((0, 50)), later(250), 40),
            Some(((0, 50), false))
        );
        assert_eq!(p.sample(None, later(251), 40), None);
        assert_eq!(
            p.sample(Some((20, 10)), later(260), 40),
            Some(((60, 50), true))
        );
    }

    #[test]
    fn pointer_ink_and_clipping() {
        let mut pixels = vec![0; 64 * 64];
        draw_pointer(&mut pixels, 64, 64, (10, 10), 144);
        assert_eq!(pixels[16 * 64 + 16], 0xff05_0507);
        assert_eq!(pixels[45 * 64 + 45], 0);
        assert!(pixels.iter().any(|c| (c & 255) > 210));
        for tip in [(0, 0), (63, 63), (64, 0), (-3, -4)] {
            draw_pointer(&mut pixels, 64, 64, tip, 192);
        }
    }

    #[test]
    fn speech_bubble_text_cleaning_and_truncation() {
        assert_eq!(clean_bubble_text(Some("   \n\t ".into())), None);
        assert_eq!(
            clean_bubble_text(Some("  Hello screen  ".into())),
            Some("Hello screen".into())
        );
        let long = "a".repeat(600);
        let clipped = truncate_chars(&long, 120);
        assert_eq!(clipped.chars().count(), 120);
        assert!(clipped.ends_with('…'));
    }
}
