#!/usr/bin/env python3
"""Ground-computer diagnostic listener for UDP 14550."""

import argparse
from pymavlink import mavutil


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=14550)
    args = parser.parse_args()

    link = mavutil.mavlink_connection(
        "udpin:0.0.0.0:{}".format(args.port),
        source_system=250,
    )

    print("Listening on UDP {}...".format(args.port))

    while True:
        message = link.recv_match(blocking=True, timeout=5)
        if message is None:
            print("No packet in 5 seconds")
            continue

        print(
            "{} sys={} comp={}".format(
                message.get_type(),
                message.get_srcSystem(),
                message.get_srcComponent(),
            )
        )


if __name__ == "__main__":
    main()
