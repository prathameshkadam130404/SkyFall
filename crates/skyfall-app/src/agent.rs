//! Starts and stops the SkyFall agent (Python brain + native daemon) for the window.
//!
//! The agent runs hidden (no console). Its console lines become activity rows. Stopping asks
//! politely first (`stop` on stdin, which the brain treats like Ctrl+C so the daemon shuts down
//! cleanly), then ends the whole process tree through a kill-on-close job object.

use std::fs::File;
use std::io::{BufRead, BufReader, Write};
use std::os::windows::io::AsRawHandle;
use std::os::windows::process::CommandExt;
use std::path::PathBuf;
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::{Arc, Mutex, PoisonError};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use windows::core::PCWSTR;
use windows::Win32::Foundation::{CloseHandle, HANDLE, HWND, LPARAM, WPARAM};
use windows::Win32::System::JobObjects::{
    AssignProcessToJobObject, CreateJobObjectW, JobObjectExtendedLimitInformation,
    SetInformationJobObject, TerminateJobObject, JOBOBJECT_EXTENDED_LIMIT_INFORMATION,
    JOB_OBJECT_LIMIT_BREAKAWAY_OK, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
};
use windows::Win32::UI::WindowsAndMessaging::PostMessageW;

use crate::activity::{parse_line, Activity};
use crate::settings::root;

/// Posted to the window when activity or agent state changed (wparam/lparam unused).
pub const WM_APP_AGENT: u32 = windows::Win32::UI::WindowsAndMessaging::WM_APP + 40;
/// How long a polite stop may take before the process tree is ended.
const STOP_GRACE: Duration = Duration::from_secs(8);
/// Run logs kept in `logs/` (oldest deleted first).
const KEEP_LOGS: usize = 20;
/// `CREATE_NO_WINDOW`: run the console program without a console window.
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

/// What the agent is doing, as the window shows it.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum AgentState {
    /// Not running.
    Stopped,
    /// Process started; connecting to Gemini and the daemon.
    Starting,
    /// Running, voice and screen sharing off (Ctrl+Space arms).
    Idle,
    /// Running and listening.
    Listening,
    /// Asked to stop; waiting for it to exit.
    Stopping,
    /// Exited on its own with an error.
    Crashed,
}

/// State shared with the reader threads.
#[derive(Debug)]
pub struct Shared {
    /// Activity rows.
    pub activity: Activity,
    /// Current state.
    pub state: AgentState,
    /// Last line that explains a crash or a refusal to start.
    pub last_error: String,
    /// When the current run started.
    pub started_at: Option<Instant>,
    /// The last run ended because someone pressed Esc twice.
    pub stopped_by_esc: bool,
}

/// Owned Win32 job handle; closing it ends every process in the job.
///
/// The job allows breakaway: apps SkyFall opens for the user (a browser window, Blender) are
/// started with `CREATE_BREAKAWAY_FROM_JOB`, so stopping SkyFall never closes them. Its own
/// helpers (daemon, local model server) stay in the job and end with it.
struct Job(HANDLE);

impl Job {
    fn new() -> Option<Self> {
        // SAFETY: `CreateJobObjectW` with null attributes and name creates an unnamed job; the
        // returned handle is owned by this `Job` and closed exactly once in `Drop`.
        let handle = unsafe { CreateJobObjectW(None, PCWSTR::null()) }.ok()?;
        let job = Self(handle);
        let mut info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION::default();
        info.BasicLimitInformation.LimitFlags =
            JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_BREAKAWAY_OK;
        // SAFETY: `info` is a fully initialised `JOBOBJECT_EXTENDED_LIMIT_INFORMATION` that lives
        // for the duration of the call, and its exact size is passed; `job.0` is a valid job.
        unsafe {
            SetInformationJobObject(
                job.0,
                JobObjectExtendedLimitInformation,
                std::ptr::from_ref(&info).cast(),
                u32::try_from(std::mem::size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>()).ok()?,
            )
        }
        .ok()?;
        Some(job)
    }

    fn adopt(&self, child: &Child) -> bool {
        let process = HANDLE(child.as_raw_handle());
        // SAFETY: `process` is the live process handle owned by `child` (borrowed, not closed
        // here) and `self.0` is a valid job handle owned by this struct.
        unsafe { AssignProcessToJobObject(self.0, process) }.is_ok()
    }

    fn terminate(&self) {
        // SAFETY: `self.0` is a valid job handle; terminating an empty job is harmless.
        let _ = unsafe { TerminateJobObject(self.0, 1) };
    }
}

impl Drop for Job {
    fn drop(&mut self) {
        // SAFETY: the handle came from `CreateJobObjectW` and is closed only here.
        let _ = unsafe { CloseHandle(self.0) };
    }
}

// SAFETY: a job handle is a kernel object handle usable from any thread; `Job` only closes it
// in `Drop`, which runs once.
unsafe impl Send for Job {}

/// A running agent.
struct Running {
    child: Child,
    stdin: Option<ChildStdin>,
    job: Option<Job>,
}

/// Starts, watches and stops the agent.
pub struct Agent {
    shared: Arc<Mutex<Shared>>,
    running: Option<Running>,
    hwnd: isize,
}

impl Agent {
    /// A stopped agent that notifies `hwnd` with [`WM_APP_AGENT`].
    #[must_use]
    pub fn new(hwnd: HWND) -> Self {
        Self {
            shared: Arc::new(Mutex::new(Shared {
                activity: Activity::default(),
                state: AgentState::Stopped,
                last_error: String::new(),
                started_at: None,
                stopped_by_esc: false,
            })),
            running: None,
            hwnd: hwnd.0 as isize,
        }
    }

    /// Shared state for drawing.
    #[must_use]
    pub fn shared(&self) -> Arc<Mutex<Shared>> {
        Arc::clone(&self.shared)
    }

    /// Current state.
    #[must_use]
    pub fn state(&self) -> AgentState {
        self.shared
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .state
    }

    /// Start the agent. `listen_now` arms voice and screen sharing immediately.
    ///
    /// # Errors
    /// Returns a plain-language reason when Python or SkyFall is missing or will not start.
    pub fn start(&mut self, listen_now: bool) -> Result<(), String> {
        self.poll_exit();
        if self.running.is_some() {
            return Ok(());
        }
        let python = crate::settings::python_exe();
        if !python.is_file() {
            return Err(format!(
                "Python for SkyFall was not found at {}.",
                python.display()
            ));
        }
        let mut cmd = Command::new(&python);
        cmd.args(["-m", "skyfall_brain", "--supervised", "--spawn-daemon"]);
        if listen_now {
            cmd.arg("--start-armed");
        }
        apply_d_drive_env(&mut cmd);
        cmd.current_dir(root())
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .creation_flags(CREATE_NO_WINDOW);
        let mut child = cmd
            .spawn()
            .map_err(|e| format!("SkyFall could not start: {e}"))?;
        let job = Job::new().filter(|job| job.adopt(&child));
        let stdin = child.stdin.take();
        {
            let mut sh = self.shared.lock().unwrap_or_else(PoisonError::into_inner);
            sh.activity.clear();
            sh.state = AgentState::Starting;
            sh.last_error.clear();
            sh.stopped_by_esc = false;
            sh.started_at = Some(Instant::now());
        }
        let log = Arc::new(Mutex::new(open_run_log()));
        let t0 = Instant::now();
        if let Some(out) = child.stdout.take() {
            self.spawn_reader(out, Arc::clone(&log), t0);
        }
        if let Some(err) = child.stderr.take() {
            self.spawn_reader(err, log, t0);
        }
        self.running = Some(Running { child, stdin, job });
        self.notify();
        Ok(())
    }

    fn spawn_reader(
        &self,
        stream: impl std::io::Read + Send + 'static,
        log: Arc<Mutex<Option<File>>>,
        t0: Instant,
    ) {
        let shared = Arc::clone(&self.shared);
        let hwnd = self.hwnd;
        let _ = std::thread::Builder::new()
            .name("skyfall-agent-log".into())
            .spawn(move || {
                for line in BufReader::new(stream).lines() {
                    let Ok(line) = line else { break };
                    if let Some(file) = log.lock().unwrap_or_else(PoisonError::into_inner).as_mut()
                    {
                        let at = t0.elapsed().as_secs_f64();
                        let _ = writeln!(file, "[+{at:8.3}s] {line}");
                    }
                    let changed = {
                        let mut sh = shared.lock().unwrap_or_else(PoisonError::into_inner);
                        apply_line(&mut sh, &line)
                    };
                    if changed {
                        post(hwnd);
                    }
                }
            });
    }

    /// Switch listening on or off (like Ctrl+Space, but it never approves a pending action).
    pub fn toggle_listening(&mut self) {
        if let Some(stdin) = self.running.as_mut().and_then(|run| run.stdin.as_mut()) {
            let _ = stdin.write_all(b"toggle\n");
            let _ = stdin.flush();
        }
    }

    /// Ask the agent to stop; ends the process tree if it has not exited after a grace period.
    pub fn stop(&mut self) {
        let Some(mut run) = self.running.take() else {
            return;
        };
        self.set_state(AgentState::Stopping);
        if let Some(mut stdin) = run.stdin.take() {
            let _ = stdin.write_all(b"stop\n");
            let _ = stdin.flush();
        }
        let shared = Arc::clone(&self.shared);
        let hwnd = self.hwnd;
        let _ = std::thread::Builder::new()
            .name("skyfall-agent-stop".into())
            .spawn(move || {
                let deadline = Instant::now() + STOP_GRACE;
                while Instant::now() < deadline {
                    if matches!(run.child.try_wait(), Ok(Some(_))) {
                        break;
                    }
                    std::thread::sleep(Duration::from_millis(100));
                }
                if let Some(job) = run.job.take() {
                    job.terminate();
                }
                let _ = run.child.kill();
                let _ = run.child.wait();
                {
                    let mut sh = shared.lock().unwrap_or_else(PoisonError::into_inner);
                    sh.state = AgentState::Stopped;
                    sh.started_at = None;
                }
                post(hwnd);
            });
    }

    /// Notice an agent that exited on its own. Call on every [`WM_APP_AGENT`].
    pub fn poll_exit(&mut self) {
        let Some(run) = self.running.as_mut() else {
            return;
        };
        if let Ok(Some(status)) = run.child.try_wait() {
            let ok = status.success();
            self.running = None;
            let mut sh = self.shared.lock().unwrap_or_else(PoisonError::into_inner);
            sh.state = if ok {
                AgentState::Stopped
            } else {
                AgentState::Crashed
            };
            sh.started_at = None;
            if !ok && sh.last_error.is_empty() {
                sh.last_error = format!(
                    "SkyFall stopped unexpectedly (exit code {}).",
                    status.code().unwrap_or(-1)
                );
            }
        }
    }

    fn set_state(&self, state: AgentState) {
        self.shared
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .state = state;
        self.notify();
    }

    fn notify(&self) {
        post(self.hwnd);
    }
}

impl Drop for Agent {
    fn drop(&mut self) {
        if let Some(mut run) = self.running.take() {
            if let Some(mut stdin) = run.stdin.take() {
                let _ = stdin.write_all(b"stop\n");
            }
            let deadline = Instant::now() + Duration::from_secs(3);
            while Instant::now() < deadline && !matches!(run.child.try_wait(), Ok(Some(_))) {
                std::thread::sleep(Duration::from_millis(100));
            }
            // Dropping the job (kill-on-close) ends anything still running.
            drop(run.job.take());
            let _ = run.child.kill();
        }
    }
}

fn post(hwnd: isize) {
    // SAFETY: posting to a window handle from any thread is allowed; if the window is gone the
    // call fails harmlessly. The handle value is only passed through, never dereferenced.
    let _ = unsafe { PostMessageW(HWND(hwnd as *mut _), WM_APP_AGENT, WPARAM(0), LPARAM(0)) };
}

/// Update state from one console line; true when the window should repaint.
fn apply_line(sh: &mut Shared, line: &str) -> bool {
    let mut changed = false;
    if line.contains("SkyFall ready") && sh.state == AgentState::Starting {
        sh.state = AgentState::Idle;
        changed = true;
    }
    if line.contains("Armed & Listening") {
        sh.state = AgentState::Listening;
        changed = true;
    } else if line.contains("Disarmed (Idle)") {
        sh.state = AgentState::Idle;
        changed = true;
    }
    if line.contains("Emergency killed") {
        sh.stopped_by_esc = true;
        changed = true;
    }
    let lower = line.to_ascii_lowercase();
    if lower.contains("traceback") || lower.starts_with("error") || lower.contains("is missing") {
        sh.last_error = line.trim().chars().take(240).collect();
        changed = true;
    }
    if let Some(row) = parse_line(line) {
        sh.activity.push(row);
        changed = true;
    }
    changed
}

/// Folder for run logs (`D:\\SKYFALL\\logs`).
fn logs_dir() -> PathBuf {
    root().join("logs")
}

/// Create this run's log file and delete all but the newest [`KEEP_LOGS`]. `None` if the
/// folder cannot be written (logging is a diagnostic aid, never a reason not to start).
fn open_run_log() -> Option<File> {
    let dir = logs_dir();
    std::fs::create_dir_all(&dir).ok()?;
    let secs = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |d| d.as_secs());
    let file = File::create(dir.join(format!("skyfall-{}.log", utc_stamp(secs)))).ok();
    let mut logs: Vec<PathBuf> = std::fs::read_dir(&dir)
        .ok()?
        .filter_map(|e| e.ok().map(|e| e.path()))
        .filter(|p| {
            p.extension().is_some_and(|e| e.eq_ignore_ascii_case("log"))
                && p.file_name()
                    .and_then(|n| n.to_str())
                    .is_some_and(|n| n.starts_with("skyfall-"))
        })
        .collect();
    // Names sort by time, so the oldest come first.
    logs.sort();
    let extra = logs.len().saturating_sub(KEEP_LOGS);
    for old in logs.into_iter().take(extra) {
        let _ = std::fs::remove_file(old);
    }
    file
}

/// `YYYYMMDD-HHMMSS` in UTC for a Unix time (civil-from-days, no time zone lookups).
fn utc_stamp(secs: u64) -> String {
    let days = i64::try_from(secs / 86_400).unwrap_or(0);
    let rem = secs % 86_400;
    let z = days + 719_468;
    let era = z.div_euclid(146_097);
    let day_of_era = z - era * 146_097;
    let yoe = (day_of_era - day_of_era / 1_460 + day_of_era / 36_524 - day_of_era / 146_096) / 365;
    let day_of_year = day_of_era - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * day_of_year + 2) / 153;
    let day = day_of_year - (153 * mp + 2) / 5 + 1;
    let month = if mp < 10 { mp + 3 } else { mp - 9 };
    let year = yoe + era * 400 + i64::from(month <= 2);
    format!(
        "{year:04}{month:02}{day:02}-{:02}{:02}{:02}",
        rem / 3_600,
        rem % 3_600 / 60,
        rem % 60
    )
}

/// The same D:-only environment `scripts/env_d_drive.ps1` sets up.
fn apply_d_drive_env(cmd: &mut Command) {
    let tool = root().join(".toolchain");
    let tmp = tool.join("tmp");
    let _ = std::fs::create_dir_all(&tmp);
    cmd.env("TEMP", &tmp)
        .env("TMP", &tmp)
        .env("HF_HOME", tool.join("hf-cache"))
        .env("UV_CACHE_DIR", tool.join("uv-cache"))
        .env("PIP_CACHE_DIR", tool.join("pip-cache"))
        .env("PYTHONUNBUFFERED", "1")
        .env("PYTHONUTF8", "1");
    crate::settings::apply_python_env(cmd);
}

#[cfg(test)]
mod tests {
    use super::{apply_line, AgentState, Shared};
    use crate::activity::Activity;

    fn shared() -> Shared {
        Shared {
            activity: Activity::default(),
            state: AgentState::Starting,
            last_error: String::new(),
            started_at: None,
            stopped_by_esc: false,
        }
    }

    #[test]
    fn console_lines_drive_state() {
        let mut sh = shared();
        assert!(apply_line(&mut sh, "SkyFall ready | model=gemini-4-live"));
        assert_eq!(sh.state, AgentState::Idle);
        apply_line(&mut sh, "22:39:55.146 [SkyFall] Armed & Listening");
        assert_eq!(sh.state, AgentState::Listening);
        apply_line(&mut sh, "22:41:00.000 [SkyFall] Disarmed (Idle)");
        assert_eq!(sh.state, AgentState::Idle);
        assert_eq!(sh.activity.len(), 2);
    }

    #[test]
    fn errors_are_kept_for_the_status_line() {
        let mut sh = shared();
        apply_line(
            &mut sh,
            "GEMINI_API_KEY is missing. Set it in D:/SKYFALL/.env",
        );
        assert!(sh.last_error.contains("missing"));
    }

    #[test]
    fn log_names_use_utc_date_and_time() {
        assert_eq!(super::utc_stamp(0), "19700101-000000");
        // 2026-12-18 02:30:05 UTC
        assert_eq!(super::utc_stamp(1_797_561_005), "20261218-023005");
        assert_eq!(super::utc_stamp(951_782_400), "20000229-000000");
    }

    #[test]
    fn esc_esc_stop_is_remembered() {
        let mut sh = shared();
        assert!(!sh.stopped_by_esc);
        assert!(apply_line(
            &mut sh,
            "07:40:12.004 [SkyFall] Emergency killed (Esc x2)"
        ));
        assert!(sh.stopped_by_esc);
        assert!(sh.last_error.is_empty());
    }
}
