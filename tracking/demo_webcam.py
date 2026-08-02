# Laptop webcam simulation

import time

import cv2
from ultralytics import YOLO

from tracker_core import Detection, PersonTracker, TrackerConfig

PERSON_CLASS_ID = 0   # COCO "person"
DET_CONF_TH = 0.30    # low YOLO gate; tracker_core applies its own gates on top


def main() -> None:
    model = YOLO("yolo11n.pt")  # downloads automatically on first run

    cap = cv2.VideoCapture(0)
    if not cap.isOpened():
        raise RuntimeError("Could not open webcam (index 0)")

    ok, frame = cap.read()
    if not ok:
        raise RuntimeError("Could not read a frame from the webcam")
    frame_h, frame_w = frame.shape[:2]

    cfg = TrackerConfig()
    tracker = PersonTracker(cfg, frame_w, frame_h)

    while True:
        ok, frame = cap.read()
        if not ok:
            break
        ts_ms = int(time.time() * 1000)

        results = model.predict(frame, verbose=False, conf=DET_CONF_TH)[0]
        persons: list[Detection] = []
        for box in results.boxes:
            if int(box.cls[0]) != PERSON_CLASS_ID:
                continue
            x1, y1, x2, y2 = box.xyxy[0].tolist()
            persons.append(Detection(x1, y1, x2 - x1, y2 - y1, float(box.conf[0])))

        report = tracker.update(frame, persons, ts_ms)

        # ---- overlay: grey = all persons, yellow = search window, green = locked target ----
        for d in persons:
            cv2.rectangle(frame, (int(d.x), int(d.y)),
                           (int(d.x + d.w), int(d.y + d.h)), (160, 160, 160), 1)
        if tracker.state is not None:
            cx, cy, w, h = tracker.state
            side = tracker.search_side()
            # yellow box sits on the PREDICTED center, so you can see whether the
            # velocity guess is keeping up with you or trailing behind
            sx, sy = tracker.search_center()
            cv2.rectangle(frame, (int(sx - side / 2), int(sy - side / 2)),
                           (int(sx + side / 2), int(sy + side / 2)), (0, 255, 255), 1)
            if report.present:
                cv2.rectangle(frame, (int(cx - w / 2), int(cy - h / 2)),
                               (int(cx + w / 2), int(cy + h / 2)), (0, 255, 0), 3)
                cv2.putText(frame, "id%d %.2f" % (report.target_id, report.conf),
                            (int(cx - w / 2), max(0, int(cy - h / 2) - 8)),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 0), 1)
        cv2.putText(frame, "%s err=(%+.2f,%+.2f)" %
                    (report.state, report.error_x, report.error_y),
                    (4, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 1)
        cv2.putText(frame, "v=(%+.0f,%+.0f) px/s  lost=%d" %
                    (tracker.vx, tracker.vy, tracker.lost_frames),
                    (4, 44), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 1)

        cv2.imshow("tracker demo", frame)
        if cv2.waitKey(1) & 0xFF == ord("q"):
            break

    cap.release()
    cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
