"""Fixed-rate visual setpoint publisher for web-controlled Ground/Air modes.

Ground:
    Rover local-NED vx/vy.

Air / gimbal_level:
    Quad body vx/vy/vz + yaw_rate, gimbal remains optically horizontal.

Air / fixed_altitude:
    Quad local-NED z + vx/vy + yaw_rate, gimbal follows vertical image error.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
import math
import threading
import time

import config


@dataclass
class VisualTarget:
    present: bool = False
    confidence: float = 0.0
    center_x_norm: float = 0.0
    center_y_norm: float = 0.0
    height_ratio: float = 0.0
    target_id: int = -1
    updated_monotonic: float = 0.0


@dataclass
class VisualControlStatus:
    active: bool = False
    reason: str = "startup"
    shape: str = "unknown"
    mode: str = "hold"

    error_x: float = 0.0
    error_y: float = 0.0
    height_error: float = 0.0

    speed_mps: float = 0.0
    yaw_rate_request_rad_s: float = 0.0
    heading_offset_rad: float = 0.0

    vx: float = 0.0
    vy: float = 0.0
    vz: float = 0.0
    yaw_rate_sent_rad_s: float = 0.0

    z_target: float | None = None
    commanded_height_m: float | None = None

    stream_key: str = ""
    stream_continuous_s: float = 0.0
    stream_ready: bool = False


class VisualVelocityController:
    def __init__(self, link, shared_state):
        self.link = link
        self.shared_state = shared_state

        self.running = False
        self._thread = None

        self._target_lock = threading.Lock()
        self._target = VisualTarget()

        self._status_lock = threading.Lock()
        self._status = VisualControlStatus()

        self._stream_lock = threading.Lock()
        self._stream_key = ""
        self._stream_started_monotonic = 0.0
        self._stream_last_monotonic = 0.0

        self._current_rover_speed = 0.0
        self._current_rover_yaw_rate = 0.0
        self._commanded_height_m = None
        self._height_context = None

    # ------------------------------------------------------------------
    # Lifecycle and inputs
    # ------------------------------------------------------------------

    def start(self):
        if self.running:
            return

        self.running = True
        self._thread = threading.Thread(
            target=self._loop,
            name="visual-setpoint",
            daemon=True,
        )
        self._thread.start()
        print("[VisualControl] fixed-rate publisher started")

    def stop(self):
        self.running = False
        if self._thread is not None:
            self._thread.join(timeout=2.0)

        # Short neutral burst. Fixed-altitude HOLD remains the preferred
        # in-flight stop path; this burst is only process-shutdown cleanup.
        for _ in range(5):
            try:
                self._send_shutdown_neutral(self.link.state_snapshot())
            except Exception:
                pass
            time.sleep(0.05)

    def update(self, report, frame_width, frame_height):
        frame_width = max(1, int(frame_width))
        frame_height = max(1, int(frame_height))

        with self._target_lock:
            self._target = VisualTarget(
                present=bool(report.present),
                confidence=float(report.conf or 0.0),
                center_x_norm=float(report.cx or 0.0) / frame_width,
                center_y_norm=float(report.cy or 0.0) / frame_height,
                height_ratio=float(report.h or 0.0) / frame_height,
                target_id=int(report.target_id or -1),
                updated_monotonic=time.monotonic(),
            )

    def target_snapshot(self):
        with self._target_lock:
            return replace(self._target)

    def status_snapshot(self):
        with self._status_lock:
            return replace(self._status)

    def _set_status(self, status):
        with self._status_lock:
            self._status = status

        self.shared_state.publish_setpoint(
            {
                "shape": status.shape,
                "mode": status.mode,
                "reason": status.reason,
                "vx": round(status.vx, 4),
                "vy": round(status.vy, 4),
                "vz": round(status.vz, 4),
                "yaw_rate": round(status.yaw_rate_sent_rad_s, 4),
                "speed_mps": round(status.speed_mps, 4),
                "yaw_rate_request": round(
                    status.yaw_rate_request_rad_s,
                    4,
                ),
                "z_target": (
                    None
                    if status.z_target is None
                    else round(status.z_target, 4)
                ),
                "commanded_height_m": (
                    None
                    if status.commanded_height_m is None
                    else round(status.commanded_height_m, 3)
                ),
                "stream_key": status.stream_key,
                "stream_continuous_s": round(
                    status.stream_continuous_s,
                    3,
                ),
                "stream_ready": bool(status.stream_ready),
            }
        )

    # ------------------------------------------------------------------
    # Stream readiness used by FollowManager
    # ------------------------------------------------------------------

    def expected_stream_key(self, control=None):
        control = self.shared_state.control_snapshot() if control is None else control
        if control["desired_domain"] == "ground":
            return "ground"
        return "air:{}".format(control["air_mode"])

    def _record_stream(self, key, now):
        period = 1.0 / config.FOLLOW_CONTROL_RATE_HZ
        with self._stream_lock:
            if (
                key != self._stream_key
                or self._stream_last_monotonic <= 0.0
                or now - self._stream_last_monotonic > max(0.25, period * 3.0)
            ):
                self._stream_key = key
                self._stream_started_monotonic = now

            self._stream_last_monotonic = now
            continuous = max(0.0, now - self._stream_started_monotonic)
            ready = continuous >= config.FOLLOW_OFFBOARD_PRESTREAM_S
            return continuous, ready

    def _clear_stream(self):
        with self._stream_lock:
            self._stream_key = ""
            self._stream_started_monotonic = 0.0
            self._stream_last_monotonic = 0.0

    def stream_snapshot(self):
        now = time.monotonic()
        with self._stream_lock:
            if (
                self._stream_last_monotonic <= 0.0
                or now - self._stream_last_monotonic > 0.30
            ):
                return {
                    "key": "",
                    "continuous_s": 0.0,
                    "ready": False,
                }

            continuous = max(0.0, now - self._stream_started_monotonic)
            return {
                "key": self._stream_key,
                "continuous_s": continuous,
                "ready": continuous >= config.FOLLOW_OFFBOARD_PRESTREAM_S,
            }

    def wait_stream_ready(self, expected_key, timeout_s, cancel_event=None):
        deadline = time.monotonic() + float(timeout_s)

        while time.monotonic() < deadline:
            if cancel_event is not None and cancel_event.is_set():
                raise RuntimeError("follow start cancelled")

            stream = self.stream_snapshot()
            if stream["key"] == expected_key and stream["ready"]:
                return stream

            time.sleep(0.05)

        raise TimeoutError(
            "setpoint pre-stream not ready for {}".format(expected_key)
        )

    # ------------------------------------------------------------------
    # Math helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _deadband(value, threshold):
        return 0.0 if abs(value) < threshold else value

    @staticmethod
    def _clamp(value, minimum, maximum):
        return max(minimum, min(maximum, value))

    @staticmethod
    def _slew(current, target, maximum_delta):
        delta = target - current
        delta = max(-maximum_delta, min(maximum_delta, delta))
        return current + delta

    @staticmethod
    def _wrap_pi(angle):
        while angle > math.pi:
            angle -= 2.0 * math.pi
        while angle < -math.pi:
            angle += 2.0 * math.pi
        return angle

    def _target_fresh(self, target, now):
        return (
            target.present
            and target.confidence >= config.FOLLOW_TARGET_MIN_CONFIDENCE
            and now - target.updated_monotonic
            <= config.FOLLOW_TARGET_TIMEOUT_S
        )

    @staticmethod
    def _yaw_fresh(state, now, freshness_s):
        return (
            math.isfinite(state.yaw)
            and now - state.attitude_received_monotonic <= freshness_s
        )

    # ------------------------------------------------------------------
    # Mode calculations
    # ------------------------------------------------------------------

    def _compute_rover(self, target, state, control, period):
        error_x = self._deadband(
            target.center_x_norm - control["target_point_x"],
            config.ROVER_YAW_DEADBAND,
        )
        error_y = self._deadband(
            control["target_point_y"] - target.center_y_norm,
            config.ROVER_SPEED_DEADBAND,
        )

        target_speed = config.ROVER_SPEED_KP_MPS * error_y
        target_yaw_rate = config.ROVER_YAW_RATE_KP_RAD_S * error_x

        if not config.ROVER_ALLOW_REVERSE:
            target_speed = max(0.0, target_speed)

        target_speed = self._clamp(
            target_speed,
            -config.ROVER_MAX_SPEED_MPS,
            config.ROVER_MAX_SPEED_MPS,
        )
        target_yaw_rate = self._clamp(
            target_yaw_rate,
            -config.ROVER_MAX_YAW_RATE_RAD_S,
            config.ROVER_MAX_YAW_RATE_RAD_S,
        )

        if (
            abs(target_yaw_rate) > 0.05
            and abs(target_speed) < config.ROVER_MIN_TURN_SPEED_MPS
        ):
            target_speed = config.ROVER_MIN_TURN_SPEED_MPS

        self._current_rover_speed = self._slew(
            self._current_rover_speed,
            target_speed,
            config.ROVER_SPEED_SLEW_MPS2 * period,
        )
        self._current_rover_yaw_rate = self._slew(
            self._current_rover_yaw_rate,
            target_yaw_rate,
            config.ROVER_YAW_RATE_SLEW_RAD_S2 * period,
        )

        heading_offset = self._clamp(
            self._current_rover_yaw_rate * config.ROVER_HEADING_LOOKAHEAD_S,
            -config.ROVER_MAX_HEADING_OFFSET_RAD,
            config.ROVER_MAX_HEADING_OFFSET_RAD,
        )
        bearing = self._wrap_pi(state.yaw + heading_offset)

        return VisualControlStatus(
            active=True,
            reason="tracking",
            shape="rover",
            mode="ground_follow",
            error_x=error_x,
            error_y=error_y,
            speed_mps=self._current_rover_speed,
            yaw_rate_request_rad_s=self._current_rover_yaw_rate,
            heading_offset_rad=heading_offset,
            vx=self._current_rover_speed * math.cos(bearing),
            vy=self._current_rover_speed * math.sin(bearing),
        )

    def _compute_quad_horizontal(self, target, control):
        error_x = self._deadband(
            target.center_x_norm - control["target_point_x"],
            config.QUAD_YAW_DEADBAND,
        )
        height_error = self._deadband(
            config.QUAD_DESIRED_HEIGHT_RATIO - target.height_ratio,
            config.QUAD_FORWARD_DEADBAND,
        )

        body_vx = config.QUAD_FORWARD_KP_MPS * height_error
        if not config.QUAD_ALLOW_REVERSE:
            body_vx = max(0.0, body_vx)

        body_vx = self._clamp(
            body_vx,
            -config.QUAD_MAX_FORWARD_MPS,
            config.QUAD_MAX_FORWARD_MPS,
        )
        body_vy = self._clamp(
            config.QUAD_LATERAL_KP_MPS * error_x,
            -config.QUAD_MAX_LATERAL_MPS,
            config.QUAD_MAX_LATERAL_MPS,
        )
        yaw_rate = self._clamp(
            config.QUAD_YAW_RATE_KP_RAD_S * error_x,
            -config.QUAD_MAX_YAW_RATE_RAD_S,
            config.QUAD_MAX_YAW_RATE_RAD_S,
        )

        return error_x, height_error, body_vx, body_vy, yaw_rate

    def _compute_quad_level(self, target, control):
        error_x, height_error, vx, vy, yaw_rate = self._compute_quad_horizontal(
            target,
            control,
        )
        error_y = self._deadband(
            target.center_y_norm - control["target_point_y"],
            config.QUAD_VERTICAL_DEADBAND,
        )
        vz = self._clamp(
            config.QUAD_VERTICAL_KP_MPS * error_y,
            -config.QUAD_MAX_VERTICAL_MPS,
            config.QUAD_MAX_VERTICAL_MPS,
        )

        return VisualControlStatus(
            active=True,
            reason="tracking",
            shape="quad",
            mode="gimbal_level",
            error_x=error_x,
            error_y=error_y,
            height_error=height_error,
            vx=vx,
            vy=vy,
            vz=vz,
            yaw_rate_sent_rad_s=yaw_rate,
        )

    def _update_commanded_height(self, control, vehicle, period):
        context = (
            control["ground_reference_z"],
            control["air_mode"],
        )

        if self._height_context != context or self._commanded_height_m is None:
            measured_height = vehicle.get("height_m")
            if (
                isinstance(measured_height, (int, float))
                and math.isfinite(float(measured_height))
            ):
                self._commanded_height_m = self._clamp(
                    float(measured_height),
                    config.HEIGHT_MIN_M,
                    config.HEIGHT_MAX_M,
                )
            else:
                self._commanded_height_m = float(control["height_m"])
            self._height_context = context

        self._commanded_height_m = self._slew(
            self._commanded_height_m,
            float(control["height_m"]),
            config.AIR_HEIGHT_SLEW_MPS * period,
        )
        return self._commanded_height_m

    def _compute_quad_fixed_altitude(
        self,
        target,
        state,
        control,
        vehicle,
        period,
        following,
    ):
        commanded_height = self._update_commanded_height(
            control,
            vehicle,
            period,
        )
        z_target = control["ground_reference_z"] - commanded_height

        if following:
            error_x, height_error, body_vx, body_vy, yaw_rate = (
                self._compute_quad_horizontal(target, control)
            )
        else:
            error_x = 0.0
            height_error = 0.0
            body_vx = 0.0
            body_vy = 0.0
            yaw_rate = 0.0

        # Convert the body horizontal request to local NED while z remains an
        # absolute local position target.
        cos_yaw = math.cos(state.yaw)
        sin_yaw = math.sin(state.yaw)
        vx_ned = cos_yaw * body_vx - sin_yaw * body_vy
        vy_ned = sin_yaw * body_vx + cos_yaw * body_vy

        return VisualControlStatus(
            active=following,
            reason="tracking" if following else "hold_altitude",
            shape="quad",
            mode="fixed_altitude",
            error_x=error_x,
            height_error=height_error,
            vx=vx_ned,
            vy=vy_ned,
            vz=0.0,
            yaw_rate_sent_rad_s=yaw_rate,
            z_target=z_target,
            commanded_height_m=commanded_height,
        )

    # ------------------------------------------------------------------
    # Main publisher loop
    # ------------------------------------------------------------------

    def _send_shutdown_neutral(self, state):
        if not state.connected:
            return
        if state.vtol_state == config.VTOL_STATE_ROVER:
            self.link.send_rover_local_velocity(0.0, 0.0)
        elif state.vtol_state == config.VTOL_STATE_QUAD:
            self.link.send_quad_body_velocity(0.0, 0.0, 0.0, 0.0)

    def _loop(self):
        period = 1.0 / config.FOLLOW_CONTROL_RATE_HZ
        next_run = time.monotonic()

        while self.running:
            now = time.monotonic()
            if now < next_run:
                time.sleep(min(next_run - now, 0.01))
                continue

            next_run += period
            if next_run < now - period:
                next_run = now + period

            state = self.link.state_snapshot()
            control = self.shared_state.control_snapshot()
            vehicle = self.shared_state.vehicle_snapshot()
            target = self.target_snapshot()
            target_fresh = self._target_fresh(target, now)
            following = control["follow_state"] == "following" and target_fresh

            if not state.connected:
                self._clear_stream()
                self._set_status(
                    VisualControlStatus(reason="px4_disconnected")
                )
                continue

            try:
                if state.vtol_state == config.VTOL_STATE_ROVER:
                    key = "ground"
                    if (
                        control["desired_domain"] == "ground"
                        and following
                        and self._yaw_fresh(
                            state,
                            now,
                            config.ROVER_YAW_FRESHNESS_S,
                        )
                    ):
                        status = self._compute_rover(
                            target,
                            state,
                            control,
                            period,
                        )
                    else:
                        self._current_rover_speed = 0.0
                        self._current_rover_yaw_rate = 0.0
                        reason = "hold"
                        if control["desired_domain"] != "ground":
                            reason = "transition_hold"
                        elif control["follow_state"] == "following" and not target_fresh:
                            reason = "target_lost"
                        elif control["follow_state"] == "following" and not self._yaw_fresh(
                            state,
                            now,
                            config.ROVER_YAW_FRESHNESS_S,
                        ):
                            reason = "yaw_stale"
                        status = VisualControlStatus(
                            reason=reason,
                            shape="rover",
                            mode="ground_follow",
                        )

                    self.link.send_rover_local_velocity(status.vx, status.vy)
                    continuous, ready = self._record_stream(key, now)

                elif state.vtol_state == config.VTOL_STATE_QUAD:
                    if control["desired_domain"] != "air":
                        key = "transition:quad"
                        status = VisualControlStatus(
                            reason="transition_hold",
                            shape="quad",
                            mode="hold",
                        )
                        self.link.send_quad_body_velocity(0.0, 0.0, 0.0, 0.0)
                        continuous, ready = self._record_stream(key, now)

                    elif control["air_mode"] == "gimbal_level":
                        key = "air:gimbal_level"
                        if following:
                            status = self._compute_quad_level(target, control)
                        else:
                            status = VisualControlStatus(
                                reason=(
                                    "target_lost"
                                    if control["follow_state"] == "following"
                                    and not target_fresh
                                    else "hold"
                                ),
                                shape="quad",
                                mode="gimbal_level",
                            )

                        self.link.send_quad_body_velocity(
                            status.vx,
                            status.vy,
                            status.vz,
                            status.yaw_rate_sent_rad_s,
                        )
                        continuous, ready = self._record_stream(key, now)

                    else:
                        key = "air:fixed_altitude"
                        reference_ok = (
                            control["ground_reference_z"] is not None
                            and math.isfinite(float(control["ground_reference_z"]))
                        )
                        yaw_ok = self._yaw_fresh(
                            state,
                            now,
                            config.QUAD_YAW_FRESHNESS_S,
                        )

                        if reference_ok and yaw_ok:
                            status = self._compute_quad_fixed_altitude(
                                target,
                                state,
                                control,
                                vehicle,
                                period,
                                following,
                            )
                            if (
                                control["follow_state"] == "following"
                                and not target_fresh
                            ):
                                status.reason = "target_lost_hold_altitude"

                            self.link.send_quad_local_altitude_velocity(
                                status.vx,
                                status.vy,
                                status.z_target,
                                status.yaw_rate_sent_rad_s,
                            )
                            continuous, ready = self._record_stream(key, now)
                        else:
                            fallback_reason = (
                                "altitude_reference_missing"
                                if not reference_ok
                                else "yaw_stale"
                            )
                            status = VisualControlStatus(
                                reason=fallback_reason,
                                shape="quad",
                                mode="fixed_altitude",
                            )
                            self.link.send_quad_body_velocity(
                                0.0,
                                0.0,
                                0.0,
                                0.0,
                            )
                            self._clear_stream()
                            continuous, ready = 0.0, False

                else:
                    self._clear_stream()
                    self._set_status(
                        VisualControlStatus(reason="unknown_shape")
                    )
                    continue

                status.stream_key = key
                status.stream_continuous_s = continuous
                status.stream_ready = ready
                self._set_status(status)

            except Exception as exc:
                self._clear_stream()
                self._set_status(
                    VisualControlStatus(
                        reason="send_error:{}".format(type(exc).__name__)
                    )
                )
                print("[VisualControl] send failed: {}".format(exc))
                time.sleep(0.1)
