# Fan curve (embedded controller)

The BIOS has fan options (*Thermal Configuration › Platform Thermal
Configuration*, active trip points and fan speeds), but they do nothing here:
the DSDT has no ACPI fan and no active trip points. The fan is run by the
embedded controller (an ENE 8051-based EC, firmware `16F4EMS1 Ver5.17`), which
keeps its fan curves in its RAM. They can be rewritten from the OS, but **they
are lost at every reboot**, so a profile has to be applied at each boot.

## How the EC runs the fan

Two 7-level curves, CPU and GPU. The laptop's single fan runs at the higher of
the two speeds.

| EC register | CPU | GPU |
|---|---|---|
| Current temperature (°C) | 0x68 | 0x80 |
| Current fan speed (%) | 0x71 | 0x89 |
| Temperatures 1–6: step **up** from level L when temp ≥ temperature L | 0x6A–0x6F | 0x82–0x87 |
| **Temperature 7: critical trip** (stock 100 °C) | **0x70** | **0x88** |
| Fan speed (%) for levels 1–7 | 0x72–0x78 | 0x8A–0x90 |
| Hysteresis 1–6: step **down** from level L+1 only when temp ≤ temperature L − hysteresis L | 0x7A–0x7F | 0x92–0x97 |

Below the first temperature the fan runs at the level-1 speed. The EC moves one
level per pass (about once a second). The GPU curve only runs while the
discrete GPU is powered. Cooler Boost (0x98 bit 7) forces 100 %.

Stock curve (EC 5.17):

| | 1 | 2 | 3 | 4 | 5 | 6 | 7 |
|---|---|---|---|---|---|---|---|
| CPU °C | 52 | 64 | 76 | 88 | 93 | 95 | 100 |
| CPU fan % | 32 | 32 | 35 | 45 | 50 | 66 | 76 |
| GPU °C | 52 | 64 | 76 | 87 | 90 | 95 | 100 |
| GPU fan % | 32 | 32 | 42 | 55 | 66 | 76 | 100 |

### The critical trip

**The 7th temperature is not just the last fan step.** When the temperature
stays at or above it for about 9 passes, the EC raises an ACPI event, the DSDT
makes the thermal zone report 110 °C, and the OS shuts down immediately. So:

- set too low, the laptop turns off seconds after applying the profile;
- set too high, the emergency shutdown comes after the CPU's own limits.

`tools/ecfan.py` refuses a 7th temperature outside 90–105 °C, fan speeds or
temperatures that don't rise, hysteresis outside 1–15 °C, writes outside the
fan tables, and any EC firmware other than `16F4EMS1`.

## Profile

[`fan-profiles/balanced.rw`](../fan-profiles/balanced.rw): quiet below 68 °C,
45 % for sustained load, more fan only for real heat, with hysteresis so the
fan comes back down after a short burst.

| CPU level | 1 | 2 | 3 | 4 | 5 | 6 | 7 |
|---|---|---|---|---|---|---|---|
| Fan % | 20 | 22 | 28 | 36 | 45 | 58 | 76 |
| Up at °C | – | 55 | 68 | 76 | 82 | 92 | 95 |
| Down at °C | – | 50 | 63 | 72 | 78 | 89 | 91 |

GPU: 20/21/26/38/53/84/100 %, up at 52/64/76/87/90/95 °C. Critical trip 100 °C
on both. With the 23/28 W power limit from [cpu-tuning.md](cpu-tuning.md), an
8-thread load settles at 84–85 °C with the fan at 45 %. Above 45 % the fan
barely helps: going to 58 % cools only 2–3 °C, because the heatsink is the
limit.

The `.rw` format is RW-Everything's command file (`>WEC address value` lines),
as used by Pherein's "Fan Control Tools" for MSI notebooks (Fan Profile
Applier; [tutorial, in French, archived](https://web.archive.org/web/20150502101153/http://portables4gamers.com/forum/topic/20998-tuto-comment-utiliser-le-fan-control-tools-by-pherein/)).
Those tools are no longer downloadable, but they aren't needed: `ecfan.py`
and the Windows task below do the same.
This profile started from the GT60 0NC (board 16F2, notebook file `16F2-12`)
"Quieter" profile of those tools, adapted to this EC's thresholds, top speeds
and hysteresis. **Don't apply the 16F2 profiles to a 16F4 as they are:** they
move the critical trip to 110 °C, and the 16F2 "Max" profile sets it to 30 °C,
which shuts the laptop down within seconds. `ecfan.py` refuses all of them.

To make your own profile, copy `balanced.rw`, change the values (hex), and let
`ecfan.py apply` (without `--yes`) check it.

## Linux

Reading needs `ec_sys`; writing needs it loaded with write support, and no
kernel lockdown (see [cpu-tuning.md](cpu-tuning.md#linux)).

```
sudo modprobe -r ec_sys; sudo modprobe ec_sys write_support=1
sudo python3 tools/ecfan.py show
sudo python3 tools/ecfan.py apply fan-profiles/balanced.rw          # dry run
sudo python3 tools/ecfan.py apply fan-profiles/balanced.rw --yes
sudo python3 tools/ecfan.py apply default --yes                     # stock curve
```

**At every boot:**

```
sudo sh systemd/install-ecfan.sh fan-profiles/balanced.rw
journalctl -b -u gt60-ecfan
```

It copies `ecfan.py` to `/usr/local/sbin/gt60-ecfan` and the profile to
`/usr/local/share/gt60-ecfan/profile.rw` (run it again after changing either).
The service loads `ec_sys` with write support, applies the profile (with all
the checks above) and unloads `ec_sys` again. Remove with
`sudo systemctl disable gt60-ecfan`.

## Windows

[RW-Everything](http://rweverything.com/) applies `.rw` files:
`Rw.exe /Command=FILE`. (If a current version doesn't work, the one from that
era is archived: [RwX64 1.6.4](https://web.archive.org/web/20150502101153/http://rweverything.com/downloads/RwX64V1.6.4.zip).) [`windows/install-ecfan-task.ps1`](../windows/install-ecfan-task.ps1)
registers a scheduled task that does this at every logon with highest
privileges (no UAC prompt). From an elevated PowerShell in the repository:

```
powershell -ExecutionPolicy Bypass -File .\windows\install-ecfan-task.ps1        # fan-profiles\balanced.rw
powershell -ExecutionPolicy Bypass -File .\windows\install-ecfan-task.ps1 -FanProfile .\my.rw
schtasks /Run /TN "GT60 EC fan profile"                                          # apply now
powershell -ExecutionPolicy Bypass -File .\windows\install-ecfan-task.ps1 -Uninstall
```

It copies the profile to `C:\ProgramData\gt60-ecfan\profile.rw` and looks for
`Rw.exe` in Program Files (`-RwPath` to override). It refuses writes outside
the fan tables, but unlike `ecfan.py` **it cannot check the EC firmware or the
curve**: check a new profile with `ecfan.py` on Linux first, or check the 7th
temperatures (0x70, 0x88) by hand.
