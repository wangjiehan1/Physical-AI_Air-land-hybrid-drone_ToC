import time

from maix import app, camera, display, image, nn
from maix import sys as maix_sys  # aliased so it doesn't shadow Python's own sys

MODEL_PATH = "/root/models/yolo11n.mud"
REPORT_EVERY_S = 2.0

# Using 640x480 format cause that's what they expect
detector = nn.YOLO11(model=MODEL_PATH)
cam = camera.Camera(detector.input_width(), detector.input_height(), detector.input_format())
disp = display.Display()

# Verify
print(f"model  : {MODEL_PATH}")
print(f"input  : {detector.input_width()}x{detector.input_height()}")
print(f"classes: {len(detector.labels)}")


def worst_of(readings: dict) -> float:
    """maix.sys returns per-core dicts; for a health check we only want the worst one."""
    return max(readings.values()) if readings else float("nan")


frames = 0
last_report = time.time()

while not app.need_exit():
    img = cam.read()
    objs = detector.detect(img, conf_th=0.5, iou_th=0.45) 
    for obj in objs:
        img.draw_rect(obj.x, obj.y, obj.w, obj.h, color=image.COLOR_RED)
        img.draw_string(obj.x, obj.y, f"{detector.labels[obj.class_id]}: {obj.score:.2f}")
    disp.show(img)

    frames += 1
    elapsed = time.time() - last_report
    if elapsed >= REPORT_EVERY_S:
        mem = maix_sys.memory_info()
        # ram -> ordinary linux memory
        # cmm -> contiguous media memory
        print(
            f"fps={frames / elapsed:5.1f}  "
            f"objs={len(objs):2d}  "
            f"ram={maix_sys.bytes_to_human(mem['used'])}/{maix_sys.bytes_to_human(mem['total'])}  "
            f"cmm={maix_sys.bytes_to_human(mem['cmm_used'])}/{maix_sys.bytes_to_human(mem['cmm_total'])}  "
            f"npu={worst_of(maix_sys.npu_usage()):.0f}%  "
            f"temp={worst_of(maix_sys.cpu_temp()):.1f}C"
        )
        frames = 0
        last_report = time.time()
