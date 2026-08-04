#!/bin/sh
set -eu

SERVICE="maixcam2-px4-person-follow-v32.service"
PROJECT="/root/maixcam2_px4_person_follow_frontend_v32"

if [ "$(id -u)" -ne 0 ]; then
    echo "Run as root."
    exit 1
fi

# Disable older project services so they cannot compete for /dev/ttyS4.
for old in     maixcam2-px4-person-follow-v31.service     maixcam2-person-follow.service; do
    systemctl disable --now "$old" 2>/dev/null || true
done

cd "$PROJECT"
chmod +x *.sh main.py control_cli.py
cp "$SERVICE" "/etc/systemd/system/$SERVICE"

systemctl daemon-reload
systemctl enable --now "$SERVICE"

echo "Installed: $SERVICE"
echo "Status: systemctl status $SERVICE"
echo "Logs: journalctl -u $SERVICE -f"
