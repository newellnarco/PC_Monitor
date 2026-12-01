# One-time setup for PC Monitor's GPU controls (DESIGN.md F20). Started elevated by
# server.py when the person clicks "Enable GPU controls" (one Windows approval prompt).
# Installs the helper where only administrators can change it, and registers the task
# "PC Monitor GPU" that runs it with highest privileges at logon and on request, the
# watchdog, and "PC Monitor GPU fans", the elevated fan loop (PCM-GPU-023).
param(
    [Parameter(Mandatory = $true)][string]$Source,     # the app folder
    [Parameter(Mandatory = $true)][string]$Pythonw,    # pythonw.exe to run the helper
    [Parameter(Mandatory = $true)][string]$User        # DOMAIN\user the task runs for
)
$ErrorActionPreference = 'Stop'

# The task runs this Python with highest privileges, so its folder and everything under it
# must be something only administrators can change: otherwise any program running as the
# person could plant code there and have it run elevated (PCM-GPU-005, PCM-GPU-011).
# A per-user Python under AppData fails this; one installed for all users passes.
. (Join-Path $PSScriptRoot 'gpu_acl.ps1')
$log = Join-Path $env:ProgramData 'PC Monitor\gpu_setup.log'
New-Item -ItemType Directory -Force (Split-Path $log) | Out-Null
Start-Transcript -Path $log -Force | Out-Null
# Every task that runs the private Python copy is turned off and stopped before that copy is
# replaced: Windows won't delete a running pythonw.exe, so setup would stop half-way with
# some helper files already new (CodeRabbit PR #20). They are turned back on in `finally`,
# and the fan loop is started again only once everything is installed.
$runtimeTasks = 'PC Monitor GPU fans', 'PC Monitor GPU watchdog', 'PC Monitor GPU'
foreach ($t in $runtimeTasks) {
    if (Get-ScheduledTask -TaskName $t -ErrorAction SilentlyContinue) {
        Disable-ScheduledTask -TaskName $t | Out-Null
        Stop-ScheduledTask -TaskName $t -ErrorAction SilentlyContinue
    }
}
try {
    $dest = Join-Path $env:ProgramFiles 'PC Monitor'
    if (-not (Test-Path -LiteralPath $dest)) { New-Item -ItemType Directory $dest | Out-Null }
    if ((Get-Item -LiteralPath $dest -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) { throw "$dest is a link" }
    foreach ($f in 'gpu_helper.py', 'gpu_control.py', 'gpu_fans.py') {
        Copy-Item -Force (Join-Path $Source $f) (Join-Path $dest $f)
    }
    if (-not (Test-Path $Pythonw)) { throw "pythonw not found: $Pythonw" }
    $src = Split-Path $Pythonw
    $why = Test-PlainPython $src
    if (-not $why) { $why = Test-AdminOnlyTree $src }
    if ($why) { throw "refusing to run $Pythonw elevated: $why. Install Python for all users." }
    # The helper runs from a private, admin-only copy, checked again once made (PCM-GPU-013).
    $runtime = Join-Path $dest 'python'
    Copy-PrivatePython $src $runtime
    $Pythonw = Join-Path $runtime 'pythonw.exe'
    # How the helper's Python starts (PCM-GPU-005, PCM-GPU-011): -I ignores PYTHON* variables,
    # user site-packages and the script's folder; -S skips site-packages and .pth files
    # altogether (the helper needs only the standard library); pycache_prefix makes Python
    # ignore every __pycache__ folder next to the code (cache files there can belong to the
    # person) and look for cache files only in this admin-only folder; -B writes none.
    $cache = Join-Path $dest 'pycache'
    New-EmptyFolder $cache                  # nothing left over in it (PCM-GPU-015)
    $py = '-I -S -B -X "pycache_prefix={0}"' -f $cache
    # Everything the elevated task runs or reads (helper files, Python copy, cache folder) is
    # given to Administrators and checked as a whole before any task is registered (PCM-GPU-015).
    Protect-AdminOnly $dest
    $why = Test-AdminOnlyTree $dest
    if ($why) { throw "$dest is not admin-only: $why" }
    $action = New-ScheduledTaskAction -Execute $Pythonw `
        -Argument ('{0} "{1}" apply' -f $py, (Join-Path $dest 'gpu_helper.py')) -WorkingDirectory $dest
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User $User
    $principal = New-ScheduledTaskPrincipal -UserId $User -LogonType Interactive -RunLevel Highest
    # Queue: a change asked for while the helper is still applying the last one runs right
    # after it, instead of being dropped until the next logon (PCM-GPU-006).
    $set = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
        -ExecutionTimeLimit (New-TimeSpan -Minutes 2) -MultipleInstances Queue
    Register-ScheduledTask -TaskName 'PC Monitor GPU' -Action $action -Trigger $trigger `
        -Principal $principal -Settings $set -Force | Out-Null
    $wSet = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
        -ExecutionTimeLimit (New-TimeSpan -Minutes 2) -MultipleInstances IgnoreNew
    # Watchdog: every minute, fans back to driver auto if the server stopped driving them.
    $wAction = New-ScheduledTaskAction -Execute $Pythonw `
        -Argument ('{0} "{1}" watchdog' -f $py, (Join-Path $dest 'gpu_helper.py')) -WorkingDirectory $dest
    $wTrigger = New-ScheduledTaskTrigger -Once -At (Get-Date) `
        -RepetitionInterval (New-TimeSpan -Minutes 1)
    Register-ScheduledTask -TaskName 'PC Monitor GPU watchdog' -Action $wAction -Trigger $wTrigger `
        -Principal $principal -Settings $wSet -Force | Out-Null
    # Fan loop (PCM-GPU-023): the driver takes fan writes only from an administrator, so the
    # loop runs here, elevated, from logon until logoff. One instance; restarted if it fails.
    $fSet = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
        -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew `
        -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
    $fAction = New-ScheduledTaskAction -Execute $Pythonw `
        -Argument ('{0} "{1}" fans' -f $py, (Join-Path $dest 'gpu_helper.py')) -WorkingDirectory $dest
    Register-ScheduledTask -TaskName 'PC Monitor GPU fans' -Action $fAction -Trigger $trigger `
        -Principal $principal -Settings $fSet -Force | Out-Null
    'ok'
} finally {
    foreach ($t in $runtimeTasks) {
        if (Get-ScheduledTask -TaskName $t -ErrorAction SilentlyContinue) {
            Enable-ScheduledTask -TaskName $t | Out-Null
        }
    }
    # The fan loop was stopped above (an older one kept the old code loaded): start it on
    # the files now installed.
    if (Get-ScheduledTask -TaskName 'PC Monitor GPU fans' -ErrorAction SilentlyContinue) {
        Start-ScheduledTask -TaskName 'PC Monitor GPU fans' -ErrorAction SilentlyContinue
    }
    Stop-Transcript | Out-Null
}
