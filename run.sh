#!/bin/sh
set -eu

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
cd "$SCRIPT_DIR"
mkdir -p logs

if [ -f app.pid ]; then
    PID="$(cat app.pid 2>/dev/null || true)"
    if [ -n "$PID" ] && kill -0 "$PID" 2>/dev/null; then
        echo "Application already running, PID=$PID"
        exit 0
    fi
    rm -f app.pid
fi

LOG="logs/v32_$(date +%Y%m%d_%H%M%S).log"
python3 -u main.py >>"$LOG" 2>&1 &
PID=$!
echo "$PID" > app.pid

echo "Started PID=$PID"
echo "Log: $SCRIPT_DIR/$LOG"
