# MaixCAM2 + PX4 pymavlink Project

This project separates the MAVLink implementation into independent modules and provides scripts for installation, startup, shutdown, Windows deployment, and optional auto-start.

## Project Structure

```text
maixcam2_px4_pymavlink/
├── config.py                  # UART, message rates, control limits, safety switch
├── px4_mavlink.py             # PX4 connection, heartbeat, telemetry, setpoint sending
├── target_store.py            # Thread-safe latest-target storage
├── target_control.py          # Converts 448×448 target error into velocity/yaw setpoints
├── control_worker.py          # Fixed-rate 20 Hz control worker
├── yolo_bridge.py             # Interface for existing YOLO detection results
├── main.py                    # Main program
├── requirements.txt           # Python dependencies
├── install.sh                 # Installs dependencies
├── install_and_run.sh         # One-command installation and startup
├── run.sh                     # Starts the program
├── stop.sh                    # Stops the program
├── install_service.sh         # Optional systemd auto-start installer
├── deploy_windows.bat         # Windows double-click deployment
├── deploy_from_windows.ps1    # Windows upload and startup script
├── app.yaml                   # Optional MaixPy application metadata
├── README_CN.md               # Chinese documentation
└── README_EN.md               # English documentation
```

## 1. Wiring

```text
MaixCAM2 A21 / UART4_TX  -> PX4 TELEM2_RX
MaixCAM2 A22 / UART4_RX  <- PX4 TELEM2_TX
MaixCAM2 GND             <-> PX4 GND
```

The MaixCAM2 and PX4 flight controller must share a common ground.

The TX and RX lines must be crossed:

- MaixCAM2 TX connects to PX4 RX.
- MaixCAM2 RX connects to PX4 TX.

Do not power the MaixCAM2 directly from the PX4 TELEM port unless the power capability and voltage have been verified. A separate stable 5 V supply is recommended.

## 2. PX4 Parameters

Set the following parameters in QGroundControl:

```text
MAV_1_CONFIG  = TELEM2
MAV_1_MODE    = Onboard
MAV_1_RATE    = 0
MAV_1_FORWARD = Disabled
SER_TEL2_BAUD = 115200
```

Save the parameters and restart the flight controller.

Depending on the PX4 firmware version, the MAVLink instance number may be different. The important requirements are:

- The selected `MAV_n_CONFIG` instance is assigned to `TELEM2`.
- `MAV_n_MODE` is set to `Onboard`.
- The PX4 UART baud rate matches `SERIAL_BAUD` in `config.py`.

The default project baud rate is:

```python
SERIAL_BAUD = 115200
```

## 3. Uploading the Project to MaixCAM2

After extracting the ZIP archive on your computer, upload the complete project directory using SCP:

```bash
scp -r maixcam2_px4_pymavlink root@MAIXCAM2_IP:/root/
```

Replace `MAIXCAM2_IP` with the actual IP address of the board.

Example:

```bash
scp -r maixcam2_px4_pymavlink root@192.168.30.10:/root/
```

You may also use WinSCP and upload the complete folder to:

```text
/root/maixcam2_px4_pymavlink
```

## 4. Windows Double-Click Deployment

Make sure the Windows OpenSSH Client is installed.

After extracting the ZIP archive, double-click:

```text
deploy_windows.bat
```

Enter the MaixCAM2 IP address when prompted.

The script will automatically:

1. Upload the complete project to `/root/maixcam2_px4_pymavlink`.
2. Install `pymavlink` and `pyserial`.
3. Check the Python files.
4. Start the main program.

You may be asked to enter the MaixCAM2 root password.

You can also run the PowerShell script directly:

```powershell
.\deploy_from_windows.ps1 -DeviceIP 192.168.30.10
```

If `ssh` or `scp` is not available, install the Windows OpenSSH Client from Windows Optional Features.

## 5. One-Command Installation and Startup on MaixCAM2

Connect to the MaixCAM2 through SSH:

```bash
ssh root@MAIXCAM2_IP
```

Enter the project directory:

```bash
cd /root/maixcam2_px4_pymavlink
```

Make the scripts executable:

```bash
chmod +x *.sh
```

Install the dependencies and start the program:

```bash
./install_and_run.sh
```

The script will:

1. Check Python.
2. Check `pip`.
3. Install `pymavlink` and `pyserial`.
4. Check the Python syntax.
5. Start `main.py`.

## 6. Starting the Program Again

After the dependencies have already been installed, start the program with:

```bash
cd /root/maixcam2_px4_pymavlink
./run.sh
```

The program writes its process ID to:

```text
/root/maixcam2_px4_pymavlink/app.pid
```

The startup script prevents the same application from being started twice.

## 7. Stopping the Program

Run:

```bash
cd /root/maixcam2_px4_pymavlink
./stop.sh
```

The script reads `app.pid` and sends a termination signal to the running program.

You can also stop the foreground process with:

```text
Ctrl+C
```

## 8. Log Files

Logs are stored in:

```text
/root/maixcam2_px4_pymavlink/logs/
```

The log file name format is:

```text
mavlink_YYYYMMDD_HHMMSS.log
```

Example:

```text
mavlink_20260731_174500.log
```

To view the latest log:

```bash
cd /root/maixcam2_px4_pymavlink/logs
ls -lt
tail -f mavlink_*.log
```

## 9. Default Safety State

The project is configured for telemetry-only operation by default:

```python
CONTROL_ENABLED = False
```

In this mode, the application:

- Connects to PX4.
- Receives PX4 heartbeat messages.
- Reads the flight mode.
- Reads the arm state.
- Reads attitude data.
- Reads local position and velocity.
- Reads global position.
- Reads battery data.
- Does not send movement commands.

A typical status line is:

```text
[STATUS] connected=True, armed=False, mode=MANUAL, battery=16.40V/85%, local=(0.00, 0.00, 0.00)
```

Keep `CONTROL_ENABLED = False` until telemetry communication has been verified.

## 10. Enabling Visual Control

Before enabling control:

1. Remove all propellers.
2. Confirm `connected=True`.
3. Confirm that flight mode, battery, attitude, and position data are updating.
4. Verify that the correct UART is being used.
5. Test in PX4 SITL or on a restrained test platform first.
6. Confirm that PX4 Offboard failsafe parameters are configured.

Then edit `config.py`:

```python
CONTROL_ENABLED = True
```

When enabled, the control worker sends the following MAVLink message at 20 Hz:

```text
SET_POSITION_TARGET_LOCAL_NED
```

The coordinate frame is:

```text
MAV_FRAME_BODY_NED
```

The setpoint fields are:

```text
vx        forward velocity, positive forward, m/s
vy        right velocity, positive right, m/s
vz        vertical velocity, positive downward, m/s
yaw_rate  yaw angular rate, rad/s
```

The application does not automatically arm the aircraft and does not automatically switch PX4 into Offboard mode.

During initial testing, the operator should control arming and flight-mode changes through QGroundControl.

## 11. PX4 Offboard Requirements

PX4 requires a continuous stream of valid Offboard setpoints.

This project uses:

```python
CONTROL_RATE_HZ = 20.0
```

If the target becomes invalid or stale, the project can send zero-velocity setpoints:

```python
SEND_ZERO_WHEN_TARGET_LOST = True
```

The target timeout is configured with:

```python
TARGET_TIMEOUT_S = 0.25
```

If no new target observation is received within this period, the target is treated as lost.

PX4 must still be configured with appropriate Offboard-loss behavior. The project should not be treated as the only safety layer.

## 12. YOLO Integration

The project does not load a specific YOLO model.

Instead, `yolo_bridge.py` provides a stable interface between your existing YOLO worker and the MAVLink control worker.

When a target is detected, call:

```python
yolo_bridge.publish_detection(
    x1=box_x1,
    y1=box_y1,
    x2=box_x2,
    y2=box_y2,
    confidence=score,
    class_id=class_id,
    track_id=track_id,
    image_width=448,
    image_height=448,
)
```

The bounding-box coordinates must use the same coordinate system as the image dimensions.

For a 448×448 YOLO input:

```python
image_width=448
image_height=448
```

When no valid target is available, call:

```python
yolo_bridge.publish_no_target()
```

The control worker only reads the latest target observation.

Old detection results are not queued.

## 13. Target Error Calculation

The normalized horizontal and vertical errors are calculated as:

```python
error_x = (
    target.center_x - target.image_width / 2.0
) / (target.image_width / 2.0)

error_y = (
    target.center_y - target.image_height / 2.0
) / (target.image_height / 2.0)
```

The default controller converts these errors into:

```text
error_x -> yaw_rate
error_y -> body-frame vertical velocity vz
```

The default gains are configured in `config.py`:

```python
YAW_KP = 0.5
VERTICAL_KP = 0.4
FORWARD_KP = 0.0
RIGHT_KP = 0.0
```

The default configuration does not generate forward motion.

## 14. Control Limits

The initial limits are:

```python
MAX_FORWARD_SPEED_MPS = 0.5
MAX_RIGHT_SPEED_MPS = 0.5
MAX_VERTICAL_SPEED_MPS = 0.4
MAX_YAW_RATE_RAD_S = 0.5
```

Use conservative limits during initial testing.

Do not increase the limits until the target coordinates, camera orientation, axis directions, and PX4 response have been verified.

## 15. UART Configuration

The default serial device is:

```python
SERIAL_DEVICE = "/dev/ttyS4"
```

The default pin mapping is:

```python
UART_TX_PIN = "A21"
UART_RX_PIN = "A22"
UART_TX_FUNCTION = "UART4_TX"
UART_RX_FUNCTION = "UART4_RX"
```

The application configures the pins through the MaixPy `pinmap` interface.

To verify the device file:

```bash
ls -l /dev/ttyS4
```

If another UART is used, modify the corresponding values in `config.py`.

## 16. Received PX4 Messages

The application requests and parses the following messages:

```text
HEARTBEAT
ATTITUDE
LOCAL_POSITION_NED
GLOBAL_POSITION_INT
SYS_STATUS
BATTERY_STATUS
EXTENDED_SYS_STATE
COMMAND_ACK
STATUSTEXT
```

Default request rates are configured in `config.py`:

```python
ATTITUDE_RATE_HZ = 20
LOCAL_POSITION_RATE_HZ = 10
GLOBAL_POSITION_RATE_HZ = 5
SYS_STATUS_RATE_HZ = 2
BATTERY_STATUS_RATE_HZ = 1
EXTENDED_SYS_STATE_RATE_HZ = 1
```

## 17. Optional Auto-Start with systemd

If the MaixCAM2 system supports systemd, run:

```bash
cd /root/maixcam2_px4_pymavlink
./install_service.sh
```

The service name is:

```text
maixcam2-px4-mavlink.service
```

Check the service status:

```bash
systemctl status maixcam2-px4-mavlink.service
```

View service logs:

```bash
journalctl -u maixcam2-px4-mavlink.service -f
```

Disable and stop the service:

```bash
systemctl disable --now maixcam2-px4-mavlink.service
```

If the system does not provide `systemctl`, use `run.sh` manually or package the project as a MaixPy application and configure it through the device auto-start settings.

## 18. Common Problems

### No PX4 Heartbeat

Check the following:

1. MaixCAM2 TX is connected to PX4 RX.
2. MaixCAM2 RX is connected to PX4 TX.
3. MaixCAM2 and PX4 share a common ground.
4. PX4 TELEM2 is not assigned to another function.
5. Both sides use the same baud rate.
6. `/dev/ttyS4` exists.
7. A21 and A22 are not already used by another application.
8. The selected `MAV_n_CONFIG` parameter points to TELEM2.
9. The PX4 flight controller was restarted after parameter changes.

### `maix` Module Not Found

Do not run the project inside a normal Python virtual environment unless the MaixPy system packages are made available inside that environment.

The installation script intentionally uses the system Python so that the project can access:

```python
from maix import err, pinmap
```

### `pip` Installation Fails

Verify that MaixCAM2 has network access:

```bash
ping -c 3 pypi.org
```

Then retry:

```bash
python3 -m pip install --upgrade pymavlink pyserial
```

### Permission Denied

Make the scripts executable:

```bash
chmod +x *.sh
```

If the serial device requires elevated permissions, run the program as root.

### Program Is Already Running

Check the stored PID:

```bash
cat /root/maixcam2_px4_pymavlink/app.pid
```

Stop the existing process:

```bash
./stop.sh
```

Then restart:

```bash
./run.sh
```

## 19. Development Sequence

A recommended development sequence is:

1. Run the application with `CONTROL_ENABLED = False`.
2. Verify stable PX4 heartbeat reception.
3. Verify attitude, position, mode, arm state, and battery data.
4. Integrate YOLO output through `YoloBridge`.
5. Print and verify target coordinates without controlling the aircraft.
6. Remove the propellers.
7. Enable `CONTROL_ENABLED`.
8. Verify setpoint directions and signs.
9. Test PX4 Offboard mode in SITL.
10. Perform restrained ground tests.
11. Perform tethered flight tests.
12. Only then perform unrestricted flight tests.

## 20. Flight Safety

This software is an example integration framework and has not been validated on your specific MaixCAM2, camera, PX4 hardware, airframe, firmware version, or wiring.

Before any powered test:

- Remove the propellers.
- Use a physical safety switch where possible.
- Keep a manual mode available.
- Configure PX4 Offboard-loss behavior.
- Keep the operator ready to switch modes or disarm.
- Verify target-loss behavior.
- Verify MAVLink-loss behavior.
- Verify camera coordinate directions.
- Verify positive and negative yaw commands.
- Verify positive and negative vertical commands.

Do not add automatic arming during the initial development stage.
