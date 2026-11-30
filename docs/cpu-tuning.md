# Undervolt and power limit (i7-4700MQ)

The GT60 has one fan for CPU and GPU, and under sustained all-core load the
stock i7-4700MQ runs into its thermal limit (PROCHOT at 98–100 °C) with the fan
at full speed. Two changes fix this:

- an **undervolt** (core, cache and iGPU voltage offsets): same clock for less
  power,
- a **package power limit with clamp** (PL1): the CPU holds a power budget the
  cooling can remove, instead of bouncing off the temperature limit.

## The BIOS options don't work

The unlocked BIOS ([unlock-menus.md](unlock-menus.md)) has *Advanced ›
Performance Tuning* pages for all of this, but on E16F4IMS.51A:

- **Voltage offsets break the boot.** Any negative value (tested: −10 mV on CPU
  and RING) makes the laptop try to start for ~20 s, power off, and come back
  with *all* BIOS settings at their defaults. Keep every *Voltage Offset* at 0,
  prefix +.
- **Power limits are saved but never applied.** MSR 0x610 reads PL1 200 W /
  28 s and PL2 200 W after boot whatever the BIOS fields say. There is no clamp
  option either.

So both are set from the OS: ThrottleStop on Windows, `tools/undervolt.py` and
`tools/plclamp.py` on Linux. Two BIOS settings must stay at their defaults
(check them once the menus are unlocked):

- *CPU Configuration › Disable OverClocking Lock*: **Enabled**. Otherwise the
  voltage mailbox refuses writes.
- *CPU Configuration › Package TDP Lock Enable*: **Disabled**. Otherwise MSR
  0x610 is locked.

## Values

| Setting | Value used here | Linux |
|---|---|---|
| CPU core offset | −80 mV | `undervolt.py --core -80` |
| CPU cache (ring) offset | −80 mV | `undervolt.py --cache -80` |
| Intel GPU (HD 4600) offset | −30 mV | `undervolt.py --gpu -30` |
| PL1 (long term), clamp on | 23 W | `plclamp.py --pl1 23` (clamp always on) |
| PL1 time window | 4 s | `plclamp.py --tau 4` |
| PL2 (short term) | 28 W | `plclamp.py --pl2 28` |
| Turbo ratios (1/2/3/4 cores) | 34/33/32/32 (stock) | nothing to do |

**The undervolt values are for one specific CPU.** Every chip has a different
voltage margin; −80 mV may freeze yours, or yours may take more. Find your own
values as below. The power limits depend on your cooling (paste, dust, fan
wear, ambient temperature) and on the fan curve
([fan-curve.md](fan-curve.md)); 23/28 W suits the `balanced` curve, 25/30 W
with τ 3 s also works if you accept more heat and fan noise.

### Finding your undervolt

The tool's changes last until reboot, so a crash during testing costs nothing
more than a reboot:

1. Start at `--core -30 --cache -30 --gpu 0`. Move core and cache together
   at first; fine-tune them separately later if you want.
2. Test with a full load (`stress-ng --cpu 8 --timeout 10m`), a lightly
   threaded load, and a few hours of normal use. Undervolt crashes often show at
   idle or under light load, not only under stress.
3. Go down 10 mV at a time. At the first crash, freeze or calculation error,
   go back up by 10–20 mV for a margin.
4. The iGPU offset separately: test with a 3D load on the Intel GPU.
5. Only then install the boot service.

The tool refuses offsets above 0 (no overvolting) and below −125 mV (core,
cache) or −100 mV (GPU).

## Why a power limit with clamp

Measured (TS Bench and `stress-ng --cpu 8`, 25 W PL1, the old quieter fan
curve):

| | Turbo cap 32/28/26/24 | PL1 25 W + clamp |
|---|---|---|
| All-core clock | 2.29 GHz | 2.11 GHz |
| Package power | 27.3 W | 24.9 W |
| Limited by | temperature (PROCHOT at 98 °C) | power limit |
| Hottest core | 97–98 °C | 89–90 °C |

Same efficiency, no thermal throttling, a much quieter fan, and light loads
still get the full 3.4 GHz turbo in bursts (PL2).

The **clamp** is essential: without it the CPU will not go below its 2.4 GHz
base clock to meet PL1, needs more than 25 W at 2.4 GHz all-core, and ends up
throttling on temperature again.

The undervolt adds 13 % all-core clock at the same power (25 W: 2.01 GHz
without, 2.28 GHz with −80/−80/−30 mV). With 23/28 W and the `balanced` fan
curve, 8 threads settle at 84–85 °C, fan 45 %, 2.15 GHz.

Lightly threaded loads (1–2 threads) still reach 97–98 °C on the hottest core
for up to a minute: that is heat density in one core, and more fan doesn't
help. Lower 1–2 core turbo ratios would.

## Linux

**Prerequisites:**

- **thermald must be off.** It records the PL1 it finds at start (the
  firmware's 200 W) and writes it back after a hot spell, so the 23 W limit
  disappears after the first heavy load. The CPU still protects itself
  (PROCHOT), and the EC still runs the fan.

  ```
  sudo systemctl disable --now thermald
  ```

- **No kernel lockdown.** With Secure Boot and shim validation on, the kernel
  blocks MSR writes. Either turn Secure Boot off or disable shim validation
  (`sudo mokutil --disable-validation`, confirm in MokManager at the next boot).
  Both weaken boot security; that's the trade-off.

**Try it** (each tool only prints what it would do unless `--yes`):

```
sudo modprobe msr
sudo python3 tools/plclamp.py show
sudo python3 tools/plclamp.py apply --pl1 23 --pl2 28 --tau 4 --yes
sudo python3 tools/undervolt.py show
sudo python3 tools/undervolt.py apply --core -80 --cache -80 --gpu -30 --yes   # your values
sudo python3 tools/undervolt.py reset --yes                                    # back to 0
```

`plclamp.py` refuses PL1 outside 5–47 W (47 W is the CPU's TDP), PL2 outside
PL1–58 W, and a locked register. `undervolt.py` reads each voltage plane from
the overclocking mailbox (MSR 0x150), changes only the offset, and checks the
read-back. The kernel logs "Write to unrecognized MSR ... tainting
CPU_OUT_OF_SPEC" on the first write; that is expected.

**At every boot and after resume:**

```
sudo sh systemd/install-plclamp.sh --pl1 23 --pl2 28 --tau 4
sudo sh systemd/install-undervolt.sh --core -80 --cache -80 --gpu -30    # your values
journalctl -b -u gt60-plclamp -u gt60-undervolt
```

The scripts copy the tools to `/usr/local/sbin/gt60-plclamp` and
`gt60-undervolt`, store the arguments in `/etc/default/gt60-plclamp` and
`gt60-undervolt`, and do a dry run first (stopping if the values are out of
range). To change the values, run them again. To remove:
`sudo systemctl disable gt60-plclamp gt60-undervolt` (the values stay until
reboot).

**If the undervolt is unstable at boot:** in GRUB press `e`, add
`systemd.mask=gt60-undervolt.service` to the `linux` line, boot, and reinstall
with smaller values.

**Check:**

```
sudo python3 tools/undervolt.py show
sudo python3 tools/plclamp.py show
sudo turbostat --quiet --Summary --show PkgWatt,Bzy_MHz,PkgTmp --interval 5
cat /sys/class/powercap/intel-rapl:0/constraint_0_power_limit_uw    # 23000000
```

## Windows

[ThrottleStop](https://www.techpowerup.com/download/techpowerup-throttlestop/)
does the same:

- *FIVR*: CPU Core and CPU Cache offset −80 mV (both "Unlock adjustable
  voltage"), Intel GPU −30 mV, "OK - Save voltages immediately".
- *TPL*: Long Power PL1 23 W with **Clamp** ticked, Turbo Time Limit 4 s, Short
  Power PL2 28 W.
- Start ThrottleStop at logon with that profile.

Both tools round offsets to 1/1024 V the same way (−80 mV → −80.08 mV), so the
register values are identical.

## Register reference

| What | Where |
|---|---|
| Voltage offsets | MSR 0x150 (overclocking mailbox), planes 0 core, 1 GPU, 2 cache; offset in bits 21–31 of the data word, signed, 1/1024 V |
| Overclocking lock | MSR 0x194 bit 20 |
| Power limits | MSR 0x610: bits 0–14 PL1, 15 enable, **16 clamp**, 17–23 time window, 32–46 PL2, 47 enable, 63 lock; units from MSR 0x606 (1/8 W, 1/1024 s on this CPU) |
| BIOS fields (don't use) | `Setup[0x78–0x7d]` CPU/RING offset and prefix, `OcSetupData` 1000 ± mV; see [bios-menu.md](bios-menu.md) |
