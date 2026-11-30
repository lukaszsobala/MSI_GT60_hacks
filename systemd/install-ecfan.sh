#!/bin/sh
# Install the EC fan profile service. Run as root from the repository root:
#   sudo sh systemd/install-ecfan.sh [PROFILE.rw]      (default: fan-profiles/balanced.rw)
set -e
profile=${1:-fan-profiles/balanced.rw}
[ -f "$profile" ] || { echo "no such profile: $profile" >&2; exit 1; }
install -D -m 755 tools/ecfan.py /usr/local/sbin/gt60-ecfan
install -D -m 644 "$profile" /usr/local/share/gt60-ecfan/profile.rw
install -D -m 644 systemd/gt60-ecfan.service /etc/systemd/system/gt60-ecfan.service
systemctl daemon-reload
systemctl enable --now gt60-ecfan.service
systemctl --no-pager status gt60-ecfan.service || true
