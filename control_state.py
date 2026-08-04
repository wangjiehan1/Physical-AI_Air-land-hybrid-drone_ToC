"""Thread-safe desired state, telemetry snapshot and browser control lease."""

from __future__ import annotations

import math
import secrets
import threading
import time
from copy import deepcopy

import config


class StateValidationError(ValueError):
    def __init__(self, field, message):
        super().__init__(message)
        self.field = field
        self.message = message


class ControlLeaseError(PermissionError):
    pass


class SharedControlState:
    DOMAINS = ("ground", "air")
    AIR_MODES = ("gimbal_level", "fixed_altitude")
    FOLLOW_STATES = ("hold", "starting", "following")

    def __init__(self):
        self._lock = threading.RLock()
        self._revision = 1

        self.desired_domain = config.DEFAULT_DOMAIN
        self.air_mode = config.DEFAULT_AIR_MODE
        self.follow_state = config.DEFAULT_FOLLOW_STATE
        self.height_m = float(config.DEFAULT_AIR_HEIGHT_M)
        self.target_point_x = float(config.TARGET_POINT_X_NORM)
        self.target_point_y = float(config.TARGET_POINT_Y_NORM)
        self.last_hold_reason = "startup"

        # local NED z while the vehicle was confirmed on the ground before
        # takeoff. Positive requested height maps to z=reference-height.
        self.ground_reference_z = None

        self.operation = {
            "id": None,
            "type": "none",
            "stage": "ready",
            "progress": 1.0,
            "message": "",
            "error_code": None,
        }

        self.vehicle = {
            "connected": False,
            "actual_shape": "unknown",
            "vtol_state": 0,
            "armed": False,
            "landed": False,
            "landed_state": 0,
            "flight_mode": "UNKNOWN",
            "main_mode": 0,
            "height_m": None,
            "local_z": None,
            "yaw_rad": None,
            "battery_percent": -1,
            "voltage_v": None,
            "gcs_tx_packets": 0,
            "gcs_rx_packets": 0,
        }

        self.tracking = {
            "present": False,
            "target_id": -1,
            "confidence": 0.0,
            "state": "INIT",
            "center": {"x": 0.0, "y": 0.0},
            "error": {"x": 0.0, "y": 0.0},
            "bbox_height_ratio": 0.0,
            "fps": 0.0,
        }
        self._tracking_updated_monotonic = 0.0

        self.gimbal = {
            "active": False,
            "pitch_deg": 0.0,
            "mode": "safe",
            "reason": "startup",
        }

        self.setpoint = {
            "shape": "unknown",
            "mode": "hold",
            "reason": "startup",
            "vx": 0.0,
            "vy": 0.0,
            "vz": 0.0,
            "yaw_rate": 0.0,
            "speed_mps": 0.0,
            "yaw_rate_request": 0.0,
            "z_target": None,
            "commanded_height_m": None,
            "stream_key": "",
            "stream_continuous_s": 0.0,
            "stream_ready": False,
        }

        self._lease_token = None
        self._lease_client_id = None
        self._lease_last_contact = 0.0

    # ------------------------------------------------------------------
    # Basic snapshots
    # ------------------------------------------------------------------

    def _touch_revision(self):
        self._revision += 1

    def control_snapshot(self):
        with self._lock:
            return {
                "desired_domain": self.desired_domain,
                "air_mode": self.air_mode,
                "follow_state": self.follow_state,
                "height_m": self.height_m,
                "target_point_x": self.target_point_x,
                "target_point_y": self.target_point_y,
                "ground_reference_z": self.ground_reference_z,
                "operation": deepcopy(self.operation),
                "last_hold_reason": self.last_hold_reason,
            }

    def tracking_snapshot(self):
        with self._lock:
            result = deepcopy(self.tracking)
            result["updated_monotonic"] = self._tracking_updated_monotonic
            return result

    def vehicle_snapshot(self):
        with self._lock:
            return deepcopy(self.vehicle)

    def operation_active(self):
        with self._lock:
            return self.operation["type"] != "none" and self.operation["stage"] not in (
                "completed",
                "failed",
                "cancelled",
            )

    # ------------------------------------------------------------------
    # Control configuration
    # ------------------------------------------------------------------

    @staticmethod
    def _finite_number(value, field):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise StateValidationError(field, "must be a number")
        value = float(value)
        if not math.isfinite(value):
            raise StateValidationError(field, "must be finite")
        return value

    def patch_follow_config(self, patch):
        if not isinstance(patch, dict):
            raise StateValidationError("body", "must be a JSON object")

        allowed = {"air_mode", "height_m", "target_point"}
        unknown = sorted(set(patch) - allowed)
        if unknown:
            raise StateValidationError(unknown[0], "unknown field")

        applied = {}

        with self._lock:
            mode_changed = False

            if "air_mode" in patch:
                mode = patch["air_mode"]
                if mode not in self.AIR_MODES:
                    raise StateValidationError(
                        "air_mode",
                        "must be gimbal_level or fixed_altitude",
                    )

                if mode != self.air_mode:
                    self.air_mode = mode
                    mode_changed = True
                    self.follow_state = "hold"
                    self.last_hold_reason = "air_mode_changed"

                    # Enter fixed-altitude mode at the current measured height
                    # unless the same request explicitly supplies a new height.
                    if mode == "fixed_altitude" and "height_m" not in patch:
                        current_height = self.vehicle.get("height_m")
                        if (
                            isinstance(current_height, (int, float))
                            and math.isfinite(float(current_height))
                        ):
                            self.height_m = min(
                                config.HEIGHT_MAX_M,
                                max(config.HEIGHT_MIN_M, float(current_height)),
                            )

                applied["air_mode"] = self.air_mode

            if "height_m" in patch:
                value = self._finite_number(patch["height_m"], "height_m")
                if not config.HEIGHT_MIN_M <= value <= config.HEIGHT_MAX_M:
                    raise StateValidationError(
                        "height_m",
                        "must be between {:.1f} and {:.1f} m".format(
                            config.HEIGHT_MIN_M,
                            config.HEIGHT_MAX_M,
                        ),
                    )
                self.height_m = value
                applied["height_m"] = self.height_m

            if "target_point" in patch:
                point = patch["target_point"]
                if not isinstance(point, dict):
                    raise StateValidationError(
                        "target_point",
                        "must be an object with x and y",
                    )
                if set(point) - {"x", "y"}:
                    raise StateValidationError(
                        "target_point",
                        "contains unknown fields",
                    )

                x = self.target_point_x
                y = self.target_point_y

                if "x" in point:
                    x = self._finite_number(point["x"], "target_point.x")
                if "y" in point:
                    y = self._finite_number(point["y"], "target_point.y")

                if not 0.0 <= x <= 1.0:
                    raise StateValidationError(
                        "target_point.x",
                        "must be within [0,1]",
                    )
                if not 0.0 <= y <= 1.0:
                    raise StateValidationError(
                        "target_point.y",
                        "must be within [0,1]",
                    )

                self.target_point_x = x
                self.target_point_y = y
                applied["target_point"] = {"x": x, "y": y}

            if patch or mode_changed:
                self._touch_revision()

        return applied

    def set_desired_domain(self, domain):
        if domain not in self.DOMAINS:
            raise StateValidationError("domain", "must be ground or air")
        with self._lock:
            self.desired_domain = domain
            self.follow_state = "hold"
            self.last_hold_reason = "domain_change"
            self._touch_revision()

    def set_follow_state(self, value, reason=""):
        if value not in self.FOLLOW_STATES:
            raise StateValidationError("follow_state", "invalid state")
        with self._lock:
            self.follow_state = value
            if value == "hold" and reason:
                self.last_hold_reason = reason
            self._touch_revision()

    def force_hold(self, reason):
        with self._lock:
            changed = self.follow_state != "hold" or self.last_hold_reason != reason
            self.follow_state = "hold"
            self.last_hold_reason = str(reason)
            if changed:
                self._touch_revision()
        return changed

    def set_ground_reference_z(self, value):
        with self._lock:
            if value is None:
                self.ground_reference_z = None
            else:
                value = float(value)
                if not math.isfinite(value):
                    raise StateValidationError(
                        "ground_reference_z",
                        "must be finite",
                    )
                self.ground_reference_z = value
            self._touch_revision()

    # ------------------------------------------------------------------
    # Operation state
    # ------------------------------------------------------------------

    def set_operation(
        self,
        operation_id,
        operation_type,
        stage,
        progress=0.0,
        message="",
        error_code=None,
    ):
        with self._lock:
            self.operation = {
                "id": operation_id,
                "type": operation_type,
                "stage": stage,
                "progress": max(0.0, min(1.0, float(progress))),
                "message": str(message),
                "error_code": error_code,
            }
            self._touch_revision()

    def clear_operation(self, message=""):
        self.set_operation(
            None,
            "none",
            "ready",
            1.0,
            message,
            None,
        )

    # ------------------------------------------------------------------
    # Telemetry publishers
    # ------------------------------------------------------------------

    def publish_vehicle(self, px4_state):
        with self._lock:
            if px4_state.vtol_state == config.VTOL_STATE_QUAD:
                shape = "quad"
            elif px4_state.vtol_state == config.VTOL_STATE_ROVER:
                shape = "rover"
            else:
                shape = "unknown"

            local_z = (
                float(px4_state.local_z)
                if math.isfinite(px4_state.local_z)
                else None
            )

            height_m = None
            if local_z is not None and self.ground_reference_z is not None:
                height_m = self.ground_reference_z - local_z
            elif math.isfinite(px4_state.relative_altitude_m):
                height_m = max(0.0, float(px4_state.relative_altitude_m))

            self.vehicle = {
                "connected": bool(px4_state.connected),
                "actual_shape": shape,
                "vtol_state": int(px4_state.vtol_state),
                "armed": bool(px4_state.armed),
                "landed": int(px4_state.landed_state) == 1,
                "landed_state": int(px4_state.landed_state),
                "flight_mode": str(px4_state.flight_mode),
                "main_mode": int(px4_state.main_mode),
                "height_m": height_m,
                "local_z": local_z,
                "yaw_rad": (
                    float(px4_state.yaw)
                    if math.isfinite(px4_state.yaw)
                    else None
                ),
                "battery_percent": int(px4_state.battery_percent),
                "voltage_v": (
                    float(px4_state.voltage_v)
                    if math.isfinite(px4_state.voltage_v)
                    else None
                ),
                "gcs_tx_packets": int(px4_state.gcs_tx_packets),
                "gcs_rx_packets": int(px4_state.gcs_rx_packets),
            }

    def publish_tracking(
        self,
        *,
        present,
        target_id,
        confidence,
        tracker_state,
        center_x_norm,
        center_y_norm,
        bbox_height_ratio,
        fps,
    ):
        now = time.monotonic()
        with self._lock:
            error_x = float(center_x_norm) - self.target_point_x
            error_y = float(center_y_norm) - self.target_point_y
            self.tracking = {
                "present": bool(present),
                "target_id": int(target_id),
                "confidence": round(float(confidence), 4),
                "state": str(tracker_state),
                "center": {
                    "x": round(float(center_x_norm), 4),
                    "y": round(float(center_y_norm), 4),
                },
                "error": {
                    "x": round(error_x, 4),
                    "y": round(error_y, 4),
                },
                "bbox_height_ratio": round(float(bbox_height_ratio), 4),
                "fps": round(float(fps), 2),
            }
            self._tracking_updated_monotonic = now

    def tracking_is_fresh(self, now=None):
        now = time.monotonic() if now is None else float(now)
        with self._lock:
            return (
                self.tracking["present"]
                and self.tracking["confidence"]
                >= config.FOLLOW_TARGET_MIN_CONFIDENCE
                and now - self._tracking_updated_monotonic
                <= config.FOLLOW_TARGET_TIMEOUT_S
            )

    def publish_gimbal(self, *, active, pitch_rad, mode, reason):
        with self._lock:
            self.gimbal = {
                "active": bool(active),
                "pitch_deg": round(math.degrees(float(pitch_rad)), 2),
                "mode": str(mode),
                "reason": str(reason),
            }

    def publish_setpoint(self, values):
        with self._lock:
            self.setpoint = deepcopy(values)

    # ------------------------------------------------------------------
    # Browser control lease
    # ------------------------------------------------------------------

    def _lease_expired_locked(self, now):
        return (
            self._lease_token is None
            or now - self._lease_last_contact > config.CONTROL_LEASE_TIMEOUT_S
        )

    def acquire_control(self, client_id):
        if not isinstance(client_id, str) or not client_id.strip():
            raise StateValidationError("client_id", "must be a non-empty string")
        client_id = client_id.strip()[:80]
        now = time.monotonic()

        with self._lock:
            if (
                self._lease_token is not None
                and not self._lease_expired_locked(now)
                and self._lease_client_id != client_id
            ):
                raise ControlLeaseError(
                    "control is held by another browser"
                )

            if self._lease_client_id != client_id or self._lease_token is None:
                self._lease_token = secrets.token_urlsafe(24)

            self._lease_client_id = client_id
            self._lease_last_contact = now

            return {
                "accepted": True,
                "control_token": self._lease_token,
                "lease_timeout_ms": int(
                    config.CONTROL_LEASE_TIMEOUT_S * 1000
                ),
            }

    def require_control_token(self, token):
        now = time.monotonic()
        with self._lock:
            if (
                not token
                or self._lease_token is None
                or token != self._lease_token
                or self._lease_expired_locked(now)
            ):
                raise ControlLeaseError("control token is missing or expired")

    def heartbeat(self, token):
        self.require_control_token(token)
        with self._lock:
            self._lease_last_contact = time.monotonic()
            return {
                "accepted": True,
                "lease_remaining_ms": int(
                    config.CONTROL_LEASE_TIMEOUT_S * 1000
                ),
            }

    def release_control(self, token):
        self.require_control_token(token)
        with self._lock:
            self._lease_token = None
            self._lease_client_id = None
            self._lease_last_contact = 0.0
            self.follow_state = "hold"
            self.last_hold_reason = "control_released"
            self._touch_revision()

    def enforce_control_watchdog(self, now=None):
        now = time.monotonic() if now is None else float(now)
        with self._lock:
            if self._lease_token is None or not self._lease_expired_locked(now):
                return False

            was_active = self.follow_state in ("starting", "following")
            self._lease_token = None
            self._lease_client_id = None
            self._lease_last_contact = 0.0

            if was_active:
                self.follow_state = "hold"
                self.last_hold_reason = "control_link_timeout"
                self._touch_revision()

            return was_active

    # ------------------------------------------------------------------
    # API serialization and permissions
    # ------------------------------------------------------------------

    def capabilities(self):
        return {
            "domains": list(self.DOMAINS),
            "air_modes": list(self.AIR_MODES),
            "height": {
                "min_m": config.HEIGHT_MIN_M,
                "max_m": config.HEIGHT_MAX_M,
                "step_m": config.HEIGHT_STEP_M,
            },
            "target_point": {"min": 0.0, "max": 1.0},
            "stream_port": config.STREAM_PORT,
            "control_port": config.CONTROL_PORT,
            "lease_timeout_ms": int(config.CONTROL_LEASE_TIMEOUT_S * 1000),
        }

    def _permissions_locked(self):
        operation_busy = self.operation["type"] != "none" and self.operation[
            "stage"
        ] not in ("completed", "failed", "cancelled")

        expected_shape = "rover" if self.desired_domain == "ground" else "quad"
        shape_matches = self.vehicle["actual_shape"] == expected_shape
        tracking_fresh = (
            self.tracking["present"]
            and self.tracking["confidence"]
            >= config.FOLLOW_TARGET_MIN_CONFIDENCE
            and time.monotonic() - self._tracking_updated_monotonic
            <= config.FOLLOW_TARGET_TIMEOUT_S
        )

        blocked_reason = ""
        if not self.vehicle["connected"]:
            blocked_reason = "PX4_DISCONNECTED"
        elif operation_busy:
            blocked_reason = "OPERATION_IN_PROGRESS"
        elif not shape_matches:
            blocked_reason = "SHAPE_NOT_READY"
        elif self.desired_domain == "air" and (
            not self.vehicle["armed"] or self.vehicle["landed"]
        ):
            blocked_reason = "QUAD_NOT_AIRBORNE"
        elif self.air_mode == "fixed_altitude" and self.desired_domain == "air" and (
            self.ground_reference_z is None
        ):
            blocked_reason = "ALTITUDE_REFERENCE_UNAVAILABLE"
        elif not tracking_fresh:
            blocked_reason = "TARGET_NOT_FOUND"

        return {
            "can_switch_domain": bool(self.vehicle["connected"] and not operation_busy),
            "can_start_follow": blocked_reason == "",
            "can_hold": self.follow_state != "hold",
            "can_change_height": bool(
                self.desired_domain == "air"
                and self.air_mode == "fixed_altitude"
                and not operation_busy
            ),
            "blocked_reason": blocked_reason,
        }

    def to_dict(self):
        now = time.monotonic()
        with self._lock:
            if self._lease_token is None or self._lease_expired_locked(now):
                lease_remaining_ms = 0
                lease_active = False
                lease_client_id = None
            else:
                remaining = config.CONTROL_LEASE_TIMEOUT_S - (
                    now - self._lease_last_contact
                )
                lease_remaining_ms = max(0, int(remaining * 1000))
                lease_active = True
                lease_client_id = self._lease_client_id

            return {
                "revision": self._revision,
                "control": {
                    "desired_domain": self.desired_domain,
                    "air_mode": self.air_mode,
                    "follow_state": self.follow_state,
                    "height_m": round(self.height_m, 2),
                    "target_point": {
                        "x": round(self.target_point_x, 4),
                        "y": round(self.target_point_y, 4),
                    },
                    "last_hold_reason": self.last_hold_reason,
                    "link_watchdog_ms": lease_remaining_ms,
                    "control_client_id": lease_client_id,
                    "control_lease_active": lease_active,
                },
                "operation": deepcopy(self.operation),
                "vehicle": deepcopy(self.vehicle),
                "tracking": deepcopy(self.tracking),
                "gimbal": deepcopy(self.gimbal),
                "setpoint": deepcopy(self.setpoint),
                "permissions": self._permissions_locked(),
            }
