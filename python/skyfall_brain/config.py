"""Configuration loader for SkyFall runtime settings."""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from skyfall_brain import paths

DEFAULT_CONFIG_PATH = paths.CONFIG / "skyfall.default.toml"
# Settings changed in the SkyFall app. Only the keys the user changed live here; they are
# layered over the defaults, so upgrades to the defaults still reach everything else.
USER_CONFIG_PATH = paths.CONFIG / "skyfall.user.toml"


class IpcConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    host: str = "127.0.0.1"
    port: int = Field(default=9477, ge=1024, le=65535)
    token_path: str = str(paths.TOKEN_FILE)
    max_frame_bytes: int = Field(default=8_388_608, ge=4096)

    @field_validator("token_path")
    @classmethod
    def _under_root(cls, value: str) -> str:
        return paths.under_root(value)


class CaptureConfig(BaseModel):
    """Capture settings.

    `idle_fps` / `burst_fps` drive the daemon's own capture cadence only (the Rust daemon still
    reads `idle_fps`). The Gemini Live video uplink is paced exclusively by `live_fps`, because
    the Live API accepts at most ~1 video frame per second.
    """

    model_config = ConfigDict(extra="forbid")
    idle_fps: int = Field(default=4, ge=1, le=60)
    burst_fps: int = Field(default=8, ge=1, le=60)
    live_fps: float = Field(default=1.0, ge=0.2, le=2.0)
    live_max_width: int = Field(default=960, ge=0, le=7680)
    # Accepted for legacy TOML files. Verification now uses target-specific readback.
    post_action_settle_ms: int = Field(default=0, ge=0, le=2000)
    jpeg_quality: int = Field(default=75, ge=20, le=100)
    dirty_block_size: int = Field(default=16, ge=4, le=64)
    dirty_luma_threshold: int = Field(default=12, ge=1, le=255)
    dirty_ratio_gate: float = Field(default=0.005, ge=0.0, le=1.0)


class SafetyConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    guidance_only: bool = False
    mouse_takeover_deadzone_px: int = Field(default=14, ge=1, le=200)
    double_escape_window_ms: int = Field(default=1000, ge=200, le=5000)
    hotkey_toggle: str = "Ctrl+Space"
    require_confirmation_patterns: list[str] = Field(default_factory=list)
    confirm_mode: Literal["countdown", "explicit"] = "countdown"
    confirm_countdown_s: float = Field(default=4.0, ge=0.0, le=30.0)


class OverlayConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    hud_enabled: bool = True
    default_ttl_ms: int = Field(default=3500, ge=100)
    alpha: int = Field(default=235, ge=30, le=255)
    # true: screen recorders and screen sharing see SkyFall's notes, marks and capsule.
    # SkyFall's own grounding and Live frames still exclude overlay pixels.
    capture_visible: bool = False
    # Fade delay for a finished reply note (ms).
    note_ttl_ms: int = Field(default=4500, ge=500, le=60_000)
    # SkyFall's own pointer: clicks borrow the real pointer for a few hundredths of a second and
    # put it straight back, while this drawn pointer glides to each target.
    agent_pointer: bool = True
    # How long the drawn pointer glides before the click lands (ms).
    agent_pointer_lead_ms: int = Field(default=120, ge=0, le=1000)


class VoiceConfig(BaseModel):
    """Voice output and mic echo gating (spec §3.8 / §4).

    `voice_replies` also sets the duplex engine's initial `playback_enabled`. While replies are
    spoken, `echo_gate` keeps the mic uplink closed during playback plus `echo_tail_ms` (and the
    output device latency) so the model never hears itself.
    """

    model_config = ConfigDict(extra="forbid")
    sites: dict[str, str] = Field(
        default_factory=lambda: {"youtube": "https://www.youtube.com/", "gmail": "https://mail.google.com/"}
    )
    local_previews: bool = False
    local_commands: bool = True
    """Run simple reversible commands (scroll, page, next/previous tab, zoom) as soon as the
    on-device recognizer hears them, without waiting for the cloud model."""
    endpoint_ms: int = Field(default=220, ge=120, le=1500)
    smart_turn: bool = True
    """End a spoken turn as soon as Smart Turn (on-device) hears a finished sentence, instead of
    waiting out `endpoint_ms` of silence. Needs `local_previews` and the downloaded model."""
    smart_turn_threshold: float = Field(default=0.7, ge=0.5, le=0.99)
    smart_turn_fallback_ms: int = Field(default=700, ge=200, le=2000)
    """Silence that still ends a turn Smart Turn judged unfinished (replaces `endpoint_ms`)."""
    typed_only: bool = False
    search_names: list[str] = Field(default_factory=list, max_length=100)
    voice_replies: bool = False
    echo_gate: bool = True
    echo_tail_ms: int = Field(default=320, ge=0, le=5000)
    speech_languages: list[str] = Field(default_factory=list, max_length=8)
    """BCP-47 hints for speech recognition (e.g. ["en-IN", "mr-IN"]). Empty: the languages set
    up in Windows (display languages and keyboard layouts) are used."""
    screen_actions: Literal["executor", "voice"] = "executor"
    """Who acts on screen content. "executor": the voice model listens and talks, and every
    click, typing or key press is done by the task agent, which sees the full screenshot and
    the numbered controls and checks each step's effect. "voice": the voice model also clicks
    and types itself (the earlier design)."""


class UiaConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    max_depth: int = Field(default=24, ge=1, le=64)
    max_nodes: int = Field(default=500, ge=10, le=2000)


class ModelsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    local_vram_budget_mb: int = Field(default=3500, ge=512, le=6000)
    live_stream_model: str = "gemini-4-live"
    # Asynchronous function calling (NON_BLOCKING tools + FunctionResponse.scheduling). Only enable
    # for Live models that support it: unsupported models close the socket with code 1007.
    live_async_tools: bool = False
    fast_gate_model: str = "gemini-4-hydrogen"
    task_models: list[str] = Field(
        default_factory=lambda: ["gemini-3.7-flash", "gemini-3.1-flash-lite", "gemini-3.5-flash"]
    )
    """Reasoning models for the task agent (multi-step goals), best first. They think."""
    task_thinking: str = "low"
    task_lane: Literal["gemini", "codex"] = "gemini"
    """"codex": the task agent thinks on the user's ChatGPT plan through their installed Codex
    CLI (`codex`, signed in by the user), falling back to `task_models` when it fails."""
    codex_model: str = ""
    """Model for the Codex lane; empty uses Codex's own default."""
    codex_effort: Literal["minimal", "low", "medium", "high"] = "low"
    fast_gate_fallback: str = "gemini-3.8-flash"
    deep_planner_model: str = "gemini-4-carbon"
    local_grounder_model: str = "GUI-Actor-3B-Q4_K_M"
    # Live video uplink resolution. "low" is about 4x cheaper per frame than "medium".
    live_media_resolution: Literal["low", "medium", "high"] = "low"
    # Sliding-window context compression: trim history to target once it reaches trigger.
    live_context_trigger_tokens: int = Field(default=24_000, ge=4_000, le=1_000_000)
    live_context_target_tokens: int = Field(default=12_000, ge=2_000, le=1_000_000)


class GroundingConfig(BaseModel):
    """Two-lane target resolution budgets (Phase 8)."""

    model_config = ConfigDict(extra="forbid")
    # Local lane: UIA + OCR scoped to the model's box hint.
    fast_budget_ms: int = Field(default=450, ge=100, le=3_000)
    # Cloud lane: grounding model on a full-resolution crop, with a visible "Looking" capsule.
    slow_budget_ms: int = Field(default=6_000, ge=1_000, le=20_000)
    # Box hint is expanded by this fraction of its size (and at least min_margin_norm) on each side.
    hint_margin_ratio: float = Field(default=0.6, ge=0.0, le=4.0)
    hint_min_margin_norm: float = Field(default=25.0, ge=0.0, le=500.0)
    # On-device click model (llama.cpp + a GUI grounding GGUF under .toolchain/models). It is
    # asked first for crops; the cloud joins after on_device_wait_ms or when it finds nothing.
    # It switches itself off on PCs where a warm lookup takes longer than on_device_max_ms.
    on_device: bool = True
    on_device_wait_ms: int = Field(default=1_300, ge=100, le=5_000)
    on_device_max_ms: int = Field(default=1_500, ge=200, le=20_000)


class ScriptSurfaceConfig(BaseModel):
    """An extra app SkyFall can drive by script (see `os_control.live_creative.ScriptSurface`)."""

    model_config = ConfigDict(extra="forbid")
    key: str
    label: str
    processes: list[str]
    kind: Literal["json_bridge", "com_javascript", "ae_script", "resolve_python"]
    language: str
    comment: str = "#"
    progid: str = ""
    method: str = "DoJavaScript"
    method_args: list[int | str] = Field(default_factory=list)
    port: int = Field(default=0, ge=0, le=65535)
    context_code: str = ""
    hints: str = ""
    shared_names: bool = True


class CreativeConfig(BaseModel):
    """Real-time work in creative apps (Blender, Adobe apps, Resolve, or any app by its UI)."""

    model_config = ConfigDict(extra="forbid")
    # Started together; the first that writes a usable step does the work. Fast first.
    fast_models: list[str] = Field(default_factory=lambda: ["gemini-3.1-flash-lite", "gemini-3.5-flash-lite"])
    # Look at the result and stream fix-ups; also used when the fast models are out of quota.
    strong_models: list[str] = Field(
        default_factory=lambda: [
            "gemini-3.5-flash",
            "gemini-3.6-flash",
            "gemini-3.7-flash",
            "gemini-4-carbon",
        ]
    )
    review_rounds: int = Field(default=2, ge=0, le=5)
    # Image models for generate_image when no chat app on screen is a better choice.
    image_models: list[str] = Field(
        default_factory=lambda: [
            "gemini-3.1-flash-image",
            "gemini-3.1-flash-lite-image",
            "gemini-3-pro-image",
        ]
    )
    # Folder for generated images (relative paths are inside the SkyFall folder).
    image_folder: str = str(paths.OUTPUTS / "images")

    @field_validator("image_folder")
    @classmethod
    def _folder_under_root(cls, value: str) -> str:
        return paths.under_root(value)

    # More apps with a scripting surface, added to the built-in list (Blender, Photoshop,
    # Illustrator, InDesign, After Effects, DaVinci Resolve Studio).
    surfaces: list[ScriptSurfaceConfig] = Field(default_factory=list)


class EvalConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # Read typed commands from ops/eval/inbox for the task test set (python -m skyfall_brain.evals)
    # and log what happened to ops/eval/events.jsonl. Off for normal use.
    inbox: bool = False


class SkyFallConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ipc: IpcConfig = Field(default_factory=IpcConfig)
    capture: CaptureConfig = Field(default_factory=CaptureConfig)
    safety: SafetyConfig = Field(default_factory=SafetyConfig)
    overlay: OverlayConfig = Field(default_factory=OverlayConfig)
    uia: UiaConfig = Field(default_factory=UiaConfig)
    voice: VoiceConfig = Field(default_factory=VoiceConfig)
    models: ModelsConfig = Field(default_factory=ModelsConfig)
    grounding: GroundingConfig = Field(default_factory=GroundingConfig)
    creative: CreativeConfig = Field(default_factory=CreativeConfig)
    eval: EvalConfig = Field(default_factory=EvalConfig)


def _merge(base: dict[str, Any], over: dict[str, Any]) -> dict[str, Any]:
    """Deep-merge `over` into a copy of `base` (tables merge, values replace)."""
    out = dict(base)
    for key, value in over.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def load_config(path: Path = DEFAULT_CONFIG_PATH, user_path: Path | None = USER_CONFIG_PATH) -> SkyFallConfig:
    """Load and strictly validate SkyFall TOML configuration, with the app's user settings."""
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    if path == DEFAULT_CONFIG_PATH and user_path is not None and user_path.exists():
        data = _merge(data, tomllib.loads(user_path.read_text(encoding="utf-8")))
    return SkyFallConfig.model_validate(data)
