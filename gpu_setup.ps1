# One-time setup for PC Monitor's GPU controls (DESIGN.md F20). Started elevated by
# server.py when the person clicks "Enable GPU controls" (one Windows approval prompt).
# Installs the helper where only administrators can change it, and registers the task
# "PC Monitor GPU" that runs it with highest privileges at logon and on request.
param(
    [Parameter(Mandatory = $true)][string]$Source,     # the app folder
    [Parameter(Mandatory = $true)][string]$Pythonw,    # pythonw.exe to run the helper
    [Parameter(Mandatory = $true)][string]$User        # DOMAIN\user the task runs for
)
$ErrorActionPreference = 'Stop'
$log = Join-Path $env:ProgramData 'PC Monitor\gpu_setup.log'
New-Item -ItemType Directory -Force (Split-Path $log) | Out-Null
Start-Transcript -Path $log -Force | Out-Null
try {
    $dest = Join-Path $env:ProgramFiles 'PC Monitor'
    New-Item -ItemType Directory -Force $dest | Out-Null
    foreach ($f in 'gpu_helper.py', 'gpu_control.py', 'gpu_fans.py') {
        Copy-Item -Force (Join-Path $Source $f) (Join-Path $dest $f)
    }
    if (-not (Test-Path $Pythonw)) { throw "pythonw not found: $Pythonw" }
    $action = New-ScheduledTaskAction -Execute $Pythonw `
        -Argument ('"{0}" apply' -f (Join-Path $dest 'gpu_helper.py')) -WorkingDirectory $dest
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User $User
    $principal = New-ScheduledTaskPrincipal -UserId $User -LogonType Interactive -RunLevel Highest
    $set = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
        -ExecutionTimeLimit (New-TimeSpan -Minutes 2) -MultipleInstances IgnoreNew
    Register-ScheduledTask -TaskName 'PC Monitor GPU' -Action $action -Trigger $trigger `
        -Principal $principal -Settings $set -Force | Out-Null
    # Watchdog: every minute, fans back to driver auto if the server stopped driving them.
    $wAction = New-ScheduledTaskAction -Execute $Pythonw `
        -Argument ('"{0}" watchdog' -f (Join-Path $dest 'gpu_helper.py')) -WorkingDirectory $dest
    $wTrigger = New-ScheduledTaskTrigger -Once -At (Get-Date) `
        -RepetitionInterval (New-TimeSpan -Minutes 1)
    Register-ScheduledTask -TaskName 'PC Monitor GPU watchdog' -Action $wAction -Trigger $wTrigger `
        -Principal $principal -Settings $set -Force | Out-Null
    'ok'
} finally {
    Stop-Transcript | Out-Null
}
