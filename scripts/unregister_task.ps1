# Remove the morning check from Windows Task Scheduler. Run it yourself:
#     .\scripts\unregister_task.ps1
# Logs, reports and state in this repo are kept.

param([string]$TaskName = "data-freshness-monitor")

$ErrorActionPreference = "Stop"
if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Output "Removed '$TaskName'."
} else {
    Write-Output "No task called '$TaskName'; nothing to remove."
}
