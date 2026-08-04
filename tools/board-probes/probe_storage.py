"""Probe B: where do recordings live, and how much room is there?

No camera, no maix. Runs over plain SSH as well as through maixpy-skill.

Decides three things in the dual-recording plan: which directory recordings go
in, what the free-space reserve should be, and whether the optional .mp4
transcode step is realistic at all.

This is a standalone storage probe, not runtime code.
"""

import os
import shutil
import subprocess
from typing import List, Tuple

CANDIDATE_DIRS = ("/root", "/mnt", "/mnt/sdcard", "/media", "/data")

# Rough MB/min at 640x480 MJPEG. Refined by probe A's mb_per_min.
ASSUMED_MB_PER_MIN = 100


def result(name: str, value) -> None:
    print("RESULT %s=%s" % (name, value))


def disk_free(path: str) -> Tuple[int, int]:
    """(free_bytes, total_bytes) for the filesystem holding path."""
    st = os.statvfs(path)
    return st.f_bavail * st.f_frsize, st.f_blocks * st.f_frsize


def removable_mounts() -> List[str]:
    """Mount lines that look like an SD card rather than the rootfs."""
    try:
        with open("/proc/mounts") as f:
            lines = f.read().splitlines()
    except OSError:
        return []
    return [ln for ln in lines
            if "mmcblk1" in ln or "/sdcard" in ln or " /mnt" in ln]


def which_ffmpeg() -> str:
    return shutil.which("ffmpeg") or ""


def ffmpeg_encoders() -> str:
    """Which H.264 encoder ffmpeg has, if any. Decides the .mp4 step."""
    try:
        out = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"],
                             stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT,
                             timeout=30).stdout.decode("utf-8", "replace")
    except Exception as e:
        return "unavailable (%s: %s)" % (type(e).__name__, e)
    found = [name for name in ("libx264", "h264_v4l2m2m", "h264")
             if " %s " % name in out]
    return ",".join(found) if found else "none"


def main() -> None:
    for path in CANDIDATE_DIRS:
        if not os.path.isdir(path):
            continue
        free, total = disk_free(path)
        result("free_mb%s" % path.replace("/", "_"), "%.0f" % (free / 1e6))
        result("total_mb%s" % path.replace("/", "_"), "%.0f" % (total / 1e6))
        result("minutes_of_video%s" % path.replace("/", "_"),
               "%.0f" % (free / 1e6 / ASSUMED_MB_PER_MIN))

    mounts = removable_mounts()
    result("removable_mounts", len(mounts))
    for line in mounts:
        print("  mount: %s" % line)

    result("writable_root", os.access("/root", os.W_OK))

    ffmpeg = which_ffmpeg()
    result("ffmpeg_path", ffmpeg or "MISSING")
    if ffmpeg:
        result("h264_encoders", ffmpeg_encoders())


if __name__ == "__main__":
    main()
