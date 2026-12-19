//! Direct2D + `DirectWrite` drawing for the SkyFall window.
//!
//! One [`Gfx`] lives on the GUI thread. It owns the single-threaded factories and an
//! `ID2D1DCRenderTarget` that is bound to the paint DC each frame, with its DPI set to the
//! window's DPI so every coordinate below is in device-independent pixels (DIPs). A [`Canvas`]
//! guard pairs `BeginDraw` with `EndDraw`; a lost target is rebuilt next frame.

use std::cell::RefCell;
use std::collections::HashMap;

use windows::core::{w, HRESULT, PCWSTR};
use windows::Win32::Foundation::{BOOL, HWND, RECT};
use windows::Win32::Graphics::Direct2D::Common::{
    D2D1_ALPHA_MODE_IGNORE, D2D1_COLOR_F, D2D1_FIGURE_BEGIN_HOLLOW, D2D1_FIGURE_END_OPEN,
    D2D1_PIXEL_FORMAT, D2D_POINT_2F, D2D_RECT_F,
};
use windows::Win32::Graphics::Direct2D::{
    D2D1CreateFactory, ID2D1DCRenderTarget, ID2D1Factory, ID2D1SolidColorBrush, ID2D1StrokeStyle,
    D2D1_ANTIALIAS_MODE_ALIASED, D2D1_ANTIALIAS_MODE_PER_PRIMITIVE, D2D1_CAP_STYLE_ROUND,
    D2D1_DASH_STYLE_SOLID, D2D1_DRAW_TEXT_OPTIONS_CLIP, D2D1_ELLIPSE,
    D2D1_FACTORY_TYPE_SINGLE_THREADED, D2D1_FEATURE_LEVEL_DEFAULT, D2D1_LINE_JOIN_ROUND,
    D2D1_RENDER_TARGET_PROPERTIES, D2D1_RENDER_TARGET_TYPE_DEFAULT,
    D2D1_RENDER_TARGET_USAGE_GDI_COMPATIBLE, D2D1_ROUNDED_RECT, D2D1_STROKE_STYLE_PROPERTIES,
    D2D1_TEXT_ANTIALIAS_MODE_CLEARTYPE,
};
use windows::Win32::Graphics::DirectWrite::{
    DWriteCreateFactory, IDWriteFactory, IDWriteFontCollection, IDWriteTextFormat,
    IDWriteTextLayout, DWRITE_FACTORY_TYPE_SHARED, DWRITE_FONT_STRETCH_NORMAL,
    DWRITE_FONT_STYLE_NORMAL, DWRITE_FONT_WEIGHT, DWRITE_PARAGRAPH_ALIGNMENT_NEAR,
    DWRITE_TEXT_ALIGNMENT_CENTER, DWRITE_TEXT_ALIGNMENT_LEADING, DWRITE_TEXT_METRICS,
    DWRITE_TRIMMING, DWRITE_TRIMMING_GRANULARITY_CHARACTER, DWRITE_WORD_WRAPPING_NO_WRAP,
    DWRITE_WORD_WRAPPING_WRAP,
};
use windows::Win32::Graphics::Gdi::HDC;
use windows::Win32::UI::WindowsAndMessaging::GetClientRect;

/// `D2DERR_RECREATE_TARGET`: the render target must be rebuilt.
const D2DERR_RECREATE_TARGET: HRESULT = HRESULT(i32::from_ne_bytes(0x8899_000C_u32.to_ne_bytes()));
const PREFERRED_FAMILY: PCWSTR = w!("Segoe UI Variable Text");
const DISPLAY_FAMILY: PCWSTR = w!("Segoe UI Variable Display");
const FALLBACK_FAMILY: PCWSTR = w!("Segoe UI");

/// Regular weight.
pub const REGULAR: DWRITE_FONT_WEIGHT = DWRITE_FONT_WEIGHT(400);
/// Semibold weight.
pub const SEMIBOLD: DWRITE_FONT_WEIGHT = DWRITE_FONT_WEIGHT(600);

/// Cache key of a text format: size bits, weight, wrap, centre, display face.
type FormatKey = (u32, i32, bool, bool, bool);

/// A rectangle in DIPs: `(left, top, right, bottom)`.
pub type Rect = (f32, f32, f32, f32);

/// Text style: size, weight, wrapping and alignment.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct TextStyle {
    /// Font size in DIPs.
    pub size: f32,
    /// Weight.
    pub weight: DWRITE_FONT_WEIGHT,
    /// Wrap onto several lines (else one line with an ellipsis).
    pub wrap: bool,
    /// Centre horizontally in the box.
    pub center: bool,
}

impl TextStyle {
    /// One-line, leading-aligned text.
    #[must_use]
    pub const fn line(size: f32, weight: DWRITE_FONT_WEIGHT) -> Self {
        Self {
            size,
            weight,
            wrap: false,
            center: false,
        }
    }

    /// Wrapping paragraph text.
    #[must_use]
    pub const fn para(size: f32, weight: DWRITE_FONT_WEIGHT) -> Self {
        Self {
            size,
            weight,
            wrap: true,
            center: false,
        }
    }

    /// Centred one-line text (buttons).
    #[must_use]
    pub const fn centered(size: f32, weight: DWRITE_FONT_WEIGHT) -> Self {
        Self {
            size,
            weight,
            wrap: false,
            center: true,
        }
    }

    fn key(self) -> (u32, i32, bool, bool) {
        (self.size.to_bits(), self.weight.0, self.wrap, self.center)
    }
}

/// `0xRRGGBB` plus alpha to a D2D colour.
#[must_use]
pub fn color(rgb: u32, a: f32) -> D2D1_COLOR_F {
    let [_, r, g, b] = rgb.to_be_bytes();
    D2D1_COLOR_F {
        r: f32::from(r) / 255.0,
        g: f32::from(g) / 255.0,
        b: f32::from(b) / 255.0,
        a: a.clamp(0.0, 1.0),
    }
}

const fn pt(x: f32, y: f32) -> D2D_POINT_2F {
    D2D_POINT_2F { x, y }
}

const fn rect_f(r: Rect) -> D2D_RECT_F {
    D2D_RECT_F {
        left: r.0,
        top: r.1,
        right: r.2,
        bottom: r.3,
    }
}

/// GUI-thread graphics context for one window.
pub struct Gfx {
    d2d: ID2D1Factory,
    dwrite: IDWriteFactory,
    hwnd: HWND,
    target: RefCell<Option<(ID2D1DCRenderTarget, ID2D1SolidColorBrush)>>,
    formats: RefCell<HashMap<FormatKey, IDWriteTextFormat>>,
    round: ID2D1StrokeStyle,
    text_family: PCWSTR,
    display_family: PCWSTR,
    dpi: std::cell::Cell<f32>,
}

impl Gfx {
    /// Create factories for `hwnd` at `dpi`.
    ///
    /// # Errors
    /// Fails when Direct2D or `DirectWrite` cannot be created.
    pub fn new(hwnd: HWND, dpi: f32) -> windows::core::Result<Self> {
        // SAFETY: creating a single-threaded D2D factory and the shared DirectWrite factory has
        // no preconditions; both are owned by `Gfx` and used only on this GUI thread.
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
        // SAFETY: `props` is a valid stack struct for the call; no dash array is passed.
        let round = unsafe { d2d.CreateStrokeStyle(&props, None)? };
        let text_family = if family_installed(&dwrite, PREFERRED_FAMILY) {
            PREFERRED_FAMILY
        } else {
            FALLBACK_FAMILY
        };
        let display_family = if family_installed(&dwrite, DISPLAY_FAMILY) {
            DISPLAY_FAMILY
        } else {
            text_family
        };
        Ok(Self {
            d2d,
            dwrite,
            hwnd,
            target: RefCell::new(None),
            formats: RefCell::new(HashMap::new()),
            round,
            text_family,
            display_family,
            dpi: std::cell::Cell::new(dpi),
        })
    }

    /// The window moved to a monitor with a different DPI.
    pub fn set_dpi(&self, dpi: f32) {
        self.dpi.set(dpi);
        if let Some((rt, _)) = self.target.borrow().as_ref() {
            // SAFETY: the render target is live and owned by this thread.
            unsafe { rt.SetDpi(dpi, dpi) };
        }
    }

    fn ensure_target(&self) -> Option<(ID2D1DCRenderTarget, ID2D1SolidColorBrush)> {
        let mut slot = self.target.borrow_mut();
        if slot.is_none() {
            let dpi = self.dpi.get();
            let props = D2D1_RENDER_TARGET_PROPERTIES {
                r#type: D2D1_RENDER_TARGET_TYPE_DEFAULT,
                pixelFormat: D2D1_PIXEL_FORMAT {
                    format: windows::Win32::Graphics::Dxgi::Common::DXGI_FORMAT_B8G8R8A8_UNORM,
                    alphaMode: D2D1_ALPHA_MODE_IGNORE,
                },
                dpiX: dpi,
                dpiY: dpi,
                usage: D2D1_RENDER_TARGET_USAGE_GDI_COMPATIBLE,
                minLevel: D2D1_FEATURE_LEVEL_DEFAULT,
            };
            // SAFETY: `props` is a valid stack value; the factory is live on this thread.
            let rt = unsafe { self.d2d.CreateDCRenderTarget(&props) }.ok()?;
            // SAFETY: the colour is a stack value; the target was just created.
            let brush = unsafe { rt.CreateSolidColorBrush(&color(0, 1.0), None) }.ok()?;
            *slot = Some((rt, brush));
        }
        slot.clone()
    }

    /// Begin a frame on `hdc` (the DC from `BeginPaint`), cleared to `ground`.
    pub fn begin(&self, hdc: HDC, ground: u32) -> Option<Canvas<'_>> {
        let (rt, brush) = self.ensure_target()?;
        let mut rc = RECT::default();
        // SAFETY: `self.hwnd` is this window; `rc` is a valid out value. The target only
        // touches `hdc` between `BeginDraw` and the guard's `EndDraw`, inside the paint.
        unsafe {
            GetClientRect(self.hwnd, &mut rc).ok()?;
            if rt.BindDC(hdc, &rc).is_err() {
                *self.target.borrow_mut() = None;
                return None;
            }
        }
        // SAFETY: the target is live on this thread; `EndDraw` is called by the guard's `Drop`.
        unsafe {
            rt.BeginDraw();
            rt.SetAntialiasMode(D2D1_ANTIALIAS_MODE_PER_PRIMITIVE);
            rt.SetTextAntialiasMode(D2D1_TEXT_ANTIALIAS_MODE_CLEARTYPE);
            rt.Clear(Some(&color(ground, 1.0)));
        }
        Some(Canvas {
            gfx: self,
            rt,
            brush,
        })
    }

    fn format(&self, style: TextStyle, display: bool) -> Option<IDWriteTextFormat> {
        let (size_bits, weight, wrap, center) = style.key();
        let key = (size_bits, weight, wrap, center, display);
        if let Some(f) = self.formats.borrow().get(&key) {
            return Some(f.clone());
        }
        let family = if display {
            self.display_family
        } else {
            self.text_family
        };
        // SAFETY: the factory is live; family and locale are static NUL-terminated strings.
        let format = unsafe {
            let format = self
                .dwrite
                .CreateTextFormat(
                    family,
                    None::<&IDWriteFontCollection>,
                    style.weight,
                    DWRITE_FONT_STYLE_NORMAL,
                    DWRITE_FONT_STRETCH_NORMAL,
                    style.size.max(1.0),
                    w!("en-us"),
                )
                .ok()?;
            let _ = format.SetWordWrapping(if style.wrap {
                DWRITE_WORD_WRAPPING_WRAP
            } else {
                DWRITE_WORD_WRAPPING_NO_WRAP
            });
            let _ = format.SetTextAlignment(if style.center {
                DWRITE_TEXT_ALIGNMENT_CENTER
            } else {
                DWRITE_TEXT_ALIGNMENT_LEADING
            });
            let _ = format.SetParagraphAlignment(DWRITE_PARAGRAPH_ALIGNMENT_NEAR);
            if !style.wrap {
                let trimming = DWRITE_TRIMMING {
                    granularity: DWRITE_TRIMMING_GRANULARITY_CHARACTER,
                    delimiter: 0,
                    delimiterCount: 0,
                };
                if let Ok(sign) = self.dwrite.CreateEllipsisTrimmingSign(&format) {
                    let _ = format.SetTrimming(&trimming, &sign);
                }
            }
            format
        };
        self.formats.borrow_mut().insert(key, format.clone());
        Some(format)
    }

    /// Lay out `text` in a box `max_width` wide.
    #[must_use]
    pub fn layout(
        &self,
        text: &str,
        style: TextStyle,
        max_width: f32,
    ) -> Option<IDWriteTextLayout> {
        self.layout_in(text, style, max_width, false)
    }

    /// Like [`Self::layout`] with the display face (page titles).
    #[must_use]
    pub fn display_layout(
        &self,
        text: &str,
        style: TextStyle,
        max_width: f32,
    ) -> Option<IDWriteTextLayout> {
        self.layout_in(text, style, max_width, true)
    }

    fn layout_in(
        &self,
        text: &str,
        style: TextStyle,
        max_width: f32,
        display: bool,
    ) -> Option<IDWriteTextLayout> {
        let format = self.format(style, display)?;
        let wide: Vec<u16> = text.encode_utf16().collect();
        // SAFETY: the factory and format are live; `wide` outlives the call (it is copied).
        unsafe {
            self.dwrite
                .CreateTextLayout(&wide, &format, max_width.max(1.0), 10_000.0)
                .ok()
        }
    }

    /// Width and height of a laid-out text.
    #[must_use]
    pub fn measure(layout: &IDWriteTextLayout) -> (f32, f32) {
        let mut m = DWRITE_TEXT_METRICS::default();
        // SAFETY: `m` is a valid out struct; the layout is live.
        if unsafe { layout.GetMetrics(&mut m) }.is_ok() {
            (m.widthIncludingTrailingWhitespace, m.height)
        } else {
            (0.0, 0.0)
        }
    }

    /// Width of `text` on one line.
    #[must_use]
    pub fn text_width(&self, text: &str, style: TextStyle) -> f32 {
        self.layout(
            text,
            TextStyle {
                wrap: false,
                ..style
            },
            10_000.0,
        )
        .map_or(0.0, |l| Self::measure(&l).0)
    }
}

fn family_installed(dwrite: &IDWriteFactory, family: PCWSTR) -> bool {
    let mut collection: Option<IDWriteFontCollection> = None;
    // SAFETY: `collection` is a valid out pointer; the factory is live.
    if unsafe { dwrite.GetSystemFontCollection(&mut collection, false) }.is_err() {
        return false;
    }
    let Some(collection) = collection else {
        return false;
    };
    let mut index = 0u32;
    let mut exists = BOOL(0);
    // SAFETY: `family` is a static NUL-terminated string; the outs are stack values.
    let ok = unsafe { collection.FindFamilyName(family, &mut index, &mut exists) };
    ok.is_ok() && exists.as_bool()
}

/// One frame of drawing; ends the frame on drop.
pub struct Canvas<'a> {
    gfx: &'a Gfx,
    rt: ID2D1DCRenderTarget,
    brush: ID2D1SolidColorBrush,
}

impl Drop for Canvas<'_> {
    fn drop(&mut self) {
        // SAFETY: paired with `BeginDraw` in `Gfx::begin` on the same thread and target.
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
        // SAFETY: the brush belongs to this target and is live.
        unsafe { self.brush.SetColor(&color(rgb, a)) };
    }

    /// Fill a rectangle with square corners.
    pub fn fill_rect(&self, r: Rect, rgb: u32, a: f32) {
        self.set(rgb, a);
        // SAFETY: inside the frame scope; the rect is a stack value.
        unsafe { self.rt.FillRectangle(&rect_f(r), &self.brush) };
    }

    /// Fill a rounded rectangle.
    pub fn fill_rrect(&self, r: Rect, radius: f32, rgb: u32, a: f32) {
        self.set(rgb, a);
        let rr = D2D1_ROUNDED_RECT {
            rect: rect_f(r),
            radiusX: radius,
            radiusY: radius,
        };
        // SAFETY: inside the frame scope; `rr` is a stack value.
        unsafe { self.rt.FillRoundedRectangle(&rr, &self.brush) };
    }

    /// Stroke a rounded rectangle, the stroke kept inside `r`.
    pub fn stroke_rrect(&self, r: Rect, radius: f32, width: f32, rgb: u32, a: f32) {
        self.set(rgb, a);
        let h = width / 2.0;
        let rr = D2D1_ROUNDED_RECT {
            rect: rect_f((r.0 + h, r.1 + h, r.2 - h, r.3 - h)),
            radiusX: (radius - h).max(0.0),
            radiusY: (radius - h).max(0.0),
        };
        // SAFETY: inside the frame scope; `rr` is a stack value; the stroke style is live.
        unsafe {
            self.rt
                .DrawRoundedRectangle(&rr, &self.brush, width, &self.gfx.round);
        }
    }

    /// A crisp horizontal hairline.
    pub fn hline(&self, x0: f32, x1: f32, y: f32, rgb: u32, a: f32) {
        self.set(rgb, a);
        // SAFETY: inside the frame scope; aliased mode keeps the 1 DIP line on whole pixels and
        // is restored before returning.
        unsafe {
            self.rt.SetAntialiasMode(D2D1_ANTIALIAS_MODE_ALIASED);
            self.rt
                .FillRectangle(&rect_f((x0, y, x1, y + 1.0)), &self.brush);
            self.rt.SetAntialiasMode(D2D1_ANTIALIAS_MODE_PER_PRIMITIVE);
        }
    }

    /// Fill a circle.
    pub fn fill_circle(&self, c: (f32, f32), radius: f32, rgb: u32, a: f32) {
        self.set(rgb, a);
        let e = D2D1_ELLIPSE {
            point: pt(c.0, c.1),
            radiusX: radius,
            radiusY: radius,
        };
        // SAFETY: inside the frame scope; `e` is a stack value.
        unsafe { self.rt.FillEllipse(&e, &self.brush) };
    }

    /// Stroke a circle.
    pub fn stroke_circle(&self, c: (f32, f32), radius: f32, width: f32, rgb: u32, a: f32) {
        self.set(rgb, a);
        let e = D2D1_ELLIPSE {
            point: pt(c.0, c.1),
            radiusX: radius,
            radiusY: radius,
        };
        // SAFETY: inside the frame scope; `e` is a stack value; the stroke style is live.
        unsafe { self.rt.DrawEllipse(&e, &self.brush, width, &self.gfx.round) };
    }

    /// Stroke an open polyline with round caps and joins.
    pub fn polyline(&self, pts: &[(f32, f32)], width: f32, rgb: u32, a: f32) {
        if pts.len() < 2 {
            return;
        }
        self.set(rgb, a);
        // SAFETY: inside the frame scope. The geometry and its sink come from the live factory,
        // the sink is closed before drawing, and both are released at the end of the block.
        unsafe {
            let Ok(geometry) = self.gfx.d2d.CreatePathGeometry() else {
                return;
            };
            let Ok(sink) = geometry.Open() else { return };
            let points: Vec<D2D_POINT_2F> = pts.iter().map(|p| pt(p.0, p.1)).collect();
            sink.BeginFigure(points[0], D2D1_FIGURE_BEGIN_HOLLOW);
            sink.AddLines(&points[1..]);
            sink.EndFigure(D2D1_FIGURE_END_OPEN);
            if sink.Close().is_err() {
                return;
            }
            self.rt
                .DrawGeometry(&geometry, &self.brush, width, &self.gfx.round);
        }
    }

    /// Draw text laid out by [`Gfx::layout`] at `origin`.
    pub fn text(&self, layout: &IDWriteTextLayout, origin: (f32, f32), rgb: u32, a: f32) {
        self.set(rgb, a);
        // SAFETY: inside the frame scope; the layout is live.
        unsafe {
            self.rt.DrawTextLayout(
                pt(origin.0, origin.1),
                layout,
                &self.brush,
                D2D1_DRAW_TEXT_OPTIONS_CLIP,
            );
        }
    }

    /// Clip everything drawn until [`Self::pop_clip`] to `r`.
    pub fn push_clip(&self, r: Rect) {
        // SAFETY: inside the frame scope; paired with `pop_clip` by the caller in the same frame.
        unsafe {
            self.rt
                .PushAxisAlignedClip(&rect_f(r), D2D1_ANTIALIAS_MODE_ALIASED);
        }
    }

    /// End the clip started by [`Self::push_clip`].
    pub fn pop_clip(&self) {
        // SAFETY: paired with a preceding `push_clip` in the same frame.
        unsafe { self.rt.PopAxisAlignedClip() };
    }
}
