//! Time-based pen animation in physical virtual-desktop pixels.
use std::time::Instant;

use skyfall_proto::{AnnotationItem, RectPx};

use super::overlay_math::{draw_aa_segment, smoothstep, StrokeStyle};

type Point = (f32, f32);

struct Segment {
    from: Point,
    to: Point,
    start: f32,
    length: f32,
    down: bool,
}

pub(super) struct Trace {
    segments: Vec<Segment>,
    length: f32,
    started: Instant,
    rgb: u32,
    pub index: usize,
    custom: bool,
}

impl Trace {
    pub fn new(items: &[AnnotationItem], screen: RectPx) -> Option<Self> {
        if !items.iter().any(|a| {
            matches!(
                a,
                AnnotationItem::AssistantPointer { .. } | AnnotationItem::InkPath { .. }
            )
        }) {
            return None;
        }
        let local = |x, y| {
            let (px, py) = screen.norm_to_px(x, y);
            ((px - screen.x) as f32, (py - screen.y) as f32)
        };
        let mut trace = Self {
            segments: Vec::new(),
            length: 0.,
            started: Instant::now(),
            rgb: 0,
            index: 0,
            custom: false,
        };
        for (index, item) in items.iter().enumerate() {
            trace.index = index;
            match item {
                AnnotationItem::InkPath { strokes, color_rgb } => {
                    trace.rgb = *color_rgb;
                    trace.custom = true;
                    for stroke in strokes.iter().take(12) {
                        let mut last = None;
                        for &(x, y) in stroke.iter().take(256) {
                            if !(0.0..=1000.0).contains(&x) || !(0.0..=1000.0).contains(&y) {
                                return None;
                            }
                            let next = local(x, y);
                            if let Some(prev) = last {
                                trace.add(prev, next, true)?;
                            } else if let Some(prev) = trace.segments.last() {
                                trace.add(prev.to, next, false)?;
                            }
                            last = Some(next);
                        }
                    }
                }
                AnnotationItem::CircleTarget {
                    x_norm,
                    y_norm,
                    radius_px,
                    radius_x_px,
                    color_rgb,
                    ..
                } => {
                    trace.rgb = *color_rgb;
                    let (cx, cy) = local(*x_norm, *y_norm);
                    let rx = f32::from(radius_x_px.unwrap_or(*radius_px).clamp(16, 1000));
                    let ry = f32::from((*radius_px).clamp(16, 400));
                    let point = |i: f32| {
                        let angle = i * std::f32::consts::TAU / 80.;
                        (cx + rx * angle.cos(), cy + ry * angle.sin())
                    };
                    for i in 0..80 {
                        trace.add(point(i as f32), point((i + 1) as f32), true)?;
                    }
                }
                AnnotationItem::HighlightBox {
                    x_norm,
                    y_norm,
                    w_norm,
                    h_norm,
                    color_rgb,
                    ..
                } => {
                    trace.rgb = *color_rgb;
                    let (x0, y0) = local(*x_norm, *y_norm);
                    let (x1, y1) = local(x_norm + w_norm, y_norm + h_norm);
                    let corners = [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)];
                    for pair in corners.windows(2) {
                        trace.add(pair[0], pair[1], true)?;
                    }
                }
                AnnotationItem::ArrowGuide {
                    from_x_norm,
                    from_y_norm,
                    to_x_norm,
                    to_y_norm,
                    color_rgb,
                } => {
                    trace.rgb = *color_rgb;
                    trace.add(
                        local(*from_x_norm, *from_y_norm),
                        local(*to_x_norm, *to_y_norm),
                        true,
                    )?;
                }
                _ => continue,
            }
            return (!trace.segments.is_empty()).then_some(trace);
        }
        None
    }

    fn add(&mut self, from: Point, to: Point, down: bool) -> Option<()> {
        let length = (to.0 - from.0).hypot(to.1 - from.1);
        if self.length + length > 32000. || self.segments.len() >= 4096 {
            return None;
        }
        if length < 0.01 {
            return Some(());
        }
        // Subdivide diagonals to bound the pixel area scanned per line segment.
        let count = (length / 28.).ceil() as usize;
        let mut prev = from;
        for i in 1..=count {
            let next = interpolate(from, to, i as f32 / count as f32);
            let step = length / count as f32;
            self.segments.push(Segment {
                from: prev,
                to: next,
                start: self.length,
                length: step,
                down,
            });
            self.length += step;
            prev = next;
        }
        Some(())
    }

    pub fn progress(&self) -> f32 {
        let duration = (0.085 + self.length / 7600.).clamp(0.11, 0.34);
        smoothstep(0., duration, self.started.elapsed().as_secs_f32())
    }

    pub fn replaces(&self, progress: f32) -> bool {
        self.custom || progress < 1.
    }

    pub fn tip(&self, progress: f32) -> (i32, i32) {
        let distance = self.length * progress;
        let i = self
            .segments
            .partition_point(|s| s.start + s.length < distance);
        let pt = self.segments[i.min(self.segments.len() - 1)].at(distance);
        (pt.0.round() as i32, pt.1.round() as i32)
    }

    /// Bounding box `(x, y, w, h)` of the whole path in virtual-desktop-local px.
    pub fn bounds(&self) -> Option<(i32, i32, i32, i32)> {
        let first = self.segments.first()?;
        let (mut l, mut t, mut r, mut b) = (first.from.0, first.from.1, first.from.0, first.from.1);
        for s in &self.segments {
            for p in [s.from, s.to] {
                l = l.min(p.0);
                t = t.min(p.1);
                r = r.max(p.0);
                b = b.max(p.1);
            }
        }
        Some((
            l.floor() as i32 - 6,
            t.floor() as i32 - 6,
            (r - l).ceil() as i32 + 12,
            (b - t).ceil() as i32 + 12,
        ))
    }

    pub fn draw(&self, buf: &mut [u32], width: i32, height: i32, dpi: u32, progress: f32) {
        let distance = self.length * progress;
        let scale = (dpi as f32 / 96.).clamp(1., 3.);
        // Same look as the other marks: 2 DIP core over a 1 DIP black outline per side.
        for stroke in [
            StrokeStyle {
                thickness: 4.0 * scale,
                rgb: 0,
                alpha: 209,
            },
            StrokeStyle {
                thickness: 2.0 * scale,
                rgb: crate::marks::core_color(self.rgb),
                alpha: 255,
            },
        ] {
            for segment in &self.segments {
                if segment.start > distance {
                    break;
                }
                if segment.down {
                    draw_aa_segment(
                        buf,
                        width,
                        height,
                        segment.from,
                        segment.at(distance),
                        &stroke,
                    );
                }
            }
        }
    }
}

impl Segment {
    fn at(&self, distance: f32) -> Point {
        interpolate(
            self.from,
            self.to,
            ((distance - self.start) / self.length).clamp(0., 1.),
        )
    }
}

fn interpolate(from: Point, to: Point, t: f32) -> Point {
    (from.0 + (to.0 - from.0) * t, from.1 + (to.1 - from.1) * t)
}

#[test]
fn pen_lifts_between_strokes_on_a_negative_monitor() {
    let item = AnnotationItem::InkPath {
        strokes: vec![
            vec![(0., 0.), (200., 0.)],
            vec![(800., 1000.), (1000., 1000.)],
        ],
        color_rgb: 0x00FF_3355,
    };
    let trace = Trace::new(&[item], RectPx::new(-100, -100, 101, 101)).expect("valid strokes");
    assert_eq!(trace.tip(0.), (0, 0));
    assert_eq!(trace.tip(1.), (100, 100));
    let mut image = vec![0; 101 * 101];
    trace.draw(&mut image, 101, 101, 96, 1.);
    assert_ne!(image[0], 0);
    assert_eq!(image[50 * 101 + 50], 0);
    assert_ne!(image[100 * 101 + 100], 0);
}
