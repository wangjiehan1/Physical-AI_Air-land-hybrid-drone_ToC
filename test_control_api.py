#!/usr/bin/env python3
"""Laptop-safe smoke test for the JSON API and control lease."""

import json
import urllib.request

from control_api import start_control_server
from control_state import SharedControlState


class FakeManager:
    def __init__(self, state):
        self.state = state

    def patch_config(self, patch):
        return self.state.patch_follow_config(patch)

    def request_domain(self, domain):
        self.state.set_desired_domain(domain)
        return {"accepted": True, "operation_id": "fake"}

    def request_start_follow(self):
        self.state.set_follow_state("starting")
        return {"accepted": True, "follow_state": "starting"}

    def request_hold(self, reason="operator_hold"):
        self.state.force_hold(reason)
        return {"accepted": True, "follow_state": "hold"}


def request_text(url):
    with urllib.request.urlopen(url, timeout=2) as response:
        return response.status, response.read().decode("utf-8")


def request(url, method="GET", body=None, token=None):
    data = None if body is None else json.dumps(body).encode()
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-Control-Token"] = token
    req = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers=headers,
    )
    with urllib.request.urlopen(req, timeout=2) as response:
        return response.status, json.loads(response.read())


def main():
    state = SharedControlState()
    server = start_control_server(FakeManager(state), state, port=0)
    base = "http://127.0.0.1:{}".format(server.server_port)

    try:
        status, page = request_text(base + "/")
        assert status == 200
        assert "定高跟随" in page
        assert "/api/v1/follow/start" in page

        status, caps = request(base + "/api/v1/capabilities")
        assert status == 200
        assert "fixed_altitude" in caps["air_modes"]

        status, lease = request(
            base + "/api/v1/control/acquire",
            method="POST",
            body={"client_id": "test"},
        )
        token = lease["control_token"]
        assert status == 200 and token

        status, result = request(
            base + "/api/v1/follow/config",
            method="PATCH",
            body={"height_m": 2.2},
            token=token,
        )
        assert status == 200
        assert result["applied"]["height_m"] == 2.2

        status, result = request(
            base + "/api/v1/control/heartbeat",
            method="POST",
            body={},
            token=token,
        )
        assert result["accepted"]

        status, snapshot = request(base + "/api/v1/state")
        assert snapshot["control"]["height_m"] == 2.2
        print("test_control_api: PASS")
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()
