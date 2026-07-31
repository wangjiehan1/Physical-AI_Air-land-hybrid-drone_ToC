"""固定频率读取最新视觉目标，并向 PX4 发送设定值。"""

from __future__ import annotations

import threading
import time

import config
from px4_mavlink import Px4Mavlink
from target_control import BodyVelocitySetpoint, target_to_setpoint
from target_store import TargetStore


class ControlWorker:
    def __init__(
        self,
        px4: Px4Mavlink,
        target_store: TargetStore,
    ) -> None:
        self.px4 = px4
        self.target_store = target_store
        self.running = False
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self.running:
            return
        self.running = True
        self._thread = threading.Thread(
            target=self._loop,
            name="visual-control",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self.running = False
        if self._thread is not None:
            self._thread.join(timeout=2.0)

    def _loop(self) -> None:
        period = 1.0 / config.CONTROL_RATE_HZ
        next_run = time.monotonic()

        while self.running:
            now = time.monotonic()

            if now < next_run:
                time.sleep(min(next_run - now, 0.01))
                continue

            next_run += period

            if not config.CONTROL_ENABLED:
                continue

            px4_state = self.px4.state_snapshot()
            if not px4_state.connected:
                continue

            target = self.target_store.snapshot()
            target_is_fresh = (
                target.valid
                and now - target.timestamp_monotonic
                <= config.TARGET_TIMEOUT_S
            )

            if target_is_fresh:
                setpoint = target_to_setpoint(target)
            elif config.SEND_ZERO_WHEN_TARGET_LOST:
                setpoint = BodyVelocitySetpoint()
            else:
                continue

            self.px4.send_body_velocity(setpoint)
