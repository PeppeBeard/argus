# launch-argus.ps1 - start (or restart) the Argus board + its watchdog.
# Sweeps any running Argus board/watchdog first, spawns one of each,
# then verifies by process scan (an exit code of 0 proves nothing).
# Used by the Start Menu shortcut and the ARGUS_BOOT task (REBOOT BOARD).
$ErrorActionPreference = 'Stop'
$app   = Split-Path -Parent $PSScriptRoot
$pyw   = Join-Path $app '.venv\Scripts\pythonw.exe'
$board = Join-Path $app 'lanes\run_prototype.py'
$wd    = Join-Path $app 'lanes\argus-watchdog.py'

if (-not (Test-Path $pyw)) { Write-Host "No venv at $pyw - run install.ps1 first."; exit 1 }

function Get-ArgusProcs {
    Get-CimInstance Win32_Process | Where-Object {
        ($_.Name -eq 'python.exe' -or $_.Name -eq 'pythonw.exe') -and
        $_.CommandLine -and $_.CommandLine.Contains($app) -and
        ($_.CommandLine -like '*run_prototype.py*' -or $_.CommandLine -like '*argus-watchdog.py*')
    }
}

for ($i = 0; $i -lt 2; $i++) {
    Get-ArgusProcs | ForEach-Object {
        try { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue } catch {}
    }
    Start-Sleep -Milliseconds 800
}

Start-Process -FilePath $pyw -ArgumentList "`"$board`"" -WorkingDirectory $app
Start-Sleep -Seconds 1
Start-Process -FilePath $pyw -ArgumentList "`"$wd`"" -WorkingDirectory $app -WindowStyle Hidden

Start-Sleep -Seconds 5
$procs = @(Get-ArgusProcs)
$b = $procs | Where-Object { $_.CommandLine -like '*run_prototype.py*' }
$w = $procs | Where-Object { $_.CommandLine -like '*argus-watchdog.py*' }
$logs = Join-Path $(if ($env:ARGUS_HOME) { $env:ARGUS_HOME } else { Join-Path $env:APPDATA 'Argus' }) 'logs'
if ($b) { Write-Host "Argus board up." } else { Write-Host "Board failed to start - see $logs"; exit 1 }
if ($w) { Write-Host "Watchdog up." }   else { Write-Host "Watchdog failed to start - board runs unprotected."; exit 1 }
