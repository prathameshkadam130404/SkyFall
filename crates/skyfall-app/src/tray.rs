//! The notification-area icon: SkyFall keeps running there when the window is closed.

use windows::core::w;
use windows::Win32::Foundation::{HWND, POINT};
use windows::Win32::UI::Shell::{
    Shell_NotifyIconW, NIF_ICON, NIF_MESSAGE, NIF_SHOWTIP, NIF_TIP, NIM_ADD, NIM_DELETE,
    NIM_MODIFY, NIM_SETVERSION, NOTIFYICONDATAW, NOTIFYICON_VERSION_4,
};
use windows::Win32::UI::WindowsAndMessaging::{
    AppendMenuW, CreatePopupMenu, DestroyMenu, GetCursorPos, SetForegroundWindow, TrackPopupMenu,
    HICON, HMENU, MF_GRAYED, MF_SEPARATOR, MF_STRING, TPM_RETURNCMD, TPM_RIGHTBUTTON, WM_APP,
};

/// Posted by the shell for tray clicks.
pub const WM_APP_TRAY: u32 = WM_APP + 42;
const TRAY_ID: u32 = 1;

/// Tray menu commands.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum TrayCommand {
    /// Show the window.
    Open,
    /// Listen or pause.
    Listen,
    /// Stop SkyFall and close the app.
    Quit,
}

/// The tray icon; removed on drop.
pub struct Tray {
    hwnd: HWND,
    added: bool,
}

fn data(hwnd: HWND, icon: HICON, tip: &str) -> NOTIFYICONDATAW {
    let mut nid = NOTIFYICONDATAW {
        cbSize: std::mem::size_of::<NOTIFYICONDATAW>() as u32,
        hWnd: hwnd,
        uID: TRAY_ID,
        uFlags: NIF_ICON | NIF_MESSAGE | NIF_TIP | NIF_SHOWTIP,
        uCallbackMessage: WM_APP_TRAY,
        hIcon: icon,
        ..Default::default()
    };
    for (slot, unit) in nid.szTip.iter_mut().zip(tip.encode_utf16().take(127)) {
        *slot = unit;
    }
    nid
}

impl Tray {
    /// Add the icon for `hwnd`.
    #[must_use]
    pub fn add(hwnd: HWND, icon: HICON, tip: &str) -> Self {
        let mut nid = data(hwnd, icon, tip);
        // SAFETY: `nid` is a fully initialised stack struct naming this window and a live icon.
        let added = unsafe { Shell_NotifyIconW(NIM_ADD, &nid) }.as_bool();
        if added {
            nid.Anonymous.uVersion = NOTIFYICON_VERSION_4;
            // SAFETY: same struct, now asking for version-4 callbacks.
            let _ = unsafe { Shell_NotifyIconW(NIM_SETVERSION, &nid) };
        }
        Self { hwnd, added }
    }

    /// Change the icon and tooltip.
    pub fn update(&self, icon: HICON, tip: &str) {
        if self.added {
            let nid = data(self.hwnd, icon, tip);
            // SAFETY: `nid` names the icon added by `add`; the icon handle is live.
            let _ = unsafe { Shell_NotifyIconW(NIM_MODIFY, &nid) };
        }
    }

    /// Show the menu for `hwnd` at the cursor and return the chosen command. A free function
    /// on purpose: the menu runs a modal loop, so the caller must not hold the app borrowed.
    #[must_use]
    pub fn menu(hwnd: HWND, listening: Option<bool>) -> Option<TrayCommand> {
        struct Menu(HMENU);
        impl Drop for Menu {
            fn drop(&mut self) {
                // SAFETY: the menu was created below, is not attached to a window, and is
                // destroyed once.
                let _ = unsafe { DestroyMenu(self.0) };
            }
        }
        // SAFETY: creating an empty popup menu has no preconditions; the guard destroys it.
        let menu = Menu(unsafe { CreatePopupMenu() }.ok()?);
        let listen_label = if listening == Some(true) {
            w!("Pause listening")
        } else {
            w!("Listen")
        };
        let listen_flags = if listening.is_some() {
            MF_STRING
        } else {
            MF_STRING | MF_GRAYED
        };
        // SAFETY: appending static NUL-terminated labels to the live menu.
        unsafe {
            let _ = AppendMenuW(menu.0, MF_STRING, 1, w!("Open SkyFall"));
            let _ = AppendMenuW(menu.0, listen_flags, 2, listen_label);
            let _ = AppendMenuW(menu.0, MF_SEPARATOR, 0, None);
            let _ = AppendMenuW(menu.0, MF_STRING, 3, w!("Quit SkyFall"));
        }
        let mut pt = POINT::default();
        // SAFETY: `pt` is a valid out value. The window is brought forward first so the menu
        // closes when the user clicks elsewhere (documented requirement for tray menus).
        let cmd = unsafe {
            let _ = GetCursorPos(&mut pt);
            let _ = SetForegroundWindow(hwnd);
            TrackPopupMenu(
                menu.0,
                TPM_RETURNCMD | TPM_RIGHTBUTTON,
                pt.x,
                pt.y,
                0,
                hwnd,
                None,
            )
        };
        match cmd.0 {
            1 => Some(TrayCommand::Open),
            2 => Some(TrayCommand::Listen),
            3 => Some(TrayCommand::Quit),
            _ => None,
        }
    }
}

impl Drop for Tray {
    fn drop(&mut self) {
        if self.added {
            let nid = NOTIFYICONDATAW {
                cbSize: std::mem::size_of::<NOTIFYICONDATAW>() as u32,
                hWnd: self.hwnd,
                uID: TRAY_ID,
                ..Default::default()
            };
            // SAFETY: removes the icon this guard added; the window is still alive while the
            // app tears down (the guard is dropped before the window is destroyed).
            let _ = unsafe { Shell_NotifyIconW(NIM_DELETE, &nid) };
        }
    }
}
