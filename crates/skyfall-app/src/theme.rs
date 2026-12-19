//! Colours for the window, light and dark, following the Windows app theme.
//!
//! Neutrals come from the status capsule's frosted surfaces; the only hues are the status dot's:
//! blue for listening and working, cyan for looking and checking, amber for "needs you".

use windows::core::w;
use windows::Win32::System::Registry::{RegGetValueW, HKEY_CURRENT_USER, RRF_RT_REG_DWORD};

/// Status-dot blue (listening, thinking, working).
pub const BLUE: u32 = 0x004F_8CFF;
/// Status-dot cyan (looking; here also "checking").
pub const CYAN: u32 = 0x0022_C3E6;
/// Icon-tile cyan: the dot's cyan, one step deeper so a white glyph stays legible on it.
pub const TILE_CYAN: u32 = 0x001F_A9C9;
/// Status-dot amber (needs you).
pub const AMBER: u32 = 0x00F5_A524;

/// One theme's colours (`0xRRGGBB`).
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Palette {
    /// Dark theme.
    pub dark: bool,
    /// Window ground.
    pub ground: u32,
    /// Card surface.
    pub card: u32,
    /// Hairlines and borders.
    pub line: u32,
    /// Main text.
    pub text: u32,
    /// Secondary text.
    pub sub: u32,
    /// Text on a disabled row.
    pub faint: u32,
    /// Hover wash (drawn with [`Self::wash_alpha`]).
    pub wash: u32,
    /// Alpha of the hover wash.
    pub wash_alpha: f32,
    /// Primary button fill.
    pub primary: u32,
    /// Primary button fill on hover.
    pub primary_hot: u32,
    /// Primary button text.
    pub on_primary: u32,
    /// Links and the "on" accent where text sits on the card.
    pub link: u32,
    /// Sidebar surface.
    pub side: u32,
    /// Switch track when off, and the segmented-control track.
    pub track: u32,
    /// Segmented-control selected thumb.
    pub thumb: u32,
    /// Grey of neutral icon tiles.
    pub tile_grey: u32,
}

impl Palette {
    /// Light palette.
    pub const LIGHT: Self = Self {
        dark: false,
        ground: 0x00F4_F4F5,
        card: 0x00FF_FFFF,
        line: 0x00E4_E4E7,
        text: 0x0018_181B,
        sub: 0x0052_525B,
        faint: 0x00A1_A1AA,
        wash: 0x0018_181B,
        wash_alpha: 0.05,
        primary: 0x0018_181B,
        primary_hot: 0x0043_4348,
        on_primary: 0x00FF_FFFF,
        link: 0x002D_6BE0,
        side: 0x00EB_EBED,
        track: 0x00E4_E4E7,
        thumb: 0x00FF_FFFF,
        tile_grey: 0x008E_8E93,
    };

    /// Dark palette.
    pub const DARK: Self = Self {
        dark: true,
        ground: 0x0018_181B,
        card: 0x0023_2326,
        line: 0x0032_3236,
        text: 0x00F4_F4F5,
        sub: 0x00A1_A1AA,
        faint: 0x0063_636B,
        wash: 0x00FF_FFFF,
        wash_alpha: 0.06,
        primary: 0x00F4_F4F5,
        primary_hot: 0x00D4_D4D8,
        on_primary: 0x0018_181B,
        link: 0x007A_A8FF,
        side: 0x0020_2023,
        track: 0x003A_3A3E,
        thumb: 0x0063_6366,
        tile_grey: 0x0063_6366,
    };

    /// The palette for the current Windows app theme.
    #[must_use]
    pub fn current() -> Self {
        if apps_use_light_theme() {
            Self::LIGHT
        } else {
            Self::DARK
        }
    }
}

fn apps_use_light_theme() -> bool {
    let mut value = 1u32;
    let mut size = std::mem::size_of::<u32>() as u32;
    // SAFETY: reading a DWORD into a stack value whose size is passed in `size`; key and value
    // names are static NUL-terminated strings.
    let status = unsafe {
        RegGetValueW(
            HKEY_CURRENT_USER,
            w!("Software\\Microsoft\\Windows\\CurrentVersion\\Themes\\Personalize"),
            w!("AppsUseLightTheme"),
            RRF_RT_REG_DWORD,
            None,
            Some(std::ptr::addr_of_mut!(value).cast()),
            Some(&mut size),
        )
    };
    status.is_err() || value != 0
}
