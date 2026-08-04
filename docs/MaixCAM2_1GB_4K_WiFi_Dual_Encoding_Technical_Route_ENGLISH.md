# MaixCAM2 1GB 4K Vision and Wi‑Fi Video Transmission Technical Plan

---

## 0. Current Implementation Status

**This document describes the target route. It is not what runs today.** Sections
1–16 below are unchanged and remain the plan. This section records what is
actually built, so the two are not confused.

What runs today is in `tracking/`, written in MaixPy (Python), not MaixCDK/C++:

| Area | Target route (sections 1–16) | Built today (`tracking/`) |
|---|---|---|
| Live video | 720p H.264 over RTSP | 640×480 MJPEG over HTTP |
| Encoding | Dual hardware VENC (H.265 + H.264) | Single `to_jpeg()`, quality 85 |
| Local recording | 4K H.265 to eMMC, 5-min segments | Concatenated JPEGs (`.mjpeg`) to `/root/recordings` |
| Ground station | PC with VLC/ffplay/QGC | Phone browser, control page served by the board |
| Language | MaixCDK / C++ | MaixPy / Python |

Three deliberate departures, with reasons:

**RTSP was dropped for MJPEG.** RTSP was tried and the latency was unfixable at
our level of control over the stack. MJPEG via MaixPy's `http.JpegStreamer` is
heavier on Wi‑Fi but the glass-to-glass delay is usable, and a person-following
demo is judged on responsiveness. Dual VENC (sections 6–7) was never verified,
so the H.264 path it depends on does not exist yet.

**Recording is MJPEG, not H.265.** Every JPEG is self-delimiting: a file cut
short by a dead battery or a Ctrl‑C loses only its final frame, where an
unfinalised MP4/H.265 container is worth nothing at all. Measured on the board,
a file truncated to 70% still decoded 71% of its frames. The cost is size —
roughly 37KB/frame at quality 85, about 65MB/min at 30fps. Against 49GB free
that is acceptable for hackathon-length flights.

**The ground station is a phone, not a PC.** The board serves a control page on
:8080 that works in a phone browser over plain HTTP. This drove one structural
decision worth knowing: `JpegStreamer` on :8000 sends no
`Access-Control-Allow-Origin` header and cannot be configured to, so a page on
:8080 drawing that stream into a `<canvas>` would taint it and make phone-side
recording impossible. The control server therefore relays :8000 through its own
`/stream` route, putting page and video on one origin.

Recording is dual: the same tap starts a file on the board **and** a
`MediaRecorder` capture on the phone. Two copies, because a lost flight cannot
be re-flown.

Not yet built from the sections below: dual encoding, 4K capture, eMMC
segmentation, RTSP, MAVLink (`send_to_fc()` in `tracking/main.py` is a stub),
Wi‑Fi disconnection recovery, and the watchdog for memory and temperature.

---

## 1. Project Goals

Use the MaixCAM2 1GB 4K version to implement the following functions:

- 4K camera capture;
- Save 4K video to the onboard eMMC;
- Stream 720p video back to a PC over the MaixCAM2's built-in Wi‑Fi;
- Run YOLO object detection with a `448×448` input;
- Communicate with the PX4 flight controller via UART from the MaixCAM2;
- Allow the PC to view the live feed and to start and stop local recording.

## 2. System Structure

```text
4K camera
    │
    ▼
MaixCAM2 1GB
    ├── 4K H.265 encoding ──> eMMC local recording
    ├── 720p H.264 encoding ──> built-in Wi-Fi ──> ground PC
    ├── 448×448 image ──> YOLO object detection
    └── UART/MAVLink ──> PX4 flight controller
```

The ground PC is responsible for:

- Receiving and displaying the 720p live video;
- Viewing object detection results;
- Sending start recording, stop recording, and status query commands;
- Debugging the MaixCAM2 program;
- Viewing PX4 flight status.

## 3. Hardware Configuration

```text
Main controller: MaixCAM2 1GB
Camera: MaixCAM2 officially supported 4K camera
Storage: onboard eMMC
Wireless communication: MaixCAM2 onboard Wi-Fi
Flight controller: PX4-compatible flight controller
Flight controller communication: UART + MAVLink
Power supply: independent, stable 5V power source
```

MaixCAM2 to flight controller connection:

```text
MaixCAM2 UART_TX ──> PX4 TELEM_RX
MaixCAM2 UART_RX <── PX4 TELEM_TX
MaixCAM2 GND     <──> PX4 GND
```

Recommended initial serial baud rate:

```text
115200
```

## 4. Network Connection

It is recommended to connect the MaixCAM2 and the ground PC to the same 5GHz Wi‑Fi network.

### Option: MaixCAM2 hotspot mode

```text
MaixCAM2 hotspot
    ))) Wi-Fi (((
Ground PC
```

This option suits short-range testing. For formal use, a 5GHz onboard router with a good external antenna setup is preferred.

## 5. Video Processing Route

Target video pipeline:

```text
4K camera raw frames
        │
        ├── Main channel: 4K NV21
        │       └── H.265 encoding
        │               └── eMMC recording
        │
        ├── Secondary channel: 1280×720 NV21
        │       └── H.264 encoding
        │               └── Wi-Fi video transmission
        │
        └── AI channel: 448×448 RGB
                └── YOLO inference
```

You cannot encode the 4K video first and then simply lower the bitrate to obtain 720p. The 4K local recording and the 720p video transmission are two video streams with different resolutions and different bitrates; they require two independent encoding channels.

## 6. Dual-Encoding Implementation Plan

The production program uses MaixCDK/C++ or the low-level video SDK:

```text
VENC0:
4K
H.265
write to eMMC

VENC1:
1280×720
H.264
stream over Wi-Fi
```

Recommended initial parameters:

### Local recording

```text
Resolution: the camera's actual 4K resolution
Frame rate: 20fps
Encoding: H.265
Bitrate: 10–12Mbps
Recording segmentation: 5 minutes
Storage location: eMMC
```

### Wi‑Fi video transmission

```text
Resolution: 1280×720
Frame rate: 20fps
Encoding: H.264
Bitrate: 1.5–2Mbps
GOP: 20
```

### YOLO

```text
Input size: 448×448
Model: lightweight quantized YOLO model
Inference rate: 15–20fps
Processing approach: process only the latest frame
```

Once stable, gradually increase the recording and transmission frame rates.

## 7. Dual-Encoding Verification Requirements

The MaixPy high-level interface is not used for the final dual-encoding program. During development, first confirm whether the current system image and low-level SDK allow two hardware encoding channels to be created simultaneously.

Verification order:

1. Run 4K H.265 recording on its own;
2. Run 720p H.264 video transmission on its own;
3. Create VENC0 and VENC1 at the same time;
4. Check whether both encoding paths output correctly;
5. Add 448×448 YOLO;
6. Run continuously for at least 1 hour;
7. Check memory, temperature, frame drops, and recording file integrity.

If the second hardware encoding interface is unavailable, dual encoding must not be forced through MaixPy alone.

## 8. Wi‑Fi Video Transmission

After dual encoding succeeds, the 720p H.264 video is transmitted using a standard network stream.

Recommended:

```text
RTSP
```

Example video address:

```text
rtsp://192.168.30.10:8554/live
```

On the PC side you can use VLC, ffplay, QGroundControl, or a custom ground station program to view it.

ffplay test command:

```bash
ffplay -fflags nobuffer \
       -flags low_delay \
       -framedrop \
       rtsp://192.168.30.10:8554/live
```

When the Wi‑Fi network is congested, video transmission frames may be actively dropped, but this must not block local recording, YOLO, or flight controller communication.

> **As built:** RTSP is not in use. It was tried and the latency could not be
> brought down, so the current program streams MJPEG from MaixPy's
> `http.JpegStreamer` instead:
>
> ```text
> http://<board-ip>:8000/stream
> ```
>
> The control page relays the same stream on its own port so that page and
> video share an origin (see section 0):
>
> ```text
> http://<board-ip>:8080/stream
> ```
>
> The frame-dropping rule above still holds and is implemented: `push_frame()`
> in `tracking/main.py` swallows any streaming error and warns once, so a
> failing live view never takes down tracking.

## 9. YOLO Processing Flow

```text
Camera AI channel
    │
    ▼
Scale to 448×448
    │
    ▼
YOLO inference
    │
    ▼
Target filtering and tracking
    │
    ├── Bounding boxes sent to the video transmission display
    └── Target error sent to PX4 via MAVLink
```

Output data:

```text
Whether a target exists
Target class
Target confidence
Target center coordinates
Target box width and height
Target ID
Image timestamp
```

Normalized error:

```text
error_x = (target center X - image center X) / image half-width
error_y = (target center Y - image center Y) / image half-height
```

## 10. Flight Controller Communication

The MaixCAM2 communicates with PX4 over UART + MAVLink.

Recommended PX4 parameters:

```text
MAV_1_CONFIG  = TELEM2
MAV_1_MODE    = Onboard
SER_TEL2_BAUD = 115200
```

MaixCAM2 sends to PX4:

- Target valid status;
- Target center error;
- Target distance;
- Target confidence;
- Velocity or yaw setpoints.

PX4 returns to MaixCAM2:

- Flight mode;
- Attitude;
- Altitude;
- Local position;
- Battery status;
- Arming status.

The MaixCAM2 does not control motor PWM directly; final control is handled by PX4's internal controllers.

## 11. Remote Recording Control

The MaixCAM2 runs an HTTP control service.

Endpoints:

```text
POST /api/record/start
POST /api/record/stop
GET  /api/record/status
GET  /api/storage/status
GET  /api/record/files
```

Example access address:

```text
http://192.168.30.10:8000
```

Start recording from the PC:

```bash
curl -X POST http://192.168.30.10:8000/api/record/start
```

Stop recording:

```bash
curl -X POST http://192.168.30.10:8000/api/record/stop
```

Starting and stopping recording only controls whether VENC0's encoded data is written to the eMMC; it does not shut down the camera, YOLO, or the video transmission.

> **As built:** the control service is on **:8080**, not :8000 — :8000 belongs
> to `JpegStreamer`, which owns the port and has no route API. Recording is
> started and stopped through the same state endpoint as every other control,
> rather than through dedicated start/stop endpoints:
>
> ```text
> GET  /                                    control page (phone browser)
> GET  /api/state                           follow state + recording state
> POST /api/state                           partial command, e.g. {"recording": true}
> GET  /stream                              MJPEG relayed from :8000
> GET  /api/record/files                    finished recordings
> GET  /api/record/files/<name>/download    fetch one, supports HTTP Range
> ```
>
> Start recording:
>
> ```bash
> curl -X POST -d '{"recording": true}' http://<board-ip>:8080/api/state
> ```
>
> Stop:
>
> ```bash
> curl -X POST -d '{"recording": false}' http://<board-ip>:8080/api/state
> ```
>
> The paragraph above still holds: starting and stopping recording only
> controls whether encoded frames are written to disk. The camera, YOLO, the
> stream, and the flight-controller link are untouched.
>
> Three properties worth knowing before changing this code:
>
> - **Only the tracking loop touches files.** The web thread sets intent on a
>   `RecordState` and nothing more. If the web thread wrote frames too, a torn
>   file would be one race away, mid-flight.
> - **Files are `.part` until finalised**, then renamed. `list_recordings()`
>   hides `.part` files deliberately — listing one would let the phone download
>   half a flight and believe it had all of it. `Recorder.close()` runs from a
>   `finally`, so Ctrl‑C still finalises.
> - **Downloads are unauthenticated**, so a requested filename is matched
>   against an anchored pattern *and* re-checked to still resolve inside the
>   recordings directory. No arbitrary path ever reaches the filesystem.

## 12. Software Modules

```text
src/
├── camera_pipeline.cpp
├── record_encoder.cpp
├── stream_encoder.cpp
├── rtsp_server.cpp
├── yolo_worker.cpp
├── mavlink_manager.cpp
├── record_control.cpp
├── storage_manager.cpp
├── network_manager.cpp
├── watchdog.cpp
└── main.cpp
```

Module functions:

- `camera_pipeline`: initializes the camera and the three image channels;
- `record_encoder`: 4K H.265 encoding and eMMC recording;
- `stream_encoder`: 720p H.264 encoding;
- `rtsp_server`: Wi‑Fi video output;
- `yolo_worker`: 448×448 object detection;
- `mavlink_manager`: communication with PX4;
- `record_control`: remote recording control;
- `storage_manager`: recording segmentation and capacity management;
- `network_manager`: Wi‑Fi status and disconnection recovery;
- `watchdog`: memory, temperature, and program fault monitoring.

> **As built**, none of these C++ modules exist. The current program is Python:
>
> ```text
> tracking/
> ├── main.py             capture -> YOLO -> track -> overlay -> stream + record
> ├── tracker_core.py     identity-aware tracking, no maix imports
> ├── control_server.py   control page, JSON API, stream relay, downloads
> ├── recorder.py         board-local .mjpeg recording
> └── test_*.py           run on a laptop, no board or camera needed
> ```
>
> `tracker_core.py` and `recorder.py` import nothing from `maix` on purpose, so
> their tests run anywhere. `watchdog.cpp` above has one counterpart today: a
> control-link watchdog in `control_server.py` that disables following if the
> phone stops making contact. Memory and temperature monitoring do not exist.

## 13. Task Priorities

```text
Highest priority: PX4 communication and safety state
High priority: 4K local recording
Medium priority: YOLO detection
Low priority: 720p Wi-Fi video transmission
```

When the Wi‑Fi signal is poor or the network is congested:

```text
The video transmission may reduce frame rate or drop frames
It must not block 4K recording
It must not block YOLO
It must not block flight controller communication
```

## 14. Fallback Plan

If the MaixCAM2 1GB cannot stably run dual encoding and YOLO at the same time, fall back to:

```text
4K H.265 ──> eMMC local recording
448×448 ──> YOLO detection
Low-resolution image ──> MaixVision debug preview
UART/MAVLink ──> PX4
```

The fallback plan does not use a second standard H.264 encoding path; it only provides a low-frame-rate debug view.

Another fallback approach is to use a single stream:

```text
1080p H.264
    ├── Local recording
    └── Wi-Fi video transmission
```

## 15. Implementation Steps

1. Complete 4K camera and eMMC recording tests;
2. Complete the single-path 720p H.264 video transmission test;
3. Verify the low-level dual VENC channels;
4. Get dual encoding running simultaneously;
5. Add 448×448 YOLO;
6. Add UART/MAVLink;
7. Add HTTP recording control;
8. Complete Wi‑Fi disconnection recovery;
9. Run at full load continuously for 1 hour;
10. Complete static, motor-running, and tethered flight tests.

## 16. Final Configuration

```text
Device: MaixCAM2 1GB 4K version
Storage: onboard eMMC
AI input: 448×448
Local recording: 4K H.265, 20fps, 10–12Mbps
Wi-Fi video transmission: 720p H.264, 20fps, 1.5–2Mbps
Flight controller communication: UART + MAVLink, 115200
Recording control: HTTP interface
Software implementation: MaixCDK/C++ dual encoding
Fallback preview: MaixVision low-resolution preview
```

Final route:

```text
4K camera
    │
    ▼
MaixCAM2 1GB
    ├── VENC0: 4K H.265 ──> eMMC recording
    ├── VENC1: 720p H.264 ──> Wi-Fi video transmission
    ├── 448×448 ──> YOLO detection
    └── UART/MAVLink ──> PX4 flight controller
```
