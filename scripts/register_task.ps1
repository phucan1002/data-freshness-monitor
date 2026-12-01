# Register the morning check in Windows Task Scheduler. Run it yourself, once:
#     .\scripts\register_task.ps1
# Running it again replaces the task. Remove it with .\scripts\unregister_task.ps1
#
# 07:00 Melbourne is 03:00 (AEDT, summer) or 04:00 (AEST, winter) on this laptop (UTC+7).
# Task Scheduler has no Melbourne time zone, so the task starts at both times and at logon.
# The app gates itself: with --send it posts only after 07:00 Melbourne and once per
# Melbourne date. For now there is no --send, so every run is a dry run.

param([string]$TaskName = "data-freshness-monitor")

$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent $PSScriptRoot
$runner = Join-Path $repo "scripts\run_monitor.ps1"

$action = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$runner`"" `
    -WorkingDirectory $repo

$triggers = @(
    New-ScheduledTaskTrigger -Daily -At "03:00"
    New-ScheduledTaskTrigger -Daily -At "04:00"
    New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
)

$settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 15) `
    -MultipleInstances IgnoreNew

$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" `
    -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $triggers `
    -Settings $settings -Principal $principal -Force `
    -Description "Morning data check for client dashboards (dry run). Logs in $repo\logs" | Out-Null

Write-Output "Registered '$TaskName': daily 03:00 and 04:00, and at logon; runs missed starts when the laptop wakes."
Write-Output "Runs only while you are logged on; no password is stored. Logs: $repo\logs"
Write-Output "Try it now:  Start-ScheduledTask -TaskName '$TaskName'"
