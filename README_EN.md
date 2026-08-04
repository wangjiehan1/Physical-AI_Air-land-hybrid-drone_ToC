# MaixCAM2 Mini Quad/Rover Web Follow V3.2

Web UI:

```text
http://BOARD_IP:8080/
```

MJPEG:

```text
http://BOARD_IP:8000/stream
```

Features:

- Ground/Air asynchronous transition state machine
- Ground Rover vx/vy following
- Air gimbal-level velocity/yaw-rate following
- Air fixed-altitude z + horizontal velocity + yaw-rate following
- height slider and clickable target point
- Start Follow and HOLD
- 2-second browser control lease watchdog
- automatic arm/takeoff and land/disarm during domain transitions
- MAVLink Gimbal v2
- bidirectional QGC UDP bridge

Install:

```bash
cd /root/maixcam2_px4_person_follow_frontend_v32
chmod +x *.sh
./install.sh
./run_foreground.sh
```

Read `README_CN.md` and `FRONTEND_API_CN.md` before powered testing.
