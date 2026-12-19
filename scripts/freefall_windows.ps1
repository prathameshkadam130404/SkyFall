# Freefall v0.2.0. Build or exercise the original client against its isolated scripted brain.
[CmdletBinding()]
param([switch]$Build, [switch]$Verify)
. D:\SKYFALL\scripts\env_d_drive.ps1
$repo = Join-Path $ToolchainRoot 'freefall-0.2.0'
$commit = 'e92774592e0f7502c630040acdf3fe2df6da1872'
if ($Build -and -not (Test-Path -LiteralPath $repo)) {
    git clone --branch v0.2.0 --depth 1 https://github.com/walidboulanouar/freefall.git $repo
    if ($LASTEXITCODE -ne 0) { throw 'Freefall checkout failed' }
}
if (-not (Test-Path -LiteralPath $repo)) { throw 'Run with -Build first' }
$vars = @('UV_PROJECT_ENVIRONMENT','VIRTUAL_ENV','UV_PYTHON_INSTALL_DIR','PYTHONPATH',
    'FREEFALL_PYTHON','CARGO_TARGET_DIR','RUSTUP_HOME','RUSTUP_TOOLCHAIN','CARGO_INCREMENTAL')
$original = @{}
foreach ($name in $vars) { $original[$name] = [Environment]::GetEnvironmentVariable($name) }
Push-Location -LiteralPath $repo
try {
    $head = git rev-parse HEAD
    if ($LASTEXITCODE -ne 0 -or $head -ne $commit) { throw 'Unexpected Freefall version' }
    $changes = git status --porcelain --untracked-files=normal
    if ($LASTEXITCODE -ne 0 -or $changes) { throw 'Expected a clean pinned Freefall checkout' }
    $env:RUSTUP_HOME = Join-Path $ToolchainRoot 'ff-rustup'
    $env:RUSTUP_TOOLCHAIN = '1.92.0'
    $env:CARGO_TARGET_DIR = Join-Path $SkyfallRoot 'target\freefall'
    $env:CARGO_INCREMENTAL = '0'
    $env:UV_PROJECT_ENVIRONMENT = Join-Path $ToolchainRoot 'freefall-env'
    $env:VIRTUAL_ENV = $env:UV_PROJECT_ENVIRONMENT
    $env:UV_PYTHON_INSTALL_DIR = Join-Path $ToolchainRoot 'uv-python'
    $env:FREEFALL_PYTHON = Join-Path $env:VIRTUAL_ENV 'Scripts\python.exe'
    $env:PYTHONPATH = Join-Path $repo 'src'
    $client = Join-Path $env:CARGO_TARGET_DIR 'release\freefall-windows.exe'
    if ($Build) {
        if (-not (Test-Path -LiteralPath "$env:RUSTUP_HOME\toolchains\1.92.0-x86_64-pc-windows-msvc")) {
            rustup toolchain install 1.92.0 --profile minimal --no-self-update
            if ($LASTEXITCODE -ne 0) { throw 'Freefall toolchain setup failed' }
        }
        cargo build --manifest-path clients/Cargo.toml --locked --release -p freefall-windows --bin freefall-windows
        if ($LASTEXITCODE -ne 0) { throw 'Freefall build failed' }
        if (-not (Test-Path -LiteralPath $env:FREEFALL_PYTHON)) {
            uv venv --no-python-downloads --python D:\SKYFALL\.venv\Scripts\python.exe $env:VIRTUAL_ENV
            if ($LASTEXITCODE -ne 0) { throw 'Freefall venv failed' }
        }
        uv pip install --python $env:FREEFALL_PYTHON --only-binary :all: -r pyproject.toml
        if ($LASTEXITCODE -ne 0) { throw 'Freefall wheel installation failed' }
    }
    if ($Verify) {
        cargo test --manifest-path clients/Cargo.toml --locked --offline --release -p freefall-client-core -p freefall-windows --lib --quiet
        if ($LASTEXITCODE -ne 0) { throw 'Freefall library tests failed' }
        cargo test --manifest-path clients/Cargo.toml --locked --offline --release -p freefall-windows --test brain_platform --quiet
        if ($LASTEXITCODE -ne 0) { throw 'Freefall brain test failed' }
    }
    if (-not (Test-Path -LiteralPath $client)) { throw 'Run with -Build first' }
    & $env:FREEFALL_PYTHON "$SkyfallRoot\scripts\freefall_replay.py"
    if ($LASTEXITCODE -ne 0) { throw 'Freefall dry-run failed' }
} finally {
    Pop-Location
    foreach ($name in $vars) { [Environment]::SetEnvironmentVariable($name, $original[$name]) }
}
