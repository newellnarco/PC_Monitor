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

# The task runs this Python with highest privileges, so its folder (pythonw and the standard
# library under it) must be one that only administrators can change: otherwise any program
# running as the person could plant code there and have it run elevated (PCM-GPU-005).
# A per-user Python under AppData fails this; one installed for all users passes.
function Test-AdminOnlyFolder([string]$Dir) {
    $trusted = 'S-1-5-18', 'S-1-5-32-544', 'S-1-3-0',
               'S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464'  # SYSTEM, Administrators, CREATOR OWNER, TrustedInstaller
    # write bits only (WriteData/CreateFiles, AppendData/CreateDirectories, WriteExtendedAttributes,
    # DeleteSubdirectoriesAndFiles, WriteAttributes, Delete, ChangePermissions, TakeOwnership,
    # GENERIC_ALL, GENERIC_WRITE): composite names like Modify also contain read bits
    $write = 0x2 -bor 0x4 -bor 0x10 -bor 0x40 -bor 0x100 -bor 0x10000 -bor 0x40000 -bor 0x80000 -bor 0x10000000 -bor 0x40000000
    $acl = Get-Acl -LiteralPath $Dir
    $owner = (New-Object Security.Principal.NTAccount $acl.Owner).Translate([Security.Principal.SecurityIdentifier]).Value
    if ($trusted -notcontains $owner) { return "owned by $($acl.Owner)" }
    foreach ($r in $acl.Access) {
        if ($r.AccessControlType -ne 'Allow' -or -not ([int64]$r.FileSystemRights -band $write)) { continue }
        $sid = $r.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value
        if ($trusted -notcontains $sid) { return "$($r.IdentityReference) can change it" }
    }
    return $null
}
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
    $why = Test-AdminOnlyFolder (Split-Path $Pythonw)
    if ($why) { throw "refusing to run $Pythonw elevated: its folder is not admin-only ($why). Install Python for all users." }
    $action = New-ScheduledTaskAction -Execute $Pythonw `
        -Argument ('-I "{0}" apply' -f (Join-Path $dest 'gpu_helper.py')) -WorkingDirectory $dest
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
        -Argument ('-I "{0}" watchdog' -f (Join-Path $dest 'gpu_helper.py')) -WorkingDirectory $dest
    $wTrigger = New-ScheduledTaskTrigger -Once -At (Get-Date) `
        -RepetitionInterval (New-TimeSpan -Minutes 1)
    Register-ScheduledTask -TaskName 'PC Monitor GPU watchdog' -Action $wAction -Trigger $wTrigger `
        -Principal $principal -Settings $wSet -Force | Out-Null
    'ok'
} finally {
    Stop-Transcript | Out-Null
}
