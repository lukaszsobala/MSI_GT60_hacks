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
| CPU core offset | −90 mV (under test) | `undervolt.py --core -90` |
| CPU cache (ring) offset | −90 mV (under test) | `undervolt.py --cache -90` |
| Intel GPU (HD 4600) offset | −100 mV (under test) | `undervolt.py --gpu -100` |
| PL1 (long term), clamp on | 23 W | `plclamp.py --pl1 23` (clamp always on) |
| PL1 time window | 4 s | `plclamp.py --tau 4` |
| PL2 (short term) | 28 W | `plclamp.py --pl2 28` |
| Turbo ratios (1/2/3/4 cores) | 34/33/32/32 (stock) | nothing to do |

**The undervolt values are for one specific CPU** (see
[Results on the test CPU](#results-on-the-test-cpu)); they are still being
checked in daily use. Every chip has a different voltage margin: −90 mV may
freeze yours, or yours may take more. Find your own values as below. The power limits depend on your cooling (paste, dust, fan
wear, ambient temperature) and on the fan curve
([fan-curve.md](fan-curve.md)); 23/28 W suits the `balanced` curve, 25/30 W
with τ 3 s also works if you accept more heat and fan noise.

### Finding your undervolt

The offsets last until reboot, so a crash while testing costs only a reboot. If
the boot service is installed, it puts back its stored values.

`tools/uvtest.py` automates the search. It sweeps one voltage plane (core, cache
or GPU) at a time. At each offset it runs a battery of short loads, each aimed at
a different way an undervolt fails, and stops at the first failure. It records
everything, survives crashes, and suggests a daily value with a safety margin.

**Requirements** (Ubuntu package names):

- `stress-ng`
- mprime (Prime95 for Linux, from [mersenne.org](https://www.mersenne.org/download/)):
  unpack it to `~/mprime`, or pass `--mprime PATH`
- for the GPU check: `gcc libegl-dev libgles-dev`. `tools/gpuverify.c` is
  compiled on first use. It talks to the Intel GPU headless, so it also works
  while the desktop runs on the NVIDIA GPU.
- optional: `rasdaemon`, which logs corrected hardware errors that the test also
  counts as failures
- optional: `vkmark`, only if you want `--gputest vkmark`
- root for the MSRs. Run it as yourself: it restarts itself through `pkexec`,
  or you can use `sudo`. The loads still run as your user.

**What one step runs** (durations at `--scale 1`):

| Part | Load | Aimed at |
|---|---|---|
| A-core0…3 | mprime small FFTs (SSE2), 1 thread pinned to each physical core, 40 s each | the 1-core turbo (3.3–3.4 GHz), where the voltage need is highest; cores differ |
| B-cores01, B-cores23 | the same on two cores, 30 s each | the 2-core turbo |
| C-avx3 | mprime AVX2/FMA3, 1 thread, 40 s | large current steps at a medium clock |
| C-all | mprime AVX2/FMA3 on all 8 threads, 90 s | full load at a low clock under the power limit |
| D-bursts | `stress-ng --verify` on 8 threads, frozen and resumed every 20–500 ms, 45 s | fast load changes at the all-core clock |
| E-burst0…3 | the same with 1 thread on each physical core in turn, 30 s each | deep idle ↔ 1-core turbo, like desktop use; offsets that pass every full-load part can fail here |
| L-light | `stress-ng --cpu-load 10` on every physical core, 60 s | low clocks and constant idle transitions |
| G-igpu | gpuverify (or vkmark) on the Intel GPU at full clock, 120 s | GPU plane only, and in `check` |
| G-low | gpuverify light mode (little work, random 20–500 ms pauses) with the iGPU clock capped at its minimum (200 MHz) via sysfs, 60 s | the lowest GPU voltage and idle ↔ busy transitions, as when the iGPU only drives the display; with `--gputest verify` |
| G-bursts | the same without the cap, 60 s | GPU clocks in the middle range |
| D-idle | nothing, 90 s | deep C-states and wake-up: undervolts often crash at idle |

A CPU step takes about 11 minutes, a GPU step (the G parts and D-idle) about 5.5.
The iGPU clock cap is removed after G-low, and also when the test stops early.
Sweeps start at 0 and assume nothing about your chip. A core sweep that ends
around −120 mV takes about 2.5 hours.

**A step fails on:**

- an mprime error (rounding, SUMOUT, wrong result) or a stress-ng verify failure
- a gpuverify mismatch or GPU reset
- a load that exits by itself
- a new kernel message: machine check, hardware error, GPU hang, lockup,
  segfault, Oops…
- a new rasdaemon record
- a crash

**Commands** (from the repository root; the values are examples):

```
tools/uvtest.py check --quick                     # 2-minute smoke test at the current values
tools/uvtest.py readback                          # do the core and cache offsets share a rail?
tools/uvtest.py run --plane core                  # sweep the core offset
tools/uvtest.py run --plane cache               # then the cache, 0 down to the core result
tools/uvtest.py run --plane gpu --core -90 --cache -90 --start -60 --scale 2
tools/uvtest.py check --core -90 --cache -90 --gpu -100 --scale 6   # ~1.5 h validation
tools/uvtest.py status                            # results so far (no root needed)
```

Options before the command apply to the whole run:

- `--pl1`, `--pl2`, `--tau`: the power limit during the test (default 21/28 W,
  4 s). The previous limit is restored at the end.
- `--gputest verify|vkmark`
- `--mprime PATH`
- `--dir DIR`: where results go

Options after `run`:

- `--start`: the first offset (default 0). If you already know a stable value,
  starting there saves time.
- `--stop`: the lowest offset to try. By default core and GPU sweeps go on until
  a step fails; the only bound is the tool's −250 mV typo guard. The cache sweep
  stops at the core value (see below).
- `--coarse 10`, `--fine 5`: step sizes in mV
- `--margin 15`: added back to the limit for the suggested value
- `--scale X`: multiplies every duration
- `--fresh`: start over
- `--core`, `--cache`, `--gpu`: the planes not being swept

**The search:** from `--start` it goes down in 10 mV steps while the steps pass.
After the first failure it tests 5 mV below the last pass. The limit is the
lowest passing offset. The suggested daily value is the limit plus the margin
(15 mV), rounded to 5 mV. If it reaches `--stop` or the −250 mV guard without
a failure, it says so: the real limit is lower.

**The cache sweep** goes from 0 down to the core value: `--core MV`, or, if you
leave that out, the suggestion of a finished core sweep. It runs with the core
at that value. Cache offsets deeper than the core save no measurable power (see
the results), so there is little point in going further. Pass `--stop` to go
deeper anyway.

**Crashes and interruptions:**

- The state is saved to disk before every step and every part.
- After a crash and reboot, run the same command again. The unfinished step
  counts as failed and the sweep continues. The log gets the previous boot's
  kernel errors and, more useful, the cause lines from the kernel's crash
  record. The journal usually loses the last minutes before a crash, but the
  kernel saves its log to EFI pstore, and systemd copies it to
  `/var/lib/systemd/pstore/` at the next boot.
- Ctrl-C is not a failure: the next `run` tests that step again.
- Save your work before starting, run it in a terminal, and leave the laptop
  alone meanwhile. Other activity skews the idle part and the measurements.

**The power limit during the test** decides which clocks get tested:

- Core and cache sweeps: the default 21/28 W is fine. The 1- and 2-core parts
  still reach full turbo.
- GPU sweep: use at least 23 W. The CPU and iGPU share one budget, and G-igpu
  should run near the iGPU's 1150 MHz maximum (about 1080 MHz at 23 W, 935 MHz at
  21 W). The light GPU parts draw only ~10 W.
- `check`: your daily limit.

**Don't press Cooler Boost** (the fan key) during a test. A cooler CPU is more
stable, so the result would be optimistic.

**Order:** core first, then cache (it takes the core result), then the GPU
with both, then a long `check` of all three together (see
[Extended verification](#extended-verification)).

`readback` shows whether core and cache share a voltage rail. If the cache
offset moves the core voltage about as much as the core offset does, one sweep
with core = cache is enough. If it barely moves it (9 mV of 80 on the test CPU),
sweep the cache separately.

**Output** in `uvtest-results/` (git-ignored):

| File | Contents |
|---|---|
| `uvtest.log` | every part: pass/fail, max temperature, VID, clock, package power, fan, throttling |
| `results.csv` | one line per step or check |
| `samples.csv` | 1 s samples: core temperatures, package W, MHz, VID, throttle flag, iGPU MHz, fan duty |
| `state-<plane>.json` | sweep state (what `status` and a resumed `run` read) |
| `out/` | raw output of every load |
| `gpuverify-ref.txt`, `gpuverify-ref-light.txt` | gpuverify's reference hashes (full and light mode), made once at GPU offset 0 |

#### gpuverify: catching GPU artifacts

An undervolted GPU usually draws wrong pixels or computes wrong values before it
hangs. Benchmarks like vkmark or glmark2 only notice the hang.
`tools/gpuverify.c` repeats the same work and compares every result bit for bit.
Each round has two parts:

- **Compute:** a GLES 3.1 compute shader runs integer hash chains through shared
  memory, plus a float chain with sin/fract. The integer results are checked
  against the same calculation on the CPU.
- **Render:** a 1024×1024 off-screen image of 48 alpha-blended quads, each pixel
  taking 16 dependent trilinear texture samples.

Every round must equal the first one exactly. With `--ref FILE`, the first round
must also match hashes stored earlier at a safe offset. If FILE doesn't exist,
gpuverify writes it. One round takes about 250 ms on the HD 4600, at its full
clock.

**Light mode** (`--iters 256 --layers 6 --gap-ms 20:500` in uvtest) does little
work per round and pauses for a random time between rounds. The GPU then drops
into its idle state (RC6) and wakes up again every round, and its clock stays low.
An undervolt that is fine at full clock can fail there. The light-mode work
differs, so it needs its own reference file.

It runs on the EGL device platform, picks the GPU whose renderer name contains
"Intel", and asks the driver to report GPU resets. It also works on its own:

```
gcc -O2 -Wall -o gpuverify tools/gpuverify.c -lEGL -lGLESv2
./gpuverify --list                    # GPUs it can see
./gpuverify --seconds 60 --ref ref.txt
```

| Option or exit code | Meaning |
|---|---|
| `--seconds N` | run time (default: until Ctrl-C) |
| `--ref FILE` | compare the first round with FILE, or write FILE if it doesn't exist |
| `--iters N` | length of the compute chains (default 2048) |
| `--layers N` | number of blended quads in the render (default 48) |
| `--gap-ms MIN:MAX` | random pause between rounds, for light mode (default none) |
| `--match STR` | choose a GPU by renderer name |
| `--keep-going` | count errors instead of stopping at the first |
| exit 0 | no errors |
| exit 1 | mismatch: lines start with `MISMATCH` and show the first differing word or pixel |
| exit 2 | setup error |
| exit 3 | GPU reset or context lost |

#### Extended verification

After the sweeps, run `check` with all three values at your daily power limit.
It runs every part, CPU and GPU, and stops at the first failure. One round at
`--scale 1` takes about 15 minutes:

| `--scale` | Duration | Each light part gets |
|---|---|---|
| 6 | ~1.5 h | E-burst 3 min per core, L-light, G-low and G-bursts 6 min each, idle 9 min |
| 16 | ~4 h | G-low and G-bursts 16 min each, idle 24 min |
| 24 | ~6 h (overnight) | G-low and G-bursts 24 min each, idle 36 min |

```
tools/uvtest.py --pl1 23 --pl2 28 check --core -90 --cache -90 --gpu -100 --scale 24
```

Or several shorter rounds, which give more changes between parts than a few long
ones. Use `sudo`, so the password is asked only once:

```
for i in 1 2 3 4; do
  sudo tools/uvtest.py --pl1 23 --pl2 28 check --core -90 --cache -90 --gpu -100 --scale 6 || break
done
```

A `check` keeps no state. After a crash, the last part line in `uvtest.log` shows
what was running; see [If it crashes](#if-it-crashes) for why.

A passed check lowers the risk; it doesn't prove stability. Use the laptop
normally for a few days before you treat the values as final. Light desktop
load can still find failures that hours of testing missed.

#### If it crashes

The journal usually loses the last minutes before a crash. The kernel's own log
is kept in EFI pstore, and systemd copies it to `/var/lib/systemd/pstore/` at the
next boot. After a crash during `uvtest.py run`, the tool reads it and logs the
cause. To read it yourself:

```
sudo ls /var/lib/systemd/pstore/
sudo grep -h '^<[0-2]>' /var/lib/systemd/pstore/*/*/dmesg*
```

| What you see | Likely cause | What to change |
|---|---|---|
| `mce: CPUs not responding to MCE broadcast: 0,4` and `Kernel panic` | a core stopped responding to a machine check (CPUs 0 and 4 are the two threads of core 0; see `/sys/devices/system/cpu/cpu0/topology/thread_siblings_list`) | core offset first, or the cache offset |
| no new record at all | a hard freeze: any plane, including the iGPU at low clock | back off the plane you changed last; sweep the GPU with the light parts |
| `MISMATCH` in G-low or G-bursts, or an i915 GPU hang in the kernel log | iGPU offset | GPU offset |
| mprime or stress-ng errors without a crash | core or cache | the plane being swept |

Change one offset at a time, so the next crash (or the lack of one) tells you
something. If the system crashes during boot, mask the service from GRUB (see
[Linux](#linux)).

#### Without the script

1. Start at `--core -30 --cache -30 --gpu 0`.
2. Test with a full load (`stress-ng --cpu 8 --timeout 10m`), a lightly
   threaded load, and a few hours of normal use. Undervolt crashes often show at
   idle or under light load, not only under stress.
3. Go down 10 mV at a time. At the first crash, freeze or calculation error, go
   back up by 15–20 mV for a margin.
4. Do the iGPU separately, with a 3D load on the Intel GPU.
5. Only then install the boot service.

The tool refuses offsets above 0 (no overvolting) and below −250 mV. That is
only a guard against typos (`-1000` for `-100`), not a hardware limit: the
register holds about ±1000 mV, and how far a chip goes differs from chip to
chip.

### Results on the test CPU

Reference data from one i7-4700MQ. Core and cache were swept at PL1 21 W /
PL2 28 W, the GPU at 30/35 W (full clock only) and at 23/28 W (with the light
GPU parts).

**Core** (cache −80, iGPU −30):

| Offset | Result | All-core clock, mprime AVX2 at 21 W |
|---|---|---|
| −80 | pass | 1470 MHz |
| −90 | pass | 1500 MHz |
| −100 | pass | 1508 MHz |
| −110 | pass | 1553 MHz |
| −115 | pass | 1556 MHz |
| −120 | **crash** under the 2-core load on cores 0+1 (core 0 stopped responding) | |

The limit under load is −115 mV; −80 → −115 gives 6 % more all-core clock at the
same power. Under light load the limit is higher (see *Daily use* below).

**Cache** (core −100): everything from −80 to −125 mV passed. Deeper cache
offsets saved nothing measurable: idle package power stayed at 8.0–8.2 W, and the
all-core clock within noise (1501–1529 MHz).

**GPU at full clock** (core and cache −100; package power under gpuverify, iGPU at
about 1130 MHz, CPU nearly idle):

| GPU offset | Result | Package power |
|---|---|---|
| −30 | pass | 28.5 W |
| −60 | pass | 27.2 W |
| −90 | pass | 26.0 W |
| −120 | pass | 25.2 W |
| −150 | pass | 24.5 W |

No mismatches in over 6,000 checked rounds. Each 10 mV saves about 0.3 W near
the end, 4 W in total from −30. Full clock is not where this iGPU fails first:

**GPU at low clock** (core and cache −95, 23/28 W, `--scale 2`: G-low and G-bursts
2 min each per step):

| GPU offset | Full clock (~1080 MHz) | Capped at 200 MHz (G-low) | G-bursts |
|---|---|---|---|
| −60 … −130 | pass | pass | pass |
| −135 | pass | **FAIL** after 20 s: 72 pixels wrong | |
| −140 | pass | **FAIL** after 22 s: 868 pixels wrong | |

The failures were wrong pixels, with no hang and no kernel message. Only a
bit-exact check at low clock catches them. The limit is −130 mV.

**Daily use** (light desktop load: browser, editor, media; the iGPU only drives
the display):

| Core / cache / iGPU | Result |
|---|---|
| −100 / −100 / −135 | crash after ~9 min: `CPUs not responding to MCE broadcast: 0,4` (core 0) |
| −95 / −100 / −135 | hard freeze within minutes, no crash record |
| −95 / −95 / −115 | hard freeze as a YouTube video started in Firefox, no crash record |
| −95 / −95 / −105 | the same freeze, the same way |
| −90 / −90 / −100 | in use (the values in the table at the top) |

All crashed combinations had passed every full-load test, and the first one
also two 1-hour checks.

The two video freezes came from the CPU (core or cache; the logs can't tell
which), not the iGPU. Lowering only the GPU offset didn't stop them. With the
NVIDIA GPU rendering (PRIME, `prime-select nvidia`), the iGPU only drives the
panel, and its render engine, the only part the GPU offset affects, stayed
powered down (RC6) 99.8 % of the time during playback. The CPU decodes
YouTube's VP9/AV1 video itself, in short bursts that go from idle to full turbo.
To check the iGPU on your own setup, run this during the load in question; a
result close to 5000 means the iGPU render engine was asleep:

```
a=$(cat /sys/class/drm/card1/power/rc6_residency_ms); sleep 5
b=$(cat /sys/class/drm/card1/power/rc6_residency_ms); echo $((b-a))
```

(`card1` is the iGPU here; `ls -l /sys/class/drm/` shows which card is i915.)

What follows from all this, and what the light parts (E-burst, L-light, G-low,
G-bursts) test for:

- Light load and idle need as much testing as full load.
- Bursty loads such as software video decoding fail before steady load does.
- The iGPU fails at its lowest clock before it fails at full clock.
- The weakest core sets the limit for all cores, because the offset is shared.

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

The undervolt adds 13 % all-core clock at the same power (`stress-ng --cpu 8`
at 25 W: 2.01 GHz without, 2.28 GHz with −80/−80/−30 mV). Going on from −80 to
−115 mV on the core added another 6 %, and the GPU offset saves up to 4 W under
GPU load ([Results on the test CPU](#results-on-the-test-cpu)). With 23/28 W and the `balanced` fan
curve, 8 threads settle at 84–85 °C, fan 45 %, 2.15 GHz.

Lightly threaded loads (1–2 threads) still reach 97–98 °C on the hottest core
for up to a minute: that is heat density in one core, and more fan doesn't
help. Lower 1–2 core turbo ratios would.

**Check for uneven core temperatures.** On the test unit the same single-core
load at 23 W takes core 0 to 99 °C (throttling 30–40 % of the time) but core 3
only to 86–90 °C. A spread like that points to dry paste or poor heatsink
contact over one side of the die. If you see it in `uvtest.log` (A-core parts)
or turbostat, a repaste gains more single-core clock than any further undervolt.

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
sudo python3 tools/undervolt.py apply --core -90 --cache -90 --gpu -100 --yes   # your values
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
sudo sh systemd/install-undervolt.sh --core -90 --cache -90 --gpu -100    # your values
journalctl -b -u gt60-plclamp -u gt60-undervolt
```

The scripts copy the tools to `/usr/local/sbin/gt60-plclamp` and
`gt60-undervolt`, store the arguments in `/etc/default/gt60-plclamp` and
`gt60-undervolt`, and check the values with a dry run first (stopping if they
are out of range); the service then writes them. A `--yes` passed to the scripts
is ignored: the service adds it itself. To change the values, run them again. To remove:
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

- *FIVR*: CPU Core and CPU Cache offset −89.8 mV (both "Unlock adjustable
  voltage"), Intel GPU −99.6 mV, "OK - Save voltages immediately". ThrottleStop
  steps in 1/1024 V, so these are the values next to −90 and −100.
- *TPL*: Long Power PL1 23 W with **Clamp** ticked, Turbo Time Limit 4 s, Short
  Power PL2 28 W.
- Start ThrottleStop at logon with that profile.

Both tools round offsets to 1/1024 V the same way (−90 mV → −89.84 mV,
−100 mV → −99.61 mV), so the register values are identical. `undervolt.py show`
then reads `0xf4800022` for core and cache and `0xf3400017` for the GPU.

## Register reference

| What | Where |
|---|---|
| Voltage offsets | MSR 0x150 (overclocking mailbox), planes 0 core, 1 GPU, 2 cache; offset in bits 21–31 of the data word, signed, 1/1024 V |
| Overclocking lock | MSR 0x194 bit 20 |
| Power limits | MSR 0x610: bits 0–14 PL1, 15 enable, **16 clamp**, 17–23 time window, 32–46 PL2, 47 enable, 63 lock; units from MSR 0x606 (1/8 W, 1/1024 s on this CPU) |
| BIOS fields (don't use) | `Setup[0x78–0x7d]` CPU/RING offset and prefix, `OcSetupData` 1000 ± mV; see [bios-menu.md](bios-menu.md) |
