//! `SkyFall` Windows 11 native systems daemon (`capture`, `input`, `uia`, `overlay`)
//! exposing an authenticated `127.0.0.1` length-prefixed `MessagePack` IPC server.

use std::future::Future;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{mpsc, Arc};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use rand::RngCore;
use serde::Deserialize;
use skyfall_capture::{virtual_screen_rect, CaptureSettings, FrameOptions, ScreenCapturer};
use skyfall_input::{enable_per_monitor_v2_dpi, InputActuator, SafetyHookMonitor, SafetyState};
use skyfall_overlay::OverlayWindow;
use skyfall_proto::{
    decode_body, encode_framed, AgentRunState, AuthAck, OcrWordBox, OverlayCommand, RectPx,
    SafetyInterrupt, UiaNode, UiaTreeSnapshot, WindowInfo, WindowOperation, WireMessage,
    MAX_WIRE_FRAME_BYTES, PROTOCOL_VERSION,
};
use skyfall_uia::{list_visible_windows, manage_window, top_level_windows_at, UiaInspector};
use thiserror::Error;
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::{TcpListener, TcpStream};
use tokio::sync::{broadcast, mpsc as tokio_mpsc, oneshot};
use tracing::{debug, error, info, warn};
use windows::Win32::UI::HiDpi::GetDpiForSystem;

#[derive(Debug, Error)]
enum DaemonError {
    #[error("i/o error: {0}")]
    Io(#[from] std::io::Error),
    #[error("config parse error: {0}")]
    Config(#[from] toml::de::Error),
    #[error("protocol error: {0}")]
    Proto(#[from] skyfall_proto::ProtoError),
    #[error("input error: {0}")]
    Input(#[from] skyfall_input::InputError),
    #[error("overlay error: {0}")]
    Overlay(#[from] skyfall_overlay::OverlayError),
    #[error("uia error: {0}")]
    Uia(#[from] skyfall_uia::UiaError),
    #[error("capture error: {0}")]
    Capture(#[from] skyfall_capture::CaptureError),
}

#[derive(Debug, Deserialize)]
struct RootConfig {
    ipc: IpcCfg,
    capture: CaptureCfg,
    safety: SafetyCfg,
    overlay: OverlayCfg,
    uia: UiaCfg,
}

#[derive(Debug, Deserialize)]
struct IpcCfg {
    host: String,
    port: u16,
    token_path: PathBuf,
}

#[derive(Debug, Deserialize)]
struct CaptureCfg {
    idle_fps: u32,
    jpeg_quality: u8,
    dirty_block_size: u32,
    dirty_luma_threshold: u8,
    dirty_ratio_gate: f32,
}

#[derive(Debug, Deserialize)]
struct SafetyCfg {
    mouse_takeover_deadzone_px: i32,
    double_escape_window_ms: u64,
}

#[derive(Debug, Deserialize)]
struct OverlayCfg {
    hud_enabled: bool,
    alpha: u8,
}

#[derive(Debug, Deserialize)]
struct UiaCfg {
    max_depth: usize,
    max_nodes: usize,
}

struct CliArgs {
    config_path: PathBuf,
    self_test: bool,
    port_override: Option<u16>,
    token_override: Option<PathBuf>,
    ready_file: Option<PathBuf>,
}

/// `config/skyfall.default.toml` in the SkyFall folder: `SKYFALL_HOME` when set, else the
/// nearest folder above the daemon's exe that holds it, else beside the exe.
fn default_config_path() -> PathBuf {
    let rel = Path::new("config").join("skyfall.default.toml");
    if let Some(home) = std::env::var_os("SKYFALL_HOME").filter(|v| !v.is_empty()) {
        return PathBuf::from(home).join(&rel);
    }
    let exe_dir = std::env::current_exe()
        .ok()
        .and_then(|exe| exe.parent().map(Path::to_path_buf))
        .unwrap_or_else(|| PathBuf::from("."));
    exe_dir
        .ancestors()
        .map(|dir| dir.join(&rel))
        .find(|candidate| candidate.is_file())
        .unwrap_or_else(|| exe_dir.join(&rel))
}

/// A path from the config: relative paths are under the SkyFall folder (the folder holding
/// `config/`), so the same config works wherever SkyFall is installed.
fn from_config_root(config_path: &Path, path: &Path) -> PathBuf {
    if path.is_absolute() {
        return path.to_path_buf();
    }
    config_path
        .parent()
        .and_then(Path::parent)
        .map_or_else(|| path.to_path_buf(), |root| root.join(path))
}

fn parse_cli_args() -> CliArgs {
    let mut args = std::env::args().skip(1);
    let mut config_path = default_config_path();
    let mut self_test = false;
    let mut port_override = None;
    let mut token_override = None;
    let mut ready_file = None;

    while let Some(arg) = args.next() {
        match arg.as_str() {
            "--self-test" => self_test = true,
            "--config" => {
                if let Some(p) = args.next() {
                    config_path = PathBuf::from(p);
                }
            }
            "--port" => {
                if let Some(p) = args.next() {
                    port_override = p.parse::<u16>().ok();
                }
            }
            "--token-path" => {
                if let Some(p) = args.next() {
                    token_override = Some(PathBuf::from(p));
                }
            }
            "--ready-file" => {
                if let Some(p) = args.next() {
                    ready_file = Some(PathBuf::from(p));
                }
            }
            _ => {}
        }
    }

    CliArgs {
        config_path,
        self_test,
        port_override,
        token_override,
        ready_file,
    }
}

fn load_config(path: &PathBuf) -> Result<RootConfig, DaemonError> {
    let text = std::fs::read_to_string(path)?;
    Ok(toml::from_str(&text)?)
}

fn generate_hex_token() -> String {
    let mut bytes = [0u8; 32];
    rand::thread_rng().fill_bytes(&mut bytes);
    let mut s = String::with_capacity(64);
    for b in bytes {
        use std::fmt::Write as _;
        let _ = write!(s, "{b:02x}");
    }
    s
}

fn constant_time_eq(a: &str, b: &str) -> bool {
    let ab = a.as_bytes();
    let bb = b.as_bytes();
    if ab.len() != bb.len() {
        return false;
    }
    let mut diff = 0u8;
    for (x, y) in ab.iter().zip(bb.iter()) {
        diff |= x ^ y;
    }
    diff == 0
}

fn system_dpi_scale() -> f32 {
    // SAFETY: `GetDpiForSystem` is a stateless Win32 DPI query.
    let dpi = unsafe { GetDpiForSystem() };
    if dpi == 0 {
        1.0
    } else {
        dpi as f32 / 96.0
    }
}

fn run_self_test(cfg: &RootConfig) -> Result<(), DaemonError> {
    enable_per_monitor_v2_dpi()?;
    let vscreen = virtual_screen_rect();
    let dpi_scale = system_dpi_scale();

    let mut capturer = ScreenCapturer::new(CaptureSettings {
        block_size: cfg.capture.dirty_block_size,
        luma_threshold: cfg.capture.dirty_luma_threshold,
        dirty_ratio_gate: cfg.capture.dirty_ratio_gate,
        jpeg_quality: cfg.capture.jpeg_quality,
    });
    let frame = capturer
        .capture_if_dirty(150, true)?
        .ok_or_else(|| DaemonError::Io(std::io::Error::other("self-test frame was empty")))?;

    let small = capturer
        .capture_with_options(
            150,
            true,
            FrameOptions {
                max_width: 960,
                include_cursor: false,
                front_hwnd: None,
            },
        )?
        .ok_or_else(|| DaemonError::Io(std::io::Error::other("self-test frame_ex was empty")))?;
    if small.width > 960 || small.width == 0 || small.height == 0 {
        return Err(DaemonError::Io(std::io::Error::other(format!(
            "self-test frame_ex has unexpected size {}x{}",
            small.width, small.height
        ))));
    }

    let inspector = UiaInspector::new()?;
    let uia_t0 = Instant::now();
    let uia_snap = inspector.snapshot(true, cfg.uia.max_depth, cfg.uia.max_nodes)?;
    let uia_ms = uia_t0.elapsed().as_millis();
    let hit = inspector.element_at_point(500.0, 500.0, vscreen)?;

    let overlay = OverlayWindow::spawn(cfg.overlay.hud_enabled, cfg.overlay.alpha)?;
    let excluded = overlay.is_capture_excluded();
    overlay.apply_command(OverlayCommand::UpdateHudStatus {
        state: AgentRunState::Idle,
        headline: "Self-Test Active".to_owned(),
        latency_ms: Some(1),
        tier_badge: Some("Free Tier".to_owned()),
    });
    std::thread::sleep(Duration::from_millis(120));
    drop(overlay);

    let safety = Arc::new(SafetyState::new(
        cfg.safety.mouse_takeover_deadzone_px,
        cfg.safety.double_escape_window_ms,
    ));
    let (monitor, _rx) = SafetyHookMonitor::start(safety)?;
    drop(monitor);

    println!(
        "SELFTEST_OK virtual_screen=({}, {}, {}x{}) dpi_scale={:.2} backend={:?} frame={}x{} ({} bytes) frame_ex={}x{} ({} bytes) uia_window=\"{}\" uia_nodes={} uia_ms={} hit_center=\"{}\" hit_hwnd={} wda_excluded={}",
        vscreen.x,
        vscreen.y,
        vscreen.width,
        vscreen.height,
        dpi_scale,
        capturer.backend(),
        frame.width,
        frame.height,
        frame.data.len(),
        small.width,
        small.height,
        small.data.len(),
        uia_snap.window_title,
        uia_snap.nodes.len(),
        uia_ms,
        hit.node
            .as_ref()
            .map_or_else(|| "-".to_owned(), |n| format!("{}:{}", n.control_type, n.name)),
        hit.root_owner_hwnd,
        excluded
    );
    if !excluded {
        return Err(DaemonError::Io(std::io::Error::other(
            "WDA_EXCLUDEFROMCAPTURE verification failed",
        )));
    }
    Ok(())
}

type FrameReply = oneshot::Sender<Result<Option<skyfall_proto::FramePacket>, String>>;

/// `(node, top_window_hwnd)` for a `RequestElementAtPoint` reply.
type PointReply = oneshot::Sender<Result<(Option<UiaNode>, u64), String>>;

enum WorkerCmd {
    RequestFrame {
        options: FrameOptions,
        reply: FrameReply,
    },
    ElementAtPoint {
        x_norm: f64,
        y_norm: f64,
        reply: PointReply,
    },
    RequestUia {
        foreground_only: bool,
        target_hwnd: Option<u64>,
        window_query: Option<String>,
        reply: oneshot::Sender<Result<UiaTreeSnapshot, String>>,
    },
    RequestWindows {
        reply: oneshot::Sender<Vec<WindowInfo>>,
    },
    RequestOcr {
        reply: oneshot::Sender<Result<(u32, Vec<OcrWordBox>), String>>,
    },
    RequestOcrRegion {
        region: RectPx,
        reply: oneshot::Sender<Result<(u32, Vec<OcrWordBox>), String>>,
    },
    ManageWindow {
        target_hwnd: Option<u64>,
        query: Option<String>,
        operation: WindowOperation,
        reply: oneshot::Sender<Result<WindowInfo, String>>,
    },
    Shutdown,
}

/// Which perception thread serves a command.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Lane {
    /// DXGI capture and OCR (owns the `ScreenCapturer`).
    Capture,
    /// UI Automation (owns the COM `UiaInspector`); can be slow on huge or hung providers.
    Uia,
    /// Plain Win32 window enumeration and window management; must never wait behind UIA.
    Windows,
}

impl WorkerCmd {
    const fn lane(&self) -> Option<Lane> {
        match self {
            Self::RequestFrame { .. } | Self::RequestOcr { .. } | Self::RequestOcrRegion { .. } => {
                Some(Lane::Capture)
            }
            Self::ElementAtPoint { .. } | Self::RequestUia { .. } => Some(Lane::Uia),
            Self::RequestWindows { .. } | Self::ManageWindow { .. } => Some(Lane::Windows),
            Self::Shutdown => None,
        }
    }
}

fn spawn_capture_lane(
    cap_settings: CaptureSettings,
) -> Result<(mpsc::Sender<WorkerCmd>, std::thread::JoinHandle<()>), DaemonError> {
    let (tx, rx) = mpsc::channel::<WorkerCmd>();
    let handle = std::thread::Builder::new()
        .name("skyfall-capture".into())
        .spawn(move || {
            let mut capturer = ScreenCapturer::new(cap_settings);
            // When overlay windows are made capturable (`SetCaptureVisible`), their rectangles are
            // flattened to grey so the brain and OCR never see the overlay.
            capturer.set_mask_provider(std::sync::Arc::new(
                skyfall_overlay::overlay_capture_mask_rects,
            ));
            while let Ok(cmd) = rx.recv() {
                match cmd {
                    WorkerCmd::RequestFrame { options, reply } => {
                        let res = capturer
                            .capture_with_options(50, true, options)
                            .map_err(|e| e.to_string());
                        let _ = reply.send(res);
                    }
                    WorkerCmd::RequestOcr { reply } => {
                        let res = capturer.recognize_screen_ocr().map_err(|e| e.to_string());
                        let _ = reply.send(res);
                    }
                    WorkerCmd::RequestOcrRegion { region, reply } => {
                        let res = capturer
                            .recognize_region_ocr(region)
                            .map_err(|e| e.to_string());
                        let _ = reply.send(res);
                    }
                    WorkerCmd::Shutdown => break,
                    other => warn!(lane = ?other.lane(), "capture thread got a foreign command"),
                }
            }
        })?;
    Ok((tx, handle))
}

fn spawn_uia_lane(
    max_depth: usize,
    max_nodes: usize,
) -> Result<(mpsc::Sender<WorkerCmd>, std::thread::JoinHandle<()>), DaemonError> {
    let (tx, rx) = mpsc::channel::<WorkerCmd>();
    let handle = std::thread::Builder::new()
        .name("skyfall-uia".into())
        .spawn(move || {
            let inspector = UiaInspector::new();
            while let Ok(cmd) = rx.recv() {
                match cmd {
                    WorkerCmd::ElementAtPoint {
                        x_norm,
                        y_norm,
                        reply,
                    } => {
                        let vscreen = virtual_screen_rect();
                        let res = match &inspector {
                            Ok(insp) => insp
                                .element_at_point(x_norm, y_norm, vscreen)
                                .map(|hit| (hit.node, hit.root_owner_hwnd))
                                .map_err(|e| e.to_string()),
                            Err(err) => Err(err.to_string()),
                        };
                        let _ = reply.send(res);
                    }
                    WorkerCmd::RequestUia {
                        foreground_only,
                        target_hwnd,
                        window_query,
                        reply,
                    } => {
                        let res = match &inspector {
                            Ok(insp) => insp
                                .snapshot_targeted(
                                    foreground_only,
                                    target_hwnd,
                                    window_query.as_deref(),
                                    max_depth,
                                    max_nodes,
                                )
                                .map_err(|e| e.to_string()),
                            Err(err) => Err(err.to_string()),
                        };
                        let _ = reply.send(res);
                    }
                    WorkerCmd::Shutdown => break,
                    other => warn!(lane = ?other.lane(), "UIA thread got a foreign command"),
                }
            }
        })?;
    Ok((tx, handle))
}

fn spawn_windows_lane(
) -> Result<(mpsc::Sender<WorkerCmd>, std::thread::JoinHandle<()>), DaemonError> {
    let (tx, rx) = mpsc::channel::<WorkerCmd>();
    let handle = std::thread::Builder::new()
        .name("skyfall-windows".into())
        .spawn(move || {
            while let Ok(cmd) = rx.recv() {
                match cmd {
                    WorkerCmd::RequestWindows { reply } => {
                        let _ = reply.send(list_visible_windows());
                    }
                    WorkerCmd::ManageWindow {
                        target_hwnd,
                        query,
                        operation,
                        reply,
                    } => {
                        let res = manage_window(target_hwnd, query.as_deref(), operation)
                            .map_err(|e| e.to_string());
                        let _ = reply.send(res);
                    }
                    WorkerCmd::Shutdown => break,
                    other => warn!(lane = ?other.lane(), "window thread got a foreign command"),
                }
            }
        })?;
    Ok((tx, handle))
}

/// Start the perception threads and a router in front of them.
///
/// Capture, UIA and window commands each get their own thread, so a slow accessibility walk
/// (`WhatsApp`'s `WebView2` tree, a window that is closing) never delays frames or window lists.
fn spawn_perception_worker(
    cfg: &RootConfig,
) -> Result<(mpsc::Sender<WorkerCmd>, std::thread::JoinHandle<()>), DaemonError> {
    let (tx, rx) = mpsc::channel::<WorkerCmd>();
    let cap_settings = CaptureSettings {
        block_size: cfg.capture.dirty_block_size,
        luma_threshold: cfg.capture.dirty_luma_threshold,
        dirty_ratio_gate: cfg.capture.dirty_ratio_gate,
        jpeg_quality: cfg.capture.jpeg_quality,
    };
    let max_depth = cfg.uia.max_depth;
    let max_nodes = cfg.uia.max_nodes;

    let (cap_tx, capture) = spawn_capture_lane(cap_settings)?;
    let (uia_tx, uia) = spawn_uia_lane(max_depth, max_nodes)?;
    let (win_tx, windows) = spawn_windows_lane()?;

    let router = std::thread::Builder::new()
        .name("skyfall-perception".into())
        .spawn(move || {
            while let Ok(cmd) = rx.recv() {
                let sent = match cmd.lane() {
                    Some(Lane::Capture) => cap_tx.send(cmd).is_ok(),
                    Some(Lane::Uia) => uia_tx.send(cmd).is_ok(),
                    Some(Lane::Windows) => win_tx.send(cmd).is_ok(),
                    None => break,
                };
                if !sent {
                    warn!("perception lane stopped; dropping request");
                }
            }
            for lane_tx in [&cap_tx, &uia_tx, &win_tx] {
                let _ = lane_tx.send(WorkerCmd::Shutdown);
            }
            let _ = capture.join();
            let _ = windows.join();
            // Not joined: a UIA call stuck in a hung provider must not block daemon shutdown.
            // The connection timeout normally ends it; otherwise process exit reclaims the thread.
            drop(uia);
        })?;

    Ok((tx, router))
}

async fn read_wire_message(stream: &mut TcpStream) -> Result<Option<WireMessage>, DaemonError> {
    let mut len_buf = [0u8; 4];
    match stream.read_exact(&mut len_buf).await {
        Ok(_) => {}
        Err(err) if err.kind() == std::io::ErrorKind::UnexpectedEof => return Ok(None),
        Err(err) => return Err(DaemonError::Io(err)),
    }
    let len = u32::from_be_bytes(len_buf) as usize;
    if len == 0 || len > MAX_WIRE_FRAME_BYTES {
        return Err(DaemonError::Proto(
            skyfall_proto::ProtoError::FrameTooLarge {
                size: len,
                max: MAX_WIRE_FRAME_BYTES,
            },
        ));
    }
    let mut body = vec![0u8; len];
    stream.read_exact(&mut body).await?;
    Ok(Some(decode_body(&body)?))
}

async fn write_wire_message(stream: &mut TcpStream, msg: &WireMessage) -> Result<(), DaemonError> {
    let framed = encode_framed(msg)?;
    stream.write_all(&framed).await?;
    Ok(())
}

fn handle_request_uia(
    request_id: u64,
    foreground_only: bool,
    target_hwnd: Option<u64>,
    window_query: Option<String>,
    worker_tx: &mpsc::Sender<WorkerCmd>,
    out_tx: &tokio_mpsc::Sender<WireMessage>,
) -> impl Future<Output = ()> + Send + 'static {
    let (rep_tx, rep_rx) = oneshot::channel();
    let sent = worker_tx
        .send(WorkerCmd::RequestUia {
            foreground_only,
            target_hwnd,
            window_query,
            reply: rep_tx,
        })
        .is_ok();
    let out_tx = out_tx.clone();
    async move {
        if !sent {
            return;
        }
        match rep_rx.await {
            Ok(Ok(mut snap)) => {
                snap.request_id = request_id;
                let _ = out_tx.send(WireMessage::UiaTreeSnapshot(snap)).await;
            }
            Ok(Err(err)) => {
                warn!(%err, "Perception worker UIA snapshot failed");
                let _ = out_tx
                    .send(WireMessage::UiaTreeSnapshot(UiaTreeSnapshot {
                        request_id,
                        timestamp_ms: 0,
                        window_title: format!("UIA error: {err}"),
                        process_id: 0,
                        nodes: Vec::new(),
                    }))
                    .await;
            }
            Err(_) => warn!("Perception worker dropped UIA reply channel"),
        }
    }
}

fn handle_manage_window(
    request_id: u64,
    target_hwnd: Option<u64>,
    query: Option<String>,
    operation: WindowOperation,
    worker_tx: &mpsc::Sender<WorkerCmd>,
    out_tx: &tokio_mpsc::Sender<WireMessage>,
) -> impl Future<Output = ()> + Send + 'static {
    let (rep_tx, rep_rx) = oneshot::channel();
    let sent = worker_tx
        .send(WorkerCmd::ManageWindow {
            target_hwnd,
            query,
            operation,
            reply: rep_tx,
        })
        .is_ok();
    let out_tx = out_tx.clone();
    async move {
        if !sent {
            return;
        }
        let reply = match rep_rx.await {
            Ok(Ok(win)) => WireMessage::WindowActionResult {
                request_id,
                ok: true,
                matched_window: Some(win),
                error: None,
            },
            Ok(Err(err)) => WireMessage::WindowActionResult {
                request_id,
                ok: false,
                matched_window: None,
                error: Some(err),
            },
            Err(_) => WireMessage::WindowActionResult {
                request_id,
                ok: false,
                matched_window: None,
                error: Some("perception worker channel dropped".to_owned()),
            },
        };
        let _ = out_tx.send(reply).await;
    }
}

fn handle_request_ocr(
    worker_tx: &mpsc::Sender<WorkerCmd>,
    out_tx: &tokio_mpsc::Sender<WireMessage>,
) -> impl Future<Output = ()> + Send + 'static {
    let (rep_tx, rep_rx) = oneshot::channel();
    let sent = worker_tx
        .send(WorkerCmd::RequestOcr { reply: rep_tx })
        .is_ok();
    let out_tx = out_tx.clone();
    async move {
        if !sent {
            return;
        }
        let timestamp_ms = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map_or(0, |d| u64::try_from(d.as_millis()).unwrap_or(u64::MAX));
        match rep_rx.await {
            Ok(Ok((elapsed_ms, words))) => {
                let _ = out_tx
                    .send(WireMessage::OcrSnapshot {
                        timestamp_ms,
                        elapsed_ms,
                        words,
                    })
                    .await;
            }
            Ok(Err(err)) => {
                warn!(%err, "WinRT hardware OCR failed");
                let _ = out_tx
                    .send(WireMessage::OcrSnapshot {
                        timestamp_ms,
                        elapsed_ms: 0,
                        words: Vec::new(),
                    })
                    .await;
            }
            Err(_) => warn!("Perception worker dropped OCR reply channel"),
        }
    }
}

fn handle_request_ocr_region(
    request_id: u64,
    region: RectPx,
    worker_tx: &mpsc::Sender<WorkerCmd>,
    out_tx: &tokio_mpsc::Sender<WireMessage>,
) -> impl Future<Output = ()> + Send + 'static {
    let (rep_tx, rep_rx) = oneshot::channel();
    let sent = worker_tx
        .send(WorkerCmd::RequestOcrRegion {
            region,
            reply: rep_tx,
        })
        .is_ok();
    let out_tx = out_tx.clone();
    async move {
        // Every request gets an answer (empty on failure), so the brain never waits it out.
        let (elapsed_ms, words) = if sent {
            match rep_rx.await {
                Ok(Ok(found)) => found,
                Ok(Err(err)) => {
                    warn!(%err, "WinRT region OCR failed");
                    (0, Vec::new())
                }
                Err(_) => (0, Vec::new()),
            }
        } else {
            (0, Vec::new())
        };
        let _ = out_tx
            .send(WireMessage::OcrRegionSnapshot {
                request_id,
                elapsed_ms,
                words,
            })
            .await;
    }
}

fn handle_request_frame(
    options: FrameOptions,
    worker_tx: &mpsc::Sender<WorkerCmd>,
    out_tx: &tokio_mpsc::Sender<WireMessage>,
) -> impl Future<Output = ()> + Send + 'static {
    let (rep_tx, rep_rx) = oneshot::channel();
    let sent = worker_tx
        .send(WorkerCmd::RequestFrame {
            options,
            reply: rep_tx,
        })
        .is_ok();
    let out_tx = out_tx.clone();
    async move {
        if !sent {
            return;
        }
        match rep_rx.await {
            Ok(Ok(Some(pkt))) => {
                let _ = out_tx.send(WireMessage::FramePacket(pkt)).await;
            }
            Ok(Ok(None)) => {}
            Ok(Err(err)) => warn!(%err, "Perception worker frame capture failed"),
            Err(_) => warn!("Perception worker dropped frame reply channel"),
        }
    }
}

/// Window-only hit test used when the UIA worker cannot answer (`node = None`).
async fn window_only_hit(x_norm: f64, y_norm: f64) -> u64 {
    let (px, py) = virtual_screen_rect().norm_to_px(x_norm, y_norm);
    tokio::task::spawn_blocking(move || top_level_windows_at(px, py).1)
        .await
        .unwrap_or(0)
}

fn handle_element_at_point(
    request_id: u64,
    x_norm: f64,
    y_norm: f64,
    worker_tx: &mpsc::Sender<WorkerCmd>,
    out_tx: &tokio_mpsc::Sender<WireMessage>,
) -> impl Future<Output = ()> + Send + 'static {
    let (rep_tx, rep_rx) = oneshot::channel();
    let sent = worker_tx
        .send(WorkerCmd::ElementAtPoint {
            x_norm,
            y_norm,
            reply: rep_tx,
        })
        .is_ok();
    let out_tx = out_tx.clone();
    async move {
        let (node, top_window_hwnd) = if sent {
            match rep_rx.await {
                Ok(Ok(hit)) => hit,
                Ok(Err(err)) => {
                    warn!(%err, "UIA element_at_point failed; replying with window hit only");
                    (None, window_only_hit(x_norm, y_norm).await)
                }
                Err(_) => {
                    warn!("Perception worker dropped element_at_point reply channel");
                    (None, window_only_hit(x_norm, y_norm).await)
                }
            }
        } else {
            (None, window_only_hit(x_norm, y_norm).await)
        };
        // Always answer: the client awaits this `request_id` and would otherwise time out.
        let _ = out_tx
            .send(WireMessage::ElementAtPoint {
                request_id,
                node,
                top_window_hwnd,
            })
            .await;
    }
}

fn handle_request_window_list(
    worker_tx: &mpsc::Sender<WorkerCmd>,
    out_tx: &tokio_mpsc::Sender<WireMessage>,
) -> impl Future<Output = ()> + Send + 'static {
    let (rep_tx, rep_rx) = oneshot::channel();
    let sent = worker_tx
        .send(WorkerCmd::RequestWindows { reply: rep_tx })
        .is_ok();
    let out_tx = out_tx.clone();
    async move {
        if !sent {
            return;
        }
        if let Ok(windows) = rep_rx.await {
            let timestamp_ms = SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .map_or(0, |d| u64::try_from(d.as_millis()).unwrap_or(u64::MAX));
            let _ = out_tx
                .send(WireMessage::WindowListSnapshot {
                    timestamp_ms,
                    windows,
                })
                .await;
        }
    }
}

/// Queue a perception request on its lane at once (in arrival order) and await the reply on its
/// own task, so a slow accessibility walk never holds up frames, window lists or input.
fn spawn_perception_request(
    msg: WireMessage,
    worker_tx: &mpsc::Sender<WorkerCmd>,
    out_tx: &tokio_mpsc::Sender<WireMessage>,
) {
    match msg {
        WireMessage::RequestFrame => {
            tokio::spawn(handle_request_frame(
                FrameOptions::NATIVE_WITH_CURSOR,
                worker_tx,
                out_tx,
            ));
        }
        WireMessage::RequestFrameEx {
            max_width,
            include_cursor,
            front_hwnd,
        } => {
            let options = FrameOptions {
                max_width,
                include_cursor,
                front_hwnd,
            };
            tokio::spawn(handle_request_frame(options, worker_tx, out_tx));
        }
        WireMessage::RequestElementAtPoint {
            request_id,
            x_norm,
            y_norm,
        } => {
            tokio::spawn(handle_element_at_point(
                request_id, x_norm, y_norm, worker_tx, out_tx,
            ));
        }
        WireMessage::RequestUiaSnapshot {
            request_id,
            foreground_only,
            target_hwnd,
            window_query,
        } => {
            tokio::spawn(handle_request_uia(
                request_id,
                foreground_only,
                target_hwnd,
                window_query,
                worker_tx,
                out_tx,
            ));
        }
        WireMessage::RequestWindowList => {
            tokio::spawn(handle_request_window_list(worker_tx, out_tx));
        }
        WireMessage::RequestOcrSnapshot => {
            tokio::spawn(handle_request_ocr(worker_tx, out_tx));
        }
        WireMessage::RequestOcrRegion { request_id, region } => {
            tokio::spawn(handle_request_ocr_region(
                request_id, region, worker_tx, out_tx,
            ));
        }
        WireMessage::ManageWindow {
            request_id,
            target_hwnd,
            query,
            operation,
        } => {
            tokio::spawn(handle_manage_window(
                request_id,
                target_hwnd,
                query,
                operation,
                worker_tx,
                out_tx,
            ));
        }
        other => warn!(?other, "not a perception request"),
    }
}

async fn dispatch_client_message(
    msg: WireMessage,
    worker_tx: &mpsc::Sender<WorkerCmd>,
    overlay: &Arc<OverlayWindow>,
    actuator: &Arc<InputActuator>,
    safety_state: &Arc<SafetyState>,
    out_tx: &tokio_mpsc::Sender<WireMessage>,
) {
    match msg {
        WireMessage::Ping { timestamp_ms } => {
            let _ = out_tx.send(WireMessage::Pong { timestamp_ms }).await;
        }
        msg @ (WireMessage::RequestFrame
        | WireMessage::RequestFrameEx { .. }
        | WireMessage::RequestElementAtPoint { .. }
        | WireMessage::RequestUiaSnapshot { .. }
        | WireMessage::RequestWindowList
        | WireMessage::RequestOcrSnapshot
        | WireMessage::RequestOcrRegion { .. }
        | WireMessage::ManageWindow { .. }) => spawn_perception_request(msg, worker_tx, out_tx),
        WireMessage::OverlayCommand(cmd) => {
            overlay.apply_command(cmd);
        }
        WireMessage::ExecuteInput { request_id, action } => {
            let driver = Arc::clone(actuator);
            let panel = Arc::clone(overlay);
            let generation = safety_state.generation();
            let out = out_tx.clone();
            tokio::task::spawn_blocking(move || {
                let res = driver.execute_checked(&action, generation, || {
                    panel
                        .guard_input(&action)
                        .map_err(skyfall_input::InputError::Blocked)
                });
                let reply = match res {
                    Ok(()) => WireMessage::InputResult {
                        request_id,
                        ok: true,
                        error: None,
                    },
                    Err(err) => WireMessage::InputResult {
                        request_id,
                        ok: false,
                        error: Some(err.to_string()),
                    },
                };
                let _ = out.blocking_send(reply);
            });
        }
        WireMessage::SafetyInterrupt(SafetyInterrupt::ResumeSession) => {
            safety_state.clear_human_pause();
        }
        WireMessage::SetActionSpeed { multiplier } => {
            actuator.set_speed_multiplier(multiplier);
            debug!(multiplier, "action speed multiplier updated");
        }
        _ => {}
    }
}

async fn authenticate_client(stream: &mut TcpStream, expected_token: &str) -> bool {
    let hello = match read_wire_message(stream).await {
        Ok(Some(WireMessage::AuthHello(h))) => h,
        Ok(Some(_)) => {
            let _ = write_wire_message(
                stream,
                &WireMessage::AuthAck(AuthAck {
                    accepted: false,
                    session_id: String::new(),
                    virtual_screen: virtual_screen_rect(),
                    dpi_scale: system_dpi_scale(),
                    error: Some("expected AuthHello first".to_owned()),
                }),
            )
            .await;
            return false;
        }
        Ok(None) | Err(_) => return false,
    };

    if hello.protocol_version != PROTOCOL_VERSION || !constant_time_eq(&hello.token, expected_token)
    {
        let _ = write_wire_message(
            stream,
            &WireMessage::AuthAck(AuthAck {
                accepted: false,
                session_id: String::new(),
                virtual_screen: virtual_screen_rect(),
                dpi_scale: system_dpi_scale(),
                error: Some("invalid protocol version or auth token".to_owned()),
            }),
        )
        .await;
        return false;
    }

    let session_suffix = &generate_hex_token()[..12];
    let ack = WireMessage::AuthAck(AuthAck {
        accepted: true,
        session_id: format!("skyfall-{session_suffix}"),
        virtual_screen: virtual_screen_rect(),
        dpi_scale: system_dpi_scale(),
        error: None,
    });
    write_wire_message(stream, &ack).await.is_ok()
}

async fn relay_to_client(
    mut source: broadcast::Receiver<SafetyInterrupt>,
    out: tokio_mpsc::Sender<WireMessage>,
) {
    loop {
        let event = match source.recv().await {
            Ok(ev) => ev,
            Err(broadcast::error::RecvError::Lagged(skipped)) => {
                warn!(skipped, "Client lagged behind interrupt stream");
                continue;
            }
            Err(broadcast::error::RecvError::Closed) => break,
        };
        if out.send(WireMessage::SafetyInterrupt(event)).await.is_err() {
            break;
        }
    }
}

async fn handle_client(
    mut stream: TcpStream,
    expected_token: Arc<String>,
    worker_tx: mpsc::Sender<WorkerCmd>,
    overlay: Arc<OverlayWindow>,
    actuator: Arc<InputActuator>,
    safety_state: Arc<SafetyState>,
    interrupt_rx: broadcast::Receiver<SafetyInterrupt>,
) {
    if !authenticate_client(&mut stream, &expected_token).await {
        return;
    }

    let (mut reader, mut writer) = stream.into_split();
    let (out_tx, mut out_rx) = tokio_mpsc::channel::<WireMessage>(64);

    let writer_task = tokio::spawn(async move {
        while let Some(msg) = out_rx.recv().await {
            if let Ok(framed) = encode_framed(&msg) {
                if writer.write_all(&framed).await.is_err() {
                    break;
                }
            }
        }
    });

    let interrupt_task = tokio::spawn(relay_to_client(interrupt_rx, out_tx.clone()));
    let mut watch = None;

    loop {
        let mut len_buf = [0u8; 4];
        if reader.read_exact(&mut len_buf).await.is_err() {
            break;
        }
        let len = u32::from_be_bytes(len_buf) as usize;
        if len == 0 || len > MAX_WIRE_FRAME_BYTES {
            break;
        }
        let mut body = vec![0u8; len];
        if reader.read_exact(&mut body).await.is_err() {
            break;
        }
        match decode_body(&body) {
            Ok(WireMessage::SetTakeoverWatch { active }) => {
                if active && watch.is_none() {
                    watch = Some(safety_state.watch_takeover());
                } else if !active {
                    watch = None;
                }
            }
            Ok(msg) => {
                dispatch_client_message(
                    msg,
                    &worker_tx,
                    &overlay,
                    &actuator,
                    &safety_state,
                    &out_tx,
                )
                .await;
            }
            Err(err) => {
                warn!(?err, "Client sent malformed WireMessage");
                break;
            }
        }
    }

    // An authenticated controller disappeared. Invalidate its in-flight and queued input.
    safety_state.stop();
    safety_state.release_held_buttons();
    drop(watch);
    drop(out_tx);
    interrupt_task.abort();
    let _ = writer_task.await;
}

/// Forward every [`SafetyInterrupt`] from a std `mpsc` source (low-level hooks, the overlay
/// panel's event sink, ...) to all connected clients via `interrupt_bcast`, mirroring
/// hook-originated state onto the HUD. Each source gets its own named relay thread; the thread
/// exits when `shutdown_flag` is set or the sender side is dropped.
fn spawn_interrupt_relay(
    thread_name: &str,
    source_rx: mpsc::Receiver<SafetyInterrupt>,
    safety: Arc<SafetyState>,
    shutdown_flag: Arc<AtomicBool>,
    interrupt_bcast: broadcast::Sender<SafetyInterrupt>,
    overlay: Arc<OverlayWindow>,
) -> Result<std::thread::JoinHandle<()>, DaemonError> {
    let handle = std::thread::Builder::new()
        .name(thread_name.to_owned())
        .spawn(move || {
            while !shutdown_flag.load(Ordering::Relaxed) {
                match source_rx.recv_timeout(Duration::from_millis(100)) {
                    Ok(ev) => {
                        match &ev {
                            SafetyInterrupt::PanelStop => safety.stop(),
                            SafetyInterrupt::HumanMouseTakeover { .. } => {
                                overlay.apply_command(OverlayCommand::UpdateHudStatus {
                                    state: AgentRunState::PausedByHuman,
                                    headline: "Paused (Mouse Takeover)".to_owned(),
                                    latency_ms: None,
                                    tier_badge: None,
                                });
                            }
                            SafetyInterrupt::DoubleEscapeKill => {
                                overlay.apply_command(OverlayCommand::UpdateHudStatus {
                                    state: AgentRunState::EmergencyKilled,
                                    headline: "Killed (Esc x2)".to_owned(),
                                    latency_ms: None,
                                    tier_badge: None,
                                });
                            }
                            _ => {}
                        }
                        if matches!(
                            ev,
                            SafetyInterrupt::HotkeyToggle
                                | SafetyInterrupt::PanelStop
                                | SafetyInterrupt::HumanMouseTakeover { .. }
                                | SafetyInterrupt::DoubleEscapeKill
                        ) {
                            safety.release_held_buttons();
                        }
                        let _ = interrupt_bcast.send(ev);
                    }
                    Err(mpsc::RecvTimeoutError::Timeout) => {}
                    Err(mpsc::RecvTimeoutError::Disconnected) => break,
                }
            }
        })?;
    Ok(handle)
}

async fn run_daemon(cfg: RootConfig, cli: CliArgs) -> Result<(), DaemonError> {
    enable_per_monitor_v2_dpi()?;
    if cfg.ipc.host != "127.0.0.1" && cfg.ipc.host != "localhost" {
        return Err(DaemonError::Io(std::io::Error::new(
            std::io::ErrorKind::PermissionDenied,
            format!("IPC host must be loopback-only, got '{}'", cfg.ipc.host),
        )));
    }

    let port = cli.port_override.unwrap_or(cfg.ipc.port);
    let token_path = cli
        .token_override
        .unwrap_or_else(|| from_config_root(&cli.config_path, &cfg.ipc.token_path));
    if let Some(parent) = token_path.parent() {
        std::fs::create_dir_all(parent)?;
    }

    let token = Arc::new(generate_hex_token());
    std::fs::write(&token_path, token.as_bytes())?;

    let safety = Arc::new(SafetyState::new(
        cfg.safety.mouse_takeover_deadzone_px,
        cfg.safety.double_escape_window_ms,
    ));
    let (_hook_monitor, hook_rx) = SafetyHookMonitor::start(Arc::clone(&safety))?;
    let overlay = Arc::new(OverlayWindow::spawn(
        cfg.overlay.hud_enabled,
        cfg.overlay.alpha,
    )?);
    let actuator = Arc::new(InputActuator::new(Arc::clone(&safety)));
    let (worker_tx, worker_handle) = spawn_perception_worker(&cfg)?;

    let (interrupt_tx, _) = broadcast::channel::<SafetyInterrupt>(64);
    let shutdown_flag = Arc::new(AtomicBool::new(false));
    // Every interrupt source is relayed by its own thread into `interrupt_tx`; an additional
    // `mpsc::Receiver<SafetyInterrupt>` (e.g. the overlay panel event sink) is forwarded to
    // clients by pushing one more `spawn_interrupt_relay(..)` handle onto `relay_handles`.
    let mut relay_handles = vec![spawn_interrupt_relay(
        "skyfall-hook-relay",
        hook_rx,
        Arc::clone(&safety),
        Arc::clone(&shutdown_flag),
        interrupt_tx.clone(),
        Arc::clone(&overlay),
    )?];
    // Overlay panel events (Stop / typed text / Clear marks) reach clients exactly like hook
    // interrupts. The relay's HUD mirroring ignores panel variants.
    let (panel_tx, panel_rx) = mpsc::channel::<SafetyInterrupt>();
    overlay.set_event_sink(panel_tx);
    relay_handles.push(spawn_interrupt_relay(
        "skyfall-panel-relay",
        panel_rx,
        Arc::clone(&safety),
        Arc::clone(&shutdown_flag),
        interrupt_tx.clone(),
        Arc::clone(&overlay),
    )?);

    let bind_addr = format!("{}:{port}", cfg.ipc.host);
    let listener = TcpListener::bind(&bind_addr).await?;
    let local_port = listener.local_addr()?.port();
    info!(
        addr = %bind_addr,
        idle_fps = cfg.capture.idle_fps,
        token_path = %token_path.display(),
        "SkyFall daemon listening"
    );
    if let Some(ready_path) = &cli.ready_file {
        std::fs::write(ready_path, format!("{local_port}\n"))?;
    }

    let _startup = Instant::now();
    loop {
        tokio::select! {
            _ = tokio::signal::ctrl_c() => {
                info!("Ctrl-C received; shutting down SkyFall daemon");
                break;
            }
            accept_res = listener.accept() => {
                match accept_res {
                    Ok((stream, _peer)) => {
                        let tok = Arc::clone(&token);
                        let wtx = worker_tx.clone();
                        let ov = Arc::clone(&overlay);
                        let drv = Arc::clone(&actuator);
                        let saf = Arc::clone(&safety);
                        let irx = interrupt_tx.subscribe();
                        tokio::spawn(async move {
                            handle_client(stream, tok, wtx, ov, drv, saf, irx).await;
                        });
                    }
                    Err(err) => error!(?err, "TCP accept failed"),
                }
            }
        }
    }

    shutdown_flag.store(true, Ordering::SeqCst);
    let _ = worker_tx.send(WorkerCmd::Shutdown);
    for handle in relay_handles.drain(..) {
        let _ = handle.join();
    }
    let _ = worker_handle.join();
    Ok(())
}

#[tokio::test]
async fn lagged_clients_continue_receiving_safety_events() {
    let (tx, source) = broadcast::channel(1);
    let (out, mut rx) = tokio_mpsc::channel(1);
    tx.send(SafetyInterrupt::HotkeyToggle).expect("subscribed");
    tx.send(SafetyInterrupt::DoubleEscapeKill)
        .expect("subscribed");
    drop(tx);
    relay_to_client(source, out).await;
    assert_eq!(
        rx.recv().await,
        Some(WireMessage::SafetyInterrupt(
            SafetyInterrupt::DoubleEscapeKill
        ))
    );
}

#[tokio::main]
async fn main() -> Result<(), Box<dyn std::error::Error>> {
    tracing_subscriber::fmt()
        .with_env_filter(
            tracing_subscriber::EnvFilter::try_from_default_env()
                .unwrap_or_else(|_| tracing_subscriber::EnvFilter::new("info")),
        )
        .init();

    let cli = parse_cli_args();
    let cfg = load_config(&cli.config_path)?;

    if cli.self_test {
        run_self_test(&cfg)?;
        return Ok(());
    }

    run_daemon(cfg, cli).await?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::{Lane, WorkerCmd};
    use skyfall_proto::WindowOperation;
    use tokio::sync::oneshot;

    #[test]
    fn window_commands_never_share_the_uia_thread() {
        let (windows_tx, _windows_rx) = oneshot::channel();
        let (manage_tx, _manage_rx) = oneshot::channel();
        let (point_tx, _point_rx) = oneshot::channel();
        let (ocr_tx, _ocr_rx) = oneshot::channel();
        let windows = WorkerCmd::RequestWindows { reply: windows_tx };
        let manage = WorkerCmd::ManageWindow {
            target_hwnd: None,
            query: None,
            operation: WindowOperation::Minimize,
            reply: manage_tx,
        };
        let point = WorkerCmd::ElementAtPoint {
            x_norm: 1.0,
            y_norm: 1.0,
            reply: point_tx,
        };
        let ocr = WorkerCmd::RequestOcr { reply: ocr_tx };
        assert_eq!(windows.lane(), Some(Lane::Windows));
        assert_eq!(manage.lane(), Some(Lane::Windows));
        assert_eq!(point.lane(), Some(Lane::Uia));
        assert_eq!(ocr.lane(), Some(Lane::Capture));
        assert_eq!(WorkerCmd::Shutdown.lane(), None);
    }
}
