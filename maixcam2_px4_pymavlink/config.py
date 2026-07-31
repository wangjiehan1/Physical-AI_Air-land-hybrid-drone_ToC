"""
MaixCAM2 + PX4 MAVLink 项目配置。

首次运行建议：
1. 保持 CONTROL_ENABLED = False，仅验证遥测。
2. 确认能稳定收到 PX4 心跳、姿态、位置和电池数据。
3. 拆除螺旋桨后，再将 CONTROL_ENABLED 攐为 True 测试设定值。
"""

# ---------- 串口 ----------
SERIAL_DEVICE = "/dev/ttyS4"
SERIAL_BAUD = 115200

# MaixCAM2 A21/A22 -> UART4
ENABLE_MAIXCAM2_PINMUX = True
UART_TX_PIN = "A21"
UART_RX_PIN = "A22"
UART_TX_FUNCTION = "UART4_TX"
UART_RX_FUNCTION = "UART4_RX"

# ---------- MAVLink 身份 ----------
SOURCE_SYSTEM_ID = 1
# MAV_COMP_ID_ONBOARD_COMPUTER，常量值 191
SOURCE_COMPONENT_ID = 191

# ---------- 消息频率 ----------
ATTITUDE_RATE_HZ = 20
LOCAL_POSITION_RATE_HZ = 10
GLOBAL_POSITION_RATE_HZ = 5
SYS_STATUS_RATE_HZ = 2
BATTERY_STATUS_RATE_HZ = 1
EXTENDED_SYS_STATE_RATE_HZ = 1

# ---------- 控制安全 ----------
# 默认关闭。开启后，程序会以 CONTROL_RATE_HZ 持续发送机体系速度设定值。
CONTROL_ENABLED = False

CONTROL_RATE_HZ = 20.0
TARGET_TIMEOUT_S = 0.25
PX4_HEARTBEAT_TIMEOUT_S = 2.0

# 没有有效目标时发送零速度，保持 Offboard 设定值流。
SEND_ZERO_WHEN_TARGET_LOST = True

# 初始限幅，单位分别为 m/s 和 rad/s。
MAX_FORWARD_SPEED_MPS = 0.5
MAX_RIGHT_SPEED_MPS = 0.5
MAX_VERTICAL_SPEED_MPS = 0.4
MAX_YAW_RATE_RAD_S = 0.5

# 目标误差到控制量的比例系数。
YAW_KP = 0.5
VERTICAL_KP = 0.4
FORWARD_KP = 0.0
RIGHT_KP = 0.0

# ---------- 日志 ----------
STATUS_PRINT_INTERVAL_S = 1.0
