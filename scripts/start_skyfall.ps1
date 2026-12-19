# Unified by default. Keep explicit local and read-only options for privacy.
[CmdletBinding()]
param([switch]$Live, [switch]$Guide, [switch]$Local)
if (([int]$Live.IsPresent + [int]$Guide.IsPresent + [int]$Local.IsPresent) -gt 1) { throw 'Choose one startup option.' }
. D:\SKYFALL\scripts\env_d_drive.ps1
Push-Location -LiteralPath $SkyfallRoot
try {
    $options = @('--spawn-daemon')
    if ($Guide) { $options += '--freefall-guide' }
    elseif ($Local) { $options += '--local' }
    else { Write-Output 'SkyFall uses Gemini for screen questions and Live tasks. Ctrl+Space enables voice and screen sharing. Use -Local for offline commands.' }
    & .\.venv\Scripts\python.exe -m skyfall_brain @options
    if ($LASTEXITCODE -ne 0) { throw "SkyFall exited with code $LASTEXITCODE" }
} finally {
    Pop-Location
}
