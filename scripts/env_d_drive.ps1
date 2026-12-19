# SkyFall D:\ Drive Toolchain & Cache Isolation Guard
# Dot-source this script before running any Cargo, uv, Python, or test command:
#   . D:\SKYFALL\scripts\env_d_drive.ps1

$ErrorActionPreference = "Stop"

$SkyfallRoot = "D:\SKYFALL"
$ToolchainRoot = Join-Path $SkyfallRoot ".toolchain"

$Dirs = @(
    $ToolchainRoot,
    (Join-Path $ToolchainRoot "cargo"),
    (Join-Path $ToolchainRoot "uv-cache"),
    (Join-Path $ToolchainRoot "pip-cache"),
    (Join-Path $ToolchainRoot "ruff-cache"),
    (Join-Path $ToolchainRoot "mypy-cache"),
    (Join-Path $ToolchainRoot "hf-cache"),
    (Join-Path $ToolchainRoot "tmp"),
    (Join-Path $SkyfallRoot "target")
)

foreach ($d in $Dirs) {
    if (-not (Test-Path $d)) {
        New-Item -ItemType Directory -Path $d -Force | Out-Null
    }
}

# Reuse existing rustup installation read-only without writing to C:
if (-not $env:RUSTUP_HOME) {
    $env:RUSTUP_HOME = Join-Path $env:USERPROFILE ".rustup"
}

$env:CARGO_HOME = Join-Path $ToolchainRoot "cargo"
$env:CARGO_TARGET_DIR = Join-Path $SkyfallRoot "target"
# The `windows` crate with Direct2D/DirectWrite features needs several GB per rustc process.
# Two parallel jobs keep a 16 GB laptop responsive. Override by setting CARGO_BUILD_JOBS first.
if (-not $env:CARGO_BUILD_JOBS) { $env:CARGO_BUILD_JOBS = "2" }
$env:UV_CACHE_DIR = Join-Path $ToolchainRoot "uv-cache"
$env:UV_PROJECT_ENVIRONMENT = Join-Path $SkyfallRoot ".venv"
$env:PIP_CACHE_DIR = Join-Path $ToolchainRoot "pip-cache"
$env:RUFF_CACHE_DIR = Join-Path $ToolchainRoot "ruff-cache"
$env:MYPY_CACHE_DIR = Join-Path $ToolchainRoot "mypy-cache"
$env:HF_HOME = Join-Path $ToolchainRoot "hf-cache"
$env:TEMP = Join-Path $ToolchainRoot "tmp"
$env:TMP = Join-Path $ToolchainRoot "tmp"
$env:VIRTUAL_ENV = $env:UV_PROJECT_ENVIRONMENT

# Ensure Cargo & uv binaries remain on PATH
$DefaultCargoBin = Join-Path $env:USERPROFILE ".cargo\bin"
$LocalBin = Join-Path $env:USERPROFILE ".local\bin"
foreach ($p in @($env:CARGO_HOME + "\bin", $DefaultCargoBin, $LocalBin)) {
    if ((Test-Path $p) -and ($env:Path -notlike "*$p*")) {
        $env:Path = "$p;$env:Path"
    }
}

$cDrive = Get-PSDrive C
$dDrive = Get-PSDrive D
$cFree = [math]::Round($cDrive.Free / 1GB, 2)
$dFree = [math]::Round($dDrive.Free / 1GB, 2)
Write-Output "[SkyFall D:-Guard] C: Free=${cFree}GB | D: Free=${dFree}GB | CARGO_HOME=$env:CARGO_HOME | UV_PROJECT_ENVIRONMENT=$env:UV_PROJECT_ENVIRONMENT"
