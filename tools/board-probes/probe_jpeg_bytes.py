"""Probe A: can the streamed JPEG be teed into a file for free?

The dual-recording plan assumes main.py can call to_jpeg() once and hand the
same bytes to both JpegStreamer and a file. Three things have to hold:

  1. to_jpeg() exposes raw bytes somehow -- which method?
  2. one frame is small enough that MB/min is survivable
  3. neither to_jpeg() nor the file write costs meaningful fps

No YOLO here on purpose. The absolute fps is not the question; the delta
between the three phases is.

Run through maixpy-skill. Keep this as a standalone probe; it is not runtime code.
"""

import os
from typing import Optional, Tuple

from maix import app, camera, image, time

WIDTH = 640
HEIGHT = 480
PHASE_S = 5.0
SCRATCH_PATH = "/root/probe_a.mjpeg"

# Names to try for getting bytes out of a JPEG Image, best guess first.
BYTE_ACCESSORS = ("to_bytes", "tobytes", "get_bytes", "to_str")

# 95 is the to_jpeg() default and the reason frames measured ~75KB.
QUALITY_LEVELS = (95, 85, 75, 60)
QUALITY_SAMPLE_FRAMES = 10


def result(name: str, value) -> None:
    print("RESULT %s=%s" % (name, value))


def find_byte_accessor(jpg) -> Tuple[Optional[str], int]:
    """Return (working method name, byte length), or (None, 0).

    Reported rather than assumed: if none of these work the whole tee design
    is wrong and we need a different route to the bytes.
    """
    print("jpeg object attrs: %s"
          % [a for a in dir(jpg) if not a.startswith("_")])
    for name in BYTE_ACCESSORS:
        fn = getattr(jpg, name, None)
        if fn is None:
            continue
        try:
            data = fn()
        except Exception as e:
            print("  %s() raised %s: %s" % (name, type(e).__name__, e))
            continue
        if data:
            return name, len(data)
    return None, 0


def probe_quality(cam, accessor: str) -> None:
    """JPEG size against quality setting.

    Board measurement said 75KB/frame, i.e. ~268 MB/min -- to_jpeg() defaults
    to quality 95. One setting serves both the recording and the Wi-Fi stream
    because they share the same bytes, so this trades file size, phone download
    time and stream bandwidth together.
    """
    for q in QUALITY_LEVELS:
        total = 0
        try:
            for _ in range(QUALITY_SAMPLE_FRAMES):
                total += len(getattr(cam.read().to_jpeg(quality=q), accessor)())
        except Exception as e:
            print("  to_jpeg(quality=%d) raised %s: %s -- quality is not "
                  "tunable via this API" % (q, type(e).__name__, e))
            return
        result("jpeg_bytes_q%d" % q, "%d" % (total / QUALITY_SAMPLE_FRAMES))


def phase_capture_only(cam) -> float:
    frames = 0
    t0 = time.ticks_s()
    while time.ticks_s() - t0 < PHASE_S and not app.need_exit():
        cam.read()
        frames += 1
    return frames / (time.ticks_s() - t0)


def phase_capture_and_encode(cam) -> Tuple[float, float]:
    frames = 0
    total_bytes = 0
    accessor = None
    t0 = time.ticks_s()
    while time.ticks_s() - t0 < PHASE_S and not app.need_exit():
        jpg = cam.read().to_jpeg()
        if accessor is None:
            accessor, _ = find_byte_accessor(jpg)
            if accessor is None:
                raise RuntimeError("no way to get bytes out of to_jpeg()")
        total_bytes += len(getattr(jpg, accessor)())
        frames += 1
    elapsed = time.ticks_s() - t0
    return frames / elapsed, total_bytes / float(frames)


def phase_capture_encode_write(cam, accessor: str) -> Tuple[float, int]:
    frames = 0
    f = open(SCRATCH_PATH, "wb")
    t0 = time.ticks_s()
    try:
        while time.ticks_s() - t0 < PHASE_S and not app.need_exit():
            f.write(getattr(cam.read().to_jpeg(), accessor)())
            frames += 1
            # Matches the plan: flush ~1s of frames so a power cut loses about
            # a second, not the whole OS buffer.
            if frames % 30 == 0:
                f.flush()
    finally:
        f.close()
    return frames / (time.ticks_s() - t0), os.path.getsize(SCRATCH_PATH)


def main() -> None:
    cam = camera.Camera(WIDTH, HEIGHT, image.Format.FMT_RGB888)
    try:
        fps_read = phase_capture_only(cam)
        result("fps_capture_only", "%.1f" % fps_read)

        fps_enc, mean_bytes = phase_capture_and_encode(cam)
        accessor, _ = find_byte_accessor(cam.read().to_jpeg())
        result("byte_accessor", accessor)
        result("fps_capture_encode", "%.1f" % fps_enc)
        result("mean_jpeg_bytes", "%d" % mean_bytes)

        fps_write, size = phase_capture_encode_write(cam, accessor)
        result("fps_capture_encode_write", "%.1f" % fps_write)
        result("bytes_written", "%d" % size)

        mb_per_min = mean_bytes * fps_write * 60 / 1e6
        result("mb_per_min", "%.0f" % mb_per_min)
        result("encode_cost_fps", "%.1f" % (fps_read - fps_enc))
        result("write_cost_fps", "%.1f" % (fps_enc - fps_write))

        probe_quality(cam, accessor)
    finally:
        cam.close()
        if os.path.exists(SCRATCH_PATH):
            os.remove(SCRATCH_PATH)


if __name__ == "__main__":
    main()
