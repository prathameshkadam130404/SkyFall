//! SkyFall's pointer as an app icon: the same shape as the website's icon and the on-screen
//! pointer, a cream arrow on a dark round badge. Pure pixel maths, shared by the build script
//! (which writes the icon into `SkyFall.exe`) and the window (which draws it at the DPI size).

/// Arrow corners in a 32 × 32 design space (tip, right wing, notch, bottom wing).
const ARROW: [(f32, f32); 4] = [(9.6, 9.6), (22.0, 13.3), (16.0, 16.0), (13.3, 22.0)];
/// Half the arrow's outline width: the drawn arrow has rounded, slightly fat edges.
const ARROW_PAD: f32 = 1.0;
const BADGE: u32 = 0x0017_150F;
const ARROW_RGB: u32 = 0x00F3_EFE6;
/// Samples per pixel side, for smooth edges at 16 px.
const SUB: u32 = 4;

fn inside_polygon(px: f32, py: f32) -> bool {
    let mut inside = false;
    for (i, &(xi, yi)) in ARROW.iter().enumerate() {
        let (xj, yj) = ARROW[(i + ARROW.len() - 1) % ARROW.len()];
        if (yi > py) != (yj > py) && px < (xj - xi) * (py - yi) / (yj - yi) + xi {
            inside = !inside;
        }
    }
    inside
}

fn edge_distance(px: f32, py: f32) -> f32 {
    let mut best = f32::MAX;
    for (i, &(bx, by)) in ARROW.iter().enumerate() {
        let (ax, ay) = ARROW[(i + ARROW.len() - 1) % ARROW.len()];
        let (dx, dy) = (bx - ax, by - ay);
        let t = (((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)).clamp(0.0, 1.0);
        let (cx, cy) = (ax + t * dx, ay + t * dy);
        best = best.min(((px - cx).powi(2) + (py - cy).powi(2)).sqrt());
    }
    best
}

/// Straight (not premultiplied) ARGB pixels, row by row from the top, `size` × `size`.
#[must_use]
pub fn cursor_pixels(size: u32) -> Vec<u32> {
    let scale = 32.0 / size as f32;
    let samples = (SUB * SUB) as f32;
    let mut out = Vec::with_capacity((size * size) as usize);
    for y in 0..size {
        for x in 0..size {
            let (mut badge, mut arrow) = (0.0_f32, 0.0_f32);
            for sy in 0..SUB {
                for sx in 0..SUB {
                    let px = (x as f32 + (sx as f32 + 0.5) / SUB as f32) * scale;
                    let py = (y as f32 + (sy as f32 + 0.5) / SUB as f32) * scale;
                    if inside_polygon(px, py) || edge_distance(px, py) <= ARROW_PAD {
                        arrow += 1.0;
                    } else if ((px - 16.0).powi(2) + (py - 16.0).powi(2)).sqrt() <= 15.0 {
                        badge += 1.0;
                    }
                }
            }
            let cover = (badge + arrow) / samples;
            if cover <= 0.0 {
                out.push(0);
                continue;
            }
            let mix = |shift: u32| -> u32 {
                let b = ((BADGE >> shift) & 0xFF) as f32;
                let a = ((ARROW_RGB >> shift) & 0xFF) as f32;
                ((b * badge + a * arrow) / (badge + arrow)).round() as u32
            };
            let alpha = (cover * 255.0).round() as u32;
            out.push((alpha << 24) | (mix(16) << 16) | (mix(8) << 8) | mix(0));
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::cursor_pixels;

    #[test]
    fn badge_is_dark_arrow_is_light_corners_are_clear() {
        let px = cursor_pixels(32);
        assert_eq!(px[0] >> 24, 0, "corner is transparent");
        assert_eq!(px[26 * 32 + 26] & 0x00FF_FFFF, 0x0017_150F, "badge is dark");
        assert_eq!(
            px[13 * 32 + 13] & 0x00FF_FFFF,
            0x00F3_EFE6,
            "arrow is cream"
        );
        assert_eq!(px[13 * 32 + 13] >> 24, 255);
    }
}
