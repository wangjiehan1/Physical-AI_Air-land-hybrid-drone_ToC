#!/bin/sh
set -eu

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
cd "$SCRIPT_DIR"

echo "[1/6] Python"
python3 --version

echo "[2/6] dependencies"
python3 -m pip install --upgrade -r requirements.txt

echo "[3/6] syntax"
python3 -m py_compile \
    config.py \
    api_errors.py \
    control_state.py \
    control_api.py \
    follow_manager.py \
    px4_link.py \
    visual_velocity_controller.py \
    gimbal_controller.py \
    main.py \
    control_cli.py \
    listen_mavlink_broadcast.py \
    self_test.py \
    test_control_state.py \
    test_control_api.py \
    test_visual_modes.py \
    test_follow_manager_mock.py \
    tracker_core.py

echo "[4/6] state/API-independent tests"
python3 test_control_state.py

echo "[5/6] API and MAVLink frame tests"
python3 test_control_api.py
python3 test_visual_modes.py
python3 test_follow_manager_mock.py
python3 self_test.py

echo "[6/6] Gimbal v2 API"
python3 - <<'PY'
from pymavlink import mavutil

writer = type(
    "Writer",
    (),
    {"write": lambda self, data: len(data)},
)()
mav = mavutil.mavlink.MAVLink(writer)

if hasattr(mav, "gimbal_manager_set_pitchyaw_send"):
    print("GIMBAL_MANAGER_SET_PITCHYAW: available")
else:
    print(
        "WARNING: message 287 missing. Install a current/common or "
        "generated mini_rover dialect."
    )
PY

chmod +x *.sh main.py control_cli.py listen_mavlink_broadcast.py self_test.py test_control_state.py test_control_api.py test_visual_modes.py test_follow_manager_mock.py
echo "Installation complete."
