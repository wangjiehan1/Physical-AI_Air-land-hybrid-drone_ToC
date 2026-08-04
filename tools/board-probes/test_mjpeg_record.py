"""Probe C: does a half-written MJPEG file still play?

The codec decision. The dual-recording plan picks MJPEG over H.264 mainly
because every JPEG is self-delimiting, so a file cut off by a dead battery
should lose only its last frame -- where an unfinalized mp4 is worth nothing.
That is a claim from the format spec, not a measurement. This measures it.

Four steps:
  1. record ~10s of real camera frames to .mjpeg
  2. copy it and chop the tail off mid-frame -- the power-cut simulation
  3. decode both with ffmpeg and count recovered frames
  4. time an H.264 transcode, to see if the optional .mp4 step is realistic

Pass = the truncated file decodes to roughly TRUNCATE_AT of the frames.
Fail (0 frames, or a decode error) = MJPEG loses its main advantage and the
format question is re-opened.

Run through maixpy-skill. This is a standalone recording probe, not runtime code.
"""

import os
import re
import subprocess
from typing import Optional, Tuple

from maix import app, camera, image, time

WIDTH = 640
HEIGHT = 480
RECORD_S = 10.0

CLEAN_PATH = "/root/probe_c_clean.mjpeg"
CUT_PATH = "/root/probe_c_cut.mjpeg"
MP4_PATH = "/root/probe_c_clean.mp4"

# Cut mid-frame, not on a boundary: a real power cut has no reason to be tidy.
TRUNCATE_AT = 0.7

BYTE_ACCESSORS = ("to_bytes", "tobytes", "get_bytes", "to_str")

# Tried in order. v4l2m2m is the board's hardware encoder and wants a bitrate;
# libx264 is software and wants a preset. Neither accepts the other's flags.
TRANSCODE_ENCODERS = (
    ("h264_v4l2m2m", ["-b:v", "4M"]),
    ("libx264", ["-preset", "ultrafast"]),
)

FRAME_COUNT_RE = re.compile(r"frame=\s*(\d+)")


def result(name: str, value) -> None:
    print("RESULT %s=%s" % (name, value))


def find_byte_accessor(jpg) -> Optional[str]:
    for name in BYTE_ACCESSORS:
        fn = getattr(jpg, name, None)
        if fn is None:
            continue
        try:
            if fn():
                return name
        except Exception:
            continue
    return None


def record_clip() -> Tuple[int, float]:
    """Record RECORD_S of JPEG frames. Returns (frames, measured fps)."""
    cam = camera.Camera(WIDTH, HEIGHT, image.Format.FMT_RGB888)
    accessor = find_byte_accessor(cam.read().to_jpeg())
    if accessor is None:
        raise RuntimeError("no way to get bytes out of to_jpeg() -- run probe A")
    print("using accessor: %s()" % accessor)

    frames = 0
    f = open(CLEAN_PATH, "wb")
    t0 = time.ticks_s()
    try:
        while time.ticks_s() - t0 < RECORD_S and not app.need_exit():
            f.write(getattr(cam.read().to_jpeg(), accessor)())
            frames += 1
            if frames % 30 == 0:
                f.flush()
    finally:
        f.close()
        cam.close()
    return frames, frames / (time.ticks_s() - t0)


def make_truncated_copy() -> int:
    """Copy the clip with the tail chopped off. Returns the kept byte count."""
    size = os.path.getsize(CLEAN_PATH)
    keep = int(size * TRUNCATE_AT)
    with open(CLEAN_PATH, "rb") as src, open(CUT_PATH, "wb") as dst:
        dst.write(src.read(keep))
    return keep


def ffmpeg_frame_count(path: str, fps: float) -> int:
    """Decode the file and return how many frames ffmpeg got out. -1 on error.

    Decodes to null: we care that the frames exist, not about writing them.
    """
    cmd = ["ffmpeg", "-hide_banner", "-f", "mjpeg",
           "-framerate", "%.2f" % fps, "-i", path, "-f", "null", "-"]
    try:
        proc = subprocess.run(cmd, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, timeout=180)
    except Exception as e:
        print("  ffmpeg failed on %s: %s: %s" % (path, type(e).__name__, e))
        return -1
    out = proc.stdout.decode("utf-8", "replace")
    matches = FRAME_COUNT_RE.findall(out)
    if not matches:
        print("  no frame count in ffmpeg output for %s:" % path)
        print(out[-800:])
        return -1
    return int(matches[-1])


def transcode_seconds(fps: float) -> Tuple[float, str]:
    """Time an H.264 transcode of the clean clip. (-1.0, "") if all failed.

    Board measurement: this image ships h264_v4l2m2m (hardware) and *not*
    libx264, so "-preset ultrafast" is rejected outright -- it is an x264
    option. Each encoder therefore carries its own flags.
    """
    for encoder, extra in TRANSCODE_ENCODERS:
        cmd = (["ffmpeg", "-hide_banner", "-y", "-f", "mjpeg",
                "-framerate", "%.2f" % fps, "-i", CLEAN_PATH,
                "-c:v", encoder] + extra +
               ["-pix_fmt", "yuv420p", MP4_PATH])
        t0 = time.ticks_ms()
        try:
            proc = subprocess.run(cmd, stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, timeout=600)
        except Exception as e:
            print("  %s failed: %s: %s" % (encoder, type(e).__name__, e))
            continue
        if proc.returncode == 0:
            return (time.ticks_ms() - t0) / 1000.0, encoder
        print("  %s returned %d:" % (encoder, proc.returncode))
        print(proc.stdout.decode("utf-8", "replace")[-500:])
    return -1.0, ""


def main() -> None:
    frames, fps = record_clip()
    clean_size = os.path.getsize(CLEAN_PATH)
    result("frames_recorded", frames)
    result("record_fps", "%.1f" % fps)
    result("clean_bytes", clean_size)
    result("mb_per_min", "%.0f" % (clean_size / 1e6 / (RECORD_S / 60.0)))

    kept = make_truncated_copy()
    result("truncated_bytes", kept)

    clean_frames = ffmpeg_frame_count(CLEAN_PATH, fps)
    cut_frames = ffmpeg_frame_count(CUT_PATH, fps)
    result("clean_decoded_frames", clean_frames)
    result("truncated_decoded_frames", cut_frames)

    # The verdict. Anything near TRUNCATE_AT means truncation cost us only the
    # tail we deliberately threw away.
    if clean_frames > 0 and cut_frames > 0:
        result("truncated_recovery_ratio", "%.2f" % (cut_frames / float(clean_frames)))
        result("VERDICT", "MJPEG_SURVIVES_TRUNCATION")
    else:
        result("VERDICT", "TRUNCATION_UNRECOVERABLE_REOPEN_CODEC")

    secs, encoder = transcode_seconds(fps)
    result("transcode_s", "%.1f" % secs)
    result("transcode_encoder", encoder or "ALL_FAILED")
    if secs > 0:
        result("transcode_realtime_ratio", "%.2f" % (secs / RECORD_S))
        result("mp4_bytes", os.path.getsize(MP4_PATH))

    print("\nfiles left on the board for manual playback:")
    for path in (CLEAN_PATH, CUT_PATH, MP4_PATH):
        if os.path.exists(path):
            print("  %s (%d bytes)" % (path, os.path.getsize(path)))


if __name__ == "__main__":
    main()
