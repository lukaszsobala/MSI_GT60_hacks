#!/usr/bin/env python3
"""Show or set the CPU voltage offsets (undervolt) on Linux, like ThrottleStop's FIVR page.

The BIOS has offset options (Advanced > Performance Tuning), but on this laptop
(BIOS E16F4IMS.51A) any negative value, even -10 mV, makes the boot fail and the
BIOS fall back to its defaults. So the BIOS offsets stay at 0 and the OS applies
the undervolt: ThrottleStop on Windows, this tool on Linux.

Haswell overclocking mailbox, MSR 0x150:
  write  bit 63 run/busy | bits 40-42 plane | bits 32-39 command
         (0x10 read voltage/frequency settings, 0x11 write them) | bits 0-31 data
  data   bits 0-7 max ratio | 8-19 voltage target (1/1024 V) | 20 mode
         (0 adaptive, 1 override) | 21-31 offset, signed, 1/1024 V
  reply  bit 63 cleared, bits 32-39 status (0 = ok), bits 0-31 data
  planes 0 core, 1 GPU, 2 cache (ring), 3 system agent, 4 analog I/O

`apply` reads each plane's settings first and changes only the offset, so the
ratio, target and mode stay as the firmware set them. Offsets are in mV and are
rounded to 1/1024 V like ThrottleStop (-80 mV -> -82/1024 V = -80.08 mV).

Usage:
  undervolt.py show
  undervolt.py apply --core -80 --cache -80 --gpu -30 [--yes]
  undervolt.py reset [--yes]          # all three back to 0

Needs root and `modprobe msr`. Writes to MSR 0x150 make the kernel log
"Write to unrecognized MSR" and set the CPU_OUT_OF_SPEC taint flag; that is
expected. The FIVR settings are lost on reset and may be lost on resume, so the
systemd service applies them at boot and after resume.
"""
import argparse
import os
import struct
import sys
import time

DEV = '/dev/cpu/0/msr'
MSR_OC_MAILBOX = 0x150
MSR_FLEX_RATIO = 0x194          # bit 20: overclocking lock
PLANES = {'core': 0, 'gpu': 1, 'cache': 2}
# Typo guard (e.g. -1000 for -100), not a hardware limit: the register holds about
# +-1000 mV, and how far a chip goes differs from chip to chip. No overvolting.
LIMITS = {'core': (-250, 0), 'cache': (-250, 0), 'gpu': (-250, 0)}   # mV


def msr_open(flags):
    try:
        return os.open(DEV, flags)
    except OSError as e:
        sys.exit(f'{DEV}: {e} (run as root after `modprobe msr`)')


def rdmsr(reg):
    fd = msr_open(os.O_RDONLY)
    try:
        return struct.unpack('<Q', os.pread(fd, 8, reg))[0]
    finally:
        os.close(fd)


def wrmsr(reg, value):
    fd = msr_open(os.O_WRONLY)
    try:
        os.pwrite(fd, struct.pack('<Q', value), reg)
    finally:
        os.close(fd)


def mailbox(plane, cmd, data=0):
    """Run one mailbox command, return the 32-bit reply data."""
    wrmsr(MSR_OC_MAILBOX, 1 << 63 | plane << 40 | cmd << 32 | data & 0xFFFFFFFF)
    for _ in range(100):
        v = rdmsr(MSR_OC_MAILBOX)
        if not v >> 63:
            break
        time.sleep(0.001)
    else:
        sys.exit(f'mailbox busy (plane {plane}, command 0x{cmd:x})')
    status = v >> 32 & 0xFF
    if status:
        sys.exit(f'mailbox error 0x{status:02x} (plane {plane}, command 0x{cmd:x})')
    return v & 0xFFFFFFFF


def offset_units(data):
    u = data >> 21 & 0x7FF
    return u - 0x800 if u & 0x400 else u


def with_offset(data, units):
    return data & 0x1FFFFF | (units & 0x7FF) << 21


def describe(data):
    u = offset_units(data)
    mode = 'override' if data >> 20 & 1 else 'adaptive'
    return (f'offset {u * 1000 / 1024:+.2f} mV ({u:+d}/1024 V), ratio {data & 0xFF}, '
            f'target {(data >> 8 & 0xFFF) * 1000 / 1024:.0f} mV, {mode}  [0x{data:08x}]')


def read_all():
    return {name: mailbox(p, 0x10) for name, p in PLANES.items()}


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    sub.add_parser('show')
    a = sub.add_parser('apply')
    for name in PLANES:
        a.add_argument(f'--{name}', type=float, metavar='MV',
                       help=f'{name} offset in mV, {LIMITS[name][0]}..0 (default: keep)')
    a.add_argument('--yes', action='store_true', help='actually write')
    r = sub.add_parser('reset')
    r.add_argument('--yes', action='store_true', help='actually write')
    args = ap.parse_args()

    if rdmsr(MSR_FLEX_RATIO) >> 20 & 1 and args.cmd != 'show':
        sys.exit('refusing: overclocking lock is set (MSR 0x194 bit 20); '
                 'BIOS "Disable OverClocking Lock" must be Enabled')

    cur = read_all()
    if args.cmd == 'show':
        for name, data in cur.items():
            print(f'{name:5}  {describe(data)}')
        return

    want = {}
    for name in PLANES:
        mv = 0.0 if args.cmd == 'reset' else getattr(args, name)
        if mv is None:
            continue
        lo, hi = LIMITS[name]
        if not lo <= mv <= hi:
            sys.exit(f'refusing: --{name} {mv:g} mV is outside {lo}..{hi} mV')
        want[name] = round(mv * 1.024)
    if not want:
        sys.exit('nothing to do: pass --core, --cache and/or --gpu')

    changes = {n: with_offset(cur[n], u) for n, u in want.items()
               if offset_units(cur[n]) != u}
    for name, data in cur.items():
        print(f'{name:5}  now  {describe(data)}')
        if name in changes:
            print(f'{"":5}  new  {describe(changes[name])}')
    if not changes:
        print('nothing to change')
        return
    if not args.yes:
        print('dry run; add --yes to write')
        return
    for name, data in changes.items():
        mailbox(PLANES[name], 0x11, data)
        back = mailbox(PLANES[name], 0x10)
        if offset_units(back) != offset_units(data):
            sys.exit(f'{name}: read-back differs: {describe(back)}')
    print('written')


if __name__ == '__main__':
    main()
