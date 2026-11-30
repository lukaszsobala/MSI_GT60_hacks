#!/usr/bin/env python3
"""Show or set the MSI GT60 (MS-16F4) EC fan table from Linux.

The EC keeps two 7-step fan curves in its RAM (layout as in the Windows
"Fan Profile Applier" notebook file 16F2-12.nb, confirmed on EC 16F4EMS1 5.17):

  CPU: temp thresholds 0x6A-0x70, fan speeds (%) 0x72-0x78,
       hysteresis 0x7A-0x7F, current temp 0x68, current fan % 0x71
  GPU: temp thresholds 0x82-0x88, fan speeds (%) 0x8A-0x90,
       hysteresis 0x92-0x97, current temp 0x80, current fan % 0x89

How the EC steps (docs/fan-curve.md): level 1 below the 1st temperature;
up to level L+1 when temp >= temperature L; down from level L+1 only when
temp <= temperature L - hysteresis L. One level per pass (~0.6-1 s). The fan
runs at max(CPU %, GPU %).

Below the first temperature the fan runs at the step-1 speed (seen: 46 °C ->
32 %). The 7th temperature is also the EC's critical trip: above it the EC
makes the OS shut down (see docs/fan-curve.md), so apply refuses values
outside 90..105 °C there (the Windows 16F2 "Max" profile sets 30 °C).
The table is lost on every reboot and when all
power is removed, so a profile has to be applied at each boot (see
systemd/gt60-ecfan.service). `>RwExit` and other non-WEC lines are ignored.

Usage:
  ecfan.py show [--dump FILE]          # FILE: raw 256 bytes or `xxd` output
  ecfan.py apply PROFILE.rw [--yes]    # Fan Profile Applier .rw file
  ecfan.py apply default [--yes]       # stock EC 5.17 curve

Reading needs `modprobe ec_sys`; writing needs
`modprobe -r ec_sys; modprobe ec_sys write_support=1`. Without --yes, apply
only prints what it would change.
"""
import argparse
import os
import re
import sys

EC = '/sys/kernel/debug/ec/ec0/io'
FW_PREFIX = b'16F4EMS1'          # EC firmware id at 0xA0

CPU_T, CPU_F = range(0x6A, 0x71), range(0x72, 0x79)
GPU_T, GPU_F = range(0x82, 0x89), range(0x8A, 0x91)
CPU_H, GPU_H = range(0x7A, 0x80), range(0x92, 0x98)
ALLOWED = (set(CPU_T) | set(CPU_F) | set(CPU_H)
           | set(GPU_T) | set(GPU_F) | set(GPU_H))
HYST_MIN, HYST_MAX = 1, 15       # °C
CRIT_MIN, CRIT_MAX = 90, 105     # 7th step = EC critical trip (stock 100 °C)

# Read from an MS-16F4 EC (16F4EMS1 Ver5.17) at idle; the
# same values are the firmware's default blocks at 0xF870 (CPU) and 0xF890
# (GPU/"SYS") in 16F4EMS1.517.
DEFAULT = {
    **dict(zip(CPU_T, [52, 64, 76, 88, 93, 95, 100])),
    **dict(zip(CPU_F, [32, 32, 35, 45, 50, 66, 76])),
    **dict(zip(GPU_T, [52, 64, 76, 87, 90, 95, 100])),
    **dict(zip(GPU_F, [32, 32, 42, 55, 66, 76, 100])),
    **dict(zip(CPU_H, [5, 9, 6, 8, 3, 1])),
    **dict(zip(GPU_H, [2, 2, 2, 2, 2, 2])),
}


def load_dump(path):
    data = open(path, 'rb').read()
    if len(data) == 256:
        return bytearray(data)
    out = bytearray()
    for line in data.decode(errors='replace').splitlines():   # xxd text
        m = re.match(r'\s*[0-9a-fA-F]{8}:\s+((?:[0-9a-fA-F]{4}\s?){1,8})', line)
        if m:
            out += bytes.fromhex(m.group(1).replace(' ', ''))
    if len(out) != 256:
        sys.exit(f'{path}: expected 256 bytes, got {len(out)}')
    return out


def read_ec():
    try:
        with open(EC, 'rb') as f:
            return bytearray(f.read(256))
    except OSError as e:
        sys.exit(f'{EC}: {e} (run as root after `modprobe ec_sys`)')


def show(ec):
    fw = bytes(ec[0xA0:0xBC]).split(b'\0')[0].decode(errors='replace')
    print(f'EC firmware: {fw}')
    for name, t, f, h, ct, cf in (('CPU', CPU_T, CPU_F, CPU_H, 0x68, 0x71),
                                  ('GPU', GPU_T, GPU_F, GPU_H, 0x80, 0x89)):
        print(f'\n{name}: now {ec[ct]} °C, fan {ec[cf]} %, '
              f'critical (shutdown) {ec[t[-1]]} °C')
        print('  level      ' + ''.join(f'{i:>6}' for i in range(1, 8)))
        print('  fan %      ' + ''.join(f'{ec[a]:>6}' for a in f))
        print('  up at °C   ' + '     -' + ''.join(f'{ec[a]:>6}' for a in t[:-1]))
        print('  down at °C ' + '     -' + ''.join(f'{ec[a] - ec[b]:>6}'
                                                  for a, b in zip(t[:-1], h)))
    print(f'\nCooler Boost (0x98 bit 7): {"on" if ec[0x98] & 0x80 else "off"}')


def parse_rw(path):
    writes = {}
    for line in open(path, errors='replace'):
        m = re.match(r'\s*>WEC\s+0x([0-9a-fA-F]+)\s+0x([0-9a-fA-F]+)', line)
        if m:
            writes[int(m.group(1), 16)] = int(m.group(2), 16)
    return writes


def check(writes, ec):
    bad = sorted(a for a in writes if a not in ALLOWED)
    if bad:
        sys.exit('refusing: addresses outside the fan table: '
                 + ', '.join(hex(a) for a in bad))
    merged = bytearray(ec)
    for a, v in writes.items():
        merged[a] = v
    for name, t, f, h in (('CPU', CPU_T, CPU_F, CPU_H), ('GPU', GPU_T, GPU_F, GPU_H)):
        temps = [merged[a] for a in t]
        fans = [merged[a] for a in f]
        hyst = [merged[a] for a in h]
        if not all(HYST_MIN <= x <= HYST_MAX for x in hyst):
            sys.exit(f'refusing: {name} hysteresis must be {HYST_MIN}..{HYST_MAX} °C: {hyst}')
        if temps != sorted(temps) or not all(20 <= x <= 120 for x in temps):
            sys.exit(f'refusing: {name} temperatures must rise, 20..120: {temps}')
        # The 7th temperature (0x70 / 0x88) is not only the last fan step: the
        # EC firmware uses it as the critical trip. Above it for ~9 polls, the EC
        # raises SCI 0x85, the DSDT thermal zone reports 110 C and the OS shuts
        # down. The 16F2 Max profile sets it to 30 C (instant shutdown).
        if not CRIT_MIN <= temps[-1] <= CRIT_MAX:
            sys.exit(f'refusing: {name} critical temperature (7th step, '
                     f'{hex(t[-1])}) is {temps[-1]} C, must be {CRIT_MIN}..{CRIT_MAX} C '
                     '(it is the EC thermal-shutdown point)')
        if fans != sorted(fans) or not all(0 <= x <= 100 for x in fans):
            sys.exit(f'refusing: {name} fan speeds must rise, 0..100: {fans}')


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    s = sub.add_parser('show')
    s.add_argument('--dump')
    a = sub.add_parser('apply')
    a.add_argument('profile', help='.rw file, or "default"')
    a.add_argument('--yes', action='store_true', help='actually write')
    args = ap.parse_args()

    if args.cmd == 'show':
        show(load_dump(args.dump) if args.dump else read_ec())
        return

    ec = read_ec()
    if not bytes(ec[0xA0:0xA8]) == FW_PREFIX:
        sys.exit(f'refusing: EC firmware is not {FW_PREFIX.decode()}')
    writes = DEFAULT if args.profile == 'default' else parse_rw(args.profile)
    if not writes:
        sys.exit('no >WEC lines found')
    check(writes, ec)
    changes = {a: v for a, v in sorted(writes.items()) if ec[a] != v}
    for a, v in changes.items():
        print(f'  0x{a:02X}: {ec[a]:3} -> {v:3}')
    if not changes:
        print('nothing to change')
        return
    if not args.yes:
        print('dry run; add --yes to write')
        return
    try:
        fd = os.open(EC, os.O_WRONLY)
    except OSError as e:
        sys.exit(f'{EC}: {e} (load ec_sys with write_support=1)')
    for a, v in changes.items():
        os.pwrite(fd, bytes([v]), a)
    os.close(fd)
    show(read_ec())


if __name__ == '__main__':
    main()
