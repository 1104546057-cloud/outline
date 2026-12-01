#!/bin/sh
# Installed as /usr/local/sbin/dwc-power-off (root:root 0755).
# Called by robot_control_server.py via: sudo -n /usr/local/sbin/dwc-power-off
# Schedules a power-off in 5 seconds so the platform can receive the acknowledgement first.
set -eu
PATH=/usr/sbin:/usr/bin:/sbin:/bin
logger -t dwc-power-off "remote power-off requested via DevicesWebControl platform (by ${SUDO_USER:-unknown})"
sync
exec systemd-run --quiet --on-active=5 --unit="dwc-power-off-$(date +%s)" systemctl poweroff
