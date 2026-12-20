<#
.SYNOPSIS
  Builds the downloadable SkyFall package: dist\SkyFall-<version>-win-x64.zip.

.DESCRIPTION
  The zip holds a folder that runs on any Windows 10/11 x64 PC with nothing else installed:
    SkyFall.exe, skyfall-daemon.exe   the app and its native helper (Rust, release build)
    runtime\                          a portable Python 3.13 with SkyFall's libraries
    python\skyfall_brain\             SkyFall's brain (Python sources)
    config\skyfall.default.toml       default settings
    INSTALL.md, README.md
  Large optional on-device models are not included; see INSTALL.md.

.PARAMETER PythonHome
  A Python 3.13 install folder to copy as the portable runtime. When omitted, uv installs its
  own standalone Python 3.13 (this is what the GitHub release workflow does).

.PARAMETER SitePackages
  Reuse an existing environment's installed libraries (for example .venv\Lib\site-packages)
  instead of installing them, for building without a network. Developer tools are left out.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\build_release.ps1
#>
param(
    [string]$PythonHome = "",
    [string]$SitePackages = "",
    [string]$Version = "",
    [string]$OutDir = ""
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$envScript = Join-Path $root "scripts\env_d_drive.ps1"
if ((Test-Path $envScript) -and ($root -like "D:\*")) { . $envScript }
Set-Location $root
if (-not $env:CARGO_BUILD_JOBS) { $env:CARGO_BUILD_JOBS = "1" }

function Invoke-Checked([string]$what, [scriptblock]$block) {
    & $block
    if ($LASTEXITCODE -ne 0) { throw "$what failed (exit $LASTEXITCODE)" }
}
function Copy-Tree([string]$from, [string]$to, [string[]]$skipDirs) {
    $roboArgs = @($from, $to, "/E", "/NFL", "/NDL", "/NJH", "/NJS", "/NP", "/XF", "*.pyc")
    if ($skipDirs) { $roboArgs += "/XD"; $roboArgs += $skipDirs }
    robocopy @roboArgs | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "copying $from failed (robocopy $LASTEXITCODE)" }
    $global:LASTEXITCODE = 0
}

if (-not $Version) {
    $Version = (Select-String -Path (Join-Path $root "pyproject.toml") -Pattern '^version = "(.+)"').Matches[0].Groups[1].Value
}
$dist = Join-Path $root "dist"
$out = if ($OutDir) { $OutDir } else { Join-Path $dist "SkyFall" }
$zip = Join-Path $dist "SkyFall-$Version-win-x64.zip"
if (Test-Path $out) { Remove-Item $out -Recurse -Force }
New-Item -ItemType Directory -Force $out, (Join-Path $out "config") | Out-Null

Write-Host "1/4 Building the app (Rust, release)..."
Invoke-Checked "cargo build" { cargo build --release --workspace }
$targetDir = (cargo metadata --format-version 1 --no-deps | ConvertFrom-Json).target_directory
Copy-Item (Join-Path $targetDir "release\SkyFall.exe") $out
Copy-Item (Join-Path $targetDir "release\skyfall-daemon.exe") $out

Write-Host "2/4 Copying SkyFall's brain and settings..."
Copy-Tree (Join-Path $root "python\skyfall_brain") (Join-Path $out "python\skyfall_brain") @("__pycache__", ".governor")
Copy-Item (Join-Path $root "config\skyfall.default.toml") (Join-Path $out "config")
foreach ($doc in "README.md", "docs\INSTALL.md", "LICENSE") {
    $path = Join-Path $root $doc
    if (Test-Path $path) { Copy-Item $path $out }
}

Write-Host "3/4 Adding a portable Python 3.13 with SkyFall's libraries..."
if (-not $PythonHome) {
    Invoke-Checked "uv python install" { uv python install 3.13 }
    $found = (uv python find --managed-python 3.13).Trim()
    $PythonHome = Split-Path -Parent $found
}
if (-not (Test-Path (Join-Path $PythonHome "python.exe"))) { throw "No python.exe in $PythonHome" }
$runtime = Join-Path $out "runtime"
Copy-Tree $PythonHome $runtime @("site-packages", "__pycache__", "Scripts", "Tools", "Doc", "include", "libs", "test", "tcl")
$site = Join-Path $runtime "Lib\site-packages"
New-Item -ItemType Directory -Force $site | Out-Null
if ($SitePackages) {
    $devTools = @("__pycache__", "mypy", "mypyc", "mypy_extensions*", "ruff*", "pytest*", "_pytest", "pluggy*", "iniconfig*", "*skyfall_brain*")
    Copy-Tree $SitePackages $site $devTools
    Get-ChildItem $site -Filter "*.pth" | Where-Object { (Get-Content $_.FullName -Raw) -match "SKYFALL|skyfall" } | Remove-Item
    Get-ChildItem $site -Filter "__editable__*" | Remove-Item -Recurse -Force
} else {
    $requirements = Join-Path $dist "requirements.txt"
    Invoke-Checked "uv export" { uv export --frozen --no-dev --no-hashes --no-emit-project -o $requirements }
    Invoke-Checked "uv pip install" { uv pip install --python (Join-Path $runtime "python.exe") --target $site -r $requirements }
    Remove-Item $requirements
}

# The installed version, read by the app to offer in-app updates.
Set-Content -Path (Join-Path $out "VERSION") -Value $Version.TrimStart("v") -Encoding ascii -NoNewline

Write-Host "    Precompiling Python (much faster first start on a new PC)..."
# A few bundled files are deliberately not valid Python 3.13 (library test data); those are
# skipped, so the exit code is not treated as a failure.
& (Join-Path $runtime "python.exe") -m compileall -q -j 0 (Join-Path $runtime "Lib") (Join-Path $out "python") | Out-Null
$global:LASTEXITCODE = 0

Write-Host "    Adding the small local speech models..."
# Smart Turn v3 (BSD-2, 8 MB) hears when you've finished speaking; Vosk small English
# (Apache 2.0, 68 MB) gives instant local transcripts for quick commands. Copied from this PC's
# .toolchain\models when present, otherwise downloaded and checked against pinned hashes.
$models = Join-Path $out ".toolchain\models"
$localModels = Join-Path $root ".toolchain\models"
$cache = Join-Path $dist "downloads"
New-Item -ItemType Directory -Force $models, $cache | Out-Null
function Get-Pinned([string]$url, [string]$file, [string]$sha) {
    $path = Join-Path $cache $file
    if (-not (Test-Path $path)) { Invoke-WebRequest $url -OutFile $path -UseBasicParsing }
    if ((Get-FileHash $path -Algorithm SHA256).Hash.ToLower() -ne $sha) { Remove-Item $path; throw "$file failed its checksum" }
    return $path
}
$turn = Join-Path $models "smart-turn-v3"
New-Item -ItemType Directory -Force $turn | Out-Null
$turnLocal = Join-Path $localModels "smart-turn-v3\smart-turn-v3.2-cpu.onnx"
if (Test-Path $turnLocal) { Copy-Item $turnLocal $turn }
else {
    Copy-Item (Get-Pinned "https://huggingface.co/pipecat-ai/smart-turn-v3/resolve/main/smart-turn-v3.2-cpu.onnx" "smart-turn-v3.2-cpu.onnx" "2bb026316b14a660486a75b1733cd3fbab8c2fd0314dc9af7be49f8cca967e4f") $turn
}
$vosk = "vosk-model-small-en-us-0.15"
$voskLocal = Join-Path $localModels $vosk
if (Test-Path $voskLocal) { Copy-Tree $voskLocal (Join-Path $models $vosk) @() }
else {
    $voskZip = Get-Pinned "https://alphacephei.com/vosk/models/$vosk.zip" "$vosk.zip" "30f26242c4eb449f948e42cb302dd7a686cb29a3423a8367f99ff41780942498"
    Expand-Archive $voskZip -DestinationPath $models -Force
}

# The 2.3 GB on-device click model is optional; this one-click script installs it.
$installer = @"
@echo off
rem Downloads SkyFall's optional on-device click model (MAI-UI-2B, 2.3 GB) and llama.cpp.
rem Every file is checked against a pinned SHA-256 before use. Restart SkyFall afterwards.
cd /d "%~dp0"
set PYTHONPATH=%~dp0python
set PYTHONNOUSERSITE=1
runtime\python.exe -m skyfall_brain.model_setup
pause
"@
Set-Content -Path (Join-Path $out "Install offline click model.cmd") -Value $installer -Encoding ascii

Write-Host "4/4 Zipping..."
if (Test-Path $zip) { Remove-Item $zip }
Compress-Archive -Path $out -DestinationPath $zip -CompressionLevel Optimal
$size = [math]::Round((Get-Item $zip).Length / 1MB)
Write-Host "Done: $zip ($size MB)"
