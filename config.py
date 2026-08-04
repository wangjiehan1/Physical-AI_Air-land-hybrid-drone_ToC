"""MaixCAM2 + modified Mini Quad/Rover PX4 V3.2 configuration."""

import math

# ---------------------------------------------------------------------------
# PX4 link
# ---------------------------------------------------------------------------
DEVICE = "/dev/ttyS4"
BAUD = 921600

ENABLE_MAIXCAM2_PINMUX = True
UART_TX_PIN = "A21"
UART_RX_PIN = "A22"
UART_TX_FUNCTION = "UART4_TX"
UART_RX_FUNCTION = "UART4_RX"

SOURCE_SYSTEM_ID = 1
SOURCE_COMPONENT_ID = 191
MAVLINK_DIALECT = "common"

CONNECT_TIMEOUT_S = 12.0
HEARTBEAT_TIMEOUT_S = 3.0
RECONNECT_INTERVAL_S = 2.0

ATTITUDE_RATE_HZ = 20
LOCAL_POSITION_RATE_HZ = 20
GLOBAL_POSITION_RATE_HZ = 5
SYS_STATUS_RATE_HZ = 2
BATTERY_STATUS_RATE_HZ = 1
EXTENDED_SYS_STATE_RATE_HZ = 5

PX4_MODE_MANUAL = 1
PX4_MODE_ALTITUDE = 2
PX4_MODE_POSITION = 3
PX4_MODE_AUTO = 4
PX4_MODE_ACRO = 5
PX4_MODE_OFFBOARD = 6
PX4_MODE_STABILIZED = 7

VTOL_STATE_QUAD = 3
VTOL_STATE_ROVER = 4

# ---------------------------------------------------------------------------
# QGroundControl UDP bridge
# ---------------------------------------------------------------------------
GCS_UDP_ENABLED = True
# A concrete QGC IP is faster and more reliable than Wi-Fi broadcast.
GCS_BROADCAST_ADDRESS = "255.255.255.255"
GCS_BROADCAST_PORT = 14550
GCS_LISTEN_ADDRESS = "0.0.0.0"
GCS_LISTEN_PORT = 14551
GCS_FORWARD_TO_PX4 = True
GCS_ALLOWED_SOURCE_IPS = []
GCS_LOG_INTERVAL_S = 10.0

# ---------------------------------------------------------------------------
# Vision and MJPEG
# ---------------------------------------------------------------------------
MODEL_PATH = "/root/models/yolo11n.mud"
PERSON_CLASS_ID = 0
DET_CONF_TH = 0.30
DET_IOU_TH = 0.45

DISPLAY_ENABLED = True
MJPEG_ENABLED = True
MJPEG_STREAM_EVERY_N = 1
STREAM_PORT = 8000
REPORT_EVERY_S = 0.5
FPS_WINDOW_S = 2.0

# ---------------------------------------------------------------------------
# Web control API
# ---------------------------------------------------------------------------
CONTROL_API_ENABLED = True
CONTROL_PORT = 8080
CONTROL_MAX_BODY_BYTES = 2048
CONTROL_LEASE_TIMEOUT_S = 2.0
CONTROL_HEARTBEAT_PERIOD_S = 0.5
CONTROL_STATE_POLL_PERIOD_S = 0.5

DEFAULT_DOMAIN = "ground"
DEFAULT_AIR_MODE = "gimbal_level"
DEFAULT_FOLLOW_STATE = "hold"

HEIGHT_MIN_M = 0.5
HEIGHT_MAX_M = 5.0
HEIGHT_STEP_M = 0.1
DEFAULT_AIR_HEIGHT_M = 1.5
AIR_HEIGHT_SLEW_MPS = 0.50

TARGET_POINT_X_NORM = 0.50
TARGET_POINT_Y_NORM = 0.55

FOLLOW_TARGET_MIN_CONFIDENCE = 0.45
FOLLOW_TARGET_TIMEOUT_S = 0.30
FOLLOW_START_TIMEOUT_S = 10.0
FOLLOW_OFFBOARD_PRESTREAM_S = 1.2
FOLLOW_CONTROL_RATE_HZ = 20.0
FOLLOW_MONITOR_RATE_HZ = 10.0

# ---------------------------------------------------------------------------
# Rover visual control
# ---------------------------------------------------------------------------
# Rover consumes local-NED vx/vy. A business yaw-rate request is converted
# into a heading offset and then into the NED velocity vector.
ROVER_SPEED_KP_MPS = 2.0
ROVER_YAW_RATE_KP_RAD_S = 1.8
ROVER_SPEED_DEADBAND = 0.04
ROVER_YAW_DEADBAND = 0.04
ROVER_MAX_SPEED_MPS = 0.8
ROVER_MAX_YAW_RATE_RAD_S = 0.8
ROVER_ALLOW_REVERSE = False
ROVER_HEADING_LOOKAHEAD_S = 0.75
ROVER_MAX_HEADING_OFFSET_RAD = 0.65
ROVER_MIN_TURN_SPEED_MPS = 0.12
ROVER_SPEED_SLEW_MPS2 = 1.0
ROVER_YAW_RATE_SLEW_RAD_S2 = 1.8
ROVER_YAW_FRESHNESS_S = 0.5

# ---------------------------------------------------------------------------
# Quad visual control
# ---------------------------------------------------------------------------
# Bounding-box height is the distance proxy.
QUAD_DESIRED_HEIGHT_RATIO = 0.42
QUAD_FORWARD_KP_MPS = 2.0
QUAD_LATERAL_KP_MPS = 0.0
QUAD_VERTICAL_KP_MPS = 1.2
QUAD_YAW_RATE_KP_RAD_S = 1.5

QUAD_FORWARD_DEADBAND = 0.04
QUAD_VERTICAL_DEADBAND = 0.04
QUAD_YAW_DEADBAND = 0.04

QUAD_MAX_FORWARD_MPS = 1.0
QUAD_MAX_LATERAL_MPS = 0.5
QUAD_MAX_VERTICAL_MPS = 0.5
QUAD_MAX_YAW_RATE_RAD_S = 0.7
QUAD_ALLOW_REVERSE = False
QUAD_YAW_FRESHNESS_S = 0.5

# ---------------------------------------------------------------------------
# Quad takeoff and landing
# ---------------------------------------------------------------------------
TAKEOFF_ALTITUDE_M = DEFAULT_AIR_HEIGHT_M
TAKEOFF_TIMEOUT_S = 30.0
TAKEOFF_ALTITUDE_TOLERANCE_M = 0.30
TAKEOFF_REQUIRE_LOCAL_Z = True
LOCAL_POSITION_FRESHNESS_S = 1.0
GLOBAL_POSITION_FRESHNESS_S = 1.0
TAKEOFF_REQUIRE_GLOBAL_AMSL = True
TAKEOFF_DISARM_ON_FAILURE = True

LAND_TIMEOUT_S = 45.0
LAND_DISARM_TIMEOUT_S = 8.0
LAND_DISARM_AFTER_TOUCHDOWN = True

# ---------------------------------------------------------------------------
# Gimbal v2 / MAIN5
# ---------------------------------------------------------------------------
GIMBAL_ENABLED = True
GIMBAL_RATE_HZ = 20.0

# Physical pitch used for a camera that is optically horizontal.
GIMBAL_LEVEL_PITCH_RAD = 0.0
GIMBAL_SAFE_PITCH_RAD = 0.0
GIMBAL_MIN_PITCH_RAD = -math.pi / 4
GIMBAL_MAX_PITCH_RAD = math.pi / 4

GIMBAL_VISUAL_PITCH_KP = 0.70
GIMBAL_VISUAL_PITCH_SIGN = -1.0
GIMBAL_TARGET_TIMEOUT_S = 0.30
GIMBAL_TARGET_MIN_CONFIDENCE = 0.45
GIMBAL_FLAGS = 0
GIMBAL_DEVICE_ID = 0
