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
    $acl = Get-Acl -LiteralPath $Path
    foreach ($r in $acl.Access) {
        if ($r.AccessControlType -ne 'Allow' -or -not ([int64]$r.FileSystemRights -band $script:WriteBits)) { continue }
        $sid = $r.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value
        if ($script:Trusted -notcontains $sid) { return "$($r.IdentityReference) can change $Path" }
    }
    $owner = (New-Object Security.Principal.NTAccount $acl.Owner).Translate([Security.Principal.SecurityIdentifier]).Value
    if ($script:Trusted -notcontains $owner) { return "$Path is owned by $($acl.Owner)" }
    return $null
}

# Cache files (.pyc) written by an elevated Python run belong to the person who ran it, since
# Windows makes the creator the owner, and an owner can always change a file's permissions.
# Setup (already elevated) gives such items to Administrators. It changes only the owner,
# never the permissions, and logs each one; anything a non-administrator can write to is
# still refused by Test-AdminOnlyTree (PCM-GPU-011, found on the Office PC: 17 .pyc files).
function Repair-AdminOnlyOwners([string]$Dir) {
    foreach ($p in @($Dir) + @(Get-ChildItem -LiteralPath $Dir -Recurse -Force | ForEach-Object FullName)) {
        $owner = (Get-Acl -LiteralPath $p).Owner
        $sid = (New-Object Security.Principal.NTAccount $owner).Translate([Security.Principal.SecurityIdentifier]).Value
        if ($script:Trusted -contains $sid) { continue }
        & icacls.exe $p /setowner '*S-1-5-32-544' /Q | Out-Null
        if ($LASTEXITCODE -ne 0) { throw "could not give $p to Administrators" }
        "owner of $p changed from $owner to Administrators"
    }
}

# The folder and everything under it (pythonw.exe, the standard library, DLLs and
# site-packages, whose .pth files run at startup even with -I). A child can carry its own
# ACL, so each item is checked, not just the folder. Links are refused: their targets
# would need checking too.
function Test-AdminOnlyTree([string]$Dir) {
    $why = Test-AdminOnlyItem $Dir
    if ($why) { return $why }
    foreach ($i in Get-ChildItem -LiteralPath $Dir -Recurse -Force) {
        if ($i.Attributes -band [IO.FileAttributes]::ReparsePoint) { return "$($i.FullName) is a link" }
        $why = Test-AdminOnlyItem $i.FullName
        if ($why) { return $why }
    }
    return $null
}
