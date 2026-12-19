//! First-run checks (Gemini key, Claude sign-in, microphone), run in the background.
//!
//! Each runs `python -m skyfall_brain --check <name>` hidden and reads one JSON line back.
//! A Gemini key typed into the window travels on stdin only, never on a command line.

use std::io::Write;
use std::os::windows::process::CommandExt;
use std::process::{Command, Stdio};
use std::sync::{Arc, Mutex, PoisonError};

use serde::Deserialize;
use windows::Win32::Foundation::{HWND, LPARAM, WPARAM};
use windows::Win32::UI::WindowsAndMessaging::PostMessageW;

use crate::settings::root;

/// Posted to the window when a check finishes.
pub const WM_APP_CHECK: u32 = windows::Win32::UI::WindowsAndMessaging::WM_APP + 41;
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

/// Which check.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum CheckKind {
    /// Microphone present.
    Mic,
    /// Gemini key valid.
    Gemini,
    /// Claude CLI signed in.
    Claude,
}

impl CheckKind {
    const fn arg(self) -> &'static str {
        match self {
            Self::Mic => "mic",
            Self::Gemini => "gemini",
            Self::Claude => "claude",
        }
    }

    /// All checks in setup order.
    pub const ALL: [Self; 3] = [Self::Mic, Self::Gemini, Self::Claude];
}

/// Where a check stands.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum CheckState {
    /// Not run yet.
    NotRun,
    /// Running now.
    Running,
    /// Finished: passed or not, with a plain-language detail.
    Done {
        /// Passed.
        ok: bool,
        /// What to tell the user.
        detail: String,
    },
}

#[derive(Debug, Deserialize)]
struct CheckLine {
    ok: bool,
    detail: String,
}

/// Results of all checks, shared with worker threads.
#[derive(Debug)]
pub struct Checks {
    results: Arc<Mutex<[CheckState; 3]>>,
    hwnd: isize,
}

const fn index(kind: CheckKind) -> usize {
    match kind {
        CheckKind::Mic => 0,
        CheckKind::Gemini => 1,
        CheckKind::Claude => 2,
    }
}

impl Checks {
    /// Nothing run yet; results are announced to `hwnd` with [`WM_APP_CHECK`].
    #[must_use]
    pub fn new(hwnd: HWND) -> Self {
        Self {
            results: Arc::new(Mutex::new([
                CheckState::NotRun,
                CheckState::NotRun,
                CheckState::NotRun,
            ])),
            hwnd: hwnd.0 as isize,
        }
    }

    /// Current state of one check.
    #[must_use]
    pub fn get(&self, kind: CheckKind) -> CheckState {
        self.results.lock().unwrap_or_else(PoisonError::into_inner)[index(kind)].clone()
    }

    /// Run a check in the background. For Gemini, `key` (if any) is tested and saved when valid.
    pub fn run(&self, kind: CheckKind, key: Option<String>) {
        {
            let mut res = self.results.lock().unwrap_or_else(PoisonError::into_inner);
            if res[index(kind)] == CheckState::Running {
                return;
            }
            res[index(kind)] = CheckState::Running;
        }
        let results = Arc::clone(&self.results);
        let hwnd = self.hwnd;
        let _ = std::thread::Builder::new()
            .name("skyfall-check".into())
            .spawn(move || {
                let outcome = run_blocking(kind, key.as_deref());
                results.lock().unwrap_or_else(PoisonError::into_inner)[index(kind)] = outcome;
                // SAFETY: posting to a window handle from any thread is allowed; a destroyed
                // window makes the call fail harmlessly. The value is never dereferenced.
                let _ = unsafe {
                    PostMessageW(HWND(hwnd as *mut _), WM_APP_CHECK, WPARAM(0), LPARAM(0))
                };
            });
    }
}

fn run_blocking(kind: CheckKind, key: Option<&str>) -> CheckState {
    let python = crate::settings::python_exe();
    let mut cmd = Command::new(python);
    crate::settings::apply_python_env(&mut cmd);
    cmd.args(["-m", "skyfall_brain", "--check", kind.arg()]);
    if key.is_some() {
        cmd.arg("--save");
    }
    let tmp = root().join(".toolchain").join("tmp");
    cmd.current_dir(root())
        .env("TEMP", &tmp)
        .env("TMP", &tmp)
        .env("PYTHONUTF8", "1")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .creation_flags(CREATE_NO_WINDOW);
    let mut child = match cmd.spawn() {
        Ok(child) => child,
        Err(e) => return failed(&format!("Could not run the check: {e}")),
    };
    if let Some(mut stdin) = child.stdin.take() {
        if let Some(key) = key {
            let _ = stdin.write_all(key.trim().as_bytes());
            let _ = stdin.write_all(b"\n");
        }
    }
    let Ok(out) = child.wait_with_output() else {
        return failed("The check did not finish.");
    };
    parse_output(&String::from_utf8_lossy(&out.stdout))
}

fn failed(detail: &str) -> CheckState {
    CheckState::Done {
        ok: false,
        detail: detail.to_owned(),
    }
}

/// Read the check's JSON line (the last line that parses).
fn parse_output(stdout: &str) -> CheckState {
    stdout
        .lines()
        .rev()
        .find_map(|line| serde_json::from_str::<CheckLine>(line.trim()).ok())
        .map_or_else(
            || failed("The check gave no answer."),
            |c| CheckState::Done {
                ok: c.ok,
                detail: c.detail,
            },
        )
}

#[cfg(test)]
mod tests {
    use super::{parse_output, CheckState};

    #[test]
    fn reads_the_json_line_and_ignores_noise() {
        let out = "warming up\n{\"check\": \"mic\", \"ok\": true, \"detail\": \"USB Mic\"}\n";
        assert_eq!(
            parse_output(out),
            CheckState::Done {
                ok: true,
                detail: "USB Mic".into()
            }
        );
        assert!(matches!(
            parse_output("nothing"),
            CheckState::Done { ok: false, .. }
        ));
    }
}
