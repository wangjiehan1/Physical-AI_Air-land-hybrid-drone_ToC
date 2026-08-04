#!/usr/bin/env python3
"""Person tracking, MJPEG, mobile API, Ground/Air follow and PX4 bridge."""

import os
import signal
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from maix import app, camera, display, http, image, nn, time  # noqa: E402

import config  # noqa: E402
from control_api import start_control_server  # noqa: E402
from control_state import SharedControlState  # noqa: E402
from follow_manager import FollowManager  # noqa: E402
from gimbal_controller import GimbalController  # noqa: E402
from px4_link import Px4Link  # noqa: E402
from recorder import RecordState, Recorder  # noqa: E402
from tracker_core import Detection, PersonTracker, TrackerConfig  # noqa: E402
from visual_velocity_controller import VisualVelocityController  # noqa: E402


COLOR_TARGET = image.Color.from_rgb(0, 255, 0)
COLOR_OTHER = image.Color.from_rgb(160, 160, 160)
COLOR_SEARCH = image.Color.from_rgb(255, 255, 0)
COLOR_TEXT = image.Color.from_rgb(255, 255, 255)
COLOR_REFERENCE = image.Color.from_rgb(0, 255, 255)
COLOR_BAD = image.Color.from_rgb(255, 80, 80)
COLOR_HOLD = image.Color.from_rgb(255, 180, 0)

_running = True
_warned = set()


def handle_exit(signum, frame):
    del signum, frame
    global _running
    _running = False


def warn_once(key, message):
    if key not in _warned:
        _warned.add(key)
        print("WARNING: " + message)


def to_cv(img):
    try:
        return image.image2cv(img, ensure_bgr=True, copy=False)
    except Exception as exc:
        warn_once(
            "cv",
            "image2cv failed ({}: {}) -- appearance matching disabled.".format(
                type(exc).__name__,
                exc,
            ),
        )
        return None


# to_jpeg() returns an Image, not bytes, and the method that unwraps it is
# named differently across MaixPy builds. Resolved once at startup.
JPEG_BYTE_ACCESSORS = ("to_bytes", "tobytes", "get_bytes", "to_str")


def find_jpeg_accessor(jpg):
    """Which method gets raw bytes out of a to_jpeg() result, if any.

    Checks the bytes rather than trusting the name: a to_str() returning a str
    would be written happily and produce a file that decodes to nothing.
    """
    for name in JPEG_BYTE_ACCESSORS:
        method = getattr(jpg, name, None)
        if method is None:
            continue
        try:
            data = method()
        except Exception:
            continue
        if isinstance(data, (bytes, bytearray)) and data[:2] == b"\xff\xd8":
            return name
    return None


def encode_jpeg(img, accessor):
    """Encode one frame once. Returns (jpeg Image, raw bytes); either may be None.

    Shared between the stream and the recorder deliberately -- the encode costs
    more than either consumer, and doing it twice comes out of tracking fps.
    """
    try:
        jpg = img.to_jpeg()
    except Exception as exc:
        warn_once(
            "encode",
            "to_jpeg failed ({}: {}) -- live view and recording off, "
            "vision and PX4 continue.".format(type(exc).__name__, exc),
        )
        return None, None

    if accessor is None:
        return jpg, None
    try:
        return jpg, getattr(jpg, accessor)()
    except Exception as exc:
        warn_once(
            "jpegbytes",
            "{}() failed ({}: {}) -- recording off, stream continues.".format(
                accessor, type(exc).__name__, exc
            ),
        )
        return jpg, None


def push_frame(stream, jpg):
    if stream is None or jpg is None:
        return
    try:
        stream.write(jpg)
    except Exception as exc:
        warn_once(
            "mjpeg",
            "MJPEG failed ({}: {}) -- vision and PX4 continue.".format(
                type(exc).__name__,
                exc,
            ),
        )


def draw_target_point(img, width, height, control):
    x = int(control["target_point_x"] * width)
    y = int(control["target_point_y"] * height)
    size = 12
    img.draw_rect(
        x - size // 2,
        y - size // 2,
        size,
        size,
        color=COLOR_REFERENCE,
        thickness=2,
    )
    img.draw_string(
        max(0, x + 8),
        max(0, y - 8),
        "TARGET",
        color=COLOR_REFERENCE,
    )


def draw_overlay(
    img,
    persons,
    tracker,
    report,
    fps,
    shared_snapshot,
    width,
    height,
):
    for detection in persons:
        img.draw_rect(
            int(detection.x),
            int(detection.y),
            int(detection.w),
            int(detection.h),
            color=COLOR_OTHER,
            thickness=1,
        )

    control = shared_snapshot["control"]
    vehicle = shared_snapshot["vehicle"]
    operation = shared_snapshot["operation"]
    setpoint = shared_snapshot["setpoint"]
    gimbal = shared_snapshot["gimbal"]

    draw_target_point(
        img,
        width,
        height,
        {
            "target_point_x": control["target_point"]["x"],
            "target_point_y": control["target_point"]["y"],
        },
    )

    if tracker.state is not None:
        cx, cy, box_w, box_h = tracker.state
        side = tracker.search_side()
        sx, sy = tracker.search_center()

        img.draw_rect(
            int(sx - side / 2),
            int(sy - side / 2),
            int(side),
            int(side),
            color=COLOR_SEARCH,
            thickness=1,
        )

        if report.present:
            img.draw_rect(
                int(cx - box_w / 2),
                int(cy - box_h / 2),
                int(box_w),
                int(box_h),
                color=COLOR_TARGET,
                thickness=3,
            )
            img.draw_string(
                int(cx - box_w / 2),
                max(0, int(cy - box_h / 2) - 16),
                "id{} {:.2f}".format(report.target_id, report.conf),
                color=COLOR_TARGET,
            )

    follow_color = (
        COLOR_TARGET
        if control["follow_state"] == "following"
        else COLOR_HOLD
    )

    img.draw_string(
        4,
        4,
        "{} fps={:.1f}{}".format(
            report.state,
            fps,
            " NOCV" if "cv" in _warned else "",
        ),
        color=COLOR_TEXT,
    )
    img.draw_string(
        4,
        24,
        "{} {} {}".format(
            control["desired_domain"],
            control["air_mode"] if control["desired_domain"] == "air" else "ground_follow",
            control["follow_state"],
        ),
        color=follow_color,
    )
    img.draw_string(
        4,
        44,
        "PX4 {} {} {} shape={}".format(
            "OK" if vehicle["connected"] else "OFF",
            vehicle["flight_mode"],
            "ARM" if vehicle["armed"] else "SAFE",
            vehicle["actual_shape"],
        ),
        color=COLOR_REFERENCE if vehicle["connected"] else COLOR_BAD,
    )
    img.draw_string(
        4,
        64,
        "v=({:+.2f},{:+.2f},{:+.2f}) yaw={:+.2f}".format(
            setpoint["vx"],
            setpoint["vy"],
            setpoint["vz"],
            setpoint["yaw_rate"],
        ),
        color=COLOR_TEXT,
    )
    img.draw_string(
        4,
        84,
        "h={}/{}m gimbal={:+.1f}deg".format(
            "-" if vehicle["height_m"] is None else "{:.1f}".format(vehicle["height_m"]),
            "{:.1f}".format(control["height_m"]),
            gimbal["pitch_deg"],
        ),
        color=COLOR_TEXT,
    )
    if operation["type"] != "none":
        img.draw_string(
            4,
            104,
            "OP {} {} {:.0f}%".format(
                operation["type"],
                operation["stage"],
                operation["progress"] * 100.0,
            ),
            color=COLOR_HOLD,
        )


def start_mjpeg():
    if not config.MJPEG_ENABLED:
        print("[MJPEG] disabled")
        return None

    stream = http.JpegStreamer()
    stream.start()
    print(
        "[MJPEG] http://{}:{}/stream".format(
            stream.host(),
            stream.port(),
        )
    )
    return stream


def main():
    signal.signal(signal.SIGINT, handle_exit)
    signal.signal(signal.SIGTERM, handle_exit)

    detector = nn.YOLO11(model=config.MODEL_PATH)
    width = detector.input_width()
    height = detector.input_height()

    cam = camera.Camera(width, height, detector.input_format())
    disp = display.Display() if config.DISPLAY_ENABLED else None
    stream = start_mjpeg()

    tracker = PersonTracker(TrackerConfig(), width, height)

    # One throwaway frame, purely to learn how this build hands back JPEG bytes.
    # No accessor means no recording, and the REC button never appears.
    accessor = find_jpeg_accessor(cam.read().to_jpeg())
    rec_state, recorder = RecordState(), None
    if accessor is None:
        print("[REC] WARNING: no byte accessor on to_jpeg() -- recording off")
    else:
        recorder = Recorder()
        print("[REC] {} (via {}())".format(recorder.directory, accessor))

    shared_state = SharedControlState()
    px4 = Px4Link()
    controller = VisualVelocityController(px4, shared_state)
    gimbal = GimbalController(px4, shared_state)
    manager = FollowManager(px4, controller, shared_state)
    control_server = None

    frames = 0
    frame_index = 0
    fps = 0.0
    fps_t0 = time.ticks_s()
    last_report = fps_t0

    try:
        px4.start(wait_heartbeat=False)
        controller.start()
        gimbal.start()
        manager.start()
        control_server = start_control_server(manager, shared_state,
                                              rec_state=rec_state,
                                              recorder=recorder)

        print("[APP] V3.2 web control started")

        while _running and not app.need_exit():
            img = cam.read()
            timestamp_ms = time.ticks_ms()

            objects = detector.detect(
                img,
                conf_th=config.DET_CONF_TH,
                iou_th=config.DET_IOU_TH,
            )
            persons = [
                Detection(obj.x, obj.y, obj.w, obj.h, obj.score)
                for obj in objects
                if obj.class_id == config.PERSON_CLASS_ID
            ]

            report = tracker.update(to_cv(img), persons, timestamp_ms)

            controller.update(report, width, height)
            gimbal.update(report, height)

            px4_state = px4.state_snapshot()
            shared_state.publish_vehicle(px4_state)
            shared_state.publish_tracking(
                present=report.present,
                target_id=report.target_id,
                confidence=report.conf,
                tracker_state=report.state,
                center_x_norm=float(report.cx or 0.0) / width,
                center_y_norm=float(report.cy or 0.0) / height,
                bbox_height_ratio=float(report.h or 0.0) / height,
                fps=fps,
            )

            snapshot = shared_state.to_dict()
            draw_overlay(
                img,
                persons,
                tracker,
                report,
                fps,
                snapshot,
                width,
                height,
            )

            frame_index += 1
            if frame_index % max(1, config.MJPEG_STREAM_EVERY_N) == 0:
                jpg, jpeg = encode_jpeg(img, accessor)
                push_frame(stream, jpg)
                if recorder is not None:
                    recorder.sync(rec_state, jpeg)

            if disp is not None:
                disp.show(img)

            frames += 1
            now = time.ticks_s()
            if now - fps_t0 >= config.FPS_WINDOW_S:
                fps = frames / (now - fps_t0)
                frames = 0
                fps_t0 = now

            if now - last_report >= config.REPORT_EVERY_S:
                op = snapshot["operation"]
                ctl = snapshot["control"]
                sp = snapshot["setpoint"]
                print(
                    "{} | {}:{}:{} px4={} shape={} mode={} "
                    "sp=({:+.2f},{:+.2f},{:+.2f},{:+.2f}) "
                    "op={}:{} gcs={}/{}".format(
                        report.line(),
                        ctl["desired_domain"],
                        ctl["air_mode"],
                        ctl["follow_state"],
                        snapshot["vehicle"]["connected"],
                        snapshot["vehicle"]["actual_shape"],
                        snapshot["vehicle"]["flight_mode"],
                        sp["vx"],
                        sp["vy"],
                        sp["vz"],
                        sp["yaw_rate"],
                        op["type"],
                        op["stage"],
                        snapshot["vehicle"]["gcs_tx_packets"],
                        snapshot["vehicle"]["gcs_rx_packets"],
                    )
                )
                last_report = now

    finally:
        if recorder is not None:
            recorder.close()

        if control_server is not None:
            try:
                control_server.shutdown()
                control_server.server_close()
            except Exception:
                pass

        manager.stop()
        controller.stop()
        gimbal.stop()
        px4.stop()

        if stream is not None:
            try:
                stream.stop()
            except Exception:
                pass

        try:
            cam.close()
        except Exception:
            pass

        print("[APP] stopped")


if __name__ == "__main__":
    main()
