//! The handful of settings the window exposes, read from the defaults plus the user's file
//! and written back as the user's file only (`config/skyfall.user.toml`).
//!
//! Only keys the user changed are written, so later changes to the defaults still apply.

use std::path::{Path, PathBuf};
use std::sync::OnceLock;

use toml::{Table, Value};

/// SkyFall's install root. Everything the app reads or writes lives under it.
///
/// `SKYFALL_HOME` when set; otherwise the nearest folder above `SkyFall.exe` that holds
/// `config/skyfall.default.toml` (the exe may sit in the root or in `target/release`);
/// otherwise the exe's own folder. No drive letter is assumed.
pub fn root() -> &'static Path {
    static ROOT: OnceLock<PathBuf> = OnceLock::new();
    ROOT.get_or_init(find_root)
}

fn find_root() -> PathBuf {
    if let Some(home) = std::env::var_os("SKYFALL_HOME").filter(|v| !v.is_empty()) {
        return PathBuf::from(home);
    }
    let exe_dir = std::env::current_exe()
        .ok()
        .and_then(|exe| exe.parent().map(Path::to_path_buf))
        .unwrap_or_else(|| PathBuf::from("."));
    root_above(&exe_dir).unwrap_or(exe_dir)
}

/// The nearest folder at or above `start` that holds `config/skyfall.default.toml`.
/// The Python that runs SkyFall's brain: the portable runtime shipped in the download
/// (`runtime\python.exe`), else the developer checkout's `.venv`.
#[must_use]
pub fn python_exe() -> PathBuf {
    let bundled = root().join("runtime").join("python.exe");
    if bundled.is_file() {
        bundled
    } else {
        root().join(".venv").join("Scripts").join("python.exe")
    }
}

/// True when running from the downloadable package (a portable Python next to the app).
#[must_use]
pub fn is_packaged() -> bool {
    root().join("runtime").join("python.exe").is_file()
}

/// Point a Python child at SkyFall's sources: the package's portable runtime has no
/// virtual environment, so it finds `skyfall_brain` through `PYTHONPATH`.
pub fn apply_python_env(cmd: &mut std::process::Command) {
    if is_packaged() {
        cmd.env("PYTHONPATH", root().join("python"))
            .env("PYTHONNOUSERSITE", "1");
    } else {
        cmd.env("VIRTUAL_ENV", root().join(".venv"));
    }
}

pub fn root_above(start: &Path) -> Option<PathBuf> {
    start
        .ancestors()
        .find(|dir| dir.join("config").join("skyfall.default.toml").is_file())
        .map(Path::to_path_buf)
}

/// Errors reading or writing settings.
#[derive(Debug, thiserror::Error)]
pub enum SettingsError {
    /// File access failed.
    #[error("settings file: {0}")]
    Io(#[from] std::io::Error),
    /// The file is not valid TOML.
    #[error("settings file is not valid TOML: {0}")]
    Parse(#[from] toml::de::Error),
    /// Writing TOML failed.
    #[error("could not write settings: {0}")]
    Write(#[from] toml::ser::Error),
}

/// How send/delete-like actions are confirmed.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ConfirmMode {
    /// Proceed after a visible countdown the user can cancel.
    Countdown,
    /// Wait for "yes" or Ctrl+Space.
    Explicit,
}

impl ConfirmMode {
    const fn as_str(self) -> &'static str {
        match self {
            Self::Countdown => "countdown",
            Self::Explicit => "explicit",
        }
    }
}

/// Every setting the window shows (each is an independent on/off choice).
#[allow(clippy::struct_excessive_bools)]
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Settings {
    /// Speak replies aloud as well as showing them.
    pub voice_replies: bool,
    /// Microphone off: typed commands only.
    pub typed_only: bool,
    /// Countdown or explicit approval for risky actions.
    pub confirm_mode: ConfirmMode,
    /// Countdown length in seconds (2..=10).
    pub countdown_s: u32,
    /// Watch only: explain and point, never click or type.
    pub watch_only: bool,
    /// Notes and the capsule show up in screen recordings.
    pub visible_to_recorders: bool,
}

impl Default for Settings {
    fn default() -> Self {
        Self {
            voice_replies: false,
            typed_only: false,
            confirm_mode: ConfirmMode::Countdown,
            countdown_s: 4,
            watch_only: false,
            visible_to_recorders: false,
        }
    }
}

/// Where the settings live.
#[derive(Debug, Clone)]
pub struct SettingsFiles {
    /// Shipped defaults (never written).
    pub defaults: PathBuf,
    /// The user's changes.
    pub user: PathBuf,
}

impl SettingsFiles {
    /// The standard locations under [`ROOT`].
    #[must_use]
    pub fn standard() -> Self {
        let config = root().join("config");
        Self {
            defaults: config.join("skyfall.default.toml"),
            user: config.join("skyfall.user.toml"),
        }
    }
}

fn read_table(path: &Path) -> Result<Table, SettingsError> {
    if !path.exists() {
        return Ok(Table::new());
    }
    Ok(std::fs::read_to_string(path)?.parse::<Table>()?)
}

fn lookup<'a>(tables: &'a [&'a Table], section: &str, key: &str) -> Option<&'a Value> {
    tables.iter().find_map(|t| {
        t.get(section)
            .and_then(Value::as_table)
            .and_then(|s| s.get(key))
    })
}

fn as_bool(v: Option<&Value>, fallback: bool) -> bool {
    v.and_then(Value::as_bool).unwrap_or(fallback)
}

/// Load the effective settings: the user's file wins over the defaults.
///
/// # Errors
/// Returns an error when a file exists but cannot be read or parsed.
pub fn load(files: &SettingsFiles) -> Result<Settings, SettingsError> {
    let user = read_table(&files.user)?;
    let defaults = read_table(&files.defaults)?;
    let tables = [&user, &defaults];
    let base = Settings::default();
    let confirm_mode = match lookup(&tables, "safety", "confirm_mode").and_then(Value::as_str) {
        Some("explicit") => ConfirmMode::Explicit,
        _ => ConfirmMode::Countdown,
    };
    let countdown_s = lookup(&tables, "safety", "confirm_countdown_s")
        .and_then(Value::as_integer)
        .and_then(|n| u32::try_from(n).ok())
        .unwrap_or(base.countdown_s)
        .clamp(2, 10);
    Ok(Settings {
        voice_replies: as_bool(
            lookup(&tables, "voice", "voice_replies"),
            base.voice_replies,
        ),
        typed_only: as_bool(lookup(&tables, "voice", "typed_only"), base.typed_only),
        confirm_mode,
        countdown_s,
        watch_only: as_bool(lookup(&tables, "safety", "guidance_only"), base.watch_only),
        visible_to_recorders: as_bool(
            lookup(&tables, "overlay", "capture_visible"),
            base.visible_to_recorders,
        ),
    })
}

fn set(table: &mut Table, section: &str, key: &str, value: Value) {
    let entry = table
        .entry(section.to_owned())
        .or_insert_with(|| Value::Table(Table::new()));
    if let Value::Table(sec) = entry {
        sec.insert(key.to_owned(), value);
    }
}

/// Write `settings` as the user's file, keeping only values that differ from the defaults
/// (and any other keys the user file already had).
///
/// # Errors
/// Returns an error when the files cannot be read or the user file cannot be written.
pub fn save(files: &SettingsFiles, settings: &Settings) -> Result<(), SettingsError> {
    let defaults = read_table(&files.defaults)?;
    let mut user = read_table(&files.user)?;
    let entries: [(&str, &str, Value); 6] = [
        (
            "voice",
            "voice_replies",
            Value::Boolean(settings.voice_replies),
        ),
        ("voice", "typed_only", Value::Boolean(settings.typed_only)),
        (
            "safety",
            "confirm_mode",
            Value::String(settings.confirm_mode.as_str().to_owned()),
        ),
        (
            "safety",
            "confirm_countdown_s",
            Value::Integer(i64::from(settings.countdown_s)),
        ),
        (
            "safety",
            "guidance_only",
            Value::Boolean(settings.watch_only),
        ),
        (
            "overlay",
            "capture_visible",
            Value::Boolean(settings.visible_to_recorders),
        ),
    ];
    for (section, key, value) in entries {
        let default = defaults
            .get(section)
            .and_then(Value::as_table)
            .and_then(|s| s.get(key));
        if default == Some(&value) {
            if let Some(Value::Table(sec)) = user.get_mut(section) {
                sec.remove(key);
            }
        } else {
            set(&mut user, section, key, value);
        }
    }
    user.retain(|_, v| !matches!(v, Value::Table(t) if t.is_empty()));
    let header = "# Settings changed in the SkyFall app. Only changed values are kept here;\n\
                  # everything else comes from skyfall.default.toml.\n\n";
    std::fs::write(&files.user, format!("{header}{}", toml::to_string(&user)?))?;
    Ok(())
}

/// Preferences that belong to the app itself, not to the agent (`config/skyfall.app.toml`).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub struct AppPrefs {
    /// Arm voice and screen sharing as soon as SkyFall starts.
    pub listen_on_start: bool,
}

/// Where [`AppPrefs`] live.
#[must_use]
pub fn prefs_path() -> PathBuf {
    root().join("config").join("skyfall.app.toml")
}

/// Load app preferences; a missing or unreadable file gives the defaults.
#[must_use]
pub fn load_prefs(path: &Path) -> AppPrefs {
    let table = read_table(path).unwrap_or_default();
    AppPrefs {
        listen_on_start: table
            .get("listen_on_start")
            .and_then(Value::as_bool)
            .unwrap_or(false),
    }
}

/// Save app preferences.
///
/// # Errors
/// Returns an error when the file cannot be written.
pub fn save_prefs(path: &Path, prefs: AppPrefs) -> Result<(), SettingsError> {
    let mut table = Table::new();
    table.insert(
        "listen_on_start".into(),
        Value::Boolean(prefs.listen_on_start),
    );
    std::fs::write(
        path,
        format!("# SkyFall app preferences.\n\n{}", toml::to_string(&table)?),
    )?;
    Ok(())
}

/// The last four characters of the saved Gemini key, or `None` when no key is saved.
/// The key itself never leaves this function.
#[must_use]
pub fn saved_key_tail(env_file: &Path) -> Option<String> {
    let text = std::fs::read_to_string(env_file).ok()?;
    text.lines().find_map(|line| {
        let value = line.trim().strip_prefix("GEMINI_API_KEY=")?;
        let value = value.trim().trim_matches(|c| c == '"' || c == '\'');
        if value.chars().count() < 8 {
            return None;
        }
        let tail: String = value
            .chars()
            .rev()
            .take(4)
            .collect::<Vec<_>>()
            .into_iter()
            .rev()
            .collect();
        Some(tail)
    })
}

/// The `.env` file that holds the Gemini key.
#[must_use]
pub fn env_file() -> PathBuf {
    root().join(".env")
}

#[cfg(test)]
mod tests {
    use super::{
        load, load_prefs, save, save_prefs, saved_key_tail, AppPrefs, ConfirmMode, Settings,
        SettingsFiles,
    };

    fn files(tag: &str) -> SettingsFiles {
        let dir = super::root()
            .join(".toolchain")
            .join("tmp")
            .join(format!("app-settings-{tag}-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        std::fs::write(
            dir.join("d.toml"),
            "[voice]\nvoice_replies = false\ntyped_only = false\nendpoint_ms = 400\n\
             [safety]\nconfirm_mode = \"countdown\"\nconfirm_countdown_s = 4\nguidance_only = false\n\
             [overlay]\ncapture_visible = false\n",
        )
        .unwrap();
        let _ = std::fs::remove_file(dir.join("u.toml"));
        SettingsFiles {
            defaults: dir.join("d.toml"),
            user: dir.join("u.toml"),
        }
    }

    #[test]
    fn defaults_load_without_a_user_file() {
        let f = files("defaults");
        assert_eq!(load(&f).unwrap(), Settings::default());
    }

    #[test]
    fn only_changed_values_are_written_and_round_trip() {
        let f = files("roundtrip");
        let changed = Settings {
            confirm_mode: ConfirmMode::Explicit,
            countdown_s: 6,
            watch_only: true,
            ..Settings::default()
        };
        save(&f, &changed).unwrap();
        let text = std::fs::read_to_string(&f.user).unwrap();
        assert!(
            text.contains("confirm_mode = \"explicit\"") && text.contains("guidance_only = true")
        );
        assert!(!text.contains("voice_replies") && !text.contains("[overlay]"));
        assert_eq!(load(&f).unwrap(), changed);
        // Back to defaults: the user file keeps nothing.
        save(&f, &Settings::default()).unwrap();
        assert!(!std::fs::read_to_string(&f.user).unwrap().contains('='));
    }

    #[test]
    fn prefs_round_trip_and_key_tail_hides_the_key() {
        let f = files("prefs");
        let dir = f.user.parent().unwrap().to_path_buf();
        let path = dir.join("app.toml");
        assert_eq!(load_prefs(&path), AppPrefs::default());
        save_prefs(
            &path,
            AppPrefs {
                listen_on_start: true,
            },
        )
        .unwrap();
        assert!(load_prefs(&path).listen_on_start);

        let env = dir.join(".env");
        std::fs::write(
            &env,
            "OTHER=1\nGEMINI_API_KEY=\"AIzaFakeKeyForTests1234\"\n",
        )
        .unwrap();
        assert_eq!(saved_key_tail(&env).as_deref(), Some("1234"));
        std::fs::write(&env, "GEMINI_API_KEY=\n").unwrap();
        assert_eq!(saved_key_tail(&env), None);
        let _ = std::fs::remove_dir_all(dir);
    }
}
