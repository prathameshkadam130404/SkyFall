//! Direct2D + `DirectWrite` rendering into premultiplied-BGRA DIBs.
//!
//! One [`Gfx`] lives on the overlay GUI thread. It owns the (single-threaded) D2D and
//! `DirectWrite` factories plus a software `ID2D1DCRenderTarget` that is re-bound to whichever
//! [`DibSurface`] is being painted. The result is presented with `UpdateLayeredWindow`
//! (`ULW_ALPHA`), which gives per-pixel anti-aliased shapes and grayscale-AA text.
//!
//! All COM objects are `windows` crate smart pointers, so they `Release` on `Drop`; the
//! per-frame [`Canvas`] guard pairs `BeginDraw` with `EndDraw`.

use std::cell::RefCell;

use windows::core::{w, HRESULT, PCWSTR};
use windows::Foundation::Numerics::Matrix3x2;
use windows::Win32::Foundation::{BOOL, RECT};
use windows::Win32::Graphics::Direct2D::Common::{
    D2D1_ALPHA_MODE_PREMULTIPLIED, D2D1_COLOR_F, D2D1_FIGURE_BEGIN_HOLLOW, D2D1_FIGURE_END_OPEN,
    D2D1_PIXEL_FORMAT, D2D_POINT_2F, D2D_RECT_F,
};
use windows::Win32::Graphics::Direct2D::{
    D2D1CreateFactory, ID2D1DCRenderTarget, ID2D1Factory, ID2D1SolidColorBrush, ID2D1StrokeStyle,
    D2D1_ANTIALIAS_MODE_PER_PRIMITIVE, D2D1_CAP_STYLE_ROUND, D2D1_DASH_STYLE_SOLID,
    D2D1_DRAW_TEXT_OPTIONS_NONE, D2D1_ELLIPSE, D2D1_FACTORY_TYPE_SINGLE_THREADED,
    D2D1_FEATURE_LEVEL_DEFAULT, D2D1_LINE_JOIN_ROUND, D2D1_RENDER_TARGET_PROPERTIES,
    D2D1_RENDER_TARGET_TYPE_SOFTWARE, D2D1_RENDER_TARGET_USAGE_NONE, D2D1_ROUNDED_RECT,
    D2D1_STROKE_STYLE_PROPERTIES, D2D1_TEXT_ANTIALIAS_MODE_GRAYSCALE,
};
use windows::Win32::Graphics::DirectWrite::{
    DWriteCreateFactory, IDWriteFactory, IDWriteFontCollection, IDWriteTextLayout,
    DWRITE_FACTORY_TYPE_SHARED, DWRITE_FONT_STRETCH_NORMAL, DWRITE_FONT_STYLE_NORMAL,
    DWRITE_FONT_WEIGHT, DWRITE_HIT_TEST_METRICS, DWRITE_LINE_METRICS,
    DWRITE_LINE_SPACING_METHOD_UNIFORM, DWRITE_TEXT_ALIGNMENT_LEADING, DWRITE_TEXT_METRICS,
    DWRITE_TEXT_RANGE, DWRITE_WORD_WRAPPING_WRAP,
};
use windows::Win32::Graphics::Dxgi::Common::DXGI_FORMAT_B8G8R8A8_UNORM;

/// `D2DERR_RECREATE_TARGET`: the render target must be rebuilt.
const D2DERR_RECREATE_TARGET: HRESULT = HRESULT(0x8899_000C_u32 as i32);

use crate::gdi::DibSurface;
use crate::note_layout::{TextMeasure, TextMetrics};
use crate::OverlayError;

/// Preferred UI font on Windows 11; falls back to `Segoe UI`.
const PREFERRED_FAMILY: PCWSTR = w!("Segoe UI Variable Text");
const FALLBACK_FAMILY: PCWSTR = w!("Segoe UI");

/// Regular font weight.
pub(crate) const WEIGHT_REGULAR: DWRITE_FONT_WEIGHT = DWRITE_FONT_WEIGHT(400);
/// Semibold font weight.
pub(crate) const WEIGHT_SEMIBOLD: DWRITE_FONT_WEIGHT = DWRITE_FONT_WEIGHT(600);

/// Convert `0xRRGGBB` plus an opacity into a Direct2D colour.
#[must_use]
pub(crate) fn rgb_f(rgb: u32, a: f32) -> D2D1_COLOR_F {
    D2D1_COLOR_F {
        r: ((rgb >> 16) & 0xFF) as f32 / 255.0,
        g: ((rgb >> 8) & 0xFF) as f32 / 255.0,
        b: (rgb & 0xFF) as f32 / 255.0,
        a: a.clamp(0.0, 1.0),
    }
}

fn point(x: f32, y: f32) -> D2D_POINT_2F {
    D2D_POINT_2F { x, y }
}

/// GUI-thread graphics context: factories, a software DC render target and shared resources.
pub(crate) struct Gfx {
    d2d: ID2D1Factory,
    dwrite: IDWriteFactory,
    target: RefCell<Option<(ID2D1DCRenderTarget, ID2D1SolidColorBrush)>>,
    round_style: ID2D1StrokeStyle,
    family: PCWSTR,
}

impl Gfx {
    /// Create the factories and shared stroke style.
    pub(crate) fn new() -> Result<Self, OverlayError> {
        // SAFETY: Creating a single-threaded D2D factory and a shared DirectWrite factory has no
        // preconditions; both are owned by `Gfx` and only ever used on the creating GUI thread.
        let (d2d, dwrite) = unsafe {
            let d2d: ID2D1Factory = D2D1CreateFactory(D2D1_FACTORY_TYPE_SINGLE_THREADED, None)?;
            let dwrite: IDWriteFactory = DWriteCreateFactory(DWRITE_FACTORY_TYPE_SHARED)?;
            (d2d, dwrite)
        };
        let props = D2D1_STROKE_STYLE_PROPERTIES {
            startCap: D2D1_CAP_STYLE_ROUND,
            endCap: D2D1_CAP_STYLE_ROUND,
            dashCap: D2D1_CAP_STYLE_ROUND,
            lineJoin: D2D1_LINE_JOIN_ROUND,
            miterLimit: 1.0,
            dashStyle: D2D1_DASH_STYLE_SOLID,
            dashOffset: 0.0,
        };
        // SAFETY: `props` is a valid stack struct for the duration of the call; no dash array.
        let round_style = unsafe { d2d.CreateStrokeStyle(&props, None)? };
        let family = if Self::family_installed(&dwrite, PREFERRED_FAMILY) {
            PREFERRED_FAMILY
        } else {
            FALLBACK_FAMILY
        };
        Ok(Self {
            d2d,
            dwrite,
            target: RefCell::new(None),
            round_style,
            family,
        })
    }

    fn family_installed(dwrite: &IDWriteFactory, family: PCWSTR) -> bool {
        let mut collection: Option<IDWriteFontCollection> = None;
        // SAFETY: `collection` is a valid out-pointer; the factory is live.
        if unsafe { dwrite.GetSystemFontCollection(&mut collection, false) }.is_err() {
            return false;
        }
        let Some(collection) = collection else {
            return false;
        };
        let mut index = 0u32;
        let mut exists = BOOL(0);
        // SAFETY: `family` is a static NUL-terminated string; the out-pointers are stack values.
        let ok = unsafe { collection.FindFamilyName(family, &mut index, &mut exists) };
        ok.is_ok() && exists.as_bool()
    }

    fn ensure_target(&self) -> Option<(ID2D1DCRenderTarget, ID2D1SolidColorBrush)> {
        let mut slot = self.target.borrow_mut();
        if slot.is_none() {
            let props = D2D1_RENDER_TARGET_PROPERTIES {
                r#type: D2D1_RENDER_TARGET_TYPE_SOFTWARE,
                pixelFormat: D2D1_PIXEL_FORMAT {
                    format: DXGI_FORMAT_B8G8R8A8_UNORM,
                    alphaMode: D2D1_ALPHA_MODE_PREMULTIPLIED,
                },
                dpiX: 96.0,
                dpiY: 96.0,
                usage: D2D1_RENDER_TARGET_USAGE_NONE,
                minLevel: D2D1_FEATURE_LEVEL_DEFAULT,
            };
            // SAFETY: `props` is a valid stack struct; the factory is live on this thread.
            let rt = unsafe { self.d2d.CreateDCRenderTarget(&props) }.ok()?;
            let color = rgb_f(0, 1.0);
            // SAFETY: `color` is a valid stack struct; the target was just created.
            let brush = unsafe { rt.CreateSolidColorBrush(&color, None) }.ok()?;
            *slot = Some((rt, brush));
        }
        slot.clone()
    }

    /// Begin drawing into `surface` (cleared to transparent). The returned guard ends the draw.
    pub(crate) fn begin<'a>(&'a self, surface: &DibSurface) -> Option<Canvas<'a>> {
        let (rt, brush) = self.ensure_target()?;
        let rect = RECT {
            left: 0,
            top: 0,
            right: surface.width,
            bottom: surface.height,
        };
        // SAFETY: `surface.hdc` is a live memory DC with the DIB selected; `rect` lies inside it.
        // The render target only touches the DC between `BeginDraw` and `EndDraw` (the guard).
        unsafe {
            if rt.BindDC(surface.hdc, &rect).is_err() {
                *self.target.borrow_mut() = None;
                return None;
            }
            rt.BeginDraw();
            rt.SetAntialiasMode(D2D1_ANTIALIAS_MODE_PER_PRIMITIVE);
            rt.SetTextAntialiasMode(D2D1_TEXT_ANTIALIAS_MODE_GRAYSCALE);
            rt.Clear(Some(&rgb_f(0, 0.0)));
        }
        Some(Canvas {
            gfx: self,
            rt,
            brush,
        })
    }

    /// Build a text layout (word-wrapped, leading-aligned, uniform line spacing).
    pub(crate) fn text_layout(
        &self,
        text: &str,
        font_px: f32,
        line_height: f32,
        weight: DWRITE_FONT_WEIGHT,
        max_width: f32,
    ) -> Option<IDWriteTextLayout> {
        let wide: Vec<u16> = text.encode_utf16().collect();
        // SAFETY: The factory is live; the family/locale strings are static NUL-terminated UTF-16.
        unsafe {
            let format = self
                .dwrite
                .CreateTextFormat(
                    self.family,
                    None::<&IDWriteFontCollection>,
                    weight,
                    DWRITE_FONT_STYLE_NORMAL,
                    DWRITE_FONT_STRETCH_NORMAL,
                    font_px.max(1.0),
                    w!("en-us"),
                )
                .ok()?;
            let _ = format.SetWordWrapping(DWRITE_WORD_WRAPPING_WRAP);
            let _ = format.SetTextAlignment(DWRITE_TEXT_ALIGNMENT_LEADING);
            let _ = format.SetLineSpacing(
                DWRITE_LINE_SPACING_METHOD_UNIFORM,
                line_height,
                line_height * 0.8,
            );
            self.dwrite
                .CreateTextLayout(&wide, &format, max_width.max(1.0), 100_000.0)
                .ok()
        }
    }

    /// A [`TextMeasure`] backed by `DirectWrite` at a fixed font size.
    pub(crate) fn measurer(
        &self,
        font_px: f32,
        line_height: f32,
        weight: DWRITE_FONT_WEIGHT,
    ) -> DwMeasure<'_> {
        DwMeasure {
            gfx: self,
            font_px,
            line_height,
            weight,
        }
    }

    /// Width in px of `text` on one line.
    pub(crate) fn text_width(&self, text: &str, font_px: f32, weight: DWRITE_FONT_WEIGHT) -> f32 {
        if text.is_empty() {
            return 0.0;
        }
        let Some(layout) = self.text_layout(text, font_px, font_px * 1.3, weight, 100_000.0) else {
            return 0.0;
        };
        let mut m = DWRITE_TEXT_METRICS::default();
        // SAFETY: `layout` is live and `m` is a valid out-pointer.
        if unsafe { layout.GetMetrics(&mut m) }.is_ok() {
            m.widthIncludingTrailingWhitespace
        } else {
            0.0
        }
    }

    /// Position (top-left of the glyph cell, plus its width/height) of character `index`.
    pub(crate) fn hit_test(layout: &IDWriteTextLayout, index: u32) -> Option<(f32, f32, f32, f32)> {
        let (mut x, mut y) = (0.0f32, 0.0f32);
        let mut m = DWRITE_HIT_TEST_METRICS::default();
        // SAFETY: `layout` is live; all out-pointers are valid stack values.
        unsafe { layout.HitTestTextPosition(index, false, &mut x, &mut y, &mut m) }.ok()?;
        Some((m.left, m.top, m.width, m.height))
    }

    /// Per-line character lengths of `layout`.
    pub(crate) fn line_lengths(layout: &IDWriteTextLayout) -> Vec<u32> {
        let mut count = 0u32;
        // SAFETY: The first call only queries the required count (expected to report
        // `ERROR_INSUFFICIENT_BUFFER`); the second fills a buffer of exactly that many entries.
        unsafe {
            let _ = layout.GetLineMetrics(None, &mut count);
            if count == 0 {
                return Vec::new();
            }
            let mut lines = vec![DWRITE_LINE_METRICS::default(); count as usize];
            if layout.GetLineMetrics(Some(&mut lines), &mut count).is_err() {
                return Vec::new();
            }
            lines.iter().map(|l| l.length).collect()
        }
    }
}

/// `DirectWrite`-backed [`TextMeasure`].
pub(crate) struct DwMeasure<'a> {
    gfx: &'a Gfx,
    font_px: f32,
    line_height: f32,
    weight: DWRITE_FONT_WEIGHT,
}

impl TextMeasure for DwMeasure<'_> {
    fn measure(&mut self, text: &str, max_width: f32) -> TextMetrics {
        let Some(layout) =
            self.gfx
                .text_layout(text, self.font_px, self.line_height, self.weight, max_width)
        else {
            return TextMetrics {
                width: self.font_px * text.chars().count() as f32 * 0.5,
                lines: 1,
            };
        };
        let mut m = DWRITE_TEXT_METRICS::default();
        // SAFETY: `layout` is live and `m` is a valid out-pointer.
        if unsafe { layout.GetMetrics(&mut m) }.is_err() {
            return TextMetrics {
                width: max_width,
                lines: 1,
            };
        }
        TextMetrics {
            width: m.widthIncludingTrailingWhitespace.max(m.width),
            lines: m.lineCount.max(1),
        }
    }
}

/// An in-progress Direct2D draw. Ends the draw (and recovers from a lost target) on drop.
pub(crate) struct Canvas<'a> {
    gfx: &'a Gfx,
    rt: ID2D1DCRenderTarget,
    brush: ID2D1SolidColorBrush,
}

impl Drop for Canvas<'_> {
    fn drop(&mut self) {
        // SAFETY: Paired with the `BeginDraw` in `Gfx::begin` on the same thread and target.
        let result = unsafe { self.rt.EndDraw(None, None) };
        if let Err(err) = result {
            if err.code() == D2DERR_RECREATE_TARGET {
                *self.gfx.target.borrow_mut() = None;
            }
        }
    }
}

impl Canvas<'_> {
    fn set(&self, rgb: u32, a: f32) {
        // SAFETY: The brush belongs to this render target and is live.
        unsafe { self.brush.SetColor(&rgb_f(rgb, a)) };
    }

    /// Fill a rounded rectangle.
    pub(crate) fn fill_round_rect(&self, r: (f32, f32, f32, f32), radius: f32, rgb: u32, a: f32) {
        self.set(rgb, a);
        let rr = D2D1_ROUNDED_RECT {
            rect: D2D_RECT_F {
                left: r.0,
                top: r.1,
                right: r.2,
                bottom: r.3,
            },
            radiusX: radius,
            radiusY: radius,
        };
        // SAFETY: Inside a `BeginDraw` scope (this guard); `rr` is a valid stack struct.
        unsafe { self.rt.FillRoundedRectangle(&rr, &self.brush) };
    }

    /// Stroke a rounded rectangle (stroke centred on the edge).
    pub(crate) fn stroke_round_rect(
        &self,
        r: (f32, f32, f32, f32),
        radius: f32,
        width: f32,
        rgb: u32,
        a: f32,
    ) {
        self.set(rgb, a);
        let rr = D2D1_ROUNDED_RECT {
            rect: D2D_RECT_F {
                left: r.0,
                top: r.1,
                right: r.2,
                bottom: r.3,
            },
            radiusX: radius,
            radiusY: radius,
        };
        // SAFETY: Inside a `BeginDraw` scope; `rr` is a valid stack struct.
        unsafe {
            self.rt
                .DrawRoundedRectangle(&rr, &self.brush, width, &self.gfx.round_style);
        }
    }

    /// Fill a circle.
    pub(crate) fn fill_circle(&self, c: (f32, f32), radius: f32, rgb: u32, a: f32) {
        self.fill_ellipse(c, (radius, radius), rgb, a);
    }

    /// Fill an ellipse.
    pub(crate) fn fill_ellipse(&self, c: (f32, f32), radii: (f32, f32), rgb: u32, a: f32) {
        self.set(rgb, a);
        let e = D2D1_ELLIPSE {
            point: point(c.0, c.1),
            radiusX: radii.0,
            radiusY: radii.1,
        };
        // SAFETY: Inside a `BeginDraw` scope; `e` is a valid stack struct.
        unsafe { self.rt.FillEllipse(&e, &self.brush) };
    }

    /// Stroke an ellipse outline.
    pub(crate) fn stroke_ellipse(
        &self,
        c: (f32, f32),
        radii: (f32, f32),
        width: f32,
        rgb: u32,
        a: f32,
    ) {
        self.set(rgb, a);
        let e = D2D1_ELLIPSE {
            point: point(c.0, c.1),
            radiusX: radii.0,
            radiusY: radii.1,
        };
        // SAFETY: Inside a `BeginDraw` scope; `e` is a valid stack struct.
        unsafe {
            self.rt
                .DrawEllipse(&e, &self.brush, width, &self.gfx.round_style);
        }
    }

    /// Stroke a polyline as a single path (no overlapping caps, so translucent strokes stay even).
    pub(crate) fn stroke_polyline(&self, pts: &[(f32, f32)], width: f32, rgb: u32, a: f32) {
        if pts.len() < 2 {
            return;
        }
        self.set(rgb, a);
        // SAFETY: Inside a `BeginDraw` scope. The geometry and sink are created from the live
        // factory, closed before use, and released at the end of this block.
        unsafe {
            let Ok(geometry) = self.gfx.d2d.CreatePathGeometry() else {
                return;
            };
            let Ok(sink) = geometry.Open() else {
                return;
            };
            let points: Vec<D2D_POINT_2F> = pts.iter().map(|p| point(p.0, p.1)).collect();
            sink.BeginFigure(points[0], D2D1_FIGURE_BEGIN_HOLLOW);
            sink.AddLines(&points[1..]);
            sink.EndFigure(D2D1_FIGURE_END_OPEN);
            if sink.Close().is_err() {
                return;
            }
            self.rt
                .DrawGeometry(&geometry, &self.brush, width, &self.gfx.round_style);
        }
    }

    /// Draw a text layout with its top-left corner at `origin`.
    pub(crate) fn text(&self, layout: &IDWriteTextLayout, origin: (f32, f32), rgb: u32, a: f32) {
        self.set(rgb, a);
        // SAFETY: Inside a `BeginDraw` scope; `layout` is live.
        unsafe {
            self.rt.DrawTextLayout(
                point(origin.0, origin.1),
                layout,
                &self.brush,
                D2D1_DRAW_TEXT_OPTIONS_NONE,
            );
        }
    }

    /// Scale everything drawn afterwards by `s` around `(cx, cy)` (until [`Self::reset_transform`]).
    pub(crate) fn set_scale(&self, cx: f32, cy: f32, s: f32) {
        let m = Matrix3x2 {
            M11: s,
            M12: 0.0,
            M21: 0.0,
            M22: s,
            M31: cx - s * cx,
            M32: cy - s * cy,
        };
        // SAFETY: Inside a `BeginDraw` scope; `m` is a valid stack struct.
        unsafe { self.rt.SetTransform(&m) };
    }

    /// Restore the identity transform.
    pub(crate) fn reset_transform(&self) {
        self.set_scale(0.0, 0.0, 1.0);
    }

    /// Clip subsequent drawing to `r` (must be balanced with [`Self::pop_clip`]).
    pub(crate) fn push_clip(&self, r: (f32, f32, f32, f32)) {
        let rect = D2D_RECT_F {
            left: r.0,
            top: r.1,
            right: r.2,
            bottom: r.3,
        };
        // SAFETY: Inside a `BeginDraw` scope; `rect` is a valid stack struct.
        unsafe {
            self.rt
                .PushAxisAlignedClip(&rect, D2D1_ANTIALIAS_MODE_PER_PRIMITIVE);
        }
    }

    /// Undo the last [`Self::push_clip`].
    pub(crate) fn pop_clip(&self) {
        // SAFETY: Inside a `BeginDraw` scope, balanced with a prior `push_clip`.
        unsafe { self.rt.PopAxisAlignedClip() };
    }

    /// Give characters `range` a different opacity of `rgb` (drawing effect on the layout).
    pub(crate) fn tint_range(
        &self,
        layout: &IDWriteTextLayout,
        start: u32,
        len: u32,
        rgb: u32,
        a: f32,
    ) {
        if len == 0 {
            return;
        }
        // The effect needs its own brush: the shared one is recoloured for every draw call.
        let color = rgb_f(rgb, a);
        // SAFETY: `color` is a valid stack struct; the new brush is kept alive by the layout's
        // drawing-effect reference until the layout is dropped, which happens before the render
        // target is released.
        unsafe {
            if let Ok(effect) = self.rt.CreateSolidColorBrush(&color, None) {
                let _ = layout.SetDrawingEffect(
                    &effect,
                    DWRITE_TEXT_RANGE {
                        startPosition: start,
                        length: len,
                    },
                );
            }
        }
    }
}
