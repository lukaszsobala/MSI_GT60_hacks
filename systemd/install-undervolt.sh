#!/bin/sh
# Install the undervolt service. Run as root from the repository root:
#   sudo sh systemd/install-undervolt.sh --core -80 --cache -80 --gpu -30
# If the system is unstable at boot, add systemd.mask=gt60-undervolt.service to
# the kernel command line in GRUB (press e), then change the values here.
set -e
if [ $# -eq 0 ]; then
    echo "usage: $0 --core MV --cache MV --gpu MV" >&2
    exit 2
fi
install -D -m 755 tools/undervolt.py /usr/local/sbin/gt60-undervolt
install -D -m 644 systemd/gt60-undervolt.service /etc/systemd/system/gt60-undervolt.service
echo "UNDERVOLT_ARGS=\"$*\"" > /etc/default/gt60-undervolt
modprobe msr
# dry run first: refuses (and stops the install) if the values are out of range
python3 -I /usr/local/sbin/gt60-undervolt apply "$@"
systemctl daemon-reload
systemctl enable --now gt60-undervolt.service
systemctl --no-pager status gt60-undervolt.service || true
