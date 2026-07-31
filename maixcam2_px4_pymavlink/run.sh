#!/bin/sh
set -eu

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
cd "$SCRIPT_DIR"

if [ -f app.pid ]; then
    OLD_PID="$(cat app.pid 2>/dev/null || true)"
    if [ -n "$OLD_PID" ] && kill -0 "$OLD_PID" 2>/dev/null; then
        echo "程序已经运行，PID=$OLD_PID"
        exit 0
    fi
    rm -f app.pid
fi

exec python3 -u main.py
