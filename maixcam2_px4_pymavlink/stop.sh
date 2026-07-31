#!/bin/sh
set -eu

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
cd "$SCRIPT_DIR"

if [ ! -f app.pid ]; then
    echo "没有找到 app.pid，程序可能未运行。"
    exit 0
fi

PID="$(cat app.pid 2>/dev/null || true)"

if [ -z "$PID" ]; then
    rm -f app.pid
    exit 0
fi

if kill -0 "$PID" 2>/dev/null; then
    kill "$PID"
    echo "已发送停止信号，PID=$PID"
else
    echo "PID=$PID 已不存在。"
fi

rm -f app.pid
