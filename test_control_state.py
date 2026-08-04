#!/usr/bin/env python3
"""Hardware-free tests for the shared web control state."""

import math
import time
from types import SimpleNamespace

import config
from control_state import SharedControlState, StateValidationError


def dummy_px4(**overrides):
    values = dict(
        connected=True,
        vtol_state=config.VTOL_STATE_ROVER,
        armed=False,
        landed_state=1,
        flight_mode="STABILIZED",
        main_mode=config.PX4_MODE_STABILIZED,
        local_z=0.2,
        relative_altitude_m=0.0,
        yaw=0.3,
        battery_percent=80,
        voltage_v=15.4,
        gcs_tx_packets=10,
        gcs_rx_packets=2,
    )
    values.update(overrides)
    return SimpleNamespace(**values)


def main():
    state = SharedControlState()
    state.publish_vehicle(dummy_px4())

    lease = state.acquire_control("test-browser")
    token = lease["control_token"]
    assert token
    assert state.heartbeat(token)["accepted"]

    applied = state.patch_follow_config(
        {
            "target_point": {"x": 0.35, "y": 0.62},
            "height_m": 2.4,
        }
    )
    assert applied["height_m"] == 2.4
    assert applied["target_point"]["x"] == 0.35

    state.set_follow_state("following")
    state.patch_follow_config({"air_mode": "fixed_altitude"})
    assert state.control_snapshot()["follow_state"] == "hold"

    try:
        state.patch_follow_config({"height_m": True})
    except StateValidationError:
        pass
    else:
        raise AssertionError("bool height must be rejected")

    state.publish_tracking(
        present=True,
        target_id=1,
        confidence=0.9,
        tracker_state="TRACK",
        center_x_norm=0.40,
        center_y_norm=0.60,
        bbox_height_ratio=0.4,
        fps=20.0,
    )
    assert state.tracking_is_fresh()

    state.set_follow_state("following")
    state._lease_last_contact = time.monotonic() - (
        config.CONTROL_LEASE_TIMEOUT_S + 0.1
    )
    assert state.enforce_control_watchdog()
    assert state.control_snapshot()["follow_state"] == "hold"

    output = state.to_dict()
    assert output["vehicle"]["actual_shape"] == "rover"
    assert math.isclose(output["control"]["height_m"], config.HEIGHT_MIN_M)
    print("test_control_state: PASS")


if __name__ == "__main__":
    main()
