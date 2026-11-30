# Admin-only checks for the Python that PC Monitor's GPU helper runs elevated (DESIGN.md F20,
# PCM-GPU-005, PCM-GPU-011). Dot-sourced by gpu_setup.ps1; tested on Windows CI by
# tests/system/test_gpu_windows.py.

$script:Trusted = 'S-1-5-18', 'S-1-5-32-544', 'S-1-3-0',
    'S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464'  # SYSTEM, Administrators, CREATOR OWNER, TrustedInstaller
# Write bits only (WriteData/CreateFiles, AppendData/CreateDirectories, WriteExtendedAttributes,
# DeleteSubdirectoriesAndFiles, WriteAttributes, Delete, ChangePermissions, TakeOwnership,
# GENERIC_ALL, GENERIC_WRITE): composite names like Modify also contain read bits.
$script:WriteBits = 0x2 -bor 0x4 -bor 0x10 -bor 0x40 -bor 0x100 -bor 0x10000 -bor 0x40000 -bor 0x80000 -bor 0x10000000 -bor 0x40000000

# Why one file or folder is not admin-only, or $null when it is.
function Test-AdminOnlyItem([string]$Path) {
    # SIDs straight from the security descriptor: translating names can fail for accounts
    # Windows can't name, which must not read as "trusted" or crash the check (PCM-GPU-014).
    $sidType = [Security.Principal.SecurityIdentifier]
    # Not Get-Acl: its module can fail to load when a PowerShell 7 module path is inherited,
    # as on the GitHub Windows runner (PCM-GPU-014). The .NET call needs no module.
    $acl = (Get-Item -LiteralPath $Path -Force).GetAccessControl()
    foreach ($r in $acl.GetAccessRules($true, $true, $sidType)) {
        if ($r.AccessControlType -ne 'Allow' -or -not ([int64]$r.FileSystemRights -band $script:WriteBits)) { continue }
        $sid = $r.IdentityReference.Value
        if ($script:Trusted -notcontains $sid) { return "$sid can change $Path" }
    }
    $owner = $acl.GetOwner($sidType).Value
    if ($script:Trusted -notcontains $owner) { return "$Path is owned by $owner" }
    return $null
}

# The folder and everything under it that the helper's Python can load: pythonw.exe, the
# standard library and DLLs. A child can carry its own ACL or owner, so each item is checked,
# not just the folder. Links are refused: their targets would need checking too. Skipped,
# because the helper's Python never loads them (gpu_setup.ps1 starts it with -S and a
# pycache_prefix): every __pycache__ folder (an elevated Python run writes cache files there
# that belong to the person, PCM-GPU-011) and Lib\site-packages.
function Test-AdminOnlyTree([string]$Dir) {
    if ((Get-Item -LiteralPath $Dir -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) { return "$Dir is a link" }
    return Test-AdminOnlyTreeUnder $Dir (Join-Path $Dir 'Lib\site-packages')
}

function Test-AdminOnlyTreeUnder([string]$Dir, [string]$Site) {
    $why = Test-AdminOnlyItem $Dir
    if ($why) { return $why }
    foreach ($i in Get-ChildItem -LiteralPath $Dir -Force) {
        if ($i.Attributes -band [IO.FileAttributes]::ReparsePoint) { return "$($i.FullName) is a link" }
        if ($i.PSIsContainer -and ($i.Name -eq '__pycache__' -or $i.FullName -eq $Site)) { continue }
        if ($i.PSIsContainer) { $why = Test-AdminOnlyTreeUnder $i.FullName $Site } else { $why = Test-AdminOnlyItem $i.FullName }
        if ($why) { return $why }
    }
    return $null
}

# A virtual environment (pyvenv.cfg) or a ._pth file points Python at code outside the folder
# that was checked, so setup refuses them (PCM-GPU-013).
function Test-PlainPython([string]$Dir) {
    foreach ($cfg in (Join-Path $Dir 'pyvenv.cfg'), (Join-Path (Split-Path $Dir) 'pyvenv.cfg')) {
        if (Test-Path -LiteralPath $cfg) { return "$Dir is a virtual environment ($cfg)" }
    }
    $pth = Get-ChildItem -LiteralPath $Dir -Filter '*._pth' -Force -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($pth) { return "$($pth.FullName) sets Python's search path" }
    return $null
}

# The helper runs from a private copy of the interpreter and standard library under
# Program Files, owned by Administrators and writable only by them, so nothing done to the
# original installation after setup (a person-owned file an elevated run creates later, say)
# reaches the elevated task (PCM-GPU-013). Left out: caches, site-packages, tests, IDLE, Tk,
# tools and docs, which the helper never uses.
function Copy-PrivatePython([string]$Src, [string]$Dst) {
    New-EmptyFolder $Dst
    & robocopy.exe $Src $Dst /E /NFL /NDL /NJH /NJS /NP /XJ `
        /XD __pycache__ site-packages test idlelib tkinter turtledemo Scripts Tools Doc include libs tcl `
        /XF *.pyc *._pth pyvenv.cfg | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "could not copy Python to $Dst (robocopy $LASTEXITCODE)" }
    Protect-AdminOnly $Dst
}

# An empty folder at $Path: whatever was there is removed first (a cache folder could hold
# planted bytecode, PCM-GPU-015). A link there is refused rather than followed.
function New-EmptyFolder([string]$Path) {
    if (Test-Path -LiteralPath $Path) {
        if ((Get-Item -LiteralPath $Path -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) {
            throw "$Path is a link"
        }
        Remove-Item -LiteralPath $Path -Recurse -Force
    }
    New-Item -ItemType Directory -Path $Path | Out-Null
}

# $Dir and everything in it owned by Administrators, writable only by Administrators and
# SYSTEM, readable by Users. Files an elevated run creates belong to the person who ran it,
# who could then change them (PCM-GPU-011), so everything setup writes goes through this.
function Protect-AdminOnly([string]$Dir) {
    & icacls.exe $Dir /setowner '*S-1-5-32-544' /T /C /Q | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "could not give $Dir to Administrators" }
    & icacls.exe $Dir /inheritance:r /grant:r '*S-1-5-32-544:(OI)(CI)F' '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-545:(OI)(CI)RX' /Q | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "could not protect $Dir" }
    if (Get-ChildItem -LiteralPath $Dir -Force) {
        & icacls.exe (Join-Path $Dir '*') /reset /T /C /Q | Out-Null
        if ($LASTEXITCODE -ne 0) { throw "could not protect the files under $Dir" }
    }
}
