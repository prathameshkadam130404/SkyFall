//! "Start SkyFall with Windows": a value under the current user's `Run` key.

use windows::core::{w, PCWSTR};
use windows::Win32::Foundation::ERROR_SUCCESS;
use windows::Win32::System::Registry::{
    RegCloseKey, RegDeleteValueW, RegOpenKeyExW, RegQueryValueExW, RegSetValueExW, HKEY,
    HKEY_CURRENT_USER, KEY_QUERY_VALUE, KEY_SET_VALUE, REG_SAM_FLAGS, REG_SZ,
};

const RUN_KEY: PCWSTR = w!("Software\\Microsoft\\Windows\\CurrentVersion\\Run");
const VALUE_NAME: PCWSTR = w!("SkyFall");

/// Owned registry key, closed on drop.
struct Key(HKEY);

impl Key {
    fn open(access: REG_SAM_FLAGS) -> Option<Self> {
        let mut key = HKEY::default();
        // SAFETY: `RUN_KEY` is a static NUL-terminated string and `key` is a valid out pointer;
        // on success the handle is owned by `Key` and closed once in `Drop`.
        let status = unsafe { RegOpenKeyExW(HKEY_CURRENT_USER, RUN_KEY, 0, access, &mut key) };
        (status == ERROR_SUCCESS).then_some(Self(key))
    }
}

impl Drop for Key {
    fn drop(&mut self) {
        // SAFETY: the handle came from `RegOpenKeyExW` and is closed only here.
        let _ = unsafe { RegCloseKey(self.0) };
    }
}

/// True when SkyFall is set to open at sign-in.
#[must_use]
pub fn is_enabled() -> bool {
    let Some(key) = Key::open(KEY_QUERY_VALUE) else {
        return false;
    };
    // SAFETY: querying only the existence/size of a value on an open key; no buffer is passed.
    let status = unsafe { RegQueryValueExW(key.0, VALUE_NAME, None, None, None, None) };
    status == ERROR_SUCCESS
}

/// Turn opening at sign-in on (pointing at `exe`, started hidden in the tray-less "background"
/// mode the app supports with `--background`) or off.
///
/// # Errors
/// Returns a plain-language reason when the registry refuses the change.
pub fn set_enabled(enabled: bool, exe: &std::path::Path) -> Result<(), String> {
    let key = Key::open(KEY_SET_VALUE).ok_or("Windows did not allow changing startup apps.")?;
    if enabled {
        let command = format!("\"{}\" --background", exe.display());
        let wide: Vec<u16> = command.encode_utf16().chain(std::iter::once(0)).collect();
        let bytes: Vec<u8> = wide.iter().flat_map(|u| u.to_le_bytes()).collect();
        // SAFETY: `bytes` is a NUL-terminated UTF-16 string in little-endian bytes that outlives
        // the call; `key.0` is open with `KEY_SET_VALUE`.
        let status = unsafe { RegSetValueExW(key.0, VALUE_NAME, 0, REG_SZ, Some(&bytes)) };
        if status != ERROR_SUCCESS {
            return Err("Windows did not allow adding SkyFall to startup apps.".into());
        }
    } else {
        // SAFETY: deleting a named value on a key opened with `KEY_SET_VALUE`.
        let status = unsafe { RegDeleteValueW(key.0, VALUE_NAME) };
        if status != ERROR_SUCCESS && is_enabled() {
            return Err("Windows did not allow removing SkyFall from startup apps.".into());
        }
    }
    Ok(())
}
