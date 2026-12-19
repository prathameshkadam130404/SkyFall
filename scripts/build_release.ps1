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
    [string]$Version = ""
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
$out = Join-Path $dist "SkyFall"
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

Write-Host "4/4 Zipping..."
if (Test-Path $zip) { Remove-Item $zip }
Compress-Archive -Path $out -DestinationPath $zip -CompressionLevel Optimal
$size = [math]::Round((Get-Item $zip).Length / 1MB)
Write-Host "Done: $zip ($size MB)"
