"""PX4 MAVLink link, velocity setpoints, actions, gimbal and QGC UDP bridge."""

from __future__ import annotations

import math
import os
import socket
import threading
import time
import traceback
from collections import deque
from dataclasses import dataclass, replace

import config

os.environ.setdefault("MAVLINK20", "1")
os.environ.setdefault("MAVLINK_DIALECT", config.MAVLINK_DIALECT)

import serial
from pymavlink import mavutil


class RawMavlinkFramer:
    MAVLINK1_STX = 0xFE
    MAVLINK2_STX = 0xFD
    MAVLINK2_SIGNED_FLAG = 0x01

    def __init__(self):
        self._buffer = bytearray()

    def feed(self, data):
        if data:
            self._buffer.extend(data)

        frames = []

        while True:
            start_index = -1
            for index, value in enumerate(self._buffer):
                if value in (self.MAVLINK1_STX, self.MAVLINK2_STX):
                    start_index = index
                    break

            if start_index < 0:
                self._buffer.clear()
                break

            if start_index:
                del self._buffer[:start_index]

            if len(self._buffer) < 2:
                break

            stx = self._buffer[0]
            payload_length = self._buffer[1]

            if stx == self.MAVLINK1_STX:
                frame_length = payload_length + 8
            else:
                if len(self._buffer) < 3:
                    break
                signature_length = (
                    13
                    if self._buffer[2] & self.MAVLINK2_SIGNED_FLAG
                    else 0
                )
                frame_length = payload_length + 12 + signature_length

            if len(self._buffer) < frame_length:
                break

            frames.append(bytes(self._buffer[:frame_length]))
            del self._buffer[:frame_length]

        return frames


@dataclass
class CommandAck:
    received_monotonic: float
    command: int
    result: int
    progress: int = 0
    result_param2: int = 0


@dataclass
class Px4State:
    connected: bool = False
    target_system: int = 0
    target_component: int = 0

    armed: bool = False
    custom_mode: int = 0
    main_mode: int = 0
    flight_mode: str = "UNKNOWN"

    vtol_state: int = 0
    landed_state: int = 0

    local_x: float = math.nan
    local_y: float = math.nan
    local_z: float = math.nan
    local_vx: float = math.nan
    local_vy: float = math.nan
    local_vz: float = math.nan
    local_position_received_monotonic: float = 0.0

    roll: float = math.nan
    pitch: float = math.nan
    yaw: float = math.nan
    attitude_received_monotonic: float = 0.0

    latitude_deg: float = math.nan
    longitude_deg: float = math.nan
    global_altitude_amsl_m: float = math.nan
    relative_altitude_m: float = math.nan
    global_position_received_monotonic: float = 0.0

    voltage_v: float = math.nan
    current_a: float = math.nan
    battery_percent: int = -1

    last_heartbeat_monotonic: float = 0.0

    gcs_bridge_active: bool = False
    gcs_tx_packets: int = 0
    gcs_rx_packets: int = 0
    gcs_last_source: str = ""


def _safe_int(value, default=0):
    """Convert optional MAVLink extension fields without int(None) crashes."""
    if value is None:
        return int(default)

    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return int(default)


class Px4Link:
    def __init__(self, device=config.DEVICE, baud=config.BAUD):
        self.device = str(device)
        self.baud = int(baud)

        self.running = False
        self._serial = None
        self._parser = None
        self._sender = None

        self._serial_thread = None
        self._heartbeat_thread = None
        self._rate_thread = None
        self._gcs_thread = None

        self._serial_write_lock = threading.Lock()
        self._mav_send_lock = threading.Lock()

        self._state_condition = threading.Condition()
        self._state = Px4State()

        self._ack_condition = threading.Condition()
        self._acks = deque(maxlen=100)

        self._rates_requested_for = None
        self._raw_framer = RawMavlinkFramer()

        self._gcs_socket = None
        self._last_gcs_log = 0.0
        self._last_gcs_source_logged = ""

        self._pins_configured = False

    def write(self, data):
        return self._write_serial(data, mirror_to_gcs=True)

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def configure_uart_pins(self):
        if (
            not config.ENABLE_MAIXCAM2_PINMUX
            or self._pins_configured
            or not self.device.startswith("/dev/ttyS")
        ):
            return

        from maix import err, pinmap

        err.check_raise(
            pinmap.set_pin_function(
                config.UART_TX_PIN,
                config.UART_TX_FUNCTION,
            ),
            "Failed to configure UART TX pin",
        )
        err.check_raise(
            pinmap.set_pin_function(
                config.UART_RX_PIN,
                config.UART_RX_FUNCTION,
            ),
            "Failed to configure UART RX pin",
        )
        self._pins_configured = True

    def start(self, wait_heartbeat=True):
        if self.running:
            return

        self.configure_uart_pins()
        self._setup_gcs_bridge()
        self.running = True

        self._serial_thread = threading.Thread(
            target=self._connection_loop,
            name="px4-serial",
            daemon=True,
        )
        self._serial_thread.start()

        self._heartbeat_thread = threading.Thread(
            target=self._heartbeat_loop,
            name="onboard-heartbeat",
            daemon=True,
        )
        self._heartbeat_thread.start()

        self._rate_thread = threading.Thread(
            target=self._rate_request_loop,
            name="px4-rate-request",
            daemon=True,
        )
        self._rate_thread.start()

        if self._gcs_socket is not None and config.GCS_FORWARD_TO_PX4:
            self._gcs_thread = threading.Thread(
                target=self._gcs_receive_loop,
                name="gcs-udp-rx",
                daemon=True,
            )
            self._gcs_thread.start()

        if wait_heartbeat:
            self.wait_connected(config.CONNECT_TIMEOUT_S)

    def stop(self):
        self.running = False

        sock = self._gcs_socket
        self._gcs_socket = None
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass

        self._close_serial()

        for thread in (
            self._serial_thread,
            self._heartbeat_thread,
            self._rate_thread,
            self._gcs_thread,
        ):
            if thread is not None:
                thread.join(timeout=2.0)

        with self._state_condition:
            self._state.connected = False
            self._state.gcs_bridge_active = False
            self._state_condition.notify_all()

    def wait_connected(self, timeout_s):
        deadline = time.monotonic() + float(timeout_s)

        with self._state_condition:
            while True:
                state = self._snapshot_locked()
                if state.connected:
                    return state

                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(
                        "PX4 heartbeat not received on {} @ {}".format(
                            self.device,
                            self.baud,
                        )
                    )
                self._state_condition.wait(min(remaining, 0.2))

    def state_snapshot(self):
        with self._state_condition:
            return self._snapshot_locked()

    def _snapshot_locked(self):
        state = replace(self._state)

        if (
            state.last_heartbeat_monotonic > 0
            and time.monotonic() - state.last_heartbeat_monotonic
            > config.HEARTBEAT_TIMEOUT_S
        ):
            state.connected = False

        return state

    # ------------------------------------------------------------------
    # Serial and parsing
    # ------------------------------------------------------------------

    def _open_pyserial(self):
        kwargs = dict(
            port=self.device,
            baudrate=self.baud,
            timeout=0.05,
            write_timeout=0.5,
        )

        try:
            return serial.Serial(exclusive=True, **kwargs)
        except TypeError:
            return serial.Serial(**kwargs)

    def _open_serial(self):
        print("[PX4] opening {} @ {}".format(self.device, self.baud))

        self._serial = self._open_pyserial()
        self._parser = mavutil.mavlink.MAVLink(None)
        self._parser.robust_parsing = True
        self._sender = mavutil.mavlink.MAVLink(
            self,
            srcSystem=int(config.SOURCE_SYSTEM_ID),
            srcComponent=int(config.SOURCE_COMPONENT_ID),
        )

        self._raw_framer = RawMavlinkFramer()
        self._rates_requested_for = None

        deadline = time.monotonic() + config.CONNECT_TIMEOUT_S

        while self.running and time.monotonic() < deadline:
            for message in self._read_serial_messages():
                self._handle_message(message)

            if self.state_snapshot().connected:
                state = self.state_snapshot()
                print(
                    "[PX4] connected system={}/{}".format(
                        state.target_system,
                        state.target_component,
                    )
                )
                return

        self._close_serial()
        raise TimeoutError("PX4 heartbeat not received")

    def _close_serial(self):
        ser = self._serial
        self._serial = None
        self._parser = None
        self._sender = None
        self._rates_requested_for = None

        if ser is not None:
            try:
                ser.close()
            except Exception:
                pass

        with self._state_condition:
            self._state.connected = False
            self._state_condition.notify_all()

    def _connection_loop(self):
        while self.running:
            if self._serial is None:
                try:
                    self._open_serial()
                except Exception as exc:
                    print("[PX4] connect failed: {}".format(exc))
                    time.sleep(config.RECONNECT_INTERVAL_S)
                    continue

            try:
                self._receive_connected()
            except Exception as exc:
                print(
                    "[PX4] receive loop failed: {}: {}".format(
                        type(exc).__name__,
                        exc,
                    )
                )
                traceback.print_exc()
            finally:
                self._close_serial()

            if self.running:
                time.sleep(config.RECONNECT_INTERVAL_S)

    def _receive_connected(self):
        while self.running and self._serial is not None:
            for message in self._read_serial_messages():
                self._handle_message(message)

            state = self.state_snapshot()
            if (
                state.last_heartbeat_monotonic > 0
                and time.monotonic() - state.last_heartbeat_monotonic
                > config.HEARTBEAT_TIMEOUT_S
            ):
                raise TimeoutError("PX4 heartbeat timeout")

    def _read_serial_messages(self):
        if self._serial is None or self._parser is None:
            return []

        raw = self._serial.read(4096)
        if not raw:
            return []

        for frame in self._raw_framer.feed(raw):
            self._broadcast_raw(frame)

        messages = []
        for byte_value in raw:
            try:
                message = self._parser.parse_char(bytes((byte_value,)))
            except Exception:
                message = None

            if message is not None and message.get_type() != "BAD_DATA":
                messages.append(message)

        return messages

    def _write_serial(self, data, mirror_to_gcs):
        if not data:
            return 0

        payload = bytes(data)

        with self._serial_write_lock:
            serial_port = self._serial

            if serial_port is None or not serial_port.is_open:
                return 0

            # Do not flush after every MAVLink packet. pyserial queues the
            # bytes immediately; per-packet flush blocks QGC parameter traffic.
            written = serial_port.write(payload)

        if mirror_to_gcs:
            self._broadcast_raw(payload)

        return written

    # ------------------------------------------------------------------
    # UDP bridge
    # ------------------------------------------------------------------

    def _setup_gcs_bridge(self):
        if not config.GCS_UDP_ENABLED:
            print("[GCS] UDP bridge disabled")
            return

        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.bind(
            (
                config.GCS_LISTEN_ADDRESS,
                int(config.GCS_LISTEN_PORT),
            )
        )
        sock.settimeout(0.5)

        self._gcs_socket = sock

        with self._state_condition:
            self._state.gcs_bridge_active = True

        print(
            "[GCS] broadcast {}:{}; replies on {}:{}".format(
                config.GCS_BROADCAST_ADDRESS,
                config.GCS_BROADCAST_PORT,
                config.GCS_LISTEN_ADDRESS,
                config.GCS_LISTEN_PORT,
            )
        )

    def _broadcast_raw(self, payload):
        if self._gcs_socket is None or not payload:
            return

        try:
            self._gcs_socket.sendto(
                bytes(payload),
                (
                    config.GCS_BROADCAST_ADDRESS,
                    int(config.GCS_BROADCAST_PORT),
                ),
            )
            with self._state_condition:
                self._state.gcs_tx_packets += 1
        except OSError as exc:
            self._log_gcs_error("broadcast failed: {}".format(exc))

    def _gcs_receive_loop(self):
        while self.running:
            sock = self._gcs_socket
            if sock is None:
                break

            try:
                payload, address = sock.recvfrom(65535)
            except socket.timeout:
                self._log_gcs_counts()
                continue
            except OSError:
                break

            if not payload:
                continue

            source_ip = address[0]
            allowed = list(config.GCS_ALLOWED_SOURCE_IPS)

            if allowed and source_ip not in allowed:
                continue

            if source_ip != self._last_gcs_source_logged:
                print(
                    "[GCS] accepting replies from {}:{}".format(
                        address[0],
                        address[1],
                    )
                )
                self._last_gcs_source_logged = source_ip

            written = self._write_serial(
                payload,
                mirror_to_gcs=False,
            )

            if written:
                with self._state_condition:
                    self._state.gcs_rx_packets += 1
                    self._state.gcs_last_source = "{}:{}".format(
                        address[0],
                        address[1],
                    )

            self._log_gcs_counts()

    def _log_gcs_error(self, message):
        now = time.monotonic()
        if now - self._last_gcs_log >= 5.0:
            print("[GCS] " + message)
            self._last_gcs_log = now

    def _log_gcs_counts(self):
        now = time.monotonic()
        if now - self._last_gcs_log < config.GCS_LOG_INTERVAL_S:
            return

        state = self.state_snapshot()
        if state.gcs_tx_packets or state.gcs_rx_packets:
            print(
                "[GCS] packets broadcast={}, returned={}, last={}".format(
                    state.gcs_tx_packets,
                    state.gcs_rx_packets,
                    state.gcs_last_source or "-",
                )
            )
        self._last_gcs_log = now

    # ------------------------------------------------------------------
    # State receive
    # ------------------------------------------------------------------

    def _handle_message(self, message):
        message_type = message.get_type()
        now = time.monotonic()

        if message_type == "COMMAND_ACK":
            ack = CommandAck(
                received_monotonic=now,
                command=_safe_int(
                    getattr(message, "command", None),
                    -1,
                ),
                result=_safe_int(
                    getattr(message, "result", None),
                    mavutil.mavlink.MAV_RESULT_FAILED,
                ),
                progress=_safe_int(
                    getattr(message, "progress", None),
                    0,
                ),
                result_param2=_safe_int(
                    getattr(message, "result_param2", None),
                    0,
                ),
            )
            with self._ack_condition:
                self._acks.append(ack)
                self._ack_condition.notify_all()
            return

        with self._state_condition:
            state = self._state

            if message_type == "HEARTBEAT":
                if (
                    int(message.autopilot)
                    == int(mavutil.mavlink.MAV_AUTOPILOT_INVALID)
                ):
                    return

                state.connected = True
                state.target_system = int(message.get_srcSystem())
                state.target_component = int(message.get_srcComponent())
                state.last_heartbeat_monotonic = now

                state.armed = bool(
                    int(message.base_mode)
                    & int(
                        mavutil.mavlink.MAV_MODE_FLAG_SAFETY_ARMED
                    )
                )
                state.custom_mode = int(message.custom_mode)
                state.main_mode = (
                    int(message.custom_mode) >> 16
                ) & 0xFF
                state.flight_mode = mavutil.mode_string_v10(message)

            elif message_type == "EXTENDED_SYS_STATE":
                state.vtol_state = int(message.vtol_state)
                state.landed_state = int(message.landed_state)

            elif message_type == "LOCAL_POSITION_NED":
                state.local_x = float(message.x)
                state.local_y = float(message.y)
                state.local_z = float(message.z)
                state.local_vx = float(message.vx)
                state.local_vy = float(message.vy)
                state.local_vz = float(message.vz)
                state.local_position_received_monotonic = now

            elif message_type == "ATTITUDE":
                state.roll = float(message.roll)
                state.pitch = float(message.pitch)
                state.yaw = float(message.yaw)
                state.attitude_received_monotonic = now

            elif message_type == "GLOBAL_POSITION_INT":
                state.latitude_deg = int(message.lat) / 1e7
                state.longitude_deg = int(message.lon) / 1e7
                state.global_altitude_amsl_m = int(message.alt) / 1000.0
                state.relative_altitude_m = int(
                    message.relative_alt
                ) / 1000.0
                state.global_position_received_monotonic = now

            elif message_type == "SYS_STATUS":
                if int(message.voltage_battery) != 0xFFFF:
                    state.voltage_v = (
                        int(message.voltage_battery) / 1000.0
                    )
                if int(message.current_battery) != -1:
                    state.current_a = (
                        int(message.current_battery) / 100.0
                    )
                state.battery_percent = int(
                    message.battery_remaining
                )

            elif message_type == "BATTERY_STATUS":
                if int(message.battery_remaining) >= 0:
                    state.battery_percent = int(
                        message.battery_remaining
                    )

            elif message_type == "STATUSTEXT":
                text = message.text
                if isinstance(text, bytes):
                    text = text.decode("utf-8", errors="ignore")
                print("[PX4] {}".format(text))

            self._state_condition.notify_all()

    # ------------------------------------------------------------------
    # Heartbeat, rates, commands
    # ------------------------------------------------------------------

    def _heartbeat_loop(self):
        while self.running:
            if self._sender is not None:
                try:
                    with self._mav_send_lock:
                        self._sender.heartbeat_send(
                            mavutil.mavlink.MAV_TYPE_ONBOARD_CONTROLLER,
                            mavutil.mavlink.MAV_AUTOPILOT_INVALID,
                            0,
                            0,
                            mavutil.mavlink.MAV_STATE_ACTIVE,
                        )
                except Exception as exc:
                    print(
                        "[PX4] onboard heartbeat send failed: {}".format(
                            exc
                        )
                    )
            time.sleep(1.0)

    def _rate_request_loop(self):
        while self.running:
            state = self.state_snapshot()

            if not state.connected:
                self._rates_requested_for = None
                time.sleep(0.5)
                continue

            identity = (
                state.target_system,
                state.target_component,
            )

            if identity != self._rates_requested_for:
                try:
                    sent_count, failures = (
                        self.request_default_message_rates()
                    )
                    self._rates_requested_for = identity

                    print(
                        "[PX4] telemetry-rate commands sent={} "
                        "failed={} for system={}/{}".format(
                            sent_count,
                            len(failures),
                            identity[0],
                            identity[1],
                        )
                    )
                except Exception as exc:
                    print(
                        "[PX4] telemetry-rate request deferred: {}".format(
                            exc
                        )
                    )

            time.sleep(1.0)

    def target_ids(self):
        state = self.state_snapshot()
        if not state.connected:
            raise RuntimeError("PX4 is not connected")
        return state.target_system, state.target_component

    def command_long_no_ack(self, command, params=()):
        """Send COMMAND_LONG without treating a missing ACK as link failure."""
        sender = self._sender
        if sender is None:
            raise RuntimeError("PX4 serial link is not open")

        target_system, target_component = self.target_ids()

        values = list(params)[:7]
        values += [0.0] * (7 - len(values))

        with self._mav_send_lock:
            # Re-check after acquiring the sender lock because reconnect may
            # have replaced or removed the sender.
            sender = self._sender
            if sender is None:
                raise RuntimeError("PX4 serial link is not open")

            sender.command_long_send(
                target_system,
                target_component,
                int(command),
                0,
                *[float(value) for value in values],
            )

    def command_long(self, command, params=(), ack_timeout_s=3.0):
        if self._sender is None:
            raise RuntimeError("PX4 serial link is not open")

        target_system, target_component = self.target_ids()

        values = list(params)[:7]
        values += [0.0] * (7 - len(values))
        sent_at = time.monotonic()

        with self._mav_send_lock:
            sender = self._sender
            if sender is None:
                raise RuntimeError("PX4 serial link is not open")

            sender.command_long_send(
                target_system,
                target_component,
                int(command),
                0,
                *[float(value) for value in values],
            )

        deadline = sent_at + float(ack_timeout_s)

        with self._ack_condition:
            while True:
                for ack in reversed(self._acks):
                    if (
                        ack.command == int(command)
                        and ack.received_monotonic >= sent_at
                    ):
                        return ack

                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(
                        "No COMMAND_ACK for command {}".format(command)
                    )
                self._ack_condition.wait(min(remaining, 0.2))

    @staticmethod
    def _ack_allows_waiting(ack):
        if ack.result not in (
            int(mavutil.mavlink.MAV_RESULT_ACCEPTED),
            int(mavutil.mavlink.MAV_RESULT_IN_PROGRESS),
        ):
            raise RuntimeError(
                "Command {} rejected with MAV_RESULT {}".format(
                    ack.command,
                    ack.result,
                )
            )

    def _wait_state(self, predicate, timeout_s, description):
        deadline = time.monotonic() + float(timeout_s)

        with self._state_condition:
            while True:
                state = self._snapshot_locked()

                if predicate(state):
                    return state

                if not state.connected:
                    raise RuntimeError(
                        "{}: PX4 connection lost".format(description)
                    )

                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(description)

                self._state_condition.wait(min(remaining, 0.2))

    def request_message_interval(self, message_id, frequency_hz):
        interval_us = (
            -1
            if frequency_hz <= 0
            else int(1_000_000 / frequency_hz)
        )

        # Some pymavlink/PX4 combinations do not provide a usable ACK for
        # every command 511 request. The request itself is still valid, so do
        # not block the telemetry thread waiting for COMMAND_ACK.
        self.command_long_no_ack(
            mavutil.mavlink.MAV_CMD_SET_MESSAGE_INTERVAL,
            [int(message_id), interval_us],
        )
        return True

    def request_default_message_rates(self):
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

        sent_count = 0
        failures = []

        for message_id, rate in requests:
            try:
                self.request_message_interval(message_id, rate)
                sent_count += 1
                time.sleep(0.03)
            except Exception as exc:
                failures.append((message_id, str(exc)))
                print(
                    "[PX4] rate request {} failed: {}".format(
                        message_id,
                        exc,
                    )
                )

        if sent_count == 0:
            raise RuntimeError(
                "No telemetry-rate request could be sent"
            )

        return sent_count, failures

    def arm(self, timeout_s=5.0):
        ack = self.command_long(
            mavutil.mavlink.MAV_CMD_COMPONENT_ARM_DISARM,
            [1.0, 0.0],
        )
        self._ack_allows_waiting(ack)
        return self._wait_state(
            lambda state: state.armed,
            timeout_s,
            "PX4 did not arm",
        )

    def disarm(self, timeout_s=5.0):
        ack = self.command_long(
            mavutil.mavlink.MAV_CMD_COMPONENT_ARM_DISARM,
            [0.0, 0.0],
        )
        self._ack_allows_waiting(ack)
        return self._wait_state(
            lambda state: not state.armed,
            timeout_s,
            "PX4 did not disarm",
        )

    def set_main_mode(self, main_mode, sub_mode=0, timeout_s=5.0):
        ack = self.command_long(
            mavutil.mavlink.MAV_CMD_DO_SET_MODE,
            [
                mavutil.mavlink.MAV_MODE_FLAG_CUSTOM_MODE_ENABLED,
                int(main_mode),
                int(sub_mode),
            ],
        )
        self._ack_allows_waiting(ack)
        return self._wait_state(
            lambda state: state.main_mode == int(main_mode),
            timeout_s,
            "PX4 main mode did not become {}".format(main_mode),
        )

    def transition_shape(self, vtol_state, timeout_s=5.0):
        if vtol_state not in (
            config.VTOL_STATE_QUAD,
            config.VTOL_STATE_ROVER,
        ):
            raise ValueError("vtol_state must be 3 or 4")

        ack = self.command_long(
            mavutil.mavlink.MAV_CMD_DO_VTOL_TRANSITION,
            [int(vtol_state)],
        )
        self._ack_allows_waiting(ack)
        return self._wait_state(
            lambda state: state.vtol_state == int(vtol_state),
            timeout_s,
            "PX4 shape did not become {}".format(vtol_state),
        )

    # ------------------------------------------------------------------
    # Velocity setpoints
    # ------------------------------------------------------------------

    @staticmethod
    def _time_boot_ms():
        return int(time.monotonic() * 1000) & 0xFFFFFFFF

    def send_rover_local_velocity(self, vx, vy):
        """Send the Rover's supported local-NED planar velocity vector."""
        if not (math.isfinite(vx) and math.isfinite(vy)):
            raise ValueError("Rover vx/vy must be finite")

        m = mavutil.mavlink
        type_mask = (
            m.POSITION_TARGET_TYPEMASK_X_IGNORE
            | m.POSITION_TARGET_TYPEMASK_Y_IGNORE
            | m.POSITION_TARGET_TYPEMASK_Z_IGNORE
            | m.POSITION_TARGET_TYPEMASK_VZ_IGNORE
            | m.POSITION_TARGET_TYPEMASK_AX_IGNORE
            | m.POSITION_TARGET_TYPEMASK_AY_IGNORE
            | m.POSITION_TARGET_TYPEMASK_AZ_IGNORE
            | m.POSITION_TARGET_TYPEMASK_YAW_IGNORE
            | m.POSITION_TARGET_TYPEMASK_YAW_RATE_IGNORE
        )

        target_system, target_component = self.target_ids()

        with self._mav_send_lock:
            sender = self._sender
            if sender is None:
                return False
            sender.set_position_target_local_ned_send(
                self._time_boot_ms(),
                target_system,
                target_component,
                m.MAV_FRAME_LOCAL_NED,
                type_mask,
                0.0,
                0.0,
                0.0,
                float(vx),
                float(vy),
                0.0,
                0.0,
                0.0,
                0.0,
                0.0,
                0.0,
            )

        return True

    def send_quad_body_velocity(self, vx, vy, vz, yaw_rate):
        """Send body-frame velocity and yaw-rate for gimbal-level following."""
        values = (vx, vy, vz, yaw_rate)
        if not all(math.isfinite(value) for value in values):
            raise ValueError("Quad velocity/yaw_rate must be finite")

        m = mavutil.mavlink
        type_mask = (
            m.POSITION_TARGET_TYPEMASK_X_IGNORE
            | m.POSITION_TARGET_TYPEMASK_Y_IGNORE
            | m.POSITION_TARGET_TYPEMASK_Z_IGNORE
            | m.POSITION_TARGET_TYPEMASK_AX_IGNORE
            | m.POSITION_TARGET_TYPEMASK_AY_IGNORE
            | m.POSITION_TARGET_TYPEMASK_AZ_IGNORE
            | m.POSITION_TARGET_TYPEMASK_YAW_IGNORE
        )

        target_system, target_component = self.target_ids()

        with self._mav_send_lock:
            sender = self._sender
            if sender is None:
                return False
            sender.set_position_target_local_ned_send(
                self._time_boot_ms(),
                target_system,
                target_component,
                m.MAV_FRAME_BODY_NED,
                type_mask,
                0.0,
                0.0,
                0.0,
                float(vx),
                float(vy),
                float(vz),
                0.0,
                0.0,
                0.0,
                0.0,
                float(yaw_rate),
            )

        return True

    def send_quad_local_altitude_velocity(
        self,
        vx_ned,
        vy_ned,
        z_target_ned,
        yaw_rate,
    ):
        """Hold local-NED z while commanding horizontal velocity/yaw-rate.

        x/y position and vz are ignored. z, vx, vy and yaw_rate are enabled.
        This is the fixed-altitude follow contract used by the web interface.
        """
        values = (vx_ned, vy_ned, z_target_ned, yaw_rate)
        if not all(math.isfinite(value) for value in values):
            raise ValueError(
                "Quad fixed-altitude setpoint values must be finite"
            )

        m = mavutil.mavlink
        type_mask = (
            m.POSITION_TARGET_TYPEMASK_X_IGNORE
            | m.POSITION_TARGET_TYPEMASK_Y_IGNORE
            | m.POSITION_TARGET_TYPEMASK_VZ_IGNORE
            | m.POSITION_TARGET_TYPEMASK_AX_IGNORE
            | m.POSITION_TARGET_TYPEMASK_AY_IGNORE
            | m.POSITION_TARGET_TYPEMASK_AZ_IGNORE
            | m.POSITION_TARGET_TYPEMASK_YAW_IGNORE
        )

        target_system, target_component = self.target_ids()

        with self._mav_send_lock:
            sender = self._sender
            if sender is None:
                return False
            sender.set_position_target_local_ned_send(
                self._time_boot_ms(),
                target_system,
                target_component,
                m.MAV_FRAME_LOCAL_NED,
                type_mask,
                0.0,
                0.0,
                float(z_target_ned),
                float(vx_ned),
                float(vy_ned),
                0.0,
                0.0,
                0.0,
                0.0,
                0.0,
                float(yaw_rate),
            )

        return True

    # ------------------------------------------------------------------
    # Takeoff / land
    # ------------------------------------------------------------------

    def arm_and_takeoff(
        self,
        altitude_m=config.TAKEOFF_ALTITUDE_M,
        timeout_s=config.TAKEOFF_TIMEOUT_S,
    ):
        altitude_m = float(altitude_m)

        if not math.isfinite(altitude_m) or altitude_m <= 0:
            raise ValueError("Takeoff altitude must be positive")

        state = self.state_snapshot()
        if state.vtol_state != config.VTOL_STATE_QUAD:
            raise RuntimeError("Takeoff requires confirmed Quad shape")

        if (
            config.TAKEOFF_REQUIRE_LOCAL_Z
            and (
                not math.isfinite(state.local_z)
                or time.monotonic()
                - state.local_position_received_monotonic
                > config.LOCAL_POSITION_FRESHNESS_S
            )
        ):
            raise RuntimeError(
                "Fresh LOCAL_POSITION_NED.z is required"
            )

        if (
            config.TAKEOFF_REQUIRE_GLOBAL_AMSL
            and (
                not math.isfinite(state.global_altitude_amsl_m)
                or time.monotonic()
                - state.global_position_received_monotonic
                > config.GLOBAL_POSITION_FRESHNESS_S
            )
        ):
            raise RuntimeError(
                "Fresh GLOBAL_POSITION_INT.alt AMSL is required "
                "to build MAV_CMD_NAV_TAKEOFF param7"
            )

        start_z = state.local_z

        if config.TAKEOFF_REQUIRE_GLOBAL_AMSL:
            target_altitude_amsl_m = (
                state.global_altitude_amsl_m + altitude_m
            )
        else:
            raise RuntimeError(
                "Relative-only MAV_CMD_NAV_TAKEOFF is intentionally "
                "disabled because param7 is altitude AMSL"
            )

        if not state.armed:
            self.arm()

        ack = self.command_long(
            mavutil.mavlink.MAV_CMD_NAV_TAKEOFF,
            [
                0.0,
                0.0,
                0.0,
                math.nan,
                math.nan,
                math.nan,
                target_altitude_amsl_m,
            ],
            ack_timeout_s=5.0,
        )
        self._ack_allows_waiting(ack)

        minimum_climb = max(
            0.2,
            altitude_m - config.TAKEOFF_ALTITUDE_TOLERANCE_M,
        )

        try:
            return self._wait_state(
                lambda current: (
                    current.landed_state
                    == mavutil.mavlink.MAV_LANDED_STATE_IN_AIR
                    and (
                        not config.TAKEOFF_REQUIRE_LOCAL_Z
                        or (
                            math.isfinite(current.local_z)
                            and start_z - current.local_z
                            >= minimum_climb
                        )
                    )
                ),
                timeout_s,
                "Quad did not reach takeoff state",
            )
        except Exception:
            current = self.state_snapshot()
            if (
                config.TAKEOFF_DISARM_ON_FAILURE
                and current.armed
                and current.landed_state
                == mavutil.mavlink.MAV_LANDED_STATE_ON_GROUND
            ):
                try:
                    self.disarm()
                except Exception as disarm_exc:
                    print(
                        "[PX4] disarm after takeoff failure failed: {}".format(
                            disarm_exc
                        )
                    )
            raise

    def land(self, timeout_s=config.LAND_TIMEOUT_S):
        state = self.state_snapshot()
        if state.vtol_state != config.VTOL_STATE_QUAD:
            raise RuntimeError("Land requires confirmed Quad shape")

        ack = self.command_long(
            mavutil.mavlink.MAV_CMD_NAV_LAND,
            [
                0.0,
                0.0,
                0.0,
                math.nan,
                math.nan,
                math.nan,
                math.nan,
            ],
            ack_timeout_s=5.0,
        )
        self._ack_allows_waiting(ack)

        landed = self._wait_state(
            lambda current: (
                current.landed_state
                == mavutil.mavlink.MAV_LANDED_STATE_ON_GROUND
            ),
            timeout_s,
            "Quad did not report On Ground",
        )

        if not landed.armed:
            return landed

        deadline = time.monotonic() + config.LAND_DISARM_TIMEOUT_S
        while time.monotonic() < deadline:
            current = self.state_snapshot()
            if not current.armed:
                return current
            time.sleep(0.2)

        if config.LAND_DISARM_AFTER_TOUCHDOWN:
            return self.disarm()

        return self.state_snapshot()

    # ------------------------------------------------------------------
    # Gimbal v2
    # ------------------------------------------------------------------

    def supports_gimbal_v2(self):
        return (
            self._sender is not None
            and hasattr(
                self._sender,
                "gimbal_manager_set_pitchyaw_send",
            )
        )

    def acquire_gimbal_control(self):
        ack = self.command_long(
            mavutil.mavlink.MAV_CMD_DO_GIMBAL_MANAGER_CONFIGURE,
            [
                config.SOURCE_SYSTEM_ID,
                config.SOURCE_COMPONENT_ID,
                0,
                0,
                0,
                0,
                config.GIMBAL_DEVICE_ID,
            ],
        )
        self._ack_allows_waiting(ack)
        return ack

    def release_gimbal_control(self):
        try:
            return self.command_long(
                mavutil.mavlink.MAV_CMD_DO_GIMBAL_MANAGER_CONFIGURE,
                [
                    -3,
                    -3,
                    0,
                    0,
                    0,
                    0,
                    config.GIMBAL_DEVICE_ID,
                ],
                ack_timeout_s=2.0,
            )
        except Exception:
            return None

    def send_gimbal_pitchyaw(self, pitch_rad, yaw_rad=0.0):
        if not self.supports_gimbal_v2():
            raise RuntimeError(
                "Current dialect has no GIMBAL_MANAGER_SET_PITCHYAW"
            )

        pitch_rad = max(
            config.GIMBAL_MIN_PITCH_RAD,
            min(config.GIMBAL_MAX_PITCH_RAD, float(pitch_rad)),
        )

        target_system, target_component = self.target_ids()

        with self._mav_send_lock:
            sender = self._sender
            if sender is None:
                return False
            sender.gimbal_manager_set_pitchyaw_send(
                target_system,
                target_component,
                int(config.GIMBAL_FLAGS),
                int(config.GIMBAL_DEVICE_ID),
                pitch_rad,
                float(yaw_rad),
                math.nan,
                math.nan,
            )

        return True
