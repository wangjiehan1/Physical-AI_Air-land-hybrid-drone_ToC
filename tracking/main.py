"""Person-follow tracker with a live MJPEG stream (MaixCAM2 / MaixPy).

Same tracking as person_tracker.py, served over HTTP instead of only shown on
the LCD. MJPEG, not RTSP -- RTSP was unfixably laggy.

Run on the board:  python main.py
Watch:             http://<board-ip>:8000
Control + record:  http://<board-ip>:8080

REC on the control page writes an .mjpeg to /root/recordings on the board and,
separately, records on the phone. Two copies of every flight, because losing
the footage is the one failure nobody can re-fly.
"""

import os
import sys
from typing import Optional

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from maix import app, camera, display, http, image, nn, time  # noqa: E402
from control_server import (  # noqa: E402
    CONTROL_PORT, FollowState, start_control_server,
)
from recorder import RecordState, Recorder  # noqa: E402
from tracker_core import (  # noqa: E402
    Detection, PersonTracker, TargetReport, TrackerConfig,
)

MODEL_PATH = "/root/models/yolo11n.mud"
PERSON_CLASS_ID = 0          # COCO "person"
DET_CONF_TH = 0.30           # low YOLO gate; the tracker applies its own gates
DET_IOU_TH = 0.45
REPORT_EVERY_S = 0.5
FPS_WINDOW_S = 2.0

# Raise if to_jpeg() costs enough fps to hurt tracking -- the stream is the
# expendable half. The recording rides the same encode, so raising this thins
# the saved file by the same factor.
STREAM_EVERY_N = 1

# to_jpeg() returns an Image, not bytes, and the method that unwraps it is
# named differently across MaixPy builds -- tools/board-probes/probe_jpeg_bytes.py
# exists to find out which. Resolved once at startup against a real frame.
JPEG_BYTE_ACCESSORS = ("to_bytes", "tobytes", "get_bytes", "to_str")

# Board measurement: the to_jpeg() default of 95 costs 74KB/frame, i.e. ~18Mbps
# of Wi-Fi and 267MB/min once recording writes the same bytes to disk. 85 halves
# both and the difference is not visible at 640x480. Below ~75 it starts to show
# on the overlay text.
JPEG_QUALITY = 85

COLOR_TARGET = image.Color.from_rgb(0, 255, 0)
COLOR_OTHER = image.Color.from_rgb(160, 160, 160)
COLOR_SEARCH = image.Color.from_rgb(255, 255, 0)
COLOR_TEXT = image.Color.from_rgb(255, 255, 255)

_warned = set()


def warn_once(key: str, message: str) -> None:
    """Print a degradation warning the first time only, then stay quiet."""
    if key not in _warned:
        _warned.add(key)
        print("WARNING: " + message)


def send_to_fc(report: TargetReport, command: dict) -> None:
    """Hand the target record and the phone's commands to the flight link.

    TODO: real MAVLink layer (docs section 10) -- target-valid flag, center
    error and confidence to PX4 over UART @ 115200.

    `command` is one frame's snapshot of the phone state: follow_enabled,
    mode, domain, height_m. Passed through untouched -- their physical
    interpretation is the MAVLink side's call, not the tracker's. The one
    binding rule is `follow_enabled`: when False, send nothing that moves the
    drone, whatever the tracker reports.
    """
    pass


def to_cv(img):
    """maix Image -> BGR numpy array, or None if conversion failed.

    None disables appearance matching for the whole run: histograms go None,
    similarity flattens to 0.5, and global re-acquire can never fire. Large and
    invisible, hence the warning and the NOCV marker on the overlay.
    """
    try:
        return image.image2cv(img, ensure_bgr=True, copy=False)
    except Exception as e:
        warn_once("cv", "image2cv failed (%s: %s) -- appearance matching is "
                        "DISABLED, tracker is motion+size only and cannot "
                        "re-acquire a lost target." % (type(e).__name__, e))
        return None


def find_jpeg_accessor(jpg) -> Optional[str]:
    """Which method gets raw bytes out of a to_jpeg() result, if any.

    Insists on real JPEG bytes rather than trusting the name: a to_str() that
    hands back a str would be written to a binary file happily enough by some
    builds and produce a file that decodes to nothing.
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


def encode_jpeg(img, accessor: Optional[str]):
    """Encode one frame once. Returns (jpeg Image, raw bytes), either may be None.

    Shared deliberately between the stream and the recorder: the encode costs
    more than either consumer, and doing it twice comes out of tracking fps.
    """
    try:
        jpg = img.to_jpeg(quality=JPEG_QUALITY)
    except Exception as e:
        warn_once("encode", "to_jpeg failed (%s: %s) -- live view and board "
                            "recording are off, tracking continues."
                            % (type(e).__name__, e))
        return None, None

    if accessor is None:
        return jpg, None
    try:
        return jpg, getattr(jpg, accessor)()
    except Exception as e:
        warn_once("jpegbytes", "%s() failed (%s: %s) -- board recording is off, "
                               "stream and tracking continue."
                               % (accessor, type(e).__name__, e))
        return jpg, None


def push_frame(stream, jpg) -> None:
    """Publish one already-encoded frame to the MJPEG stream. Never fatal.

    The live view is the lowest-priority consumer (docs section 13); losing it
    must not take down the tracking that actually flies the drone.
    """
    try:
        stream.write(jpg)
    except Exception as e:
        warn_once("stream", "stream write failed (%s: %s) -- live view is off, "
                            "tracking continues." % (type(e).__name__, e))


def draw_overlay(img, persons, tracker: PersonTracker, report: TargetReport,
                 fps: float, state: FollowState) -> None:
    for d in persons:
        img.draw_rect(int(d.x), int(d.y), int(d.w), int(d.h),
                      color=COLOR_OTHER, thickness=1)

    if tracker.state is not None:
        cx, cy, w, h = tracker.state
        side = tracker.search_side()
        sx, sy = tracker.search_center()   # predicted, i.e. where it looked
        img.draw_rect(int(sx - side / 2), int(sy - side / 2),
                      int(side), int(side), color=COLOR_SEARCH, thickness=1)
        if report.present:
            img.draw_rect(int(cx - w / 2), int(cy - h / 2), int(w), int(h),
                          color=COLOR_TARGET, thickness=3)
            img.draw_string(int(cx - w / 2), max(0, int(cy - h / 2) - 16),
                            "id%d %.2f" % (report.target_id, report.conf),
                            color=COLOR_TARGET)

    img.draw_string(4, 4, "%s fps=%.1f err=(%+.2f,%+.2f)%s" %
                    (report.state, fps, report.error_x, report.error_y,
                     " NOCV" if "cv" in _warned else ""),
                    color=COLOR_TEXT)
    img.draw_string(4, 24, "v=(%+.0f,%+.0f) px/s  lost=%d" %
                    (tracker.vx, tracker.vy, tracker.lost_frames),
                    color=COLOR_TEXT)
    img.draw_string(4, 44, state.hud_line(), color=COLOR_TEXT)


def main() -> None:
    detector = nn.YOLO11(model=MODEL_PATH)
    cam = camera.Camera(detector.input_width(), detector.input_height(),
                        detector.input_format())
    disp = display.Display()

    stream = http.JpegStreamer()
    stream.start()
    print("STREAM http://%s:%s" % (stream.host(), stream.port()))

    # One throwaway frame, purely to learn how this build hands back JPEG bytes.
    # No accessor means no board recording, so the REC button never appears --
    # better than a button that silently saves nothing.
    accessor = find_jpeg_accessor(cam.read().to_jpeg(quality=JPEG_QUALITY))
    rec_state, recorder = RecordState(), None
    if accessor is None:
        print("WARNING: no byte accessor on to_jpeg() -- board recording "
              "unavailable, phone-side recording still works.")
    else:
        recorder = Recorder()
        print("RECORD %s (via %s())" % (recorder.directory, accessor))

    state = FollowState()
    if start_control_server(state, stream_port=int(stream.port()),
                            rec_state=rec_state,
                            recorder=recorder) is not None:
        print("CONTROL http://%s:%d" % (stream.host(), CONTROL_PORT))

    tracker = PersonTracker(TrackerConfig(), detector.input_width(),
                            detector.input_height())

    frames = 0
    frame_i = 0
    fps = 0.0
    fps_t0 = time.ticks_s()
    last_report = fps_t0

    try:
        while not app.need_exit():
            img = cam.read()
            # timestamp at capture, not after detect() -- inference time varies
            # and velocity is px/second off these timestamps
            ts_ms = time.ticks_ms()

            objs = detector.detect(img, conf_th=DET_CONF_TH, iou_th=DET_IOU_TH)
            persons = [Detection(o.x, o.y, o.w, o.h, o.score)
                       for o in objs if o.class_id == PERSON_CLASS_ID]

            report = tracker.update(to_cv(img), persons, ts_ms)

            # Watchdog before send_to_fc, so a command from a phone that has
            # since gone silent never reaches the flight controller.
            if state.enforce_link_watchdog():
                print("WARNING: control link lost -- follow disabled.")
            send_to_fc(report, state.snapshot())

            state.publish(fps, report.state, report.error_x, report.error_y,
                          report.present)
            draw_overlay(img, persons, tracker, report, fps, state)

            # encoded after the overlay, so the browser and the recording both
            # see what the LCD sees
            frame_i += 1
            if frame_i % STREAM_EVERY_N == 0:
                jpg, jpeg = encode_jpeg(img, accessor)
                if jpg is not None:
                    push_frame(stream, jpg)
                if recorder is not None:
                    recorder.sync(rec_state, jpeg)
            disp.show(img)

            frames += 1
            now = time.ticks_s()
            if now - fps_t0 >= FPS_WINDOW_S:
                fps = frames / (now - fps_t0)
                frames = 0
                fps_t0 = now
            if now - last_report >= REPORT_EVERY_S:
                print(report.line())
                last_report = now
    finally:
        # Ctrl-C, a crash, or a clean exit all land here. An open .part is the
        # one thing the whole recording design exists to avoid.
        if recorder is not None:
            recorder.close()


if __name__ == "__main__":
    main()
