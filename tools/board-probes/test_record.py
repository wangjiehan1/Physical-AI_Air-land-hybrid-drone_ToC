"""Stage 1: recording alone. No YOLO, no tracker.

Deliberately isolated -- if recording fails once merged with the tracker, you
cannot tell which half broke. Run this first and get a playable file.

Uses the documented encode(img) path (read a frame, hand it to the encoder)
rather than bind_camera()+encode(), which needs capture=True and is what
probe.py tripped over.

Run through maixpy-skill; this is a standalone hardware probe, not runtime code.
"""

import os

from maix import app, camera, image, time, video


RECORD_WIDTH = 1280
RECORD_HEIGHT = 720
RECORD_SECONDS = 10
H265_PATH = "/root/test_record.h265"
MP4_PATH = "/root/test_record.mp4"


def result(name, value):
    print("RESULT %s=%s" % (name, value))


def main():
    cam = camera.Camera(RECORD_WIDTH, RECORD_HEIGHT, image.Format.FMT_YVU420SP)
    encoder = video.Encoder(
        width=RECORD_WIDTH,
        height=RECORD_HEIGHT,
        format=image.Format.FMT_YVU420SP,
        type=video.VideoType.VIDEO_H264_CBR,
        framerate=20,
        gop=20,
        bitrate=2_000_000,
    )

    frames = 0
    start_s = time.ticks_s()
    f = open(H265_PATH, "wb")

    # finally: the file is only valid if close() runs. Ctrl-C during a real
    # flight must still leave a playable file -- that is what this guards.
    try:
        while not app.need_exit():
            if time.ticks_s() - start_s >= RECORD_SECONDS:
                break
            img = cam.read()
            frame = encoder.encode(img)
            f.write(frame.to_bytes())
            frames += 1
    except KeyboardInterrupt:
        result("interrupted", "yes")
    finally:
        f.close()
        cam.close()

    elapsed_s = max(time.ticks_s() - start_s, 0.001)
    result("encode_fps", "%.1f" % (frames / elapsed_s))
    result("frames", frames)
    result("h265_bytes", os.path.getsize(H265_PATH))

    # h265_bytes == 0 means frames never reached the encoder; the fps number
    # above is meaningless in that case.
    convert = os.system(
        "ffmpeg -loglevel quiet -y -i %s -c:v copy %s" % (H265_PATH, MP4_PATH)
    )
    result("ffmpeg_convert_exit", convert)
    if convert == 0 and os.path.exists(MP4_PATH):
        result("mp4_bytes", os.path.getsize(MP4_PATH))


if __name__ == "__main__":
    main()
