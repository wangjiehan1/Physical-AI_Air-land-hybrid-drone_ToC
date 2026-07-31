#!/bin/sh
set -eu

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
cd "$SCRIPT_DIR"

echo "[1/4] 检查 Python"
python3 --version

echo "[2/4] 检查 pip"
if ! python3 -m pip --version >/dev/null 2>&1; then
    echo "当前系统没有可用的 pip。请先在 MaixCAM2 系统中安装/启用 pip。"
    exit 1
fi

echo "[3/4] 安装 pymavlink 和 pyserial"
# 不创建 venv：MaixPy 的 maix 模块通常位于系统 Python 环境中。
python3 -m pip install --upgrade -r requirements.txt

echo "[4/4] 设置脚本权限并检查语法"
chmod +x run.sh install.sh install_and_run.sh stop.sh install_service.sh
python3 -m py_compile \
    main.py \
    config.py \
    px4_mavlink.py \
    target_store.py \
    target_control.py \
    control_worker.py \
    yolo_bridge.py

echo "安装完成。"
