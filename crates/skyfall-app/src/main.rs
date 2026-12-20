//! SkyFall: the setup and settings window.
//!
//! Starts SkyFall (the Python brain and the native daemon) without a terminal, shows what it
//! is doing, and holds the few settings a person needs. Closing the window while SkyFall runs
//! keeps it running in the notification area; "Quit SkyFall" there stops everything.
//!
//! `--background` (used by "Start with Windows") starts SkyFall without showing the window.
#![windows_subsystem = "windows"]

mod activity;
mod agent;
mod checks;
mod cursor_art;
mod gfx;
mod icon;
mod settings;
mod startup;
mod theme;
mod tray;
mod ui;
mod update;

use std::cell::RefCell;
use std::sync::PoisonError;

use windows::core::{w, HSTRING, PCWSTR};
use windows::Win32::Foundation::{
    CloseHandle, GetLastError, BOOL, ERROR_ALREADY_EXISTS, HANDLE, HGLOBAL, HWND, LPARAM, LRESULT,
    RECT, WPARAM,
};
use windows::Win32::Graphics::Dwm::{
    DwmSetWindowAttribute, DWMWA_CAPTION_COLOR, DWMWA_USE_IMMERSIVE_DARK_MODE,
};
use windows::Win32::Graphics::Gdi::{
    BeginPaint, EndPaint, GetMonitorInfoW, InvalidateRect, MonitorFromWindow, MONITORINFO,
    MONITOR_DEFAULTTONEAREST, PAINTSTRUCT,
};
use windows::Win32::System::Com::{CoInitializeEx, CoUninitialize, COINIT_APARTMENTTHREADED};
use windows::Win32::System::DataExchange::{CloseClipboard, GetClipboardData, OpenClipboard};
use windows::Win32::System::LibraryLoader::GetModuleHandleW;
use windows::Win32::System::Memory::{GlobalLock, GlobalUnlock};
use windows::Win32::System::Ole::CF_UNICODETEXT;
use windows::Win32::System::Threading::CreateMutexW;
use windows::Win32::UI::Controls::WM_MOUSELEAVE;
use windows::Win32::UI::HiDpi::{
    GetDpiForWindow, SetProcessDpiAwarenessContext, DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2,
};
use windows::Win32::UI::Input::KeyboardAndMouse::{
    GetKeyState, RegisterHotKey, ReleaseCapture, SetCapture, TrackMouseEvent, UnregisterHotKey,
    MOD_CONTROL, MOD_NOREPEAT, TME_LEAVE, TRACKMOUSEEVENT, VK_BACK, VK_CONTROL, VK_DOWN, VK_END,
    VK_ESCAPE, VK_HOME, VK_NEXT, VK_PRIOR, VK_RETURN, VK_SHIFT, VK_SPACE, VK_TAB, VK_UP,
};
use windows::Win32::UI::Shell::ShellExecuteW;
use windows::Win32::UI::WindowsAndMessaging::{
    CreateWindowExW, DefWindowProcW, DestroyWindow, DispatchMessageW, FindWindowW, GetClientRect,
    GetMessageW, GetWindowLongPtrW, IsWindowVisible, KillTimer, LoadCursorW, PostMessageW,
    PostQuitMessage, RegisterClassExW, RegisterWindowMessageW, SendMessageW, SetCursor,
    SetForegroundWindow, SetTimer, SetWindowLongPtrW, SetWindowPos, ShowWindow, TranslateMessage,
    CS_HREDRAW, CS_VREDRAW, CW_USEDEFAULT, GWLP_USERDATA, HICON, HTCLIENT, ICON_BIG, ICON_SMALL,
    IDC_ARROW, IDC_HAND, IDC_IBEAM, MINMAXINFO, MSG, SWP_NOACTIVATE, SWP_NOZORDER, SW_HIDE,
    SW_SHOW, SW_SHOWNORMAL, WINDOW_EX_STYLE, WM_APP, WM_CHAR, WM_CLOSE, WM_DESTROY, WM_DPICHANGED,
    WM_GETMINMAXINFO, WM_HOTKEY, WM_KEYDOWN, WM_LBUTTONDOWN, WM_LBUTTONUP, WM_MOUSEMOVE,
    WM_MOUSEWHEEL, WM_PAINT, WM_SETCURSOR, WM_SETICON, WM_SETTINGCHANGE, WM_SIZE, WM_TIMER,
    WNDCLASSEXW, WS_OVERLAPPEDWINDOW,
};

use crate::agent::{Agent, AgentState, WM_APP_AGENT};
use crate::checks::{CheckKind, CheckState, Checks, WM_APP_CHECK};
use crate::gfx::Gfx;
use crate::icon::{cursor_icon, dot_icon, Icon};
use crate::settings::{root, AppPrefs, ConfirmMode, Settings, SettingsFiles};
use crate::theme::{Palette, AMBER, BLUE};
use crate::tray::{Tray, TrayCommand, WM_APP_TRAY};
use crate::ui::{Action, Data, Hit, Page, View, KEY_URL};
use crate::update::{UpdateState, Updater, WM_APP_UPDATE};

const CLASS: PCWSTR = w!("SkyFallAppWindow");
/// A second launch asks the running window to show itself.
const WM_APP_SHOW: u32 = WM_APP + 43;
const ANIM_TIMER: usize = 1;
const RETRY_TIMER: usize = 2;
/// Ctrl+Space, held by this window only while SkyFall is off (the daemon owns it while on).
const START_HOTKEY: i32 = 1;
const FRAME_MS: u32 = 33;
const START_SIZE: (f32, f32) = (960.0, 640.0);
const MIN_SIZE: (f32, f32) = (760.0, 520.0);
const MAX_KEY_LEN: usize = 200;

/// Things that call back into the window procedure, done after the app borrow is released.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Effect {
    Show,
    Hide,
    Destroy,
    OpenUrl,
    OpenFolder,
    TrayMenu(Option<bool>),
}

struct Icons {
    big: Icon,
    small: Icon,
    running: Icon,
    stopped: Icon,
    problem: Icon,
}

// Plain state flags of the one window; grouping them would only add indirection.
#[allow(clippy::struct_excessive_bools)]
struct App {
    hwnd: HWND,
    gfx: Gfx,
    dpi: f32,
    view: View,
    hits: Vec<Hit>,
    agent: Agent,
    checks: Checks,
    updater: Updater,
    files: SettingsFiles,
    settings: Settings,
    prefs: AppPrefs,
    startup: bool,
    started_with: Option<Settings>,
    restart_pending: bool,
    notice: Option<String>,
    pal: Palette,
    key_tail: Option<String>,
    tray: Option<Tray>,
    icons: Icons,
    mouse: (f32, f32),
    tracking_leave: bool,
    timer_on: bool,
    /// Ctrl+Space is registered to this window (SkyFall is off).
    hotkey: bool,
    taskbar_created: u32,
}

/// Owns the single-instance mutex.
struct InstanceLock(HANDLE);

impl Drop for InstanceLock {
    fn drop(&mut self) {
        // SAFETY: the handle came from `CreateMutexW` in `main` and is closed exactly once.
        let _ = unsafe { CloseHandle(self.0) };
    }
}

/// Balances `CoInitializeEx` (needed by `ShellExecuteW`).
struct ComGuard;

impl Drop for ComGuard {
    fn drop(&mut self) {
        // SAFETY: paired with the successful `CoInitializeEx` on this same thread in `main`.
        unsafe { CoUninitialize() };
    }
}

fn main() {
    // SAFETY: called once at process entry before any window exists.
    let _ = unsafe { SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2) };
    let background = std::env::args().any(|a| a == "--background");
    // `--no-start`: open the window without starting SkyFall (for looking at settings only).
    let no_start = std::env::args().any(|a| a == "--no-start");
    // `--page setup|settings|about`: open on that page (for shortcuts such as "SkyFall settings").
    let args: Vec<String> = std::env::args().collect();
    let first_page = args
        .iter()
        .position(|a| a == "--page")
        .and_then(|i| args.get(i + 1))
        .and_then(|name| match name.as_str() {
            "setup" => Some(Page::Setup),
            "settings" => Some(Page::Settings),
            "about" => Some(Page::About),
            "home" => Some(Page::Home),
            _ => None,
        });

    // SAFETY: creating a named mutex with default security; the guard closes it.
    let Ok(mutex) = (unsafe { CreateMutexW(None, true, w!("Local\\SkyFall.App.Single")) }) else {
        return;
    };
    let _lock = InstanceLock(mutex);
    // SAFETY: reads the calling thread's last-error value set by `CreateMutexW`.
    if unsafe { GetLastError() } == ERROR_ALREADY_EXISTS {
        // SAFETY: looking up our own window class; posting is harmless if it is gone.
        if let Ok(other) = unsafe { FindWindowW(CLASS, None) } {
            let _ = unsafe { PostMessageW(other, WM_APP_SHOW, WPARAM(0), LPARAM(0)) };
        }
        return;
    }
    // SAFETY: initialises COM for this (GUI) thread; balanced by `ComGuard`.
    let _com = unsafe { CoInitializeEx(None, COINIT_APARTMENTTHREADED) }
        .is_ok()
        .then_some(ComGuard);

    let Some(app) = create_window() else { return };
    let hwnd = app.borrow().hwnd;
    let start_listening = app.borrow().prefs.listen_on_start;
    {
        let mut a = app.borrow_mut();
        if a.key_tail.is_some() {
            if !no_start {
                if let Err(e) = a.agent.start(start_listening) {
                    a.notice = Some(e);
                }
                a.started_with = Some(a.settings.clone());
            }
        } else {
            a.view.page = Page::Setup;
            a.checks.run(CheckKind::Mic, None);
            a.checks.run(CheckKind::Claude, None);
        }
        if let Some(page) = first_page {
            a.go(page);
        }
        a.refresh_tray();
    }
    if !background || app.borrow().key_tail.is_none() {
        // SAFETY: `hwnd` is the live main window.
        unsafe {
            let _ = ShowWindow(hwnd, SW_SHOW);
            let _ = SetForegroundWindow(hwnd);
        }
    }

    let mut msg = MSG::default();
    // SAFETY: standard message loop on the thread that owns the window.
    while unsafe { GetMessageW(&mut msg, None, 0, 0) }.as_bool() {
        // SAFETY: `msg` was filled by `GetMessageW`.
        unsafe {
            let _ = TranslateMessage(&msg);
            DispatchMessageW(&msg);
        }
    }
    // `app` drops here: the agent is asked to stop and its process tree ends with the job.
    drop(app);
}

// One linear setup sequence; splitting it would scatter the handle-ownership story.
#[allow(clippy::too_many_lines)]
fn create_window() -> Option<Box<RefCell<App>>> {
    // SAFETY: the module handle of this executable; no ownership is transferred.
    let instance = unsafe { GetModuleHandleW(None) }.ok()?;
    let class = WNDCLASSEXW {
        cbSize: std::mem::size_of::<WNDCLASSEXW>() as u32,
        style: CS_HREDRAW | CS_VREDRAW,
        lpfnWndProc: Some(wndproc),
        hInstance: instance.into(),
        // SAFETY: loading a stock system cursor.
        hCursor: unsafe { LoadCursorW(None, IDC_ARROW) }.unwrap_or_default(),
        lpszClassName: CLASS,
        ..Default::default()
    };
    // SAFETY: `class` is fully initialised and its strings are static.
    if unsafe { RegisterClassExW(&class) } == 0 {
        return None;
    }
    // SAFETY: creates the top-level window of the registered class; size is fixed below once
    // the window's DPI is known.
    let hwnd = unsafe {
        CreateWindowExW(
            WINDOW_EX_STYLE(0),
            CLASS,
            w!("SkyFall"),
            WS_OVERLAPPEDWINDOW,
            CW_USEDEFAULT,
            CW_USEDEFAULT,
            CW_USEDEFAULT,
            CW_USEDEFAULT,
            None,
            None,
            instance,
            None,
        )
    }
    .ok()?;
    // SAFETY: `hwnd` is the live window just created.
    let dpi = unsafe { GetDpiForWindow(hwnd) }.max(96) as f32;
    let scale = dpi / 96.0;
    let gfx = Gfx::new(hwnd, dpi).ok()?;
    let small = (16.0 * scale).round() as u32;
    let icons = Icons {
        big: cursor_icon((32.0 * scale).round() as u32)?,
        small: cursor_icon(small)?,
        running: dot_icon(small, BLUE)?,
        stopped: dot_icon(small, 0x008E_8E93)?,
        problem: dot_icon(small, AMBER)?,
    };
    let files = SettingsFiles::standard();
    let (settings, notice) = match settings::load(&files) {
        Ok(s) => (s, None),
        Err(e) => (
            Settings::default(),
            Some(format!(
                "Your settings file could not be read, so defaults are shown ({e})."
            )),
        ),
    };
    let pal = Palette::current();
    let app = App {
        hwnd,
        gfx,
        dpi,
        view: View::default(),
        hits: Vec::new(),
        agent: Agent::new(hwnd),
        checks: Checks::new(hwnd),
        updater: Updater::new(hwnd),
        files,
        settings,
        prefs: settings::load_prefs(&settings::prefs_path()),
        startup: startup::is_enabled(),
        started_with: None,
        restart_pending: false,
        notice,
        pal,
        key_tail: settings::saved_key_tail(&settings::env_file()),
        tray: None,
        icons,
        mouse: (-1.0, -1.0),
        tracking_leave: false,
        timer_on: false,
        hotkey: false,
        // SAFETY: registering (or looking up) a well-known message name.
        taskbar_created: unsafe { RegisterWindowMessageW(w!("TaskbarCreated")) },
    };
    let boxed = Box::new(RefCell::new(app));
    // SAFETY: stores a pointer to the boxed app in the window. The box outlives the window's
    // message processing: `main` drops it only after the loop ends, and WM_DESTROY clears it.
    unsafe { SetWindowLongPtrW(hwnd, GWLP_USERDATA, std::ptr::addr_of!(*boxed) as isize) };
    {
        let mut a = boxed.borrow_mut();
        // SAFETY: setting the window's own icons; the handles live as long as `App`.
        unsafe {
            SendMessageW(
                hwnd,
                WM_SETICON,
                WPARAM(ICON_BIG as usize),
                LPARAM(a.icons.big.0 .0 as isize),
            );
            SendMessageW(
                hwnd,
                WM_SETICON,
                WPARAM(ICON_SMALL as usize),
                LPARAM(a.icons.small.0 .0 as isize),
            );
        }
        apply_title_bar(hwnd, a.pal);
        a.tray = Some(Tray::add(hwnd, a.icons.stopped.0, "SkyFall"));
        a.updater.check();
    }
    place_window(hwnd, scale);
    Some(boxed)
}

/// Size the window to its starting size and centre it on its monitor's work area (the work
/// area is in virtual-desktop coordinates, so monitors left of or above the primary work too).
fn place_window(hwnd: HWND, scale: f32) {
    // SAFETY: querying the monitor nearest to a live window; `info` is a valid out struct.
    unsafe {
        let monitor = MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST);
        let mut info = MONITORINFO {
            cbSize: std::mem::size_of::<MONITORINFO>() as u32,
            ..Default::default()
        };
        if !GetMonitorInfoW(monitor, &mut info).as_bool() {
            return;
        }
        let work = info.rcWork;
        let (ww, wh) = (work.right - work.left, work.bottom - work.top);
        let w = ((START_SIZE.0 * scale) as i32).min(ww);
        let h = ((START_SIZE.1 * scale) as i32).min(wh);
        let _ = SetWindowPos(
            hwnd,
            None,
            work.left + (ww - w) / 2,
            work.top + (wh - h) / 2,
            w,
            h,
            SWP_NOZORDER | SWP_NOACTIVATE,
        );
    }
}

fn apply_title_bar(hwnd: HWND, pal: Palette) {
    let dark = BOOL::from(pal.dark);
    let [_, r, g, b] = pal.ground.to_be_bytes();
    let caption = u32::from(r) | (u32::from(g) << 8) | (u32::from(b) << 16);
    // SAFETY: both attributes take a 4-byte value passed by pointer with its size; older
    // Windows versions reject the caption colour harmlessly.
    unsafe {
        let _ = DwmSetWindowAttribute(
            hwnd,
            DWMWA_USE_IMMERSIVE_DARK_MODE,
            std::ptr::addr_of!(dark).cast(),
            4,
        );
        let _ = DwmSetWindowAttribute(
            hwnd,
            DWMWA_CAPTION_COLOR,
            std::ptr::addr_of!(caption).cast(),
            4,
        );
    }
}

fn app_of(hwnd: HWND) -> Option<&'static RefCell<App>> {
    // SAFETY: GWLP_USERDATA holds either 0 or the pointer stored in `create_window`, which
    // stays valid until WM_DESTROY clears it (see there).
    let ptr = unsafe { GetWindowLongPtrW(hwnd, GWLP_USERDATA) } as *const RefCell<App>;
    // SAFETY: non-null pointers here always point at the live boxed app.
    unsafe { ptr.as_ref() }
}

fn lo(l: LPARAM) -> i16 {
    (l.0 & 0xFFFF) as i16
}

fn hi(l: LPARAM) -> i16 {
    ((l.0 >> 16) & 0xFFFF) as i16
}

fn key_down(vk: u16) -> bool {
    // SAFETY: reads the keyboard state of the calling thread.
    (unsafe { GetKeyState(i32::from(vk)) }) < 0
}

extern "system" fn wndproc(hwnd: HWND, msg: u32, wp: WPARAM, lp: LPARAM) -> LRESULT {
    let Some(cell) = app_of(hwnd) else {
        // SAFETY: default handling for messages before the app is attached or after teardown.
        return unsafe { DefWindowProcW(hwnd, msg, wp, lp) };
    };
    if msg == WM_DESTROY {
        if let Ok(mut app) = cell.try_borrow_mut() {
            app.tray = None;
            app.set_hotkey(false);
        }
        // SAFETY: detaches the app; `main` drops it after the loop ends.
        unsafe {
            SetWindowLongPtrW(hwnd, GWLP_USERDATA, 0);
            PostQuitMessage(0);
        }
        return LRESULT(0);
    }
    let (result, effects) = match cell.try_borrow_mut() {
        Ok(mut app) => app.handle(msg, wp, lp),
        // Re-entered while the app is busy (a modal loop or a synchronous Win32 call):
        // fall back to default handling.
        Err(_) => (None, Vec::new()),
    };
    for effect in effects {
        run_effect(cell, hwnd, effect);
    }
    // SAFETY: default handling for anything the app did not consume.
    result.unwrap_or_else(|| unsafe { DefWindowProcW(hwnd, msg, wp, lp) })
}

fn run_effect(cell: &RefCell<App>, hwnd: HWND, effect: Effect) {
    // SAFETY (all arms): `hwnd` is the live main window; no app borrow is held, so the window
    // procedure may be re-entered freely by these calls.
    unsafe {
        match effect {
            Effect::Show => {
                let _ = ShowWindow(hwnd, SW_SHOWNORMAL);
                let _ = SetForegroundWindow(hwnd);
            }
            Effect::Hide => {
                let _ = ShowWindow(hwnd, SW_HIDE);
            }
            Effect::Destroy => {
                let _ = DestroyWindow(hwnd);
            }
            Effect::OpenUrl => {
                ShellExecuteW(
                    hwnd,
                    w!("open"),
                    &HSTRING::from(KEY_URL),
                    None,
                    None,
                    SW_SHOWNORMAL,
                );
            }
            Effect::OpenFolder => {
                ShellExecuteW(
                    hwnd,
                    w!("open"),
                    &HSTRING::from(root().as_os_str()),
                    None,
                    None,
                    SW_SHOWNORMAL,
                );
            }
            Effect::TrayMenu(listening) => {
                if let Some(cmd) = Tray::menu(hwnd, listening) {
                    let effects = cell
                        .try_borrow_mut()
                        .map(|mut a| a.tray_command(cmd))
                        .unwrap_or_default();
                    for e in effects {
                        run_effect(cell, hwnd, e);
                    }
                }
            }
        }
    }
}

impl App {
    fn scale(&self) -> f32 {
        self.dpi / 96.0
    }

    fn invalidate(&self) {
        // SAFETY: `self.hwnd` is the live main window.
        let _ = unsafe { InvalidateRect(self.hwnd, None, false) };
    }

    fn visible(&self) -> bool {
        // SAFETY: `self.hwnd` is the live main window.
        unsafe { IsWindowVisible(self.hwnd) }.as_bool()
    }

    fn data(&self) -> Data {
        let shared = self.agent.shared();
        let sh = shared.lock().unwrap_or_else(PoisonError::into_inner);
        let running = !matches!(sh.state, AgentState::Stopped | AgentState::Crashed);
        Data {
            pal: self.pal,
            state: sh.state,
            last_error: sh.last_error.clone(),
            started_at: sh.started_at,
            stopped_by_esc: sh.stopped_by_esc,
            rows: sh.activity.newest().take(60).cloned().collect(),
            unseen_problems: sh.activity.unseen_problems(),
            checks: CheckKind::ALL.map(|k| self.checks.get(k)),
            update: self.updater.state(),
            key_tail: self.key_tail.clone(),
            settings: self.settings.clone(),
            prefs: self.prefs,
            startup: self.startup,
            restart_needed: running
                && self
                    .started_with
                    .as_ref()
                    .is_some_and(|s| *s != self.settings),
            notice: self.notice.clone(),
        }
    }

    fn ensure_timer(&mut self, data: &Data) {
        let want = self.visible() && self.view.animating(data);
        if want && !self.timer_on {
            // SAFETY: a window timer on the live main window.
            unsafe { SetTimer(self.hwnd, ANIM_TIMER, FRAME_MS, None) };
            self.timer_on = true;
        } else if !want && self.timer_on {
            // SAFETY: kills the timer set above.
            let _ = unsafe { KillTimer(self.hwnd, ANIM_TIMER) };
            self.timer_on = false;
        }
    }

    fn paint(&mut self) {
        let mut ps = PAINTSTRUCT::default();
        // SAFETY: BeginPaint/EndPaint pair on the live window validates the update region.
        let hdc = unsafe { BeginPaint(self.hwnd, &mut ps) };
        let data = self.data();
        let mut rc = RECT::default();
        // SAFETY: valid out value on the live window.
        let _ = unsafe { GetClientRect(self.hwnd, &mut rc) };
        let size = (
            (rc.right - rc.left) as f32 / self.scale(),
            (rc.bottom - rc.top) as f32 / self.scale(),
        );
        let ok = if let Some(canvas) = self.gfx.begin(hdc, self.pal.ground) {
            self.hits = self.view.paint(&self.gfx, &canvas, size, &data);
            true
        } else {
            false
        };
        if !ok && self.visible() {
            // The target could not bind this time; try again shortly.
            // SAFETY: a one-shot retry timer on the live window (killed when it fires).
            unsafe { SetTimer(self.hwnd, RETRY_TIMER, 60, None) };
        }
        // SAFETY: ends the paint started above.
        let _ = unsafe { EndPaint(self.hwnd, &ps) };
        self.ensure_timer(&data);
    }

    fn refresh_tray(&mut self) {
        let state = self.agent.state();
        let (icon, tip) = match state {
            AgentState::Listening => (&self.icons.running, "SkyFall: listening"),
            AgentState::Idle => (&self.icons.running, "SkyFall: ready (Ctrl+Space)"),
            AgentState::Starting => (&self.icons.running, "SkyFall: starting"),
            AgentState::Crashed => (&self.icons.problem, "SkyFall stopped"),
            AgentState::Stopped | AgentState::Stopping => {
                (&self.icons.stopped, "SkyFall: not running")
            }
        };
        let handle: HICON = icon.0;
        if let Some(tray) = &self.tray {
            tray.update(handle, tip);
        }
        let off = matches!(state, AgentState::Stopped | AgentState::Crashed);
        self.set_hotkey(off && self.key_tail.is_some());
    }

    /// Hold Ctrl+Space while SkyFall is off so the shortcut turns it on; let it go while
    /// SkyFall runs, because then the daemon's keyboard hook handles it.
    fn set_hotkey(&mut self, want: bool) {
        if want == self.hotkey {
            return;
        }
        if want {
            // SAFETY: registers a hotkey for the live main window on its own thread; it is
            // unregistered below or in WM_DESTROY. Fails harmlessly if another app holds it.
            self.hotkey = unsafe {
                RegisterHotKey(
                    self.hwnd,
                    START_HOTKEY,
                    MOD_CONTROL | MOD_NOREPEAT,
                    u32::from(VK_SPACE.0),
                )
            }
            .is_ok();
        } else {
            // SAFETY: releases the hotkey registered above for the same window and id.
            let _ = unsafe { UnregisterHotKey(self.hwnd, START_HOTKEY) };
            self.hotkey = false;
        }
    }

    fn start_agent(&mut self) {
        self.start_agent_with(self.prefs.listen_on_start);
    }

    fn start_agent_with(&mut self, listen_now: bool) {
        if self.key_tail.is_none() {
            self.go(Page::Setup);
            return;
        }
        // Let go of Ctrl+Space before the daemon starts so its hook gets the next press.
        self.set_hotkey(false);
        match self.agent.start(listen_now) {
            Ok(()) => {
                self.notice = None;
                self.started_with = Some(self.settings.clone());
            }
            Err(e) => self.notice = Some(e),
        }
        self.refresh_tray();
    }

    fn go(&mut self, page: Page) {
        if self.view.page == Page::Home && page != Page::Home {
            self.agent
                .shared()
                .lock()
                .unwrap_or_else(PoisonError::into_inner)
                .activity
                .mark_seen();
        }
        if page == Page::Setup {
            for kind in [CheckKind::Mic, CheckKind::Claude] {
                if self.checks.get(kind) == CheckState::NotRun {
                    self.checks.run(kind, None);
                }
            }
        }
        self.view.page = page;
    }

    fn save_settings(&mut self) {
        if let Err(e) = settings::save(&self.files, &self.settings) {
            self.notice = Some(format!("Could not save settings: {e}"));
        } else if self
            .notice
            .as_deref()
            .is_some_and(|n| n.starts_with("Could not save"))
        {
            self.notice = None;
        }
    }

    fn activate(&mut self, action: Action) -> Vec<Effect> {
        let mut effects = Vec::new();
        match action {
            Action::Nav(page) => self.go(page),
            Action::Start => self.start_agent(),
            Action::Stop => {
                self.agent.stop();
                self.refresh_tray();
            }
            Action::ToggleListen => self.agent.toggle_listening(),
            Action::RunCheck(kind) => self.checks.run(kind, None),
            Action::KeyField => self.view.focus = Some(Action::KeyField),
            Action::SaveKey => {
                if self.view.key_text.is_empty() {
                    self.checks.run(CheckKind::Gemini, None);
                } else {
                    self.checks
                        .run(CheckKind::Gemini, Some(self.view.key_text.clone()));
                }
            }
            Action::GetKey => effects.push(Effect::OpenUrl),
            Action::StartFromSetup => {
                self.start_agent();
                self.go(Page::Home);
            }
            Action::ToggleMic => {
                self.settings.typed_only = !self.settings.typed_only;
                self.view.flipped(action);
                self.save_settings();
            }
            Action::ToggleVoice => {
                self.settings.voice_replies = !self.settings.voice_replies;
                self.view.flipped(action);
                self.save_settings();
            }
            Action::Confirm(mode) => {
                if self.settings.confirm_mode != mode {
                    self.settings.confirm_mode = mode;
                    self.view.segment_moved();
                    self.save_settings();
                }
            }
            Action::CountdownLess | Action::CountdownMore => {
                if self.settings.confirm_mode == ConfirmMode::Countdown {
                    let n = self.settings.countdown_s;
                    self.settings.countdown_s = if action == Action::CountdownLess {
                        n.saturating_sub(1).max(2)
                    } else {
                        (n + 1).min(10)
                    };
                    self.save_settings();
                }
            }
            Action::ToggleWatch => {
                self.settings.watch_only = !self.settings.watch_only;
                self.view.flipped(action);
                self.save_settings();
            }
            Action::ToggleRecorders => {
                self.settings.visible_to_recorders = !self.settings.visible_to_recorders;
                self.view.flipped(action);
                self.save_settings();
            }
            Action::ToggleStartup => {
                let exe = std::env::current_exe().unwrap_or_else(|_| root().join("SkyFall.exe"));
                match startup::set_enabled(!self.startup, &exe) {
                    Ok(()) => {
                        self.startup = startup::is_enabled();
                        self.view.flipped(action);
                    }
                    Err(e) => self.notice = Some(e),
                }
            }
            Action::ToggleListenOnStart => {
                self.prefs.listen_on_start = !self.prefs.listen_on_start;
                self.view.flipped(action);
                if let Err(e) = settings::save_prefs(&settings::prefs_path(), self.prefs) {
                    self.notice = Some(format!("Could not save settings: {e}"));
                }
            }
            Action::Restart => {
                self.restart_pending = true;
                self.agent.stop();
            }
            Action::OpenFolder => effects.push(Effect::OpenFolder),
            Action::Update => {
                self.updater.install();
                self.invalidate();
            }
        }
        self.invalidate();
        effects
    }

    fn tray_command(&mut self, cmd: TrayCommand) -> Vec<Effect> {
        match cmd {
            TrayCommand::Open => vec![Effect::Show],
            TrayCommand::Listen => {
                self.agent.toggle_listening();
                Vec::new()
            }
            TrayCommand::Quit => vec![Effect::Destroy],
        }
    }

    fn enabled_hits(&self) -> Vec<Action> {
        self.hits
            .iter()
            .filter(|h| h.enabled)
            .map(|h| h.action)
            .collect()
    }

    fn move_focus(&mut self, back: bool) {
        let order = self.enabled_hits();
        if order.is_empty() {
            return;
        }
        let i = self
            .view
            .focus
            .and_then(|f| order.iter().position(|a| *a == f));
        let next = match (i, back) {
            (None, false) => 0,
            (None, true) => order.len() - 1,
            (Some(i), false) => (i + 1) % order.len(),
            (Some(i), true) => (i + order.len() - 1) % order.len(),
        };
        self.view.focus = Some(order[next]);
        self.view.focus_visible = true;
        self.invalidate();
    }

    fn paste_key(&mut self) {
        // SAFETY: the clipboard is opened for this window and always closed below. The text
        // handle is locked only while it is copied out, and the copy stops at the first NUL.
        unsafe {
            if OpenClipboard(self.hwnd).is_err() {
                return;
            }
            if let Ok(handle) = GetClipboardData(u32::from(CF_UNICODETEXT.0)) {
                let global = HGLOBAL(handle.0);
                let ptr = GlobalLock(global).cast::<u16>();
                if !ptr.is_null() {
                    let mut len = 0usize;
                    while len < 4096 && *ptr.add(len) != 0 {
                        len += 1;
                    }
                    let text = String::from_utf16_lossy(std::slice::from_raw_parts(ptr, len));
                    let _ = GlobalUnlock(global);
                    for ch in text
                        .chars()
                        .filter(|c| !c.is_whitespace() && !c.is_control())
                    {
                        if self.view.key_text.chars().count() < MAX_KEY_LEN {
                            self.view.key_text.push(ch);
                        }
                    }
                }
            }
            let _ = CloseClipboard();
        }
    }

    fn key(&mut self, vk: u16) -> (bool, Vec<Effect>) {
        let ctrl = key_down(VK_CONTROL.0);
        let in_field = self.view.focus == Some(Action::KeyField) && self.view.page == Page::Setup;
        if in_field {
            match vk {
                v if v == VK_BACK.0 => {
                    if ctrl {
                        self.view.key_text.clear();
                    } else {
                        self.view.key_text.pop();
                    }
                }
                v if v == VK_ESCAPE.0 => {
                    self.view.focus = None;
                }
                v if v == VK_RETURN.0 => return (true, self.activate(Action::SaveKey)),
                0x56 if ctrl => self.paste_key(),
                v if v == VK_TAB.0 => self.move_focus(key_down(VK_SHIFT.0)),
                _ => return (false, Vec::new()),
            }
            self.invalidate();
            return (true, Vec::new());
        }
        match vk {
            v if v == VK_TAB.0 => self.move_focus(key_down(VK_SHIFT.0)),
            v if v == VK_RETURN.0 || v == VK_SPACE.0 => {
                if let Some(action) = self.view.focus {
                    if self.hits.iter().any(|h| h.action == action && h.enabled) {
                        return (true, self.activate(action));
                    }
                }
            }
            v if v == VK_UP.0 || v == VK_DOWN.0 => {
                if let Some(Action::Nav(page)) = self.view.focus {
                    const ORDER: [Page; 4] = [Page::Home, Page::Setup, Page::Settings, Page::About];
                    let i = ORDER.iter().position(|p| *p == page).unwrap_or(0);
                    let j = if vk == VK_UP.0 {
                        i.saturating_sub(1)
                    } else {
                        (i + 1).min(3)
                    };
                    self.go(ORDER[j]);
                    self.view.focus = Some(Action::Nav(ORDER[j]));
                    self.view.focus_visible = true;
                } else {
                    self.scroll_by(if vk == VK_UP.0 { -48.0 } else { 48.0 });
                }
            }
            v if v == VK_PRIOR.0 || v == VK_NEXT.0 => {
                self.scroll_by(if vk == VK_PRIOR.0 { -400.0 } else { 400.0 });
            }
            v if v == VK_HOME.0 || v == VK_END.0 => {
                self.scroll_by(if vk == VK_HOME.0 { -1e6 } else { 1e6 });
            }
            _ => return (false, Vec::new()),
        }
        self.invalidate();
        (true, Vec::new())
    }

    fn scroll_by(&mut self, d: f32) {
        let i = self.view.page as usize;
        self.view.scroll[i] = (self.view.scroll[i] + d).clamp(0.0, self.view.max_scroll);
        self.invalidate();
    }

    fn point(&self, lp: LPARAM) -> (f32, f32) {
        (
            f32::from(lo(lp)) / self.scale(),
            f32::from(hi(lp)) / self.scale(),
        )
    }

    #[allow(clippy::too_many_lines)]
    fn handle(&mut self, msg: u32, wp: WPARAM, lp: LPARAM) -> (Option<LRESULT>, Vec<Effect>) {
        let done = |effects: Vec<Effect>| (Some(LRESULT(0)), effects);
        match msg {
            WM_PAINT => {
                self.paint();
                done(Vec::new())
            }
            WM_SIZE => {
                self.invalidate();
                done(Vec::new())
            }
            WM_DPICHANGED => {
                self.dpi = f32::from((wp.0 & 0xFFFF) as u16);
                self.gfx.set_dpi(self.dpi);
                // SAFETY: for WM_DPICHANGED, lparam points at the suggested window RECT.
                let r = unsafe { *(lp.0 as *const RECT) };
                let hwnd = self.hwnd;
                // SAFETY: resizing the live window to the rectangle Windows suggested. WM_SIZE
                // sent from inside is ignored (the app is borrowed); the next paint binds to the
                // new client size anyway.
                unsafe {
                    let _ = SetWindowPos(
                        hwnd,
                        None,
                        r.left,
                        r.top,
                        r.right - r.left,
                        r.bottom - r.top,
                        SWP_NOZORDER | SWP_NOACTIVATE,
                    );
                }
                self.invalidate();
                done(Vec::new())
            }
            WM_GETMINMAXINFO => {
                // SAFETY: for WM_GETMINMAXINFO, lparam points at a writable MINMAXINFO.
                let info = unsafe { &mut *(lp.0 as *mut MINMAXINFO) };
                info.ptMinTrackSize.x = (MIN_SIZE.0 * self.scale()) as i32;
                info.ptMinTrackSize.y = (MIN_SIZE.1 * self.scale()) as i32;
                done(Vec::new())
            }
            WM_MOUSEMOVE => {
                self.mouse = self.point(lp);
                if !self.tracking_leave {
                    let mut tme = TRACKMOUSEEVENT {
                        cbSize: std::mem::size_of::<TRACKMOUSEEVENT>() as u32,
                        dwFlags: TME_LEAVE,
                        hwndTrack: self.hwnd,
                        dwHoverTime: 0,
                    };
                    // SAFETY: `tme` is a valid struct naming the live window.
                    self.tracking_leave = unsafe { TrackMouseEvent(&mut tme) }.is_ok();
                }
                let hover = View::hit_at(&self.hits, self.mouse)
                    .filter(|h| h.enabled)
                    .map(|h| h.action);
                if hover != self.view.hover {
                    self.view.hover = hover;
                    self.invalidate();
                }
                done(Vec::new())
            }
            WM_MOUSELEAVE => {
                self.tracking_leave = false;
                self.mouse = (-1.0, -1.0);
                if self.view.hover.take().is_some() {
                    self.invalidate();
                }
                done(Vec::new())
            }
            WM_LBUTTONDOWN => {
                let p = self.point(lp);
                let hit = View::hit_at(&self.hits, p).filter(|h| h.enabled);
                self.view.pressed = hit.map(|h| h.action);
                self.view.focus = hit.map(|h| h.action);
                self.view.focus_visible = false;
                // SAFETY: capturing the mouse for the live window until button-up.
                unsafe { SetCapture(self.hwnd) };
                self.invalidate();
                done(Vec::new())
            }
            WM_LBUTTONUP => {
                // SAFETY: releases the capture taken on button-down.
                let _ = unsafe { ReleaseCapture() };
                let p = self.point(lp);
                let pressed = self.view.pressed.take();
                let hit = View::hit_at(&self.hits, p)
                    .filter(|h| h.enabled)
                    .map(|h| h.action);
                let effects = match (pressed, hit) {
                    (Some(a), Some(b)) if a == b => self.activate(a),
                    _ => Vec::new(),
                };
                self.invalidate();
                done(effects)
            }
            WM_MOUSEWHEEL => {
                let delta = f32::from(i16::from_ne_bytes(
                    (((wp.0 >> 16) & 0xFFFF) as u16).to_ne_bytes(),
                ));
                self.scroll_by(-delta / 120.0 * 56.0);
                done(Vec::new())
            }
            WM_SETCURSOR => {
                if lo(lp) != HTCLIENT as i16 {
                    return (None, Vec::new());
                }
                let hit = View::hit_at(&self.hits, self.mouse);
                let cursor = match hit {
                    Some(h) if h.action == Action::KeyField => IDC_IBEAM,
                    Some(h) if h.link => IDC_HAND,
                    _ => IDC_ARROW,
                };
                // SAFETY: loading and setting a stock system cursor.
                unsafe { SetCursor(LoadCursorW(None, cursor).unwrap_or_default()) };
                (Some(LRESULT(1)), Vec::new())
            }
            WM_KEYDOWN => {
                let (handled, effects) = self.key(wp.0 as u16);
                if handled {
                    done(effects)
                } else {
                    (None, effects)
                }
            }
            WM_CHAR => {
                let in_field =
                    self.view.focus == Some(Action::KeyField) && self.view.page == Page::Setup;
                if in_field && !key_down(VK_CONTROL.0) {
                    if let Some(ch) = char::from_u32(wp.0 as u32) {
                        if !ch.is_control()
                            && !ch.is_whitespace()
                            && self.view.key_text.chars().count() < MAX_KEY_LEN
                        {
                            self.view.key_text.push(ch);
                            self.invalidate();
                        }
                    }
                }
                done(Vec::new())
            }
            WM_TIMER => {
                if wp.0 == RETRY_TIMER {
                    // SAFETY: the retry timer is one-shot.
                    let _ = unsafe { KillTimer(self.hwnd, RETRY_TIMER) };
                }
                self.invalidate();
                done(Vec::new())
            }
            WM_SETTINGCHANGE => {
                let pal = Palette::current();
                if pal != self.pal {
                    self.pal = pal;
                    apply_title_bar(self.hwnd, pal);
                    self.invalidate();
                }
                (None, Vec::new())
            }
            WM_CLOSE => {
                let running = !matches!(
                    self.agent.state(),
                    AgentState::Stopped | AgentState::Crashed
                );
                if running && self.tray.is_some() {
                    done(vec![Effect::Hide])
                } else {
                    done(vec![Effect::Destroy])
                }
            }
            m if m == WM_APP_AGENT => {
                self.agent.poll_exit();
                if self.restart_pending && self.agent.state() == AgentState::Stopped {
                    self.restart_pending = false;
                    self.start_agent();
                }
                self.refresh_tray();
                self.invalidate();
                done(Vec::new())
            }
            m if m == WM_APP_UPDATE => {
                self.invalidate();
                if self.updater.state() == UpdateState::Restarting {
                    // The update script waits for this app to close, swaps the files and
                    // starts the new version.
                    done(vec![Effect::Destroy])
                } else {
                    done(Vec::new())
                }
            }
            m if m == WM_APP_CHECK => {
                self.key_tail = settings::saved_key_tail(&settings::env_file());
                self.refresh_tray();
                if matches!(
                    self.checks.get(CheckKind::Gemini),
                    CheckState::Done { ok: true, .. }
                ) {
                    self.view.key_text.clear();
                }
                self.invalidate();
                done(Vec::new())
            }
            m if m == WM_APP_SHOW => done(vec![Effect::Show]),
            WM_HOTKEY if wp.0 == START_HOTKEY as usize => {
                // Ctrl+Space while SkyFall is off: turn it on, listening.
                self.start_agent_with(true);
                self.invalidate();
                done(Vec::new())
            }
            m if m == WM_APP_TRAY => {
                const NIN_SELECT: u32 = 0x0400;
                const NIN_KEYSELECT: u32 = 0x0401;
                const WM_CONTEXTMENU: u32 = 0x007B;
                let event = (lp.0 & 0xFFFF) as u32;
                let listening = match self.agent.state() {
                    AgentState::Listening => Some(true),
                    AgentState::Idle => Some(false),
                    _ => None,
                };
                match event {
                    NIN_SELECT | NIN_KEYSELECT => done(vec![Effect::Show]),
                    WM_CONTEXTMENU => done(vec![Effect::TrayMenu(listening)]),
                    _ => done(Vec::new()),
                }
            }
            m if m == self.taskbar_created && m != 0 => {
                self.tray = None;
                self.tray = Some(Tray::add(self.hwnd, self.icons.stopped.0, "SkyFall"));
                self.refresh_tray();
                done(Vec::new())
            }
            _ => (None, Vec::new()),
        }
    }
}
