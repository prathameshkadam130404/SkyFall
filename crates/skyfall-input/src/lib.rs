//! Per-Monitor V2 DPI-aware Win32 `SendInput` actuation and sub-millisecond
//! physical hardware takeover hooks (`WH_MOUSE_LL` / `WH_KEYBOARD_LL`).

use std::sync::atomic::{AtomicBool, AtomicI32, AtomicPtr, AtomicU64, AtomicUsize, Ordering};
use std::sync::mpsc::{self, Receiver, SyncSender};
use std::sync::{Arc, Mutex};
use std::thread::{self, JoinHandle};
use std::time::{Duration, Instant};

use skyfall_proto::{norm_to_sendinput_abs, InputAction, MouseButton, SafetyInterrupt};
use thiserror::Error;
use tracing::debug;
use windows::Win32::Foundation::{E_ACCESSDENIED, HWND, LPARAM, LRESULT, POINT, WPARAM};
use windows::Win32::System::Threading::GetCurrentThreadId;
use windows::Win32::UI::HiDpi::{
    SetProcessDpiAwarenessContext, DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2,
};
use windows::Win32::UI::Input::KeyboardAndMouse::{
    GetAsyncKeyState, SendInput, INPUT, INPUT_0, INPUT_KEYBOARD, INPUT_MOUSE, KEYBDINPUT,
    KEYBD_EVENT_FLAGS, KEYEVENTF_KEYUP, KEYEVENTF_UNICODE, MOUSEEVENTF_ABSOLUTE,
    MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP, MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP,
    MOUSEEVENTF_MOVE, MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP, MOUSEEVENTF_VIRTUALDESK,
    MOUSEINPUT, VIRTUAL_KEY, VK_BACK, VK_CONTROL, VK_DELETE, VK_DOWN, VK_END, VK_ESCAPE, VK_F1,
    VK_F10, VK_F11, VK_F12, VK_F2, VK_F3, VK_F4, VK_F5, VK_F6, VK_F7, VK_F8, VK_F9, VK_HOME,
    VK_LBUTTON, VK_LCONTROL, VK_LEFT, VK_LWIN, VK_MBUTTON, VK_MENU, VK_NEXT, VK_OEM_MINUS,
    VK_OEM_PLUS, VK_PRIOR, VK_RBUTTON, VK_RCONTROL, VK_RETURN, VK_RIGHT, VK_SHIFT, VK_SPACE,
    VK_TAB, VK_UP,
};
use windows::Win32::UI::WindowsAndMessaging::{
    CallNextHookEx, DispatchMessageW, GetCursorPos, GetMessageW, GetSystemMetrics, PeekMessageW,
    PostThreadMessageW, SetWindowsHookExW, TranslateMessage, UnhookWindowsHookEx, HHOOK,
    KBDLLHOOKSTRUCT, LLKHF_INJECTED, LLMHF_INJECTED, MSG, MSLLHOOKSTRUCT, PM_NOREMOVE,
    SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN, SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN, WH_KEYBOARD_LL,
    WH_MOUSE_LL, WM_KEYDOWN, WM_KEYUP, WM_MOUSEMOVE, WM_QUIT, WM_SYSKEYDOWN, WM_SYSKEYUP,
};

/// Errors raised during DPI initialization, hook setup, or input actuation.
#[derive(Debug, Error)]
pub enum InputError {
    #[error("accessibility activation failed: {0}. Check the result before retrying")]
    Automation(#[from] skyfall_uia::UiaError),
    #[error("win32 input call failed: {0}")]
    Win32(#[from] windows::core::Error),
    #[error("actuation blocked: {0}")]
    Blocked(&'static str),
    #[error("unknown key name: {0}")]
    UnknownKey(String),
    #[error("sendinput dispatched {sent} of {expected} events")]
    PartialDispatch { sent: u32, expected: usize },
}

/// Enable `DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2` once per process.
///
/// # Errors
/// Returns [`InputError::Win32`] for errors other than `E_ACCESSDENIED` (already set).
pub fn enable_per_monitor_v2_dpi() -> Result<(), InputError> {
    // SAFETY: `SetProcessDpiAwarenessContext` accepts a valid process-wide DPI context constant.
    unsafe {
        if let Err(err) = SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)
        {
            if err.code() != E_ACCESSDENIED {
                return Err(InputError::Win32(err));
            }
        }
    }
    Ok(())
}

/// Shared lock-free safety state updated by the dedicated low-level hook thread.
#[derive(Debug)]
pub struct SafetyState {
    pub actuation_active: AtomicBool,
    pub paused_by_human: AtomicBool,
    pub emergency_killed: AtomicBool,
    deadzone_px: AtomicI32,
    double_escape_window_ms: AtomicU64,
    has_last_phys_pos: AtomicBool,
    last_phys_x: AtomicI32,
    last_phys_y: AtomicI32,
    last_escape_ms: AtomicU64,
    watch_count: AtomicUsize,
    stop_generation: AtomicU64,
    physical_keys: AtomicUsize,
    held_buttons: AtomicUsize,
}

impl SafetyState {
    /// Construct shared safety flags with configured thresholds.
    #[must_use]
    pub fn new(deadzone_px: i32, double_escape_window_ms: u64) -> Self {
        Self {
            actuation_active: AtomicBool::new(false),
            paused_by_human: AtomicBool::new(false),
            emergency_killed: AtomicBool::new(false),
            deadzone_px: AtomicI32::new(deadzone_px.max(1)),
            double_escape_window_ms: AtomicU64::new(double_escape_window_ms.max(200)),
            has_last_phys_pos: AtomicBool::new(false),
            last_phys_x: AtomicI32::new(0),
            last_phys_y: AtomicI32::new(0),
            last_escape_ms: AtomicU64::new(0),
            watch_count: AtomicUsize::new(0),
            stop_generation: AtomicU64::new(0),
            physical_keys: AtomicUsize::new(0),
            held_buttons: AtomicUsize::new(0),
        }
    }

    fn release_button(&self, button: MouseButton) -> Result<(), InputError> {
        let (down, up) = mouse_button_flags(button);
        let mask = down.0 as usize;
        if self.held_buttons.fetch_and(!mask, Ordering::SeqCst) & mask != 0 {
            if let Err(error) = send_inputs(&[make_mouse_flag(up)]) {
                self.held_buttons.fetch_or(mask, Ordering::SeqCst);
                return Err(error);
            }
        }
        Ok(())
    }

    /// Release only buttons pressed by this actuator. Call on a relay or worker
    /// thread after a stop, never on the low-level hook thread.
    pub fn release_held_buttons(&self) {
        for button in [MouseButton::Left, MouseButton::Right, MouseButton::Middle] {
            if let Err(error) = self.release_button(button) {
                tracing::warn!(?error, "could not release held button");
            }
        }
    }

    /// Cancel in-flight and queued input without disarming the next request.
    pub fn stop(&self) {
        self.stop_generation.fetch_add(1, Ordering::SeqCst);
    }

    /// Snapshot this when dispatching a request, before waiting on the actuator.
    #[must_use]
    pub fn generation(&self) -> u64 {
        self.stop_generation.load(Ordering::SeqCst)
    }

    /// Start an independent countdown watch. Dropping the guard ends this watch.
    #[must_use]
    pub fn watch_takeover(&self) -> TakeoverWatch<'_> {
        if self.watch_count.fetch_add(1, Ordering::SeqCst) == 0 {
            self.seed_cursor();
        }
        TakeoverWatch(self)
    }

    fn seed_cursor(&self) {
        let mut point = POINT::default();
        // SAFETY: This synchronous, thread-independent read writes only into the local POINT.
        if unsafe { GetCursorPos(&raw mut point) }.is_ok() {
            self.last_phys_x.store(point.x, Ordering::Relaxed);
            self.last_phys_y.store(point.y, Ordering::Relaxed);
            self.has_last_phys_pos.store(true, Ordering::Release);
        } else {
            self.has_last_phys_pos.store(false, Ordering::Release);
        }
    }

    fn physical_motion(&self, x: i32, y: i32) -> Option<SafetyInterrupt> {
        if !(self.actuation_active.load(Ordering::Acquire)
            || self.watch_count.load(Ordering::Acquire) > 0)
            || self.paused_by_human.load(Ordering::Acquire)
        {
            self.has_last_phys_pos.store(false, Ordering::Release);
            return None;
        }
        if !self.has_last_phys_pos.swap(true, Ordering::AcqRel) {
            self.last_phys_x.store(x, Ordering::Relaxed);
            self.last_phys_y.store(y, Ordering::Relaxed);
            return None;
        }
        // Compare to the anchor, so slow physical motion also crosses the threshold.
        let dx = x.abs_diff(self.last_phys_x.load(Ordering::Relaxed));
        let dy = y.abs_diff(self.last_phys_y.load(Ordering::Relaxed));
        let delta_px = dx.max(dy);
        if delta_px < self.deadzone_px.load(Ordering::Relaxed) as u32 {
            return None;
        }
        self.paused_by_human.store(true, Ordering::SeqCst);
        self.stop();
        Some(SafetyInterrupt::HumanMouseTakeover { delta_px })
    }

    fn physical_key(&self, code: u32, down: bool, now_ms: u64) -> Option<SafetyInterrupt> {
        const LEFT: usize = 1;
        const RIGHT: usize = 2;
        const SPACE: usize = 4;
        const ESC: usize = 8;
        let bit = match VIRTUAL_KEY(u16::try_from(code).ok()?) {
            VK_LCONTROL | VK_CONTROL => LEFT,
            VK_RCONTROL => RIGHT,
            VK_SPACE => SPACE,
            VK_ESCAPE => ESC,
            _ => return None,
        };
        if !down {
            self.physical_keys.fetch_and(!bit, Ordering::Relaxed);
            return None;
        }
        let previous = self.physical_keys.fetch_or(bit, Ordering::Relaxed);
        if previous & bit != 0 {
            return None;
        }
        if bit == SPACE && previous & (LEFT | RIGHT) != 0 {
            // Invalidate already dispatched work immediately. Any approved request
            // reaches the actuator later and receives the new generation.
            self.stop();
            return Some(SafetyInterrupt::HotkeyToggle);
        }
        if bit == ESC {
            let timestamp = now_ms.saturating_add(1);
            let prev = self.last_escape_ms.swap(timestamp, Ordering::SeqCst);
            if prev > 0
                && timestamp.saturating_sub(prev)
                    <= self.double_escape_window_ms.load(Ordering::Relaxed)
            {
                self.emergency_killed.store(true, Ordering::SeqCst);
                return Some(SafetyInterrupt::DoubleEscapeKill);
            }
        }
        None
    }

    /// Clear a human pause state after explicit user resume.
    pub fn clear_human_pause(&self) {
        self.paused_by_human.store(false, Ordering::SeqCst);
        self.has_last_phys_pos.store(false, Ordering::SeqCst);
    }

    /// Check whether actuation is currently permitted.
    #[must_use]
    pub fn is_actuation_allowed(&self) -> bool {
        !self.paused_by_human.load(Ordering::SeqCst)
            && !self.emergency_killed.load(Ordering::SeqCst)
    }
}

impl Drop for SafetyState {
    fn drop(&mut self) {
        self.release_held_buttons();
    }
}

/// One connection's takeover watch. Other connections retain their own watches.
pub struct TakeoverWatch<'a>(&'a SafetyState);

impl Drop for TakeoverWatch<'_> {
    fn drop(&mut self) {
        self.0.watch_count.fetch_sub(1, Ordering::SeqCst);
    }
}

struct HookContext {
    safety: Arc<SafetyState>,
    tx: SyncSender<SafetyInterrupt>,
    epoch: Instant,
}

static HOOK_CTX_PTR: AtomicPtr<HookContext> = AtomicPtr::new(std::ptr::null_mut());

/// The Space of a physical Ctrl+Space went to SkyFall: its key-up is kept from the app too.
static SWALLOW_SPACE_UP: AtomicBool = AtomicBool::new(false);

unsafe extern "system" fn low_level_mouse_proc(
    n_code: i32,
    w_param: WPARAM,
    l_param: LPARAM,
) -> LRESULT {
    if n_code >= 0 {
        // SAFETY: When `n_code >= 0`, `l_param` points to a valid `MSLLHOOKSTRUCT` provided by Windows.
        let ms = unsafe { &*(l_param.0 as *const MSLLHOOKSTRUCT) };
        // Ignore SkyFall's own `SendInput` synthetic events (`LLMHF_INJECTED`).
        if (ms.flags & LLMHF_INJECTED) == 0 {
            let ptr = HOOK_CTX_PTR.load(Ordering::Acquire);
            if !ptr.is_null() {
                // SAFETY: `HOOK_CTX_PTR` points to a live `Arc<HookContext>` until after `handle.join()`
                // in `SafetyHookMonitor::drop`.
                let ctx = unsafe { &*ptr };
                if w_param.0 as u32 == WM_MOUSEMOVE {
                    if let Some(event) = ctx.safety.physical_motion(ms.pt.x, ms.pt.y) {
                        let _ = ctx.tx.try_send(event);
                    }
                }
            }
        }
    }
    // SAFETY: Forwarding to `CallNextHookEx` completes the Windows hook chain.
    unsafe { CallNextHookEx(HHOOK::default(), n_code, w_param, l_param) }
}

unsafe extern "system" fn low_level_keyboard_proc(
    n_code: i32,
    w_param: WPARAM,
    l_param: LPARAM,
) -> LRESULT {
    if n_code >= 0 {
        let msg_id = w_param.0 as u32;
        if matches!(msg_id, WM_KEYDOWN | WM_SYSKEYDOWN | WM_KEYUP | WM_SYSKEYUP) {
            // SAFETY: When `n_code >= 0`, `l_param` points to a valid `KBDLLHOOKSTRUCT`.
            let kb = unsafe { &*(l_param.0 as *const KBDLLHOOKSTRUCT) };
            // Ignore synthetic keystrokes injected via `SendInput`.
            if (kb.flags.0 & LLKHF_INJECTED.0) == 0 {
                let down = matches!(msg_id, WM_KEYDOWN | WM_SYSKEYDOWN);
                if !down
                    && kb.vkCode == u32::from(VK_SPACE.0)
                    && SWALLOW_SPACE_UP.swap(false, Ordering::AcqRel)
                {
                    // The matching key-down never reached the app; neither does this key-up.
                    return LRESULT(1);
                }
                let ptr = HOOK_CTX_PTR.load(Ordering::Acquire);
                if !ptr.is_null() {
                    // SAFETY: `HOOK_CTX_PTR` points to a live `Arc<HookContext>` until after `handle.join()`.
                    let ctx = unsafe { &*ptr };
                    let now_ms = u64::try_from(ctx.epoch.elapsed().as_millis()).unwrap_or(u64::MAX);
                    if let Some(event) = ctx.safety.physical_key(kb.vkCode, down, now_ms) {
                        let hotkey = matches!(event, SafetyInterrupt::HotkeyToggle);
                        let _ = ctx.tx.try_send(event);
                        if hotkey {
                            // Ctrl+Space belongs to SkyFall: the app in front must not also act on it
                            // (Blender maximizes its view, IDEs open completion, IMEs switch).
                            SWALLOW_SPACE_UP.store(true, Ordering::Release);
                            return LRESULT(1);
                        }
                    }
                }
            }
        }
    }
    // SAFETY: Forwarding to `CallNextHookEx` completes the Windows hook chain.
    unsafe { CallNextHookEx(HHOOK::default(), n_code, w_param, l_param) }
}

struct HookGuard(HHOOK);

impl Drop for HookGuard {
    fn drop(&mut self) {
        if !self.0.is_invalid() {
            // SAFETY: `self.0` was registered on the current hook thread and is unhooked on the same thread.
            unsafe {
                let _ = UnhookWindowsHookEx(self.0);
            }
        }
    }
}

struct HookRegistration;

impl Drop for HookRegistration {
    fn drop(&mut self) {
        let old = HOOK_CTX_PTR.swap(std::ptr::null_mut(), Ordering::AcqRel);
        if !old.is_null() {
            // SAFETY: This sole registration drops after the hook thread has been joined
            // (or failed to start), so no callbacks can access the published Arc.
            unsafe {
                drop(Arc::from_raw(old.cast_const()));
            }
        }
    }
}

/// Dedicated background thread hosting `WH_MOUSE_LL` and `WH_KEYBOARD_LL` hooks.
pub struct SafetyHookMonitor {
    _registration: HookRegistration,
    thread_id: u32,
    handle: Option<JoinHandle<()>>,
    safety: Arc<SafetyState>,
}

impl SafetyHookMonitor {
    /// Start the low-level hardware hook pump and return `(monitor, event_receiver)`.
    ///
    /// # Errors
    /// Returns [`InputError::Win32`] if installing either Win32 hook fails.
    pub fn start(
        safety: Arc<SafetyState>,
    ) -> Result<(Self, Receiver<SafetyInterrupt>), InputError> {
        let (tx, rx) = mpsc::sync_channel(64);
        let ctx = Arc::new(HookContext {
            safety: Arc::clone(&safety),
            tx,
            epoch: Instant::now(),
        });
        let raw_ctx = Arc::into_raw(ctx).cast_mut();
        if HOOK_CTX_PTR
            .compare_exchange(
                std::ptr::null_mut(),
                raw_ctx,
                Ordering::AcqRel,
                Ordering::Acquire,
            )
            .is_err()
        {
            // SAFETY: This raw Arc was never published. The current thread still exclusively owns it.
            unsafe {
                drop(Arc::from_raw(raw_ctx.cast_const()));
            }
            return Err(InputError::Blocked("safety hook monitor already installed"));
        }

        let registration = HookRegistration;
        let (ready_tx, ready_rx) = mpsc::sync_channel::<Result<u32, windows::core::Error>>(1);
        let Ok(handle) = thread::Builder::new()
            .name("skyfall-safety-hooks".into())
            .spawn(move || {
                // SAFETY: Hooks are installed and pumped on this dedicated OS thread,
                // wrapped in `HookGuard` so both hooks unhook before thread exit.
                unsafe {
                    let tid = GetCurrentThreadId();
                    let mut msg = MSG::default();
                    // Force creation of the Win32 thread message queue before signaling readiness
                    // so `PostThreadMessageW(..., WM_QUIT)` can never fail with `ERROR_INVALID_THREAD_ID`.
                    let _ = PeekMessageW(&mut msg, HWND::default(), 0, 0, PM_NOREMOVE);

                    let mouse_hook =
                        match SetWindowsHookExW(WH_MOUSE_LL, Some(low_level_mouse_proc), None, 0) {
                            Ok(h) => HookGuard(h),
                            Err(err) => {
                                let _ = ready_tx.send(Err(err));
                                return;
                            }
                        };
                    let kbd_hook = match SetWindowsHookExW(
                        WH_KEYBOARD_LL,
                        Some(low_level_keyboard_proc),
                        None,
                        0,
                    ) {
                        Ok(h) => HookGuard(h),
                        Err(err) => {
                            drop(mouse_hook);
                            let _ = ready_tx.send(Err(err));
                            return;
                        }
                    };
                    let _ = ready_tx.send(Ok(tid));

                    while GetMessageW(&mut msg, HWND::default(), 0, 0).as_bool() {
                        let _ = TranslateMessage(&msg);
                        DispatchMessageW(&msg);
                    }
                    drop(kbd_hook);
                    drop(mouse_hook);
                }
            })
        else {
            return Err(InputError::Blocked("failed to spawn safety hook thread"));
        };

        let thread_id = match ready_rx.recv() {
            Ok(Ok(tid)) => tid,
            Ok(Err(err)) => {
                let _ = handle.join();
                return Err(InputError::Win32(err));
            }
            Err(_) => {
                let _ = handle.join();
                return Err(InputError::Blocked(
                    "safety hook thread terminated prematurely",
                ));
            }
        };
        debug!(thread_id, "Low-level hardware safety hooks active");

        Ok((
            Self {
                thread_id,
                _registration: registration,
                handle: Some(handle),
                safety,
            },
            rx,
        ))
    }

    /// Access the shared [`SafetyState`] atomic flags.
    #[must_use]
    pub fn safety_state(&self) -> &Arc<SafetyState> {
        &self.safety
    }
}

impl Drop for SafetyHookMonitor {
    fn drop(&mut self) {
        if self.thread_id != 0 {
            // SAFETY: Posting `WM_QUIT` cleanly exits `GetMessageW` on the hook thread
            // whose message queue was materialized via `PeekMessageW` prior to readiness.
            unsafe {
                let _ = PostThreadMessageW(self.thread_id, WM_QUIT, WPARAM(0), LPARAM(0));
            }
        }
        if let Some(handle) = self.handle.take() {
            let _ = handle.join();
        }
    }
}

struct ActiveActuationGuard<'a>(&'a SafetyState);

impl Drop for ActiveActuationGuard<'_> {
    fn drop(&mut self) {
        self.0.actuation_active.store(false, Ordering::SeqCst);
    }
}

/// DPI-aware desktop input actuator backed by Win32 `SendInput`.
pub struct InputActuator {
    safety: Arc<SafetyState>,
    run_lock: Mutex<()>,
    generation: AtomicU64,
}

impl InputActuator {
    /// Construct an actuator guarded by the shared [`SafetyState`].
    #[must_use]
    pub fn new(safety: Arc<SafetyState>) -> Self {
        Self {
            safety,
            run_lock: Mutex::new(()),
            generation: AtomicU64::new(0),
        }
    }

    /// Set the process-wide pointer glide speed multiplier (see [`set_speed_multiplier`]).
    pub fn set_speed_multiplier(&self, multiplier: f64) {
        set_speed_multiplier(multiplier);
    }

    fn targeted_scroll(
        &self,
        target_hwnd: u64,
        process_id: u32,
        delta_x: i32,
        delta_y: i32,
        point: (i32, i32),
    ) -> Result<(), InputError> {
        use windows::Win32::UI::WindowsAndMessaging::{
            GetAncestor, GetForegroundWindow, GetWindowThreadProcessId, PostMessageW,
            WindowFromPoint, GA_ROOT, WM_MOUSEHWHEEL, WM_MOUSEWHEEL,
        };
        let (x, y) = point;
        let pos = wheel_position((x, y))?;
        for (msg, delta) in [(WM_MOUSEWHEEL, delta_y), (WM_MOUSEHWHEEL, delta_x)] {
            if delta == 0 {
                continue;
            }
            let amount = i16::try_from(delta)
                .map_err(|_| InputError::Blocked("wheel delta outside Win32 range"))?;
            let mut pid = 0;
            // SAFETY: HWNDs are borrowed from Windows on this DPI-aware worker.
            // The PID pointer is stack-local for the synchronous query only.
            // PostMessage receives scalar values and retains no pointers.
            unsafe {
                let hit = WindowFromPoint(POINT { x, y });
                let root = GetAncestor(hit, GA_ROOT);
                if hit.is_invalid()
                    || root.is_invalid()
                    || root.0 as usize as u64 != target_hwnd
                    || GetForegroundWindow() != root
                    || GetWindowThreadProcessId(root, Some(&mut pid)) == 0
                    || pid != process_id
                    || WindowFromPoint(POINT { x, y }) != hit
                {
                    return Err(InputError::Blocked("wheel destination changed"));
                }
                self.ensure_permitted()?;
                PostMessageW(hit, msg, WPARAM(usize::from(amount as u16) << 16), pos)?;
            }
        }
        Ok(())
    }
    fn ensure_permitted(&self) -> Result<(), InputError> {
        if self.generation.load(Ordering::SeqCst) != self.safety.generation() {
            return Err(InputError::Blocked("stopped by user"));
        }
        if self.safety.emergency_killed.load(Ordering::SeqCst) {
            return Err(InputError::Blocked("emergency double-Escape kill active"));
        }
        if self.safety.paused_by_human.load(Ordering::SeqCst) {
            return Err(InputError::Blocked("human physical mouse takeover active"));
        }
        Ok(())
    }

    /// Act on a UI Automation control without pointer input (see [`InputAction::ActivateControl`]
    /// and [`InputAction::WindowControl`]).
    fn execute_control_action(&self, action: &InputAction) -> Result<(), InputError> {
        let inspector = skyfall_uia::UiaInspector::new()?;
        match action {
            InputAction::ActivateControl {
                node,
                process_id,
                x_norm,
                y_norm,
            } => {
                let point = physical_desktop().norm_to_px(*x_norm, *y_norm);
                inspector.activate_control(node, *process_id, point, || {
                    self.ensure_permitted().is_ok()
                })?;
            }
            InputAction::WindowControl {
                node,
                process_id,
                operation,
                text,
            } => {
                inspector.act_on_window_control(node, *process_id, *operation, text, || {
                    self.ensure_permitted().is_ok()
                })?;
            }
            _ => return Err(InputError::Blocked("not a control action")),
        }
        Ok(())
    }

    /// Execute a validated [`InputAction`] on the live desktop.
    ///
    /// # Errors
    /// Returns [`InputError::Blocked`] if human takeover or kill switch tripped,
    /// or [`InputError::UnknownKey`] / [`InputError::PartialDispatch`] on input error.
    pub fn execute(&self, action: &InputAction) -> Result<(), InputError> {
        self.execute_checked(action, self.safety.generation(), || Ok(()))
    }

    /// Serialize input and run a final target check under the lock.
    ///
    /// # Errors
    /// Returns the target check, cancellation or input error without retrying.
    pub fn execute_checked<T>(
        &self,
        action: &InputAction,
        generation: u64,
        check: impl FnOnce() -> Result<T, InputError>,
    ) -> Result<(), InputError> {
        let _lock = self
            .run_lock
            .lock()
            .map_err(|_| InputError::Blocked("actuator lock poisoned"))?;
        self.generation.store(generation, Ordering::SeqCst);
        let ready = self.ensure_permitted().and_then(|()| check());
        if let (
            Err(_),
            InputAction::MouseButtonState {
                button,
                pressed: false,
                ..
            },
        ) = (&ready, action)
        {
            // No focus changes, cursor motion or new presses during recovery.
            return self.safety.release_button(*button);
        }
        let _session = ready?;
        self.safety.seed_cursor();
        self.safety.actuation_active.store(true, Ordering::SeqCst);
        let _guard = ActiveActuationGuard(&self.safety);
        self.ensure_permitted()?;

        match action {
            InputAction::ActivateControl { .. } | InputAction::WindowControl { .. } => {
                self.execute_control_action(action)
            }
            InputAction::MoveNormalized { x_norm, y_norm } => {
                self.glide_cursor_to(*x_norm, *y_norm, 0)
            }
            InputAction::Click {
                button,
                count,
                x_norm,
                y_norm,
                modifiers,
                borrow,
            } => {
                if *borrow {
                    self.execute_borrowed_click(*button, *count, *x_norm, *y_norm, modifiers)
                } else {
                    self.execute_click(*button, *count, *x_norm, *y_norm, modifiers)
                }
            }
            InputAction::Drag {
                start_x_norm,
                start_y_norm,
                end_x_norm,
                end_y_norm,
                duration_ms,
                button,
                modifiers,
            } => self.execute_drag(
                *start_x_norm,
                *start_y_norm,
                *end_x_norm,
                *end_y_norm,
                *duration_ms,
                *button,
                modifiers,
            ),
            InputAction::Scroll {
                target_hwnd,
                process_id,
                delta_x,
                delta_y,
                x_norm,
                y_norm,
            } => self.targeted_scroll(
                *target_hwnd,
                *process_id,
                *delta_x,
                *delta_y,
                physical_desktop().norm_to_px(*x_norm, *y_norm),
            ),
            InputAction::TypeText { text } => self.execute_type_text(text),
            InputAction::KeyChord { keys } => execute_key_chord(keys),
            InputAction::StrokePath {
                points,
                duration_ms,
                button,
                modifiers,
            } => self.execute_stroke_path(points, *duration_ms, *button, modifiers),
            InputAction::Hover {
                x_norm,
                y_norm,
                dwell_ms,
            } => self.execute_hover(*x_norm, *y_norm, *dwell_ms),
            InputAction::MouseButtonState {
                button,
                pressed,
                x_norm,
                y_norm,
            } => self.execute_mouse_button_state(*button, *pressed, *x_norm, *y_norm),
        }
    }

    fn execute_hover(&self, x_norm: f64, y_norm: f64, dwell_ms: u32) -> Result<(), InputError> {
        self.glide_cursor_to(x_norm, y_norm, 0)?;
        thread::sleep(Duration::from_millis(16));
        self.ensure_permitted()?;
        // Settle move helps Win32/Chromium/Electron fire hover & tooltip timers reliably.
        send_inputs(&[make_mouse_move(x_norm, y_norm)])?;
        let mut remaining = dwell_ms.min(2500);
        while remaining > 0 {
            self.ensure_permitted()?;
            let slice = remaining.min(20);
            thread::sleep(Duration::from_millis(u64::from(slice)));
            remaining -= slice;
        }
        Ok(())
    }

    fn execute_mouse_button_state(
        &self,
        button: MouseButton,
        pressed: bool,
        x_norm: f64,
        y_norm: f64,
    ) -> Result<(), InputError> {
        let down = mouse_button_flags(button).0;
        let mask = down.0 as usize;
        if !pressed && self.safety.held_buttons.load(Ordering::SeqCst) & mask == 0 {
            return Ok(());
        }
        let motion = self.glide_cursor_to(x_norm, y_norm, 0).and_then(|()| {
            thread::sleep(Duration::from_millis(12));
            self.ensure_permitted()
        });
        if !pressed {
            return motion.and(self.safety.release_button(button));
        }
        motion?;
        send_inputs(&[make_mouse_flag(down)])?;
        self.safety.held_buttons.fetch_or(mask, Ordering::SeqCst);
        if let Err(error) = self.ensure_permitted() {
            self.safety.release_button(button)?;
            return Err(error);
        }
        Ok(())
    }

    fn glide_cursor_to(
        &self,
        dst_horiz: f64,
        dst_vert: f64,
        requested_ms: u32,
    ) -> Result<(), InputError> {
        let Some((start_horiz, start_vert)) = current_cursor_norm() else {
            return send_inputs(&[make_mouse_move(dst_horiz, dst_vert)]);
        };
        let dist = (dst_horiz - start_horiz).hypot(dst_vert - start_vert);
        if dist < 6.0 {
            return send_inputs(&[make_mouse_move(dst_horiz, dst_vert)]);
        }

        let dur = if requested_ms == 0 {
            scaled_glide_duration_ms(dist, speed_multiplier())
        } else {
            requested_ms.max(80)
        };
        let steps = (dur / 8).clamp(6, 30);
        let sleep_ms = u64::from(dur / steps).max(4);
        for i in 1..=steps {
            self.ensure_permitted()?;
            let t = f64::from(i) / f64::from(steps);
            let (cur_horiz, cur_vert) =
                human_bezier_point((start_horiz, start_vert), (dst_horiz, dst_vert), t);
            send_inputs(&[make_mouse_move(cur_horiz, cur_vert)])?;
            if i < steps {
                thread::sleep(Duration::from_millis(sleep_ms));
            }
        }
        Ok(())
    }

    /// Click without keeping the user's pointer: wait for any held physical button, jump to the
    /// target, click, then put the pointer back. A human takeover during the click leaves the
    /// pointer where the human moved it.
    fn execute_borrowed_click(
        &self,
        button: MouseButton,
        count: u8,
        x_norm: f64,
        y_norm: f64,
        modifiers: &[String],
    ) -> Result<(), InputError> {
        let deadline = Instant::now() + Duration::from_millis(BORROW_WAIT_MS);
        while physical_button_held() {
            self.ensure_permitted()?;
            if Instant::now() >= deadline {
                return Err(InputError::Blocked(
                    "a mouse button is held down; release it and retry",
                ));
            }
            thread::sleep(Duration::from_millis(20));
        }
        let home = current_cursor_norm();
        let jumped = send_inputs(&[make_mouse_move(x_norm, y_norm)]);
        let result = jumped.and_then(|()| {
            // One settle so hover-sensitive controls (Chromium, menus) register the pointer.
            thread::sleep(Duration::from_millis(12));
            self.ensure_permitted()?;
            send_inputs(&[make_mouse_move(x_norm, y_norm)])?;
            self.click_here(button, count, modifiers)
        });
        if let Some((hx, hy)) = home {
            if !self.safety.paused_by_human.load(Ordering::SeqCst) {
                thread::sleep(Duration::from_millis(16));
                send_inputs(&[make_mouse_move(hx, hy)])?;
            }
        }
        result
    }

    fn execute_click(
        &self,
        button: MouseButton,
        count: u8,
        x_norm: f64,
        y_norm: f64,
        modifiers: &[String],
    ) -> Result<(), InputError> {
        self.glide_cursor_to(x_norm, y_norm, 0)?;
        thread::sleep(Duration::from_millis(12));
        self.ensure_permitted()?;
        self.click_here(button, count, modifiers)
    }

    /// Press modifiers, click `count` times at the current pointer, release modifiers.
    fn click_here(
        &self,
        button: MouseButton,
        count: u8,
        modifiers: &[String],
    ) -> Result<(), InputError> {
        let mut mod_vks = Vec::with_capacity(modifiers.len());
        for name in modifiers {
            mod_vks.push(parse_virtual_key(name)?);
        }
        let (down_flag, up_flag) = mouse_button_flags(button);
        let mut pressed_mods = Vec::with_capacity(mod_vks.len());
        let mut res = Ok(());
        for vk in mod_vks {
            if let Err(err) = send_inputs(&[make_vk_event(vk, false)]) {
                res = Err(err);
                break;
            }
            pressed_mods.push(vk);
        }

        let clicks = count.clamp(1, 3);
        if res.is_ok() {
            for idx in 0..clicks {
                if let Err(err) = self.ensure_permitted() {
                    res = Err(err);
                    break;
                }
                if let Err(err) = send_inputs(&[make_mouse_flag(down_flag)]) {
                    res = Err(err);
                    break;
                }
                thread::sleep(Duration::from_millis(14));
                if let Err(err) = send_inputs(&[make_mouse_flag(up_flag)]) {
                    res = Err(err);
                    break;
                }
                if idx + 1 < clicks {
                    thread::sleep(Duration::from_millis(40));
                }
            }
        }

        if !pressed_mods.is_empty() {
            let ups: Vec<INPUT> = pressed_mods
                .into_iter()
                .rev()
                .map(|vk| make_vk_event(vk, true))
                .collect();
            res = res.and(send_inputs(&ups));
        }
        res
    }

    #[allow(clippy::too_many_arguments)]
    fn execute_drag(
        &self,
        from_horiz: f64,
        from_vert: f64,
        to_horiz: f64,
        to_vert: f64,
        duration_ms: u32,
        button: MouseButton,
        modifiers: &[String],
    ) -> Result<(), InputError> {
        let mut mod_vks = Vec::with_capacity(modifiers.len());
        for name in modifiers {
            mod_vks.push(parse_virtual_key(name)?);
        }
        let (down_flag, up_flag) = match button {
            MouseButton::Left => (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
            MouseButton::Right => (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
            MouseButton::Middle => (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
        };

        let mut pressed_mods = Vec::with_capacity(mod_vks.len());
        let mut res = Ok(());
        for vk in mod_vks {
            if let Err(err) = send_inputs(&[make_vk_event(vk, false)]) {
                res = Err(err);
                break;
            }
            pressed_mods.push(vk);
        }

        let mut button_down = false;
        if res.is_ok() {
            if let Err(err) = send_inputs(&[
                make_mouse_move(from_horiz, from_vert),
                make_mouse_flag(down_flag),
            ]) {
                res = Err(err);
            } else {
                button_down = true;
            }
        }

        if res.is_ok() {
            let steps = (duration_ms / 16).clamp(2, 60);
            let sleep_ms = u64::from(duration_ms / steps).max(4);
            for i in 1..=steps {
                if let Err(err) = self.ensure_permitted() {
                    res = Err(err);
                    break;
                }
                let t = f64::from(i) / f64::from(steps);
                let s = smoothstep(t);
                let cx = from_horiz + (to_horiz - from_horiz) * s;
                let cy = from_vert + (to_vert - from_vert) * s;
                if let Err(err) = send_inputs(&[make_mouse_move(cx, cy)]) {
                    res = Err(err);
                    break;
                }
                thread::sleep(Duration::from_millis(sleep_ms));
            }
        }

        if button_down {
            res = res.and(send_inputs(&[make_mouse_flag(up_flag)]));
        }
        if !pressed_mods.is_empty() {
            let ups: Vec<INPUT> = pressed_mods
                .into_iter()
                .rev()
                .map(|vk| make_vk_event(vk, true))
                .collect();
            res = res.and(send_inputs(&ups));
        }
        res
    }

    fn execute_stroke_path(
        &self,
        points: &[(f64, f64)],
        duration_ms: u32,
        button: MouseButton,
        modifiers: &[String],
    ) -> Result<(), InputError> {
        if points.len() < 2 {
            return Ok(());
        }
        let mut pressed_mods = press_modifier_keys(modifiers)?;
        let (down_flag, up_flag) = mouse_button_flags(button);
        let mut button_down = false;
        let mut res = self.glide_cursor_to(points[0].0, points[0].1, 56);
        if res.is_ok() {
            thread::sleep(Duration::from_millis(12));
            res = self
                .ensure_permitted()
                .and_then(|()| send_inputs(&[make_mouse_flag(down_flag)]));
            button_down = res.is_ok();
        }
        if res.is_ok() {
            res = self.interpolate_stroke_segments(points, duration_ms);
        }
        if button_down {
            thread::sleep(Duration::from_millis(10));
            res = res.and(send_inputs(&[make_mouse_flag(up_flag)]));
        }
        release_modifier_keys(&mut pressed_mods, res)
    }

    fn interpolate_stroke_segments(
        &self,
        points: &[(f64, f64)],
        duration_ms: u32,
    ) -> Result<(), InputError> {
        let segs_u32 = u32::try_from(points.len().saturating_sub(1))
            .unwrap_or(1)
            .max(1);
        let total_steps = (duration_ms / 8).min(160).max(segs_u32.saturating_mul(2));
        let per_seg = (total_steps / segs_u32).max(2);
        let step_ms = u64::from(duration_ms / (per_seg * segs_u32).max(1)).clamp(3, 18);
        for pair in points.windows(2) {
            let (x0, y0) = pair[0];
            let (x1, y1) = pair[1];
            for s in 1..=per_seg {
                self.ensure_permitted()?;
                let t = f64::from(s) / f64::from(per_seg);
                send_inputs(&[make_mouse_move(x0 + (x1 - x0) * t, y0 + (y1 - y0) * t)])?;
                thread::sleep(Duration::from_millis(step_ms));
            }
        }
        Ok(())
    }

    fn execute_type_text(&self, text: &str) -> Result<(), InputError> {
        let normalized = text.replace("\r\n", "\n");
        for ch in normalized.chars() {
            self.ensure_permitted()?;
            if ch == '\n' {
                send_inputs(&[
                    make_vk_event(VK_RETURN, false),
                    make_vk_event(VK_RETURN, true),
                ])?;
                thread::sleep(Duration::from_millis(12));
            } else if ch == '\t' {
                send_inputs(&[make_vk_event(VK_TAB, false), make_vk_event(VK_TAB, true)])?;
                thread::sleep(Duration::from_millis(6));
            } else {
                let mut utf16 = [0u16; 2];
                for unit in ch.encode_utf16(&mut utf16).iter().copied() {
                    send_inputs(&[make_unicode_key(unit, false), make_unicode_key(unit, true)])?;
                }
                thread::sleep(Duration::from_millis(3));
            }
        }
        Ok(())
    }
}

const fn mouse_button_flags(
    button: MouseButton,
) -> (
    windows::Win32::UI::Input::KeyboardAndMouse::MOUSE_EVENT_FLAGS,
    windows::Win32::UI::Input::KeyboardAndMouse::MOUSE_EVENT_FLAGS,
) {
    match button {
        MouseButton::Left => (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
        MouseButton::Right => (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
        MouseButton::Middle => (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
    }
}

fn press_modifier_keys(modifiers: &[String]) -> Result<Vec<VIRTUAL_KEY>, InputError> {
    let mut mod_vks = Vec::with_capacity(modifiers.len());
    for name in modifiers {
        mod_vks.push(parse_virtual_key(name)?);
    }
    let mut pressed = Vec::with_capacity(mod_vks.len());
    for vk in mod_vks {
        if let Err(err) = send_inputs(&[make_vk_event(vk, false)]) {
            let _ = release_modifier_keys(&mut pressed, Ok(()));
            return Err(err);
        }
        pressed.push(vk);
    }
    Ok(pressed)
}

fn release_modifier_keys(
    pressed: &mut Vec<VIRTUAL_KEY>,
    res: Result<(), InputError>,
) -> Result<(), InputError> {
    if pressed.is_empty() {
        return res;
    }
    let ups: Vec<INPUT> = pressed
        .drain(..)
        .rev()
        .map(|vk| make_vk_event(vk, true))
        .collect();
    res.and(send_inputs(&ups))
}

fn wheel_position((x, y): (i32, i32)) -> Result<LPARAM, InputError> {
    let narrow =
        |v| i16::try_from(v).map_err(|_| InputError::Blocked("wheel position outside Win32 range"));
    let [xl, xh] = narrow(x)?.to_le_bytes();
    let [yl, yh] = narrow(y)?.to_le_bytes();
    Ok(LPARAM(i32::from_le_bytes([xl, xh, yl, yh]) as isize))
}

fn execute_key_chord(keys: &[String]) -> Result<(), InputError> {
    let mut vks = Vec::with_capacity(keys.len());
    for name in keys {
        vks.push(parse_virtual_key(name)?);
    }
    let mut pressed: Vec<VIRTUAL_KEY> = Vec::with_capacity(vks.len());
    let mut res = Ok(());
    for vk in vks {
        if let Err(err) = send_inputs(&[make_vk_event(vk, false)]) {
            res = Err(err);
            break;
        }
        pressed.push(vk);
    }
    // Release pressed keys in reverse order even if an intermediate down failed.
    let ups: Vec<INPUT> = pressed
        .into_iter()
        .rev()
        .map(|vk| make_vk_event(vk, true))
        .collect();
    if !ups.is_empty() {
        res = res.and(send_inputs(&ups));
    }
    res
}

fn smoothstep(t: f64) -> f64 {
    let x = t.clamp(0.0, 1.0);
    x * x * (3.0 - 2.0 * x)
}

/// Fitts's-law human pointer glide duration (`105..240 ms`) scaled by normalized travel distance.
#[must_use]
pub fn adaptive_glide_duration_ms(dist_norm: f64) -> u32 {
    #[allow(clippy::cast_possible_truncation, clippy::cast_sign_loss)]
    {
        (105.0 + 0.15 * dist_norm.max(0.0))
            .round()
            .clamp(105.0, 240.0) as u32
    }
}

/// Lower bound for [`set_speed_multiplier`] (fastest pointer glides).
pub const SPEED_MULTIPLIER_MIN: f64 = 0.4;
/// Upper bound for [`set_speed_multiplier`] (most deliberate pointer glides).
pub const SPEED_MULTIPLIER_MAX: f64 = 2.0;

/// Process-wide glide-duration multiplier stored as `f64` bits (default `1.0`).
static SPEED_MULTIPLIER_BITS: AtomicU64 = AtomicU64::new(0x3FF0_0000_0000_0000);

/// Clamp a requested speed multiplier into `SPEED_MULTIPLIER_MIN..=SPEED_MULTIPLIER_MAX`
/// (non-finite values reset to `1.0`).
#[must_use]
pub fn clamp_speed_multiplier(multiplier: f64) -> f64 {
    if multiplier.is_finite() {
        multiplier.clamp(SPEED_MULTIPLIER_MIN, SPEED_MULTIPLIER_MAX)
    } else {
        1.0
    }
}

/// Set the process-wide multiplier applied to adaptive pointer glide durations
/// (`>1` = slower / more deliberate, `<1` = faster). The value is clamped with
/// [`clamp_speed_multiplier`]; read it back with [`speed_multiplier`].
pub fn set_speed_multiplier(multiplier: f64) {
    let clamped = clamp_speed_multiplier(multiplier);
    SPEED_MULTIPLIER_BITS.store(clamped.to_bits(), Ordering::Relaxed);
}

/// Current process-wide glide-duration multiplier.
#[must_use]
pub fn speed_multiplier() -> f64 {
    f64::from_bits(SPEED_MULTIPLIER_BITS.load(Ordering::Relaxed))
}

/// [`adaptive_glide_duration_ms`] scaled by a (clamped) speed multiplier.
#[must_use]
pub fn scaled_glide_duration_ms(dist_norm: f64, multiplier: f64) -> u32 {
    let base = f64::from(adaptive_glide_duration_ms(dist_norm));
    #[allow(clippy::cast_possible_truncation, clippy::cast_sign_loss)]
    {
        (base * clamp_speed_multiplier(multiplier)).round().max(1.0) as u32
    }
}

/// Ease-out quadratic Bezier trajectory point mimicking natural human cursor arc & deceleration.
#[must_use]
pub fn human_bezier_point(start: (f64, f64), end: (f64, f64), t: f64) -> (f64, f64) {
    let clamped = t.clamp(0.0, 1.0);
    if clamped >= 1.0 {
        return (end.0.clamp(0.0, 1000.0), end.1.clamp(0.0, 1000.0));
    }
    let dx = end.0 - start.0;
    let dy = end.1 - start.1;
    let dist = dx.hypot(dy);
    if dist < 1e-3 || clamped <= 0.0 {
        return (start.0.clamp(0.0, 1000.0), start.1.clamp(0.0, 1000.0));
    }
    let eased = 1.0 - (1.0 - clamped).powi(3);
    let arc = (dist * 0.045).min(26.0);
    let cx = (start.0 + end.0) * 0.5 + (-dy / dist) * arc;
    let cy = (start.1 + end.1) * 0.5 + (dx / dist) * arc;
    let omt = 1.0 - eased;
    let out_x = omt * omt * start.0 + 2.0 * omt * eased * cx + eased * eased * end.0;
    let out_y = omt * omt * start.1 + 2.0 * omt * eased * cy + eased * eased * end.1;
    (out_x.clamp(0.0, 1000.0), out_y.clamp(0.0, 1000.0))
}

fn physical_desktop() -> skyfall_proto::RectPx {
    // SAFETY: Scalar desktop metrics take no pointers and are valid on this DPI-aware worker.
    unsafe {
        skyfall_proto::RectPx {
            x: GetSystemMetrics(SM_XVIRTUALSCREEN),
            y: GetSystemMetrics(SM_YVIRTUALSCREEN),
            width: GetSystemMetrics(SM_CXVIRTUALSCREEN),
            height: GetSystemMetrics(SM_CYVIRTUALSCREEN),
        }
    }
}

/// How long a borrowed click waits for the user to let go of a mouse button.
const BORROW_WAIT_MS: u64 = 2_000;

/// Is a mouse button physically held right now (the user is dragging or selecting)?
fn physical_button_held() -> bool {
    [VK_LBUTTON, VK_RBUTTON, VK_MBUTTON].into_iter().any(|vk| {
        // SAFETY: `GetAsyncKeyState` only reads the global key state for a valid virtual key; it
        // takes no pointers and is callable from any thread.
        let state = unsafe { GetAsyncKeyState(i32::from(vk.0)) };
        state < 0 // the high bit (0x8000) set means the button is down
    })
}

fn current_cursor_norm() -> Option<(f64, f64)> {
    let mut pt = POINT::default();
    // SAFETY: `GetCursorPos` writes to a stack-allocated `POINT`; `GetSystemMetrics` is thread-safe.
    unsafe {
        if GetCursorPos(&mut pt).is_err() {
            return None;
        }
        let vx = GetSystemMetrics(SM_XVIRTUALSCREEN);
        let vy = GetSystemMetrics(SM_YVIRTUALSCREEN);
        let vw = GetSystemMetrics(SM_CXVIRTUALSCREEN);
        let vh = GetSystemMetrics(SM_CYVIRTUALSCREEN);
        if vw <= 1 || vh <= 1 {
            return None;
        }
        let xn = (f64::from(pt.x - vx) / f64::from(vw - 1) * 1000.0).clamp(0.0, 1000.0);
        let yn = (f64::from(pt.y - vy) / f64::from(vh - 1) * 1000.0).clamp(0.0, 1000.0);
        Some((xn, yn))
    }
}

fn send_inputs(inputs: &[INPUT]) -> Result<(), InputError> {
    if inputs.is_empty() {
        return Ok(());
    }
    let cb_size = i32::try_from(std::mem::size_of::<INPUT>()).unwrap_or(i32::MAX);
    // SAFETY: `inputs` is a contiguous slice of initialized `INPUT` structs of exact size `cb_size`.
    let sent = unsafe { SendInput(inputs, cb_size) };
    if sent as usize != inputs.len() {
        return Err(InputError::PartialDispatch {
            sent,
            expected: inputs.len(),
        });
    }
    Ok(())
}

fn make_mouse_move(x_norm: f64, y_norm: f64) -> INPUT {
    let (ax, ay) = norm_to_sendinput_abs(x_norm, y_norm);
    INPUT {
        r#type: INPUT_MOUSE,
        Anonymous: INPUT_0 {
            mi: MOUSEINPUT {
                dx: ax,
                dy: ay,
                mouseData: 0,
                dwFlags: MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK,
                time: 0,
                dwExtraInfo: 0,
            },
        },
    }
}

fn make_mouse_flag(flags: windows::Win32::UI::Input::KeyboardAndMouse::MOUSE_EVENT_FLAGS) -> INPUT {
    INPUT {
        r#type: INPUT_MOUSE,
        Anonymous: INPUT_0 {
            mi: MOUSEINPUT {
                dx: 0,
                dy: 0,
                mouseData: 0,
                dwFlags: flags,
                time: 0,
                dwExtraInfo: 0,
            },
        },
    }
}

fn make_unicode_key(scan: u16, key_up: bool) -> INPUT {
    let flags = if key_up {
        KEYEVENTF_UNICODE | KEYEVENTF_KEYUP
    } else {
        KEYEVENTF_UNICODE
    };
    INPUT {
        r#type: INPUT_KEYBOARD,
        Anonymous: INPUT_0 {
            ki: KEYBDINPUT {
                wVk: VIRTUAL_KEY(0),
                wScan: scan,
                dwFlags: flags,
                time: 0,
                dwExtraInfo: 0,
            },
        },
    }
}

fn make_vk_event(vk: VIRTUAL_KEY, key_up: bool) -> INPUT {
    let flags = if key_up {
        KEYEVENTF_KEYUP
    } else {
        KEYBD_EVENT_FLAGS(0)
    };
    INPUT {
        r#type: INPUT_KEYBOARD,
        Anonymous: INPUT_0 {
            ki: KEYBDINPUT {
                wVk: vk,
                wScan: 0,
                dwFlags: flags,
                time: 0,
                dwExtraInfo: 0,
            },
        },
    }
}

/// Resolve standard key tokens (e.g., `"CTRL"`, `"SPACE"`, `"A"`, `"F5"`) to Win32 [`VIRTUAL_KEY`].
///
/// # Errors
/// Returns [`InputError::UnknownKey`] for unrecognized key identifiers.
pub fn parse_virtual_key(token: &str) -> Result<VIRTUAL_KEY, InputError> {
    let upper = token.trim().to_ascii_uppercase();
    let vk = match upper.as_str() {
        "CTRL" | "CONTROL" => VK_CONTROL,
        "ALT" | "MENU" => VK_MENU,
        "SHIFT" => VK_SHIFT,
        "WIN" | "LWIN" | "SUPER" | "META" => VK_LWIN,
        "ESC" | "ESCAPE" => VK_ESCAPE,
        "ENTER" | "RETURN" => VK_RETURN,
        "TAB" => VK_TAB,
        "=" | "PLUS" => VK_OEM_PLUS,
        "-" | "MINUS" => VK_OEM_MINUS,
        "SPACE" => VK_SPACE,
        "BACKSPACE" | "BACK" => VK_BACK,
        "DELETE" | "DEL" => VK_DELETE,
        "HOME" => VK_HOME,
        "END" => VK_END,
        "PAGEUP" | "PGUP" => VK_PRIOR,
        "PAGEDOWN" | "PGDN" => VK_NEXT,
        "UP" => VK_UP,
        "DOWN" => VK_DOWN,
        "LEFT" => VK_LEFT,
        "RIGHT" => VK_RIGHT,
        "F1" => VK_F1,
        "F2" => VK_F2,
        "F3" => VK_F3,
        "F4" => VK_F4,
        "F5" => VK_F5,
        "F6" => VK_F6,
        "F7" => VK_F7,
        "F8" => VK_F8,
        "F9" => VK_F9,
        "F10" => VK_F10,
        "F11" => VK_F11,
        "F12" => VK_F12,
        other if other.len() == 1 => {
            let b = other.as_bytes()[0];
            if b.is_ascii_alphanumeric() {
                VIRTUAL_KEY(u16::from(b))
            } else {
                return Err(InputError::UnknownKey(token.to_owned()));
            }
        }
        _ => return Err(InputError::UnknownKey(token.to_owned())),
    };
    Ok(vk)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn physical_keys_ignore_repeats_and_require_distinct_escape_presses() {
        let safety = SafetyState::new(14, 1000);
        let press = |vk: VIRTUAL_KEY, down, t| safety.physical_key(vk.0.into(), down, t);
        assert_eq!(press(VK_LCONTROL, true, 0), None);
        assert_eq!(
            press(VK_SPACE, true, 0),
            Some(SafetyInterrupt::HotkeyToggle)
        );
        assert_eq!(safety.generation(), 1);
        assert_eq!(press(VK_SPACE, true, 100), None);
        assert_eq!(safety.generation(), 1);
        assert_eq!(press(VK_SPACE, false, 150), None);
        assert_eq!(
            press(VK_SPACE, true, 155),
            Some(SafetyInterrupt::HotkeyToggle)
        );
        assert_eq!(press(VK_ESCAPE, true, 200), None);
        assert_eq!(press(VK_ESCAPE, true, 250), None);
        assert_eq!(press(VK_ESCAPE, false, 270), None);
        assert_eq!(
            press(VK_ESCAPE, true, 1200),
            Some(SafetyInterrupt::DoubleEscapeKill)
        );
    }

    #[test]
    fn countdown_watches_respect_deadzone_and_disconnect() {
        let safety = SafetyState::new(14, 1000);
        let watch = safety.watch_takeover();
        let other = safety.watch_takeover();
        drop(other);
        safety.has_last_phys_pos.store(false, Ordering::Release);
        assert_eq!(safety.physical_motion(-100, -30), None);
        assert_eq!(safety.physical_motion(-93, -30), None);
        assert_eq!(
            safety.physical_motion(-86, -30),
            Some(SafetyInterrupt::HumanMouseTakeover { delta_px: 14 })
        );
        drop(watch);
        safety.clear_human_pause();
        assert_eq!(safety.physical_motion(-100, -30), None);
        assert_eq!(safety.physical_motion(90, -30), None);
    }

    #[test]
    fn release_without_prior_press_never_injects_into_focused_panel() {
        let safety = Arc::new(SafetyState::new(14, 1000));
        let actuator = InputActuator::new(safety.clone());
        let release = InputAction::MouseButtonState {
            pressed: false,
            button: MouseButton::Left,
            x_norm: 0.0,
            y_norm: 0.0,
        };
        let result = actuator.execute_checked(&release, safety.generation(), || {
            Err::<(), _>(InputError::Blocked("panel has focus"))
        });
        assert!(result.is_ok());
    }

    #[test]
    fn stop_invalidates_queued_requests_and_allows_new_ones() {
        let safety = Arc::new(SafetyState::new(14, 1000));
        let actuator = InputActuator::new(safety.clone());
        let generation = safety.generation();
        safety.stop();
        let empty = InputAction::TypeText {
            text: String::new(),
        };
        assert!(actuator
            .execute_checked(&empty, generation, || Ok(()))
            .is_err());
        assert!(actuator.execute(&empty).is_ok());
    }

    #[test]
    fn parses_standard_chords() {
        assert_eq!(parse_virtual_key("=").expect("zoom in"), VK_OEM_PLUS);
        assert_eq!(parse_virtual_key("-").expect("zoom out"), VK_OEM_MINUS);
        assert_eq!(parse_virtual_key("ctrl").expect("ctrl"), VK_CONTROL);
        assert_eq!(parse_virtual_key("Space").expect("space"), VK_SPACE);
        assert_eq!(parse_virtual_key("a").expect("a").0, u16::from(b'A'));
        assert!(parse_virtual_key("UNKNOWN_KEY").is_err());
    }

    #[test]
    fn safety_state_blocks_when_paused_or_killed() {
        let st = SafetyState::new(14, 1000);
        assert!(st.is_actuation_allowed());
        st.paused_by_human.store(true, Ordering::SeqCst);
        assert!(!st.is_actuation_allowed());
        st.clear_human_pause();
        assert!(st.is_actuation_allowed());
        st.emergency_killed.store(true, Ordering::SeqCst);
        assert!(!st.is_actuation_allowed());
    }

    #[test]
    fn smoothstep_bounds_and_monotonicity() {
        assert!((smoothstep(0.0) - 0.0).abs() < 1e-9);
        assert!((smoothstep(0.5) - 0.5).abs() < 1e-9);
        assert!((smoothstep(1.0) - 1.0).abs() < 1e-9);
        assert!(smoothstep(0.25) < smoothstep(0.75));
    }

    #[test]
    fn bezier_glide_endpoints_and_adaptive_duration() {
        assert_eq!(adaptive_glide_duration_ms(10.0), 107);
        assert_eq!(adaptive_glide_duration_ms(1200.0), 240);
        let p0 = human_bezier_point((100.0, 200.0), (800.0, 600.0), 0.0);
        let pm = human_bezier_point((100.0, 200.0), (800.0, 600.0), 0.5);
        let p1 = human_bezier_point((100.0, 200.0), (800.0, 600.0), 1.0);
        assert!((p0.0 - 100.0).abs() < 1e-6 && (p0.1 - 200.0).abs() < 1e-6);
        assert!((p1.0 - 800.0).abs() < 1e-6 && (p1.1 - 600.0).abs() < 1e-6);
        assert!(pm.0 > 100.0 && pm.0 < 800.0);
        // Curve diverges slightly off the exact chord for natural human motion.
        let chord_y = 200.0 + (pm.0 - 100.0) * (400.0 / 700.0);
        assert!((pm.1 - chord_y).abs() > 0.1);
    }
    #[test]
    fn speed_multiplier_scales_and_clamps_glide_duration() {
        assert_eq!(scaled_glide_duration_ms(10.0, 1.0), 107);
        assert_eq!(scaled_glide_duration_ms(1200.0, 1.0), 240);
        assert_eq!(scaled_glide_duration_ms(1200.0, 1.6), 384);
        assert_eq!(scaled_glide_duration_ms(1200.0, 0.6), 144);
        // Clamped to 0.4..=2.0.
        assert_eq!(scaled_glide_duration_ms(1200.0, 0.1), 96);
        assert_eq!(scaled_glide_duration_ms(1200.0, 9.0), 480);
        assert_eq!(scaled_glide_duration_ms(1200.0, f64::NAN), 240);
        assert!((clamp_speed_multiplier(f64::INFINITY) - 1.0).abs() < 1e-12);

        assert!(
            (speed_multiplier() - 1.0).abs() < 1e-12,
            "default multiplier is 1.0"
        );
        set_speed_multiplier(5.0);
        assert!((speed_multiplier() - SPEED_MULTIPLIER_MAX).abs() < 1e-12);
        let actuator = InputActuator::new(Arc::new(SafetyState::new(14, 1000)));
        actuator.set_speed_multiplier(0.0);
        assert!((speed_multiplier() - SPEED_MULTIPLIER_MIN).abs() < 1e-12);
        set_speed_multiplier(1.0);
        assert!((speed_multiplier() - 1.0).abs() < 1e-12);
    }
}

#[test]
fn signed_wheel_position_is_absolute_and_never_wraps() {
    assert_eq!(
        wheel_position((-1440, -20)).unwrap().0,
        (-20_isize << 16) | 64096
    );
    assert!(wheel_position((32768, 0)).is_err());
}
