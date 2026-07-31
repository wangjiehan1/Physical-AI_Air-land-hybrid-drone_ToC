"""MaixCAM2 与 PX4 的 pymavlink 通信管理器。"""

from __future__ import annotations

import os

# 必须在导入 pymavlink 前设置。
os.environ.setdefault("MAVLINK20", "1")
os.environ.setdefault("MAVLINK_DIALECT", "common")

from dataclasses import dataclass, replace
import threading
import time
from typing import Optional

from pymavlink import mavutil

import config
from target_control import BodyVelocitySetpoint


@dataclass
class Px4State:
    connected: bool = False
    armed: bool = False
    flight_mode: str = "UNKNOWN"

    roll: float = 0.0
    pitch: float = 0.0
    yaw: float = 0.0

    local_x: float = 0.0
    local_y: float = 0.0
    local_z: float = 0.0
    vx: float = 0.0
    vy: float = 0.0
    vz: float = 0.0

    latitude_deg: float = 0.0
    longitude_deg: float = 0.0
    relative_altitude_m: float = 0.0

    voltage_v: float = 0.0
    current_a: float = 0.0
    battery_percent: int = -1

    landed_state: int = 0
    last_heartbeat_monotonic: float = 0.0


class Px4Mavlink:
    def __init__(
        self,
        device: str = config.SERIAL_DEVICE,
        baud: int = config.SERIAL_BAUD,
    ) -> None:
        self.device = device
        self.baud = baud

        self.master = None
        self.running = False
        self._rx_thread: Optional[threading.Thread] = None

        self._tx_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._state = Px4State()

        self._start_monotonic = time.monotonic()
        self._rates_requested = False

    def configure_maixcam2_uart_pins(self) -> None:
        if not config.ENABLE_MAIXCAM2_PINMUX:
            return

        try:
            from maix import err, pinmap
        except ImportError as exc:
            raise RuntimeError(
                "未找到 MaixPy 的 maix 模块。"
                "请在 MaixCAM2 官方系统环境中运行，"
                "或把 ENABLE_MAIXCAM2_PINMUX 改为 False。"
            ) from exc

        err.check_raise(
            pinmap.set_pin_function(
                config.UART_TX_PIN,
                config.UART_TX_FUNCTION,
            ),
            f"配置 {config.UART_TX_PIN} 为 "
            f"{config.UART_TX_FUNCTION} 失败",
        )
        err.check_raise(
            pinmap.set_pin_function(
                config.UART_RX_PIN,
                config.UART_RX_FUNCTION,
            ),
            f"配置 {config.UART_RX_PIN} 为 "
            f"{config.UART_RX_FUNCTION} 失败",
        )

    def connect(self, heartbeat_timeout_s: float = 15.0) -> None:
        self.configure_maixcam2_uart_pins()

        self.master = mavutil.mavlink_connection(
            self.device,
            baud=self.baud,
            source_system=config.SOURCE_SYSTEM_ID,
            source_component=config.SOURCE_COMPONENT_ID,
            dialect="common",
            autoreconnect=True,
        )

        print(
            f"[MAVLink] 等待 PX4 心跳："
            f"{self.device} @ {self.baud}"
        )

        deadline = time.monotonic() + heartbeat_timeout_s

        while time.monotonic() < deadline:
            message = self.master.recv_match(
                type="HEARTBEAT",
                blocking=True,
                timeout=1.0,
            )
            if message is None:
                continue

            # 忽略其他机载组件和 GCS 心跳，只接受飞控心跳。
            if (
                message.autopilot
                == mavutil.mavlink.MAV_AUTOPILOT_INVALID
            ):
                continue

            self.master.target_system = message.get_srcSystem()
            self.master.target_component = message.get_srcComponent()
            self._handle_message(message)

            print(
                "[MAVLink] 已连接 PX4："
                f"system={self.master.target_system}, "
                f"component={self.master.target_component}"
            )
            return

        self.close()
        raise TimeoutError(
            "规定时间内未收到 PX4 飞控心跳。"
            "请检查 TX/RX 是否交叉、是否共地、"
            "TELEM2 参数和两端波特率。"
        )

    def start(self) -> None:
        if self.running:
            return
        if self.master is None:
            raise RuntimeError("必须先调用 connect()")

        self.running = True
        self._rx_thread = threading.Thread(
            target=self._receive_loop,
            name="mavlink-rx",
            daemon=True,
        )
        self._rx_thread.start()

        self.request_default_message_rates()

    def stop(self) -> None:
        self.running = False
        if self._rx_thread is not None:
            self._rx_thread.join(timeout=2.0)
        self.close()

    def close(self) -> None:
        if self.master is not None:
            try:
                self.master.close()
            finally:
                self.master = None

    def state_snapshot(self) -> Px4State:
        with self._state_lock:
            state = replace(self._state)

        if (
            state.last_heartbeat_monotonic > 0.0
            and time.monotonic() - state.last_heartbeat_monotonic
            > config.PX4_HEARTBEAT_TIMEOUT_S
        ):
            state.connected = False

        return state

    def _boot_time_ms(self) -> int:
        return int(
            (time.monotonic() - self._start_monotonic) * 1000
        ) & 0xFFFFFFFF

    def send_heartbeat(self) -> None:
        if self.master is None:
            return

        with self._tx_lock:
            self.master.mav.heartbeat_send(
                mavutil.mavlink.MAV_TYPE_ONBOARD_CONTROLLER,
                mavutil.mavlink.MAV_AUTOPILOT_INVALID,
                0,
                0,
                mavutil.mavlink.MAV_STATE_ACTIVE,
            )

    def request_message_rate(
        self,
        message_id: int,
        frequency_hz: float,
    ) -> None:
        if self.master is None or frequency_hz <= 0:
            return

        interval_us = int(1_000_000 / frequency_hz)

        with self._tx_lock:
            self.master.mav.command_long_send(
                self.master.target_system,
                self.master.target_component,
                mavutil.mavlink.MAV_CMD_SET_MESSAGE_INTERVAL,
                0,
                message_id,
                interval_us,
                0,
                0,
                0,
                0,
                0,
            )

    def request_default_message_rates(self) -> None:
        if self._rates_requested:
            return

        requests = (
            (
                mavutil.mavlink.MAVLINK_MSG_ID_ATTITUDE,
                config.ATTITUDE_RATE_HZ,
            ),
            (
                mavutil.mavlink.MAVLINK_MSG_ID_LOCAL_POSITION_NED,
                config.LOCAL_POSITION_RATE_HZ,
            ),
            (
                mavutil.mavlink.MAVLINK_MSG_ID_GLOBAL_POSITION_INT,
                config.GLOBAL_POSITION_RATE_HZ,
            ),
            (
                mavutil.mavlink.MAVLINK_MSG_ID_SYS_STATUS,
                config.SYS_STATUS_RATE_HZ,
            ),
            (
                mavutil.mavlink.MAVLINK_MSG_ID_BATTERY_STATUS,
                config.BATTERY_STATUS_RATE_HZ,
            ),
            (
                mavutil.mavlink.MAVLINK_MSG_ID_EXTENDED_SYS_STATE,
                config.EXTENDED_SYS_STATE_RATE_HZ,
            ),
        )

        for message_id, frequency_hz in requests:
            self.request_message_rate(message_id, frequency_hz)
            time.sleep(0.03)

        self._rates_requested = True

    def send_body_velocity(
        self,
        setpoint: BodyVelocitySetpoint,
    ) -> None:
        """
        发送 MAV_FRAME_BODY_NED 速度 + 偏航角速度设定值。

        vx：向前为正，m/s
        vy：向右为正，m/s
        vz：向下为正，m/s
        yaw_rate：rad/s
        """
        if self.master is None:
            return

        # 忽略 x/y/z、ax/ay/az、yaw；
        # 使用 vx/vy/vz 和 yaw_rate。
        type_mask = (
            mavutil.mavlink.POSITION_TARGET_TYPEMASK_X_IGNORE
            | mavutil.mavlink.POSITION_TARGET_TYPEMASK_Y_IGNORE
            | mavutil.mavlink.POSITION_TARGET_TYPEMASK_Z_IGNORE
            | mavutil.mavlink.POSITION_TARGET_TYPEMASK_AX_IGNORE
            | mavutil.mavlink.POSITION_TARGET_TYPEMASK_AY_IGNORE
            | mavutil.mavlink.POSITION_TARGET_TYPEMASK_AZ_IGNORE
            | mavutil.mavlink.POSITION_TARGET_TYPEMASK_YAW_IGNORE
        )

        with self._tx_lock:
            self.master.mav.set_position_target_local_ned_send(
                self._boot_time_ms(),
                self.master.target_system,
                self.master.target_component,
                mavutil.mavlink.MAV_FRAME_BODY_NED,
                type_mask,
                0.0,
                0.0,
                0.0,
                float(setpoint.vx),
                float(setpoint.vy),
                float(setpoint.vz),
                0.0,
                0.0,
                0.0,
                0.0,
                float(setpoint.yaw_rate),
            )

    def _receive_loop(self) -> None:
        next_heartbeat = time.monotonic()

        while self.running:
            now = time.monotonic()

            if now >= next_heartbeat:
                self.send_heartbeat()
                next_heartbeat = now + 1.0

            try:
                message = self.master.recv_match(
                    blocking=True,
                    timeout=0.05,
                )
            except Exception as exc:
                print(f"[MAVLink] 接收异常：{exc}")
                time.sleep(0.2)
                continue

            if message is not None:
                self._handle_message(message)

    def _handle_message(self, message) -> None:
        message_type = message.get_type()

        if message_type == "BAD_DATA":
            return

        with self._state_lock:
            state = self._state

            if message_type == "HEARTBEAT":
                if (
                    message.autopilot
                    == mavutil.mavlink.MAV_AUTOPILOT_INVALID
                ):
                    return

                state.connected = True
                state.last_heartbeat_monotonic = time.monotonic()
                state.armed = bool(
                    message.base_mode
                    & mavutil.mavlink.MAV_MODE_FLAG_SAFETY_ARMED
                )
                state.flight_mode = mavutil.mode_string_v10(message)

            elif message_type == "ATTITUDE":
                state.roll = message.roll
                state.pitch = message.pitch
                state.yaw = message.yaw

            elif message_type == "LOCAL_POSITION_NED":
                state.local_x = message.x
                state.local_y = message.y
                state.local_z = message.z
                state.vx = message.vx
                state.vy = message.vy
                state.vz = message.vz

            elif message_type == "GLOBAL_POSITION_INT":
                state.latitude_deg = message.lat / 1e7
                state.longitude_deg = message.lon / 1e7
                state.relative_altitude_m = message.relative_alt / 1000.0

            elif message_type == "SYS_STATUS":
                if message.voltage_battery != 0xFFFF:
                    state.voltage_v = message.voltage_battery / 1000.0
                if message.current_battery != -1:
                    state.current_a = message.current_battery / 100.0
                state.battery_percent = message.battery_remaining

            elif message_type == "BATTERY_STATUS":
                if message.battery_remaining != -1:
                    state.battery_percent = message.battery_remaining

            elif message_type == "EXTENDED_SYS_STATE":
                state.landed_state = message.landed_state

        if message_type == "COMMAND_ACK":
            print(
                "[MAVLink] COMMAND_ACK："
                f"command={message.command}, result={message.result}"
            )

        elif message_type == "STATUSTEXT":
            text = message.text
            if isinstance(text, bytes):
                text = text.decode("utf-8", errors="ignore")
            print(f"[PX4] {text}")
