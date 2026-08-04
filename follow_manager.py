"""Asynchronous Ground/Air, Takeoff/Land and Start/HOLD state machine."""

from __future__ import annotations

import math
import queue
import threading
import time

from pymavlink import mavutil

import config
from api_errors import ApiError


FollowManagerError = ApiError


class FollowManager:
    def __init__(self, link, controller, shared_state):
        self.link = link
        self.controller = controller
        self.state = shared_state

        self.running = False
        self._worker_thread = None
        self._monitor_thread = None
        self._queue = queue.Queue()

        self._operation_lock = threading.Lock()
        self._active_operation_id = None
        self._active_operation_type = None
        self._operation_counter = 0
        self._cancel_start = threading.Event()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def start(self):
        if self.running:
            return

        self.running = True
        self._worker_thread = threading.Thread(
            target=self._worker_loop,
            name="follow-manager",
            daemon=True,
        )
        self._worker_thread.start()

        self._monitor_thread = threading.Thread(
            target=self._monitor_loop,
            name="follow-monitor",
            daemon=True,
        )
        self._monitor_thread.start()

    def stop(self):
        self.running = False
        self._cancel_start.set()
        self._queue.put(None)

        for thread in (self._worker_thread, self._monitor_thread):
            if thread is not None:
                thread.join(timeout=2.0)

        self.state.force_hold("manager_stopped")

    # ------------------------------------------------------------------
    # API-facing commands
    # ------------------------------------------------------------------

    def patch_config(self, patch):
        if self._active_operation_id is not None and isinstance(patch, dict):
            if set(patch).intersection({"air_mode", "height_m"}):
                raise FollowManagerError(
                    409,
                    "OPERATION_IN_PROGRESS",
                    "air mode and height cannot change during a vehicle operation",
                )
        return self.state.patch_follow_config(patch)

    def request_domain(self, domain):
        if domain not in self.state.DOMAINS:
            raise FollowManagerError(422, "INVALID_DOMAIN", "domain must be ground or air")

        operation_id = self._reserve_operation(
            "transition_to_air" if domain == "air" else "transition_to_ground"
        )

        self.state.set_desired_domain(domain)
        self.state.set_operation(
            operation_id,
            self._active_operation_type,
            "queued",
            0.0,
            "Domain transition queued",
        )
        self._queue.put(("domain", operation_id, domain))

        return {
            "accepted": True,
            "operation_id": operation_id,
            "operation": {
                "type": self._active_operation_type,
                "stage": "queued",
            },
        }

    def request_start_follow(self):
        self._validate_start_request()
        operation_id = self._reserve_operation("start_follow")
        self._cancel_start.clear()
        self.state.set_follow_state("starting")
        self.state.set_operation(
            operation_id,
            "start_follow",
            "queued",
            0.0,
            "Follow start queued",
        )
        self._queue.put(("start", operation_id, None))

        return {
            "accepted": True,
            "operation_id": operation_id,
            "follow_state": "starting",
        }

    def request_hold(self, reason="operator_hold"):
        self._cancel_start.set()
        self.state.force_hold(reason)
        if self._active_operation_id is None:
            operation = self.state.control_snapshot()["operation"]
            if operation["stage"] in ("failed", "cancelled"):
                self.state.clear_operation("HOLD")
        return {
            "accepted": True,
            "follow_state": "hold",
            "reason": reason,
        }

    # ------------------------------------------------------------------
    # Operation reservation and validation
    # ------------------------------------------------------------------

    def _new_operation_id(self):
        self._operation_counter += 1
        return "op-{}-{}".format(
            int(time.time() * 1000),
            self._operation_counter,
        )

    def _reserve_operation(self, operation_type):
        with self._operation_lock:
            if self._active_operation_id is not None:
                raise FollowManagerError(
                    409,
                    "OPERATION_IN_PROGRESS",
                    "another vehicle operation is already in progress",
                )

            operation_id = self._new_operation_id()
            self._active_operation_id = operation_id
            self._active_operation_type = operation_type
            return operation_id

    def _release_operation(self, operation_id):
        with self._operation_lock:
            if self._active_operation_id == operation_id:
                self._active_operation_id = None
                self._active_operation_type = None

    def _validate_start_request(self, operation_id=None):
        control = self.state.control_snapshot()
        vehicle = self.state.vehicle_snapshot()

        if (
            self._active_operation_id is not None
            and self._active_operation_id != operation_id
        ):
            raise FollowManagerError(
                409,
                "OPERATION_IN_PROGRESS",
                "a vehicle operation is already in progress",
            )
        if not vehicle["connected"]:
            raise FollowManagerError(409, "PX4_DISCONNECTED", "PX4 is disconnected")

        expected_shape = "rover" if control["desired_domain"] == "ground" else "quad"
        if vehicle["actual_shape"] != expected_shape:
            raise FollowManagerError(
                409,
                "SHAPE_NOT_READY",
                "actual vehicle shape does not match the selected domain",
            )

        if control["desired_domain"] == "air":
            if not vehicle["armed"] or vehicle["landed"]:
                raise FollowManagerError(
                    409,
                    "QUAD_NOT_AIRBORNE",
                    "Quad must be armed and airborne before following",
                )
            if (
                control["air_mode"] == "fixed_altitude"
                and control["ground_reference_z"] is None
            ):
                raise FollowManagerError(
                    409,
                    "ALTITUDE_REFERENCE_UNAVAILABLE",
                    "fixed-altitude mode has no ground reference",
                )

        if not self.state.tracking_is_fresh():
            raise FollowManagerError(
                409,
                "TARGET_NOT_FOUND",
                "No fresh person target",
            )

    # ------------------------------------------------------------------
    # Worker
    # ------------------------------------------------------------------

    def _worker_loop(self):
        while self.running:
            item = self._queue.get()
            if item is None:
                break

            command, operation_id, argument = item
            try:
                if command == "domain":
                    self._execute_domain(operation_id, argument)
                elif command == "start":
                    self._execute_start(operation_id)
            except Exception as exc:
                code = (
                    exc.code
                    if isinstance(exc, FollowManagerError)
                    else type(exc).__name__.upper()
                )
                message = (
                    exc.message
                    if isinstance(exc, FollowManagerError)
                    else str(exc)
                )
                operation_type = self._active_operation_type or command
                self._release_operation(operation_id)
                self.state.force_hold("operation_failed")
                self.state.set_operation(
                    operation_id,
                    operation_type,
                    "failed",
                    1.0,
                    message,
                    code,
                )
                print(
                    "[FollowManager] {} failed: {}: {}".format(
                        command,
                        code,
                        message,
                    )
                )
            finally:
                self._release_operation(operation_id)

    def _stage(self, operation_id, operation_type, stage, progress, message):
        self.state.set_operation(
            operation_id,
            operation_type,
            stage,
            progress,
            message,
        )

    def _execute_domain(self, operation_id, domain):
        operation_type = "transition_to_air" if domain == "air" else "transition_to_ground"
        self.state.force_hold("domain_transition")

        self._stage(
            operation_id,
            operation_type,
            "holding",
            0.05,
            "Stopping follow motion",
        )
        time.sleep(0.30)

        if domain == "air":
            self._transition_to_air(operation_id, operation_type)
        else:
            self._transition_to_ground(operation_id, operation_type)

        self.state.force_hold("domain_ready")
        self._release_operation(operation_id)
        self.state.set_operation(
            operation_id,
            operation_type,
            "completed",
            1.0,
            "{} domain ready".format(domain.capitalize()),
        )

    def _require_connected(self):
        state = self.link.state_snapshot()
        if not state.connected:
            raise FollowManagerError(409, "PX4_DISCONNECTED", "PX4 is disconnected")
        return state

    def _capture_ground_reference(self, state):
        now = time.monotonic()
        if (
            math.isfinite(state.local_z)
            and now - state.local_position_received_monotonic
            <= config.LOCAL_POSITION_FRESHNESS_S
        ):
            if state.landed_state == mavutil.mavlink.MAV_LANDED_STATE_ON_GROUND:
                reference = float(state.local_z)
                self.state.set_ground_reference_z(reference)
                return reference

            # Restart recovery while already airborne. GLOBAL_POSITION_INT
            # relative_alt is used only to reconstruct the local ground z.
            if (
                state.landed_state == mavutil.mavlink.MAV_LANDED_STATE_IN_AIR
                and math.isfinite(state.relative_altitude_m)
                and now - state.global_position_received_monotonic
                <= config.GLOBAL_POSITION_FRESHNESS_S
            ):
                reference = float(state.local_z) + float(state.relative_altitude_m)
                self.state.set_ground_reference_z(reference)
                return reference

        raise FollowManagerError(
            409,
            "ALTITUDE_REFERENCE_UNAVAILABLE",
            "A fresh local ground-height reference is unavailable",
        )

    def _transition_to_air(self, operation_id, operation_type):
        state = self._require_connected()

        if state.vtol_state == config.VTOL_STATE_ROVER:
            if state.landed_state != mavutil.mavlink.MAV_LANDED_STATE_ON_GROUND:
                raise FollowManagerError(
                    409,
                    "ROVER_NOT_LANDED",
                    "Rover must be on the ground before switching to Quad",
                )
            if state.armed:
                self._stage(
                    operation_id,
                    operation_type,
                    "disarming_rover",
                    0.12,
                    "Disarming Rover before shape transition",
                )
                state = self.link.disarm()
            self._stage(
                operation_id,
                operation_type,
                "switching_to_quad",
                0.20,
                "Switching vehicle to Quad",
            )
            state = self.link.transition_shape(config.VTOL_STATE_QUAD)

        elif state.vtol_state != config.VTOL_STATE_QUAD:
            raise FollowManagerError(
                409,
                "UNKNOWN_SHAPE",
                "Vehicle shape is unknown or transitioning",
            )

        self._stage(
            operation_id,
            operation_type,
            "capturing_height_reference",
            0.35,
            "Capturing local ground-height reference",
        )
        state = self._require_connected()
        self._capture_ground_reference(state)

        if state.landed_state == mavutil.mavlink.MAV_LANDED_STATE_IN_AIR:
            self._stage(
                operation_id,
                operation_type,
                "airborne",
                0.95,
                "Quad is already airborne",
            )
            return

        if state.landed_state != mavutil.mavlink.MAV_LANDED_STATE_ON_GROUND:
            raise FollowManagerError(
                409,
                "LAND_STATE_UNKNOWN",
                "Vehicle is not confirmed on the ground",
            )

        height_m = self.state.control_snapshot()["height_m"]
        self._stage(
            operation_id,
            operation_type,
            "arming",
            0.45,
            "Arming Quad",
        )
        self._stage(
            operation_id,
            operation_type,
            "taking_off",
            0.60,
            "Taking off to {:.1f} m".format(height_m),
        )
        self.link.arm_and_takeoff(height_m)

        self._stage(
            operation_id,
            operation_type,
            "air_hold",
            0.95,
            "Takeoff complete; Air HOLD active",
        )

    def _transition_to_ground(self, operation_id, operation_type):
        state = self._require_connected()

        if state.vtol_state == config.VTOL_STATE_QUAD:
            if state.landed_state != mavutil.mavlink.MAV_LANDED_STATE_ON_GROUND:
                self._stage(
                    operation_id,
                    operation_type,
                    "landing",
                    0.25,
                    "Landing Quad",
                )
                state = self.link.land()

            elif state.armed:
                self._stage(
                    operation_id,
                    operation_type,
                    "disarming",
                    0.55,
                    "Disarming on the ground",
                )
                state = self.link.disarm()

            self._stage(
                operation_id,
                operation_type,
                "switching_to_rover",
                0.75,
                "Switching vehicle to Rover",
            )
            self.link.transition_shape(config.VTOL_STATE_ROVER)

        elif state.vtol_state == config.VTOL_STATE_ROVER:
            if state.armed and state.landed_state == mavutil.mavlink.MAV_LANDED_STATE_ON_GROUND:
                self._stage(
                    operation_id,
                    operation_type,
                    "disarming_rover",
                    0.70,
                    "Disarming Rover",
                )
                self.link.disarm()
        else:
            raise FollowManagerError(
                409,
                "UNKNOWN_SHAPE",
                "Vehicle shape is unknown or transitioning",
            )

        self._stage(
            operation_id,
            operation_type,
            "ground_hold",
            0.95,
            "Ground HOLD active",
        )

    def _execute_start(self, operation_id):
        operation_type = "start_follow"
        try:
            self._validate_start_request(operation_id)
            control = self.state.control_snapshot()
            state = self._require_connected()

            if control["desired_domain"] == "ground" and not state.armed:
                self._stage(
                    operation_id,
                    operation_type,
                    "arming_rover",
                    0.15,
                    "Arming Rover",
                )
                self.link.arm()

            self._stage(
                operation_id,
                operation_type,
                "prestreaming",
                0.35,
                "Pre-streaming HOLD setpoints",
            )
            expected_key = self.controller.expected_stream_key(control)
            self.controller.wait_stream_ready(
                expected_key,
                config.FOLLOW_START_TIMEOUT_S,
                self._cancel_start,
            )

            if self._cancel_start.is_set():
                raise FollowManagerError(409, "START_CANCELLED", "Follow start cancelled")
            if not self.state.tracking_is_fresh():
                raise FollowManagerError(409, "TARGET_NOT_FOUND", "Target was lost")

            state = self._require_connected()
            if state.main_mode != config.PX4_MODE_OFFBOARD:
                self._stage(
                    operation_id,
                    operation_type,
                    "entering_offboard",
                    0.70,
                    "Entering Offboard",
                )
                self.link.set_main_mode(config.PX4_MODE_OFFBOARD)

            if self._cancel_start.is_set():
                raise FollowManagerError(409, "START_CANCELLED", "Follow start cancelled")
            if not self.state.tracking_is_fresh():
                raise FollowManagerError(409, "TARGET_NOT_FOUND", "Target was lost")

            self.state.set_follow_state("following")
            self._release_operation(operation_id)
            self.state.set_operation(
                operation_id,
                operation_type,
                "completed",
                1.0,
                "Following started",
            )
        except Exception:
            self.state.force_hold("follow_start_failed")
            raise

    # ------------------------------------------------------------------
    # Watchdogs
    # ------------------------------------------------------------------

    def _monitor_loop(self):
        period = 1.0 / config.FOLLOW_MONITOR_RATE_HZ

        while self.running:
            try:
                if self.state.enforce_control_watchdog():
                    self._cancel_start.set()
                    print("[FollowManager] browser control lease expired; HOLD")

                control = self.state.control_snapshot()
                vehicle = self.state.vehicle_snapshot()

                if control["follow_state"] == "following":
                    if not vehicle["connected"]:
                        self.state.force_hold("px4_disconnected")
                    elif not self.state.tracking_is_fresh():
                        self.state.force_hold("target_lost")
                    elif (
                        control["desired_domain"] == "ground"
                        and vehicle["actual_shape"] != "rover"
                    ):
                        self.state.force_hold("shape_mismatch")
                    elif (
                        control["desired_domain"] == "air"
                        and vehicle["actual_shape"] != "quad"
                    ):
                        self.state.force_hold("shape_mismatch")
                    elif control["desired_domain"] == "air" and (
                        not vehicle["armed"] or vehicle["landed"]
                    ):
                        self.state.force_hold("quad_not_airborne")

            except Exception as exc:
                print("[FollowManager] monitor error: {}".format(exc))

            time.sleep(period)
