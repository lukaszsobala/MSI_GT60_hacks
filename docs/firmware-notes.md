# Firmware notes

What else was found while taking the GT60 2OC/2OD firmware apart. None of this
needs to be done for the other guides.

## VT-d: not possible

The i7-4700MQ has VT-d fused off: `setpci -s 00:00.0 0xe4.l` (CAPID0_A) reads
`0x62800169`, and bit 23 (VT-d disable) is set; Intel ARK also lists VT-d as
"No". The BIOS has a VT-d option (`Setup[0x310]`, already Enabled) and a DMAR
table template, but it hides the option and publishes no DMAR table when the
CPU reports no VT-d. No BIOS setting or mod can change that; only a VT-d
capable CPU (e.g. i7-4800MQ) would.

## Still hidden after the unlock

- **Settings hidden by hardware or other settings** stay hidden. Their values
  can still be written into the `Setup` variable from Linux
  (`/sys/firmware/efi/efivars/Setup-ec87d643-eba4-4bb5-a1e5-3f3e36b20da9`,
  1177 bytes, offsets in [bios-menu.md](bios-menu.md)); the firmware does not
  reset it. **This is the riskiest thing in this repository:** nothing checks
  the value, and a wrong byte can stop the laptop from booting until a CMOS
  reset. Back up the variable first.
- **A factory page** (Main › untitled form, 957 settings, a flat copy of
  nearly everything) is only shown when the volatile `SystemAccess` variable
  is 85, and the "Hidden Function" checkbox needs `SystemAccess` = 2. Nothing in
  this BIOS sets either value, so they need a modified BIOS.
- The Chipset tab is empty in this BIOS.

## Flash protection

| Check | Value | Meaning |
|---|---|---|
| `setpci -s 00:1f.0 0xdc.b` (BIOS_CNTL) | `08` | BIOS Lock (BLE) off, SMM_BWP off |
| flashrom: BIOS region (FREG1) | read-write | host may write it |
| flashrom: protected ranges PR0–PR4 | none | |
| flashrom: FLOCKDN | set | the (empty) protected ranges can't be added |
| Descriptor (FREG0) / ME region (FREG2) | read-only / read-locked | |
| Boot Guard (`rdmsr 0x13a`) | 0 | off |

So the **BIOS region (0x500000–0x7FFFFF) can be read and written from Linux**
with flashrom, which makes a modified BIOS possible without opening the
laptop. Reading is safe:

```
sudo flashrom -p internal --ifd -i fd -i bios -r bios.bin    # twice, compare
```

**Writing can brick the laptop.** If you go there:

- Have a recovery path that doesn't depend on the laptop booting: a 3.3 V SPI
  programmer with a SOIC-8 clip, and a full dump made with it.
- Always modify a *fresh* dump. The BIOS region also holds NVRAM (Setup,
  `MSIHiddenFun`, Secure Boot keys, ...); flashing an older dump rolls it back.
- The write command would be
  `flashrom -p internal --ifd -i bios --noverify-all -w IMAGE`. It was never
  tested on this laptop.
- **Don't share your dump**: it contains your Windows product key (MSDM),
  serial numbers and MAC addresses.

## GPU VBIOS

The GTX 780M's VBIOS can be read from the card's own EEPROM, which is not the
same as the copy the driver usually gets: the system firmware patches the
ACPI `_ROM` copy (display entries, checksum) before handing it over. With the
NVIDIA driver not loaded, `modprobe nouveau config=NvBios=PROM` makes nouveau
read the EEPROM, and the image is then at
`/sys/kernel/debug/dri/<n>/vbios.rom`. Read-only; the card has no UEFI GOP.

## Embedded controller

ENE EC (8051 core) with its firmware in a separate small SPI flash, not in the
BIOS region; firmware `16F4EMS1 Ver5.17`. MSI's EC update image is on the
GT60 2OD support page (Wayback Machine copies); don't run its flasher. Its EC
RAM appears at XDATA 0xF400, so EC register `xx` is XDATA `0xF4xx`. The fan
logic and the critical trip are described in [fan-curve.md](fan-curve.md).

## Rebuilding the menu list

[bios-menu.md](bios-menu.md) was generated from the Setup module's HII data:

```
sudo flashrom -p internal --ifd -i bios -r bios.bin
uefiextract bios.bin all
# the Setup DXE driver's HII section (GUID 97E409E6-4CC1-11D9-81F6-000000000000):
python3 -I tools/biosmenu.py "bios.bin.dump/.../Setup/.../97E409E6-4CC1-11D9-81F6-000000000000/body.bin" \
    --assume SystemAccess:0=0 --assume NBPlatformData:8=0 --md bios-menu.md
python3 -I tools/ifrdump.py ".../body.bin" > setup-ifr.txt    # raw IFR, for details
```

`biosmenu.py` reads current values from efivarfs, so it also works for other
BIOS versions; `uefiextract` is from [UEFITool](https://github.com/LongSoft/UEFITool).
