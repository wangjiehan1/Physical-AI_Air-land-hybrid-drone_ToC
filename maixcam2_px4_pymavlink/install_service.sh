#!/bin/sh
set -eu

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
SERVICE_NAME="maixcam2-px4-mavlink.service"
TARGET_DIR="/root/maixcam2_px4_pymavlink"

if [ "$(id -u)" -ne 0 ]; then
    echo "请使用 root 运行：sudo ./install_service.sh"
    exit 1
fi

if ! command -v systemctl >/dev/null 2>&1; then
    echo "当前 MaixCAM2 系统没有 systemctl，请使用 ./run.sh 手动启动，"
    echo "或使用设备 Settings -> Auto-Start 安装为 MaixPy 应用。"
    exit 1
fi

if [ "$SCRIPT_DIR" != "$TARGET_DIR" ]; then
    mkdir -p "$TARGET_DIR"
    cp -a "$SCRIPT_DIR"/. "$TARGET_DIR"/
fi

cp "$TARGET_DIR/$SERVICE_NAME" "/etc/systemd/system/$SERVICE_NAME"
systemctl daemon-reload
systemctl enable "$SERVICE_NAME"
systemctl restart "$SERVICE_NAME"

echo "服务已安装并启动。"
echo "查看状态：systemctl status $SERVICE_NAME"
echo "查看日志：journalctl -u $SERVICE_NAME -f"
