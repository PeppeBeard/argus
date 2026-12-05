param(
    [ValidateSet('TASK','STEP','WARN','DONE','ERROR','CLEAR')]
    [string]$Event = 'STEP',
    [string]$Task = 'ARGUS',
    [string]$Msg = ''
)
$argusHome = if ($env:ARGUS_HOME) { $env:ARGUS_HOME } else { Join-Path $env:APPDATA 'Argus' }
$hudDir = if ($env:ARGUS_HUD) { $env:ARGUS_HUD } else { Join-Path $argusHome 'hud' }
$path = Join-Path $hudDir 'activity.log'
$dir  = Split-Path $path
New-Item -ItemType Directory -Path $dir -Force | Out-Null
if ($Event -eq 'CLEAR') { Set-Content -Path $path -Value ''; exit 0 }
$t = ($Task -replace "`r|`n", ' ').Trim(); if (-not $t) { $t = 'ARGUS' }
$m = ($Msg -replace "`r|`n", ' ').Trim()
Add-Content -Path $path -Value "$Event|$t|$m" -Encoding utf8
