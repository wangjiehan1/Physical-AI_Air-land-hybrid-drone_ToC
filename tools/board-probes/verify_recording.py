"""Prove a .mjpeg pulled off the drone is real video, not a well-named file.

    python tools/board-probes/verify_recording.py rec_0001.mjpeg

Run on the laptop after downloading. The control page listing only shows that a
file was finalised and is non-empty -- it never opens it. This walks every frame
and decodes a sample, which is the difference between "a file exists" and "the
flight was recorded".

Also converts, since .mjpeg has no container and most players refuse it:

    ffmpeg -f mjpeg -framerate 20 -i rec_0001.mjpeg -c:v copy rec_0001.mp4
"""

import os
import sys
from typing import List, Tuple

import cv2
import numpy as np

SOI = b"\xff\xd8"          # start of image
EOI = b"\xff\xd9"          # end of image
DECODE_SAMPLES = 12        # decoding every frame is slow and proves nothing more


def find_frames(data: bytes) -> Tuple[List[Tuple[int, int]], int]:
    """Frame (start, end) offsets, plus bytes left over after the last one.

    Leftover bytes are the signature of a recording cut short -- a power loss
    mid-write, which is exactly the case this format is chosen to survive.
    """
    frames, i = [], 0
    while True:
        start = data.find(SOI, i)
        if start < 0:
            break
        end = data.find(EOI, start + 2)
        if end < 0:
            break                      # trailing partial frame
        frames.append((start, end + 2))
        i = end + 2
    return frames, len(data) - (frames[-1][1] if frames else 0)


def main() -> None:
    if len(sys.argv) != 2:
        print(__doc__)
        raise SystemExit(2)

    path = sys.argv[1]
    if not os.path.isfile(path):
        print("no such file: %s" % path)
        raise SystemExit(1)

    with open(path, "rb") as f:
        data = f.read()

    size = len(data)
    print("file        %s" % path)
    print("size        %.1f MB" % (size / 1048576.0))
    if size == 0:
        print("VERDICT     EMPTY -- nothing was ever written")
        raise SystemExit(1)

    frames, trailing = find_frames(data)
    print("frames      %d complete" % len(frames))
    if not frames:
        print("VERDICT     BAD -- no JPEG markers at all, this is not video")
        raise SystemExit(1)

    sizes = [b - a for a, b in frames]
    print("frame size  %.0f KB average" % (sum(sizes) / len(sizes) / 1024.0)),

    # Spread the sample across the file: corruption tends to sit at the end,
    # so decoding only the first few frames would miss exactly the bad case.
    step = max(1, len(frames) // DECODE_SAMPLES)
    checked = bad = 0
    shape = None
    for start, end in frames[::step]:
        img = cv2.imdecode(np.frombuffer(data[start:end], np.uint8),
                           cv2.IMREAD_COLOR)
        checked += 1
        if img is None:
            bad += 1
        else:
            shape = img.shape
    print("decoded     %d of %d sampled frames ok" % (checked - bad, checked))
    if shape:
        print("resolution  %dx%d" % (shape[1], shape[0]))
    for fps in (10, 20, 30):
        print("duration    %.1fs if it was recorded at %d fps"
              % (len(frames) / float(fps), fps))

    if trailing:
        print("\ntrailing    %d bytes after the last complete frame -- the "
              "recording was cut off mid-write (power loss or a hard kill). "
              "Everything before it is intact, which is the point of this "
              "format." % trailing)

    print()
    if bad:
        print("VERDICT     DAMAGED -- %d of %d sampled frames would not decode"
              % (bad, checked))
        raise SystemExit(1)
    print("VERDICT     GOOD -- %d frames, all sampled frames decode" % len(frames))
    print("convert     ffmpeg -f mjpeg -framerate 20 -i %s -c:v copy out.mp4"
          % os.path.basename(path))


if __name__ == "__main__":
    main()
