<#
  VIRGIL on Fluxer: set up once, then run.
    .\run.ps1          make .venv if missing, install fluxer.py, start the bot
    .\run.ps1 -Check   check the token and Ollama, then exit
  The token goes in .env beside this script (copied from example.env on first run).
#>
param([switch]$Check)
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

$py = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path $py)) {
    Write-Host 'Making .venv ...'
    if (Get-Command py -ErrorAction SilentlyContinue) { py -3.12 -m venv .venv }
    else { python -m venv .venv }
    & $py -m pip install --upgrade pip -q
}
& $py -m pip install -q -r requirements.txt

if (-not (Test-Path '.env')) {
    Copy-Item 'example.env' '.env'
    Write-Host 'Made .env from example.env. Paste the bot token after FLUXER_BOT_TOKEN= and run this again.'
    notepad .env
    exit 1
}

if ($Check) { & $py bot.py --check; exit $LASTEXITCODE }
& $py bot.py
