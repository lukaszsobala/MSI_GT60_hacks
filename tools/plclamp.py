#!/usr/bin/env python3
"""Show the CPU package power limits and turn on the PL1 clamp (Linux).

The BIOS (Advanced > Performance Tuning > CPU Configuration) has Power Limit 1,
its time window and Power Limit 2, but on BIOS E16F4IMS.51A they never reach the
CPU: after boot MSR 0x610 reads PL1 200 W / 28 s and PL2 200 W whatever the
BIOS says. So pass --pl1/--pl2/--tau. The BIOS has no option for the PL1 *clamp*
bit either. Without it the CPU will not go below its base clock (2.4 GHz on the
i7-4700MQ) to meet PL1, so a low PL1 is ignored under all-core load and the CPU
runs into its thermal limit instead. This tool writes the limits and the clamp
bit in MSR_PKG_POWER_LIMIT (0x610), like ThrottleStop's TPL window with "Clamp".
thermald must be off: it writes back the 200 W it found at start.

  MSR 0x610 bits:  0-14 PL1 (power units)   15 PL1 enable   16 PL1 clamp
                   17-23 PL1 time window    32-46 PL2       47 PL2 enable
                   48 PL2 clamp             49-55 PL2 time  63 lock
  Units from MSR 0x606 (RAPL_POWER_UNIT): power 1/2^(bits 0-3) W,
  time 1/2^(bits 16-19) s; on this CPU 1/8 W and 1/1024 s.

Usage:
  plclamp.py show
  plclamp.py apply --pl1 23 --pl2 28 --tau 4 [--yes]   # write the values + clamp
  plclamp.py apply [--yes]                       # clamp only, keep current values

`apply` refuses if PL1 would be above 47 W (the CPU's TDP; the firmware's
200 W is not a real limit, so pass --pl1/--pl2/--tau), if the register is
locked (BIOS "Package TDP Lock Enable"), or if the values look wrong. Without
--yes it only prints what it would change. Needs root and `modprobe msr`.
Package MSRs are shared by all cores, so CPU 0 is enough.
"""
import argparse
import os
import struct
import sys

DEV = '/dev/cpu/0/msr'
MSR_RAPL_POWER_UNIT = 0x606
MSR_PKG_POWER_LIMIT = 0x610

PL1_MIN, PL1_MAX = 5, 47        # W; 47 W = i7-4700MQ TDP
PL2_MAX = 58                    # W; Intel/BIOS default PL2 for this CPU
TAU_MIN, TAU_MAX = 1, 128       # s; the BIOS range


def rdmsr(reg):
    try:
        fd = os.open(DEV, os.O_RDONLY)
    except OSError as e:
        sys.exit(f'{DEV}: {e} (run as root after `modprobe msr`)')
    try:
        return struct.unpack('<Q', os.pread(fd, 8, reg))[0]
    finally:
        os.close(fd)


def wrmsr(reg, value):
    fd = os.open(DEV, os.O_WRONLY)
    try:
        os.pwrite(fd, struct.pack('<Q', value), reg)
    finally:
        os.close(fd)


def units():
    u = rdmsr(MSR_RAPL_POWER_UNIT)
    return 1 / (1 << (u & 0xF)), 1 / (1 << ((u >> 16) & 0xF))


def tau_seconds(field, tu):
    y, z = field & 0x1F, (field >> 5) & 0x3
    return (1 << y) * (1 + z / 4) * tu


def tau_field(seconds, tu):
    """Nearest encodable time window: 2^Y * (1 + Z/4) * time unit."""
    y, z = min(((y, z) for y in range(32) for z in range(4)),
               key=lambda yz: abs(tau_seconds(yz[0] | yz[1] << 5, tu) - seconds))
    return y | z << 5


def decode(v, pu, tu):
    return {
        'pl1': (v & 0x7FFF) * pu, 'pl1_en': v >> 15 & 1, 'pl1_clamp': v >> 16 & 1,
        'tau1': tau_seconds(v >> 17 & 0x7F, tu),
        'pl2': (v >> 32 & 0x7FFF) * pu, 'pl2_en': v >> 47 & 1, 'pl2_clamp': v >> 48 & 1,
        'lock': v >> 63 & 1,
    }


def show(v, pu, tu, label='MSR 0x610'):
    d = decode(v, pu, tu)
    on = lambda b: 'on' if b else 'off'
    print(f'{label} = 0x{v:016x}')
    print(f'  PL1 {d["pl1"]:g} W, enable {on(d["pl1_en"])}, clamp {on(d["pl1_clamp"])}, '
          f'time window {d["tau1"]:g} s')
    print(f'  PL2 {d["pl2"]:g} W, enable {on(d["pl2_en"])}, clamp {on(d["pl2_clamp"])}')
    print(f'  lock {on(d["lock"])}')


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    sub.add_parser('show')
    a = sub.add_parser('apply')
    a.add_argument('--pl1', type=float, help='PL1 in W (default: keep)')
    a.add_argument('--pl2', type=float, help='PL2 in W (default: keep)')
    a.add_argument('--tau', type=float, help='PL1 time window in s (default: keep)')
    a.add_argument('--yes', action='store_true', help='actually write')
    args = ap.parse_args()

    pu, tu = units()
    old = rdmsr(MSR_PKG_POWER_LIMIT)
    if args.cmd == 'show':
        print(f'units: {pu:g} W, {tu:g} s')
        show(old, pu, tu)
        return

    if decode(old, pu, tu)['lock']:
        sys.exit('refusing: MSR 0x610 is locked until reset; set BIOS '
                 '"Package TDP Lock Enable" to Disabled')

    new = old
    if args.pl1 is not None:
        new = new & ~0x7FFF | round(args.pl1 / pu) & 0x7FFF
    if args.tau is not None:
        if not TAU_MIN <= args.tau <= TAU_MAX:
            sys.exit(f'refusing: --tau must be {TAU_MIN}..{TAU_MAX} s')
        new = new & ~(0x7F << 17) | tau_field(args.tau, tu) << 17
    if args.pl2 is not None:
        new = new & ~(0x7FFF << 32) | (round(args.pl2 / pu) & 0x7FFF) << 32 | 1 << 47
    new |= 1 << 15 | 1 << 16                    # PL1 enable + clamp

    d = decode(new, pu, tu)
    if not PL1_MIN <= d['pl1'] <= PL1_MAX:
        sys.exit(f'refusing: PL1 would be {d["pl1"]:g} W, outside {PL1_MIN}..{PL1_MAX} W. '
                 'If the BIOS value is not in effect, pass --pl1, --pl2 and --tau.')
    if d['pl2_en'] and not d['pl1'] <= d['pl2'] <= PL2_MAX:
        sys.exit(f'refusing: PL2 would be {d["pl2"]:g} W, must be PL1..{PL2_MAX} W '
                 '(pass --pl2)')

    show(old, pu, tu, 'now')
    if new == old:
        print('nothing to change')
        return
    show(new, pu, tu, 'new')
    if not args.yes:
        print('dry run; add --yes to write')
        return
    wrmsr(MSR_PKG_POWER_LIMIT, new)
    back = rdmsr(MSR_PKG_POWER_LIMIT)
    if back != new:
        show(back, pu, tu, 'read back')
        sys.exit('write did not stick (read-back differs)')
    print('written')


if __name__ == '__main__':
    main()
