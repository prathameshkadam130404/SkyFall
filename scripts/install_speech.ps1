$ErrorActionPreference = 'Stop'
. D:\SKYFALL\scripts\env_d_drive.ps1
$dest = 'D:\SKYFALL\.toolchain\models'
$version = 'vosk-model-small-en-us-0.15'
$zip = Join-Path $dest "$version.zip"
New-Item -Path $dest -ItemType Directory -Force | Out-Null
if (!(Test-Path -LiteralPath $zip)) {
    Invoke-WebRequest "https://alphacephei.com/vosk/models/$version.zip" -OutFile $zip
}
if ((Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash -ne '30F26242C4EB449F948E42CB302DD7A686CB29A3423A8367F99FF41780942498') {
    throw "Unexpected model archive digest for $zip"
}
Expand-Archive -LiteralPath $zip -DestinationPath $dest -Force
