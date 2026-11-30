#!/bin/sh
# Install the PL1 clamp service. Run as root from the repository root:
#   sudo sh systemd/install-plclamp.sh --pl1 23 --pl2 28 --tau 4
# (without arguments: clamp only, which fails here because the firmware leaves
# PL1 at 200 W). Disable thermald first; it restores the 200 W limit.
set -e
install -D -m 755 tools/plclamp.py /usr/local/sbin/gt60-plclamp
install -D -m 644 systemd/gt60-plclamp.service /etc/systemd/system/gt60-plclamp.service
if [ $# -gt 0 ]; then
    echo "PLCLAMP_ARGS=\"$*\"" > /etc/default/gt60-plclamp
else
    rm -f /etc/default/gt60-plclamp
fi
modprobe msr
# dry run first: refuses (and stops the install) if the values look wrong
python3 -I /usr/local/sbin/gt60-plclamp apply "$@"
systemctl daemon-reload
systemctl enable --now gt60-plclamp.service
systemctl --no-pager status gt60-plclamp.service || true
