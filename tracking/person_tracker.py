"""MaixCAM2 person-follow tracker (MaixPy).

YOLO11n person detection + MixFormerV2-style single-target tracking
(see tracker_core.py for the method). Per frame it produces the section-9
target record and the normalized center error (error_x, error_y) that the
future mavlink_manager will forward to PX4.

Run on the device:
    scp tracking/tracker_core.py tracking/person_tracker.py root@<cam-ip>:/root/tracking/
    ssh root@<cam-ip> "cd /root/tracking && python person_tracker.py"

Same conventions as ram_test/yolo_worker.py: camera resolution comes from the
model, only the latest frame is processed (section 6), display goes to the
on-board LCD.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from maix import app, camera, display, image, nn, time  # noqa: E402
from tracker_core import Detection, PersonTracker, TrackerConfig  # noqa: E402

MODEL_PATH = "/root/models/yolo11n.mud"
PERSON_CLASS_ID = 0          # COCO "person"
DET_CONF_TH = 0.30           # low YOLO gate; the tracker applies its own gates
DET_IOU_TH = 0.45
REPORT_EVERY_S = 0.5

COLOR_TARGET = image.Color.from_rgb(0, 255, 0)
COLOR_OTHER = image.Color.from_rgb(160, 160, 160)
COLOR_SEARCH = image.Color.from_rgb(255, 255, 0)
COLOR_TEXT = image.Color.from_rgb(255, 255, 255)


def send_to_fc(report):
    """Hand the target record to the flight-control link.

    TODO: replace with the real MAVLink layer (mavlink_manager, section 10):
    MaixCAM2 -> PX4 target-valid flag, center error, confidence over
    UART @ 115200. Until then this is a no-op hook.
    """
    pass


_cv_failed = False           # sticky: appearance matching degraded, shown on LCD


def to_cv(img):
    """maix.image.Image -> BGR numpy array, or None if conversion failed.

    Returning None here silently disables appearance matching for the whole
    run: every histogram becomes None, _hist_sim falls back to a flat 0.5, and
    global re-acquire can never fire (it needs > reacquire_sim_th). That is a
    large, invisible behavior change, so the first failure is reported with its
    cause and the overlay is marked NOCV from then on.
    """
    global _cv_failed
    try:
        return image.image2cv(img, ensure_bgr=True, copy=False)
    except Exception as e:
        if not _cv_failed:
            _cv_failed = True
            print("WARNING: image2cv failed (%s: %s) -- appearance matching is "
                  "DISABLED, tracker is motion+size only and cannot re-acquire "
                  "a lost target." % (type(e).__name__, e))
        return None


def main():
    detector = nn.YOLO11(model=MODEL_PATH)
    cam = camera.Camera(detector.input_width(), detector.input_height(),
                        detector.input_format())
    disp = display.Display()

    cfg = TrackerConfig()
    tracker = PersonTracker(cfg, detector.input_width(), detector.input_height())

    last_report = time.ticks_s()
    frames = 0
    fps = 0.0
    fps_t0 = time.ticks_s()

    while not app.need_exit():
        img = cam.read()
        ts_ms = time.ticks_ms()

        objs = detector.detect(img, conf_th=DET_CONF_TH, iou_th=DET_IOU_TH)
        persons = [Detection(o.x, o.y, o.w, o.h, o.score)
                   for o in objs if o.class_id == PERSON_CLASS_ID]

        report = tracker.update(to_cv(img), persons, ts_ms)
        send_to_fc(report)

        # ---- overlay ----
        for d in persons:
            img.draw_rect(int(d.x), int(d.y), int(d.w), int(d.h),
                          color=COLOR_OTHER, thickness=1)
        if tracker.state is not None:
            cx, cy, w, h = tracker.state
            side = tracker.search_side()
            # search box is drawn at the predicted center, which is where the
            # tracker actually looked this frame
            sx, sy = tracker.search_center()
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
                         " NOCV" if _cv_failed else ""),
                        color=COLOR_TEXT)
        disp.show(img)

        # ---- stats ----
        frames += 1
        now = time.ticks_s()
        if now - fps_t0 >= 2.0:
            fps = frames / (now - fps_t0)
            frames = 0
            fps_t0 = now
        if now - last_report >= REPORT_EVERY_S:
            print(report.line())
            last_report = now


if __name__ == "__main__":
    main()
