<#
  Argus HUD installer - pull the source, build a private Python venv, run setup.

  One line (PowerShell):
    irm https://raw.githubusercontent.com/PeppeBeard/argus/v0.1.4-alpha.1/install.ps1 | iex

  The one-liner and -Ref are pinned to a release tag (release.ps1 stamps
  both), so you get the reviewed release, not whatever is on main right
  now. Bleeding edge on purpose: .\install.ps1 -Ref main

  Or download this file, read it, and run:  .\install.ps1

  What it does - nothing else:
    1. Finds Python 3.12 (offers to install it with winget if missing).
    2. Downloads the Argus source zip from GitHub into
       %LOCALAPPDATA%\Argus\app (replacing an older copy; your settings in
       %APPDATA%\Argus are never touched).
    3. Creates a venv there and installs the pinned packages from
       requirements.txt (from PyPI, every file hash-checked).
    4. Runs the first-run setup (add machines, test SSH) if you have no config.
    5. Adds a Start Menu shortcut, registers the ARGUS_BOOT task (used by the
       board's REBOOT button; it only runs when started), and launches Argus.
  No admin rights. No telemetry. Uninstall: .\install.ps1 -Uninstall
#>
param(
    [string]$Repo = 'PeppeBeard/argus',
    [string]$Ref = 'v0.1.4-alpha.1',               # RELEASE-PIN (release.ps1 stamps it). Branch or tag.
    [string]$Dir = (Join-Path $env:LOCALAPPDATA 'Argus\app'),
    [switch]$Autostart,                          # also start Argus at logon
    [switch]$NoLaunch,                           # don't start Argus (a board that was RUNNING is still restarted)
    [string]$From,                               # install from a local folder instead of GitHub
    [switch]$NoShortcuts,                        # skip Start Menu shortcut + ARGUS_BOOT task
    [switch]$Uninstall
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
# PS 5.1 on older .NET may still offer TLS 1.0 first; GitHub needs 1.2+
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
$TaskName = 'ARGUS_BOOT'
$script:WasRunning = $false
$Shortcut = Join-Path ([Environment]::GetFolderPath('Programs')) 'Argus HUD.lnk'

function Say($m, $c = 'Gray') { Write-Host $m -ForegroundColor $c }

# Stamp System.AppUserModel.ID on a .lnk so the taskbar ties the board's
# window to this shortcut (Argus name + eye icon; pins relaunch Argus).
# WScript.Shell can't set it, so a little C# over IPropertyStore does.
function Set-ShortcutAppId([string]$Path, [string]$AppId) {
    try {
        if (-not ('ArgusLnk' -as [type])) {
            Add-Type -TypeDefinition @'
using System; using System.Runtime.InteropServices;
public static class ArgusLnk {
  [ComImport, Guid("00021401-0000-0000-C000-000000000046")] class ShellLink {}
  [ComImport, Guid("0000010b-0000-0000-C000-000000000046"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
  interface IPersistFile { void GetClassID(out Guid c); [PreserveSig] int IsDirty();
    void Load([MarshalAs(UnmanagedType.LPWStr)] string f, uint m);
    void Save([MarshalAs(UnmanagedType.LPWStr)] string f, bool remember);
    void SaveCompleted([MarshalAs(UnmanagedType.LPWStr)] string f); void GetCurFile(out IntPtr f); }
  [StructLayout(LayoutKind.Sequential, Pack = 4)] public struct PKEY { public Guid fmtid; public uint pid; }
  [StructLayout(LayoutKind.Explicit, Size = 24)] public struct PV { [FieldOffset(0)] public ushort vt; [FieldOffset(8)] public IntPtr p; }
  [ComImport, Guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
  interface IPropertyStore { void GetCount(out uint c); void GetAt(uint i, out PKEY k);
    void GetValue(ref PKEY k, out PV v); void SetValue(ref PKEY k, ref PV v); void Commit(); }
  static PKEY Key() { return new PKEY { fmtid = new Guid("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3"), pid = 5 }; }
  public static void SetAppId(string lnk, string id) {
    var link = new ShellLink();
    ((IPersistFile)link).Load(lnk, 2);
    var k = Key();
    var v = new PV { vt = 31, p = Marshal.StringToCoTaskMemUni(id) };
    try { var ps = (IPropertyStore)link; ps.SetValue(ref k, ref v); ps.Commit(); }
    finally { Marshal.FreeCoTaskMem(v.p); }
    ((IPersistFile)link).Save(lnk, true);
    Marshal.ReleaseComObject(link);
  }
  public static string GetAppId(string lnk) {
    var link = new ShellLink();
    ((IPersistFile)link).Load(lnk, 0);
    var k = Key(); PV v; ((IPropertyStore)link).GetValue(ref k, out v);
    string r = v.vt == 31 ? Marshal.PtrToStringUni(v.p) : null;
    Marshal.ReleaseComObject(link); return r;
  }
}
'@
        }
        [ArgusLnk]::SetAppId($Path, $AppId)
    } catch { Say "Shortcut AppUserModelID not set ($($_.Exception.Message)); the taskbar may show Python's icon." Yellow }
}

if ($Uninstall) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
    Remove-Item $Shortcut -ErrorAction SilentlyContinue
    if (Test-Path (Join-Path $Dir 'lanes\argus_config.py')) { Remove-Item $Dir -Recurse -Force }
    Say "Argus removed. Your settings are still in $env:APPDATA\Argus (delete that folder to wipe them)." Green
    return
}

Say '== Argus HUD installer ==' Magenta

# ---- 1. Python 3.12 ---------------------------------------------------------
function Find-Python {
    $ErrorActionPreference = 'Continue'   # PS 5.1 turns native stderr into errors
    foreach ($cand in 'py -3.12', 'python3.12', 'python') {
        $c = @($cand -split ' ')
        try {
            # no double quotes inside: PS 5.1 strips them from native args
            # prints e.g. 3.12|C:\...\Python312 ; the path catches the Microsoft
            # Store build, which runs sandboxed: its %APPDATA% writes are
            # redirected and its windows group under Python's taskbar icon.
            $v = & $c[0] @($c | Select-Object -Skip 1) -c 'import sys;print(sys.version_info[0],sys.version_info[1],sep=chr(46),end=chr(124));print(sys.base_prefix)' 2>$null
            if ($LASTEXITCODE -eq 0 -and "$v" -match '^3\.12\|') {
                if ("$v" -match 'WindowsApps') { Say "Skipping Microsoft Store Python ($($c -join ' ')): sandboxed, not supported." Yellow; continue }
                return ,$c
            }
        } catch {}
    }
    return $null
}
$py = Find-Python
if (-not $py) {
    Say 'Python 3.12 not found.' Yellow
    $a = Read-Host 'Install it now with winget (Python.Python.3.12, per-user)? (Y/n)'
    if ($a -and $a -notmatch '^[yY]') { throw 'Python 3.12 is required. Install it from python.org and re-run.' }
    winget install --id Python.Python.3.12 -e --scope user --accept-package-agreements --accept-source-agreements
    $env:Path = [Environment]::GetEnvironmentVariable('Path', 'User') + ';' + [Environment]::GetEnvironmentVariable('Path', 'Machine')
    $py = Find-Python
    if (-not $py) { throw 'Python installed but not found on PATH yet. Open a new PowerShell and re-run.' }
}
Say "Python: $($py -join ' ')"

# ---- 2. Source --------------------------------------------------------------
$kind = if ($Ref -match '^v\d') { 'tags' } else { 'heads' }
$url = "https://github.com/$Repo/archive/refs/$kind/$Ref.zip"
$tmp = Join-Path $env:TEMP "argus-$([guid]::NewGuid().ToString('N'))"
New-Item -ItemType Directory $tmp | Out-Null
try {
    if ($From) {
        $src = Get-Item $From
        Say "Using local source $($src.FullName)"
    } else {
        Say "Downloading $url"
        Invoke-WebRequest $url -OutFile "$tmp\src.zip" -UseBasicParsing
        Expand-Archive "$tmp\src.zip" "$tmp\x"
        $src = Get-ChildItem "$tmp\x" -Directory | Select-Object -First 1
    }

    # only ever wipe a folder that is empty or already an Argus install
    if ((Test-Path $Dir) -and (Get-ChildItem $Dir -Force | Where-Object Name -ne '.venv') -and
        -not (Test-Path (Join-Path $Dir 'lanes\argus_config.py'))) {
        throw "$Dir is not empty and is not an Argus install - refusing to overwrite it. Pick another -Dir."
    }

    # stop a running copy before replacing its files; remember it, so it is
    # started again at the end (an update must never leave the board down)
    $running = @(Get-CimInstance Win32_Process | Where-Object {
        $_.Name -like 'python*' -and $_.CommandLine -and $_.CommandLine.Contains($Dir)
    })
    $script:WasRunning = $running.Count -gt 0
    $running | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }

    New-Item -ItemType Directory -Force (Split-Path $Dir) | Out-Null
    if (Test-Path $Dir) {
        Get-ChildItem $Dir -Force | Where-Object { $_.Name -ne '.venv' } | Remove-Item -Recurse -Force
    } else { New-Item -ItemType Directory $Dir | Out-Null }
    Get-ChildItem $src.FullName -Force | Where-Object { $_.Name -notin '.git', '.venv' } |
        Copy-Item -Destination $Dir -Recurse -Force
} finally {
    Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue
}

# ---- 3. venv + packages -----------------------------------------------------
$venvPy = Join-Path $Dir '.venv\Scripts\python.exe'
if (-not (Test-Path $venvPy)) {
    Say 'Creating virtual environment'
    & $py[0] @($py | Select-Object -Skip 1) -m venv (Join-Path $Dir '.venv')
}
Say 'Installing packages (pinned + hash-checked, from PyPI)'
& $venvPy -m pip install --disable-pip-version-check -q --require-hashes -r (Join-Path $Dir 'requirements.txt')
if ($LASTEXITCODE -ne 0) { throw 'pip install failed (see above).' }

# ---- 4. first-run setup -----------------------------------------------------
$home_ = if ($env:ARGUS_HOME) { $env:ARGUS_HOME } else { Join-Path $env:APPDATA 'Argus' }
if (-not (Test-Path (Join-Path $home_ 'config.json'))) {
    & $venvPy (Join-Path $Dir 'argus_setup.py')
}

# ---- 5. shortcut, boot task, launch ------------------------------------------
if ($NoShortcuts) { Say "Installed to $Dir (no shortcut, no task)" Green; return }
$launcher = Join-Path $Dir 'scripts\launch-argus.ps1'
$psArgs = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$launcher`""
$sh = (New-Object -ComObject WScript.Shell).CreateShortcut($Shortcut)
$sh.TargetPath = (Get-Command powershell).Source
$sh.Arguments = $psArgs
$sh.WorkingDirectory = $Dir
$sh.IconLocation = Join-Path $Dir 'assets\argus.ico'
$sh.Save()
Set-ShortcutAppId $Shortcut 'Argus.HUD.Board'   # same ID the board window carries

$action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument $psArgs -WorkingDirectory $Dir
$set = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero)
$reg = @{ TaskName = $TaskName; Action = $action; Settings = $set; Force = $true }
if ($Autostart) { $reg.Trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME }
else {
    # re-install: keep whatever triggers the task already has (e.g. autostart)
    $old = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if ($old -and $old.Triggers) { $reg.Trigger = $old.Triggers }
}
Register-ScheduledTask @reg | Out-Null

Say "Installed to $Dir" Green
Say "Settings: $home_\config.json   (re-run setup: $venvPy $Dir\argus_setup.py)"
# through the scheduled task, so the board runs outside whatever shell ran us
if (-not $NoLaunch -or $script:WasRunning) {
    Start-ScheduledTask -TaskName $TaskName
    Say $(if ($script:WasRunning) { 'Argus was running - restarting it...' } else { 'Argus is starting...' }) Green
}
