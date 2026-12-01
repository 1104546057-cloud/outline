#!/bin/sh
# Installed as /usr/local/sbin/dwc-power-off (root:root 0755).
# Called by power_control_agent.py via: sudo -n /usr/local/sbin/dwc-power-off
set -eu
PATH=/usr/sbin:/usr/bin:/sbin:/bin
logger -t dwc-power-off "remote power-off requested via DevicesWebControl platform (by ${SUDO_USER:-unknown})"
sync
exec systemd-run --quiet --on-active=5 --unit="dwc-power-off-$(date +%s)" systemctl poweroff
