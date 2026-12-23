# MSI GT60 hacks

Things that can be changed on an **MSI GT60 2OC/2OD (board MS-16F4)** without
flashing a modified BIOS:

| Hack | Guide |
|---|---|
| Show the hidden BIOS menus (Advanced, overclocking, power, PCH, SA, Secure Boot key management) by changing one EFI variable from Linux or Windows | [docs/unlock-menus.md](docs/unlock-menus.md) |
| Undervolt the CPU and set a real package power limit with clamp (the BIOS options for both don't work); find your own stable offsets with an automatic, crash-safe test | [docs/cpu-tuning.md](docs/cpu-tuning.md) |
| Custom fan curve in the embedded controller, applied at every boot (Linux and Windows) | [docs/fan-curve.md](docs/fan-curve.md) |
| Keyboard colours per zone, the firmware's breathe/wave/dual animations, and effects the firmware can't do: music visualiser, key-press flashes, temperatures, screen colours | [docs/keyboard-lights.md](docs/keyboard-lights.md) |
| Install the 2023 Microsoft Secure Boot keys and the current dbx from BIOS setup (runtime updates freeze this laptop) | [docs/secure-boot-keys.md](docs/secure-boot-keys.md) |
| Every BIOS page and setting, visible and hidden, with its EFI variable offset | [docs/bios-menu.md](docs/bios-menu.md) |
| Flash protection, VBIOS, VT-d and what is still out of reach | [docs/firmware-notes.md](docs/firmware-notes.md) |

Tested on:

| | |
|---|---|
| Laptop | MSI GT60 2OC/2OD, board MS-16F4 |
| BIOS | AMI Aptio 4, **E16F4IMS.51A** (2015-01-20) |
| EC firmware | **16F4EMS1 Ver5.17** (12/04/2014) |
| CPU / chipset | i7-4700MQ (Haswell) / HM87, GTX 780M (Optimus) |
| OS | Ubuntu (kernel 6.8 and 7.0), Windows 11 |

Other MSI laptops of the same era probably have the same `MSIHiddenFun`
variable, and other 16F-series boards have a similar EC fan table, but the
values here are only known to be right for the combination above. The tools
check the EC firmware and the variable layout and refuse to write when they
don't match.

## Warnings

You do all of this at your own risk. In particular:

- **The unlocked BIOS pages can make the laptop unbootable** or leave it
  without a picture (voltages, memory timings, graphics switching, display
  outputs). Change one setting at a time. Know how to reset CMOS (unplug AC,
  remove the battery, hold the power button ~30 s) before you start.
- **Don't set voltage offsets in the BIOS.** On E16F4IMS.51A any negative
  offset, even −10 mV, makes the boot fail and resets *all* BIOS settings.
  Undervolt from the OS instead.
- **Undervolt values depend on the individual CPU.** The −95 mV (core and
  cache) and −115 mV (iGPU) under test here may crash yours. Deeper values
  passed every load test here and still crashed in daily use. Test your own with
  `tools/uvtest.py` (see [cpu-tuning.md](docs/cpu-tuning.md)).
- **The 7th fan-curve temperature is the EC's emergency shutdown point.** A
  wrong value turns the laptop off within seconds of applying it, or lets the
  CPU run past its limit. Fan profiles made for other boards (e.g. the GT60 0NC
  / 16F2 profiles circulating on forums) set it wrong for this one.
- **Secure Boot key changes** can leave Windows asking for the BitLocker
  recovery key, or stop the laptop from booting with Secure Boot on. Have the
  recovery key and a backup of your current keys.
- **Firmware dumps are personal.** A BIOS dump or an EFI variable copy contains
  your Windows product key (ACPI MSDM table), serial numbers and MAC
  addresses. Don't post them.
- Writing EC RAM and MSRs needs root, bypasses the vendor's limits, and taints
  the kernel (`CPU_OUT_OF_SPEC`). Kernel lockdown (Secure Boot with shim
  validation on) blocks these writes on Linux.

## Quick start (Linux)

```
# 1. Hidden BIOS menus (then reboot into setup)
V=/sys/firmware/efi/efivars/MSIHiddenFun-2a28a81a-dcbf-42f2-8366-b92fa64fe7f7
sudo chattr -i $V && printf '\x07\x00\x00\x00\x02' | sudo tee $V > /dev/null

# 2. Power limit with clamp + undervolt, at boot and after resume
sudo systemctl disable --now thermald      # it restores the 200 W limit
sudo sh systemd/install-plclamp.sh --pl1 23 --pl2 28 --tau 4
# values for the author's CPU: find yours with tools/uvtest.py first, these may crash it
sudo sh systemd/install-undervolt.sh --core -95 --cache -95 --gpu -115

# 3. Fan curve at every boot
sudo sh systemd/install-ecfan.sh fan-profiles/balanced.rw

# 4. Keyboard colours (docs/keyboard-lights.md)
sudo sh systemd/install-kbdrgb.sh
kbdrgb --save left=ff0000 middle=ff8000 right=ffff00
```

Read the guides before running these: each one explains what to check first.

## Repository

| Path | What |
|---|---|
| `tools/msihiddenfun.ps1` | Show/hide the BIOS menus from Windows |
| `tools/undervolt.py` | CPU core/cache/GPU voltage offsets (MSR 0x150) |
| `tools/plclamp.py` | Package power limits PL1/PL2 with clamp (MSR 0x610) |
| `tools/uvtest.py` | Undervolt stability test: sweeps one voltage plane with mprime, stress-ng and a GPU check, survives crashes, suggests values |
| `tools/gpuverify.c` | Bit-exact compute and render check on the Intel GPU, catches undervolt artifacts (used by `uvtest.py`, also runs alone) |
| `tools/ecfan.py` | Show and set the EC fan curve, with safety checks |
| `tools/kbdrgb.py` | Keyboard colours per zone, firmware animations, and a daemon that keeps custom colours ([guide](docs/keyboard-lights.md)) |
| `tools/kbdfx.py` | Keyboard effects: music visualiser, key-press flashes, temperatures, screen colours |
| `tools/mkdbxesl.py` | Build the dbx hashes missing from your dbx as an ESL file |
| `tools/ifrdump.py`, `tools/biosmenu.py` | Decode the AMI setup IFR and rebuild the menu tree (`docs/bios-menu.md`) |
| `systemd/` | Services and install scripts for the three Linux tools |
| `windows/install-ecfan-task.ps1` | Apply a fan profile at every Windows logon with RW-Everything |
| `fan-profiles/balanced.rw` | Fan curve for this EC (RW-Everything `.rw` format) |

## License

[0BSD](LICENSE). No warranty.
