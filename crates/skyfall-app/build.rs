//! Puts SkyFall's pointer icon into `SkyFall.exe`, so Explorer, the taskbar and shortcuts show
//! it. The icon is drawn from `src/cursor_art.rs` and written as a compiled resource (.res) that
//! the MSVC linker takes directly: no resource compiler or extra crate is needed.

#[path = "src/cursor_art.rs"]
#[allow(dead_code)]
mod cursor_art;

use std::path::PathBuf;

const SIZES: [u32; 6] = [16, 24, 32, 48, 64, 256];
const RT_ICON: u16 = 3;
const RT_GROUP_ICON: u16 = 14;
const LANG_EN_US: u16 = 0x0409;

/// One icon image in the ICO/resource "DIB" form: header (double height), bottom-up straight
/// BGRA pixels, then an all-clear 1-bit mask (alpha does the masking).
fn dib(size: u32) -> Vec<u8> {
    let px = cursor_art::cursor_pixels(size);
    let mut out = Vec::new();
    let push32 = |v: &mut Vec<u8>, x: u32| v.extend_from_slice(&x.to_le_bytes());
    push32(&mut out, 40);
    push32(&mut out, size);
    push32(&mut out, size * 2);
    out.extend_from_slice(&1u16.to_le_bytes());
    out.extend_from_slice(&32u16.to_le_bytes());
    for _ in 0..6 {
        push32(&mut out, 0);
    }
    for y in (0..size).rev() {
        for x in 0..size {
            out.extend_from_slice(&px[(y * size + x) as usize].to_le_bytes());
        }
    }
    let mask_row = size.div_ceil(32) * 4;
    out.resize(out.len() + (mask_row * size) as usize, 0);
    out
}

fn resource(out: &mut Vec<u8>, kind: u16, id: u16, flags: u16, data: &[u8]) {
    out.extend_from_slice(&(data.len() as u32).to_le_bytes());
    out.extend_from_slice(&32u32.to_le_bytes());
    for v in [0xFFFF, kind, 0xFFFF, id] {
        out.extend_from_slice(&u16::to_le_bytes(v));
    }
    out.extend_from_slice(&0u32.to_le_bytes());
    out.extend_from_slice(&flags.to_le_bytes());
    out.extend_from_slice(&LANG_EN_US.to_le_bytes());
    out.extend_from_slice(&0u32.to_le_bytes());
    out.extend_from_slice(&0u32.to_le_bytes());
    out.extend_from_slice(data);
    while out.len() % 4 != 0 {
        out.push(0);
    }
}

fn main() {
    println!("cargo:rerun-if-changed=src/cursor_art.rs");
    println!("cargo:rerun-if-changed=build.rs");
    if std::env::var("CARGO_CFG_TARGET_ENV").as_deref() != Ok("msvc") {
        return;
    }
    let mut res = Vec::new();
    resource(&mut res, 0, 0, 0, &[]);
    let mut group = Vec::new();
    for v in [0u16, 1, SIZES.len() as u16] {
        group.extend_from_slice(&v.to_le_bytes());
    }
    for (i, &size) in SIZES.iter().enumerate() {
        let image = dib(size);
        let id = i as u16 + 1;
        resource(&mut res, RT_ICON, id, 0x1010, &image);
        let edge = if size >= 256 { 0 } else { size as u8 };
        group.extend_from_slice(&[edge, edge, 0, 0]);
        group.extend_from_slice(&1u16.to_le_bytes());
        group.extend_from_slice(&32u16.to_le_bytes());
        group.extend_from_slice(&(image.len() as u32).to_le_bytes());
        group.extend_from_slice(&id.to_le_bytes());
    }
    resource(&mut res, RT_GROUP_ICON, 1, 0x1030, &group);
    let path = PathBuf::from(std::env::var("OUT_DIR").expect("cargo sets OUT_DIR"))
        .join("skyfall_icon.res");
    std::fs::write(&path, res).expect("write the icon resource");
    println!("cargo:rustc-link-arg-bins={}", path.display());
}
