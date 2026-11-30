<#
.SYNOPSIS
    Show or change the MSI "MSIHiddenFun" EFI variable from Windows, which
    unhides the advanced BIOS setup menus on the MSI GT60 2OC/2OD (MS-16F4).

.DESCRIPTION
    MSIHiddenFun (GUID 2A28A81A-DCBF-42F2-8366-B92FA64FE7F7) is a 1-byte,
    non-authenticated EFI variable with attributes 0x7 (NV+BS+RT). The setup
    hides its advanced menus when the value is 1. Writing 2 shows them; writing 0
    does not work because the firmware resets 0 to 1 at boot.

    The script only touches this one variable and refuses to write unless the
    existing variable looks exactly as expected (1 byte, attributes 0x7, value
    1 or 2). It never creates the variable.

    Needs an elevated PowerShell (Run as administrator) and a UEFI (not CSM /
    legacy) Windows installation.

.PARAMETER Action
    show   - print the current value (default; changes nothing)
    unlock - write 2 (advanced menus shown)
    lock   - write 1 (advanced menus hidden, factory state)

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\msihiddenfun.ps1
    powershell -ExecutionPolicy Bypass -File .\msihiddenfun.ps1 unlock
#>
param(
    [ValidateSet('show', 'unlock', 'lock')]
    [string]$Action = 'show'
)

$ErrorActionPreference = 'Stop'

$Name = 'MSIHiddenFun'
$Guid = '{2A28A81A-DCBF-42F2-8366-B92FA64FE7F7}'
$ExpectedAttr = 7   # NON_VOLATILE | BOOTSERVICE_ACCESS | RUNTIME_ACCESS

Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;

public static class MsiEfiVar {
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern uint GetFirmwareEnvironmentVariableExW(string name, string guid,
        byte[] buffer, uint size, out uint attributes);

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern bool SetFirmwareEnvironmentVariableExW(string name, string guid,
        byte[] value, uint size, uint attributes);

    [DllImport("advapi32.dll", SetLastError = true)]
    static extern bool OpenProcessToken(IntPtr process, uint access, out IntPtr token);

    [DllImport("advapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern bool LookupPrivilegeValueW(string system, string name, out long luid);

    [DllImport("advapi32.dll", SetLastError = true)]
    static extern bool AdjustTokenPrivileges(IntPtr token, bool disableAll,
        ref TokenPrivileges newState, int length, IntPtr previous, IntPtr returnLength);

    [DllImport("kernel32.dll")]
    static extern IntPtr GetCurrentProcess();

    [DllImport("kernel32.dll")]
    static extern bool CloseHandle(IntPtr handle);

    [StructLayout(LayoutKind.Sequential, Pack = 1)]
    struct TokenPrivileges { public int Count; public long Luid; public int Attributes; }

    // Administrators hold SeSystemEnvironmentPrivilege, but it is disabled
    // until a process enables it. Returns 0 or a Win32 error code.
    public static int EnablePrivilege() {
        IntPtr token;
        if (!OpenProcessToken(GetCurrentProcess(), 0x0028 /* ADJUST | QUERY */, out token))
            return Marshal.GetLastWin32Error();
        try {
            TokenPrivileges tp = new TokenPrivileges { Count = 1, Attributes = 2 /* ENABLED */ };
            if (!LookupPrivilegeValueW(null, "SeSystemEnvironmentPrivilege", out tp.Luid))
                return Marshal.GetLastWin32Error();
            if (!AdjustTokenPrivileges(token, false, ref tp, 0, IntPtr.Zero, IntPtr.Zero))
                return Marshal.GetLastWin32Error();
            return Marshal.GetLastWin32Error();   // 1300 = not held (not elevated)
        } finally {
            CloseHandle(token);
        }
    }

    // Returns the Win32 error (0 on success); data/attributes are out values.
    public static int Read(string name, string guid, out byte[] data, out uint attributes) {
        byte[] buf = new byte[64];
        uint n = GetFirmwareEnvironmentVariableExW(name, guid, buf, (uint)buf.Length, out attributes);
        if (n == 0) { data = null; return Marshal.GetLastWin32Error(); }
        data = new byte[n];
        Array.Copy(buf, data, n);
        return 0;
    }

    public static int Write(string name, string guid, byte value, uint attributes) {
        if (!SetFirmwareEnvironmentVariableExW(name, guid, new byte[] { value }, 1, attributes))
            return Marshal.GetLastWin32Error();
        return 0;
    }
}
'@

function Get-Win32Message([int]$code) {
    $hint = switch ($code) {
        1     { ' (Windows is not booted in UEFI mode, or firmware variables are unsupported)' }
        203   { ' (variable not found: this BIOS does not have MSIHiddenFun)' }
        1300  { ' (not elevated: run PowerShell as administrator)' }
        1314  { ' (privilege not held: run PowerShell as administrator)' }
        default { '' }
    }
    "Win32 error $code`: $((New-Object ComponentModel.Win32Exception $code).Message)$hint"
}

function Read-HiddenFun {
    $data = $null; $attr = [uint32]0
    $err = [MsiEfiVar]::Read($Name, $Guid, [ref]$data, [ref]$attr)
    if ($err -ne 0) { throw "Reading $Name failed. $(Get-Win32Message $err)" }
    [pscustomobject]@{ Data = $data; Attributes = $attr }
}

function Show-HiddenFun($v) {
    $hex = ($v.Data | ForEach-Object { '{0:X2}' -f $_ }) -join ' '
    $state = switch ($v.Data[0]) {
        1 { 'locked (advanced menus hidden)' }
        2 { 'UNLOCKED (advanced menus shown)' }
        0 { 'locked (0 is reset to 1 by the firmware at boot)' }
        default { 'unexpected value' }
    }
    Write-Host ("{0}: size={1} attributes=0x{2:X} data={3} -> {4}" -f
        $Name, $v.Data.Length, $v.Attributes, $hex, $state)
}

$err = [MsiEfiVar]::EnablePrivilege()
if ($err -ne 0) { throw "Cannot enable SeSystemEnvironmentPrivilege. $(Get-Win32Message $err)" }

$before = Read-HiddenFun
Show-HiddenFun $before
if ($Action -eq 'show') { return }

# Refuse anything that does not look like the variable this was tested on.
if ($before.Data.Length -ne 1 -or $before.Attributes -ne $ExpectedAttr -or
    $before.Data[0] -notin 0, 1, 2) {
    throw "Refusing to write: expected 1 byte with attributes 0x7 and value 0, 1 or 2. " +
          "This BIOS may use the variable differently."
}

$target = if ($Action -eq 'unlock') { [byte]2 } else { [byte]1 }
if ($before.Data[0] -eq $target) {
    Write-Host 'Already set; nothing to do.'
    return
}

$err = [MsiEfiVar]::Write($Name, $Guid, $target, $ExpectedAttr)
if ($err -ne 0) { throw "Writing $Name failed. $(Get-Win32Message $err)" }

$after = Read-HiddenFun
Show-HiddenFun $after
if ($after.Data.Length -ne 1 -or $after.Data[0] -ne $target) {
    throw 'Read-back does not match what was written.'
}
Write-Host 'Done. Reboot into the BIOS setup to see the change: shutdown /r /fw /t 0'
