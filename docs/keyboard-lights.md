# Keyboard lights (SteelSeries 3-zone RGB)

Linux control of the GT60's keyboard backlight: colours per zone, the
firmware's animations, and effects the firmware can't do (music, key presses,
temperatures, screen colours). No MSI software needed.

| File | Purpose |
|---|---|
| `tools/kbdrgb.py` | Set colours and modes; `--daemon` keeps custom colours after the Light button, lid and resume |
| `tools/kbdfx.py` | Host-driven effects: `music`, `react`, `heat`, `screen` |
| `systemd/install-kbdrgb.sh` | Installs `kbdrgb`, the udev rule (logged-in user may set colours) and `gt60-kbdrgb.service` |

## Install

```
sudo sh systemd/install-kbdrgb.sh
kbdrgb --save left=ff0000 middle=ff8000 right=ffff00
```

`--save` stores the setting in `/var/lib/gt60-kbdrgb/colours` (group
`plugdev`), and the service restores it at boot and after resume. Without
`--save` a setting lasts until the next Light/lid event or reboot. Without the
install, run the tools with `sudo`.

## Colours and modes

```
kbdrgb all=teal                                  # custom RGB, any name or RRGGBB
kbdrgb left=400000 middle=004000 right=000040    # dim: RGB values set brightness
kbdrgb all=sky:high                              # firmware preset
kbdrgb --mode breathe all=purple                 # purple <-> dark
kbdrgb --mode wave left=red middle=green right=blue
kbdrgb --mode dual --period 4 all=red/blue       # red <-> blue
kbdrgb --mode gaming left=red                    # left zone only
kbdrgb all=off
```

- **Custom RGB** (hex or one of ~50 names, `kbdrgb --help`) is exact, but the
  firmware redraws its presets on every Fn+Num+/−, Light button or lid event.
  The daemon redraws the custom colours after the Light button, lid and
  resume. After Fn+Num+/− it leaves the firmware's levels alone, showing the
  nearest preset (stored with every RGB write) until the next Light press or
  `--save`.
- **Firmware presets** are red, orange, yellow, green, sky (cyan), blue, purple
  (magenta) and white, at level high, medium or low. Fn+Num+/− steps them
  through 4 saturation levels (towards white).
- **Animations** (breathe, wave, dual) take presets only; other names map to
  the nearest preset. `--period N` sets the speed (6 ≈ 8–9 s per breathe
  cycle). Fn+Num+/− has no effect on them. The Light button can't select
  them, so the daemon re-commits a saved animation when the Light button
  returns to normal.
- **Light button** (touch strip) cycles normal → gaming → off. With custom
  colours the daemon shows them full, dimmed (gaming, `dim=N` %, default 25)
  and off.

## Effects (`kbdfx.py`)

```
python3 tools/kbdfx.py              # music: left bass, middle mids, right treble
sudo python3 tools/kbdfx.py react   # the zone under each pressed key flashes and fades
python3 tools/kbdfx.py heat         # left CPU temp, middle GPU temp, right CPU load
python3 tools/kbdfx.py screen       # each zone mirrors its third of the screen
```

They write custom RGB colours several times a second. Ctrl-C restores the
saved colours.

- `music` records the default output (`parec`) and splits it into three bands
  with simple filters. Options: `--hue-speed`, `--source`.
- `react` needs root to read the keyboard's input device. It maps key codes to
  zones and stores nothing. Options: `--colour`, `--fade` (s), `--base` (%).
- `heat` reads coretemp, the GPU's hwmon or `nvidia-smi`, and `/proc/stat`.
  Each zone goes blue → red between `--cool` and `--hot` °C.
- `screen` uses `ffmpeg -f x11grab` (X11 only) and lets ffmpeg average a
  96×54 point sample of the panel, which costs about 5 % of one core. Option:
  `--saturation`.

Zones for `react`: left = Esc, F1–F4, `` ` ``, 1–4, Tab, Q–R, Caps, A–F,
left Shift, Z–C, left Ctrl, left Alt. Middle = F5–F12, 5–0, −, T–],
G–', Enter, V–/, the ISO `<>` key (right of Space on
this keyboard), right Alt, Win, right Ctrl. Right = the rest
(=, Backspace, `\`, right Shift, Insert/Delete/Home/End/PgUp/PgDn, arrows, numpad).
Space lights both the left and middle zones.

## How it works

The lights are run by a small controller on USB (`1770:ff00`, "MSI EPF USB")
that is also on the EC's SMBus (7-bit address 0x36).

### USB: 8-byte HID feature reports, report ID 1

| Bytes | Effect |
|---|---|
| `01 02 40 zone R G B EC` | Custom RGB, shown at once. A later commit replaces it |
| `01 02 42 zone col lvl 00 EC` | Store a preset: colour 1–8 (0 = black), level 0–2 (3 = off) |
| `01 02 43 i col lvl 00 EC` | Animation colour, i = 3·(zone−1)+1 primary, +2 secondary |
| `01 02 43 i P P P EC` | Animation period, i = 3·(zone−1)+3 |
| `01 02 41 mode 00 00 00 EC` | Commit: 0 off, 1 normal, 2 gaming, 3 breathe, 5 wave, 6 dual |

Zones are 1 left, 2 middle, 3 right; IDs 4–7 (logo, front, touchpad on other
MSI models) light nothing here. Breathe, wave and dual stay dark without their
`0x43` parameters. Mode 4 ("audio" in other tools) stays dark. The RGB
animation command `0x44` used by newer MSI keyboards is ignored. Reading
feature report 1 returns the last command sent; report 2 can't be read.

Linux binds the old `hid-gt683r` driver to the same USB ID. Its
`front/back/side` LEDs in `/sys/class/leds` don't match this keyboard; the
tools use `/dev/hidrawN`, which works alongside it.

### EC side

| Event | EC writes to controller register | Effect |
|---|---|---|
| Light button | 0x41 ← 2, 0, 1 (cycling) | gaming, off, normal; also sends the key code `e028` |
| Fn+Num+ / Fn+Num− | 0x41 ← 0x20 / 0x21 | Preset saturation step; mode unchanged; no event to the host |
| Lid open / close | 0x51 ← 2 / 1 | Meant to switch the backlight on / off; custom RGB colours stayed lit with the lid closed in a test |

Register 0x41 reads back the current mode and is the same register the USB
commit writes. The daemon talks to the controller through the EC's ACPI
SMBus mailbox (EC RAM 0x00–0x25, `ec_sys` with `write_support`):

- An SMBus *receive byte* returns the register the EC touched last. After the
  daemon parks the pointer on 0x51 (which reads 0xFF), any other value means
  an EC event.
- The daemon then reads the mode from 0x41. A changed mode means the Light
  button; an unchanged one means Fn.
- The lid state comes from EC RAM 0x30 bit 1 (set = open), resume from a
  jump in `CLOCK_BOOTTIME`.

The EC itself *reads* controller registers 0x00, 0x03 and 0x04 as commands
(on/off, sleep), so reading arbitrary registers is not safe: the tools only
read 0x41 and 0x51.
