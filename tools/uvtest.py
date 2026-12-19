#!/usr/bin/env python3
"""Systematic undervolt stability test: sweep one voltage plane, find where it fails.

Each tested offset gets a battery of short loads, each aimed at a different way
an undervolt fails:

  A-coreN   mprime small-FFT torture with SSE2 code, 1 thread pinned to physical
            core N, which then runs near the 1-core turbo (3.3-3.4 GHz). Highest
            clock = highest voltage need, and cores differ. (With AVX2 one thread
            draws ~20 W and stays at ~2.7 GHz under a 21 W limit.)
  B-coresNM the same on two physical cores (2-core turbo)
  C-avxN    mprime AVX2/FMA3 on one core (mid clock, heavy current steps)
  C-all     mprime AVX2/FMA3 on all 8 threads under the power limit (low clock)
  D-bursts  stress-ng --verify on all threads, frozen and resumed (SIGSTOP/SIGCONT)
            every 20-500 ms: fast idle <-> load transitions (all-core clock)
  E-burstN  the same with 1 thread on physical core N: deep idle <-> 1-core turbo,
            like desktop use (the test CPU's core 0 crashed this way at an
            offset that passed every full-load part)
  L-light   stress-ng --cpu-load 10 on every physical core: low clocks and
            constant C-state transitions
  D-idle    nothing; undervolts often crash in deep C-states or on wake-up
  G-igpu    load on the Intel GPU, used for the gpu plane and by `check`:
            --gputest verify (default): tools/gpuverify.c (built into DIR/bin on
            first use; needs gcc, libegl-dev, libgles-dev): compute + render work
            compared bit for bit, so it also catches wrong results (artifacts).
            Its reference (DIR/gpuverify-ref.txt) is made once at gpu offset 0.
            --gputest vkmark: vkmark headless; catches GPU hangs only

A step fails on: an mprime error (rounding, SUMOUT, wrong result), a stress-ng
verify failure, a load that exits by itself, a vkmark error, a gpuverify
mismatch or GPU reset, a new kernel
message (machine check, hardware error, GPU hang, lockup, segfault...), a new
rasdaemon record, or a crash. Before every step and part the state file is
written and fsync'd, so after a crash and reboot, `run` sees the unfinished step
(and a different boot id), marks it failed with the previous boot's kernel
errors, and carries on. The boot service only ever applies the values in
/etc/default/gt60-undervolt, so a crash always comes back on known-good values.

Search: start at --start (default 0) and go down by --coarse mV while steps
pass. After the first failure, step back up and test --fine mV below the last
pass. The limit is the lowest passing offset; the suggested daily value is the
limit plus --margin mV. Core and GPU sweeps go on until a step fails (or to
--stop; the only default bound is undervolt.py's -250 mV typo guard, not a
hardware limit). The cache sweep stops at the core value (--core, or the
suggestion of a finished core sweep): a deeper cache offset saved no measurable
power on the test CPU.

Usage (run as yourself; it re-runs itself via pkexec, and the loads run as you):
  uvtest.py readback                       # do core and cache share a rail?
  uvtest.py check [--core MV --cache MV --gpu MV] [--quick | --scale X]
  uvtest.py run --plane core|cache|gpu [--start 0] [--stop MV]
                [--coarse 10] [--fine 5] [--margin 15] [--scale X] [--fresh]
                [--core MV --cache MV --gpu MV]   # the planes not being swept
  uvtest.py status [--plane P]
  G-low     (verify only) gpuverify light mode (little work per round, random
            20-500 ms pauses) with the iGPU clock capped at its minimum (RPn,
            via sysfs; restored afterwards): the lowest-voltage point and idle
            (RC6) <-> busy transitions, as when the iGPU only drives the display
  G-bursts  the same without the cap: clocks wander through the middle range

Common: --pl1 21 --pl2 28 --tau 4 (power limit during the test; the previous
value is restored at the end; --no-pl keeps the current one), --gputest
verify|vkmark (a sweep keeps the one it started with), --mprime PATH (default:
`mprime` in PATH, else ~/mprime/mprime), --dir DIR (default uvtest-results in
the repo: state, log, samples.csv, results.csv, outputs).
Durations per part at --scale 1: A 40 s per core, B 30 s per pair, C 40 + 90 s,
D-bursts 45 s, E 30 s per core, L 60 s, D-idle 90 s, G 120 s, G-low and
G-bursts 60 s each; about 11 minutes per CPU step, 5.5 per GPU step. --quick = --scale 0.2.
Don't press the Cooler Boost key during a test: a cooler CPU is more stable, so
the result would be optimistic. The fan curve in the EC is used as it is.
"""
import argparse
import glob
import json
import os
import pwd
import random
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import time

TOOLS = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(TOOLS)
sys.path.insert(0, TOOLS)
import undervolt as uv   # noqa: E402  (MSR 0x150 mailbox helpers)

PLANES = ('core', 'cache', 'gpu')
UV_DEFAULTS = '/etc/default/gt60-undervolt'
RAPL = '/sys/class/powercap/intel-rapl:0/'
EC = '/sys/kernel/debug/ec/ec0/io'
RASDB = '/var/lib/rasdaemon/ras-mc_event.db'
KPAT = re.compile(r'mce:|machine check|hardware error|\bMCE\b|GPU HANG|i915.*(hang|reset)|'
                  r'segfault|general protection|traps:|soft lockup|hard lockup|'
                  r'rcu.*stall|BUG:|Oops|watchdog', re.I)
MPRIME_BAD = re.compile(r'FATAL ERROR|ILLEGAL SUMOUT|SUMOUT error|Hardware failure|'
                        r'Possible hardware|TORTURE TEST FAILED|Rounding was', re.I)
BASE = {'A': 40, 'B': 30, 'C': 90, 'D': 45, 'E': 30, 'L': 60, 'I': 90, 'G': 120, 'H': 60}
PSTORE_DIR = '/var/lib/systemd/pstore'
PSTORE_SYS = '/sys/fs/pstore'
PANIC_PAT = re.compile(r'panic|mce:|machine check|hardware error|BUG:|Oops|general protection|'
                       r'RIP:|watchdog|lockup', re.I)
PANIC_SKIP = re.compile(r'Kernel Offset|Shutting down cpus|---\[ end')

USER = None          # pwd entry of the calling user; loads run as them
MPRIME = None        # --mprime
CHILDREN = []        # Popen objects to kill on exit
OUT = None           # output directory
GPUTEST = 'verify'   # G-igpu load: verify or vkmark


# ---------------------------------------------------------------- small helpers

def calling_user():
    for k in ('PKEXEC_UID', 'SUDO_UID'):
        if os.environ.get(k):
            return pwd.getpwuid(int(os.environ[k]))
    return pwd.getpwuid(os.getuid())


def own(path):
    if os.getuid() == 0 and USER:
        os.chown(path, USER.pw_uid, USER.pw_gid)


def drop_privileges():
    if os.getuid() == 0 and USER.pw_uid != 0:
        os.setgroups([])
        os.setgid(USER.pw_gid)
        os.setuid(USER.pw_uid)


def user_env():
    return {'HOME': USER.pw_dir, 'USER': USER.pw_name, 'LOGNAME': USER.pw_name,
            'PATH': '/usr/local/bin:/usr/bin:/bin', 'LANG': 'C.UTF-8'}


def fsync_dir(d):
    fd = os.open(d, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_json(path, obj):
    tmp = path + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(obj, f, indent=1)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    fsync_dir(os.path.dirname(path))
    own(path)


def append(path, line):
    new = not os.path.exists(path)
    with open(path, 'a') as f:
        f.write(line + '\n')
        f.flush()
        os.fsync(f.fileno())
    if new:
        own(path)


def log(msg):
    line = time.strftime('%Y-%m-%d %H:%M:%S ') + msg
    print(line, flush=True)
    append(os.path.join(OUT, 'uvtest.log'), line)


def boot_id():
    return open('/proc/sys/kernel/random/boot_id').read().strip()


def fmt_offsets(o):
    return ' '.join(f'{p} {o[p]:+g}' for p in PLANES)


# ------------------------------------------------------------- voltage planes

def safe_offsets():
    """The boot service's values (known good), else 0."""
    o = {p: 0.0 for p in PLANES}
    try:
        txt = open(UV_DEFAULTS).read()
    except OSError:
        return o
    for p in PLANES:
        m = re.search(rf'--{p}\s+(-?\d+(?:\.\d+)?)', txt)
        if m:
            o[p] = float(m.group(1))
    return o


def read_offsets():
    return {p: round(uv.offset_units(uv.mailbox(uv.PLANES[p], 0x10)) / 1.024, 1)
            for p in PLANES}


def apply_offsets(o):
    for p in PLANES:
        lo, hi = uv.LIMITS[p]
        if not lo <= o[p] <= hi:
            sys.exit(f'refusing: {p} {o[p]:g} mV is outside {lo}..{hi} mV')
    for p in PLANES:
        plane, units = uv.PLANES[p], round(o[p] * 1.024)
        cur = uv.mailbox(plane, 0x10)
        if uv.offset_units(cur) != units:
            uv.mailbox(plane, 0x11, uv.with_offset(cur, units))
            back = uv.mailbox(plane, 0x10)
            if uv.offset_units(back) != units:
                sys.exit(f'{p}: read-back differs: {uv.describe(back)}')


# ---------------------------------------------------------------- sensors

class Sensors:
    def __init__(self):
        self.fds = {}
        self.temps = {}
        for lbl in glob.glob('/sys/devices/platform/coretemp.0/hwmon/hwmon*/temp*_label'):
            name = open(lbl).read().strip().replace('Package id 0', 'pkg').replace('Core ', 'c')
            self.temps[name] = lbl.replace('_label', '_input')
        self.e_max = int(open(RAPL + 'max_energy_range_uj').read())
        self.e_last, self.t_last = self.energy(), time.time()
        self.igpu = next(iter(glob.glob('/sys/class/drm/card[0-9]/gt_act_freq_mhz')), None)
        self.ec_ok = self.ec() is not None
        if not self.ec_ok:
            subprocess.run(['modprobe', 'ec_sys'], capture_output=True)
            self.ec_ok = self.ec() is not None

    def rdmsr(self, cpu, reg):
        if cpu not in self.fds:
            self.fds[cpu] = os.open(f'/dev/cpu/{cpu}/msr', os.O_RDONLY)
        return int.from_bytes(os.pread(self.fds[cpu], 8, reg), 'little')

    def energy(self):
        return int(open(RAPL + 'energy_uj').read())

    @staticmethod
    def ec():
        try:
            with open(EC, 'rb') as f:
                return f.read(256)
        except OSError:
            return None

    def sample(self, cpus):
        now, e = time.time(), self.energy()
        de = (e - self.e_last) % self.e_max
        watts = de / 1e6 / max(now - self.t_last, 1e-3)
        self.e_last, self.t_last = e, now
        s = {k: int(open(v).read()) / 1000 for k, v in self.temps.items()}
        s['W'] = round(watts, 2)
        mhz = [int(open(f'/sys/devices/system/cpu/cpu{c}/cpufreq/scaling_cur_freq').read())
               for c in cpus]
        s['MHz'] = round(sum(mhz) / len(mhz) / 1000)
        s['VID'] = round(max((self.rdmsr(c, 0x198) >> 32 & 0xFFFF) / 8192 for c in cpus), 4)
        s['thr'] = int(any(self.rdmsr(c, 0x19C) & 1 for c in cpus) or self.rdmsr(0, 0x1B1) & 1)
        if self.igpu:
            s['iGPU'] = int(open(self.igpu).read())
        if self.ec_ok:
            r = self.ec()
            s['fan'] = r[0x71]
            s['boost'] = r[0x98] >> 7 & 1
        return s


def ras_count():
    try:
        con = sqlite3.connect(f'file:{RASDB}?mode=ro', uri=True)
        try:
            tabs = [r[0] for r in con.execute("select name from sqlite_master where type='table'")]
            return sum(con.execute(f'select count(*) from "{t}"').fetchone()[0]
                       for t in tabs if t.endswith(('_record', '_event')))
        finally:
            con.close()
    except sqlite3.Error:
        return None


def kernel_errors(since=None, boot='0'):
    cmd = ['journalctl', '-k', '-b', boot, '--no-pager', '-o', 'short-iso']
    if since:
        cmd += ['--since', f'@{int(since)}']
    r = subprocess.run(cmd, capture_output=True, text=True)
    return [ln for ln in r.stdout.splitlines() if KPAT.search(ln)]


# ---------------------------------------------------------------- topology

def pstore_panic(since):
    """The cause lines (panic, MCE, BUG, Oops...) of the first kernel crash record
    written since `since`. The journal usually loses the last minutes before a
    crash; EFI pstore keeps the kernel log, and systemd-pstore copies it to
    /var/lib/systemd/pstore/<crash time>/ at the next boot."""
    recs = {}
    for f in glob.glob(os.path.join(PSTORE_DIR, '*', '*', 'dmesg*')):
        t = os.path.basename(os.path.dirname(os.path.dirname(f)))
        if t.isdigit():
            recs.setdefault(int(t), []).append(f)
    for f in glob.glob(os.path.join(PSTORE_SYS, 'dmesg*')):    # not yet archived
        try:
            recs.setdefault(int(os.path.getmtime(f)), []).append(f)
        except OSError:
            pass
    recs = {t: fs for t, fs in recs.items() if t >= since - 60}
    if not recs:
        return []
    lines = set()
    for f in recs[min(recs)]:
        try:
            for ln in open(f, errors='replace'):
                m = re.match(r'<(\d)>\[\s*([\d.]+)\]\s*(.*)', ln)
                if m and (int(m.group(1)) <= 2 or PANIC_PAT.search(m.group(3))) \
                        and not PANIC_SKIP.match(m.group(3)):
                    lines.add((float(m.group(2)), m.group(3).strip()))
        except OSError:
            pass
    return [t for _, t in sorted(lines)][:8]


def first_threads():
    """One logical CPU per physical core, e.g. [0, 1, 2, 3]."""
    seen, out = set(), []
    for d in sorted(glob.glob('/sys/devices/system/cpu/cpu[0-9]*'),
                    key=lambda p: int(re.search(r'\d+$', p).group())):
        if not os.path.exists(d + '/topology/core_id'):
            continue
        core = open(d + '/topology/core_id').read().strip()
        if core not in seen:
            seen.add(core)
            out.append(int(re.search(r'\d+$', d).group()))
    return out


ALL_CPUS = list(range(os.cpu_count()))


# ---------------------------------------------------------------- loads

def start(cmd, outfile, cwd=None):
    f = open(outfile, 'w')
    own(outfile)
    p = subprocess.Popen(cmd, stdout=f, stderr=subprocess.STDOUT, env=user_env(),
                         cwd=cwd or os.path.join(OUT, 'out'),     # pkexec's cwd is /root
                         preexec_fn=drop_privileges, start_new_session=True)
    p.outfile = outfile
    CHILDREN.append(p)
    return p


def stop(p, sig=signal.SIGINT, wait=15):
    if p.poll() is None:
        try:
            os.killpg(p.pid, signal.SIGCONT)
            os.killpg(p.pid, sig)
            p.wait(wait)
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGKILL)
            p.wait()
        except ProcessLookupError:
            pass
    if p in CHILDREN:
        CHILDREN.remove(p)
    return open(p.outfile, errors='replace').read()


def mprime_bin():
    for path in (MPRIME, shutil.which('mprime'), os.path.join(USER.pw_dir, 'mprime', 'mprime')):
        if path and os.access(path, os.X_OK):
            return path
    sys.exit('mprime not found: get the Linux 64-bit build from mersenne.org, unpack it '
             'to ~/mprime, or pass --mprime PATH')


def load_mprime(tag, cpus, cores, ht, avx=True):
    wd = os.path.join(OUT, 'mprime', tag)
    shutil.rmtree(wd, ignore_errors=True)
    os.makedirs(wd)
    own(wd)
    cfg = os.path.join(wd, 'prime.txt')
    with open(cfg, 'w') as f:
        f.write('V30OptionsConverted=1\nStressTester=1\nUsePrimenet=0\nEnableSetAffinity=0\n'
                f'TortureCores={cores}\nTortureHyperthreading={int(ht)}\nTortureMem=0\n'
                'MinTortureFFT=36\nMaxTortureFFT=248\nTortureTime=1\n')
        if not avx:     # SSE2 FFTs: less power, so the core reaches its turbo clock
            f.write('CpuSupportsAVX=0\nCpuSupportsAVX2=0\nCpuSupportsFMA3=0\n')
    own(cfg)
    cmd = ['taskset', '-c', ','.join(map(str, cpus)), mprime_bin(), '-d', '-t', f'-w{wd}']
    p = start(cmd, os.path.join(OUT, 'out', tag + '.txt'), cwd=wd)

    def finish():
        early = p.poll()
        out = stop(p, signal.SIGINT)
        if early is not None:
            return f'mprime exited by itself (code {early})'
        bad = MPRIME_BAD.search(out)
        if bad:
            line = next(ln for ln in out.splitlines() if MPRIME_BAD.search(ln))
            return f'mprime: {line.strip()}'
        errs = re.findall(r'completed (\d+) tests .* (\d+) errors, (\d+) warnings', out)
        if not errs:
            return 'mprime: no completion summary (killed?)'
        if any(int(e) or int(w) for _, e, w in errs):
            return f'mprime: errors/warnings {errs}'
        return None
    return p, finish, None


def load_light(tag, cpus, pct=10):
    """stress-ng at a low duty cycle: low clocks, constant idle <-> busy transitions."""
    cmd = ['stress-ng', '--cpu', str(len(cpus)), '--cpu-load', str(pct),
           '--taskset', ','.join(map(str, cpus)), '--cpu-method', 'all', '--verify',
           '--timeout', '1d', '--metrics-brief']
    p = start(cmd, os.path.join(OUT, 'out', tag + '.txt'))

    def finish():
        early = p.poll()
        out = stop(p, signal.SIGINT)
        if early is not None:
            return f'stress-ng exited by itself (code {early})'
        if re.search(r'failed:\s*[1-9]|verif\w* fail|fail\w*.*mismatch', out, re.I):
            line = next(ln for ln in out.splitlines() if re.search(r'fail', ln, re.I))
            return f'stress-ng: {line.strip()}'
        return None
    return p, finish, None


def load_bursts(tag, cpus):
    cmd = ['stress-ng', '--cpu', str(len(cpus)), '--taskset', ','.join(map(str, cpus)),
           '--cpu-method', 'all', '--verify', '--timeout', '1d', '--metrics-brief']
    p = start(cmd, os.path.join(OUT, 'out', tag + '.txt'))
    state = {'running': True, 'next': time.time() + random.uniform(0.02, 0.5)}

    def tick():
        if time.time() >= state['next'] and p.poll() is None:
            os.killpg(p.pid, signal.SIGCONT if not state['running'] else signal.SIGSTOP)
            state['running'] = not state['running']
            state['next'] = time.time() + random.uniform(0.02, 0.5)

    def finish():
        early = p.poll()
        out = stop(p, signal.SIGINT)
        if early is not None:
            return f'stress-ng exited by itself (code {early})'
        if re.search(r'failed:\s*[1-9]|verif\w* fail|fail\w*.*mismatch', out, re.I):
            line = next(ln for ln in out.splitlines() if re.search(r'fail', ln, re.I))
            return f'stress-ng: {line.strip()}'
        return None
    return p, finish, tick


def igpu_uuid():
    if not shutil.which('vkmark'):
        return None
    r = subprocess.run(['vkmark', '--list-devices'], capture_output=True, text=True)
    name = None
    for ln in r.stdout.splitlines():
        if 'name' in ln.lower():
            name = ln
        m = re.search(r'uuid\W*([0-9a-f]{32})', ln, re.I)
        if m and name and 'intel' in name.lower():
            return m.group(1)
    return None


def load_vkmark(tag, uuid):
    out = os.path.join(OUT, 'out', tag + '.txt')
    st = {'p': None, 'log': '', 'err': None}

    def launch():
        st['p'] = start(['vkmark', '--winsys', 'headless', '--use-device', uuid], out)

    def tick():
        p = st['p']
        if p.poll() is not None:            # finished a round of scenes: check, restart
            txt = stop(p)
            st['log'] += txt
            if p.returncode != 0 or re.search(r'DEVICE_LOST|error', txt, re.I):
                st['err'] = st['err'] or f'vkmark exit {p.returncode}'
            else:
                launch()
    launch()

    def finish():
        p = st['p']
        if p.poll() is None:
            stop(p, signal.SIGTERM)
        return st['err']
    return st['p'], finish, tick


def gpuverify_bin():
    """Build tools/gpuverify.c into DIR/bin (as the user) when missing or out of date."""
    src = os.path.join(TOOLS, 'gpuverify.c')
    exe = os.path.join(OUT, 'bin', 'gpuverify')
    if os.path.exists(exe) and os.path.getmtime(exe) >= os.path.getmtime(src):
        return exe
    if not os.path.isdir(os.path.dirname(exe)):
        os.makedirs(os.path.dirname(exe))
        own(os.path.dirname(exe))
    r = subprocess.run(['gcc', '-O2', '-Wall', '-o', exe, src, '-lEGL', '-lGLESv2'],
                       capture_output=True, text=True, env=user_env(),
                       preexec_fn=drop_privileges)
    if r.returncode:
        sys.exit('building gpuverify failed (apt install gcc libegl-dev libgles-dev):\n'
                 + r.stderr)
    log(f'built {exe}')
    return exe


GV_REF = 'gpuverify-ref.txt'
GV_BAD = re.compile(r'^(MISMATCH|GPU RESET|GL error).*', re.M)


GV_REF_LIGHT = 'gpuverify-ref-light.txt'
GV_LIGHT = ['--iters', '256', '--layers', '6', '--gap-ms', '20:500']   # light mode
SYSFS_SAVED = {}     # sysfs files changed during a part -> value to put back


def gpuverify_reference():
    """Make the reference hashes once (full and light mode), at the gpu offset 0
    (the other planes at their known-good values)."""
    todo = [(r, a) for r, a in ((GV_REF, []), (GV_REF_LIGHT, GV_LIGHT))
            if not os.path.exists(os.path.join(OUT, r))]
    if not todo:
        return
    apply_offsets(dict(SAFE, gpu=0))
    for name, extra in todo:
        ref = os.path.join(OUT, name)
        log(f'gpuverify: making the reference {name} at gpu offset 0')
        p = start([gpuverify_bin(), '--seconds', '10', '--ref', ref] + extra,
                  os.path.join(OUT, 'out', name))
        try:
            p.wait(120)
        except subprocess.TimeoutExpired:
            pass
        out = stop(p, signal.SIGTERM)
        for ln in out.splitlines():
            log(f'  {ln}')
        if p.returncode != 0 or not os.path.exists(ref):
            sys.exit('gpuverify reference failed: see the lines above')
        own(ref)


def igpu_sysfs():
    """The Intel GPU's DRM sysfs directory (with the gt_*_freq_mhz files), or None."""
    return next(iter(sorted(os.path.dirname(f) for f in
                            glob.glob('/sys/class/drm/card[0-9]/gt_RPn_freq_mhz'))), None)


def sysfs_set(path, value):
    SYSFS_SAVED.setdefault(path, open(path).read().strip())
    with open(path, 'w') as f:
        f.write(str(value))


def sysfs_restore():
    for path, value in list(SYSFS_SAVED.items()):
        try:
            with open(path, 'w') as f:
                f.write(value)
        except OSError as e:
            log(f'warning: could not restore {path} to {value}: {e}')
        del SYSFS_SAVED[path]


def cap_igpu_min():
    """Hold the iGPU at its lowest clock (RPn): max and boost frequency = RPn."""
    d = igpu_sysfs()
    if d is None:
        sys.exit('no Intel GPU frequency controls in /sys/class/drm')
    rpn = open(os.path.join(d, 'gt_RPn_freq_mhz')).read().strip()
    for name in ('gt_boost_freq_mhz', 'gt_max_freq_mhz'):
        sysfs_set(os.path.join(d, name), rpn)


def load_gpuverify(tag, light=False, cap=False):
    out = os.path.join(OUT, 'out', tag + '.txt')
    if cap:
        cap_igpu_min()
    ref = os.path.join(OUT, GV_REF_LIGHT if light else GV_REF)
    p = start([gpuverify_bin(), '--ref', ref] + (GV_LIGHT if light else []), out)

    def finish():
        early = p.poll()
        txt = stop(p, signal.SIGTERM)
        if cap:
            sysfs_restore()
        bad = GV_BAD.search(txt)
        if bad:
            return 'gpuverify: ' + bad.group(0).strip()
        if early is not None:
            return f'gpuverify exited by itself (code {early}): ' + \
                (txt.strip().splitlines() or [''])[-1]
        if not re.search(r'^gpuverify: \d+ iterations .* 0 errors$', txt, re.M):
            return 'gpuverify: no clean summary line'
        return None
    return p, finish, None


# ---------------------------------------------------------------- battery

def battery(kind, scale):
    """List of (tag, seconds, cpus sampled, starter)."""
    sec = {k: max(5, round(v * scale)) for k, v in BASE.items()}
    cores = first_threads()
    parts = []
    if kind in ('cpu', 'all'):
        for c in cores:
            parts.append((f'A-core{c}', sec['A'], [c],
                          lambda t, c=c: load_mprime(t, [c], 1, False, avx=False)))
        for a, b in zip(cores[0::2], cores[1::2]):
            parts.append((f'B-cores{a}{b}', sec['B'], [a, b],
                          lambda t, a=a, b=b: load_mprime(t, [a, b], 2, False, avx=False)))
        c = cores[-1]
        parts.append((f'C-avx{c}', sec['A'], [c], lambda t, c=c: load_mprime(t, [c], 1, False)))
        parts.append(('C-all', sec['C'], ALL_CPUS,
                      lambda t: load_mprime(t, ALL_CPUS, len(cores), True)))
        parts.append(('D-bursts', sec['D'], ALL_CPUS, lambda t: load_bursts(t, ALL_CPUS)))
        for c in cores:
            parts.append((f'E-burst{c}', sec['E'], [c], lambda t, c=c: load_bursts(t, [c])))
        parts.append(('L-light', sec['L'], cores, lambda t: load_light(t, cores)))
    if kind in ('gpu', 'all') and GPUTEST == 'verify':
        parts.append(('G-igpu', sec['G'], [0], load_gpuverify))
        parts.append(('G-low', sec['H'], [0], lambda t: load_gpuverify(t, light=True, cap=True)))
        parts.append(('G-bursts', sec['H'], [0], lambda t: load_gpuverify(t, light=True)))
    elif kind in ('gpu', 'all'):
        uuid = igpu_uuid()
        if uuid:
            parts.append(('G-igpu', sec['G'], [0], lambda t, u=uuid: load_vkmark(t, u)))
        elif kind == 'gpu':
            sys.exit('gpu plane needs vkmark with the Intel GPU visible: apt install vkmark')
        else:
            log('note: vkmark missing or no Intel Vulkan device; skipping G-igpu')
    parts.append(('D-idle', sec['I'], ALL_CPUS, None))
    return parts


def run_part(tag, secs, cpus, starter, sens, step):
    t0, ras0 = time.time(), ras_count()
    p = finish = tick = None
    if starter:
        p, finish, tick = starter(tag)
    rows, nxt, err = [], time.time() + 1, None
    end = t0 + secs
    while time.time() < end:
        if tick:
            tick()
        if p is not None and getattr(p, 'poll', None) and p.poll() is not None \
                and tick is None:
            break                                # a load exited on its own
        if time.time() >= nxt:
            s = sens.sample(cpus)
            rows.append(s)
            append(os.path.join(OUT, 'samples.csv'), ','.join(
                [f'{time.time():.1f}', step, tag] + [f'{k}={v}' for k, v in s.items()]))
            nxt += 1
        time.sleep(0.01 if tick else 0.2)
    if finish:
        err = finish()
    if err is None:
        k = kernel_errors(since=t0 - 1)
        if k:
            err = 'kernel: ' + k[-1]
    if err is None and ras0 is not None and (ras_count() or 0) > ras0:
        err = 'rasdaemon: new hardware error record'
    hot = [r for r in rows if r.get('thr')]
    summ = {'part': tag, 'ok': err is None, 'reason': err or '', 'secs': round(time.time() - t0),
            'tmax': max((max(v for k, v in r.items() if k == 'pkg' or re.fullmatch(r'c\d', k))
                         for r in rows), default=0),
            'vid': max((r['VID'] for r in rows), default=0),
            'MHz': round(sum(r['MHz'] for r in rows) / len(rows)) if rows else 0,
            'W': round(sum(r['W'] for r in rows) / len(rows), 1) if rows else 0,
            'throttle_s': len(hot), 'fan_max': max((r.get('fan', 0) for r in rows), default=0),
            'iGPU': round(sum(r.get('iGPU', 0) for r in rows) / len(rows)) if rows else 0}
    if any(r.get('boost') for r in rows):
        summ['reason'] += ' [Cooler Boost was on]'
    log(f'  {tag:12} {"ok  " if summ["ok"] else "FAIL"} {summ["secs"]:4d}s  '
        f'max {summ["tmax"]:.0f}C  VID {summ["vid"]:.3f}V  {summ["MHz"]} MHz  '
        f'{summ["W"]} W  fan {summ["fan_max"]}%'
        + (f'  iGPU {summ["iGPU"]} MHz' if tag.startswith('G') else '')
        + (f'  throttled {len(hot)}s' if hot else '') + (f'  {err}' if err else ''))
    return summ


def run_battery(kind, scale, offsets, sens, on_part=None):
    step = fmt_offsets(offsets).replace(' ', '')
    results = []
    for tag, secs, cpus, starter in battery(kind, scale):
        if on_part:
            on_part(tag)
        r = run_part(tag, secs, cpus, starter, sens, step)
        results.append(r)
        if not r['ok']:
            break
    return results


# ---------------------------------------------------------------- power limit

def set_pl(args):
    if args.no_pl:
        return None
    saved = uv.rdmsr(0x610)
    subprocess.run([sys.executable, os.path.join(TOOLS, 'plclamp.py'), 'apply',
                    '--pl1', str(args.pl1), '--pl2', str(args.pl2), '--tau', str(args.tau),
                    '--yes'], check=True, stdout=subprocess.DEVNULL)
    log(f'power limit {args.pl1}/{args.pl2} W, tau {args.tau} s (was MSR 0x610 = 0x{saved:016x})')
    return saved


def restore_pl(saved):
    if saved is not None:
        uv.wrmsr(0x610, saved)
        log(f'power limit restored (MSR 0x610 = 0x{saved:016x})')


# ---------------------------------------------------------------- commands

def result_row(path, kind, offsets, results, verdict):
    hdr = 'time,kind,core,cache,gpu,verdict,failed_part,reason,A_tmax,A_vid,C_MHz,C_W,C_tmax,G_MHz'
    if not os.path.exists(path):
        append(path, hdr)
    by = {r['part'][:1]: r for r in results}
    a = [r for r in results if r['part'].startswith('A-')]
    bad = next((r for r in results if not r['ok']), None)
    c = by.get('C', {})
    vals = [time.strftime('%Y-%m-%dT%H:%M:%S'), kind] + [f'{offsets[p]:g}' for p in PLANES] + [
        verdict, bad['part'] if bad else '', (bad['reason'] if bad else '').replace(',', ';'),
        f'{max((r["tmax"] for r in a), default=0):.0f}',
        f'{max((r["vid"] for r in a), default=0):.4f}',
        str(c.get('MHz', '')), str(c.get('W', '')), f'{c.get("tmax", 0):.0f}' if c else '',
        str(by.get('G', {}).get('iGPU', ''))]
    append(path, ','.join(vals))


def cmd_check(args, sens):
    offs = {p: getattr(args, p) if getattr(args, p) is not None else SAFE[p] for p in PLANES}
    log(f'check: {fmt_offsets(offs)}  scale {args.scale}  gputest {GPUTEST}')
    if GPUTEST == 'verify':
        gpuverify_reference()
    apply_offsets(offs)
    res = run_battery('all', args.scale, offs, sens)
    ok = all(r['ok'] for r in res)
    result_row(os.path.join(OUT, 'results.csv'), 'check', offs, res, 'pass' if ok else 'FAIL')
    log(f'check {"PASSED" if ok else "FAILED"}')
    return ok


def next_offset(s):
    if s['last_pass'] is None:
        return None if s['first_fail'] is not None else s['start']
    step = s['fine'] if s['first_fail'] is not None else s['coarse']
    cand = s['last_pass'] - step
    if s['first_fail'] is not None and cand <= s['first_fail']:
        return None
    if cand < s['stop']:
        return s['stop'] if s['last_pass'] > s['stop'] else None
    return cand


def cmd_run(args, sens):
    global GPUTEST
    path = os.path.join(OUT, f'state-{args.plane}.json')
    s = None if args.fresh or not os.path.exists(path) else json.load(open(path))
    if s is None:
        fixed = {p: getattr(args, p) if getattr(args, p) is not None else SAFE[p]
                 for p in PLANES}
        s = {'plane': args.plane, 'fixed': fixed, 'start': args.start, 'stop': args.stop,
             'coarse': args.coarse, 'fine': args.fine, 'margin': args.margin,
             'scale': args.scale, 'gputest': GPUTEST, 'last_pass': None, 'first_fail': None,
             'current': None, 'history': [], 'done': False}
        write_json(path, s)
        log(f'new sweep: {args.plane} from {args.start} to {args.stop} mV, '
            f'steps {args.coarse}/{args.fine}, others {fmt_offsets(fixed)}')
    else:
        log(f'resuming sweep: {s["plane"]}, last pass {s["last_pass"]}, '
            f'first fail {s["first_fail"]}')
    kind = 'gpu' if s['plane'] == 'gpu' else 'cpu'
    if kind == 'gpu':
        if s.get('gputest', 'vkmark') != GPUTEST:
            log(f'this sweep started with --gputest {s.get("gputest", "vkmark")}: keeping it '
                f'(use --fresh to start over with {GPUTEST})')
        GPUTEST = s.get('gputest', 'vkmark')
        if GPUTEST == 'verify':
            gpuverify_reference()

    cur = s['current']
    if cur:
        if cur['boot'] != boot_id() and not cur.get('interrupted'):
            kerr = kernel_errors(boot='-1')[-10:]
            panic = pstore_panic(time.mktime(time.strptime(cur['time'], '%Y-%m-%dT%H:%M:%S')))
            reason = 'crash/reboot' + (f' ({panic[0]})' if panic else '')
            log(f'step {cur["offset"]:+g} mV was running ({cur["part"]}) when the system went '
                f'down: counted as a FAIL')
            for ln in kerr:
                log(f'  previous boot: {ln}')
            for ln in panic:
                log(f'  crash record: {ln}')
            s['history'].append({'offset': cur['offset'], 'verdict': 'FAIL',
                                 'part': cur['part'], 'reason': reason,
                                 'kernel': kerr + panic, 'time': cur['time']})
            s['first_fail'] = cur['offset'] if s['first_fail'] is None \
                else max(s['first_fail'], cur['offset'])
            offs = dict(s['fixed'], **{s['plane']: cur['offset']})
            result_row(os.path.join(OUT, 'results.csv'), s['plane'], offs,
                       [{'part': cur['part'], 'ok': False, 'reason': reason,
                         'tmax': 0, 'vid': 0}], 'FAIL')
        else:
            log(f'step {cur["offset"]:+g} mV was interrupted: testing it again')
        s['current'] = None
        write_json(path, s)

    try:
        sweep(s, path, kind)
    except (KeyboardInterrupt, SystemExit):
        if s['current']:            # stopped by Ctrl-C or SIGTERM, not a crash
            s['current']['interrupted'] = True
            write_json(path, s)
            log(f'stopped during {s["current"]["offset"]:+g} mV; `run --plane {s["plane"]}` '
                f'tests that step again')
        raise
    write_json(path, s)
    report(s)


def sweep(s, path, kind):
    while not s['done']:
        off = next_offset(s)
        if off is None:
            s['done'] = True
            break
        offs = dict(s['fixed'], **{s['plane']: off})
        log(f'step {s["plane"]} {off:+g} mV  ({fmt_offsets(offs)})')
        s['current'] = {'offset': off, 'part': 'apply', 'boot': boot_id(),
                        'time': time.strftime('%Y-%m-%dT%H:%M:%S')}
        write_json(path, s)
        apply_offsets(offs)

        def on_part(tag):
            s['current']['part'] = tag
            write_json(path, s)
        res = run_battery(kind, s['scale'], offs, SENS, on_part)
        ok = all(r['ok'] for r in res)
        if not ok:
            apply_offsets(SAFE)
            time.sleep(2)
        bad = next((r for r in res if not r['ok']), None)
        s['history'].append({'offset': off, 'verdict': 'pass' if ok else 'FAIL',
                             'part': bad['part'] if bad else '',
                             'reason': bad['reason'] if bad else '', 'parts': res,
                             'time': s['current']['time']})
        if ok:
            s['last_pass'] = off
        else:
            s['first_fail'] = off if s['first_fail'] is None else max(s['first_fail'], off)
        s['current'] = None
        write_json(path, s)
        result_row(os.path.join(OUT, 'results.csv'), s['plane'], offs, res,
                   'pass' if ok else 'FAIL')


def suggestion(s):
    """Daily value of a finished sweep: limit + margin, rounded to 5 mV."""
    if not s.get('done') or s['last_pass'] is None:
        return None
    return min(0, 5 * round((s['last_pass'] + s['margin']) / 5))


def core_result():
    """The suggested core value from a finished core sweep, or None."""
    try:
        return suggestion(json.load(open(os.path.join(OUT, 'state-core.json'))))
    except (OSError, ValueError, KeyError):
        return None


def report(s):
    log(f'sweep {s["plane"]}: ' + ('done' if s['done'] else 'in progress'))
    for h in s['history']:
        log(f'  {h["offset"]:+6g} mV  {h["verdict"]:4}  {h["part"]} {h["reason"]}')
    if s['done']:
        if s['last_pass'] is None:
            log(f'  the start value {s["start"]:+g} mV failed: '
                + ('unstable even without this offset; check the other planes\' values'
                   if s['start'] == 0 else 'rerun with a higher --start'))
        else:
            sugg = suggestion(s)
            if s['first_fail'] is not None:
                stop_note = ''
            elif s['plane'] == 'cache' and s['stop'] == s['fixed']['core']:
                stop_note = ' (reached the core value; the cache is not swept deeper)'
            elif s['stop'] <= uv.LIMITS[s['plane']][0]:
                stop_note = ' (no failure down to the -250 mV guard of undervolt.py)'
            else:
                stop_note = ' (reached --stop; may go lower)'
            log(f'  limit {s["last_pass"]:+g} mV{stop_note}; suggested daily value '
                f'{sugg:+g} mV (limit + {s["margin"]} mV margin); validate it with '
                f'`check --{s["plane"]} {sugg:g} --scale 6`')
            if s['plane'] == 'gpu' and s.get('gputest', 'vkmark') == 'vkmark':
                log('  note: vkmark only notices GPU hangs, not wrong pixels; take a larger '
                    'margin, or sweep again with --gputest verify --fresh')


def cmd_readback(args, sens):
    """Change core and cache offsets (only towards 0) under a 1-thread load on CPU 0 and
    read the core VID: if the cache offset moves the core voltage, they share a rail."""
    k = {p: SAFE[p] for p in PLANES}
    combos = [(k['core'], k['cache']), (0, k['cache']), (k['core'], 0), (0, 0)]
    # Hold the clock: VID depends on it, and with a smaller offset the power or heat
    # limit would lower it (the first readback saw 3054-3331 MHz).
    fmax = sorted(glob.glob('/sys/devices/system/cpu/cpu[0-9]*/cpufreq/scaling_max_freq'))
    saved = {f: open(f).read().strip() for f in fmax}
    for f in fmax:
        open(f, 'w').write(str(args.mhz * 1000))
    p = start(['taskset', '-c', '0', 'stress-ng', '--cpu', '1', '--timeout', '1d'],
              os.path.join(OUT, 'out', 'readback.txt'))
    rows = []
    try:
        time.sleep(3)
        for core, cache in combos:
            apply_offsets(dict(k, core=core, cache=cache))
            time.sleep(2)
            vs = []
            for _ in range(10):
                vs.append(sens.sample([0]))
                time.sleep(0.4)
            vid = sum(v['VID'] for v in vs) / len(vs)
            mhz = sum(v['MHz'] for v in vs) / len(vs)
            rows.append((core, cache, vid, mhz))
            log(f'  core {core:+5g}  cache {cache:+5g}  ->  VID {vid * 1000:6.1f} mV  '
                f'{mhz:.0f} MHz')
    finally:
        stop(p, signal.SIGTERM)
        apply_offsets(SAFE)
        for f, v in saved.items():
            open(f, 'w').write(v)
    if max(r[3] for r in rows) - min(r[3] for r in rows) > 50:
        log('warning: the clock was not steady; the comparison is unreliable')
    core_eff = (rows[1][2] - rows[0][2]) * 1000
    cache_eff = (rows[2][2] - rows[0][2]) * 1000
    log(f'core offset moves core VID by {core_eff:+.1f} mV, cache offset by {cache_eff:+.1f} mV')
    if abs(core_eff) < 20:
        log('the core offset barely shows in the VID: readback unusable, keep separate sweeps')
    elif abs(cache_eff) > abs(core_eff) / 2:
        log('the cache offset moves the core voltage about as much as the core offset: the '
            'planes are linked; one sweep with core = cache is enough')
    else:
        log('the cache offset moves the core voltage little or not at all: separate rails, '
            'sweep core and cache separately')


def main():
    global USER, OUT, SAFE, GPUTEST, MPRIME
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--dir', default=os.path.join(ROOT, 'uvtest-results'))
    ap.add_argument('--mprime', help='path to the mprime binary')
    ap.add_argument('--pl1', type=float, default=21)
    ap.add_argument('--pl2', type=float, default=28)
    ap.add_argument('--tau', type=float, default=4)
    ap.add_argument('--no-pl', action='store_true')
    ap.add_argument('--gputest', choices=('verify', 'vkmark'), default='verify',
                    help='G-igpu load: vkmark (hangs only) or gpuverify (also wrong results)')
    sub = ap.add_subparsers(dest='cmd', required=True)
    rb = sub.add_parser('readback')
    rb.add_argument('--mhz', type=int, default=2800, help='fixed clock during the readback')
    st = sub.add_parser('status')
    st.add_argument('--plane', choices=PLANES)
    for name in ('check', 'run'):
        c = sub.add_parser(name)
        for p in PLANES:
            c.add_argument(f'--{p}', type=float, metavar='MV')
        c.add_argument('--scale', type=float, default=1.0)
        c.add_argument('--quick', action='store_true', help='same as --scale 0.2')
        if name == 'run':
            c.add_argument('--plane', choices=PLANES, required=True)
            c.add_argument('--start', type=float, default=None)
            c.add_argument('--stop', type=float, default=None)
            c.add_argument('--coarse', type=float, default=10)
            c.add_argument('--fine', type=float, default=5)
            c.add_argument('--margin', type=float, default=15)
            c.add_argument('--fresh', action='store_true')
    args = ap.parse_args()
    if getattr(args, 'quick', False):
        args.scale = 0.2
    GPUTEST = args.gputest
    MPRIME = os.path.abspath(os.path.expanduser(args.mprime)) if args.mprime else None

    USER = calling_user()
    OUT = os.path.abspath(args.dir)
    for d in (OUT, os.path.join(OUT, 'out'), os.path.join(OUT, 'mprime')):
        if not os.path.isdir(d):
            os.makedirs(d)
            own(d)
    SAFE = safe_offsets()

    if args.cmd == 'status':
        for f in sorted(glob.glob(os.path.join(OUT, 'state-*.json'))):
            s = json.load(open(f))
            if args.plane in (None, s['plane']):
                report(s)
        return
    if os.getuid() != 0:
        # pkexec starts in /root: re-run this file by absolute path, with an absolute
        # --dir and --mprime
        argv, skip = [], False
        for a in sys.argv[1:]:                  # drop relative paths; OUT, MPRIME are absolute
            if skip or a.startswith(('--dir=', '--mprime=')):
                skip = False
                continue
            if a in ('--dir', '--mprime'):
                skip = True
                continue
            argv.append(a)
        os.execvp('pkexec', ['pkexec', sys.executable, os.path.abspath(__file__), '--dir', OUT]
                  + (['--mprime', MPRIME] if MPRIME else []) + argv)
    subprocess.run(['modprobe', 'msr'], check=True)
    if uv.rdmsr(uv.MSR_FLEX_RATIO) >> 20 & 1:
        sys.exit('overclocking lock is set (MSR 0x194 bit 20)')
    if args.cmd == 'run':
        lo = uv.LIMITS[args.plane][0]
        args.start = 0.0 if args.start is None else args.start
        new = args.fresh or not os.path.exists(os.path.join(OUT, f'state-{args.plane}.json'))
        if args.plane == 'cache' and new:
            core = args.core if args.core is not None else core_result()
            if core is None:
                sys.exit('the cache sweep stops at the core value: pass --core MV (the core '
                         'offset you will use), or finish a core sweep first')
            args.core = core                    # sweep the cache with the core at that value
            if args.stop is None:
                args.stop = core
        args.stop = lo if args.stop is None else max(args.stop, lo)
    if shutil.which('stress-ng') is None:
        sys.exit('stress-ng not found')

    global SENS
    sens = SENS = Sensors()
    log(f'uvtest {args.cmd}: offsets now {fmt_offsets(read_offsets())}; '
        f'known good {fmt_offsets(SAFE)}; loads run as {USER.pw_name}')
    if sens.ec_ok and sens.ec()[0x98] >> 7 & 1:
        log('warning: Cooler Boost is on; turn it off for a realistic result')
    saved = set_pl(args) if args.cmd != 'readback' else None
    signal.signal(signal.SIGTERM, lambda *_: sys.exit('terminated'))
    try:
        if args.cmd == 'readback':
            cmd_readback(args, sens)
        elif args.cmd == 'check':
            sys.exit(0 if cmd_check(args, sens) else 1)
        else:
            cmd_run(args, sens)
    except KeyboardInterrupt:
        log('interrupted')
    except SystemExit as e:
        log(f'exit: {e}')
        raise
    finally:
        sysfs_restore()                     # e.g. the iGPU clock cap of G-low
        for p in list(CHILDREN):
            stop(p, signal.SIGKILL, wait=5)
        apply_offsets(SAFE)
        restore_pl(saved)
        log(f'offsets back to {fmt_offsets(read_offsets())}')


if __name__ == '__main__':
    main()
