# Fast, key-free local regression run. The optional native preview never sends input.
[CmdletBinding()]
param([switch]$NoPreview)
. D:\SKYFALL\scripts\env_d_drive.ps1
Push-Location -LiteralPath $SkyfallRoot
$timer = [Diagnostics.Stopwatch]::StartNew()
try {
    $python = Join-Path $SkyfallRoot '.venv\Scripts\python.exe'
    $checks = @(
        'tests/test_unified_session.py'
        'tests/test_freefall_windows.py::test_names_require_disambiguation'
        'tests/test_freefall_windows.py::test_instant_takes_one_path_and_ignores_late_cloud_call'
        'tests/test_freefall_windows.py::test_guidance_blocks_instant_input'
        'tests/test_freefall_guide.py::test_guide_drops_stale_results'
        'tests/test_phase8_controller.py::test_youtube_search_preserves_maps_and_matches_evidence'
        'tests/test_phase7_live_orchestrator.py::test_point_at_unresolved_reports_not_found_and_never_draws_center'
    )
    & $python -m pytest -q --tb=short -x @checks
    if ($LASTEXITCODE -ne 0) { throw 'Session replay failed.' }
    if (!$NoPreview) {
        if (Get-Process -Name skyfall-daemon -ErrorAction SilentlyContinue) {
            Write-Warning 'SkyFall is running. Skipping the visual check to avoid competing for hotkeys.'
        } else {
            & $python ops\pointer_check.py
            if ($LASTEXITCODE -ne 0) { throw 'Native overlay check failed.' }
        }
    }
    Write-Output ("SkyFall quick check passed in {0:N1} s" -f $timer.Elapsed.TotalSeconds)
} finally {
    Pop-Location
}
