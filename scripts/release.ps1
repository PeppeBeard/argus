<#
  release.ps1 - ship one Argus release, end to end. Run from the PUBLIC repo
  workspace (Workspace\argus), never from the local install.

    .\scripts\release.ps1 -Version v0.1.1-alpha -Notes "Fixed X`nAdded Y"
    .\scripts\release.ps1 -Version v0.1.1-alpha -NotesFile notes.md -Deploy -UpdateLocal

  A version with a suffix (-alpha, -beta, -rc.1) is published as a GitHub
  pre-release.

  Steps (each one stops the release if it fails):
    1. Preflight: on main, clean tree, version not tagged yet, board JS gate.
    2. Privacy scan (scripts\privacy-scan.py) over full history + worktree.
    3. VERSION + CHANGELOG.md updated, commit, annotated tag.
    4. git push main + tag (the pre-push hook scans again), GitHub Release.
    5. Site: version + changelog.json into the site folder; -Deploy runs
       `npx wrangler deploy` there.
    6. Ko-fi: writes release-out\kofi-<version>.md (title, body; image path is printed) to
       paste into a Ko-fi post. Ko-fi has no API for posting.
    7. -UpdateLocal: reinstalls your local Argus from this tag (no restart;
       press REBOOT BOARD when you're ready).
#>
param(
    [Parameter(Mandatory)][ValidatePattern('^v\d+\.\d+\.\d+(-(alpha|beta|rc)(\.\d+)?)?$')][string]$Version,
    [string]$Notes,
    [string]$NotesFile,
    [string]$SiteDir,                       # default: argus-site next to this repo
    [string]$KofiImage = 'media/kofi-post-dayone-2400x1260.png',
    [switch]$Deploy,
    [switch]$UpdateLocal,
    [switch]$DryRun
)
$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
if (-not $SiteDir) { $SiteDir = Join-Path (Split-Path $repo) 'argus-site' }
$utf8 = New-Object System.Text.UTF8Encoding $false   # no BOM
function Write-Text($path, $text) { [IO.File]::WriteAllText($path, $text, $utf8) }
Set-Location $repo
function Step($m) { Write-Host "== $m" -ForegroundColor Magenta }
function Die($m) { Write-Host "RELEASE STOPPED: $m" -ForegroundColor Red; exit 1 }
function Run($exe) { & $exe @args; if ($LASTEXITCODE -ne 0) { Die "$exe $args failed" } }

if ($NotesFile) { $Notes = Get-Content $NotesFile -Raw }
if (-not $Notes) { Die 'give -Notes or -NotesFile (what changed, one line per item)' }
$items = @($Notes -split "`r?`n" | ForEach-Object { $_.Trim(' ', '-', '*') } | Where-Object { $_ })

# ---- 1. preflight ------------------------------------------------------------
Step 'preflight'
if ((git branch --show-current) -ne 'main') { Die 'not on main' }
if (git status --porcelain) { Die 'working tree not clean - commit or stash first' }
if (git tag -l $Version) { Die "$Version is already tagged" }
$py = Join-Path $env:LOCALAPPDATA 'Argus\app\.venv\Scripts\python.exe'
if (-not (Test-Path $py)) { $py = 'python' }
$env:ARGUS_HOME = Join-Path $env:TEMP 'argus-release-gate'   # gate never touches your real config
Run $py (Join-Path $repo 'lanes\_gate.py')
Remove-Item Env:ARGUS_HOME

# ---- 2. privacy ----------------------------------------------------------------
Step 'privacy scan'
Run $py (Join-Path $repo 'scripts\privacy-scan.py')

# ---- 3. version + changelog -----------------------------------------------------
Step "version $Version"
$date = Get-Date -Format 'yyyy-MM-dd'
$section = "## $Version - $date`n`n" + (($items | ForEach-Object { "- $_" }) -join "`n") + "`n`n"
$cl = Join-Path $repo 'CHANGELOG.md'
$old = if (Test-Path $cl) { (Get-Content $cl -Raw) -replace '^# Changelog\s*', '' } else { '' }
if ($DryRun) { Write-Host $section; Write-Host '(dry run: nothing written)'; exit 0 }
Write-Text $cl ("# Changelog`n`n" + $section + $old)
Write-Text (Join-Path $repo 'VERSION') ($Version.TrimStart('v') + "`n")
# pin the installer to this tag: its -Ref default and every one-liner URL
$pinUrl = '(raw\.githubusercontent\.com/PeppeBeard/argus/)[^/\s]+(/install\.ps1)'
$ip = Join-Path $repo 'install.ps1'
Write-Text $ip (((Get-Content $ip -Raw) -replace '(\[string\]\$Ref = '')[^'']*('')', "`${1}$Version`${2}") -replace $pinUrl, "`${1}$Version`${2}")
$rm = Join-Path $repo 'README.md'
# ...and the "Status: **alpha (vX)**" line, so GitHub's front page names this release
$statusRe = '(Status: \*\*[a-z]+ \()v\d+\.\d+\.\d+(?:-[A-Za-z0-9.]+)?(\)\*\*)'
Write-Text $rm (((Get-Content $rm -Raw) -replace $pinUrl, "`${1}$Version`${2}") -replace $statusRe, "`${1}$Version`${2}")
if (-not (Select-String -Path $ip -SimpleMatch "'$Version'" -Quiet)) { Die 'could not pin install.ps1 to the tag' }
Run git add CHANGELOG.md VERSION install.ps1 README.md
Run git commit -q -m "Release $Version" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
Run git tag -a $Version -m "Argus HUD $Version"

# ---- 4. GitHub -------------------------------------------------------------------
Step 'push + GitHub Release'
Run git push origin main $Version
$nf = New-TemporaryFile
Set-Content $nf (($items | ForEach-Object { "- $_" }) -join "`n") -Encoding utf8
$ghArgs = @('release', 'create', $Version, '--title', "Argus HUD $Version", '--notes-file', "$nf", '--verify-tag')
if ($Version -match '-') { $ghArgs += '--prerelease' }   # PS 5.1 unrolls if-expression arrays; build the list instead
& gh $ghArgs
if ($LASTEXITCODE -ne 0) { Die "gh release create failed" }
Remove-Item $nf

# ---- 5. site -----------------------------------------------------------------------
Step 'site'
if (Test-Path (Join-Path $SiteDir 'site.config.js')) {
    $sc = Join-Path $SiteDir 'site.config.js'
    $bare = $Version.TrimStart('v')            # the page adds the "v"
    Write-Text $sc (((Get-Content $sc -Raw) -replace '(version:\s*")[^"]*(")', "`${1}$bare`${2}") -replace $pinUrl, "`${1}$Version`${2}")
    $cj = Join-Path $SiteDir 'changelog.json'
    $log = @(); if (Test-Path $cj) { $log = @((Get-Content $cj -Raw | ConvertFrom-Json) | ForEach-Object { $_ }) }
    if ($log | Where-Object { $_.version -eq $bare }) {
        Write-Host "changelog.json already has $bare - kept as written"
    } else {
        $log = @([pscustomobject]@{ version = $bare; date = $date; items = $items }) + $log
        Write-Text $cj (ConvertTo-Json -InputObject $log -Depth 4)
    }
    Write-Host "site updated: $sc, $cj"
    # npx.cmd, not npx: in Windows PowerShell `npx` resolves to npx.ps1, which rebuilds its
    # arguments by re-parsing the caller's statement text. Through Run that text is
    # `& $exe @args`, so npx got no arguments, opened an interactive shell and exited 0.
    if ($Deploy) { Push-Location $SiteDir; try { Run npx.cmd wrangler deploy } finally { Pop-Location } }
    else { Write-Host 'not deployed (add -Deploy, or run: npx wrangler deploy in the site folder)' }
} else { Write-Host "no site at $SiteDir - skipped" }

# ---- 6. Ko-fi ------------------------------------------------------------------------
Step 'Ko-fi post'
$out = Join-Path $repo 'release-out'; New-Item -ItemType Directory -Force $out | Out-Null
$kofi = Join-Path $out "kofi-$Version.md"
@"
TITLE: Argus HUD $Version is out

BODY:
New Argus HUD update, $Version.

$(($items | ForEach-Object { "- $_" }) -join "`n")

Update: re-run the installer (one line, on the site) - your settings stay put.
Get it: https://argus.othersite.net
Bugs and ideas: https://github.com/PeppeBeard/argus/issues

Free, open source, no telemetry. Thanks for keeping it going.
"@ | Set-Content $kofi -Encoding utf8
# The image path stays on the console only: the draft gets pasted into Ko-fi
# verbatim, and a local path would publish your Windows user name.
Write-Host "Ko-fi post ready: $kofi  (paste at https://ko-fi.com/post/create)"
Write-Host "Ko-fi image to attach: $(Join-Path $SiteDir $KofiImage)"

# ---- 7. local install ----------------------------------------------------------------
if ($UpdateLocal) {
    Step 'update local install'
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $repo 'install.ps1') -From $repo -NoLaunch
    Write-Host 'Local Argus updated. Press REBOOT BOARD to load it.'
}
Write-Host "Released $Version." -ForegroundColor Green
