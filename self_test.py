#!/usr/bin/env python3
"""Hardware-free MAVLink checks. Run after pymavlink is installed."""

from pymavlink import mavutil

from px4_link import Px4Link, RawMavlinkFramer


class BufferWriter:
    def __init__(self):
        self.data = bytearray()

    def write(self, data):
        self.data.extend(data)
        return len(data)


class CaptureSender:
    def __init__(self):
        self.calls = []

    def set_position_target_local_ned_send(self, *args):
        self.calls.append(args)


def test_framer():
    writer = BufferWriter()
    mav = mavutil.mavlink.MAVLink(
        writer,
        srcSystem=1,
        srcComponent=191,
    )

    mav.heartbeat_send(
        mavutil.mavlink.MAV_TYPE_ONBOARD_CONTROLLER,
        mavutil.mavlink.MAV_AUTOPILOT_INVALID,
        0,
        0,
        mavutil.mavlink.MAV_STATE_ACTIVE,
    )

    raw = bytes(writer.data)
    split = len(raw) // 2
    framer = RawMavlinkFramer()

    assert framer.feed(raw[:split]) == []
    assert framer.feed(raw[split:]) == [raw]


def make_capture_link():
    link = Px4Link()
    sender = CaptureSender()
    link._sender = sender
    link.target_ids = lambda: (1, 1)
    return link, sender


def test_rover_velocity_mask():
    link, sender = make_capture_link()
    link.send_rover_local_velocity(0.3, -0.1)
    args = sender.calls[-1]
    frame = args[3]
    mask = args[4]
    m = mavutil.mavlink

    assert frame == m.MAV_FRAME_LOCAL_NED
    assert mask & m.POSITION_TARGET_TYPEMASK_Z_IGNORE
    assert mask & m.POSITION_TARGET_TYPEMASK_VZ_IGNORE
    assert mask & m.POSITION_TARGET_TYPEMASK_YAW_RATE_IGNORE
    assert not (mask & m.POSITION_TARGET_TYPEMASK_VX_IGNORE)
    assert not (mask & m.POSITION_TARGET_TYPEMASK_VY_IGNORE)


def test_quad_level_mask():
    link, sender = make_capture_link()
    link.send_quad_body_velocity(0.2, 0.0, -0.1, 0.3)
    args = sender.calls[-1]
    frame = args[3]
    mask = args[4]
    m = mavutil.mavlink

    assert frame == m.MAV_FRAME_BODY_NED
    assert mask & m.POSITION_TARGET_TYPEMASK_Z_IGNORE
    assert not (mask & m.POSITION_TARGET_TYPEMASK_VZ_IGNORE)
    assert not (mask & m.POSITION_TARGET_TYPEMASK_YAW_RATE_IGNORE)


def test_quad_fixed_altitude_mask():
    link, sender = make_capture_link()
    link.send_quad_local_altitude_velocity(0.2, 0.1, -2.5, -0.2)
    args = sender.calls[-1]
    frame = args[3]
    mask = args[4]
    m = mavutil.mavlink

    assert frame == m.MAV_FRAME_LOCAL_NED
    assert not (mask & m.POSITION_TARGET_TYPEMASK_Z_IGNORE)
    assert mask & m.POSITION_TARGET_TYPEMASK_VZ_IGNORE
    assert not (mask & m.POSITION_TARGET_TYPEMASK_VX_IGNORE)
    assert not (mask & m.POSITION_TARGET_TYPEMASK_VY_IGNORE)
    assert not (mask & m.POSITION_TARGET_TYPEMASK_YAW_RATE_IGNORE)


def main():
    test_framer()
    test_rover_velocity_mask()
    test_quad_level_mask()
    test_quad_fixed_altitude_mask()
    print("self_test: PASS")


if __name__ == "__main__":
    main()
