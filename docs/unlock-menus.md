# Unlocking the hidden BIOS menus

The GT60 2OC/2OD BIOS hides most of its setup: the whole AMI Advanced menu
(PCI, ACPI, CPU, Performance Tuning with overclocking and voltages, PCH-IO,
SATA, Thermal, System Agent with graphics settings), CSM options and Secure
Boot key management. One EFI variable controls this:

| | |
|---|---|
| Variable | `MSIHiddenFun`, GUID `2A28A81A-DCBF-42F2-8366-B92FA64FE7F7` |
| Attributes | 0x7 (non-volatile, boot service, runtime): writable from the OS, Secure Boot does not need to be off |
| Value | 1 byte. **1** = menus hidden (factory), **2** = menus shown |

No flashing is involved, and it can be undone at any time. The value is stored
in the BIOS flash, so it is the same for every OS and survives reboots. It is
reset by a CMOS reset or a BIOS update.

**Before you start:** the unlocked pages contain settings MSI hid for a reason
(CPU and memory overclocking, voltages, power limits, graphics switching,
display outputs). Some of them can leave this Optimus laptop without a picture
or unable to boot. Change one setting at a time, and know how to reset CMOS
(unplug AC, remove the battery, hold the power button ~30 s; or *Restore
Defaults* in setup). If the system drive uses BitLocker, have the recovery key
at hand: the unlock itself changes nothing BitLocker measures, but Secure Boot,
TPM, CSM or boot order changes can trigger the prompt.

## From Linux

As root, booted in UEFI mode:

```
V=/sys/firmware/efi/efivars/MSIHiddenFun-2a28a81a-dcbf-42f2-8366-b92fa64fe7f7
xxd $V                                  # 00000000: 0700 0000 01   (locked)
chattr -i $V
printf '\x07\x00\x00\x00\x02' > $V      # 4 bytes attributes (0x7) + value 2
xxd $V                                  # 00000000: 0700 0000 02
systemctl reboot --firmware-setup
```

If the variable doesn't exist or looks different (not 5 bytes, attributes not
`0700 0000`), stop: this BIOS is different. To hide the menus again, write
`\x01` as the last byte.

## From Windows

[`tools/msihiddenfun.ps1`](../tools/msihiddenfun.ps1) does the same. It needs
nothing else (RW-Everything can't write EFI variables), Windows installed in
UEFI mode, and an administrator account. It only writes if the variable exists
and looks exactly as on the GT60 (1 byte, attributes 0x7, value 0, 1 or 2).

In PowerShell **run as administrator**, in the folder with the script:

```powershell
powershell -ExecutionPolicy Bypass -File .\msihiddenfun.ps1           # show state, changes nothing
powershell -ExecutionPolicy Bypass -File .\msihiddenfun.ps1 unlock    # write 2
shutdown /r /fw /t 0                                                  # reboot into setup
powershell -ExecutionPolicy Bypass -File .\msihiddenfun.ps1 lock      # undo: write 1
```

| Message | Meaning / fix |
|---|---|
| Win32 error 1300 or 1314 | PowerShell is not elevated. |
| Win32 error 1 | Windows booted in legacy/CSM mode; EFI variables need a UEFI boot (*BIOS Mode* in `msinfo32`). |
| Win32 error 203 | No `MSIHiddenFun` variable: this method doesn't apply to your BIOS. |
| `Refusing to write: expected 1 byte ...` | The variable differs from the GT60's. Nothing was changed; don't force it. |
| `running scripts is disabled` | Use the `powershell -ExecutionPolicy Bypass -File ...` form. |

## Why 2 and not 0

- Every MSI hide condition in the setup IFR tests `MSIHiddenFun == 1` exactly
  (561 settings are hidden only by it), so any other value shows the items.
- The Setup DXE driver reads the variable at every boot and, *only if it is 0*,
  writes 1 back. So 0 is undone at the next boot; 2 is left alone.
- Deleting the variable doesn't work either: the setup browser recreates it
  with its default, 1.
- The intended way in, a "Hidden Function" checkbox on the Main page, is only
  shown when the volatile `SystemAccess` variable is 2, and nothing in this
  BIOS sets that value. No hotkey for it was found in this BIOS (the
  often-quoted MSI key combination doesn't appear in AMITSE's key table).

What stays hidden after the unlock (VT-d, the factory page, settings hidden by
hardware conditions) is described in [firmware-notes.md](firmware-notes.md).
Every page and setting is listed in [bios-menu.md](bios-menu.md).
