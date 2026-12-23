#!/usr/bin/env python3
"""Set the colours of the MSI GT60 SteelSeries 3-zone keyboard.

The keyboard lights are run by a small controller that sits on USB
(1770:ff00, "MSI EPF USB") and on the EC's SMBus (address 0x36).

USB side: 8-byte HID feature reports, report ID 1:

    01 02 40 zone R G B EC      custom RGB colour, shown immediately
    01 02 42 zone col lvl 00 EC preset colour (1-8) at level 0-3 (3 = off)
    01 02 43 i col lvl 00 EC    animation colour, i = 3*(zone-1) + 1 or 2
                                (primary, secondary; col 0 = black)
    01 02 43 i P P P EC         animation period, i = 3*(zone-1) + 3
                                (P = 6 gives an 8-9 s breathe cycle)
    01 02 41 mode 00 00 00 EC   commit: select mode, show the presets

Zones: 1 left, 2 middle, 3 right (IDs 4-7 light nothing on the GT60).
Modes: 0 off, 1 normal, 2 gaming (left zone only), 3 breathe (primary <->
black), 5 wave (zone after zone), 6 dual (primary <-> secondary). Mode 4
("audio" in other tools) stays dark. The animations need their 0x43
parameters first, or the keyboard stays dark. They take preset colours only:
the RGB variant 0x44 that newer MSI keyboards use is ignored here.

EC side: the touch-strip Light button writes the mode (1 -> 2 -> 0 -> 1)
to controller register 0x41, and Fn+Num+/Fn+Num- write step commands
(0x20/0x21) to it that change the presets' saturation. The lid writes
register 0x51. Each of these makes the controller redraw the *preset*
colours, so custom RGB colours are lost. Linux gets no event for the Fn
keys.

So custom RGB colours need the daemon (--daemon, run as root by
gt60-kbdrgb.service). It polls the controller through the EC's SMBus
mailbox: an SMBus "receive byte" returns the register the EC last
touched, and 0xFF (register 0x51) after the daemon parks it there. When
that changes, the daemon reads the mode from register 0x41 and redraws
the saved colours: full in mode 1, dimmed in mode 2 (gaming), nothing in
mode 0. So the Light button steps full -> dim -> off. Fn presses don't
change the mode; after one the daemon leaves the firmware's levels alone
(the nearest preset of each zone's colour, stored with every RGB write)
until the next Light press, lid open, resume or --save. Preset colours need no
daemon except to restore them after boot and resume. Animations ignore
Fn+/-; the Light button can't select them, so when it returns to normal
the daemon re-commits a saved animation (animation -> gaming -> off ->
animation).

Linux binds the old hid-gt683r driver to the same USB ID. Its three
"front/back/side" LEDs in /sys/class/leds don't match this keyboard;
don't write to them. This tool uses /dev/hidrawN, which works alongside
that driver.

Setting colours needs write access to the hidraw node (the udev rule
installed by systemd/install-kbdrgb.sh gives it to the logged-in user).
--save also stores them for the daemon (writable by group plugdev).

Examples:
    kbdrgb.py --save left=ff0000 middle=ff8000 right=ffff00
    kbdrgb.py --save all=sky dim=15     # dim: brightness in gaming mode, %
    kbdrgb.py all=white:low             # preset colour at a fixed level
    kbdrgb.py --save --mode breathe all=purple
    kbdrgb.py --save --mode wave left=red middle=green right=blue
    kbdrgb.py --save --mode dual --period 4 all=red/blue
    kbdrgb.py --save all=off
"""

import argparse
import fcntl
import glob
import os
import sys
import time

VID, PID = 0x1770, 0xFF00
CONF = "/var/lib/gt60-kbdrgb/colours"

ZONES = {"left": 1, "middle": 2, "right": 3}
MODES = {"off": 0, "normal": 1, "gaming": 2, "breathe": 3, "wave": 5,
         "dual": 6}
ANIMATED = ("breathe", "wave", "dual")
PERIOD_DEFAULT = 2
LEVELS = {"high": 0, "medium": 1, "low": 2, "off": 3}
DIM_DEFAULT = 25

# Preset colour indices for command 0x42, and the RGB used for custom mode
PRESETS = {
    "red":    (1, (255, 0, 0)),
    "orange": (2, (255, 100, 0)),
    "yellow": (3, (255, 255, 0)),
    "green":  (4, (0, 255, 0)),
    "sky":    (5, (0, 255, 255)),
    "blue":   (6, (0, 0, 255)),
    "purple": (7, (255, 0, 255)),
    "white":  (8, (255, 255, 255)),
}
# Other names for the firmware presets
ALIASES = {"cyan": "sky", "aqua": "sky", "magenta": "purple",
           "fuchsia": "purple"}

# Extra names (CSS colours), sent as RGB. Animations only take presets, so
# there these map to the nearest preset.
NAMED = {
    "black": (0, 0, 0), "gray": (128, 128, 128), "grey": (128, 128, 128),
    "silver": (192, 192, 192), "maroon": (128, 0, 0),
    "darkred": (139, 0, 0), "crimson": (220, 20, 60),
    "firebrick": (178, 34, 34), "tomato": (255, 99, 71),
    "coral": (255, 127, 80), "salmon": (250, 128, 114),
    "orangered": (255, 69, 0), "darkorange": (255, 140, 0),
    "amber": (255, 191, 0), "gold": (255, 215, 0), "khaki": (240, 230, 140),
    "olive": (128, 128, 0), "lime": (0, 255, 0),
    "chartreuse": (127, 255, 0), "lawngreen": (124, 252, 0),
    "springgreen": (0, 255, 127), "mint": (62, 180, 137),
    "seagreen": (46, 139, 87), "forestgreen": (34, 139, 34),
    "darkgreen": (0, 100, 0), "teal": (0, 128, 128),
    "turquoise": (64, 224, 208), "aquamarine": (127, 255, 212),
    "skyblue": (135, 206, 235), "deepskyblue": (0, 191, 255),
    "dodgerblue": (30, 144, 255), "steelblue": (70, 130, 180),
    "royalblue": (65, 105, 225), "navy": (0, 0, 128),
    "darkblue": (0, 0, 139), "indigo": (75, 0, 130),
    "slateblue": (106, 90, 205), "blueviolet": (138, 43, 226),
    "violet": (238, 130, 238), "orchid": (218, 112, 214),
    "plum": (221, 160, 221), "lavender": (230, 230, 250),
    "pink": (255, 192, 203), "hotpink": (255, 105, 180),
    "deeppink": (255, 20, 147), "rose": (255, 0, 127),
    "brown": (165, 42, 42), "chocolate": (210, 105, 30),
    "warmwhite": (255, 180, 100), "coolwhite": (200, 220, 255),
}


def preset_name(name):
    """Firmware preset name for `name` (aliases resolved), or None."""
    name = ALIASES.get(name, name)
    return name if name in PRESETS else None


def rgb_of(name):
    p = preset_name(name)
    return PRESETS[p][1] if p else NAMED.get(name)


def nearest_preset(rgb):
    return min(PRESETS, key=lambda n: sum(
        (a - b) ** 2 for a, b in zip(PRESETS[n][1], rgb)))


def colour_names():
    return ", ".join(list(PRESETS) + list(ALIASES) + list(NAMED))


# ---------------------------------------------------------------- USB side

def HIDIOCSFEATURE(size):
    return (3 << 30) | (size << 16) | (ord("H") << 8) | 0x06


def HIDIOCGFEATURE(size):
    return (3 << 30) | (size << 16) | (ord("H") << 8) | 0x07


def find_hidraw():
    want = "HID_ID=0003:%08X:%08X" % (VID, PID)
    for path in sorted(glob.glob("/sys/class/hidraw/hidraw*")):
        try:
            with open(os.path.join(path, "device", "uevent")) as f:
                if want in f.read().upper():
                    return "/dev/" + os.path.basename(path)
        except OSError:
            pass
    return None


def send(fd, payload):
    buf = bytes([0x01, 0x02] + list(payload) + [0xEC])
    assert len(buf) == 8
    fcntl.ioctl(fd, HIDIOCSFEATURE(len(buf)), buf)


def parse_color(text):
    """Return ('rgb', (r, g, b)) or ('preset', index, level)."""
    text = text.lower()
    if text == "off":
        return ("preset", 0, LEVELS["off"])
    name, _, level = text.partition(":")
    if level:
        if not preset_name(name):
            raise ValueError("a level needs a firmware preset colour: %s"
                             % ", ".join(list(PRESETS) + list(ALIASES)))
        if level not in LEVELS:
            raise ValueError("level must be one of: %s" % ", ".join(LEVELS))
        return ("preset", PRESETS[preset_name(name)][0], LEVELS[level])
    if rgb_of(name):
        return ("rgb", rgb_of(name))
    h = name.lstrip("#")
    if len(h) == 6:
        try:
            return ("rgb", tuple(int(h[i:i + 2], 16) for i in (0, 2, 4)))
        except ValueError:
            pass
    raise ValueError("bad colour %r (use RRGGBB, a name, or preset:level; "
                     "names: %s)" % (text, colour_names()))


def parse_preset(text):
    """Preset colour for an animation: (index, level); off/black = (0, 0)."""
    if text.lower() in ("off", "black"):
        return (0, 0)
    name, _, level = text.lower().partition(":")
    if level and level not in LEVELS:
        raise ValueError("level must be one of: %s" % ", ".join(LEVELS))
    p = preset_name(name)
    if not p:
        c = parse_color(name)           # any name or RRGGBB
        p = nearest_preset(c[1])
        print("kbdrgb: this mode only takes the firmware presets; using "
              "%s for %s" % (p, name), file=sys.stderr)
    return (PRESETS[p][0], LEVELS[level or "high"])


def parse_settings(items, mode=None, period=None):
    """Parse ZONE=COLOUR, mode=M, dim=N and period=N tokens."""
    zones, dim = {}, DIM_DEFAULT
    items = list(items)
    for item in items:
        if item.startswith("mode="):
            mode = mode or item[5:]
    for item in items:
        key, sep, val = item.partition("=")
        if not sep:
            raise ValueError("expected ZONE=COLOUR, got %r" % item)
        if key == "mode":
            if val not in MODES:
                raise ValueError("mode must be one of: %s" % ", ".join(MODES))
            mode = mode or val
            continue
        if key == "dim":
            dim = int(val)
            if not 0 <= dim <= 100:
                raise ValueError("dim must be 0-100")
            continue
        if key == "period":
            period = int(val) if period is None else period
            continue
        if mode in ANIMATED:
            prim, _, sec = val.partition("/")
            c = ("anim", parse_preset(prim), parse_preset(sec or "off"))
        else:
            if "/" in val:
                raise ValueError("PRIMARY/SECONDARY needs --mode "
                                 + "/".join(ANIMATED))
            c = parse_color(val)
            if mode and c[0] == "rgb":  # a committed mode shows presets
                idx, lvl = parse_preset(val)
                c = ("preset", idx, lvl if idx else LEVELS["off"])
        for z in (ZONES if key == "all" else [key]):
            if z not in ZONES:
                raise ValueError("unknown zone %r" % key)
            zones[z] = c
    # off/black adapt to the other zones: preset "off" or RGB 000000
    OFF, BLACK = ("preset", 0, LEVELS["off"]), ("rgb", (0, 0, 0))
    if any(c[0] == "preset" and c != OFF for c in zones.values()) or mode:
        zones = {z: OFF if c == BLACK else c for z, c in zones.items()}
    elif any(c[0] == "rgb" for c in zones.values()):
        zones = {z: BLACK if c == OFF else c for z, c in zones.items()}
    rgb = [z for z, c in zones.items() if c[0] == "rgb"]
    if rgb and (mode or len(rgb) < len(zones)):
        raise ValueError("custom RGB colours can't be combined with presets, "
                         "levels or a mode (a commit replaces them)")
    period = PERIOD_DEFAULT if period is None else period
    if not 1 <= period <= 255:
        raise ValueError("period must be 1-255")
    return {"zones": zones, "mode": mode, "dim": dim, "rgb": bool(rgb),
            "period": period}


def format_settings(s):
    def preset_name(idx, lvl):
        if idx == 0:
            return "off"
        name = next(n for n, p in PRESETS.items() if p[0] == idx)
        lvl = next(n for n, v in LEVELS.items() if v == lvl)
        return name if lvl == "high" else name + ":" + lvl

    out = []
    for z, c in s["zones"].items():
        if c[0] == "anim":
            out.append("%s=%s/%s" % (z, preset_name(*c[1]),
                                     preset_name(*c[2])))
        elif c[0] == "rgb":
            out.append("%s=%02x%02x%02x" % ((z,) + c[1]))
        elif c[2] == LEVELS["off"]:
            out.append("%s=off" % z)
        else:
            name = next(n for n, p in PRESETS.items() if p[0] == c[1])
            lvl = next(n for n, v in LEVELS.items() if v == c[2])
            out.append("%s=%s:%s" % (z, name, lvl))
    if s["mode"]:
        out.append("mode=" + s["mode"])
    if s["dim"] != DIM_DEFAULT:
        out.append("dim=%d" % s["dim"])
    if s["mode"] in ANIMATED and s["period"] != PERIOD_DEFAULT:
        out.append("period=%d" % s["period"])
    return " ".join(out)


def apply(s, scale=1.0, presets=True, dev=None):
    """Send settings to the controller. RGB values are scaled by `scale`."""
    dev = dev or find_hidraw()
    if not dev:
        raise OSError("keyboard controller %04x:%04x not found" % (VID, PID))
    fd = os.open(dev, os.O_RDWR)
    try:
        if s["mode"] in ANIMATED:
            if not presets:
                return
            off = ("anim", (0, 0), (0, 0))
            for zone, z in ZONES.items():
                c = s["zones"].get(zone, off)
                i = 3 * (z - 1)
                # normal-mode presets too, for the Light button's "normal"
                send(fd, [0x42, z, c[1][0],
                          c[1][1] if c[1][0] else LEVELS["off"], 0])
                send(fd, [0x43, i + 1, c[1][0], c[1][1], 0])
                send(fd, [0x43, i + 2, c[2][0], c[2][1], 0])
                send(fd, [0x43, i + 3] + [s["period"]] * 3)
            send(fd, [0x41, MODES[s["mode"]], 0, 0, 0])
            return
        if not s["rgb"]:
            if presets and s["zones"]:
                for zone, c in s["zones"].items():
                    send(fd, [0x42, ZONES[zone], c[1], c[2], 0])
            if presets and (s["zones"] or s["mode"]):
                send(fd, [0x41, MODES[s["mode"] or "normal"], 0, 0, 0])
            return
        for zone, c in s["zones"].items():
            # Fn/Light/lid make the controller redraw its presets until the
            # daemon catches up: store the nearest preset so that flash
            # shows (almost) the same colour.
            if any(c[1]):
                send(fd, [0x42, ZONES[zone],
                          PRESETS[nearest_preset(c[1])][0], 0, 0])
            else:
                send(fd, [0x42, ZONES[zone], 0, LEVELS["off"], 0])
            send(fd, [0x40, ZONES[zone]] +
                 [min(255, round(v * scale)) for v in c[1]])
    finally:
        os.close(fd)


def load_conf():
    try:
        with open(CONF) as f:
            return parse_settings(f.read().split())
    except (OSError, ValueError) as e:
        if not isinstance(e, FileNotFoundError):
            print("kbdrgb: %s: %s" % (CONF, e), file=sys.stderr)
        return None


# ----------------------------------------------------------------- EC side

EC_IO = "/sys/kernel/debug/ec/ec0/io"
EC_WS = "/sys/module/ec_sys/parameters/write_support"
SMPR, SMST, SMAD, SMCM, SMD0 = 0x00, 0x01, 0x02, 0x03, 0x04
RECV_BYTE, READ_BYTE = 0x05, 0x07
LED_ADDR = 0x36            # 7-bit SMBus address of the keyboard controller
REG_MODE, REG_PARK = 0x41, 0x51    # 0x51 reads back 0xFF
EC_LID, LID_OPEN = 0x30, 0x02      # EC RAM 0x30 bit 1 set = lid open


class EC:
    def __init__(self):
        self.f = open(EC_IO, "r+b", buffering=0)

    def rd(self, off):
        self.f.seek(off)
        return self.f.read(1)[0]

    def wr(self, off, val):
        self.f.seek(off)
        self.f.write(bytes([val]))

    def smb(self, proto, cmd=0):
        """One SMBus read transaction to the controller; None on failure."""
        if self.rd(SMPR):
            return None
        self.wr(SMAD, LED_ADDR << 1)
        self.wr(SMCM, cmd)
        self.wr(SMPR, proto)
        t = time.monotonic() + 0.5
        while self.rd(SMPR):
            if time.monotonic() > t:
                return None
            time.sleep(0.003)
        if self.rd(SMST) & 0x1F:
            return None
        return self.rd(SMD0)

    def mode(self):
        m = self.smb(READ_BYTE, REG_MODE)
        self.park()
        return m

    def park(self):
        self.smb(READ_BYTE, REG_PARK)


def sleep_offset():
    return (time.clock_gettime(time.CLOCK_BOOTTIME)
            - time.clock_gettime(time.CLOCK_MONOTONIC))


def daemon(interval, verbose=False):
    if os.geteuid():
        sys.exit("--daemon needs root")
    with open(EC_WS) as f:
        if f.read().strip() not in ("Y", "1"):
            with open(EC_WS, "w") as w:
                w.write("Y")
    ec = EC()
    ec.park()
    conf_mtime, s = None, None
    slept = sleep_offset()
    lid = ec.rd(EC_LID) & LID_OPEN
    due, full = time.monotonic(), True     # redraw now, presets included
    last_mode = None
    while True:
        now = time.monotonic()
        try:
            m = os.stat(CONF).st_mtime_ns
        except OSError:
            m = None
        if m != conf_mtime:
            conf_mtime, s = m, load_conf()
            due, full = now, True
        if sleep_offset() - slept > 1:          # resumed from suspend
            slept = sleep_offset()
            due, full = now + 2, True
        l = ec.rd(EC_LID) & LID_OPEN
        if l != lid:
            lid = l
            if lid:
                due, full = now + 0.5, True
        r = ec.smb(RECV_BYTE)
        if r is not None and r != 0xFF:         # the EC talked to it
            due = now + 0.05 if due is None else min(due, now + 0.05)
        if due is not None and now >= due:
            due, f, full = None, full, False
            mode = ec.mode()
            if verbose:
                print("%.2f redraw%s mode=%s lid=%s recv=%s" % (
                    now, " (full)" if f else "", mode,
                    "open" if lid else "closed", r), flush=True)
            # The Light button can only select off/normal/gaming: bring a
            # saved animation back when it returns to normal.
            anim = bool(s) and s["mode"] in ANIMATED and mode == 1
            # Fn+/- don't change the mode, the Light button does. After an
            # Fn press leave the firmware's levels of the stored nearest
            # presets alone; redraw custom RGB after Light, lid, resume.
            light = mode is not None and mode != last_mode
            last_mode = mode
            if s and lid and ((s["rgb"] and light) or f or anim):
                try:
                    if s["rgb"]:
                        if mode is None:
                            mode = 1
                        if mode != MODES["off"]:
                            scale = s["dim"] / 100 if mode == 2 else 1.0
                            apply(s, scale)
                    elif mode in (None, MODES["normal"],
                                  MODES.get(s["mode"] or "normal")):
                        apply(s)        # not while off/gaming by Light
                except OSError as e:            # USB not back yet
                    print("kbdrgb: %s, retrying" % e, file=sys.stderr)
                    due, full = now + 1, f
                last_mode = ec.mode()           # parks too
        time.sleep(interval)


# ---------------------------------------------------------------------- CLI

def main():
    global CONF
    ap = argparse.ArgumentParser(
        description=__doc__.split("\n\n")[0],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Firmware presets (take :level, used by animations): %s "
        "(also %s). Other names, sent as RGB: %s. Levels: %s.\n\n%s"
        % (", ".join(PRESETS), ", ".join(ALIASES), ", ".join(NAMED),
           ", ".join(LEVELS),
           __doc__[__doc__.index("Examples:"):]))
    ap.add_argument("zones", nargs="*", metavar="ZONE=COLOUR",
                    help="zone is left, middle, right or all; dim=N sets "
                    "the gaming-mode brightness for the daemon")
    ap.add_argument("--mode", choices=MODES,
                    help="commit a lighting mode (preset colours only; "
                    "default normal when presets are given). breathe, wave "
                    "and dual take ZONE=PRIMARY[/SECONDARY]")
    ap.add_argument("--period", type=int,
                    help="animation period, 1-255 (default %d; 6 gives an "
                    "8-9 s breathe cycle)" % PERIOD_DEFAULT)
    ap.add_argument("--save", action="store_true",
                    help="also store the setting for gt60-kbdrgb.service")
    ap.add_argument("--show", action="store_true",
                    help="print the saved setting")
    ap.add_argument("--daemon", action="store_true",
                    help="run the redraw daemon (root)")
    ap.add_argument("--interval", type=float, default=0.25,
                    help="daemon poll interval in s (default 0.25)")
    ap.add_argument("-v", "--verbose", action="store_true",
                    help="daemon: log each redraw")
    ap.add_argument("--device", help="hidraw node (default: auto-detect)")
    ap.add_argument("--conf", default=CONF,
                    help="saved-setting file (default %(default)s)")
    ap.add_argument("--read", action="store_true",
                    help="print feature report 1 (echoes the last command)")
    args = ap.parse_args()
    CONF = args.conf

    if args.daemon:
        daemon(args.interval, args.verbose)
        return
    if args.show:
        s = load_conf()
        print(format_settings(s) if s else "(nothing saved)")
        return
    try:
        s = parse_settings(args.zones, args.mode, args.period)
    except ValueError as e:
        ap.error(str(e))

    dev = args.device or find_hidraw()
    if not dev:
        sys.exit("keyboard controller %04x:%04x not found" % (VID, PID))
    if args.read:
        fd = os.open(dev, os.O_RDWR)
        buf = bytearray(8)
        buf[0] = 1
        fcntl.ioctl(fd, HIDIOCGFEATURE(len(buf)), buf, True)
        os.close(fd)
        print(dev, buf.hex(" "))
    if s["zones"] or s["mode"]:
        try:
            apply(s, dev=dev)
        except PermissionError:
            sys.exit("no write access to %s (run as root or install "
                     "systemd/install-kbdrgb.sh)" % dev)
    if args.save:
        if not (s["zones"] or s["mode"]):
            ap.error("nothing to save")
        try:
            with open(CONF + ".tmp", "w") as f:
                f.write(format_settings(s) + "\n")
            os.replace(CONF + ".tmp", CONF)
        except OSError as e:
            sys.exit("can't save to %s: %s" % (CONF, e))


if __name__ == "__main__":
    main()
