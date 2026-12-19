//! Sub-5 ms Windows `IUIAutomation` structural accessibility tree inspector
//! and multi-window enumeration/focus management (`EnumWindows`, `AttachThreadInput`).

use std::collections::{HashSet, VecDeque};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use skyfall_proto::{
    ControlOperation, RectPx, UiaNode, UiaTreeSnapshot, WindowInfo, WindowOperation,
};
use thiserror::Error;
use tracing::debug;
use windows::core::{w, Interface, BSTR, VARIANT};
use windows::Win32::Foundation::{
    CloseHandle, BOOL, HANDLE, HWND, LPARAM, POINT, RECT, RPC_E_CHANGED_MODE, S_FALSE, S_OK, WPARAM,
};
use windows::Win32::Graphics::Dwm::{DwmGetWindowAttribute, DWMWA_CLOAKED};
use windows::Win32::Graphics::Gdi::{
    GetMonitorInfoW, MonitorFromWindow, MONITORINFO, MONITOR_DEFAULTTONEAREST,
};
use windows::Win32::System::Com::{
    CoCreateInstance, CoInitializeEx, CoUninitialize, CLSCTX_INPROC_SERVER, COINIT_MULTITHREADED,
};
use windows::Win32::System::Diagnostics::ToolHelp::{
    CreateToolhelp32Snapshot, Process32FirstW, Process32NextW, PROCESSENTRY32W, TH32CS_SNAPPROCESS,
};
use windows::Win32::System::Threading::{
    AttachThreadInput, GetCurrentThreadId, OpenProcess, QueryFullProcessImageNameW,
    PROCESS_NAME_FORMAT, PROCESS_QUERY_LIMITED_INFORMATION,
};
use windows::Win32::UI::Accessibility::{
    CUIAutomation, CUIAutomation8, ExpandCollapseState_Collapsed, IUIAutomation, IUIAutomation2,
    IUIAutomationCacheRequest, IUIAutomationCondition, IUIAutomationElement,
    IUIAutomationExpandCollapsePattern, IUIAutomationInvokePattern,
    IUIAutomationSelectionItemPattern, IUIAutomationTogglePattern, IUIAutomationTreeWalker,
    IUIAutomationValuePattern, TreeScope_Descendants, TreeScope_Element,
    UIA_AutomationIdPropertyId, UIA_BoundingRectanglePropertyId, UIA_ControlTypePropertyId,
    UIA_ExpandCollapsePatternId, UIA_HasKeyboardFocusPropertyId, UIA_InvokePatternId,
    UIA_IsEnabledPropertyId, UIA_IsOffscreenPropertyId, UIA_IsPasswordPropertyId,
    UIA_NamePropertyId, UIA_SelectionItemIsSelectedPropertyId, UIA_SelectionItemPatternId,
    UIA_TogglePatternId, UIA_ValuePatternId, UIA_ValueValuePropertyId,
};
use windows::Win32::UI::WindowsAndMessaging::{
    EnumWindows, FindWindowExW, FindWindowW, GetAncestor, GetClassNameW, GetForegroundWindow,
    GetSystemMetrics, GetWindow, GetWindowLongPtrW, GetWindowLongW, GetWindowRect, GetWindowTextW,
    GetWindowThreadProcessId, IsHungAppWindow, IsIconic, IsWindowVisible, IsZoomed, PostMessageW,
    SetForegroundWindow, SetWindowLongPtrW, SetWindowPos, ShowWindowAsync, WindowFromPoint,
    GA_ROOT, GA_ROOTOWNER, GWL_EXSTYLE, GWL_STYLE, GW_OWNER, HWND_TOP, SM_CXSCREEN,
    SM_CXVIRTUALSCREEN, SM_CYSCREEN, SM_CYVIRTUALSCREEN, SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN,
    SWP_ASYNCWINDOWPOS, SWP_NOMOVE, SWP_NOSIZE, SWP_NOZORDER, SWP_SHOWWINDOW, SW_MAXIMIZE,
    SW_MINIMIZE, SW_RESTORE, SW_SHOW, WM_CANCELMODE, WM_CLOSE, WS_EX_NOACTIVATE, WS_EX_TOPMOST,
    WS_EX_TRANSPARENT, WS_POPUP,
};

/// Errors produced by `skyfall-uia`.
#[derive(Debug, Error)]
pub enum UiaError {
    #[error("win32/com automation call failed: {0}")]
    Win32(#[from] windows::core::Error),
    #[error("matching window not found: {0}")]
    WindowNotFound(String),
    #[error("control changed, unsupported or action cancelled")]
    InvalidControl,
    #[error("target window did not take foreground focus")]
    FocusDenied,
    #[error("window did not settle in the requested work area")]
    PlacementFailed,
    #[error("the app is not responding (still starting or busy); try again in a moment")]
    NotResponding,
}

/// How long an asynchronous snap may take to settle before placement counts as failed.
const PLACEMENT_SETTLE: std::time::Duration = std::time::Duration::from_millis(600);
/// How long a focus request may take to settle (activation is posted, not sent).
const FOCUS_SETTLE: std::time::Duration = std::time::Duration::from_millis(350);

struct ProcessHandleGuard(HANDLE);

impl Drop for ProcessHandleGuard {
    fn drop(&mut self) {
        if !self.0.is_invalid() {
            // SAFETY: `self.0` was opened via `OpenProcess` and has not been closed yet.
            unsafe {
                let _ = CloseHandle(self.0);
            }
        }
    }
}

struct ThreadInputAttachGuard {
    current_tid: u32,
    target_tid: u32,
    attached: bool,
}

impl ThreadInputAttachGuard {
    fn attach(current_tid: u32, target_tid: u32) -> Self {
        let attached = if target_tid != 0 && target_tid != current_tid {
            // SAFETY: Attaching thread input queues temporarily allows `SetForegroundWindow`.
            unsafe { AttachThreadInput(current_tid, target_tid, true).as_bool() }
        } else {
            false
        };
        Self {
            current_tid,
            target_tid,
            attached,
        }
    }
}

impl Drop for ThreadInputAttachGuard {
    fn drop(&mut self) {
        if self.attached {
            // SAFETY: Paired 1:1 with `AttachThreadInput(..., true)` on the same thread pair.
            unsafe {
                let _ = AttachThreadInput(self.current_tid, self.target_tid, false);
            }
        }
    }
}

/// RAII guard for COM apartment initialization on the owning thread.
pub struct ComGuard {
    should_uninit: bool,
}

impl ComGuard {
    /// Initialize COM (`COINIT_MULTITHREADED`) on the current thread.
    ///
    /// # Errors
    /// Returns [`UiaError::Win32`] if COM initialization fails with an unexpected HRESULT.
    pub fn init() -> Result<Self, UiaError> {
        // SAFETY: `CoInitializeEx` initializes COM on the current OS thread.
        let hr = unsafe { CoInitializeEx(None, COINIT_MULTITHREADED) };
        if hr == S_OK || hr == S_FALSE {
            return Ok(Self {
                should_uninit: true,
            });
        }
        if hr == RPC_E_CHANGED_MODE {
            return Ok(Self {
                should_uninit: false,
            });
        }
        Err(UiaError::Win32(windows::core::Error::from(hr)))
    }
}

impl Drop for ComGuard {
    fn drop(&mut self) {
        if self.should_uninit {
            // SAFETY: Paired 1:1 with `CoInitializeEx` that returned `S_OK` or `S_FALSE`.
            unsafe { CoUninitialize() };
        }
    }
}

struct EnumCtx {
    fg_hwnd: HWND,
    windows: Vec<WindowInfo>,
    next_z: u32,
}

/// Window classes never reported by window enumeration: our own overlay/panel windows,
/// the shell surfaces (snapshotted separately), and IME / tooltip helper windows.
fn is_enum_excluded_class(class_name: &str) -> bool {
    matches!(
        class_name,
        "SkyFallOverlayWindowClass"
            | "SkyFallPanelWindowClass"
            | "SkyFallCapsuleWindowClass"
            | "SkyFallNoteWindowClass"
            | "Progman"
            | "WorkerW"
            | "Shell_TrayWnd"
            | "Shell_SecondaryTrayWnd"
            | "IME"
            | "MSCTFIME UI"
            | "tooltips_class32"
    )
}

unsafe extern "system" fn enum_windows_proc(hwnd: HWND, l_param: LPARAM) -> BOOL {
    // SAFETY: `l_param` points to `EnumCtx` on the stack for the duration of synchronous `EnumWindows`.
    let ctx = unsafe { &mut *(l_param.0 as *mut EnumCtx) };
    // SAFETY: Valid Win32 inspection calls on enumerated top-level `hwnd`.
    unsafe {
        if !IsWindowVisible(hwnd).as_bool() {
            return BOOL(1);
        }
        let mut cloaked = 0u32;
        if DwmGetWindowAttribute(
            hwnd,
            DWMWA_CLOAKED,
            (&raw mut cloaked).cast(),
            u32::try_from(std::mem::size_of::<u32>()).unwrap_or(4),
        )
        .is_ok()
            && cloaked != 0
        {
            return BOOL(1);
        }

        let class_name = read_class_name(hwnd);
        if is_enum_excluded_class(&class_name) {
            return BOOL(1);
        }

        let is_minimized = IsIconic(hwnd).as_bool();
        let is_maximized = IsZoomed(hwnd).as_bool();
        let mut rect = RECT::default();
        if GetWindowRect(hwnd, &mut rect).is_err() {
            return BOOL(1);
        }
        let width = rect.right.saturating_sub(rect.left);
        let height = rect.bottom.saturating_sub(rect.top);
        if !is_minimized && (width < 40 || height < 24) {
            return BOOL(1);
        }

        let style = u32::from_ne_bytes(GetWindowLongW(hwnd, GWL_STYLE).to_ne_bytes());
        let ex_style = u32::from_ne_bytes(GetWindowLongW(hwnd, GWL_EXSTYLE).to_ne_bytes());
        let is_topmost = (ex_style & WS_EX_TOPMOST.0) != 0;
        let owner = GetWindow(hwnd, GW_OWNER).unwrap_or_default();
        let owner_hwnd = if owner.is_invalid() {
            0
        } else {
            owner.0 as usize as u64
        };
        let is_known_overlay_class = matches!(
            class_name.as_str(),
            "#32768"
                | "#32770"
                | "XamlExplorerHostIslandWindow"
                | "Windows.UI.Core.CoreWindow"
                | "NotifyIconOverflowWindow"
                | "TopLevelWindowForOverflowXamlIsland"
        );
        let is_popup_overlay = is_known_overlay_class
            || (((style & WS_POPUP.0) != 0)
                && (is_topmost || owner_hwnd != 0)
                && width >= 64
                && height >= 32);

        let mut title = read_window_title_raw(hwnd);
        if title.trim().is_empty() {
            if !is_popup_overlay {
                return BOOL(1);
            }
            title = match class_name.as_str() {
                "#32768" => "[Popup Menu]".to_owned(),
                "#32770" => "[Modal Dialog]".to_owned(),
                "XamlExplorerHostIslandWindow" | "Windows.UI.Core.CoreWindow" => {
                    "[System Flyout]".to_owned()
                }
                _ => format!("[Overlay: {class_name}]"),
            };
        }

        let process_id = read_window_pid(hwnd);
        let process_name = read_process_basename(process_id);
        let z_order = ctx.next_z;
        ctx.next_z += 1;

        ctx.windows.push(WindowInfo {
            hwnd: hwnd.0 as usize as u64,
            process_id,
            process_name,
            title,
            class_name,
            bounds: RectPx::new(rect.left, rect.top, width.max(0), height.max(0)),
            is_foreground: hwnd == ctx.fg_hwnd,
            is_minimized,
            is_maximized,
            z_order,
            is_topmost,
            is_overlay: is_popup_overlay,
            owner_hwnd,
        });
    }
    BOOL(1)
}

/// Enumerate all visible, uncloaked top-level desktop windows in Z-order.
///
/// A window that only draws another app's content (an embedded browser's window, see
/// [`is_content_surface`]) is part of that app, not an app of its own, and is left out.
#[must_use]
pub fn list_visible_windows() -> Vec<WindowInfo> {
    let mut windows = enumerate_windows();
    let ex_style = |w: &WindowInfo| {
        // SAFETY: `w.hwnd` came from `EnumWindows`; reading a stale handle's style yields 0.
        let ex = unsafe { GetWindowLongW(HWND(w.hwnd as usize as *mut _), GWL_EXSTYLE) };
        u32::from_ne_bytes(ex.to_ne_bytes())
    };
    let candidates: Vec<(u64, u32)> = windows
        .iter()
        .filter(|w| w.owner_hwnd == 0)
        .map(|w| (w.hwnd, ex_style(w)))
        .filter(|(_, ex)| ex & WS_EX_NOACTIVATE.0 != 0)
        .collect();
    if candidates.is_empty() {
        return windows;
    }
    let parents = process_parents();
    let surfaces: HashSet<u64> = candidates
        .iter()
        .filter(|(hwnd, ex)| {
            let Some(cand) = windows.iter().find(|w| w.hwnd == *hwnd) else {
                return false;
            };
            windows.iter().any(|host| {
                let children = children_of(&parents, host.process_id);
                is_content_surface(host, cand, *ex, &children)
            })
        })
        .map(|(hwnd, _)| *hwnd)
        .collect();
    windows.retain(|w| !surfaces.contains(&w.hwnd));
    windows
}

/// Every visible, uncloaked top-level window in Z-order, content windows included.
fn enumerate_windows() -> Vec<WindowInfo> {
    // SAFETY: `GetForegroundWindow` and synchronous `EnumWindows` operate on `EnumCtx` stack ref.
    unsafe {
        let mut ctx = EnumCtx {
            fg_hwnd: GetForegroundWindow(),
            windows: Vec::with_capacity(32),
            next_z: 0,
        };
        let ptr = (&raw mut ctx) as isize;
        let _ = EnumWindows(Some(enum_windows_proc), LPARAM(ptr));
        ctx.windows
    }
}

/// Find the best matching [`WindowInfo`] by `hwnd` or fuzzy process/title query.
#[must_use]
pub fn find_window<'a>(
    windows: &'a [WindowInfo],
    target_hwnd: Option<u64>,
    query: Option<&str>,
) -> Option<&'a WindowInfo> {
    if let Some(hwnd) = target_hwnd.filter(|hwnd| *hwnd != 0) {
        // A vanished explicit target must never redirect input to a similarly named app.
        return windows.iter().find(|w| w.hwnd == hwnd);
    }
    let needle = query?.trim().to_ascii_lowercase();
    if needle.is_empty() {
        return None;
    }

    let mut best: Option<(u8, u32, &'a WindowInfo)> = None;
    for win in windows {
        let proc_l = win.process_name.to_ascii_lowercase();
        let proc_stem = proc_l.strip_suffix(".exe").unwrap_or(&proc_l);
        let title_l = win.title.to_ascii_lowercase();

        let score = if proc_stem == needle || proc_l == needle || title_l == needle {
            4
        } else if title_l.starts_with(&needle) || proc_stem.starts_with(&needle) {
            3
        } else if proc_stem.contains(&needle) {
            2
        } else {
            u8::from(title_l.contains(&needle))
        };

        if score > 0 {
            let better = best.is_none_or(|(b_score, b_z, previous)| {
                let primary = win.owner_hwnd == 0 && !win.is_overlay;
                let prev_primary = previous.owner_hwnd == 0 && !previous.is_overlay;
                (score, primary, std::cmp::Reverse(win.z_order))
                    > (b_score, prev_primary, std::cmp::Reverse(b_z))
            });
            if better {
                best = Some((score, win.z_order, win));
            }
        }
    }
    best.map(|(_, _, w)| w)
}

fn snap_bounds(work: RECT, op: WindowOperation) -> RectPx {
    use WindowOperation::{SnapBottomLeft, SnapBottomRight, SnapRight, SnapTopLeft, SnapTopRight};
    let width = work.right.saturating_sub(work.left);
    let height = work.bottom.saturating_sub(work.top);
    let right = matches!(op, SnapRight | SnapTopRight | SnapBottomRight);
    let bottom = matches!(op, SnapBottomLeft | SnapBottomRight);
    let x = if right { width / 2 } else { 0 };
    let y = if bottom { height / 2 } else { 0 };
    RectPx::new(
        work.left + x,
        work.top + y,
        if right { width - x } else { width / 2 },
        if matches!(op, SnapTopLeft | SnapTopRight) {
            height / 2
        } else {
            height - y
        },
    )
}

fn show_desktop_clean(windows: &[WindowInfo]) -> WindowInfo {
    // SAFETY: Minimizing non-overlay windows & cancelling active popup menus exposes the desktop cleanly.
    unsafe {
        for win in windows {
            let hwnd = HWND(win.hwnd as usize as *mut _);
            if win.is_overlay {
                let _ = PostMessageW(hwnd, WM_CANCELMODE, WPARAM(0), LPARAM(0));
            } else if !win.is_minimized {
                // Posted, not sent: one busy or hung app must not stall every window request.
                let _ = ShowWindowAsync(hwnd, SW_MINIMIZE);
            }
        }
        let vx = GetSystemMetrics(SM_XVIRTUALSCREEN);
        let vy = GetSystemMetrics(SM_YVIRTUALSCREEN);
        let vw = GetSystemMetrics(SM_CXVIRTUALSCREEN);
        let vh = GetSystemMetrics(SM_CYVIRTUALSCREEN);
        let bounds = if vw > 0 && vh > 0 {
            RectPx::new(vx, vy, vw, vh)
        } else {
            RectPx::new(
                0,
                0,
                GetSystemMetrics(SM_CXSCREEN).max(1),
                GetSystemMetrics(SM_CYSCREEN).max(1),
            )
        };
        WindowInfo {
            hwnd: 0,
            process_id: 0,
            process_name: "explorer.exe".to_owned(),
            title: "Windows Desktop".to_owned(),
            class_name: "Progman".to_owned(),
            bounds,
            is_foreground: true,
            is_minimized: false,
            is_maximized: false,
            z_order: 0,
            is_topmost: false,
            is_overlay: false,
            owner_hwnd: 0,
        }
    }
}

fn dismiss_overlay_window(
    windows: &[WindowInfo],
    target_hwnd: Option<u64>,
    query: Option<&str>,
) -> Result<WindowInfo, UiaError> {
    let overlay = if target_hwnd.is_some() || query.is_some() {
        find_window(windows, target_hwnd, query).filter(|win| win.is_overlay)
    } else {
        windows.iter().find(|w| w.is_overlay)
    }
    .ok_or_else(|| UiaError::WindowNotFound("overlay".to_owned()))?
    .clone();
    let hwnd = HWND(overlay.hwnd as usize as *mut _);
    // SAFETY: `hwnd` is a verified visible popup/overlay handle from `EnumWindows`.
    unsafe {
        let _ = PostMessageW(hwnd, WM_CANCELMODE, WPARAM(0), LPARAM(0));
        let _ = PostMessageW(hwnd, WM_CLOSE, WPARAM(0), LPARAM(0));
    }
    Ok(overlay)
}

fn current_unix_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |d| u64::try_from(d.as_millis()).unwrap_or(u64::MAX))
}

fn verify_focus(
    matched: &WindowInfo,
    current: Option<WindowInfo>,
    foreground: u64,
) -> Result<WindowInfo, UiaError> {
    current
        .filter(|win| {
            win.hwnd == matched.hwnd
                && win.process_id == matched.process_id
                && win.hwnd == foreground
                && win.is_foreground
                && !win.is_minimized
        })
        .ok_or(UiaError::FocusDenied)
}

fn wait_for_focus(matched: &WindowInfo) -> Result<WindowInfo, UiaError> {
    // Cross-thread activation can settle after the input attachments drop.
    // Issue one request only. Never fight a user's later focus change.
    let start = std::time::Instant::now();
    loop {
        // SAFETY: Cross-thread query of a borrowed HWND, used only as a numeric identifier.
        let foreground = unsafe { GetForegroundWindow() }.0 as usize as u64;
        if foreground == matched.hwnd {
            let current = list_visible_windows()
                .into_iter()
                .find(|w| w.hwnd == matched.hwnd);
            return verify_focus(matched, current, foreground);
        }
        if start.elapsed() >= FOCUS_SETTLE {
            return Err(UiaError::FocusDenied);
        }
        std::thread::sleep(std::time::Duration::from_millis(15));
    }
}

/// Focus, restore, minimize, maximize, snap, or close a desktop window by HWND or query.
///
/// # Errors
/// Returns [`UiaError::WindowNotFound`] for missing targets, [`UiaError::FocusDenied`]
/// if activation could not be verified, or [`UiaError::Win32`] on Win32 failure.
pub fn manage_window(
    target_hwnd: Option<u64>,
    query: Option<&str>,
    operation: WindowOperation,
) -> Result<WindowInfo, UiaError> {
    let windows = list_visible_windows();
    if operation == WindowOperation::ShowDesktop {
        return Ok(show_desktop_clean(&windows));
    }
    if operation == WindowOperation::DismissOverlay {
        return dismiss_overlay_window(&windows, target_hwnd, query);
    }

    let matched = find_window(&windows, target_hwnd, query)
        .ok_or_else(|| UiaError::WindowNotFound(query.unwrap_or("hwnd").to_owned()))?
        .clone();

    let mut placement = None;
    let hwnd = HWND(matched.hwnd as usize as *mut _);
    // A window whose thread stopped pumping messages (an app still loading, or hung) would block
    // every synchronous window call below, and with it this whole window lane. Close is posted,
    // so it still goes through; everything else waits for the app.
    // SAFETY: `IsHungAppWindow` only reads the window's last message-pump time.
    if operation != WindowOperation::Close && unsafe { IsHungAppWindow(hwnd) }.as_bool() {
        return Err(UiaError::NotResponding);
    }
    // SAFETY: `hwnd` is a verified visible top-level window handle from `EnumWindows`. Every call
    // that changes another process's window is posted (`ShowWindowAsync`,
    // `SWP_ASYNCWINDOWPOS`, `PostMessageW`), so a busy app cannot stall this thread.
    unsafe {
        match operation {
            WindowOperation::Focus | WindowOperation::Restore => {
                if IsIconic(hwnd).as_bool() {
                    let _ = ShowWindowAsync(hwnd, SW_RESTORE);
                } else {
                    let _ = ShowWindowAsync(hwnd, SW_SHOW);
                }
                let fg = GetForegroundWindow();
                let fg_tid = if fg.is_invalid() {
                    0
                } else {
                    GetWindowThreadProcessId(fg, None)
                };
                let target_tid = GetWindowThreadProcessId(hwnd, None);
                let current_tid = GetCurrentThreadId();
                let _attach_fg = ThreadInputAttachGuard::attach(current_tid, fg_tid);
                let _attach_tgt = ThreadInputAttachGuard::attach(current_tid, target_tid);
                let _ = SetWindowPos(
                    hwnd,
                    HWND_TOP,
                    0,
                    0,
                    0,
                    0,
                    SWP_NOMOVE | SWP_NOSIZE | SWP_ASYNCWINDOWPOS,
                );
                let _ = SetForegroundWindow(hwnd);
            }
            WindowOperation::Minimize => {
                let _ = ShowWindowAsync(hwnd, SW_MINIMIZE);
            }
            WindowOperation::Maximize => {
                let _ = ShowWindowAsync(hwnd, SW_MAXIMIZE);
            }
            WindowOperation::Close => {
                PostMessageW(hwnd, WM_CLOSE, WPARAM(0), LPARAM(0))?;
            }
            WindowOperation::SnapLeft
            | WindowOperation::SnapRight
            | WindowOperation::SnapTopLeft
            | WindowOperation::SnapTopRight
            | WindowOperation::SnapBottomLeft
            | WindowOperation::SnapBottomRight => {
                placement = Some(snap_window(hwnd, operation)?);
            }
            WindowOperation::ShowDesktop | WindowOperation::DismissOverlay => {}
        }
    }

    if matches!(operation, WindowOperation::Focus | WindowOperation::Restore) {
        return wait_for_focus(&matched);
    }
    let current = list_visible_windows()
        .into_iter()
        .find(|w| w.hwnd == matched.hwnd);
    if let Some(expected) = placement {
        // The move was posted: give the app a moment to apply it before judging.
        let placed = || {
            list_visible_windows()
                .into_iter()
                .find(|w| w.hwnd == matched.hwnd)
                .filter(|win| !win.is_minimized && win.bounds == expected)
        };
        if let Some(win) = placed() {
            return Ok(win);
        }
        settle_until(|| placed().is_some());
        return placed().ok_or(UiaError::PlacementFailed);
    }
    Ok(current.unwrap_or(matched))
}

/// Restore `hwnd` if needed and post its move into the snap area of its monitor's work area.
fn snap_window(hwnd: HWND, operation: WindowOperation) -> Result<RectPx, UiaError> {
    // SAFETY: `hwnd` is a verified visible top-level window handle from `EnumWindows` (checked
    // not hung by the caller); `mi` is a stack `MONITORINFO` with `cbSize` set, valid for the
    // synchronous `GetMonitorInfoW` call. Changes to the window are posted, never sent.
    unsafe {
        if IsIconic(hwnd).as_bool() || IsZoomed(hwnd).as_bool() {
            let _ = ShowWindowAsync(hwnd, SW_RESTORE);
            settle_until(|| !IsIconic(hwnd).as_bool() && !IsZoomed(hwnd).as_bool());
        }
        let hmon = MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST);
        let mut mi = MONITORINFO {
            cbSize: u32::try_from(std::mem::size_of::<MONITORINFO>()).unwrap_or(40),
            ..Default::default()
        };
        if !GetMonitorInfoW(hmon, &raw mut mi).as_bool() {
            return Err(UiaError::PlacementFailed);
        }
        let bounds = snap_bounds(mi.rcWork, operation);
        SetWindowPos(
            hwnd,
            HWND_TOP,
            bounds.x,
            bounds.y,
            bounds.width,
            bounds.height,
            SWP_NOZORDER | SWP_SHOWWINDOW | SWP_ASYNCWINDOWPOS,
        )?;
        let _ = SetForegroundWindow(hwnd);
        Ok(bounds)
    }
}

/// Poll `done` every 15 ms until it holds or [`PLACEMENT_SETTLE`] passes.
fn settle_until(mut done: impl FnMut() -> bool) {
    let start = std::time::Instant::now();
    while !done() && start.elapsed() < PLACEMENT_SETTLE {
        std::thread::sleep(std::time::Duration::from_millis(15));
    }
}

/// Fraction (percent) of the node budget reserved for the foreground window in
/// cross-window (`foreground_only = false`) snapshots.
pub const FOREGROUND_BUDGET_PERCENT: usize = 60;
/// Fraction (percent) of the node budget reserved for taskbar/desktop shell surfaces in
/// cross-window snapshots.
pub const SHELL_BUDGET_PERCENT: usize = 15;
/// Maximum number of non-foreground top-level windows sampled in cross-window snapshots.
const MAX_BACKGROUND_WINDOWS: usize = 9;
/// Walk expansions allowed per wanted node when sampling a background window.
const BACKGROUND_VISITS_PER_NODE: usize = 6;
/// Fixed walk expansions per background window (title bar and structural panes).
const BACKGROUND_VISITS_BASE: usize = 24;

/// Element expansions a background-window walk may spend to collect `wanted` nodes.
fn background_visit_budget(wanted: usize) -> usize {
    wanted
        .saturating_mul(BACKGROUND_VISITS_PER_NODE)
        .saturating_add(BACKGROUND_VISITS_BASE)
}

/// Node budget split for one snapshot.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct NodeBudgetPlan {
    /// Nodes reserved for the foreground window (0 when the shell itself is foreground).
    pub foreground: usize,
    /// Nodes reserved for taskbar / desktop shell surfaces.
    pub shell: usize,
    /// Nodes available to other visible windows (shared fairly, leftovers flow forward).
    pub background: usize,
}

/// Plan the node budget for a snapshot of `node_cap` nodes.
///
/// * `foreground_only`: the foreground window gets everything except a small shell reserve
///   (`node_cap / 5`, at most 120) so the taskbar stays reachable; no background windows.
/// * cross-window: the foreground window gets [`FOREGROUND_BUDGET_PERCENT`] of the budget,
///   the shell [`SHELL_BUDGET_PERCENT`], and other windows the remainder.
/// * When the shell is the foreground (`has_foreground_window == false`) its share moves to
///   the shell surfaces.
///
/// At collection time the foreground window is read first, then the shell (capped at its
/// share), and background windows share whatever is left, so nodes the foreground window did
/// not use flow to the background windows.
#[must_use]
pub fn plan_node_budget(
    node_cap: usize,
    foreground_only: bool,
    has_foreground_window: bool,
) -> NodeBudgetPlan {
    if foreground_only {
        if !has_foreground_window {
            return NodeBudgetPlan {
                foreground: 0,
                shell: node_cap,
                background: 0,
            };
        }
        let shell = (node_cap / 5).min(120);
        return NodeBudgetPlan {
            foreground: node_cap - shell,
            shell,
            background: 0,
        };
    }
    let fg_share = node_cap * FOREGROUND_BUDGET_PERCENT / 100;
    let shell_share = node_cap * SHELL_BUDGET_PERCENT / 100;
    let (foreground, shell) = if has_foreground_window {
        (fg_share, shell_share)
    } else {
        (0, fg_share + shell_share)
    };
    NodeBudgetPlan {
        foreground,
        shell,
        background: node_cap - foreground - shell,
    }
}

/// Fair share of `remaining` nodes for the next of `windows_left` windows (at least 1 when any
/// budget remains).
#[must_use]
pub fn fair_share(remaining: usize, windows_left: usize) -> usize {
    if remaining == 0 {
        return 0;
    }
    (remaining / windows_left.max(1)).max(1)
}

/// UIA hit-test result for [`UiaInspector::element_at_point`].
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PointHit {
    /// Element under the point (cached properties, `id = 0`), if UIA exposes one.
    pub node: Option<UiaNode>,
    /// `GetAncestor(WindowFromPoint(pt), GA_ROOT)`: the top-level window under the point.
    pub root_hwnd: u64,
    /// `GetAncestor(WindowFromPoint(pt), GA_ROOTOWNER)`: the root owner of that window
    /// (equals `root_hwnd` for unowned windows). `0` when no window is under the point.
    pub root_owner_hwnd: u64,
}

/// `SkyFall` surfaces that sit above the user's windows (never real targets).
fn is_skyfall_surface_class(class_name: &str) -> bool {
    matches!(
        class_name,
        "SkyFallOverlayWindowClass"
            | "SkyFallPanelWindowClass"
            | "SkyFallCapsuleWindowClass"
            | "SkyFallNoteWindowClass"
    )
}

/// While alive, `SkyFall` overlay windows under one point are hit-test transparent
/// (`WS_EX_TRANSPARENT` on a layered window), so `WindowFromPoint` and UIA
/// `ElementFromPoint` see the user's control beneath. `Drop` restores each style it changed.
struct OverlayPassthrough {
    changed: Vec<HWND>,
}

impl OverlayPassthrough {
    /// At most this many stacked `SkyFall` surfaces are peeled off one point.
    const MAX_LAYERS: usize = 4;

    fn at(x: i32, y: i32) -> Self {
        let mut changed = Vec::new();
        for _ in 0..Self::MAX_LAYERS {
            // SAFETY: `WindowFromPoint` takes the point by value and returns a non-owned,
            // possibly null HWND; `GetAncestor` accepts any HWND value.
            let root = unsafe {
                let hit = WindowFromPoint(POINT { x, y });
                if hit.0.is_null() {
                    break;
                }
                let root = GetAncestor(hit, GA_ROOT);
                if root.0.is_null() {
                    hit
                } else {
                    root
                }
            };
            if !is_skyfall_surface_class(&read_class_name(root)) {
                break;
            }
            let flag = isize::try_from(WS_EX_TRANSPARENT.0).unwrap_or(0);
            // SAFETY: `root` is a top-level window of this process (its class is registered by
            // the overlay crate); reading and setting the extended style of a same-process window
            // from another thread is allowed, and a stale handle makes both calls fail harmlessly.
            let applied = unsafe {
                let ex = GetWindowLongPtrW(root, GWL_EXSTYLE);
                if ex & flag != 0 {
                    false
                } else {
                    SetWindowLongPtrW(root, GWL_EXSTYLE, ex | flag) != 0
                }
            };
            if !applied {
                break;
            }
            changed.push(root);
        }
        Self { changed }
    }
}

impl Drop for OverlayPassthrough {
    fn drop(&mut self) {
        let flag = isize::try_from(WS_EX_TRANSPARENT.0).unwrap_or(0);
        for hwnd in self.changed.drain(..) {
            // SAFETY: Same-process window from `at`; clears only the bit `at` added, and a
            // window destroyed meanwhile makes the calls fail harmlessly.
            unsafe {
                let ex = GetWindowLongPtrW(hwnd, GWL_EXSTYLE);
                let _ = SetWindowLongPtrW(hwnd, GWL_EXSTYLE, ex & !flag);
            }
        }
    }
}

/// Top-level `(GA_ROOT, GA_ROOTOWNER)` window handles under physical pixel `(x, y)`.
#[must_use]
pub fn top_level_windows_at(x: i32, y: i32) -> (u64, u64) {
    // SAFETY: `WindowFromPoint` takes the point by value, only reads global window state, may be
    // called from any thread, and returns a non-owned (possibly null) HWND; nothing to release.
    let hit = unsafe { WindowFromPoint(POINT { x, y }) };
    if hit.0.is_null() {
        return (0, 0);
    }
    // SAFETY: `GetAncestor` accepts any HWND value (stale handles yield null). Returned HWNDs are
    // non-owned identifiers that are only converted to integers, so no RAII guard is required.
    let (root, owner) = unsafe { (GetAncestor(hit, GA_ROOT), GetAncestor(hit, GA_ROOTOWNER)) };
    let root = if root.0.is_null() { hit } else { root };
    let owner = if owner.0.is_null() { root } else { owner };
    (root.0 as usize as u64, owner.0 as usize as u64)
}

/// Per-snapshot COM objects: one cache request + one find condition reused for every root.
struct CachedQuery {
    cache: IUIAutomationCacheRequest,
    condition: IUIAutomationCondition,
    walker: IUIAutomationTreeWalker,
    depth_cap: usize,
}

fn anonymous_decoration(node: &UiaNode) -> bool {
    matches!(node.control_type.as_str(), "Group" | "Image")
        && node.name.is_empty()
        && node.automation_id.is_empty()
        && !node.has_keyboard_focus
        && node.is_enabled
}

fn contains_decoration(parent: &UiaNode, leaf: &UiaNode) -> bool {
    let (p, l) = (parent.bounds, leaf.bounds);
    p.x <= l.x
        && p.y <= l.y
        && p.x.saturating_add(p.width) >= l.x.saturating_add(l.width)
        && p.y.saturating_add(p.height) >= l.y.saturating_add(l.height)
}

fn same_control(a: &UiaNode, b: &UiaNode) -> bool {
    a.is_enabled
        && b.is_enabled
        && !a.name.trim().is_empty()
        && a.window_hwnd != 0
        && a.window_hwnd == b.window_hwnd
        && a.control_type == b.control_type
        && a.name == b.name
        && a.automation_id == b.automation_id
        && a.bounds == b.bounds
}

/// UIA connection timeout: a hung or busy provider (a closing app, a huge `WebView2` tree)
/// fails this call instead of blocking the inspector thread.
const UIA_CONNECTION_TIMEOUT_MS: u32 = 1_500;
/// UIA per-call transaction timeout (see [`UIA_CONNECTION_TIMEOUT_MS`]).
const UIA_TRANSACTION_TIMEOUT_MS: u32 = 2_500;

/// `CUIAutomation8` with bounded connection/transaction timeouts, else plain `CUIAutomation`.
fn create_automation_with_timeouts() -> Result<IUIAutomation, UiaError> {
    // SAFETY: COM is initialized on this thread by the caller's `ComGuard`; `CUIAutomation8`
    // implements `IUIAutomation2`, and the returned interface is reference-counted.
    let modern: windows::core::Result<IUIAutomation2> =
        unsafe { CoCreateInstance(&CUIAutomation8, None, CLSCTX_INPROC_SERVER) };
    if let Ok(auto2) = modern {
        // SAFETY: `auto2` is a live COM object on this thread; the setters take plain integers.
        unsafe {
            let _ = auto2.SetConnectionTimeout(UIA_CONNECTION_TIMEOUT_MS);
            let _ = auto2.SetTransactionTimeout(UIA_TRANSACTION_TIMEOUT_MS);
        }
        return Ok(auto2.cast::<IUIAutomation>()?);
    }
    // SAFETY: COM is initialized on this thread; `CUIAutomation` implements `IUIAutomation`.
    Ok(unsafe { CoCreateInstance(&CUIAutomation, None, CLSCTX_INPROC_SERVER)? })
}

/// Bounded Windows `IUIAutomation` inspector for fast element grounding.
pub struct UiaInspector {
    // Field order is critical: `automation` must be released BEFORE `_com` calls `CoUninitialize`.
    automation: IUIAutomation,
    _com: ComGuard,
}

impl UiaInspector {
    /// Create a new thread-affine `UiaInspector`.
    ///
    /// # Errors
    /// Returns [`UiaError::Win32`] if COM or `CUIAutomation` creation fails.
    pub fn new() -> Result<Self, UiaError> {
        let com = ComGuard::init()?;
        let automation = create_automation_with_timeouts()?;
        Ok(Self {
            automation,
            _com: com,
        })
    }

    /// Activate a verified, visible control without moving the OS mouse.
    ///
    /// # Errors
    /// Returns an error on lost focus, identity mismatch, cancellation or missing UIA pattern.
    pub fn activate_control(
        &self,
        expected: &UiaNode,
        pid: u32,
        (x, y): (i32, i32),
        permitted: impl Fn() -> bool,
    ) -> Result<(), UiaError> {
        let check = || {
            // SAFETY: The foreground HWND is borrowed for synchronous Win32 queries only.
            let fg = unsafe { GetForegroundWindow() };
            if fg.is_invalid()
                || fg.0 as usize as u64 != expected.window_hwnd
                || read_window_pid(fg) != pid
                || top_level_windows_at(x, y).0 != expected.window_hwnd
                || !permitted()
            {
                return Err(UiaError::InvalidControl);
            }
            Ok(())
        };
        check()?;
        let cache = self.build_cache_request()?;
        // SAFETY: Inspector and cache belong to this initialized COM thread. The owned
        // element and patterns are released by Drop before the inspector's ComGuard.
        let el = unsafe {
            self.automation
                .ElementFromPointBuildCache(POINT { x, y }, &cache)?
        };
        let (el, actual) = self
            .control_hit(el, expected.window_hwnd, &cache)
            .ok_or(UiaError::InvalidControl)?;
        if !same_control(expected, &actual) {
            return Err(UiaError::InvalidControl);
        }
        // SAFETY: Both typed patterns are acquired from the live element on its COM
        // thread and held until the synchronous call returns. No raw pointers escape.
        unsafe {
            match actual.control_type.as_str() {
                "Edit" | "ComboBox" => {
                    check()?;
                    el.SetFocus()?;
                    if !el.CurrentHasKeyboardFocus()?.as_bool() {
                        return Err(UiaError::InvalidControl);
                    }
                }
                "CheckBox" => {
                    let toggle: IUIAutomationTogglePattern =
                        el.GetCurrentPatternAs(UIA_TogglePatternId)?;
                    check()?;
                    toggle.Toggle()?;
                }
                "ListItem" | "TreeItem" | "RadioButton" | "TabItem" => {
                    let selection: IUIAutomationSelectionItemPattern =
                        el.GetCurrentPatternAs(UIA_SelectionItemPatternId)?;
                    check()?;
                    selection.Select()?;
                }
                "Button" | "Hyperlink" | "MenuItem" => {
                    let invoke: IUIAutomationInvokePattern =
                        el.GetCurrentPatternAs(UIA_InvokePatternId)?;
                    check()?;
                    invoke.Invoke()?;
                }
                _ => return Err(UiaError::InvalidControl),
            }
        }
        Ok(())
    }

    /// Act on a named control inside its own window through a UI Automation pattern.
    ///
    /// The control is found again by identity (name, control type, automation id) inside
    /// `expected.window_hwnd`; the window may be behind others. Nothing here moves the mouse,
    /// sends keys or changes which window is in front.
    ///
    /// # Errors
    /// Returns [`UiaError::InvalidControl`] when the window changed owner, the control is gone,
    /// ambiguous, disabled, lacks the needed pattern, is read-only, or the text did not stick.
    pub fn act_on_window_control(
        &self,
        expected: &UiaNode,
        pid: u32,
        operation: ControlOperation,
        text: &str,
        permitted: impl Fn() -> bool,
    ) -> Result<(), UiaError> {
        let hwnd = HWND(expected.window_hwnd as usize as *mut _);
        if expected.window_hwnd == 0 || read_window_pid(hwnd) != pid || !permitted() {
            return Err(UiaError::InvalidControl);
        }
        let el = self.find_window_control(hwnd, expected)?;
        if !permitted() {
            return Err(UiaError::InvalidControl);
        }
        match operation {
            ControlOperation::Activate => activate_by_pattern(&el, &expected.control_type),
            ControlOperation::SetText => set_text_by_pattern(&el, text),
        }
    }

    /// The one control in `hwnd` matching `expected` by identity (see [`pick_control`]).
    fn find_window_control(
        &self,
        hwnd: HWND,
        expected: &UiaNode,
    ) -> Result<IUIAutomationElement, UiaError> {
        let type_id = control_type_id(&expected.control_type).ok_or(UiaError::InvalidControl)?;
        if expected.name.trim().is_empty() && expected.automation_id.trim().is_empty() {
            return Err(UiaError::InvalidControl);
        }
        let cache = self.build_cache_request()?;
        // SAFETY: `hwnd` is a window identifier only read by UIA (a stale handle returns an
        // error). The root, conditions and element array are reference-counted COM objects
        // owned by this inspector thread and released by Drop before the inspector's ComGuard.
        unsafe {
            let by_type = self
                .automation
                .CreatePropertyCondition(UIA_ControlTypePropertyId, &VARIANT::from(type_id))?;
            let condition = if expected.name.trim().is_empty() {
                let by_id = self.automation.CreatePropertyCondition(
                    UIA_AutomationIdPropertyId,
                    &VARIANT::from(BSTR::from(expected.automation_id.as_str())),
                )?;
                self.automation.CreateAndCondition(&by_type, &by_id)?
            } else {
                let by_name = self.automation.CreatePropertyCondition(
                    UIA_NamePropertyId,
                    &VARIANT::from(BSTR::from(expected.name.as_str())),
                )?;
                self.automation.CreateAndCondition(&by_type, &by_name)?
            };
            // An embedded browser's own window first: it answers in milliseconds.
            let mut roots: Vec<u64> = content_surfaces(hwnd.0 as usize as u64);
            roots.push(hwnd.0 as usize as u64);
            for root_hwnd in roots {
                let Ok(root) = self
                    .automation
                    .ElementFromHandle(HWND(root_hwnd as usize as *mut _))
                else {
                    continue;
                };
                let Ok(found) = root.FindAllBuildCache(TreeScope_Descendants, &condition, &cache)
                else {
                    continue;
                };
                let len = found.Length().unwrap_or(0).max(0);
                let mut elements = Vec::new();
                let mut nodes = Vec::new();
                for idx in 0..len.min(64) {
                    let Ok(el) = found.GetElement(idx) else {
                        continue;
                    };
                    if let Some(node) = node_from_cached(&el, 0, expected.window_hwnd, false) {
                        elements.push(el);
                        nodes.push(node);
                    }
                }
                if nodes.is_empty() {
                    continue;
                }
                let pick = pick_control(expected, &nodes).ok_or(UiaError::InvalidControl)?;
                return Ok(elements.swap_remove(pick));
            }
            Err(UiaError::InvalidControl)
        }
    }

    // Firefox exposes the decorative magnifier inside Search as a nameless group.
    // A video title can also have a Text leaf and a Group with exactly the
    // same accessible name as the link. Stop at any unrelated control.
    fn control_hit(
        &self,
        el: IUIAutomationElement,
        hwnd: u64,
        cache: &IUIAutomationCacheRequest,
    ) -> Option<(IUIAutomationElement, UiaNode)> {
        let leaf = node_from_cached(&el, 0, hwnd, false)?;
        let title_leaf = matches!(leaf.control_type.as_str(), "Text" | "Group")
            && !leaf.name.trim().is_empty()
            && leaf.is_enabled
            && !leaf.has_keyboard_focus;
        if !title_leaf && !anonymous_decoration(&leaf) {
            return Some((el, leaf));
        }
        // SAFETY: All interfaces are RAII COM objects on the inspector thread.
        // The borrowed cache and self outlive every traversal and no handle escapes.
        unsafe {
            if let Ok(walker) = self.automation.ControlViewWalker() {
                let mut child = el.clone();
                for _ in 0..4 {
                    let Ok(parent) = walker.GetParentElementBuildCache(&child, cache) else {
                        break;
                    };
                    let Some(node) = node_from_cached(&parent, 0, hwnd, false) else {
                        break;
                    };
                    if !contains_decoration(&node, &leaf) {
                        break;
                    }
                    if title_leaf {
                        if node.name != leaf.name || !node.is_enabled {
                            break;
                        }
                        match node.control_type.as_str() {
                            "Hyperlink" => return Some((parent, node)),
                            "Text" | "Group" if !node.has_keyboard_focus => {
                                child = parent;
                                continue;
                            }
                            _ => break,
                        }
                    }
                    if node.control_type == "Button"
                        && !node.name.trim().is_empty()
                        && node.is_enabled
                    {
                        return Some((parent, node));
                    }
                    if !anonymous_decoration(&node) {
                        break;
                    }
                    child = parent;
                }
            }
        }
        Some((el, leaf))
    }

    /// One `IUIAutomationCacheRequest` carrying every property a [`UiaNode`] needs.
    fn build_cache_request(&self) -> Result<IUIAutomationCacheRequest, UiaError> {
        // SAFETY: `self.automation` is a live `IUIAutomation` on this COM thread; the returned
        // cache request is a reference-counted COM object released on drop.
        unsafe {
            let cache = self.automation.CreateCacheRequest()?;
            for prop in [
                UIA_NamePropertyId,
                UIA_AutomationIdPropertyId,
                UIA_ControlTypePropertyId,
                UIA_BoundingRectanglePropertyId,
                UIA_IsEnabledPropertyId,
                UIA_IsOffscreenPropertyId,
                UIA_HasKeyboardFocusPropertyId,
                UIA_SelectionItemIsSelectedPropertyId,
                UIA_ValueValuePropertyId,
                UIA_IsPasswordPropertyId,
            ] {
                cache.AddProperty(prop)?;
            }
            cache.SetTreeScope(TreeScope_Element)?;
            Ok(cache)
        }
    }

    fn build_query(&self, depth_cap: usize) -> Result<CachedQuery, UiaError> {
        let cache = self.build_cache_request()?;
        // SAFETY: `self.automation` is a live `IUIAutomation`; every condition/walker returned is a
        // reference-counted COM object owned by `CachedQuery` and released on drop.
        let (condition, walker) = unsafe {
            let control = self.automation.ControlViewCondition()?;
            let onscreen = self
                .automation
                .CreatePropertyCondition(UIA_IsOffscreenPropertyId, &VARIANT::from(false))?;
            let condition = self.automation.CreateAndCondition(&control, &onscreen)?;
            let walker = self.automation.ControlViewWalker()?;
            (condition, walker)
        };
        Ok(CachedQuery {
            cache,
            condition,
            walker,
            depth_cap,
        })
    }

    /// Capture a bounded [`UiaTreeSnapshot`] of the foreground window (or desktop root).
    ///
    /// # Errors
    /// Returns [`UiaError::Win32`] if root element retrieval fails.
    pub fn snapshot(
        &self,
        foreground_only: bool,
        max_depth: usize,
        max_nodes: usize,
    ) -> Result<UiaTreeSnapshot, UiaError> {
        self.snapshot_targeted(foreground_only, None, None, max_depth, max_nodes)
    }

    /// Capture a bounded [`UiaTreeSnapshot`] targeting a specific window (`hwnd` or `window_query`),
    /// the foreground window plus taskbar/desktop shell (`foreground_only=true`), or across all
    /// visible windows with the foreground window weighted at
    /// [`FOREGROUND_BUDGET_PERCENT`] of the budget (`foreground_only=false`).
    ///
    /// Each root is read with a single `FindAllBuildCache(TreeScope_Descendants,
    /// IsControlElement AND NOT IsOffscreen)` call and `Cached*` property reads. If a provider
    /// rejects `FindAll`, a cached `ControlViewWalker` BFS bounded by `max_depth` is used instead.
    /// Background windows (`foreground_only=false`) always use that walk with a per-window
    /// expansion budget, so one huge browser tree cannot stall the whole snapshot.
    ///
    /// # Errors
    /// Returns [`UiaError::Win32`] or [`UiaError::WindowNotFound`] when a target query misses.
    pub fn snapshot_targeted(
        &self,
        foreground_only: bool,
        target_hwnd: Option<u64>,
        window_query: Option<&str>,
        max_depth: usize,
        max_nodes: usize,
    ) -> Result<UiaTreeSnapshot, UiaError> {
        let node_cap = max_nodes.clamp(1, 2000);
        let query = self.build_query(max_depth.clamp(1, 64))?;

        let mut nodes: Vec<UiaNode> = Vec::with_capacity(node_cap.min(512));
        let mut window_title = String::new();
        let mut process_id = 0u32;
        let mut next_id = 1u32;

        if target_hwnd.is_some() || window_query.is_some() {
            let is_shell_query = window_query.is_some_and(|q| {
                matches!(
                    q.trim().to_ascii_lowercase().as_str(),
                    "desktop" | "taskbar" | "shell" | "progman"
                )
            });
            if target_hwnd.is_none() && is_shell_query {
                "Windows Desktop & Taskbar".clone_into(&mut window_title);
                self.collect_shell_surfaces(&query, node_cap, &mut next_id, &mut nodes);
            } else {
                let windows = list_visible_windows();
                let Some(win) = find_window(&windows, target_hwnd, window_query) else {
                    if target_hwnd.is_some() {
                        return Ok(UiaTreeSnapshot {
                            request_id: 0,
                            timestamp_ms: current_unix_ms(),
                            window_title: "(closed)".to_owned(),
                            process_id: 0,
                            nodes: Vec::new(),
                        });
                    }
                    return Err(UiaError::WindowNotFound(
                        window_query.unwrap_or("hwnd").to_owned(),
                    ));
                };
                window_title.clone_from(&win.title);
                process_id = win.process_id;
                self.collect_window(&query, win.hwnd, node_cap, &mut next_id, &mut nodes);
            }
        } else {
            // SAFETY: `GetForegroundWindow` returns the current foreground HWND or null.
            let fg_hwnd = unsafe { GetForegroundWindow() };
            let fg_is_app = !fg_hwnd.is_invalid()
                && !matches!(
                    read_class_name(fg_hwnd).as_str(),
                    "Progman"
                        | "WorkerW"
                        | "Shell_TrayWnd"
                        | "Shell_SecondaryTrayWnd"
                        | "SkyFallOverlayWindowClass"
                        | "SkyFallPanelWindowClass"
                        | "SkyFallCapsuleWindowClass"
                        | "SkyFallNoteWindowClass"
                );
            let fg_u64 = if fg_is_app {
                fg_hwnd.0 as usize as u64
            } else {
                0
            };
            let plan = plan_node_budget(node_cap, foreground_only, fg_is_app);

            if fg_is_app {
                window_title = read_window_title(fg_hwnd);
                process_id = read_window_pid(fg_hwnd);
                self.collect_window(&query, fg_u64, plan.foreground, &mut next_id, &mut nodes);
            } else {
                "Windows Desktop & Taskbar".clone_into(&mut window_title);
            }

            let shell_end = (nodes.len() + plan.shell).min(node_cap);
            self.collect_shell_surfaces(&query, shell_end, &mut next_id, &mut nodes);

            if !foreground_only {
                let others: Vec<WindowInfo> = list_visible_windows()
                    .into_iter()
                    .filter(|w| !w.is_minimized && w.hwnd != fg_u64)
                    .take(MAX_BACKGROUND_WINDOWS)
                    .collect();
                for (idx, win) in others.iter().enumerate() {
                    let remaining = node_cap.saturating_sub(nodes.len());
                    if remaining == 0 {
                        break;
                    }
                    let end = nodes.len() + fair_share(remaining, others.len() - idx);
                    self.collect_background_window(&query, win.hwnd, end, &mut next_id, &mut nodes);
                }
                let total = others.len() + usize::from(fg_is_app);
                window_title = if fg_is_app {
                    format!("{window_title} (+ desktop & {total} windows)")
                } else {
                    format!("Desktop & {total} windows")
                };
            }
        }

        Ok(UiaTreeSnapshot {
            request_id: 0,
            timestamp_ms: current_unix_ms(),
            window_title,
            process_id,
            nodes,
        })
    }

    /// Hit-test the UIA element at normalized `[0..1000]` virtual-desktop coordinates.
    ///
    /// Uses `IUIAutomation::ElementFromPointBuildCache` with the same cache request as snapshots
    /// (the node has `id = 0` and `window_hwnd = root_hwnd`), plus `WindowFromPoint` +
    /// `GetAncestor(GA_ROOT / GA_ROOTOWNER)` for the top-level window. A point with no
    /// accessible element yields `node = None` rather than an error.
    ///
    /// # Errors
    /// Returns [`UiaError::Win32`] only if the cache request cannot be created.
    pub fn element_at_point(
        &self,
        x_norm: f64,
        y_norm: f64,
        virtual_screen: RectPx,
    ) -> Result<PointHit, UiaError> {
        let (px, py) = virtual_screen.norm_to_px(x_norm, y_norm);
        // SkyFall's own capsule / panel / notes must not shadow the control beneath them.
        let _passthrough = OverlayPassthrough::at(px, py);
        let (root_hwnd, root_owner_hwnd) = top_level_windows_at(px, py);
        let cache = self.build_cache_request()?;
        // SAFETY: `self.automation` and `cache` are live COM objects on this COM thread; the
        // returned element is reference-counted and released on drop.
        let hit = unsafe {
            self.automation
                .ElementFromPointBuildCache(POINT { x: px, y: py }, &cache)
        };
        let node = match hit {
            Ok(el) => self
                .control_hit(el, root_hwnd, &cache)
                .map(|(_, node)| node),
            Err(err) => {
                debug!(?err, px, py, "ElementFromPoint found no accessible element");
                None
            }
        };
        Ok(PointHit {
            node,
            root_hwnd,
            root_owner_hwnd,
        })
    }

    /// Collect nodes under top-level `hwnd` until `nodes.len()` reaches `end`.
    fn collect_window(
        &self,
        query: &CachedQuery,
        hwnd: u64,
        end: usize,
        next_id: &mut u32,
        nodes: &mut Vec<UiaNode>,
    ) {
        if hwnd == 0 || nodes.len() >= end {
            return;
        }
        let handle = HWND(hwnd as usize as *mut _);
        let surfaces = content_surfaces(hwnd);
        if surfaces.is_empty() {
            // SAFETY: `handle` came from `EnumWindows`/`GetForegroundWindow`; a stale handle
            // makes `ElementFromHandle` return an error, which is handled below.
            match unsafe { self.automation.ElementFromHandle(handle) } {
                Ok(root) => collect_from_root(query, &root, hwnd, end, next_id, nodes),
                Err(err) => debug!(?err, hwnd, "ElementFromHandle failed; skipping window"),
            }
            return;
        }
        // The app draws its content in a child process's window (an embedded browser such as
        // WebView2). Read that window directly: through the host the same content is exposed
        // several times over and takes seconds to marshal. The nodes keep the host's handle.
        let mut content: Vec<UiaNode> = Vec::new();
        for surface in surfaces {
            let wanted = end.saturating_sub(nodes.len());
            if content.len() >= wanted {
                break;
            }
            // SAFETY: `surface` came from `EnumWindows`; a stale handle makes
            // `ElementFromHandle` return an error, which is handled below.
            match unsafe {
                self.automation
                    .ElementFromHandle(HWND(surface as usize as *mut _))
            } {
                Ok(root) => collect_from_root(query, &root, hwnd, wanted, next_id, &mut content),
                Err(err) => debug!(?err, surface, "ElementFromHandle failed; skipping surface"),
            }
        }
        let seen: HashSet<NodeKey> = content.iter().map(node_key).collect();
        let chrome_end = end.saturating_sub(content.len().min(end));
        // SAFETY: as above, a stale handle returns an error that is handled below.
        match unsafe { self.automation.ElementFromHandle(handle) } {
            Ok(root) => walk_host_chrome(query, &root, hwnd, chrome_end, &seen, next_id, nodes),
            Err(err) => debug!(?err, hwnd, "ElementFromHandle failed; host chrome skipped"),
        }
        let room = end.saturating_sub(nodes.len());
        nodes.extend(content.into_iter().take(room));
    }

    /// Collect a background window's nodes with a bounded cached walk.
    ///
    /// `FindAllBuildCache(TreeScope_Descendants)` marshals a window's *entire* subtree before the
    /// per-window share is applied, which costs seconds for browser/Electron windows. A background
    /// window only gets a small fair share, so a walk that stops after
    /// [`BACKGROUND_VISITS_PER_NODE`] expansions per wanted node keeps multi-window snapshots fast.
    fn collect_background_window(
        &self,
        query: &CachedQuery,
        hwnd: u64,
        end: usize,
        next_id: &mut u32,
        nodes: &mut Vec<UiaNode>,
    ) {
        if hwnd == 0 || nodes.len() >= end {
            return;
        }
        let visit_budget = background_visit_budget(end - nodes.len());
        let handle = HWND(hwnd as usize as *mut _);
        // SAFETY: `handle` came from `EnumWindows`; a stale handle makes `ElementFromHandle`
        // return an error, which is handled below.
        match unsafe { self.automation.ElementFromHandle(handle) } {
            Ok(root) => walk_subtree_cached(query, &root, hwnd, end, visit_budget, next_id, nodes),
            Err(err) => debug!(
                ?err,
                hwnd, "ElementFromHandle failed; skipping background window"
            ),
        }
    }

    fn collect_shell_surfaces(
        &self,
        query: &CachedQuery,
        end: usize,
        next_id: &mut u32,
        nodes: &mut Vec<UiaNode>,
    ) {
        for hwnd in discover_shell_surface_hwnds() {
            if nodes.len() >= end {
                break;
            }
            // SAFETY: `hwnd` is a live Desktop `SHELLDLL_DefView` / `SysListView32` or Taskbar HWND;
            // failures are reported as errors and skipped.
            if let Ok(root) = unsafe { self.automation.ElementFromHandle(hwnd) } {
                collect_from_root(query, &root, hwnd.0 as usize as u64, end, next_id, nodes);
            }
        }
    }
}

/// One `FindAllBuildCache` round trip under `root`, falling back to a cached depth-bounded walk.
fn collect_from_root(
    query: &CachedQuery,
    root: &IUIAutomationElement,
    window_hwnd: u64,
    end: usize,
    next_id: &mut u32,
    nodes: &mut Vec<UiaNode>,
) {
    // SAFETY: `root`, `query.condition` and `query.cache` are live COM objects on this thread.
    let found =
        unsafe { root.FindAllBuildCache(TreeScope_Descendants, &query.condition, &query.cache) };
    match found {
        Ok(array) => {
            // SAFETY: `array` is a live `IUIAutomationElementArray` returned above.
            let len = unsafe { array.Length() }.unwrap_or(0).max(0);
            // Some hosts expose the same subtree more than once; keep one copy of each node.
            let mut seen: HashSet<NodeKey> = HashSet::new();
            for idx in 0..len {
                if nodes.len() >= end {
                    break;
                }
                // SAFETY: `idx` is within `0..Length()` of the live element array.
                let Ok(el) = (unsafe { array.GetElement(idx) }) else {
                    continue;
                };
                if let Some(node) = node_from_cached(&el, *next_id, window_hwnd, true) {
                    if seen.insert(node_key(&node)) {
                        nodes.push(node);
                        *next_id += 1;
                    }
                }
            }
        }
        Err(err) => {
            debug!(
                ?err,
                window_hwnd, "FindAllBuildCache failed; using cached tree walk"
            );
            walk_subtree_cached(query, root, window_hwnd, end, usize::MAX, next_id, nodes);
        }
    }
}

/// What makes two snapshot nodes the same on-screen control.
type NodeKey = (String, String, String, i32, i32, i32, i32);

fn node_key(node: &UiaNode) -> NodeKey {
    (
        node.control_type.clone(),
        node.name.clone(),
        node.automation_id.clone(),
        node.bounds.x,
        node.bounds.y,
        node.bounds.width,
        node.bounds.height,
    )
}

/// Longest a host window's own controls (title bar, native panes) may take to read once its
/// embedded content came from the content window.
const HOST_CHROME_BUDGET: Duration = Duration::from_millis(250);
const HOST_CHROME_VISITS: usize = 300;

/// Walk a host window's own controls, skipping (without descending) anything already read
/// from its content window, bounded by [`HOST_CHROME_BUDGET`] and [`HOST_CHROME_VISITS`].
fn walk_host_chrome(
    query: &CachedQuery,
    root: &IUIAutomationElement,
    window_hwnd: u64,
    end: usize,
    content: &HashSet<NodeKey>,
    next_id: &mut u32,
    nodes: &mut Vec<UiaNode>,
) {
    let deadline = Instant::now() + HOST_CHROME_BUDGET;
    let mut seen: HashSet<NodeKey> = HashSet::new();
    let mut queue: VecDeque<(IUIAutomationElement, usize)> = VecDeque::new();
    queue.push_back((root.clone(), 0));
    let mut visits = 0usize;
    while let Some((el, depth)) = queue.pop_front() {
        if nodes.len() >= end || visits >= HOST_CHROME_VISITS || Instant::now() >= deadline {
            break;
        }
        visits += 1;
        if depth > 0 {
            if let Some(node) = node_from_cached(&el, *next_id, window_hwnd, true) {
                let key = node_key(&node);
                if content.contains(&key) || !seen.insert(key) {
                    continue;
                }
                nodes.push(node);
                *next_id += 1;
            }
        }
        if depth >= query.depth_cap {
            continue;
        }
        // SAFETY: Walking child/sibling elements with a live walker and cache request.
        let mut child_opt = unsafe {
            query
                .walker
                .GetFirstChildElementBuildCache(&el, &query.cache)
        }
        .ok();
        let mut sibling_budget = 256usize;
        while let Some(child) = child_opt {
            if sibling_budget == 0 {
                break;
            }
            sibling_budget -= 1;
            // SAFETY: Advance to the next sibling before moving `child` into `queue`.
            let next_sibling = unsafe {
                query
                    .walker
                    .GetNextSiblingElementBuildCache(&child, &query.cache)
            }
            .ok();
            queue.push_back((child, depth + 1));
            child_opt = next_sibling;
        }
    }
}

/// Process ids whose parent is `parent_pid`, from a [`process_parents`] map.
fn children_of(parents: &[(u32, u32)], parent_pid: u32) -> HashSet<u32> {
    if parent_pid == 0 {
        return HashSet::new();
    }
    parents
        .iter()
        .filter(|(_, parent)| *parent == parent_pid)
        .map(|(pid, _)| *pid)
        .collect()
}

/// `(process id, parent process id)` for every running process.
fn process_parents() -> Vec<(u32, u32)> {
    let mut out = Vec::new();
    // SAFETY: The snapshot handle is wrapped at once in `ProcessHandleGuard`, which closes it;
    // `entry` is a stack struct with `dwSize` set as `Process32FirstW/NextW` require.
    unsafe {
        let Ok(snap) = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0) else {
            return out;
        };
        let _guard = ProcessHandleGuard(snap);
        let mut entry = PROCESSENTRY32W {
            dwSize: u32::try_from(std::mem::size_of::<PROCESSENTRY32W>()).unwrap_or(0),
            ..Default::default()
        };
        let mut more = Process32FirstW(snap, &raw mut entry).is_ok();
        while more {
            out.push((entry.th32ProcessID, entry.th32ParentProcessID));
            more = Process32NextW(snap, &raw mut entry).is_ok();
        }
    }
    out
}

/// True when `cand` is a window that draws `host`'s content: shown by one of the host's
/// child processes, never activated itself, unowned, and covering at least a quarter of the
/// host while lying inside it (embedded browsers such as `WebView2` work this way).
fn is_content_surface(
    host: &WindowInfo,
    cand: &WindowInfo,
    cand_ex_style: u32,
    children: &HashSet<u32>,
) -> bool {
    const SLACK: i32 = 16;
    let (h, c) = (&host.bounds, &cand.bounds);
    let inside = c.x >= h.x - SLACK
        && c.y >= h.y - SLACK
        && c.x + c.width <= h.x + h.width + SLACK
        && c.y + c.height <= h.y + h.height + SLACK;
    let area = |r: &RectPx| i64::from(r.width.max(0)) * i64::from(r.height.max(0));
    cand.hwnd != host.hwnd
        && children.contains(&cand.process_id)
        && cand.owner_hwnd == 0
        && !cand.is_minimized
        && cand_ex_style & WS_EX_NOACTIVATE.0 != 0
        && inside
        && area(c) * 4 >= area(h)
}

/// Content windows of top-level `hwnd`, largest first.
fn content_surfaces(hwnd: u64) -> Vec<u64> {
    let windows = enumerate_windows();
    let Some(host) = windows.iter().find(|w| w.hwnd == hwnd) else {
        return Vec::new();
    };
    let children = children_of(&process_parents(), host.process_id);
    if children.is_empty() {
        return Vec::new();
    }
    let mut found: Vec<&WindowInfo> = windows
        .iter()
        .filter(|w| {
            // SAFETY: `w.hwnd` came from `EnumWindows`; reading a stale handle's style yields 0.
            let ex = unsafe { GetWindowLongW(HWND(w.hwnd as usize as *mut _), GWL_EXSTYLE) };
            is_content_surface(host, w, u32::from_ne_bytes(ex.to_ne_bytes()), &children)
        })
        .collect();
    found
        .sort_by_key(|w| std::cmp::Reverse(i64::from(w.bounds.width) * i64::from(w.bounds.height)));
    found.into_iter().map(|w| w.hwnd).collect()
}

/// BFS over `ControlViewWalker` with the shared cache request, bounded by depth, nodes and
/// `visit_budget` (elements expanded; `usize::MAX` = unbounded).
fn walk_subtree_cached(
    query: &CachedQuery,
    root: &IUIAutomationElement,
    window_hwnd: u64,
    end: usize,
    visit_budget: usize,
    next_id: &mut u32,
    nodes: &mut Vec<UiaNode>,
) {
    let mut queue: VecDeque<(IUIAutomationElement, usize)> = VecDeque::new();
    queue.push_back((root.clone(), 0));
    let queue_cap = end.saturating_mul(3).max(64);
    let mut visits_left = visit_budget;

    while let Some((el, depth)) = queue.pop_front() {
        if nodes.len() >= end || visits_left == 0 {
            break;
        }
        visits_left -= 1;
        if depth > 0 {
            if let Some(node) = node_from_cached(&el, *next_id, window_hwnd, true) {
                nodes.push(node);
                *next_id += 1;
                if nodes.len() >= end {
                    break;
                }
            }
        }
        if depth >= query.depth_cap {
            continue;
        }
        // SAFETY: Walking child/sibling elements with a live walker and cache request.
        let mut child_opt = unsafe {
            query
                .walker
                .GetFirstChildElementBuildCache(&el, &query.cache)
        }
        .ok();
        let mut sibling_budget = 256usize;
        while let Some(child) = child_opt {
            if sibling_budget == 0 || queue.len() >= queue_cap {
                break;
            }
            sibling_budget -= 1;
            // SAFETY: Advance to the next sibling before moving `child` into `queue`.
            let next_sibling = unsafe {
                query
                    .walker
                    .GetNextSiblingElementBuildCache(&child, &query.cache)
            }
            .ok();
            queue.push_back((child, depth + 1));
            child_opt = next_sibling;
        }
    }
}

unsafe extern "system" fn collect_worker_defviews(hwnd: HWND, l_param: LPARAM) -> BOOL {
    // SAFETY: `l_param` borrows `&mut Vec<HWND>` on the synchronous caller stack.
    let list = unsafe { &mut *(l_param.0 as *mut Vec<HWND>) };
    if read_class_name(hwnd) == "WorkerW" {
        // SAFETY: Queries direct `SHELLDLL_DefView` child of a top-level `WorkerW`.
        if let Ok(view) = unsafe { FindWindowExW(hwnd, None, w!("SHELLDLL_DefView"), None) } {
            if !view.is_invalid() {
                list.push(view);
            }
        }
    }
    BOOL(1)
}

fn discover_shell_surface_hwnds() -> Vec<HWND> {
    let mut raw: Vec<HWND> = Vec::new();
    // SAFETY: Standard Win32 shell window discovery calls on live desktop.
    unsafe {
        if let Ok(progman) = FindWindowW(w!("Progman"), None) {
            if !progman.is_invalid() {
                if let Ok(view) = FindWindowExW(progman, None, w!("SHELLDLL_DefView"), None) {
                    if !view.is_invalid() {
                        raw.push(view);
                    }
                }
            }
        }
        let l_param = LPARAM((&raw mut raw) as isize);
        let _ = EnumWindows(Some(collect_worker_defviews), l_param);
    }

    let mut out: Vec<HWND> = Vec::new();
    let mut seen: Vec<isize> = Vec::new();
    let mut push_unique = |hwnd: HWND| {
        if !hwnd.is_invalid() && !seen.contains(&(hwnd.0 as isize)) {
            seen.push(hwnd.0 as isize);
            out.push(hwnd);
        }
    };

    for view in raw {
        // SAFETY: Prefer child `SysListView32` icon container when present, else use `SHELLDLL_DefView`.
        let list_hwnd = unsafe { FindWindowExW(view, None, w!("SysListView32"), None) };
        match list_hwnd {
            Ok(lv) if !lv.is_invalid() => push_unique(lv),
            _ => push_unique(view),
        }
    }
    // SAFETY: Locate primary and all secondary Windows 11 Taskbar windows.
    unsafe {
        if let Ok(tray) = FindWindowW(w!("Shell_TrayWnd"), None) {
            push_unique(tray);
        }
        let mut prev_sec = HWND::default();
        for _ in 0..32 {
            match FindWindowExW(
                HWND::default(),
                prev_sec,
                w!("Shell_SecondaryTrayWnd"),
                None,
            ) {
                Ok(sec_tray) if !sec_tray.is_invalid() => {
                    push_unique(sec_tray);
                    prev_sec = sec_tray;
                }
                _ => break,
            }
        }
    }
    out
}

/// Find the best matching [`UiaNode`] by case-insensitive substring match against `name` or `automation_id`.
#[must_use]
pub fn find_element_by_label<'a>(
    snapshot: &'a UiaTreeSnapshot,
    query: &str,
) -> Option<&'a UiaNode> {
    let needle = query.trim().to_ascii_lowercase();
    if needle.is_empty() {
        return None;
    }

    let mut best: Option<(u8, &'a UiaNode)> = None;
    for node in &snapshot.nodes {
        if !node.is_enabled {
            continue;
        }
        let name_l = node.name.to_ascii_lowercase();
        let auto_l = node.automation_id.to_ascii_lowercase();
        let score = if name_l == needle || auto_l == needle {
            3
        } else if name_l.starts_with(&needle) || auto_l.starts_with(&needle) {
            2
        } else {
            u8::from(name_l.contains(&needle) || auto_l.contains(&needle))
        };
        if score > 0 && best.is_none_or(|(b_score, _)| score > b_score) {
            best = Some((score, node));
            if score == 3 {
                break;
            }
        }
    }
    best.map(|(_, node)| node)
}

fn read_window_title_raw(hwnd: HWND) -> String {
    let mut buf = [0u16; 256];
    // SAFETY: `buf` is a mutable stack slice of 256 `u16` elements.
    let len = unsafe { GetWindowTextW(hwnd, &mut buf) };
    if len <= 0 {
        String::new()
    } else {
        String::from_utf16_lossy(&buf[..len as usize])
    }
}

fn read_window_title(hwnd: HWND) -> String {
    let raw = read_window_title_raw(hwnd);
    if raw.is_empty() {
        "Untitled".to_owned()
    } else {
        raw
    }
}

fn read_class_name(hwnd: HWND) -> String {
    let mut buf = [0u16; 128];
    // SAFETY: `buf` is a mutable stack slice of 128 `u16` elements.
    let len = unsafe { GetClassNameW(hwnd, &mut buf) };
    if len <= 0 {
        String::new()
    } else {
        String::from_utf16_lossy(&buf[..len as usize])
    }
}

fn read_window_pid(hwnd: HWND) -> u32 {
    let mut pid = 0u32;
    // SAFETY: `pid` is a valid mutable `u32` stack variable.
    unsafe {
        let _ = GetWindowThreadProcessId(hwnd, Some(&mut pid));
    }
    pid
}

fn read_process_basename(pid: u32) -> String {
    if pid == 0 {
        return String::new();
    }
    // SAFETY: `OpenProcess` handle is wrapped immediately in `ProcessHandleGuard`.
    let Ok(handle) = (unsafe { OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, false, pid) }) else {
        return String::new();
    };
    let guard = ProcessHandleGuard(handle);
    let mut buf = [0u16; 512];
    let mut size = u32::try_from(buf.len()).unwrap_or(512);
    // SAFETY: `guard.0` is valid and `buf` holds `size` UTF-16 code units.
    let ok = unsafe {
        QueryFullProcessImageNameW(
            guard.0,
            PROCESS_NAME_FORMAT(0),
            windows::core::PWSTR(buf.as_mut_ptr()),
            &raw mut size,
        )
    };
    if ok.is_err() || size == 0 {
        return String::new();
    }
    let len = (size as usize).min(buf.len());
    let full = String::from_utf16_lossy(&buf[..len]);
    full.rsplit(['\\', '/']).next().unwrap_or(&full).to_owned()
}

/// Control types kept even without a name/automation id (they are usually targetable by role).
fn keeps_unlabeled(control_type: &str) -> bool {
    matches!(
        control_type,
        "Edit" | "Document" | "TabItem" | "Slider" | "CheckBox" | "ComboBox"
    )
}

/// Raw cached UIA properties of one element (COM-free so filtering is unit-testable).
#[derive(Debug, Clone, PartialEq, Eq)]
struct RawElement {
    name: String,
    automation_id: String,
    control_type_id: i32,
    rect: RECT,
    is_enabled: bool,
    is_offscreen: bool,
    has_keyboard_focus: bool,
    is_selected: Option<bool>,
    value: Option<String>,
}

/// Apply `SkyFall`'s node filter to raw properties: drops offscreen / empty-bounds elements and,
/// when `require_label`, unlabeled elements whose role is not inherently targetable.
fn build_node(raw: RawElement, id: u32, window_hwnd: u64, require_label: bool) -> Option<UiaNode> {
    if raw.is_offscreen {
        return None;
    }
    let width = raw.rect.right.saturating_sub(raw.rect.left);
    let height = raw.rect.bottom.saturating_sub(raw.rect.top);
    if width <= 0 || height <= 0 {
        return None;
    }
    let label = control_type_label(raw.control_type_id);
    if require_label
        && raw.name.trim().is_empty()
        && raw.automation_id.trim().is_empty()
        && !keeps_unlabeled(label)
    {
        return None;
    }
    Some(UiaNode {
        id,
        name: raw.name,
        automation_id: raw.automation_id,
        control_type: label.to_owned(),
        bounds: RectPx::new(raw.rect.left, raw.rect.top, width, height),
        is_enabled: raw.is_enabled,
        has_keyboard_focus: raw.has_keyboard_focus,
        is_selected: raw.is_selected,
        window_hwnd,
        value: raw.value,
    })
}

/// Longest field text reported to the brain; enough to see what a form field holds.
const FIELD_VALUE_MAX_CHARS: usize = 120;

/// The cached text of an editable field or combo box, so the task agent can see what is
/// already typed. Password fields are never read.
///
/// # Safety
/// `el` must be a live element proxy whose cache request included the value properties.
unsafe fn cached_field_value(el: &IUIAutomationElement) -> Option<String> {
    // SAFETY: (caller) the cached getters only read values the cache request already fetched.
    let control = unsafe { el.CachedControlType() }.ok()?.0;
    // 50004 Edit, 50003 ComboBox, 50016 Spinner.
    if !matches!(control, 50004 | 50003 | 50016) {
        return None;
    }
    // SAFETY: as above; a missing property yields an empty VARIANT, not an error.
    let password = unsafe { el.GetCachedPropertyValueEx(UIA_IsPasswordPropertyId, true) }
        .ok()
        .and_then(|v| bool::try_from(&v).ok())
        .unwrap_or(false);
    if password {
        return None;
    }
    // SAFETY: as above.
    let value = unsafe { el.GetCachedPropertyValueEx(UIA_ValueValuePropertyId, true) }.ok()?;
    let text = BSTR::try_from(&value).ok()?.to_string();
    Some(clip_field_value(&text))
}

/// `text` with whitespace runs collapsed, cut to [`FIELD_VALUE_MAX_CHARS`] characters.
fn clip_field_value(text: &str) -> String {
    let joined = text.split_whitespace().collect::<Vec<_>>().join(" ");
    if joined.chars().count() <= FIELD_VALUE_MAX_CHARS {
        return joined;
    }
    let mut cut: String = joined.chars().take(FIELD_VALUE_MAX_CHARS).collect();
    cut.push('…');
    cut
}

/// Build a [`UiaNode`] from `Cached*` properties populated by the shared cache request.
fn node_from_cached(
    el: &IUIAutomationElement,
    id: u32,
    window_hwnd: u64,
    require_label: bool,
) -> Option<UiaNode> {
    // SAFETY: `Cached*` getters read properties already fetched by the cache request into the
    // live element proxy; no cross-process call is made and the element outlives this block.
    let raw = unsafe {
        RawElement {
            has_keyboard_focus: el.CachedHasKeyboardFocus().is_ok_and(BOOL::as_bool),
            is_selected: if el.CachedControlType().ok()?.0 == 50019 {
                el.GetCachedPropertyValueEx(UIA_SelectionItemIsSelectedPropertyId, true)
                    .ok()
                    .and_then(|value| bool::try_from(&value).ok())
            } else {
                None
            },
            value: cached_field_value(el),
            is_offscreen: el.CachedIsOffscreen().is_ok_and(BOOL::as_bool),
            rect: el.CachedBoundingRectangle().ok()?,
            name: el.CachedName().map(|s| s.to_string()).unwrap_or_default(),
            automation_id: el
                .CachedAutomationId()
                .map(|s| s.to_string())
                .unwrap_or_default(),
            control_type_id: el.CachedControlType().ok()?.0,
            is_enabled: el.CachedIsEnabled().map_or(true, BOOL::as_bool),
        }
    };
    build_node(raw, id, window_hwnd, require_label)
}

/// `UIA_*ControlTypeId` for a control type label from [`control_type_label`].
fn control_type_id(label: &str) -> Option<i32> {
    (50000..=50040).find(|id| control_type_label(*id) == label)
}

/// Index of the control in `found` that is `expected`: same identity (name, type, automation
/// id) and enabled. With several, the one at the same place; a single match may have moved
/// with its window. Anything else is ambiguous and refused.
fn pick_control(expected: &UiaNode, found: &[UiaNode]) -> Option<usize> {
    let same: Vec<usize> = found
        .iter()
        .enumerate()
        .filter(|(_, n)| {
            n.is_enabled
                && n.control_type == expected.control_type
                && n.name == expected.name
                && n.automation_id == expected.automation_id
        })
        .map(|(i, _)| i)
        .collect();
    match same.as_slice() {
        [only] => Some(*only),
        [] => None,
        many => many
            .iter()
            .copied()
            .find(|&i| found[i].bounds == expected.bounds),
    }
}

/// Press, toggle, select or expand `el` through the first pattern its role supports.
fn activate_by_pattern(el: &IUIAutomationElement, control_type: &str) -> Result<(), UiaError> {
    // SAFETY: `el` is a live element on the inspector's COM thread; each typed pattern is a
    // reference-counted COM object held only for the synchronous call below.
    unsafe {
        let order: &[i32] = match control_type {
            "CheckBox" => &[UIA_TogglePatternId.0, UIA_InvokePatternId.0],
            "ListItem" | "TreeItem" | "RadioButton" | "TabItem" | "DataItem" => {
                &[UIA_SelectionItemPatternId.0, UIA_InvokePatternId.0]
            }
            "ComboBox" | "SplitButton" => &[UIA_ExpandCollapsePatternId.0, UIA_InvokePatternId.0],
            "Button" | "Hyperlink" | "MenuItem" => {
                &[UIA_InvokePatternId.0, UIA_ExpandCollapsePatternId.0]
            }
            _ => return Err(UiaError::InvalidControl),
        };
        for &pattern in order {
            if pattern == UIA_InvokePatternId.0 {
                if let Ok(p) =
                    el.GetCurrentPatternAs::<IUIAutomationInvokePattern>(UIA_InvokePatternId)
                {
                    p.Invoke()?;
                    return Ok(());
                }
            } else if pattern == UIA_TogglePatternId.0 {
                if let Ok(p) =
                    el.GetCurrentPatternAs::<IUIAutomationTogglePattern>(UIA_TogglePatternId)
                {
                    p.Toggle()?;
                    return Ok(());
                }
            } else if pattern == UIA_SelectionItemPatternId.0 {
                if let Ok(p) = el.GetCurrentPatternAs::<IUIAutomationSelectionItemPattern>(
                    UIA_SelectionItemPatternId,
                ) {
                    p.Select()?;
                    return Ok(());
                }
            } else if let Ok(p) = el.GetCurrentPatternAs::<IUIAutomationExpandCollapsePattern>(
                UIA_ExpandCollapsePatternId,
            ) {
                if p.CurrentExpandCollapseState()? == ExpandCollapseState_Collapsed {
                    p.Expand()?;
                } else {
                    p.Collapse()?;
                }
                return Ok(());
            }
        }
    }
    Err(UiaError::InvalidControl)
}

/// Replace the text of an editable field, then read it back: the action only counts if the
/// field now holds exactly `text`.
fn set_text_by_pattern(el: &IUIAutomationElement, text: &str) -> Result<(), UiaError> {
    // SAFETY: `el` is a live element on the inspector's COM thread; the value pattern is a
    // reference-counted COM object held only for these synchronous calls.
    unsafe {
        let value: IUIAutomationValuePattern = el
            .GetCurrentPatternAs(UIA_ValuePatternId)
            .map_err(|_| UiaError::InvalidControl)?;
        if value.CurrentIsReadOnly()?.as_bool() {
            return Err(UiaError::InvalidControl);
        }
        value.SetValue(&BSTR::from(text))?;
        if value.CurrentValue()? != text {
            return Err(UiaError::InvalidControl);
        }
    }
    Ok(())
}

/// Human-readable UIA control type name for a `UIA_*ControlTypeId` value.
fn control_type_label(id: i32) -> &'static str {
    match id {
        50000 => "Button",
        50001 => "Calendar",
        50002 => "CheckBox",
        50003 => "ComboBox",
        50004 => "Edit",
        50005 => "Hyperlink",
        50006 => "Image",
        50007 => "ListItem",
        50008 => "List",
        50009 => "Menu",
        50010 => "MenuBar",
        50011 => "MenuItem",
        50012 => "ProgressBar",
        50013 => "RadioButton",
        50014 => "ScrollBar",
        50015 => "Slider",
        50016 => "Spinner",
        50017 => "StatusBar",
        50018 => "Tab",
        50019 => "TabItem",
        50020 => "Text",
        50021 => "ToolBar",
        50022 => "ToolTip",
        50023 => "Tree",
        50024 => "TreeItem",
        50025 => "Custom",
        50026 => "Group",
        50027 => "Thumb",
        50028 => "DataGrid",
        50029 => "DataItem",
        50030 => "Document",
        50031 => "SplitButton",
        50032 => "Window",
        50033 => "Pane",
        50034 => "Header",
        50035 => "HeaderItem",
        50036 => "Table",
        50037 => "TitleBar",
        50038 => "Separator",
        50039 => "SemanticZoom",
        50040 => "AppBar",
        _ => "Control",
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn node(name: &str, kind: &str, id: &str, x: i32, enabled: bool) -> UiaNode {
        UiaNode {
            id: 0,
            name: name.to_owned(),
            automation_id: id.to_owned(),
            control_type: kind.to_owned(),
            bounds: RectPx::new(x, 10, 80, 30),
            is_enabled: enabled,
            has_keyboard_focus: false,
            is_selected: None,
            window_hwnd: 9,
            value: None,
        }
    }

    #[test]
    fn control_type_ids_round_trip() {
        assert_eq!(control_type_id("Button"), Some(50000));
        assert_eq!(control_type_id("Edit"), Some(50004));
        assert_eq!(control_type_id("AppBar"), Some(50040));
        assert_eq!(control_type_id("Nonsense"), None);
    }

    #[test]
    fn pick_control_accepts_a_single_match_even_after_the_window_moved() {
        let expected = node("Send", "Button", "send", 100, true);
        let moved = node("Send", "Button", "send", 400, true);
        assert_eq!(pick_control(&expected, &[moved]), Some(0));
    }

    #[test]
    fn pick_control_uses_place_to_break_ties_and_refuses_ambiguity() {
        let expected = node("Reply", "Button", "", 100, true);
        let other = node("Reply", "Button", "", 300, true);
        let same_place = node("Reply", "Button", "", 100, true);
        assert_eq!(
            pick_control(&expected, &[other.clone(), same_place]),
            Some(1)
        );
        let elsewhere = node("Reply", "Button", "", 500, true);
        assert_eq!(pick_control(&expected, &[other, elsewhere]), None);
    }

    #[test]
    fn pick_control_refuses_disabled_or_different_controls() {
        let expected = node("Send", "Button", "send", 100, true);
        assert_eq!(
            pick_control(&expected, &[node("Send", "Button", "send", 100, false)]),
            None
        );
        assert_eq!(
            pick_control(&expected, &[node("Send", "MenuItem", "send", 100, true)]),
            None
        );
        assert_eq!(
            pick_control(&expected, &[node("Sent", "Button", "send", 100, true)]),
            None
        );
    }

    #[test]
    fn background_walk_budget_scales_with_share_and_saturates() {
        assert_eq!(background_visit_budget(0), BACKGROUND_VISITS_BASE);
        assert_eq!(
            background_visit_budget(10),
            10 * BACKGROUND_VISITS_PER_NODE + BACKGROUND_VISITS_BASE
        );
        assert_eq!(background_visit_budget(usize::MAX), usize::MAX);
    }

    #[test]
    fn enumeration_excludes_skyfall_overlay_and_panel_windows() {
        assert!(is_enum_excluded_class("SkyFallOverlayWindowClass"));
        assert!(is_enum_excluded_class("SkyFallPanelWindowClass"));
        assert!(is_enum_excluded_class("SkyFallCapsuleWindowClass"));
        assert!(is_enum_excluded_class("SkyFallNoteWindowClass"));
        assert!(is_skyfall_surface_class("SkyFallCapsuleWindowClass"));
        assert!(!is_skyfall_surface_class("Chrome_WidgetWin_1"));
        assert!(is_enum_excluded_class("Shell_TrayWnd"));
        assert!(!is_enum_excluded_class("Chrome_WidgetWin_1"));
        assert!(!is_enum_excluded_class("Notepad"));
    }

    #[test]
    fn fuzzy_label_matching_prefers_exact_enabled_node() {
        let snap = UiaTreeSnapshot {
            request_id: 0,
            timestamp_ms: 0,
            window_title: "Demo".into(),
            process_id: 1,
            nodes: vec![
                UiaNode {
                    id: 1,
                    name: "Save As...".into(),
                    automation_id: String::new(),
                    control_type: "Button".into(),
                    bounds: RectPx::new(0, 0, 80, 30),
                    is_enabled: true,
                    has_keyboard_focus: false,
                    is_selected: None,
                    window_hwnd: 1,
                    value: None,
                },
                UiaNode {
                    id: 2,
                    name: "Save".into(),
                    automation_id: "btnSave".into(),
                    control_type: "Button".into(),
                    bounds: RectPx::new(100, 0, 60, 30),
                    is_enabled: true,
                    has_keyboard_focus: false,
                    is_selected: None,
                    window_hwnd: 1,
                    value: None,
                },
            ],
        };
        let found = find_element_by_label(&snap, "save").expect("match");
        assert_eq!(found.id, 2);
    }

    #[test]
    fn primary_window_beats_owned_popup_even_when_behind() {
        let mut wins = test_windows();
        let mut popup = wins[1].clone();
        popup.hwnd = 33;
        popup.owner_hwnd = 20;
        popup.is_overlay = true;
        popup.z_order = 0;
        wins.insert(0, popup);
        assert_eq!(
            find_window(&wins, None, Some("zen")).map(|w| w.hwnd),
            Some(20)
        );
        assert_eq!(find_window(&wins, Some(33), None).map(|w| w.hwnd), Some(33));
    }

    #[test]
    fn quadrants_cover_negative_monitor_with_odd_work_area() {
        let work = RECT {
            left: -1601,
            top: -101,
            right: 0,
            bottom: 900,
        };
        assert_eq!(
            snap_bounds(work, WindowOperation::SnapTopLeft),
            RectPx::new(-1601, -101, 800, 500)
        );
        assert_eq!(
            snap_bounds(work, WindowOperation::SnapBottomRight),
            RectPx::new(-801, 399, 801, 501)
        );
        assert_eq!(
            snap_bounds(work, WindowOperation::SnapRight),
            RectPx::new(-801, -101, 801, 1001)
        );
    }

    #[test]
    fn content_surface_is_a_child_process_window_over_the_host() {
        let host = WindowInfo {
            hwnd: 1,
            process_id: 100,
            bounds: RectPx::new(-9, -9, 1938, 1158),
            ..test_windows()[0].clone()
        };
        let view = WindowInfo {
            hwnd: 2,
            process_id: 200,
            bounds: RectPx::new(0, 0, 1920, 1140),
            owner_hwnd: 0,
            is_minimized: false,
            ..test_windows()[0].clone()
        };
        let children: HashSet<u32> = [200].into_iter().collect();
        let no_activate = WS_EX_NOACTIVATE.0;
        assert!(is_content_surface(&host, &view, no_activate, &children));
        // An ordinary window of another app, or one that takes focus, is not content.
        assert!(!is_content_surface(
            &host,
            &view,
            no_activate,
            &HashSet::new()
        ));
        assert!(!is_content_surface(&host, &view, 0, &children));
        // A small popup (a tooltip, a menu) is not the content either.
        let tip = WindowInfo {
            bounds: RectPx::new(100, 100, 200, 40),
            ..view.clone()
        };
        assert!(!is_content_surface(&host, &tip, no_activate, &children));
        // Nor a window outside the host or the host itself.
        let away = WindowInfo {
            bounds: RectPx::new(2000, 0, 1920, 1140),
            ..view.clone()
        };
        assert!(!is_content_surface(&host, &away, no_activate, &children));
        assert!(!is_content_surface(
            &host,
            &host,
            no_activate,
            &[100].into_iter().collect()
        ));
    }

    #[test]
    fn node_keys_match_only_the_same_control() {
        let node = UiaNode {
            id: 1,
            name: "Sakshi 8:03 am".into(),
            automation_id: String::new(),
            control_type: "DataItem".into(),
            bounds: RectPx::new(81, 557, 461, 96),
            is_enabled: true,
            has_keyboard_focus: false,
            is_selected: None,
            window_hwnd: 7,
            value: None,
        };
        let copy = UiaNode {
            id: 9,
            ..node.clone()
        };
        let other = UiaNode {
            bounds: RectPx::new(81, 652, 461, 96),
            ..node.clone()
        };
        assert_eq!(node_key(&node), node_key(&copy));
        assert_ne!(node_key(&node), node_key(&other));
    }

    #[test]
    fn find_window_prefers_process_stem_over_terminal_title() {
        let wins = test_windows();
        let matched = find_window(&wins, None, Some("zen")).expect("zen window");
        assert_eq!(matched.hwnd, 20);
        assert_eq!(matched.process_name, "zen.exe");
        assert!(find_window(&wins, Some(30), Some("zen")).is_none());
    }

    #[test]
    fn focus_requires_live_foreground_with_original_identity() {
        let wins = test_windows();
        let target = &wins[0];
        assert!(verify_focus(target, None, 10).is_err());
        assert!(verify_focus(target, Some(target.clone()), 20).is_err());
        assert!(verify_focus(target, Some(wins[1].clone()), 20).is_err());
        let mut stale = target.clone();
        stale.process_id += 1;
        assert!(verify_focus(target, Some(stale), 10).is_err());
        assert!(verify_focus(target, Some(target.clone()), 10).is_ok());
    }

    fn test_windows() -> Vec<WindowInfo> {
        vec![
            WindowInfo {
                hwnd: 10,
                process_id: 100,
                process_name: "WindowsTerminal.exe".into(),
                title: "Close my Zen browser tab - PowerShell".into(),
                class_name: "CASCADIA_HOSTING_WINDOW_CLASS".into(),
                bounds: RectPx::new(0, 0, 900, 700),
                is_foreground: true,
                is_minimized: false,
                is_maximized: false,
                z_order: 0,
                is_topmost: false,
                is_overlay: false,
                owner_hwnd: 0,
            },
            WindowInfo {
                hwnd: 20,
                process_id: 2608,
                process_name: "zen.exe".into(),
                title: "YouTube - Zen Browser".into(),
                class_name: "MozillaWindowClass".into(),
                bounds: RectPx::new(0, 0, 1920, 1160),
                is_foreground: false,
                is_minimized: false,
                is_maximized: true,
                z_order: 1,
                is_topmost: false,
                is_overlay: false,
                owner_hwnd: 0,
            },
        ]
    }
    #[test]
    fn field_values_are_clipped_and_whitespace_collapsed() {
        assert_eq!(clip_field_value("  Kadam \n Kadam "), "Kadam Kadam");
        let long = "x".repeat(FIELD_VALUE_MAX_CHARS + 10);
        let cut = clip_field_value(&long);
        assert_eq!(cut.chars().count(), FIELD_VALUE_MAX_CHARS + 1);
        assert!(cut.ends_with('…'));
    }

    fn raw(name: &str, auto: &str, ct: i32, rect: (i32, i32, i32, i32)) -> RawElement {
        RawElement {
            name: name.to_owned(),
            automation_id: auto.to_owned(),
            control_type_id: ct,
            rect: RECT {
                left: rect.0,
                top: rect.1,
                right: rect.2,
                bottom: rect.3,
            },
            is_enabled: true,
            has_keyboard_focus: false,
            is_selected: None,
            is_offscreen: false,
            value: Some("typed".to_owned()),
        }
    }

    #[test]
    fn control_type_labels_match_uia_constants() {
        use windows::Win32::UI::Accessibility::{
            UIA_AppBarControlTypeId, UIA_ButtonControlTypeId, UIA_CustomControlTypeId,
            UIA_DataGridControlTypeId, UIA_EditControlTypeId, UIA_GroupControlTypeId,
            UIA_PaneControlTypeId, UIA_SplitButtonControlTypeId, UIA_TitleBarControlTypeId,
            UIA_ToolBarControlTypeId, UIA_WindowControlTypeId,
        };
        assert_eq!(control_type_label(UIA_ButtonControlTypeId.0), "Button");
        assert_eq!(control_type_label(UIA_EditControlTypeId.0), "Edit");
        assert_eq!(control_type_label(UIA_GroupControlTypeId.0), "Group");
        assert_eq!(control_type_label(UIA_CustomControlTypeId.0), "Custom");
        assert_eq!(control_type_label(UIA_ToolBarControlTypeId.0), "ToolBar");
        assert_eq!(control_type_label(UIA_TitleBarControlTypeId.0), "TitleBar");
        assert_eq!(control_type_label(UIA_DataGridControlTypeId.0), "DataGrid");
        assert_eq!(
            control_type_label(UIA_SplitButtonControlTypeId.0),
            "SplitButton"
        );
        assert_eq!(control_type_label(UIA_WindowControlTypeId.0), "Window");
        assert_eq!(control_type_label(UIA_PaneControlTypeId.0), "Pane");
        assert_eq!(control_type_label(UIA_AppBarControlTypeId.0), "AppBar");
        assert_eq!(control_type_label(12345), "Control");
    }

    #[test]
    fn decoration_walk_is_bounded_to_anonymous_children() {
        let button =
            build_node(raw("Search", "", 50000, (-200, 0, -100, 55)), 0, 10, true).unwrap();
        let mut child = build_node(raw("", "", 50026, (-180, 10, -140, 40)), 0, 10, false).unwrap();
        assert!(anonymous_decoration(&child) && contains_decoration(&button, &child));
        child.name = "Other".into();
        assert!(!anonymous_decoration(&child));
        child.bounds.x = -201;
        assert!(!contains_decoration(&button, &child));
    }

    #[test]
    fn control_identity_ignores_snapshot_id_but_requires_exact_owner_role_and_location() {
        let a = build_node(
            raw("Play", "id", 50000, (-1900, 10, -1820, 40)),
            1,
            99,
            true,
        )
        .unwrap();
        let mut b = a.clone();
        b.id = 2;
        assert!(same_control(&a, &b));
        b.bounds.x += 1;
        assert!(!same_control(&a, &b));
        {
            let mut changed = a.clone();
            changed.window_hwnd = 88;
            assert!(!same_control(&a, &changed));
            changed.window_hwnd = 99;
            changed.control_type = "Edit".into();
            assert!(!same_control(&a, &changed));
        }
    }

    #[test]
    fn build_node_filters_offscreen_empty_and_unlabeled() {
        let ok = build_node(raw("Save", "", 50000, (-1900, 10, -1820, 40)), 7, 99, true)
            .expect("labelled button kept");
        assert_eq!(ok.id, 7);
        assert_eq!(ok.window_hwnd, 99);
        assert_eq!(ok.control_type, "Button");
        assert_eq!(ok.bounds, RectPx::new(-1900, 10, 80, 30));

        let mut off = raw("Save", "", 50000, (0, 0, 10, 10));
        off.is_offscreen = true;
        assert!(build_node(off, 1, 0, true).is_none());
        assert!(build_node(raw("Save", "", 50000, (5, 5, 5, 20)), 1, 0, true).is_none());
        // Unlabelled pane dropped in snapshots but kept for point hit-tests.
        assert!(build_node(raw(" ", "", 50033, (0, 0, 100, 100)), 1, 0, true).is_none());
        assert!(build_node(raw("", "", 50033, (0, 0, 100, 100)), 0, 0, false).is_some());
        // Unlabelled edit fields are always kept.
        assert!(build_node(raw("", "", 50004, (0, 0, 100, 20)), 1, 0, true).is_some());
    }

    #[test]
    fn node_budget_weights_foreground_window() {
        let cross = plan_node_budget(500, false, true);
        assert_eq!(cross.foreground, 300);
        assert_eq!(cross.shell, 75);
        assert_eq!(cross.background, 125);
        assert_eq!(cross.foreground + cross.shell + cross.background, 500);

        let shell_fg = plan_node_budget(500, false, false);
        assert_eq!(shell_fg.foreground, 0);
        assert_eq!(shell_fg.shell + shell_fg.background, 500);

        let fg_only = plan_node_budget(500, true, true);
        assert_eq!(fg_only.foreground, 400);
        assert_eq!(fg_only.shell, 100);
        assert_eq!(fg_only.background, 0);
        assert_eq!(plan_node_budget(2000, true, true).shell, 120);
        assert_eq!(plan_node_budget(3, true, true).foreground, 3);

        let desktop_only = plan_node_budget(500, true, false);
        assert_eq!(desktop_only.shell, 500);

        assert_eq!(fair_share(125, 5), 25);
        assert_eq!(fair_share(3, 9), 1);
        assert_eq!(fair_share(0, 3), 0);
        assert_eq!(fair_share(10, 0), 10);
    }
}
