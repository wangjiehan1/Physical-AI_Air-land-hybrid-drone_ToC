#!/usr/bin/env python3
"""MaixCAM2 + PX4 pymavlink 主程序。"""

from __future__ import annotations

import atexit
from datetime import datetime
import os
from pathlib import Path
import signal
import sys
import time

import config
from control_worker import ControlWorker
from px4_mavlink import Px4Mavlink
from target_store import TargetStore
from yolo_bridge import YoloBridge


running = True
PROJECT_DIR = Path(__file__).resolve().parent
PID_FILE = PROJECT_DIR / "app.pid"


class TeeOutput:
    """同时输出到终端和日志文件。"""

    def __init__(self, terminal, log_file) -> None:
        self.terminal = terminal
        self.log_file = log_file

    def write(self, data: str) -> int:
        self.terminal.write(data)
        self.log_file.write(data)
        self.flush()
        return len(data)

    def flush(self) -> None:
        self.terminal.flush()
        self.log_file.flush()

    def isatty(self) -> bool:
        return self.terminal.isatty()


def setup_logging():
    log_dir = PROJECT_DIR / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_path = log_dir / f"mavlink_{timestamp}.log"
    log_file = log_path.open("a", encoding="utf-8", buffering=1)

    sys.stdout = TeeOutput(sys.__stdout__, log_file)
    sys.stderr = TeeOutput(sys.__stderr__, log_file)
    return log_file, log_path


def write_pid_file() -> None:
    PID_FILE.write_text(str(os.getpid()), encoding="ascii")


def remove_pid_file() -> None:
    try:
        if PID_FILE.exists():
            stored_pid = PID_FILE.read_text(encoding="ascii").strip()
            if stored_pid == str(os.getpid()):
                PID_FILE.unlink()
    except OSError:
        pass


def handle_exit_signal(signum, frame) -> None:
    del signum, frame
    global running
    running = False


def main() -> int:
    signal.signal(signal.SIGINT, handle_exit_signal)
    signal.signal(signal.SIGTERM, handle_exit_signal)

    log_file, log_path = setup_logging()
    write_pid_file()
    atexit.register(remove_pid_file)

    print(f"[APP] 日志文件：{log_path}")

    target_store = TargetStore()
    yolo_bridge = YoloBridge(target_store)
    px4 = Px4Mavlink()
    controller = ControlWorker(px4, target_store)

    # yolo_bridge 是给你的 YOLO 线程调用的接口。
    # 示例：
    # yolo_bridge.publish_detection(
    #     x1=100, y1=120, x2=180, y2=220,
    #     confidence=0.91, class_id=0,
    # )
    # 没有目标时：
    # yolo_bridge.publish_no_target()
    _ = yolo_bridge

    exit_code = 0

    try:
        px4.connect()
        px4.start()
        controller.start()

        print("[APP] MaixCAM2 PX4 MAVLink 程序已启动")
        print(
            "[APP] 视觉控制："
            + ("已启用" if config.CONTROL_ENABLED else "已关闭（安全默认）")
        )

        next_print = 0.0

        while running:
            now = time.monotonic()

            if now >= next_print:
                state = px4.state_snapshot()
                print(
                    "[STATUS] "
                    f"connected={state.connected}, "
                    f"armed={state.armed}, "
                    f"mode={state.flight_mode}, "
                    f"battery={state.voltage_v:.2f}V/"
                    f"{state.battery_percent}%, "
                    f"local=({state.local_x:.2f}, "
                    f"{state.local_y:.2f}, "
                    f"{state.local_z:.2f})"
                )
                next_print = now + config.STATUS_PRINT_INTERVAL_S

            time.sleep(0.05)

    except KeyboardInterrupt:
        pass
    except Exception as exc:
        print(f"[APP] 启动或运行失败：{exc}", file=sys.stderr)
        exit_code = 1
    finally:
        controller.stop()
        px4.stop()
        remove_pid_file()
        print("[APP] 程序已停止")
        log_file.flush()
        sys.stdout = sys.__stdout__
        sys.stderr = sys.__stderr__
        log_file.close()

    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
