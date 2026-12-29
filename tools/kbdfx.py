#!/usr/bin/env python3
"""Host-driven effects for the MSI GT60 3-zone keyboard.

Both effects drive the zones with custom RGB writes (command 0x40), which
the firmware can't animate by itself.

music (default): the controller's own "audio" mode (4) stays dark, as it
expects data streamed by the Windows software. This records what the
speakers play (the default sink's monitor, via parec), splits it into bass /
mids / treble with simple filters and updates the zones about 25 times a
second: left = bass, middle = mids, right = treble; brightness follows each
band (auto gain), colours drift around the colour wheel 120 degrees apart, a
strong bass hit flashes the whole keyboard towards white, and silence fades
into a slow dim rainbow. Runs as your user (with the udev rule from
systemd/install-kbdrgb.sh).

react: the zone under each key you press lights up and fades. Each press
takes the next colour on the wheel (or --colour). Needs root, to read the
keyboard's input device; key codes are only mapped to zones, nothing is
recorded. Zones: left = Esc F1-F4 ` 1-4 Tab Q-R Caps A-F LShift Z-C LCtrl
LAlt; middle = F5-F12 5-0 - T-] G-' Enter V-/ <> RAlt Win RCtrl;
right = the rest (= Backspace \\ RShift Ins/Del/Home/End/PgUp/PgDn, arrows,
numpad). Space lights both left and middle.

heat: a thermometer. Left = CPU package temperature, middle = GPU
temperature (nouveau/amdgpu hwmon or nvidia-smi; ACPI thermal zone if
neither answers), right = CPU load. Each zone goes blue -> green -> yellow
-> red between --cool and --hot degrees (0-100 % for load). Runs as your
user.

screen: the keyboard mirrors the laptop panel: each zone shows the average
colour of its third of the screen (left/middle/right), with a saturation
boost (--saturation) because plain averages look grey. Captured with
ffmpeg's x11grab (X11 only), which also does the averaging, at ~5 % of a
core. Runs as your user.

Ctrl-C restores the colours saved with `kbdrgb --save`.

    kbdfx.py                          # music, following the default output
    kbdfx.py music --hue-speed 0.1
    sudo kbdfx.py react
    sudo kbdfx.py react --colour orange --fade 1.5 --base 5
    kbdfx.py heat --cool 45 --hot 90
    kbdfx.py screen --saturation 2
"""

import argparse
import array
import colorsys
import glob
import math
import os
import select
import signal
import struct
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
try:
    import kbdrgb                       # repo copy
except ImportError:                     # installed as /usr/local/bin/kbdrgb
    import importlib.machinery
    import importlib.util
    loader = importlib.machinery.SourceFileLoader(
        "kbdrgb", "/usr/local/bin/kbdrgb")
    spec = importlib.util.spec_from_loader("kbdrgb", loader)
    kbdrgb = importlib.util.module_from_spec(spec)
    loader.exec_module(kbdrgb)

RATE = 8000
KBD = "/dev/input/by-path/platform-i8042-serio-0-event-kbd"

# Linux key codes (input-event-codes.h) per zone; anything else is right
LEFT_KEYS = {1, 59, 60, 61, 62, 41, 2, 3, 4, 5, 15, 16, 17, 18, 19, 58, 30,
             31, 32, 33, 42, 44, 45, 46, 29, 56}
MID_KEYS = {63, 64, 65, 66, 67, 68, 87, 88, 6, 7, 8, 9, 10, 11, 12, 20,
            21, 22, 23, 24, 25, 26, 27, 34, 35, 36, 37, 38, 39, 40, 28, 47,
            48, 49, 50, 51, 52, 53, 100, 97, 127,
            125, 126, 86}  # Win and the ISO <> key are right of Space here
SPAN_KEYS = {57: (0, 1)}  # Space spans the left and middle zones


def zones_of(code):
    if code in SPAN_KEYS:
        return SPAN_KEYS[code]
    return (0,) if code in LEFT_KEYS else (1,) if code in MID_KEYS else (2,)


def one_pole(fc):
    """Coefficient of a one-pole low-pass at fc Hz."""
    return 1 - math.exp(-2 * math.pi * fc / RATE)


class Bands:
    """Bass < ~200 Hz, mids ~200-2000 Hz, treble > ~2 kHz, as RMS levels."""

    def __init__(self):
        self.a1, self.a2 = one_pole(200), one_pole(2000)
        self.l1 = self.l2 = 0.0

    def process(self, samples):
        a1, a2, l1, l2 = self.a1, self.a2, self.l1, self.l2
        sb = sm = st = 0.0
        for x in samples:
            l1 += a1 * (x - l1)         # < 200 Hz
            l2 += a2 * (x - l2)         # < 2 kHz
            sb += l1 * l1
            m = l2 - l1
            sm += m * m
            t = x - l2
            st += t * t
        self.l1, self.l2 = l1, l2
        n = max(1, len(samples))
        return [math.sqrt(v / n) for v in (sb, sm, st)]


class Envelope:
    """Fast attack, slow release, auto gain against a decaying peak."""

    def __init__(self, release=0.82, floor=150.0):
        self.v = 0.0
        self.peak = floor
        self.floor = floor
        self.release = release

    def update(self, x):
        self.peak = max(x, self.peak * 0.995, self.floor)
        y = min(1.0, x / self.peak)
        self.v = y if y > self.v else self.v * self.release
        return self.v


def main():
    ap = argparse.ArgumentParser(
        description=__doc__.split("\n\n")[0],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__[__doc__.index("music (default)"):])
    ap.add_argument("effect", nargs="?", choices=("music", "react", "heat", "screen"),
                    default="music")
    ap.add_argument("--fps", type=float, default=25)
    ap.add_argument("--hue-speed", type=float, default=0.03,
                    help="music: colour-wheel turns per second (0.03)")
    ap.add_argument("--source", default="@DEFAULT_MONITOR@",
                    help="music: PulseAudio/PipeWire source (default: what "
                    "plays)")
    ap.add_argument("--colour", help="react: fixed colour (name or RRGGBB; "
                    "default: next colour on the wheel per press)")
    ap.add_argument("--fade", type=float, default=0.8,
                    help="react: fade time in s (default 0.8)")
    ap.add_argument("--base", type=float, default=0,
                    help="react: idle brightness of the saved colours, "
                    "%% (default 0 = dark)")
    ap.add_argument("--cool", type=float, default=40,
                    help="heat: temperature shown blue, C (default 40)")
    ap.add_argument("--hot", type=float, default=90,
                    help="heat: temperature shown red, C (default 90)")
    ap.add_argument("--saturation", type=float, default=1.6,
                    help="screen: saturation boost (default 1.6)")
    ap.add_argument("--monitor", help="screen: xrandr monitor name "
                    "(default: the laptop panel, eDP/LVDS)")
    args = ap.parse_args()

    dev = kbdrgb.find_hidraw()
    if not dev:
        sys.exit("keyboard controller not found")
    try:
        fd = os.open(dev, os.O_RDWR)
    except PermissionError:
        sys.exit("no write access to %s (install systemd/install-kbdrgb.sh "
                 "or run as root)" % dev)

    if args.effect == "react":
        react(args, dev, fd)
    elif args.effect == "heat":
        heat(args, dev, fd)
    elif args.effect == "screen":
        screen(args, dev, fd)
    else:
        music(args, dev, fd)


def restore_and_exit(dev, fd, cleanup=None):
    if cleanup:
        cleanup()
    s = kbdrgb.load_conf()
    try:
        if s:
            kbdrgb.apply(s, dev=dev)
        else:
            for z in (1, 2, 3):
                kbdrgb.send(fd, [0x40, z, 255, 255, 255])
    except OSError:
        pass
    sys.exit(0)


def react(args, dev, fd):
    try:
        kfd = os.open(KBD, os.O_RDONLY | os.O_NONBLOCK)
    except PermissionError:
        sys.exit("reading the keyboard needs root: sudo %s react" % sys.argv[0])
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: restore_and_exit(dev, fd))

    fixed = None
    if args.colour:
        c = kbdrgb.parse_color(args.colour)
        if c[0] != "rgb":
            sys.exit("--colour takes a name or RRGGBB")
        fixed = tuple(v / 255 for v in c[1])
    s = kbdrgb.load_conf()
    base_rgb = [(1.0, 1.0, 1.0)] * 3
    if s and s["rgb"]:
        base_rgb = [tuple(v / 255 for v in s["zones"].get(z, ("rgb", (0, 0, 0)))[1])
                    for z in ("left", "middle", "right")]
    base = args.base / 100

    ev = struct.Struct("llHHi")
    level = [0.0, 0.0, 0.0]
    colour = [(0.0, 0.0, 0.0)] * 3
    shown = [None, None, None]
    hue = 0.0
    decay = math.exp(-1 / (args.fps * max(0.05, args.fade) / 3))
    period = 1 / args.fps
    while True:
        busy = any(v > 0.004 for v in level) or None in shown
        r, _, _ = select.select([kfd], [], [], period if busy else None)
        if r:
            try:
                data = os.read(kfd, ev.size * 64)
            except BlockingIOError:
                data = b""
            for i in range(0, len(data) - ev.size + 1, ev.size):
                _, _, typ, code, val = ev.unpack_from(data, i)
                if typ == 1 and val in (1, 2):      # press or autorepeat
                    zs = zones_of(code)
                    if val == 1:
                        hue = (hue + 0.13) % 1.0
                    for z in zs:
                        if val == 1:
                            colour[z] = (fixed or
                                         colorsys.hsv_to_rgb(hue, 1, 1))
                        level[z] = 1.0
        for z in range(3):
            v = level[z]
            rgb = tuple(int(255 * min(1.0, v * c + (1 - v) * base * b))
                        for c, b in zip(colour[z], base_rgb[z]))
            if rgb != shown[z]:
                try:
                    kbdrgb.send(fd, [0x40, z + 1, *rgb])
                    shown[z] = rgb
                except OSError:
                    pass
            level[z] = v * decay if v > 0.004 else 0.0


def hwmon_temp(names, label=None):
    """First readable temperature (C) of a hwmon device named in `names`."""
    for h in sorted(glob.glob("/sys/class/hwmon/hwmon*")):
        try:
            with open(h + "/name") as f:
                if f.read().strip() not in names:
                    continue
            for t in sorted(glob.glob(h + "/temp*_input")):
                if label:
                    try:
                        with open(t[:-6] + "_label") as f:
                            if label not in f.read():
                                continue
                    except OSError:
                        continue
                with open(t) as f:
                    return int(f.read()) / 1000
        except (OSError, ValueError):
            pass
    return None


def gpu_temp():
    t = hwmon_temp(("nouveau", "amdgpu"))
    if t is None:
        try:
            out = subprocess.run(
                ["nvidia-smi", "--query-gpu=temperature.gpu",
                 "--format=csv,noheader,nounits"], capture_output=True,
                text=True, timeout=3).stdout.split()
            t = float(out[0]) if out else None
        except (OSError, ValueError, subprocess.TimeoutExpired):
            t = None
    return t if t is not None else hwmon_temp(("acpitz",))


def cpu_times():
    with open("/proc/stat") as f:
        v = [int(x) for x in f.readline().split()[1:]]
    idle = v[3] + v[4]
    return sum(v), idle


def heat(args, dev, fd):
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: restore_and_exit(dev, fd))

    def colour(x):
        """0..1 -> blue (0.66) .. red (0) hue, full brightness."""
        x = min(1.0, max(0.0, x))
        return colorsys.hsv_to_rgb(0.66 * (1 - x), 1, 1)

    span = max(1.0, args.hot - args.cool)
    shown = [None, None, None]
    target = [0.0, 0.0, 0.0]
    cur = [None, None, None]
    last_read = 0.0
    prev = cpu_times()
    while True:
        now = time.monotonic()
        if now - last_read >= 1.0:
            last_read = now
            ct = hwmon_temp(("coretemp", "k10temp"), "Package") or \
                hwmon_temp(("coretemp", "k10temp"))
            gt = gpu_temp()
            tot, idle = cpu_times()
            dt, di = tot - prev[0], idle - prev[1]
            prev = (tot, idle)
            load = 1 - di / dt if dt else 0.0
            target = [((ct or args.cool) - args.cool) / span,
                      ((gt or args.cool) - args.cool) / span, load]
        for z in range(3):
            cur[z] = target[z] if cur[z] is None else \
                cur[z] + 0.15 * (target[z] - cur[z])
            rgb = tuple(int(255 * c) for c in colour(cur[z]))
            if rgb != shown[z]:
                try:
                    kbdrgb.send(fd, [0x40, z + 1, *rgb])
                    shown[z] = rgb
                except OSError:
                    pass
        time.sleep(1 / args.fps)


def monitor_geometry(name=None):
    """(w, h, x, y) of an xrandr monitor: `name`, else the laptop panel."""
    out = subprocess.run(["xrandr", "--listmonitors"], capture_output=True,
                         text=True).stdout.splitlines()[1:]
    mons = []
    for line in out:
        f = line.split()
        if len(f) < 4:
            continue
        g = f[2]                        # 1920/345x1080/194+0+0
        wh, x, y = g.split("+")[0], g.split("+")[1], g.split("+")[2]
        w, h = (int(v.split("/")[0]) for v in wh.split("x"))
        mons.append((f[3], (w, h, int(x), int(y))))
    if not mons:
        sys.exit("no monitors from xrandr (X11 only)")
    for n, g in mons:
        if (name and n == name) or (not name and ("eDP" in n or "LVDS" in n)):
            return g
    if name:
        sys.exit("monitor %s not found: %s" % (name, ", ".join(n for n, _ in mons)))
    return mons[0][1]


def screen(args, dev, fd):
    w, h, x, y = monitor_geometry(args.monitor)
    fps = min(args.fps, 15)
    disp = os.environ.get("DISPLAY", ":0")
    cap = subprocess.Popen(
        ["ffmpeg", "-loglevel", "error", "-f", "x11grab", "-draw_mouse", "0",
         "-framerate", str(fps), "-video_size", "%dx%d" % (w, h),
         "-i", "%s+%d,%d" % (disp, x, y),
         # point-sample a 96x54 grid, then average: ~5 % CPU instead of
         # ~70 % for area-scaling the whole frame
         "-vf", "scale=96:54:flags=neighbor,scale=3:1:flags=area",
         "-pix_fmt", "rgb24", "-f", "rawvideo", "-"],
        stdout=subprocess.PIPE, stdin=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL)
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: restore_and_exit(
            dev, fd, lambda: (cap.terminate(), cap.wait(2))))

    cur = [None] * 3
    shown = [None] * 3
    while True:
        frame = cap.stdout.read(9)
        if len(frame) < 9:
            sys.exit("ffmpeg stopped (X11 session? DISPLAY=%s)" % disp)
        for z in range(3):
            r, g, b = (v / 255 for v in frame[3 * z:3 * z + 3])
            hh, ss, vv = colorsys.rgb_to_hsv(r, g, b)
            ss = min(1.0, ss * args.saturation)
            vv = vv ** 0.8                  # lift dark scenes a little
            tgt = colorsys.hsv_to_rgb(hh, ss, vv)
            cur[z] = tgt if cur[z] is None else tuple(
                c + 0.5 * (t - c) for c, t in zip(cur[z], tgt))
            rgb = tuple(int(255 * c) for c in cur[z])
            if rgb != shown[z]:
                try:
                    kbdrgb.send(fd, [0x40, z + 1, *rgb])
                    shown[z] = rgb
                except OSError:
                    pass


def music(args, dev, fd):
    chunk = int(RATE / args.fps)
    rec = subprocess.Popen(
        ["parec", "-d", args.source, "--format=s16le", "--rate=%d" % RATE,
         "--channels=1", "--latency-msec=20"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: restore_and_exit(dev, fd, rec.terminate))

    bands, env = Bands(), [Envelope(0.80), Envelope(0.75), Envelope(0.70)]
    bass_avg, flash, idle = 0.0, 0.0, 0.0
    t0 = time.monotonic()
    while True:
        data = rec.stdout.read(chunk * 2)
        if not data:
            sys.exit("parec stopped (is PulseAudio/PipeWire running?)")
        samples = array.array("h", data)
        raw = bands.process(samples)
        lv = [e.update(x) for e, x in zip(env, raw)]

        # beat: bass well above its recent average
        bass_avg = 0.9 * bass_avg + 0.1 * raw[0]
        if raw[0] > 1.8 * bass_avg and raw[0] > env[0].peak * 0.6:
            flash = 1.0
        flash *= 0.7

        loud = max(raw) > 300
        idle = max(0.0, idle - 0.05) if loud else min(1.0, idle + 0.01)

        t = time.monotonic() - t0
        base = (t * args.hue_speed) % 1.0
        for i, z in enumerate((1, 2, 3)):
            hue = (base + i / 3) % 1.0
            # music: brightness from the band, min 6 % so zones never vanish
            v = 0.06 + 0.94 * lv[i]
            # silence: slow dim rainbow drift
            v = (1 - idle) * v + idle * (0.25 + 0.1 * math.sin(t + i * 2.1))
            r, g, b = colorsys.hsv_to_rgb(hue, 1.0 - 0.8 * flash, v)
            m = max(v, flash)
            if r + g + b:
                k = m / max(r, g, b)
                r, g, b = r * k, g * k, b * k
            try:
                kbdrgb.send(fd, [0x40, z, int(r * 255), int(g * 255),
                                 int(b * 255)])
            except OSError:
                pass


if __name__ == "__main__":
    main()
