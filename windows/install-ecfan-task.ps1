<#
.SYNOPSIS
    Apply an EC fan profile (.rw) with RW-Everything at every Windows logon.

.DESCRIPTION
    The Windows counterpart of systemd/install-ecfan.sh. The EC loses the fan table on
    reboot, so the profile has to be written again at each boot. This script
    copies the profile to %ProgramData%\gt60-ecfan\profile.rw (adding a final
    >RwExit so RW closes when done) and registers the scheduled task
    "GT60 EC fan profile". The task runs Rw.exe at logon of the current user with
    highest privileges, so there is no UAC prompt.

    Run from an elevated PowerShell. Unlike tools/ecfan.py, RW-Everything does
    not check the EC firmware or the curve: only use profiles made for this EC
    (16F4EMS1).

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\windows\install-ecfan-task.ps1
    powershell -ExecutionPolicy Bypass -File .\windows\install-ecfan-task.ps1 -FanProfile .\fan-profiles\my-profile.rw
    powershell -ExecutionPolicy Bypass -File .\windows\install-ecfan-task.ps1 -Uninstall
#>
param(
    [string]$FanProfile = (Join-Path $PSScriptRoot '..\fan-profiles\balanced.rw'),
    [string]$RwPath,
    [switch]$Uninstall
)

$ErrorActionPreference = 'Stop'
$TaskName = 'GT60 EC fan profile'
$Dir = Join-Path $env:ProgramData 'gt60-ecfan'
$Dest = Join-Path $Dir 'profile.rw'

$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) { throw 'Run this from an elevated PowerShell (Run as administrator).' }

if ($Uninstall) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
    Remove-Item -Recurse -Force $Dir -ErrorAction SilentlyContinue
    Write-Host "Removed task '$TaskName' and $Dir. The current fan table stays until the next reboot."
    return
}

if (-not $RwPath) {
    $RwPath = @(
        "${env:ProgramFiles(x86)}\RW-Everything\Rw.exe",
        "$env:ProgramFiles\RW-Everything\Rw.exe"
    ) | Where-Object { Test-Path $_ } | Select-Object -First 1
    if (-not $RwPath) { throw 'Rw.exe not found; pass -RwPath "C:\...\Rw.exe".' }
}
if (-not (Test-Path $RwPath)) { throw "Rw.exe not found: $RwPath" }

$lines = Get-Content -LiteralPath $FanProfile
$writes = @($lines | Where-Object { $_ -match '^\s*>WEC\s+0x[0-9a-fA-F]+\s+0x[0-9a-fA-F]+' })
if ($writes.Count -eq 0) { throw "No >WEC lines in $FanProfile" }
# Only the two fan tables, as tools/ecfan.py allows.
$allowed = @(0x6A..0x70) + @(0x72..0x78) + @(0x7A..0x7F) + @(0x82..0x88) + @(0x8A..0x90) + @(0x92..0x97)
foreach ($w in $writes) {
    $addr = [Convert]::ToInt32(($w -split '\s+' | Where-Object { $_ })[1], 16)
    if ($addr -notin $allowed) { throw ("Refusing: {0} writes 0x{1:X2}, outside the fan table" -f $FanProfile, $addr) }
}
if (-not ($lines | Where-Object { $_ -match '^\s*>RwExit' })) { $lines += '>RwExit' }

New-Item -ItemType Directory -Force $Dir | Out-Null
Set-Content -LiteralPath $Dest -Value $lines -Encoding ascii

$user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$action = New-ScheduledTaskAction -Execute $RwPath -Argument "/Nologo /Min /Command=`"$Dest`""
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 2) -StartWhenAvailable
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Principal $principal `
    -Settings $settings -Description "Applies $Dest to the EC with RW-Everything (MSI_GT60_hacks)" -Force | Out-Null

Write-Host "Installed task '$TaskName' for $user"
Write-Host "  runs:    `"$RwPath`" /Nologo /Min /Command=`"$Dest`""
Write-Host "  profile: $FanProfile ($($writes.Count) EC writes)"
Write-Host "Run it now with: schtasks /Run /TN `"$TaskName`""
