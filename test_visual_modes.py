#!/usr/bin/env python3
"""Hardware-free math checks for Ground, level and fixed-altitude modes."""

import math
from types import SimpleNamespace

from control_state import SharedControlState
from visual_velocity_controller import VisualTarget, VisualVelocityController


class FakeLink:
    pass


def main():
    shared = SharedControlState()
    controller = VisualVelocityController(FakeLink(), shared)

    control = shared.control_snapshot()
    target = VisualTarget(
        present=True,
        confidence=0.9,
        center_x_norm=0.30,
        center_y_norm=0.35,
        height_ratio=0.30,
        target_id=1,
        updated_monotonic=1.0,
    )
    rover_state = SimpleNamespace(yaw=0.0)
    rover = controller._compute_rover(target, rover_state, control, 0.05)
    assert rover.speed_mps > 0
    assert rover.yaw_rate_request_rad_s < 0
    assert math.isclose(math.hypot(rover.vx, rover.vy), rover.speed_mps)

    shared.set_desired_domain("air")
    control = shared.control_snapshot()
    level = controller._compute_quad_level(target, control)
    assert level.vx > 0
    assert level.yaw_rate_sent_rad_s < 0
    # Person is above the target point, so NED vz is negative (ascend).
    assert level.vz < 0

    shared.set_ground_reference_z(0.0)
    shared.patch_follow_config(
        {"air_mode": "fixed_altitude", "height_m": 2.5}
    )
    control = shared.control_snapshot()
    vehicle = {"height_m": 2.5}
    quad_state = SimpleNamespace(yaw=0.0)
    fixed = controller._compute_quad_fixed_altitude(
        target,
        quad_state,
        control,
        vehicle,
        0.05,
        True,
    )
    assert fixed.vx > 0
    assert fixed.yaw_rate_sent_rad_s < 0
    assert math.isclose(fixed.z_target, -2.5, abs_tol=0.01)
    assert fixed.vz == 0.0

    print("test_visual_modes: PASS")


if __name__ == "__main__":
    main()
