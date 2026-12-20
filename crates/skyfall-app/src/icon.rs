//! Icons drawn in code at the size Windows asks for: the app's pointer and the status dots.

use windows::Win32::Foundation::BOOL;
use windows::Win32::Graphics::Gdi::{
    CreateBitmap, CreateDIBSection, DeleteObject, GetDC, ReleaseDC, BITMAPINFO, BITMAPINFOHEADER,
    BI_RGB, DIB_RGB_COLORS, HBITMAP, HGDIOBJ,
};
use windows::Win32::UI::WindowsAndMessaging::{CreateIconIndirect, DestroyIcon, HICON, ICONINFO};

/// An icon handle destroyed on drop.
#[derive(Debug)]
pub struct Icon(pub HICON);

impl Drop for Icon {
    fn drop(&mut self) {
        if !self.0.is_invalid() {
            // SAFETY: the icon was created by `CreateIconIndirect` in `icon_from_pixels` and is owned
            // only by this guard; it is destroyed exactly once.
            let _ = unsafe { DestroyIcon(self.0) };
        }
    }
}

/// A GDI bitmap deleted on drop.
struct Bitmap(HBITMAP);

impl Drop for Bitmap {
    fn drop(&mut self) {
        // SAFETY: the bitmap was created in `icon_from_pixels`, is not selected into any DC, and is
        // owned only by this guard. `CreateIconIndirect` copies it, so deleting it is safe.
        let _ = unsafe { DeleteObject(HGDIOBJ(self.0 .0)) };
    }
}

/// Premultiplied BGRA pixels of the dot: a solid core with a soft halo ring, anti-aliased.
#[must_use]
pub fn dot_pixels(size: u32, rgb: u32) -> Vec<u32> {
    let [_, red, green, blue] = rgb.to_be_bytes();
    let extent = size as f32;
    let centre = extent / 2.0;
    let core = extent * 0.30;
    let halo = extent * 0.47;
    let mut out = Vec::with_capacity((size * size) as usize);
    for y in 0..size {
        for x in 0..size {
            let dist =
                ((x as f32 + 0.5 - centre).powi(2) + (y as f32 + 0.5 - centre).powi(2)).sqrt();
            let core_cover = (core + 0.5 - dist).clamp(0.0, 1.0);
            let halo_cover = (halo + 0.5 - dist).clamp(0.0, 1.0) * 0.28;
            let cover = core_cover.max(halo_cover);
            let pm = |v: u8| (f32::from(v) * cover).round() as u32;
            let alpha = (cover * 255.0).round() as u32;
            out.push((alpha << 24) | (pm(red) << 16) | (pm(green) << 8) | pm(blue));
        }
    }
    out
}

/// Build the dot icon at `size` × `size` pixels in `rgb`.
#[must_use]
pub fn dot_icon(size: u32, rgb: u32) -> Option<Icon> {
    icon_from_pixels(size, &dot_pixels(size, rgb))
}

/// SkyFall's pointer (the app icon) at `size` × `size` pixels.
#[must_use]
pub fn cursor_icon(size: u32) -> Option<Icon> {
    let pixels: Vec<u32> = crate::cursor_art::cursor_pixels(size)
        .into_iter()
        .map(|p| {
            let alpha = p >> 24;
            let pm = |shift: u32| (((p >> shift) & 0xFF) * alpha + 127) / 255;
            (alpha << 24) | (pm(16) << 16) | (pm(8) << 8) | pm(0)
        })
        .collect();
    icon_from_pixels(size, &pixels)
}

/// An icon from premultiplied BGRA pixels, `size` × `size`, row by row from the top.
fn icon_from_pixels(size: u32, pixels: &[u32]) -> Option<Icon> {
    let edge = i32::try_from(size).ok()?;
    let info = BITMAPINFO {
        bmiHeader: BITMAPINFOHEADER {
            biSize: std::mem::size_of::<BITMAPINFOHEADER>() as u32,
            biWidth: edge,
            biHeight: -edge,
            biPlanes: 1,
            biBitCount: 32,
            biCompression: BI_RGB.0,
            ..Default::default()
        },
        ..Default::default()
    };
    let mut bits: *mut core::ffi::c_void = std::ptr::null_mut();
    // SAFETY: a screen DC is borrowed and released right after creating the DIB; `info` and the
    // out pointer are valid stack values. The DIB owns `bits`, which holds exactly
    // `size * size` 32-bit pixels, so the copy below stays in bounds.
    let color = unsafe {
        let dc = GetDC(None);
        let dib = CreateDIBSection(dc, &info, DIB_RGB_COLORS, &mut bits, None, 0);
        ReleaseDC(None, dc);
        let dib = Bitmap(dib.ok()?);
        if bits.is_null() {
            return None;
        }
        std::ptr::copy_nonoverlapping(pixels.as_ptr(), bits.cast::<u32>(), pixels.len());
        dib
    };
    // SAFETY: a 1-bpp all-zero mask of the same size; no initial bits are passed.
    let mask_bits = Bitmap(unsafe { CreateBitmap(edge, edge, 1, 1, None) });
    let ii = ICONINFO {
        fIcon: BOOL(1),
        xHotspot: 0,
        yHotspot: 0,
        hbmMask: mask_bits.0,
        hbmColor: color.0,
    };
    // SAFETY: `ii` references two live bitmaps; Windows copies them into the new icon.
    let icon = unsafe { CreateIconIndirect(&ii) }.ok()?;
    Some(Icon(icon))
}

#[cfg(test)]
mod tests {
    use super::dot_pixels;

    #[test]
    fn dot_is_opaque_in_the_middle_and_clear_in_the_corner() {
        let px = dot_pixels(32, 0x004F_8CFF);
        assert_eq!(px[16 * 32 + 16] >> 24, 255);
        assert_eq!(px[0] >> 24, 0);
        assert_eq!(px[16 * 32 + 16] & 0x00FF_FFFF, 0x004F_8CFF);
    }
}
