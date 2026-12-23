#!/bin/sh
# Install keyboard colour support. Run as root from the repository root:
#   sudo sh systemd/install-kbdrgb.sh
# - udev rule: the logged-in user may set colours (kbdrgb ZONE=COLOUR ...)
# - /var/lib/gt60-kbdrgb: saved colours, writable by group plugdev
# - gt60-kbdrgb.service: restores them at boot/resume and redraws custom
#   RGB colours after the Light button, Fn+Num+/- and the lid
# Then, as your user:  kbdrgb --save left=ff0000 middle=ff8000 right=ffff00
# Remove: systemctl disable --now gt60-kbdrgb.service;
#         rm /etc/systemd/system/gt60-kbdrgb.service /usr/local/bin/kbdrgb \
#            /etc/udev/rules.d/70-gt60-kbdrgb.rules; rm -r /var/lib/gt60-kbdrgb
set -e
install -D -m 644 systemd/70-gt60-kbdrgb.rules /etc/udev/rules.d/70-gt60-kbdrgb.rules
udevadm control --reload
udevadm trigger --subsystem-match=hidraw --action=change
install -d -m 2775 -g plugdev /var/lib/gt60-kbdrgb
install -D -m 755 tools/kbdrgb.py /usr/local/bin/kbdrgb
install -D -m 644 systemd/gt60-kbdrgb.service /etc/systemd/system/gt60-kbdrgb.service
systemctl daemon-reload
systemctl enable --now gt60-kbdrgb.service
systemctl --no-pager status gt60-kbdrgb.service || true
