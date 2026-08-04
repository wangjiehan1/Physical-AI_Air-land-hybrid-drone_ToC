#!/usr/bin/env python3
"""Hardware-free state-machine test using a tiny MAVLink constant stub."""

import math
import sys
import time
import types
from dataclasses import dataclass

# follow_manager only needs these MAVLink landed-state constants.
mavlink = types.SimpleNamespace(
    MAV_LANDED_STATE_ON_GROUND=1,
    MAV_LANDED_STATE_IN_AIR=2,
)
sys.modules["pymavlink"] = types.SimpleNamespace(
    mavutil=types.SimpleNamespace(mavlink=mavlink)
)

import config  # noqa: E402
from control_state import SharedControlState  # noqa: E402
from follow_manager import FollowManager  # noqa: E402


@dataclass
class FakePx4State:
    connected: bool = True
    target_system: int = 1
    target_component: int = 1
    armed: bool = False
    custom_mode: int = 0
    main_mode: int = config.PX4_MODE_STABILIZED
    flight_mode: str = "STABILIZED"
    vtol_state: int = config.VTOL_STATE_ROVER
    landed_state: int = 1
    local_x: float = 0.0
    local_y: float = 0.0
    local_z: float = 0.0
    local_vx: float = 0.0
    local_vy: float = 0.0
    local_vz: float = 0.0
    local_position_received_monotonic: float = 0.0
    roll: float = 0.0
    pitch: float = 0.0
    yaw: float = 0.0
    attitude_received_monotonic: float = 0.0
    latitude_deg: float = 0.0
    longitude_deg: float = 0.0
    global_altitude_amsl_m: float = 100.0
    relative_altitude_m: float = 0.0
    global_position_received_monotonic: float = 0.0
    voltage_v: float = 15.0
    current_a: float = 0.0
    battery_percent: int = 80
    last_heartbeat_monotonic: float = 0.0
    gcs_bridge_active: bool = True
    gcs_tx_packets: int = 1
    gcs_rx_packets: int = 1
    gcs_last_source: str = ""


class FakeLink:
    def __init__(self, shared):
        self.shared = shared
        self.state = FakePx4State()
        self._fresh()

    def _fresh(self):
        now = time.monotonic()
        self.state.local_position_received_monotonic = now
        self.state.global_position_received_monotonic = now
        self.state.attitude_received_monotonic = now
        self.state.last_heartbeat_monotonic = now
        self.shared.publish_vehicle(self.state)

    def state_snapshot(self):
        self._fresh()
        return self.state

    def transition_shape(self, shape):
        self.state.vtol_state = shape
        self._fresh()
        return self.state

    def arm(self):
        self.state.armed = True
        self._fresh()
        return self.state

    def disarm(self):
        self.state.armed = False
        self._fresh()
        return self.state

    def arm_and_takeoff(self, altitude):
        self.state.armed = True
        self.state.landed_state = 2
        self.state.local_z = -float(altitude)
        self.state.relative_altitude_m = float(altitude)
        self.state.flight_mode = "AUTO_TAKEOFF"
        self._fresh()
        return self.state

    def land(self):
        self.state.landed_state = 1
        self.state.local_z = 0.0
        self.state.relative_altitude_m = 0.0
        self.state.armed = False
        self.state.flight_mode = "AUTO_LAND"
        self._fresh()
        return self.state

    def set_main_mode(self, mode):
        self.state.main_mode = mode
        self.state.flight_mode = "OFFBOARD" if mode == config.PX4_MODE_OFFBOARD else str(mode)
        self._fresh()
        return self.state


class FakeController:
    def __init__(self, shared):
        self.shared = shared

    def expected_stream_key(self, control=None):
        control = self.shared.control_snapshot() if control is None else control
        if control["desired_domain"] == "ground":
            return "ground"
        return "air:" + control["air_mode"]

    def wait_stream_ready(self, expected_key, timeout_s, cancel_event=None):
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("cancelled")
        return {"key": expected_key, "ready": True, "continuous_s": 2.0}


def wait_until(predicate, timeout=2.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError("timeout")


def publish_target(shared):
    shared.publish_tracking(
        present=True,
        target_id=1,
        confidence=0.9,
        tracker_state="TRACK",
        center_x_norm=0.5,
        center_y_norm=0.55,
        bbox_height_ratio=0.4,
        fps=20.0,
    )


def main():
    shared = SharedControlState()
    link = FakeLink(shared)
    controller = FakeController(shared)
    manager = FollowManager(link, controller, shared)
    manager.start()

    try:
        publish_target(shared)
        manager.request_domain("air")
        wait_until(lambda: shared.to_dict()["operation"]["stage"] == "completed")
        assert shared.to_dict()["vehicle"]["actual_shape"] == "quad"
        assert shared.to_dict()["vehicle"]["landed"] is False
        assert shared.control_snapshot()["follow_state"] == "hold"

        publish_target(shared)
        manager.request_start_follow()
        wait_until(lambda: shared.control_snapshot()["follow_state"] == "following")
        assert link.state.main_mode == config.PX4_MODE_OFFBOARD

        manager.request_hold()
        assert shared.control_snapshot()["follow_state"] == "hold"

        manager.request_domain("ground")
        wait_until(lambda: shared.to_dict()["operation"]["stage"] == "completed")
        assert shared.to_dict()["vehicle"]["actual_shape"] == "rover"
        assert link.state.armed is False
        print("test_follow_manager_mock: PASS")
    finally:
        manager.stop()


if __name__ == "__main__":
    main()
