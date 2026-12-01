# Outdoor vehicle 02 (nano) remote power-off

Vehicle files:
- /home/nano/Dong/DevicesWebControl/power_control_agent.py
- systemd: DevicesWebControl-power_control_agent.service
- /usr/local/sbin/dwc-power-off
- /etc/sudoers.d/dwc-power-off (nano NOPASSWD for that script only)

Platform UI: Dashboard device card -> 电源 -> type confirm name 室外巡检车02.
Requires control_connected=true. Remote power-ON is impossible (现场开机 only).

Dry-run verified 2026-11-03: POST /api/robot-control/power_off returned ok with powerOffIn=5 while script was dry-run logger; real script installed afterward without invoking poweroff.
