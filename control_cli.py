#!/usr/bin/env python3
"""Bench-test actions. Stop main.py before using this CLI."""

import argparse
import math
import signal
import time

import config
from px4_link import Px4Link


running = True


def stop_signal(signum, frame):
    del signum, frame
    global running
    running = False


def print_state(state):
    print(
        "connected={} mode={} armed={} shape={} landed={} "
        "local=({:.2f},{:.2f},{:.2f}) yaw={:.2f}".format(
            state.connected,
            state.flight_mode,
            state.armed,
            state.vtol_state,
            state.landed_state,
            state.local_x,
            state.local_y,
            state.local_z,
            state.yaw,
        )
    )


def parse_args():
    parser = argparse.ArgumentParser()
    parser.add_argument("--device", default=config.DEVICE)
    parser.add_argument("--baud", type=int, default=config.BAUD)

    sub = parser.add_subparsers(dest="command", required=True)

    status = sub.add_parser("status")
    status.add_argument("--seconds", type=float, default=10.0)

    sub.add_parser("arm")
    sub.add_parser("disarm")

    takeoff = sub.add_parser("arm-takeoff")
    takeoff.add_argument(
        "--alt",
        type=float,
        default=config.TAKEOFF_ALTITUDE_M,
    )

    sub.add_parser("land")

    mode = sub.add_parser("mode")
    mode.add_argument(
        "name",
        choices=[
            "manual",
            "stabilized",
            "altitude",
            "position",
            "offboard",
        ],
    )

    shape = sub.add_parser("shape")
    shape.add_argument("name", choices=["quad", "rover"])

    rover = sub.add_parser("rover-velocity")
    rover.add_argument("speed", type=float)
    rover.add_argument("yaw_rate", type=float)
    rover.add_argument("--seconds", type=float, default=5.0)

    quad = sub.add_parser("quad-velocity")
    quad.add_argument("vx", type=float)
    quad.add_argument("vy", type=float)
    quad.add_argument("vz", type=float)
    quad.add_argument("yaw_rate", type=float)
    quad.add_argument("--seconds", type=float, default=5.0)

    gimbal = sub.add_parser("gimbal")
    gimbal.add_argument("pitch_deg", type=float)
    gimbal.add_argument("--seconds", type=float, default=3.0)

    return parser.parse_args()


def prestream_and_enter_offboard(link, send_once):
    deadline = time.monotonic() + config.FOLLOW_OFFBOARD_PRESTREAM_S

    while time.monotonic() < deadline:
        send_once()
        time.sleep(1.0 / config.FOLLOW_CONTROL_RATE_HZ)

    link.set_main_mode(config.PX4_MODE_OFFBOARD)


def main():
    signal.signal(signal.SIGINT, stop_signal)
    signal.signal(signal.SIGTERM, stop_signal)

    args = parse_args()
    link = Px4Link(args.device, args.baud)
    link.start()

    try:
        if args.command == "status":
            deadline = time.monotonic() + args.seconds
            while running and time.monotonic() < deadline:
                print_state(link.state_snapshot())
                time.sleep(0.5)
            return 0

        if args.command == "arm":
            print_state(link.arm())
            return 0

        if args.command == "disarm":
            print_state(link.disarm())
            return 0

        if args.command == "arm-takeoff":
            print_state(link.arm_and_takeoff(args.alt))
            return 0

        if args.command == "land":
            print_state(link.land())
            return 0

        if args.command == "mode":
            mode_map = {
                "manual": config.PX4_MODE_MANUAL,
                "stabilized": config.PX4_MODE_STABILIZED,
                "altitude": config.PX4_MODE_ALTITUDE,
                "position": config.PX4_MODE_POSITION,
                "offboard": config.PX4_MODE_OFFBOARD,
            }
            print_state(link.set_main_mode(mode_map[args.name]))
            return 0

        if args.command == "shape":
            target = (
                config.VTOL_STATE_QUAD
                if args.name == "quad"
                else config.VTOL_STATE_ROVER
            )
            print_state(link.transition_shape(target))
            return 0

        if args.command == "rover-velocity":
            state = link.state_snapshot()
            if state.vtol_state != config.VTOL_STATE_ROVER:
                raise RuntimeError("Not in Rover shape")
            if not math.isfinite(state.yaw):
                raise RuntimeError("Yaw is unavailable")

            def send():
                current = link.state_snapshot()
                bearing = (
                    current.yaw
                    + args.yaw_rate
                    * config.ROVER_HEADING_LOOKAHEAD_S
                )
                link.send_rover_local_velocity(
                    args.speed * math.cos(bearing),
                    args.speed * math.sin(bearing),
                )

            prestream_and_enter_offboard(link, send)
            deadline = time.monotonic() + args.seconds

            try:
                while running and time.monotonic() < deadline:
                    send()
                    time.sleep(1.0 / config.FOLLOW_CONTROL_RATE_HZ)
            finally:
                for _ in range(5):
                    link.send_rover_local_velocity(0.0, 0.0)
                    time.sleep(0.05)

            return 0

        if args.command == "quad-velocity":
            state = link.state_snapshot()
            if state.vtol_state != config.VTOL_STATE_QUAD:
                raise RuntimeError("Not in Quad shape")

            def send():
                link.send_quad_body_velocity(
                    args.vx,
                    args.vy,
                    args.vz,
                    args.yaw_rate,
                )

            prestream_and_enter_offboard(link, send)
            deadline = time.monotonic() + args.seconds

            try:
                while running and time.monotonic() < deadline:
                    send()
                    time.sleep(1.0 / config.FOLLOW_CONTROL_RATE_HZ)
            finally:
                for _ in range(5):
                    link.send_quad_body_velocity(0.0, 0.0, 0.0, 0.0)
                    time.sleep(0.05)

            return 0

        if args.command == "gimbal":
            pitch = math.radians(args.pitch_deg)
            link.acquire_gimbal_control()
            deadline = time.monotonic() + args.seconds

            try:
                while running and time.monotonic() < deadline:
                    link.send_gimbal_pitchyaw(pitch, 0.0)
                    time.sleep(1.0 / config.GIMBAL_RATE_HZ)
            finally:
                link.release_gimbal_control()

            return 0

        return 1

    finally:
        link.stop()


if __name__ == "__main__":
    raise SystemExit(main())
