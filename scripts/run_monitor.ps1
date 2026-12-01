# One morning run, as Task Scheduler starts it: runs the monitor from this repo's venv,
# writes everything it prints plus the exit code to logs\, and exits with the monitor's
# exit code (0 OK / first check, 1 needs attention, 2 error) so Task Scheduler's
# "Last Run Result" shows it too.
#
# No --send yet: the card is written to reports\ as a dry run (CLAUDE.md rule 3).
# You can also run this by hand:  .\scripts\run_monitor.ps1

$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent $PSScriptRoot
Set-Location $repo

$logDir = Join-Path $repo "logs"
New-Item -ItemType Directory -Force $logDir | Out-Null
$log = Join-Path $logDir ("run_{0}.log" -f (Get-Date -Format "yyyy-MM-dd_HHmmss"))

$env:PYTHONIOENCODING = "utf-8"
$python = Join-Path $repo ".venv\Scripts\python.exe"

# cmd /c merges stderr into stdout without PowerShell 5.1 turning stderr lines into errors.
$output = & cmd /c "`"$python`" -m freshness_monitor run 2>&1"
$code = $LASTEXITCODE

$lines = @("Started (laptop time): $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')") + $output + @("Exit code: $code")
$lines | Out-File -FilePath $log -Encoding utf8

# Keep 60 days of logs.
Get-ChildItem $logDir -Filter "run_*.log" |
    Where-Object { $_.LastWriteTime -lt (Get-Date).AddDays(-60) } |
    Remove-Item -Force

exit $code
