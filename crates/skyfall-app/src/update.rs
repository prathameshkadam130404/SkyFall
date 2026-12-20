//! Updates from inside the app. At start the packaged app asks the website which version is
//! newest; when it is newer than the `VERSION` file in the SkyFall folder, Home offers it. The
//! update downloads and unpacks in the background (Windows' own `curl.exe` and `tar.exe`), then
//! a small script waits for SkyFall to close, copies the new program files over the old ones and
//! starts it again. The user's key (`.env`), settings (`config/skyfall.toml`), learned notes and
//! logs (`ops`, `logs`, `outputs`) are never in the download, so they are never touched.

use std::os::windows::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::{Arc, Mutex, PoisonError};

use windows::Win32::Foundation::{HWND, LPARAM, WPARAM};
use windows::Win32::UI::WindowsAndMessaging::PostMessageW;

use crate::settings::root;

/// Posted to the main window when the update state changes.
pub const WM_APP_UPDATE: u32 = windows::Win32::UI::WindowsAndMessaging::WM_APP + 44;
/// Where the website says which version is newest and where its zip is.
const LATEST_URL: &str = "https://prathameshkadam130404.github.io/SkyFall/download/latest.json";
/// The website's own copy, used when `latest.json` names no download address.
const FALLBACK_ZIP_URL: &str =
    "https://prathameshkadam130404.github.io/SkyFall/download/SkyFall-win-x64.zip";
const CREATE_NO_WINDOW: u32 = 0x0800_0000;
const DETACHED_PROCESS: u32 = 0x0000_0008;

/// The script that swaps the files once SkyFall has closed, then starts the new version.
const APPLY_SCRIPT: &str = r#"param([int]$AppPid, [string]$Src, [string]$Dst, [string]$Stage)
$log = Join-Path $Stage 'update.log'
try { Wait-Process -Id $AppPid -Timeout 60 -ErrorAction SilentlyContinue } catch {}
$deadline = (Get-Date).AddSeconds(30)
while ((Get-Date) -lt $deadline -and (Get-Process | Where-Object { $_.Path -and $_.Path.StartsWith($Dst + '\', 'OrdinalIgnoreCase') })) { Start-Sleep -Milliseconds 300 }
$flags = @('/R:5', '/W:1', '/NFL', '/NDL', '/NJH', '/NP')
robocopy (Join-Path $Src 'runtime') (Join-Path $Dst 'runtime') /MIR @flags | Out-File $log -Append
robocopy (Join-Path $Src 'python') (Join-Path $Dst 'python') /MIR @flags | Out-File $log -Append
robocopy $Src $Dst /E /XD (Join-Path $Src 'runtime') (Join-Path $Src 'python') @flags | Out-File $log -Append
"exit $LASTEXITCODE" | Out-File $log -Append
Start-Process -FilePath (Join-Path $Dst 'SkyFall.exe') -WorkingDirectory $Dst
"#;

/// What the updater is doing.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum UpdateState {
    /// Nothing to offer (not checked yet, up to date, or not a packaged copy).
    None,
    /// A newer version can be installed.
    Available {
        /// The newer version, e.g. "0.1.5".
        version: String,
    },
    /// Downloading and unpacking it.
    Downloading {
        /// The version being fetched.
        version: String,
    },
    /// Ready: the app should close now so the script can swap the files.
    Restarting,
    /// The update did not work; SkyFall keeps running as it is.
    Failed(String),
}

/// Background update check and install for the one window.
#[derive(Debug)]
pub struct Updater {
    state: Arc<Mutex<UpdateState>>,
    url: Arc<Mutex<String>>,
    hwnd: isize,
}

/// The installed version: the `VERSION` file a release package carries. A copy built from
/// source has none, so it never offers updates.
#[must_use]
pub fn installed_version() -> Option<String> {
    let text = std::fs::read_to_string(root().join("VERSION")).ok()?;
    let v = text.trim().trim_start_matches('v').to_owned();
    parse(&v).map(|_| v)
}

fn parse(v: &str) -> Option<(u64, u64, u64)> {
    let mut it = v.trim().trim_start_matches('v').split('.');
    let major = it.next()?.parse().ok()?;
    let minor = it.next().unwrap_or("0").parse().ok()?;
    let patch = it.next().unwrap_or("0").parse().ok()?;
    Some((major, minor, patch))
}

/// `latest` is a higher version than `current`.
#[must_use]
pub fn is_newer(latest: &str, current: &str) -> bool {
    matches!((parse(latest), parse(current)), (Some(l), Some(c)) if l > c)
}

fn curl(args: &[&str]) -> Result<Vec<u8>, String> {
    let out = Command::new("curl.exe")
        .args(["-fsSL", "--retry", "3", "--connect-timeout", "15"])
        .args(args)
        .stdin(Stdio::null())
        .creation_flags(CREATE_NO_WINDOW)
        .output()
        .map_err(|e| format!("could not run curl ({e})"))?;
    if out.status.success() {
        Ok(out.stdout)
    } else {
        Err(String::from_utf8_lossy(&out.stderr)
            .trim()
            .chars()
            .take(160)
            .collect())
    }
}

impl Updater {
    /// Nothing checked yet; changes are announced to `hwnd` with [`WM_APP_UPDATE`].
    #[must_use]
    pub fn new(hwnd: HWND) -> Self {
        Self {
            state: Arc::new(Mutex::new(UpdateState::None)),
            url: Arc::new(Mutex::new(String::new())),
            hwnd: hwnd.0 as isize,
        }
    }

    /// The current state.
    #[must_use]
    pub fn state(&self) -> UpdateState {
        self.state
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .clone()
    }

    fn spawn(
        &self,
        name: &str,
        work: impl FnOnce(&Mutex<UpdateState>, &Mutex<String>) + Send + 'static,
    ) {
        let (state, url, hwnd) = (Arc::clone(&self.state), Arc::clone(&self.url), self.hwnd);
        let _ = std::thread::Builder::new()
            .name(name.into())
            .spawn(move || {
                work(&state, &url);
                // SAFETY: posting to a window handle from any thread is allowed; a destroyed window
                // makes the call fail harmlessly. The value is never dereferenced.
                let _ = unsafe {
                    PostMessageW(HWND(hwnd as *mut _), WM_APP_UPDATE, WPARAM(0), LPARAM(0))
                };
            });
    }

    /// Ask the website for the newest version, in the background. Does nothing for a copy
    /// built from source.
    pub fn check(&self) {
        let Some(current) = installed_version() else {
            return;
        };
        self.spawn("skyfall-update-check", move |state, url| {
            let Ok(body) = curl(&["--max-time", "20", LATEST_URL]) else {
                return;
            };
            let Ok(info) = serde_json::from_slice::<serde_json::Value>(&body) else {
                return;
            };
            let latest = info
                .get("version")
                .and_then(|v| v.as_str())
                .unwrap_or_default();
            if is_newer(latest, &current) {
                let zip = info
                    .get("url")
                    .and_then(|v| v.as_str())
                    .unwrap_or(FALLBACK_ZIP_URL);
                {
                    let mut stored = url.lock().unwrap_or_else(PoisonError::into_inner);
                    stored.clear();
                    stored.push_str(zip);
                }
                *state.lock().unwrap_or_else(PoisonError::into_inner) = UpdateState::Available {
                    version: latest.trim_start_matches('v').to_owned(),
                };
            }
        });
    }

    /// Download and unpack the offered version, then hand over to the swap script. The window
    /// is told to close when the state becomes [`UpdateState::Restarting`].
    pub fn install(&self) {
        let version = {
            let mut st = self.state.lock().unwrap_or_else(PoisonError::into_inner);
            let UpdateState::Available { version } = &*st else {
                return;
            };
            let version = version.clone();
            *st = UpdateState::Downloading {
                version: version.clone(),
            };
            version
        };
        self.spawn("skyfall-update-install", move |state, url| {
            let zip_url = url.lock().unwrap_or_else(PoisonError::into_inner).clone();
            let outcome =
                download_and_stage(&zip_url).and_then(|(stage, src)| launch_swap(&stage, &src));
            *state.lock().unwrap_or_else(PoisonError::into_inner) = match outcome {
                Ok(()) => UpdateState::Restarting,
                Err(e) => UpdateState::Failed(format!("Update to {version} did not work: {e}")),
            };
        });
    }
}

/// Download the zip into `.toolchain\tmp\update` and unpack it; returns (stage, unpacked app).
fn download_and_stage(zip_url: &str) -> Result<(PathBuf, PathBuf), String> {
    let stage = root().join(".toolchain").join("tmp").join("update");
    if stage.exists() {
        std::fs::remove_dir_all(&stage)
            .map_err(|e| format!("could not clear the old download ({e})"))?;
    }
    std::fs::create_dir_all(&stage)
        .map_err(|e| format!("could not make a download folder ({e})"))?;
    let zip = stage.join("SkyFall-win-x64.zip");
    let zip_s = zip.to_string_lossy().into_owned();
    curl(&["--max-time", "1800", "-o", &zip_s, zip_url])
        .map_err(|e| format!("download failed ({e})"))?;
    let out = Command::new("tar.exe")
        .arg("-xf")
        .arg(&zip)
        .arg("-C")
        .arg(&stage)
        .stdin(Stdio::null())
        .creation_flags(CREATE_NO_WINDOW)
        .output()
        .map_err(|e| format!("could not unpack ({e})"))?;
    if !out.status.success() {
        return Err("the download could not be unpacked".into());
    }
    let _ = std::fs::remove_file(&zip);
    let src = stage.join("SkyFall");
    for needed in ["SkyFall.exe", "skyfall-daemon.exe", "VERSION"] {
        if !src.join(needed).is_file() {
            return Err(format!("the download is incomplete ({needed} missing)"));
        }
    }
    Ok((stage, src))
}

/// Start the swap script, detached so it outlives this app.
fn launch_swap(stage: &Path, src: &Path) -> Result<(), String> {
    let script = stage.join("apply_update.ps1");
    std::fs::write(&script, APPLY_SCRIPT)
        .map_err(|e| format!("could not write the update script ({e})"))?;
    Command::new("powershell.exe")
        .args([
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-WindowStyle",
            "Hidden",
            "-File",
        ])
        .arg(&script)
        .arg("-AppPid")
        .arg(std::process::id().to_string())
        .arg("-Src")
        .arg(src)
        .arg("-Dst")
        .arg(root())
        .arg("-Stage")
        .arg(stage)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .creation_flags(CREATE_NO_WINDOW | DETACHED_PROCESS)
        .spawn()
        .map_err(|e| format!("could not start the update ({e})"))?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::is_newer;

    #[test]
    fn versions_compare_by_number_not_text() {
        assert!(is_newer("0.1.10", "0.1.9"));
        assert!(is_newer("v0.2.0", "0.1.4"));
        assert!(!is_newer("0.1.4", "0.1.4"));
        assert!(!is_newer("0.1.3", "0.1.4"));
        assert!(!is_newer("", "0.1.4"));
    }
}
