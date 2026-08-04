#!/bin/sh
set -eu

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
cd "$SCRIPT_DIR"

if [ ! -f app.pid ]; then
    echo "Application is not running."
    exit 0
fi

PID="$(cat app.pid 2>/dev/null || true)"
if [ -n "$PID" ] && kill -0 "$PID" 2>/dev/null; then
    kill "$PID"
    echo "Stop signal sent to PID=$PID"
fi
rm -f app.pid
