//! High-speed Windows screen capture (`DXGI` Desktop Duplication with `GDI`
//! `BitBlt` fallback) and `16x16` perceptual luma dirty-block gating.

use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use image::codecs::jpeg::JpegEncoder;
use image::imageops::{self, FilterType};
use image::{ExtendedColorType, ImageBuffer, RgbImage};
use serde_bytes::ByteBuf;
use skyfall_proto::{FramePacket, ImageFormat, OcrWordBox, RectPx};
use thiserror::Error;
use tracing::{debug, warn};
use windows::core::Interface;
use windows::Graphics::Imaging::{BitmapAlphaMode, BitmapPixelFormat, SoftwareBitmap};
use windows::Media::Ocr::{OcrEngine, OcrResult};
use windows::Security::Cryptography::CryptographicBuffer;
use windows::Win32::Foundation::{HWND, POINT, RECT};
use windows::Win32::Graphics::Direct3D::{D3D_DRIVER_TYPE_UNKNOWN, D3D_FEATURE_LEVEL_11_0};
use windows::Win32::Graphics::Direct3D11::{
    D3D11CreateDevice, ID3D11Device, ID3D11DeviceContext, ID3D11Texture2D, D3D11_CPU_ACCESS_READ,
    D3D11_CREATE_DEVICE_BGRA_SUPPORT, D3D11_MAPPED_SUBRESOURCE, D3D11_MAP_READ, D3D11_SDK_VERSION,
    D3D11_TEXTURE2D_DESC, D3D11_USAGE_STAGING,
};
use windows::Win32::Graphics::Dwm::{DwmGetWindowAttribute, DWMWA_EXTENDED_FRAME_BOUNDS};
use windows::Win32::Graphics::Dxgi::Common::{DXGI_FORMAT_B8G8R8A8_UNORM, DXGI_SAMPLE_DESC};
use windows::Win32::Graphics::Dxgi::{
    CreateDXGIFactory1, IDXGIFactory1, IDXGIOutput1, IDXGIOutputDuplication, IDXGIResource,
    DXGI_ERROR_ACCESS_LOST, DXGI_ERROR_WAIT_TIMEOUT, DXGI_OUTDUPL_FRAME_INFO,
};
use windows::Win32::Graphics::Gdi::{
    BitBlt, CreateCompatibleBitmap, CreateCompatibleDC, DeleteDC, DeleteObject, GetDC, GetDIBits,
    ReleaseDC, SelectObject, BITMAPINFO, BITMAPINFOHEADER, BI_RGB, DIB_RGB_COLORS, HBITMAP, HDC,
    HGDIOBJ, SRCCOPY,
};
use windows::Win32::Storage::Xps::{PrintWindow, PRINT_WINDOW_FLAGS};
use windows::Win32::UI::WindowsAndMessaging::{
    GetCursorPos, GetSystemMetrics, GetWindowRect, IsIconic, IsWindow, SM_CXSCREEN,
    SM_CXVIRTUALSCREEN, SM_CYSCREEN, SM_CYVIRTUALSCREEN, SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN,
};

/// Errors produced by `skyfall-capture`.
#[derive(Debug, Error)]
pub enum CaptureError {
    #[error("win32 capture call failed: {0}")]
    Win32(#[from] windows::core::Error),
    #[error("no active desktop output found")]
    NoDesktopOutput,
    #[error("gdi capture allocation failed: {0}")]
    Gdi(&'static str),
    #[error("jpeg encoding failed: {0}")]
    Encode(String),
}

/// Active capture backend.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum CaptureBackend {
    DxgiDesktopDuplication,
    GdiBitBltFallback,
}

/// Configuration for dirty-block gating and JPEG compression.
#[derive(Debug, Clone, Copy)]
pub struct CaptureSettings {
    pub block_size: u32,
    pub luma_threshold: u8,
    pub dirty_ratio_gate: f32,
    pub jpeg_quality: u8,
}

impl Default for CaptureSettings {
    fn default() -> Self {
        Self {
            block_size: 16,
            luma_threshold: 12,
            dirty_ratio_gate: 0.005,
            jpeg_quality: 75,
        }
    }
}

/// Result of comparing two `BGRA` frames on a `block_size x block_size` luma grid.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct DirtyAnalysis {
    pub dirty_ratio: f32,
    pub dirty_bbox: Option<RectPx>,
    pub should_emit: bool,
}

/// Perceptual `16x16` luma block delta detector that filters unchanged frames.
#[derive(Debug)]
pub struct DirtyBlockDetector {
    block_size: u32,
    luma_threshold: u8,
    dirty_ratio_gate: f32,
    width: u32,
    height: u32,
    cols: u32,
    rows: u32,
    prev_luma: Vec<u8>,
}

impl DirtyBlockDetector {
    /// Create a new detector with the specified thresholds.
    #[must_use]
    pub fn new(block_size: u32, luma_threshold: u8, dirty_ratio_gate: f32) -> Self {
        Self {
            block_size: block_size.max(4),
            luma_threshold,
            dirty_ratio_gate: dirty_ratio_gate.clamp(0.0, 1.0),
            width: 0,
            height: 0,
            cols: 0,
            rows: 0,
            prev_luma: Vec::new(),
        }
    }

    fn compute_luma_grid(
        &self,
        bgra: &[u8],
        width: u32,
        height: u32,
        cols: u32,
        rows: u32,
    ) -> Vec<u8> {
        let mut current = Vec::with_capacity((cols as usize) * (rows as usize));
        for by in 0..rows {
            let y0 = by * self.block_size;
            let y1 = (y0 + self.block_size).min(height);
            for bx in 0..cols {
                let x0 = bx * self.block_size;
                let x1 = (x0 + self.block_size).min(width);
                let mut sum: u64 = 0;
                let mut samples: u64 = 0;
                let mut py = y0;
                while py < y1 {
                    let row_base = (py as usize) * (width as usize) * 4;
                    let mut px = x0;
                    while px < x1 {
                        let idx = row_base + (px as usize) * 4;
                        let b = u64::from(bgra[idx]);
                        let g = u64::from(bgra[idx + 1]);
                        let r = u64::from(bgra[idx + 2]);
                        sum += (77 * r + 150 * g + 29 * b) >> 8;
                        samples += 1;
                        px += 2;
                    }
                    py += 2;
                }
                let mean = if samples > 0 {
                    (sum / samples) as u8
                } else {
                    0
                };
                current.push(mean);
            }
        }
        current
    }

    /// Analyze a `BGRA` frame buffer against the prior frame and update internal state
    /// when a frame change is emitted.
    #[must_use]
    pub fn analyze_bgra(
        &mut self,
        bgra: &[u8],
        width: u32,
        height: u32,
        origin_x: i32,
        origin_y: i32,
        force_emit: bool,
    ) -> DirtyAnalysis {
        if width == 0 || height == 0 || bgra.len() < (width as usize) * (height as usize) * 4 {
            return DirtyAnalysis {
                dirty_ratio: 0.0,
                dirty_bbox: None,
                should_emit: false,
            };
        }

        let cols = width.div_ceil(self.block_size);
        let rows = height.div_ceil(self.block_size);
        let block_count = (cols as usize) * (rows as usize);
        let current = self.compute_luma_grid(bgra, width, height, cols, rows);

        let resolution_changed =
            self.width != width || self.height != height || self.prev_luma.len() != current.len();

        if resolution_changed {
            self.width = width;
            self.height = height;
            self.cols = cols;
            self.rows = rows;
            self.prev_luma = current;
            return DirtyAnalysis {
                dirty_ratio: 1.0,
                dirty_bbox: Some(RectPx::new(
                    origin_x,
                    origin_y,
                    i32::try_from(width).unwrap_or(i32::MAX),
                    i32::try_from(height).unwrap_or(i32::MAX),
                )),
                should_emit: true,
            };
        }

        let mut dirty_blocks = 0usize;
        let mut min_col = u32::MAX;
        let mut min_row = u32::MAX;
        let mut max_col = 0u32;
        let mut max_row = 0u32;

        for by in 0..rows {
            for bx in 0..cols {
                let idx = (by as usize) * (cols as usize) + (bx as usize);
                if current[idx].abs_diff(self.prev_luma[idx]) >= self.luma_threshold {
                    dirty_blocks += 1;
                    min_col = min_col.min(bx);
                    min_row = min_row.min(by);
                    max_col = max_col.max(bx);
                    max_row = max_row.max(by);
                }
            }
        }

        let dirty_ratio = if block_count > 0 {
            dirty_blocks as f32 / block_count as f32
        } else {
            0.0
        };

        let dirty_bbox = if dirty_blocks > 0 {
            let left_px = min_col * self.block_size;
            let top_px = min_row * self.block_size;
            let right_px = ((max_col + 1) * self.block_size).min(width);
            let bottom_px = ((max_row + 1) * self.block_size).min(height);
            Some(RectPx::new(
                origin_x + i32::try_from(left_px).unwrap_or(0),
                origin_y + i32::try_from(top_px).unwrap_or(0),
                i32::try_from(right_px - left_px).unwrap_or(0),
                i32::try_from(bottom_px - top_px).unwrap_or(0),
            ))
        } else {
            None
        };

        let should_emit = force_emit || dirty_ratio >= self.dirty_ratio_gate;
        if should_emit {
            self.prev_luma = current;
        }

        DirtyAnalysis {
            dirty_ratio,
            dirty_bbox,
            should_emit,
        }
    }
}

/// Query the full virtual desktop bounds across all attached monitors.
#[must_use]
pub fn virtual_screen_rect() -> RectPx {
    // SAFETY: `GetSystemMetrics` is a stateless Win32 query taking predefined metric constants.
    unsafe {
        let vx = GetSystemMetrics(SM_XVIRTUALSCREEN);
        let vy = GetSystemMetrics(SM_YVIRTUALSCREEN);
        let vw = GetSystemMetrics(SM_CXVIRTUALSCREEN);
        let vh = GetSystemMetrics(SM_CYVIRTUALSCREEN);
        if vw > 0 && vh > 0 {
            RectPx::new(vx, vy, vw, vh)
        } else {
            RectPx::new(
                0,
                0,
                GetSystemMetrics(SM_CXSCREEN).max(1),
                GetSystemMetrics(SM_CYSCREEN).max(1),
            )
        }
    }
}

fn unix_timestamp_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |d| u64::try_from(d.as_millis()).unwrap_or(u64::MAX))
}

/// Per-request encode options for [`ScreenCapturer::capture_with_options`].
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct FrameOptions {
    /// Maximum output width in pixels; `0` keeps native resolution. Never upscales.
    pub max_width: u32,
    /// Composite the synthetic high-contrast cursor marker into the encoded frame.
    pub include_cursor: bool,
    /// Draw this window's own rendering over the frame at its place, as if it were in front.
    pub front_hwnd: Option<u64>,
}

impl FrameOptions {
    /// Native resolution with the synthetic cursor composited (the legacy live-stream path).
    pub const NATIVE_WITH_CURSOR: Self = Self {
        max_width: 0,
        include_cursor: true,
        front_hwnd: None,
    };
}

impl Default for FrameOptions {
    fn default() -> Self {
        Self::NATIVE_WITH_CURSOR
    }
}

/// Output dimensions for a `width x height` frame limited to `max_width` (aspect preserved).
///
/// `max_width == 0` or `width <= max_width` keeps the native size (no upscaling). The scaled
/// height is rounded to the nearest pixel and never drops below 1.
#[must_use]
pub fn scaled_dimensions(width: u32, height: u32, max_width: u32) -> (u32, u32) {
    if width == 0 || height == 0 || max_width == 0 || width <= max_width {
        return (width, height);
    }
    let scaled_h =
        (u64::from(height) * u64::from(max_width) + u64::from(width) / 2) / u64::from(width);
    (
        max_width,
        u32::try_from(scaled_h.max(1)).unwrap_or(u32::MAX),
    )
}

/// Convert a tightly packed `BGRA` buffer into a packed `RGB` buffer.
fn bgra_to_rgb(bgra: &[u8], width: u32, height: u32) -> Vec<u8> {
    let pixel_count = (width as usize) * (height as usize);
    let mut rgb = Vec::with_capacity(pixel_count * 3);
    for px in bgra.chunks_exact(4).take(pixel_count) {
        rgb.push(px[2]);
        rgb.push(px[1]);
        rgb.push(px[0]);
    }
    rgb
}

/// Convert `BGRA` to `RGB` and downscale to at most `max_width` (aspect preserved) with a
/// Triangle (bilinear) filter. Returns `(out_width, out_height, rgb_pixels)`.
///
/// # Errors
/// Returns [`CaptureError::Encode`] if the buffer is smaller than `width * height * 4`.
pub fn prepare_rgb_frame(
    bgra: &[u8],
    width: u32,
    height: u32,
    max_width: u32,
) -> Result<(u32, u32, Vec<u8>), CaptureError> {
    let needed = (width as usize)
        .saturating_mul(height as usize)
        .saturating_mul(4);
    if width == 0 || height == 0 || bgra.len() < needed {
        return Err(CaptureError::Encode(format!(
            "BGRA buffer of {} bytes is too small for {width}x{height}",
            bgra.len()
        )));
    }
    let rgb = bgra_to_rgb(bgra, width, height);
    let (out_w, out_h) = scaled_dimensions(width, height, max_width);
    if out_w == width && out_h == height {
        return Ok((width, height, rgb));
    }
    let src: RgbImage = ImageBuffer::from_raw(width, height, rgb).ok_or_else(|| {
        CaptureError::Encode("RGB buffer length mismatch during downscale".to_owned())
    })?;
    let resized = imageops::resize(&src, out_w, out_h, FilterType::Triangle);
    Ok((out_w, out_h, resized.into_raw()))
}

/// Encode a packed `RGB` buffer into JPEG bytes in memory (single encode).
fn encode_rgb_to_jpeg(
    rgb: &[u8],
    width: u32,
    height: u32,
    quality: u8,
) -> Result<Vec<u8>, CaptureError> {
    let pixel_count = (width as usize) * (height as usize);
    let mut out = Vec::with_capacity(pixel_count / 8);
    let mut encoder = JpegEncoder::new_with_quality(&mut out, quality.clamp(20, 100));
    encoder
        .encode(rgb, width, height, ExtendedColorType::Rgb8)
        .map_err(|e| CaptureError::Encode(e.to_string()))?;
    Ok(out)
}

/// Downscale (optional) and JPEG-encode a `BGRA` buffer: one resize, one encode.
/// Returns `(out_width, out_height, jpeg_bytes)`.
///
/// # Errors
/// Returns [`CaptureError::Encode`] on undersized buffers or encoder failure.
pub fn encode_bgra_frame(
    bgra: &[u8],
    width: u32,
    height: u32,
    max_width: u32,
    quality: u8,
) -> Result<(u32, u32, Vec<u8>), CaptureError> {
    let (out_w, out_h, rgb) = prepare_rgb_frame(bgra, width, height, max_width)?;
    let jpeg = encode_rgb_to_jpeg(&rgb, out_w, out_h, quality)?;
    Ok((out_w, out_h, jpeg))
}

/// RAII wrapper for a Win32 screen DC released via `ReleaseDC`.
struct ScreenDcGuard(HDC);

impl Drop for ScreenDcGuard {
    fn drop(&mut self) {
        if !self.0.is_invalid() {
            // SAFETY: `self.0` was returned by `GetDC(None)` and has not been released yet.
            unsafe {
                let _ = ReleaseDC(HWND::default(), self.0);
            }
        }
    }
}

/// RAII wrapper for a memory DC deleted via `DeleteDC`.
struct MemDcGuard(HDC);

impl Drop for MemDcGuard {
    fn drop(&mut self) {
        if !self.0.is_invalid() {
            // SAFETY: `self.0` was created via `CreateCompatibleDC`.
            unsafe {
                let _ = DeleteDC(self.0);
            }
        }
    }
}

/// RAII wrapper for a GDI `HBITMAP` deleted via `DeleteObject`.
struct BitmapGuard(HBITMAP);

impl Drop for BitmapGuard {
    fn drop(&mut self) {
        if !self.0.is_invalid() {
            // SAFETY: `self.0` was created via `CreateCompatibleBitmap` and deselected before drop.
            unsafe {
                let _ = DeleteObject(HGDIOBJ(self.0 .0));
            }
        }
    }
}

/// RAII wrapper restoring the original GDI object selected into an `HDC`.
struct SelectGuard {
    hdc: HDC,
    previous: HGDIOBJ,
}

impl Drop for SelectGuard {
    fn drop(&mut self) {
        if !self.hdc.is_invalid() && !self.previous.is_invalid() {
            // SAFETY: `self.hdc` and `self.previous` remain valid until `SelectGuard` drops.
            unsafe {
                let _ = SelectObject(self.hdc, self.previous);
            }
        }
    }
}

/// RAII guard for releasing an acquired DXGI frame on every exit path.
struct DxgiFrameGuard(IDXGIOutputDuplication);

impl Drop for DxgiFrameGuard {
    fn drop(&mut self) {
        // SAFETY: Called only after a successful `AcquireNextFrame` on the same duplication object.
        unsafe {
            let _ = self.0.ReleaseFrame();
        }
    }
}

/// RAII guard for unmapping a staging `ID3D11Texture2D`.
struct StagingMapGuard<'a> {
    ctx: &'a ID3D11DeviceContext,
    tex: &'a ID3D11Texture2D,
}

impl Drop for StagingMapGuard<'_> {
    fn drop(&mut self) {
        // SAFETY: Called only after a successful `ID3D11DeviceContext::Map` on `self.tex`.
        unsafe {
            self.ctx.Unmap(self.tex, 0);
        }
    }
}

struct DxgiState {
    device: ID3D11Device,
    context: ID3D11DeviceContext,
    duplication: IDXGIOutputDuplication,
    staging: Option<ID3D11Texture2D>,
    bounds: RectPx,
}

impl DxgiState {
    fn try_init() -> Result<Self, CaptureError> {
        // SAFETY: `CreateDXGIFactory1` creates a COM DXGI factory; enumerated adapters/outputs
        // are COM reference-counted wrappers managed by the `windows` crate.
        unsafe {
            let factory: IDXGIFactory1 = CreateDXGIFactory1()?;
            let mut adapter_idx = 0u32;
            while let Ok(adapter) = factory.EnumAdapters1(adapter_idx) {
                let mut output_idx = 0u32;
                while let Ok(output) = adapter.EnumOutputs(output_idx) {
                    let desc = output.GetDesc()?;
                    if desc.AttachedToDesktop.as_bool() {
                        let r = desc.DesktopCoordinates;
                        let bounds = RectPx::new(r.left, r.top, r.right - r.left, r.bottom - r.top);
                        let mut device: Option<ID3D11Device> = None;
                        let mut context: Option<ID3D11DeviceContext> = None;
                        let idxgi_adapter: windows::Win32::Graphics::Dxgi::IDXGIAdapter =
                            adapter.cast()?;
                        let feature_levels = [D3D_FEATURE_LEVEL_11_0];
                        D3D11CreateDevice(
                            &idxgi_adapter,
                            D3D_DRIVER_TYPE_UNKNOWN,
                            None,
                            D3D11_CREATE_DEVICE_BGRA_SUPPORT,
                            Some(&feature_levels),
                            D3D11_SDK_VERSION,
                            Some(&mut device),
                            None,
                            Some(&mut context),
                        )?;
                        if let (Some(dev), Some(ctx)) = (device, context) {
                            let output1: IDXGIOutput1 = output.cast()?;
                            match output1.DuplicateOutput(&dev) {
                                Ok(dupl) => {
                                    debug!(
                                        adapter_idx,
                                        output_idx,
                                        width = bounds.width,
                                        height = bounds.height,
                                        "Initialized DXGI Desktop Duplication"
                                    );
                                    return Ok(Self {
                                        device: dev,
                                        context: ctx,
                                        duplication: dupl,
                                        staging: None,
                                        bounds,
                                    });
                                }
                                Err(err) => {
                                    debug!(
                                        adapter_idx,
                                        output_idx,
                                        ?err,
                                        "DuplicateOutput unsupported on output, probing next"
                                    );
                                }
                            }
                        }
                    }
                    output_idx += 1;
                }
                adapter_idx += 1;
            }
        }
        Err(CaptureError::NoDesktopOutput)
    }

    fn ensure_staging(
        &mut self,
        desc: &D3D11_TEXTURE2D_DESC,
    ) -> Result<&ID3D11Texture2D, CaptureError> {
        let needs_recreate = match &self.staging {
            Some(tex) => {
                // SAFETY: `tex` is a valid `ID3D11Texture2D` owned by `self`.
                let mut cur = D3D11_TEXTURE2D_DESC::default();
                unsafe { tex.GetDesc(&mut cur) };
                cur.Width != desc.Width || cur.Height != desc.Height
            }
            None => true,
        };
        if needs_recreate {
            let staging_desc = D3D11_TEXTURE2D_DESC {
                Width: desc.Width,
                Height: desc.Height,
                MipLevels: 1,
                ArraySize: 1,
                Format: DXGI_FORMAT_B8G8R8A8_UNORM,
                SampleDesc: DXGI_SAMPLE_DESC {
                    Count: 1,
                    Quality: 0,
                },
                Usage: D3D11_USAGE_STAGING,
                BindFlags: 0,
                CPUAccessFlags: D3D11_CPU_ACCESS_READ.0 as u32,
                MiscFlags: 0,
            };
            let mut tex: Option<ID3D11Texture2D> = None;
            // SAFETY: `self.device` is live and `staging_desc` specifies a valid 2D staging texture.
            unsafe {
                self.device
                    .CreateTexture2D(&staging_desc, None, Some(&mut tex))?;
            }
            self.staging = tex;
        }
        self.staging
            .as_ref()
            .ok_or(CaptureError::Gdi("failed to create staging texture"))
    }

    fn grab_bgra(
        &mut self,
        timeout_ms: u32,
        out_buf: &mut Vec<u8>,
    ) -> Result<Option<(u32, u32, RectPx)>, CaptureError> {
        let mut frame_info = DXGI_OUTDUPL_FRAME_INFO::default();
        let mut resource: Option<IDXGIResource> = None;
        // SAFETY: Valid COM call on `self.duplication` with stack-allocated output structs.
        let acquire_res = unsafe {
            self.duplication
                .AcquireNextFrame(timeout_ms, &mut frame_info, &mut resource)
        };
        if let Err(err) = acquire_res {
            if err.code() == DXGI_ERROR_WAIT_TIMEOUT {
                return Ok(None);
            }
            return Err(CaptureError::Win32(err));
        }

        let _frame_guard = DxgiFrameGuard(self.duplication.clone());
        let res = resource.ok_or(CaptureError::NoDesktopOutput)?;
        let gpu_tex: ID3D11Texture2D = res.cast()?;
        let mut desc = D3D11_TEXTURE2D_DESC::default();
        // SAFETY: `gpu_tex` is a valid texture acquired from DXGI.
        unsafe { gpu_tex.GetDesc(&mut desc) };
        if desc.Format != DXGI_FORMAT_B8G8R8A8_UNORM {
            return Err(CaptureError::Gdi(
                "DXGI desktop format is not BGRA8 (e.g. HDR)",
            ));
        }

        let _ = self.ensure_staging(&desc)?;
        let staging = self
            .staging
            .as_ref()
            .ok_or(CaptureError::Gdi("missing staging texture"))?;

        // SAFETY: Copying compatible GPU texture to staging texture on the owning device context.
        unsafe {
            self.context.CopyResource(staging, &gpu_tex);
        }

        let mut mapped = D3D11_MAPPED_SUBRESOURCE::default();
        // SAFETY: `staging` was created with `D3D11_USAGE_STAGING | D3D11_CPU_ACCESS_READ`.
        unsafe {
            self.context
                .Map(staging, 0, D3D11_MAP_READ, 0, Some(&mut mapped))?;
        }
        let _map_guard = StagingMapGuard {
            ctx: &self.context,
            tex: staging,
        };

        let width = desc.Width;
        let height = desc.Height;
        let row_bytes = (width as usize) * 4;
        let total_bytes = row_bytes * (height as usize);
        out_buf.resize(total_bytes, 0);

        let src_ptr = mapped.pData.cast::<u8>();
        let src_pitch = mapped.RowPitch as usize;
        if src_ptr.is_null() || src_pitch < row_bytes {
            return Err(CaptureError::Gdi(
                "DXGI mapped staging pointer null or row pitch smaller than row width",
            ));
        }
        // SAFETY: `mapped.pData` is non-null with `src_pitch >= row_bytes`, pointing to at least
        // `height * mapped.RowPitch` readable bytes until `_map_guard` drops; `out_buf` is `height * row_bytes`.
        unsafe {
            for y in 0..(height as usize) {
                let src_row = std::slice::from_raw_parts(src_ptr.add(y * src_pitch), row_bytes);
                let dst_row = &mut out_buf[y * row_bytes..(y + 1) * row_bytes];
                dst_row.copy_from_slice(src_row);
            }
        }

        Ok(Some((width, height, self.bounds)))
    }
}

fn capture_gdi_virtual_screen(out_buf: &mut Vec<u8>) -> Result<(u32, u32, RectPx), CaptureError> {
    let bounds = virtual_screen_rect();
    let width = u32::try_from(bounds.width.max(1)).unwrap_or(1);
    let height = u32::try_from(bounds.height.max(1)).unwrap_or(1);
    let width_i32 = i32::try_from(width).unwrap_or(i32::MAX);
    let height_i32 = i32::try_from(height).unwrap_or(i32::MAX);

    // SAFETY: Win32 GDI handles are immediately wrapped in RAII `Drop` guards (`ScreenDcGuard`,
    // `MemDcGuard`, `BitmapGuard`, `SelectGuard`) guaranteeing cleanup on every return path.
    unsafe {
        let screen_dc = ScreenDcGuard(GetDC(HWND::default()));
        if screen_dc.0.is_invalid() {
            return Err(CaptureError::Gdi("GetDC(NULL) returned null"));
        }

        let mem_dc = MemDcGuard(CreateCompatibleDC(screen_dc.0));
        if mem_dc.0.is_invalid() {
            return Err(CaptureError::Gdi("CreateCompatibleDC failed"));
        }

        let bitmap = BitmapGuard(CreateCompatibleBitmap(screen_dc.0, width_i32, height_i32));
        if bitmap.0.is_invalid() {
            return Err(CaptureError::Gdi("CreateCompatibleBitmap failed"));
        }

        let prev = SelectObject(mem_dc.0, HGDIOBJ(bitmap.0 .0));
        if prev.is_invalid() {
            return Err(CaptureError::Gdi("SelectObject failed"));
        }
        let sel_guard = SelectGuard {
            hdc: mem_dc.0,
            previous: prev,
        };

        BitBlt(
            mem_dc.0,
            0,
            0,
            width_i32,
            height_i32,
            screen_dc.0,
            bounds.x,
            bounds.y,
            SRCCOPY,
        )?;
        // MSDN requires `bitmap` to be deselected from `mem_dc` before calling `GetDIBits`.
        drop(sel_guard);

        let mut bmi = BITMAPINFO::default();
        bmi.bmiHeader.biSize = u32::try_from(std::mem::size_of::<BITMAPINFOHEADER>()).unwrap_or(40);
        bmi.bmiHeader.biWidth = width_i32;
        // Negative height requests top-down DIB ordering matching DXGI layout.
        bmi.bmiHeader.biHeight = -height_i32;
        bmi.bmiHeader.biPlanes = 1;
        bmi.bmiHeader.biBitCount = 32;
        bmi.bmiHeader.biCompression = BI_RGB.0;

        out_buf.resize((width as usize) * (height as usize) * 4, 0);
        let lines = GetDIBits(
            mem_dc.0,
            bitmap.0,
            0,
            height,
            Some(out_buf.as_mut_ptr().cast()),
            &mut bmi,
            DIB_RGB_COLORS,
        );
        if lines == 0 {
            return Err(CaptureError::Gdi("GetDIBits returned 0 scanlines"));
        }
    }

    Ok((width, height, bounds))
}

/// Ask the window to render itself (`PW_RENDERFULLCONTENT`, which also covers DirectX and
/// browser content). Works while the window is covered; not while it is minimized.
const PW_RENDERFULLCONTENT: PRINT_WINDOW_FLAGS = PRINT_WINDOW_FLAGS(2);

/// The visible frame of window `hwnd` as BGRA pixels, rendered by the window itself, and its
/// rectangle in virtual-desktop pixels.
///
/// # Errors
/// Returns [`CaptureError::Gdi`] for a missing or minimized window or a failed render.
pub fn print_window_bgra(hwnd: u64) -> Result<(RectPx, Vec<u8>), CaptureError> {
    let handle = HWND(hwnd as usize as *mut _);
    let mut outer = RECT::default();
    let mut visible = RECT::default();
    // SAFETY: `handle` is only an identifier passed to read-only Win32 queries (a stale handle
    // makes them fail); both RECTs are stack locals that outlive the synchronous calls.
    unsafe {
        if !IsWindow(handle).as_bool() || IsIconic(handle).as_bool() {
            return Err(CaptureError::Gdi("window is gone or minimized"));
        }
        GetWindowRect(handle, &raw mut outer)?;
        if DwmGetWindowAttribute(
            handle,
            DWMWA_EXTENDED_FRAME_BOUNDS,
            (&raw mut visible).cast(),
            u32::try_from(std::mem::size_of::<RECT>()).unwrap_or(16),
        )
        .is_err()
        {
            visible = outer;
        }
    }
    let full_w = outer.right.saturating_sub(outer.left);
    let full_h = outer.bottom.saturating_sub(outer.top);
    if full_w <= 0 || full_h <= 0 || full_w > 16_384 || full_h > 16_384 {
        return Err(CaptureError::Gdi("window has no drawable area"));
    }
    let mut full = vec![0u8; (full_w as usize) * (full_h as usize) * 4];
    // SAFETY: Every GDI handle is wrapped in an RAII guard (`ScreenDcGuard`, `MemDcGuard`,
    // `BitmapGuard`, `SelectGuard`) that releases it on every return path; `full` is sized for
    // exactly `full_w * full_h` 32-bit pixels, matching the DIB header passed to `GetDIBits`.
    unsafe {
        let screen_dc = ScreenDcGuard(GetDC(HWND::default()));
        if screen_dc.0.is_invalid() {
            return Err(CaptureError::Gdi("GetDC(NULL) returned null"));
        }
        let mem_dc = MemDcGuard(CreateCompatibleDC(screen_dc.0));
        if mem_dc.0.is_invalid() {
            return Err(CaptureError::Gdi("CreateCompatibleDC failed"));
        }
        let bitmap = BitmapGuard(CreateCompatibleBitmap(screen_dc.0, full_w, full_h));
        if bitmap.0.is_invalid() {
            return Err(CaptureError::Gdi("CreateCompatibleBitmap failed"));
        }
        let prev = SelectObject(mem_dc.0, HGDIOBJ(bitmap.0 .0));
        if prev.is_invalid() {
            return Err(CaptureError::Gdi("SelectObject failed"));
        }
        let sel_guard = SelectGuard {
            hdc: mem_dc.0,
            previous: prev,
        };
        if !PrintWindow(handle, mem_dc.0, PW_RENDERFULLCONTENT).as_bool() {
            return Err(CaptureError::Gdi("PrintWindow failed"));
        }
        // MSDN requires `bitmap` to be deselected from `mem_dc` before calling `GetDIBits`.
        drop(sel_guard);
        let mut bmi = BITMAPINFO::default();
        bmi.bmiHeader.biSize = u32::try_from(std::mem::size_of::<BITMAPINFOHEADER>()).unwrap_or(40);
        bmi.bmiHeader.biWidth = full_w;
        bmi.bmiHeader.biHeight = -full_h;
        bmi.bmiHeader.biPlanes = 1;
        bmi.bmiHeader.biBitCount = 32;
        bmi.bmiHeader.biCompression = BI_RGB.0;
        let lines = GetDIBits(
            mem_dc.0,
            bitmap.0,
            0,
            u32::try_from(full_h).unwrap_or(0),
            Some(full.as_mut_ptr().cast()),
            &mut bmi,
            DIB_RGB_COLORS,
        );
        if lines == 0 {
            return Err(CaptureError::Gdi("GetDIBits returned 0 scanlines"));
        }
    }
    // Keep only the visible frame: Windows 11 adds invisible resize borders around it.
    let crop = RectPx::new(
        visible.left.max(outer.left),
        visible.top.max(outer.top),
        visible
            .right
            .min(outer.right)
            .saturating_sub(visible.left.max(outer.left)),
        visible
            .bottom
            .min(outer.bottom)
            .saturating_sub(visible.top.max(outer.top)),
    );
    if crop.width <= 0 || crop.height <= 0 {
        return Err(CaptureError::Gdi("window has no visible frame"));
    }
    let (ox, oy) = (
        (crop.x - outer.left) as usize,
        (crop.y - outer.top) as usize,
    );
    let (cw, ch, fw) = (crop.width as usize, crop.height as usize, full_w as usize);
    let mut pixels = Vec::with_capacity(cw * ch * 4);
    for row in 0..ch {
        let start = ((oy + row) * fw + ox) * 4;
        pixels.extend_from_slice(&full[start..start + cw * 4]);
    }
    Ok((crop, pixels))
}

/// Copy `src` (a `rect.width` x `rect.height` BGRA image placed at `rect` in virtual-desktop
/// pixels) into `dst`, a `width` x `height` frame whose top-left is `bounds`. Clipped to the
/// frame (so negative coordinates on left/top monitors work). Returns the pixels copied.
pub fn paste_bgra(
    dst: &mut [u8],
    width: u32,
    height: u32,
    bounds: RectPx,
    src: &[u8],
    rect: RectPx,
) -> usize {
    let (w, h) = (i64::from(width), i64::from(height));
    let (sw, sh) = (i64::from(rect.width), i64::from(rect.height));
    if w <= 0 || h <= 0 || sw <= 0 || sh <= 0 {
        return 0;
    }
    let fits = |len: usize, area: i64| i64::try_from(len).is_ok_and(|n| n >= area * 4);
    if !fits(dst.len(), w * h) || !fits(src.len(), sw * sh) {
        return 0;
    }
    let left = i64::from(rect.x) - i64::from(bounds.x);
    let top = i64::from(rect.y) - i64::from(bounds.y);
    let (x0, x1) = (left.max(0), (left + sw).min(w));
    let (y0, y1) = (top.max(0), (top + sh).min(h));
    if x0 >= x1 || y0 >= y1 {
        return 0;
    }
    let run = ((x1 - x0) * 4) as usize;
    for y in y0..y1 {
        let d = ((y * w + x0) * 4) as usize;
        let s = (((y - top) * sw + (x0 - left)) * 4) as usize;
        dst[d..d + run].copy_from_slice(&src[s..s + run]);
    }
    ((x1 - x0) * (y1 - y0)) as usize
}

/// IPC must answer even on a static desktop. Advance the stream revision only
/// on a perceptual change, independent of other stream requests.
struct FrameHistory {
    detector: DirtyBlockDetector,
    revision: u64,
}

impl FrameHistory {
    fn new(settings: &CaptureSettings) -> Self {
        Self {
            detector: DirtyBlockDetector::new(
                settings.block_size,
                settings.luma_threshold,
                settings.dirty_ratio_gate,
            ),
            revision: 0,
        }
    }

    fn observe(&mut self, pixels: &[u8], width: u32, height: u32, bounds: RectPx) -> DirtyAnalysis {
        let analysis = self
            .detector
            .analyze_bgra(pixels, width, height, bounds.x, bounds.y, false);
        if analysis.should_emit && analysis.dirty_bbox.is_some() {
            self.revision = self.revision.saturating_add(1);
        }
        analysis
    }
}

/// Real-time desktop capturer with automatic `DXGI` -> `GDI` fallback and dirty gating.
/// Supplies the physical virtual-desktop rectangles that must be flattened to neutral grey in
/// every frame sent to the brain (the daemon wires this to the overlay's occupied rectangles).
pub type MaskProvider = std::sync::Arc<dyn Fn() -> Vec<RectPx> + Send + Sync>;

/// Neutral grey (`0x80` per channel) painted over masked overlay regions.
pub const MASK_GREY: u8 = 0x80;
/// Pixels each masked rectangle is inflated by on every side.
pub const MASK_INFLATE_PX: i32 = 4;

/// Flatten every rectangle in `rects` (virtual-desktop px, inflated by `inflate`) to flat
/// `0x808080` opaque BGRA inside `buf`, a `width` x `height` frame whose top-left is
/// `bounds.x/y` (which may be negative on secondary displays). Rectangles are clipped to the
/// frame; returns the number of pixels painted.
pub fn mask_rects_bgra(
    buf: &mut [u8],
    width: u32,
    height: u32,
    bounds: RectPx,
    rects: &[RectPx],
    inflate: i32,
) -> usize {
    let (w, h) = (i64::from(width), i64::from(height));
    if w == 0 || h == 0 || buf.len() < (w * h * 4) as usize {
        return 0;
    }
    let mut painted = 0usize;
    for r in rects {
        if r.width <= 0 || r.height <= 0 {
            continue;
        }
        let x0 = (i64::from(r.x) - i64::from(inflate) - i64::from(bounds.x)).clamp(0, w);
        let y0 = (i64::from(r.y) - i64::from(inflate) - i64::from(bounds.y)).clamp(0, h);
        let x1 = (i64::from(r.x) + i64::from(r.width) + i64::from(inflate) - i64::from(bounds.x))
            .clamp(0, w);
        let y1 = (i64::from(r.y) + i64::from(r.height) + i64::from(inflate) - i64::from(bounds.y))
            .clamp(0, h);
        if x0 >= x1 || y0 >= y1 {
            continue;
        }
        for y in y0..y1 {
            let start = ((y * w + x0) * 4) as usize;
            let end = ((y * w + x1) * 4) as usize;
            for px in buf[start..end].chunks_exact_mut(4) {
                px.copy_from_slice(&[MASK_GREY, MASK_GREY, MASK_GREY, 0xFF]);
            }
            painted += (x1 - x0) as usize;
        }
    }
    painted
}

pub struct ScreenCapturer {
    settings: CaptureSettings,
    dxgi: Option<DxgiState>,
    allow_dxgi_recovery: bool,
    dxgi_retry_after: Option<Instant>,
    backend: CaptureBackend,
    live: FrameHistory,
    grounding: FrameHistory,
    bgra_scratch: Vec<u8>,
    mask_provider: Option<MaskProvider>,
    last_width: u32,
    last_height: u32,
    last_bounds: RectPx,
    last_capture_instant: Option<Instant>,
    ocr_engine: Option<OcrEngine>,
}

impl ScreenCapturer {
    /// Install the provider of rectangles to mask in every captured frame.
    pub fn set_mask_provider(&mut self, provider: MaskProvider) {
        self.mask_provider = Some(provider);
    }

    /// Initialize capture using DXGI Desktop Duplication, transparently falling back
    /// to GDI `BitBlt` if DXGI duplication is unavailable.
    #[must_use]
    pub fn new(settings: CaptureSettings) -> Self {
        let vscreen = virtual_screen_rect();
        let (dxgi, allow_dxgi_recovery, backend) = match DxgiState::try_init() {
            Ok(state) if state.bounds == vscreen => {
                (Some(state), true, CaptureBackend::DxgiDesktopDuplication)
            }
            Ok(state) => {
                warn!(
                    dxgi_bounds = ?state.bounds,
                    virtual_screen = ?vscreen,
                    "Multi-monitor virtual desktop differs from single DXGI output; using full-virtual GDI BitBlt"
                );
                (None, false, CaptureBackend::GdiBitBltFallback)
            }
            Err(err) => {
                warn!(
                    ?err,
                    "DXGI Desktop Duplication unavailable; using GDI BitBlt fallback"
                );
                (None, true, CaptureBackend::GdiBitBltFallback)
            }
        };
        let live = FrameHistory::new(&settings);
        let grounding = FrameHistory::new(&settings);
        let ocr_engine = OcrEngine::TryCreateFromUserProfileLanguages().ok();
        let dxgi_retry_after = if dxgi.is_none() && allow_dxgi_recovery {
            Some(Instant::now() + Duration::from_secs(2))
        } else {
            None
        };
        Self {
            settings,
            dxgi,
            allow_dxgi_recovery,
            dxgi_retry_after,
            backend,
            live,
            grounding,
            bgra_scratch: Vec::new(),
            mask_provider: None,
            last_width: 0,
            last_height: 0,
            last_bounds: vscreen,
            last_capture_instant: None,
            ocr_engine,
        }
    }

    /// Return the currently active capture backend.
    #[must_use]
    pub const fn backend(&self) -> CaptureBackend {
        self.backend
    }

    fn try_gdi_with_cached_fallback(
        &mut self,
        allow_cached_on_err: bool,
    ) -> Result<(u32, u32, RectPx), CaptureError> {
        match capture_gdi_virtual_screen(&mut self.bgra_scratch) {
            Ok(res) => Ok(res),
            Err(err) => {
                let expected = (self.last_width as usize)
                    .saturating_mul(self.last_height as usize)
                    .saturating_mul(4);
                if allow_cached_on_err
                    && self.last_width > 0
                    && self.last_height > 0
                    && expected > 0
                    && self.bgra_scratch.len() == expected
                {
                    debug!(
                        ?err,
                        "Transient GDI capture failure (secure desktop/UAC); reusing last frame"
                    );
                    Ok((self.last_width, self.last_height, self.last_bounds))
                } else {
                    Err(err)
                }
            }
        }
    }

    fn grab_raw_bgra(
        &mut self,
        timeout_ms: u32,
        fallback_to_gdi: bool,
    ) -> Result<Option<(u32, u32, RectPx)>, CaptureError> {
        if self.dxgi.is_none()
            && self.allow_dxgi_recovery
            && self.dxgi_retry_after.is_some_and(|t| Instant::now() >= t)
        {
            match DxgiState::try_init() {
                Ok(state) if state.bounds == virtual_screen_rect() => {
                    debug!("Recovered DXGI Desktop Duplication backend");
                    self.dxgi = Some(state);
                    self.backend = CaptureBackend::DxgiDesktopDuplication;
                    self.dxgi_retry_after = None;
                }
                _ => {
                    self.dxgi_retry_after = Some(Instant::now() + Duration::from_secs(2));
                }
            }
        }

        let captured = if let Some(dxgi) = &mut self.dxgi {
            match dxgi.grab_bgra(timeout_ms, &mut self.bgra_scratch) {
                Ok(Some(res)) => res,
                Ok(None) => {
                    if !fallback_to_gdi {
                        return Ok(None);
                    }
                    self.try_gdi_with_cached_fallback(true)?
                }
                Err(CaptureError::Win32(err)) if err.code() == DXGI_ERROR_ACCESS_LOST => {
                    warn!("DXGI_ERROR_ACCESS_LOST; falling back to GDI capture with periodic recovery");
                    self.dxgi = None;
                    self.backend = CaptureBackend::GdiBitBltFallback;
                    self.dxgi_retry_after = Some(Instant::now() + Duration::from_secs(2));
                    self.try_gdi_with_cached_fallback(true)?
                }
                Err(err) => {
                    warn!(?err, "DXGI frame grab failed; switching to GDI fallback");
                    self.dxgi = None;
                    self.backend = CaptureBackend::GdiBitBltFallback;
                    self.dxgi_retry_after = Some(Instant::now() + Duration::from_secs(2));
                    self.try_gdi_with_cached_fallback(true)?
                }
            }
        } else {
            self.try_gdi_with_cached_fallback(fallback_to_gdi)?
        };
        let (width, height, bounds) = captured;
        if let Some(provider) = &self.mask_provider {
            // Overlay windows are flattened to grey before anything reads the frame (JPEG for
            // the brain, OCR, dirty-block hashing), so the brain never sees its own overlay.
            let rects = provider();
            if !rects.is_empty() {
                mask_rects_bgra(
                    &mut self.bgra_scratch,
                    width,
                    height,
                    bounds,
                    &rects,
                    MASK_INFLATE_PX,
                );
            }
        }
        self.last_width = width;
        self.last_height = height;
        self.last_bounds = bounds;
        self.last_capture_instant = Some(Instant::now());
        Ok(Some(captured))
    }

    /// Capture one frame; returns `Ok(None)` if unchanged or DXGI timed out with no new DWM frame.
    ///
    /// Composites the live pointer cursor into the streamed frame so multimodal models track
    /// pointer position accurately while restoring clean BGRA pixels for local `WinRT` OCR.
    /// Equivalent to [`Self::capture_with_options`] with [`FrameOptions::NATIVE_WITH_CURSOR`].
    ///
    /// # Errors
    /// Returns [`CaptureError`] if both DXGI and GDI fallback fail.
    pub fn capture_if_dirty(
        &mut self,
        timeout_ms: u32,
        force_emit: bool,
    ) -> Result<Option<FramePacket>, CaptureError> {
        self.capture_with_options(timeout_ms, force_emit, FrameOptions::NATIVE_WITH_CURSOR)
    }

    /// Capture one frame with explicit downscale / cursor options.
    ///
    /// Dirty gating is identical to [`Self::capture_if_dirty`]: without `force_emit` the frame is
    /// only encoded when the perceptual luma delta passes the configured gate, otherwise
    /// `Ok(None)`. Gating runs on the full-resolution, clean buffer before compositing any
    /// cursor marker, then the frame is downscaled in Rust to `max_width` (aspect
    /// preserved, `0` = native) and JPEG-encoded exactly once. The returned packet's
    /// `width`/`height` describe the encoded image.
    ///
    /// # Errors
    /// Returns [`CaptureError`] if both DXGI and GDI fallback fail or encoding fails.
    pub fn capture_with_options(
        &mut self,
        timeout_ms: u32,
        force_emit: bool,
        options: FrameOptions,
    ) -> Result<Option<FramePacket>, CaptureError> {
        let Some((width, height, bounds)) = self.grab_raw_bgra(timeout_ms, force_emit)? else {
            return Ok(None);
        };
        // Post-action and video compare the same monotonically increasing revision,
        // even if video sampled the action before the post-action request.
        let history = if options.include_cursor {
            &mut self.live
        } else {
            &mut self.grounding
        };
        let analysis = history.observe(&self.bgra_scratch, width, height, bounds);
        if !force_emit && !analysis.should_emit {
            return Ok(None);
        }
        if let Some(hwnd) = options.front_hwnd {
            // Compose on a copy: `bgra_scratch` must stay the real screen for cached OCR.
            let mut composed = self.bgra_scratch.clone();
            match print_window_bgra(hwnd) {
                Ok((rect, pixels)) => {
                    paste_bgra(&mut composed, width, height, bounds, &pixels, rect);
                }
                Err(err) => tracing::debug!(%err, hwnd, "window render unavailable; frame as seen"),
            }
            if options.include_cursor {
                let mut cursor_pt = POINT::default();
                // SAFETY: `GetCursorPos` writes to a stack-allocated `POINT` owned by this frame.
                if unsafe { GetCursorPos(&raw mut cursor_pt).is_ok() } {
                    // A copy: nothing to restore afterwards.
                    let _ = composite_cursor_marker(
                        &mut composed,
                        width,
                        height,
                        cursor_pt.x.saturating_sub(bounds.x),
                        cursor_pt.y.saturating_sub(bounds.y),
                    );
                }
            }
            let (out_w, out_h, jpeg) = encode_bgra_frame(
                &composed,
                width,
                height,
                options.max_width,
                self.settings.jpeg_quality,
            )?;
            return Ok(Some(FramePacket {
                seq: history.revision,
                timestamp_ms: unix_timestamp_ms(),
                width: out_w,
                height: out_h,
                dirty_ratio: analysis.dirty_ratio,
                dirty_bbox: analysis.dirty_bbox,
                format: ImageFormat::Jpeg,
                data: ByteBuf::from(jpeg),
            }));
        }
        let saved_cursor = if options.include_cursor {
            let mut cursor_pt = POINT::default();
            // SAFETY: `GetCursorPos` writes to a stack-allocated `POINT` owned by this frame.
            if unsafe { GetCursorPos(&raw mut cursor_pt).is_ok() } {
                let rel_x = cursor_pt.x.saturating_sub(bounds.x);
                let rel_y = cursor_pt.y.saturating_sub(bounds.y);
                composite_cursor_marker(&mut self.bgra_scratch, width, height, rel_x, rel_y)
            } else {
                Vec::new()
            }
        } else {
            Vec::new()
        };

        let encoded = encode_bgra_frame(
            &self.bgra_scratch,
            width,
            height,
            options.max_width,
            self.settings.jpeg_quality,
        );
        // Always restore original pixels so `bgra_scratch` stays clean for cached WinRT OCR.
        restore_cursor_pixels(&mut self.bgra_scratch, &saved_cursor);

        let (out_w, out_h, jpeg) = encoded?;
        Ok(Some(FramePacket {
            seq: history.revision,
            timestamp_ms: unix_timestamp_ms(),
            width: out_w,
            height: out_h,
            dirty_ratio: analysis.dirty_ratio,
            dirty_bbox: analysis.dirty_bbox,
            format: ImageFormat::Jpeg,
            data: ByteBuf::from(jpeg),
        }))
    }

    /// Run hardware-accelerated `WinRT` `Windows.Media.Ocr` directly on the raw `BGRA8` buffer.
    ///
    /// # Errors
    /// Returns [`CaptureError`] if desktop capture fails; returns `Ok((0, vec![]))` gracefully if
    /// no Windows OCR language pack is active.
    pub fn recognize_screen_ocr(&mut self) -> Result<(u32, Vec<OcrWordBox>), CaptureError> {
        let Some(engine) = self.ocr_engine.clone() else {
            return Ok((0, Vec::new()));
        };
        let t0 = Instant::now();
        let (width, height, bounds) = self.fresh_bgra_for_ocr()?;

        let max_dim = OcrEngine::MaxImageDimension().unwrap_or(4096).max(64);
        let mut stride: u32 = 1;
        while (width.div_ceil(stride) > max_dim || height.div_ceil(stride) > max_dim) && stride < 16
        {
            stride = stride.saturating_mul(2);
        }
        let (ocr_w, ocr_h, downscaled): (u32, u32, Vec<u8>) = if stride > 1 {
            downscale_bgra_stride(&self.bgra_scratch, width, height, stride)
        } else {
            (width, height, Vec::new())
        };
        let pixels = if downscaled.is_empty() {
            &self.bgra_scratch
        } else {
            &downscaled
        };
        let ocr_res = run_ocr(&engine, pixels, ocr_w, ocr_h)?;
        #[allow(clippy::cast_precision_loss)]
        let scale = stride as f32;
        let words = extract_ocr_word_boxes(&ocr_res, scale, (bounds.x, bounds.y))?;
        let elapsed_ms = u32::try_from(t0.elapsed().as_millis()).unwrap_or(u32::MAX);
        Ok((elapsed_ms, words))
    }

    /// OCR of one virtual-desktop rectangle only. Small areas are enlarged 2x first, which lets
    /// Windows OCR read small interface text; word boxes come back in desktop pixels.
    ///
    /// # Errors
    /// Returns [`CaptureError`] if desktop capture fails; an area off the screen or with no OCR
    /// language pack gives `Ok((elapsed, vec![]))`.
    pub fn recognize_region_ocr(
        &mut self,
        region: RectPx,
    ) -> Result<(u32, Vec<OcrWordBox>), CaptureError> {
        let Some(engine) = self.ocr_engine.clone() else {
            return Ok((0, Vec::new()));
        };
        let t0 = Instant::now();
        let (width, height, bounds) = self.fresh_bgra_for_ocr()?;
        let Some((cx, cy, cw, ch)) = crop_in_capture(region, bounds, width, height) else {
            let elapsed_ms = u32::try_from(t0.elapsed().as_millis()).unwrap_or(u32::MAX);
            return Ok((elapsed_ms, Vec::new()));
        };
        let crop = copy_bgra_rect(&self.bgra_scratch, width, (cx, cy, cw, ch));
        let max_dim = OcrEngine::MaxImageDimension().unwrap_or(4096).max(64);
        let enlarge =
            cw.max(ch) <= REGION_OCR_ENLARGE_MAX_SIDE && cw * 2 <= max_dim && ch * 2 <= max_dim;
        let mut stride: u32 = 1;
        while !enlarge
            && (cw.div_ceil(stride) > max_dim || ch.div_ceil(stride) > max_dim)
            && stride < 16
        {
            stride = stride.saturating_mul(2);
        }
        let (ocr_w, ocr_h, pixels, scale) = if enlarge {
            let (w2, h2, big) = upscale_bgra_2x(&crop, cw, ch);
            (w2, h2, big, 0.5_f32)
        } else if stride > 1 {
            let (dw, dh, small) = downscale_bgra_stride(&crop, cw, ch, stride);
            #[allow(clippy::cast_precision_loss)]
            let s = stride as f32;
            (dw, dh, small, s)
        } else {
            (cw, ch, crop, 1.0_f32)
        };
        let ocr_res = run_ocr(&engine, &pixels, ocr_w, ocr_h)?;
        let origin = (
            bounds
                .x
                .saturating_add(i32::try_from(cx).unwrap_or(i32::MAX)),
            bounds
                .y
                .saturating_add(i32::try_from(cy).unwrap_or(i32::MAX)),
        );
        let words = extract_ocr_word_boxes(&ocr_res, scale, origin)?;
        let elapsed_ms = u32::try_from(t0.elapsed().as_millis()).unwrap_or(u32::MAX);
        Ok((elapsed_ms, words))
    }

    /// The desktop pixels in `bgra_scratch`: the last capture when under 350 ms old, else a new one.
    fn fresh_bgra_for_ocr(&mut self) -> Result<(u32, u32, RectPx), CaptureError> {
        let cached_bytes = (self.last_width as usize)
            .saturating_mul(self.last_height as usize)
            .saturating_mul(4);
        let fresh = self.last_capture_instant.is_some_and(|ts| {
            ts.elapsed().as_millis() <= 350
                && cached_bytes > 0
                && self.bgra_scratch.len() == cached_bytes
        });
        let (width, height, bounds) = if fresh {
            (self.last_width, self.last_height, self.last_bounds)
        } else {
            self.grab_raw_bgra(25, true)?.unwrap_or((
                self.last_width,
                self.last_height,
                self.last_bounds,
            ))
        };
        let expected_len = (width as usize)
            .saturating_mul(height as usize)
            .saturating_mul(4);
        if width == 0 || height == 0 || expected_len == 0 || self.bgra_scratch.len() != expected_len
        {
            return Err(CaptureError::Gdi(
                "Capture scratch buffer size mismatch before OCR",
            ));
        }
        Ok((width, height, bounds))
    }
}

/// Regions up to this size (pixels, longest side) are enlarged 2x before OCR.
const REGION_OCR_ENLARGE_MAX_SIDE: u32 = 900;

fn run_ocr(
    engine: &OcrEngine,
    pixels: &[u8],
    width: u32,
    height: u32,
) -> Result<OcrResult, CaptureError> {
    let ibuf = CryptographicBuffer::CreateFromByteArray(pixels)?;
    let soft_bmp = SoftwareBitmap::CreateCopyWithAlphaFromBuffer(
        &ibuf,
        BitmapPixelFormat::Bgra8,
        i32::try_from(width.max(1)).unwrap_or(1),
        i32::try_from(height.max(1)).unwrap_or(1),
        BitmapAlphaMode::Ignore,
    )?;
    Ok(engine.RecognizeAsync(&soft_bmp)?.get()?)
}

/// `region` (virtual-desktop pixels) as `(x, y, w, h)` inside a `width` x `height` capture whose
/// top-left is at `bounds`. None when they do not overlap or the overlap is too small to read.
#[must_use]
pub fn crop_in_capture(
    region: RectPx,
    bounds: RectPx,
    width: u32,
    height: u32,
) -> Option<(u32, u32, u32, u32)> {
    let w = i64::from(width);
    let h = i64::from(height);
    let x0 = (i64::from(region.x) - i64::from(bounds.x)).clamp(0, w);
    let y0 = (i64::from(region.y) - i64::from(bounds.y)).clamp(0, h);
    let x1 = (i64::from(region.x) + i64::from(region.width) - i64::from(bounds.x)).clamp(0, w);
    let y1 = (i64::from(region.y) + i64::from(region.height) - i64::from(bounds.y)).clamp(0, h);
    if x1 - x0 < 8 || y1 - y0 < 8 {
        return None;
    }
    Some((
        u32::try_from(x0).ok()?,
        u32::try_from(y0).ok()?,
        u32::try_from(x1 - x0).ok()?,
        u32::try_from(y1 - y0).ok()?,
    ))
}

/// Copy the `(x, y, w, h)` rectangle out of a tightly packed BGRA buffer `width` pixels wide.
#[must_use]
pub fn copy_bgra_rect(src: &[u8], width: u32, rect: (u32, u32, u32, u32)) -> Vec<u8> {
    let (x, y, w, h) = rect;
    let row = (w as usize) * 4;
    let mut out = vec![0u8; row * (h as usize)];
    for r in 0..h as usize {
        let start = ((y as usize + r) * (width as usize) + x as usize) * 4;
        if let (Some(src_row), Some(dst_row)) = (
            src.get(start..start + row),
            out.get_mut(r * row..(r + 1) * row),
        ) {
            dst_row.copy_from_slice(src_row);
        }
    }
    out
}

/// Nearest-neighbour 2x enlargement of a BGRA buffer.
#[must_use]
pub fn upscale_bgra_2x(src: &[u8], width: u32, height: u32) -> (u32, u32, Vec<u8>) {
    let (w2, h2) = (width * 2, height * 2);
    let mut out = vec![0u8; (w2 as usize) * (h2 as usize) * 4];
    for y in 0..h2 as usize {
        let sy = y / 2;
        for x in 0..w2 as usize {
            let s = (sy * width as usize + x / 2) * 4;
            let d = (y * w2 as usize + x) * 4;
            if let (Some(px), Some(dst)) = (src.get(s..s + 4), out.get_mut(d..d + 4)) {
                dst.copy_from_slice(px);
            }
        }
    }
    (w2, h2, out)
}

fn downscale_bgra_stride(src: &[u8], width: u32, height: u32, stride: u32) -> (u32, u32, Vec<u8>) {
    let step = stride.max(1);
    let dw = width.div_ceil(step).max(1);
    let dh = height.div_ceil(step).max(1);
    let mut out = vec![0u8; (dw as usize) * (dh as usize) * 4];
    for y in 0..dh {
        let sy = (y.saturating_mul(step)).min(height.saturating_sub(1)) as usize;
        for x in 0..dw {
            let sx = (x.saturating_mul(step)).min(width.saturating_sub(1)) as usize;
            let src_idx = (sy * (width as usize) + sx) * 4;
            let dst_idx = ((y as usize) * (dw as usize) + (x as usize)) * 4;
            if src_idx + 4 <= src.len() && dst_idx + 4 <= out.len() {
                out[dst_idx..dst_idx + 4].copy_from_slice(&src[src_idx..src_idx + 4]);
            }
        }
    }
    (dw, dh, out)
}

#[allow(clippy::cast_possible_truncation)]
fn extract_ocr_word_boxes(
    ocr_res: &OcrResult,
    scale_f: f32,
    origin: (i32, i32),
) -> Result<Vec<OcrWordBox>, CaptureError> {
    let mut boxes = Vec::new();
    let lines = ocr_res.Lines()?;
    let line_count = lines.Size()?;
    for li in 0..line_count {
        let line = lines.GetAt(li)?;
        let line_words = line.Words()?;
        let word_count = line_words.Size()?;
        let mut phrase_parts: Vec<String> = Vec::new();
        let mut union_min_x = i32::MAX;
        let mut union_min_y = i32::MAX;
        let mut union_max_x = i32::MIN;
        let mut union_max_y = i32::MIN;

        for wi in 0..word_count {
            let word = line_words.GetAt(wi)?;
            let text = word.Text()?.to_string_lossy();
            let rect = word.BoundingRect()?;
            let bx = origin.0.saturating_add((rect.X * scale_f).round() as i32);
            let by = origin.1.saturating_add((rect.Y * scale_f).round() as i32);
            let bw = ((rect.Width * scale_f).round() as i32).max(4);
            let bh = ((rect.Height * scale_f).round() as i32).max(4);

            union_min_x = union_min_x.min(bx);
            union_min_y = union_min_y.min(by);
            union_max_x = union_max_x.max(bx + bw);
            union_max_y = union_max_y.max(by + bh);
            phrase_parts.push(text.clone());

            boxes.push(OcrWordBox {
                text,
                bounds: RectPx::new(bx, by, bw, bh),
            });
        }
        if (2..=6).contains(&phrase_parts.len())
            && union_max_x > union_min_x
            && union_max_y > union_min_y
        {
            boxes.push(OcrWordBox {
                text: phrase_parts.join(" "),
                bounds: RectPx::new(
                    union_min_x,
                    union_min_y,
                    union_max_x - union_min_x,
                    union_max_y - union_min_y,
                ),
            });
        }
    }
    Ok(boxes)
}

/// Inner radius (px) of the large ring drawn around the user's pointer in Live frames.
const CURSOR_RING_INNER: i32 = 22;
/// Outer radius (px) of that ring; its last 2 px are a dark edge for contrast on light pages.
const CURSOR_RING_OUTER: i32 = 28;

/// Composite a high-contrast synthetic cursor pointer at `(rel_x, rel_y)` and return saved pixels.
#[must_use]
pub fn composite_cursor_marker(
    bgra: &mut [u8],
    width: u32,
    height: u32,
    rel_x: i32,
    rel_y: i32,
) -> Vec<(usize, [u8; 4])> {
    if width == 0 || height == 0 {
        return Vec::new();
    }
    let w = i32::try_from(width).unwrap_or(i32::MAX);
    let h = i32::try_from(height).unwrap_or(i32::MAX);
    let mut saved: Vec<(usize, [u8; 4])> = Vec::with_capacity(2048);

    let mut set_px = |px: i32, py: i32, color: [u8; 4]| {
        if px < 0 || py < 0 || px >= w || py >= h {
            return;
        }
        let idx = ((py as usize) * (width as usize) + (px as usize)) * 4;
        if idx + 4 <= bgra.len() {
            let orig = [bgra[idx], bgra[idx + 1], bgra[idx + 2], bgra[idx + 3]];
            saved.push((idx, orig));
            bgra[idx..idx + 4].copy_from_slice(&color);
        }
    };

    // High-contrast Skydive tip ring (#38BDF8 sky-blue in BGRA: B=248, G=189, R=56). Live
    // frames are downscaled about 2x before the model sees them, so a large, thick outer ring
    // (dark edge, then sky-blue) keeps "where am I pointing" visible after scaling.
    let ring: [u8; 4] = [248, 189, 56, 255];
    let edge: [u8; 4] = [14, 18, 28, 255];
    let blue_band = CURSOR_RING_INNER * CURSOR_RING_INNER..=(CURSOR_RING_OUTER - 2).pow(2);
    for dy in -CURSOR_RING_OUTER..=CURSOR_RING_OUTER {
        for dx in -CURSOR_RING_OUTER..=CURSOR_RING_OUTER {
            let d2 = dx * dx + dy * dy;
            if (20..=36).contains(&d2) || blue_band.contains(&d2) {
                set_px(rel_x + dx, rel_y + dy, ring);
            } else if blue_band.end() < &d2 && d2 <= CURSOR_RING_OUTER.pow(2) {
                set_px(rel_x + dx, rel_y + dy, edge);
            }
        }
    }

    // Crisp 18px pointer arrow anchored with exact tip at (rel_x, rel_y).
    let border: [u8; 4] = [14, 18, 28, 255];
    let fill: [u8; 4] = [255, 255, 255, 255];
    for row in 0..17_i32 {
        let span = if row < 12 { row + 1 } else { 17 - row };
        for col in 0..=span {
            let is_edge =
                col == 0 || col == span || row == 0 || row >= 15 || (row == 11 && col >= 5);
            set_px(
                rel_x + col,
                rel_y + row,
                if is_edge { border } else { fill },
            );
        }
    }
    saved
}

/// Restore original BGRA pixels recorded by [`composite_cursor_marker`].
pub fn restore_cursor_pixels(bgra: &mut [u8], saved: &[(usize, [u8; 4])]) {
    // Restore in reverse order so overlapping strokes unwind to exact original pixel values.
    for &(idx, orig) in saved.iter().rev() {
        if idx + 4 <= bgra.len() {
            bgra[idx..idx + 4].copy_from_slice(&orig);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn region_crop_handles_monitors_left_of_the_primary() {
        // Capture spans x = -1920..1920; the region sits on the left monitor.
        let bounds = RectPx::new(-1920, 0, 3840, 1080);
        assert_eq!(
            crop_in_capture(RectPx::new(-1800, 100, 300, 50), bounds, 3840, 1080),
            Some((120, 100, 300, 50))
        );
        // Clipped at the desktop edge; nothing left when entirely off screen or too thin.
        assert_eq!(
            crop_in_capture(RectPx::new(1800, 1060, 400, 100), bounds, 3840, 1080),
            Some((3720, 1060, 120, 20))
        );
        assert_eq!(
            crop_in_capture(RectPx::new(5000, 0, 50, 50), bounds, 3840, 1080),
            None
        );
        assert_eq!(
            crop_in_capture(RectPx::new(0, 0, 4, 50), bounds, 3840, 1080),
            None
        );
    }

    #[test]
    fn region_copy_and_enlarge_keep_pixels_in_place() {
        // 3x2 image, pixel value = index.
        let src: Vec<u8> = (0u8..6).flat_map(|i| [i, i, i, 255]).collect();
        let crop = copy_bgra_rect(&src, 3, (1, 0, 2, 2));
        assert_eq!(
            crop.chunks(4).map(|p| p[0]).collect::<Vec<_>>(),
            vec![1, 2, 4, 5]
        );
        let (w, h, big) = upscale_bgra_2x(&crop, 2, 2);
        assert_eq!((w, h), (4, 4));
        let firsts: Vec<u8> = big.chunks(4).map(|p| p[0]).collect();
        assert_eq!(&firsts[..4], &[1, 1, 2, 2]);
        assert_eq!(&firsts[12..], &[4, 4, 5, 5]);
    }

    #[test]
    fn paste_places_the_window_at_its_desktop_position() {
        // A 4x2 frame whose desktop starts at x=-2 (a monitor left of the primary).
        let bounds = RectPx::new(-2, 0, 4, 2);
        let mut dst = vec![0u8; 4 * 2 * 4];
        let src = vec![9u8; 2 * 2 * 4];
        let copied = paste_bgra(&mut dst, 4, 2, bounds, &src, RectPx::new(-1, 0, 2, 2));
        assert_eq!(copied, 4);
        for y in 0..2 {
            for x in 0..4 {
                let px = dst[(y * 4 + x) * 4];
                assert_eq!(px, if x == 1 || x == 2 { 9 } else { 0 }, "pixel {x},{y}");
            }
        }
    }

    #[test]
    fn paste_clips_to_the_frame_and_ignores_bad_sizes() {
        let bounds = RectPx::new(0, 0, 3, 3);
        let mut dst = vec![0u8; 3 * 3 * 4];
        let src: Vec<u8> = (0..4u8).flat_map(|i| [i, i, i, 255]).collect();
        // Only the bottom-right pixel of the 2x2 window is on screen.
        assert_eq!(
            paste_bgra(&mut dst, 3, 3, bounds, &src, RectPx::new(-1, -1, 2, 2)),
            1
        );
        assert_eq!(dst[0], 3);
        assert_eq!(
            paste_bgra(&mut dst, 3, 3, bounds, &src[..4], RectPx::new(0, 0, 2, 2)),
            0
        );
        assert_eq!(
            paste_bgra(&mut dst, 3, 3, bounds, &src, RectPx::new(9, 9, 2, 2)),
            0
        );
    }

    #[test]
    fn mask_paints_inflated_rect_grey_and_clips_to_frame() {
        // 20x10 frame whose origin is a negative-left secondary display.
        let bounds = RectPx::new(-10, 5, 20, 10);
        let mut buf = vec![7u8; 20 * 10 * 4];
        let painted = mask_rects_bgra(&mut buf, 20, 10, bounds, &[RectPx::new(-8, 7, 4, 2)], 4);
        // x: -12..0 -> clipped to -10..0 => local 0..10; y: 3..13 -> local 0..8.
        assert_eq!(painted, 10 * 8);
        let at = |x: usize, y: usize| &buf[(y * 20 + x) * 4..(y * 20 + x) * 4 + 4];
        assert_eq!(at(0, 0), &[0x80, 0x80, 0x80, 0xFF]);
        assert_eq!(at(9, 7), &[0x80, 0x80, 0x80, 0xFF]);
        assert_eq!(at(10, 0), &[7, 7, 7, 7]);
        assert_eq!(at(0, 8), &[7, 7, 7, 7]);
    }

    #[test]
    fn mask_ignores_empty_offscreen_and_short_buffers() {
        let bounds = RectPx::new(0, 0, 8, 8);
        let mut buf = vec![1u8; 8 * 8 * 4];
        let rects = [RectPx::new(100, 100, 5, 5), RectPx::new(1, 1, 0, 3)];
        assert_eq!(mask_rects_bgra(&mut buf, 8, 8, bounds, &rects, 0), 0);
        assert!(buf.iter().all(|&b| b == 1));
        let mut short = vec![1u8; 10];
        assert_eq!(
            mask_rects_bgra(&mut short, 8, 8, bounds, &[RectPx::new(0, 0, 8, 8)], 4),
            0
        );
    }

    #[test]
    fn mask_inflates_by_four_px_on_every_side() {
        let bounds = RectPx::new(0, 0, 32, 32);
        let mut buf = vec![0u8; 32 * 32 * 4];
        let painted = mask_rects_bgra(&mut buf, 32, 32, bounds, &[RectPx::new(10, 10, 4, 4)], 4);
        assert_eq!(painted, 12 * 12);
        assert_eq!(buf[(6 * 32 + 6) * 4], 0x80);
        assert_eq!(buf[(5 * 32 + 6) * 4], 0);
    }

    #[test]
    fn independent_revisions_ignore_cursor_and_static_forced_responses() {
        let mut live = FrameHistory::new(&CaptureSettings::default());
        let mut grounding = FrameHistory::new(&CaptureSettings::default());
        let bounds = RectPx::new(-64, -12, 64, 64);
        let mut buf = vec![0; 64 * 64 * 4];
        assert!(live.observe(&buf, 64, 64, bounds).should_emit);
        let saved = composite_cursor_marker(&mut buf, 64, 64, 20, 20);
        restore_cursor_pixels(&mut buf, &saved);
        assert!(!live.observe(&buf, 64, 64, bounds).should_emit);
        assert_eq!(live.revision, 1);
        buf.fill(255);
        assert!(grounding.observe(&buf, 64, 64, bounds).should_emit);
        assert!(live.observe(&buf, 64, 64, bounds).should_emit);
        assert!(!live.observe(&buf, 64, 64, bounds).should_emit);
        assert_eq!((live.revision, grounding.revision), (2, 1));
    }

    #[test]
    fn dirty_block_detector_gates_static_and_detects_region() {
        let mut detector = DirtyBlockDetector::new(16, 12, 0.005);
        let w = 64u32;
        let h = 64u32;
        let mut frame = vec![40u8; (w * h * 4) as usize];

        let first = detector.analyze_bgra(&frame, w, h, -1920, 0, false);
        assert!(first.should_emit);
        assert!((first.dirty_ratio - 1.0).abs() < f32::EPSILON);

        let second = detector.analyze_bgra(&frame, w, h, -1920, 0, false);
        assert!(!second.should_emit);
        assert!(second.dirty_bbox.is_none());

        // Modify a single 16x16 block at (16..32, 32..48) -> 1/16 = 0.0625 >= 0.005
        for y in 32..48 {
            for x in 16..32 {
                let idx = ((y * w + x) * 4) as usize;
                frame[idx] = 240;
                frame[idx + 1] = 240;
                frame[idx + 2] = 240;
            }
        }
        let third = detector.analyze_bgra(&frame, w, h, -1920, 0, false);
        assert!(third.should_emit);
        assert_eq!(third.dirty_bbox, Some(RectPx::new(-1904, 32, 16, 16)));
    }

    #[test]
    fn cursor_marker_composites_and_restores_cleanly() {
        let w = 64u32;
        let h = 64u32;
        let orig = vec![42u8; (w * h * 4) as usize];
        let mut buf = orig.clone();
        let saved = composite_cursor_marker(&mut buf, w, h, 24, 24);
        assert!(!saved.is_empty());
        assert_ne!(buf, orig);
        restore_cursor_pixels(&mut buf, &saved);
        assert_eq!(buf, orig);
    }
    fn gradient_bgra(w: u32, h: u32) -> Vec<u8> {
        let mut buf = vec![0u8; (w * h * 4) as usize];
        for y in 0..h {
            for x in 0..w {
                let idx = ((y * w + x) * 4) as usize;
                buf[idx] = (x % 256) as u8;
                buf[idx + 1] = (y % 256) as u8;
                buf[idx + 2] = 200;
                buf[idx + 3] = 255;
            }
        }
        buf
    }

    #[test]
    fn scaled_dimensions_preserve_aspect_and_never_upscale() {
        assert_eq!(scaled_dimensions(3840, 2160, 960), (960, 540));
        assert_eq!(scaled_dimensions(1920, 1080, 960), (960, 540));
        assert_eq!(scaled_dimensions(2560, 1440, 1280), (1280, 720));
        // Ultra-wide multi-monitor virtual desktop.
        assert_eq!(scaled_dimensions(5760, 1080, 960), (960, 180));
        // Odd sizes round to the nearest pixel.
        assert_eq!(scaled_dimensions(1366, 768, 960), (960, 540));
        assert_eq!(scaled_dimensions(1001, 333, 100), (100, 33));
        // `0` = native, and smaller frames are never upscaled.
        assert_eq!(scaled_dimensions(1920, 1080, 0), (1920, 1080));
        assert_eq!(scaled_dimensions(800, 600, 960), (800, 600));
        assert_eq!(scaled_dimensions(960, 600, 960), (960, 600));
        // Extreme aspect never collapses to zero height.
        assert_eq!(scaled_dimensions(10_000, 2, 100), (100, 1));
        assert_eq!(scaled_dimensions(0, 0, 960), (0, 0));
    }

    #[test]
    fn prepare_rgb_frame_downscales_and_swizzles() {
        let (w, h) = (64u32, 32u32);
        let bgra = [10u8, 20, 30, 255].repeat((w * h) as usize);
        let (ow, oh, rgb) = prepare_rgb_frame(&bgra, w, h, 16).expect("downscale");
        assert_eq!((ow, oh), (16, 8));
        assert_eq!(rgb.len(), (16 * 8 * 3) as usize);
        // Uniform colour survives the Triangle filter; channels are swizzled BGRA -> RGB.
        for px in rgb.chunks_exact(3) {
            assert_eq!(px, &[30, 20, 10]);
        }

        let (nw, nh, native) = prepare_rgb_frame(&bgra, w, h, 0).expect("native");
        assert_eq!((nw, nh), (w, h));
        assert_eq!(native.len(), (w * h * 3) as usize);

        assert!(prepare_rgb_frame(&bgra[..16], w, h, 0).is_err());
    }

    #[test]
    fn encode_bgra_frame_emits_jpeg_at_scaled_size() {
        let (w, h) = (320u32, 180u32);
        let bgra = gradient_bgra(w, h);
        let (ow, oh, jpeg) = encode_bgra_frame(&bgra, w, h, 160, 75).expect("encode");
        assert_eq!((ow, oh), (160, 90));
        assert_eq!(&jpeg[..2], &[0xFF, 0xD8], "JPEG SOI marker");
        let decoded = image::load_from_memory_with_format(&jpeg, image::ImageFormat::Jpeg)
            .expect("decode jpeg");
        assert_eq!((decoded.width(), decoded.height()), (160, 90));

        let (fw, fh, full) = encode_bgra_frame(&bgra, w, h, 0, 75).expect("encode native");
        assert_eq!((fw, fh), (w, h));
        let decoded_full = image::load_from_memory_with_format(&full, image::ImageFormat::Jpeg)
            .expect("decode native jpeg");
        assert_eq!((decoded_full.width(), decoded_full.height()), (w, h));
    }

    #[test]
    fn frame_options_cursor_flag_controls_composite() {
        assert_eq!(FrameOptions::default(), FrameOptions::NATIVE_WITH_CURSOR);
        assert!(FrameOptions::default().include_cursor);
        let (w, h) = (64u32, 64u32);
        let clean = vec![42u8; (w * h * 4) as usize];

        // Mirrors `capture_with_options`: the marker is drawn only when `include_cursor` is set.
        for include_cursor in [true, false] {
            let opts = FrameOptions {
                max_width: 0,
                include_cursor,
                front_hwnd: None,
            };
            let mut buf = clean.clone();
            let saved = if opts.include_cursor {
                composite_cursor_marker(&mut buf, w, h, 10, 10)
            } else {
                Vec::new()
            };
            let (_, _, rgb) = prepare_rgb_frame(&buf, w, h, opts.max_width).expect("rgb");
            let has_marker = rgb.chunks_exact(3).any(|px| px != [42, 42, 42]);
            assert_eq!(has_marker, include_cursor);
            restore_cursor_pixels(&mut buf, &saved);
            assert_eq!(buf, clean, "scratch buffer must always be restored clean");
        }
    }
}
