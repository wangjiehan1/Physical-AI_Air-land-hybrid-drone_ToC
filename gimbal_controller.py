"""MAVLink Gimbal v2 controller driven by the web-selected Air mode."""

from __future__ import annotations

from dataclasses import dataclass, replace
import threading
import time

import config


@dataclass
class GimbalTarget:
    present: bool = False
    confidence: float = 0.0
    center_y_norm: float = 0.0
    updated_monotonic: float = 0.0


@dataclass
class GimbalStatus:
    active: bool = False
    reason: str = "startup"
    mode: str = "safe"
    pitch_rad: float = 0.0
    control_acquired: bool = False


class GimbalController:
    def __init__(self, link, shared_state):
        self.link = link
        self.shared_state = shared_state

        self.running = False
        self._thread = None

        self._target_lock = threading.Lock()
        self._target = GimbalTarget()

        self._status_lock = threading.Lock()
        self._status = GimbalStatus()

        self._acquired_identity = None
        self._warned_missing_api = False

    def start(self):
        if not config.GIMBAL_ENABLED:
            print("[Gimbal] disabled")
            return

        self.running = True
        self._thread = threading.Thread(
            target=self._loop,
            name="gimbal-v2",
            daemon=True,
        )
        self._thread.start()
        print("[Gimbal] controller started")

    def stop(self):
        self.running = False
        if self._thread is not None:
            self._thread.join(timeout=2.0)

        if self._acquired_identity is not None:
            self.link.release_gimbal_control()

    def update(self, report, frame_height):
        frame_height = max(1, int(frame_height))
        with self._target_lock:
            self._target = GimbalTarget(
                present=bool(report.present),
                confidence=float(report.conf or 0.0),
                center_y_norm=float(report.cy or 0.0) / frame_height,
                updated_monotonic=time.monotonic(),
            )

    def status_snapshot(self):
        with self._status_lock:
            return replace(self._status)

    def _set_status(self, status):
        with self._status_lock:
            self._status = status

        self.shared_state.publish_gimbal(
            active=status.active,
            pitch_rad=status.pitch_rad,
            mode=status.mode,
            reason=status.reason,
        )

    def _target_snapshot(self):
        with self._target_lock:
            return replace(self._target)

    @staticmethod
    def _clamp_pitch(value):
        return max(
            config.GIMBAL_MIN_PITCH_RAD,
            min(config.GIMBAL_MAX_PITCH_RAD, float(value)),
        )

    def _desired_pitch(self, now):
        control = self.shared_state.control_snapshot()
        operation = control["operation"]
        operation_busy = (
            operation["type"] != "none"
            and operation["stage"] not in ("completed", "failed", "cancelled")
        )

        if operation_busy:
            return (
                self._clamp_pitch(config.GIMBAL_LEVEL_PITCH_RAD),
                "level",
                "operation_hold",
            )

        if control["desired_domain"] != "air":
            return (
                self._clamp_pitch(config.GIMBAL_SAFE_PITCH_RAD),
                "safe",
                "ground_safe",
            )

        if control["air_mode"] == "gimbal_level":
            return (
                self._clamp_pitch(config.GIMBAL_LEVEL_PITCH_RAD),
                "level",
                "gimbal_level",
            )

        target = self._target_snapshot()
        fresh = (
            target.present
            and target.confidence >= config.GIMBAL_TARGET_MIN_CONFIDENCE
            and now - target.updated_monotonic
            <= config.GIMBAL_TARGET_TIMEOUT_S
        )

        if not fresh:
            return (
                self._clamp_pitch(config.GIMBAL_SAFE_PITCH_RAD),
                "visual",
                "target_lost",
            )

        error_y = target.center_y_norm - control["target_point_y"]
        pitch = (
            config.GIMBAL_LEVEL_PITCH_RAD
            + config.GIMBAL_VISUAL_PITCH_SIGN
            * config.GIMBAL_VISUAL_PITCH_KP
            * error_y
        )
        return self._clamp_pitch(pitch), "visual", "tracking"

    def _loop(self):
        period = 1.0 / config.GIMBAL_RATE_HZ
        next_run = time.monotonic()

        while self.running:
            now = time.monotonic()
            if now < next_run:
                time.sleep(min(next_run - now, 0.01))
                continue
            next_run += period

            state = self.link.state_snapshot()
            pitch, mode, reason = self._desired_pitch(now)

            if not state.connected:
                self._acquired_identity = None
                self._set_status(
                    GimbalStatus(
                        reason="px4_disconnected",
                        mode=mode,
                        pitch_rad=pitch,
                    )
                )
                continue

            if not self.link.supports_gimbal_v2():
                if not self._warned_missing_api:
                    print(
                        "[Gimbal] GIMBAL_MANAGER_SET_PITCHYAW (287) "
                        "is missing in the current pymavlink dialect"
                    )
                    self._warned_missing_api = True
                self._set_status(
                    GimbalStatus(
                        reason="message_287_missing",
                        mode=mode,
                        pitch_rad=pitch,
                    )
                )
                continue

            identity = (state.target_system, state.target_component)
            if identity != self._acquired_identity:
                try:
                    self.link.acquire_gimbal_control()
                    self._acquired_identity = identity
                    print(
                        "[Gimbal] primary control acquired for {}/{}".format(
                            identity[0],
                            identity[1],
                        )
                    )
                except Exception as exc:
                    self._set_status(
                        GimbalStatus(
                            reason="acquire_failed",
                            mode=mode,
                            pitch_rad=pitch,
                        )
                    )
                    print("[Gimbal] acquire failed: {}".format(exc))
                    time.sleep(1.0)
                    continue

            try:
                self.link.send_gimbal_pitchyaw(pitch, 0.0)
            except Exception as exc:
                self._set_status(
                    GimbalStatus(
                        active=False,
                        reason="send_failed",
                        mode=mode,
                        pitch_rad=pitch,
                        control_acquired=True,
                    )
                )
                print("[Gimbal] send failed: {}".format(exc))
                continue

            self._set_status(
                GimbalStatus(
                    active=True,
                    reason=reason,
                    mode=mode,
                    pitch_rad=pitch,
                    control_acquired=True,
                )
            )
