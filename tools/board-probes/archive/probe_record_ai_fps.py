"""ARCHIVED Stage 0 recorder/AI probe; retain as hardware-test history."""

from maix import camera, image, nn, time, video


MODEL_PATH = "/root/models/yolo11n.mud"
RECORD_WIDTH = 1280
RECORD_HEIGHT = 720
AI_WIDTH = 640
AI_HEIGHT = 480
SAMPLE_S = 10


def result(name, value):
    print("RESULT %s=%s" % (name, value))


def main():
    detector = nn.YOLO11(model=MODEL_PATH)
    cam_record = camera.Camera(
        RECORD_WIDTH, RECORD_HEIGHT, image.Format.FMT_YVU420SP
    )
    cam_ai = cam_record.add_channel(
        AI_WIDTH, AI_HEIGHT, detector.input_format()
    )
    encoder = video.Encoder(
        width=RECORD_WIDTH,
        height=RECORD_HEIGHT,
        format=image.Format.FMT_YVU420SP,
        type=video.VideoType.VIDEO_H264_CBR,
        framerate=20,
        gop=20,
        bitrate=2_000_000,
    )

    try:
        encoder.bind_camera(cam_record)
        start_s = time.ticks_s()
        frames = 0
        while time.ticks_s() - start_s < SAMPLE_S:
            encoder.encode()
            detector.detect(cam_ai.read())
            frames += 1

        elapsed_s = time.ticks_s() - start_s
        result("record_ai_fps", "%.1f" % (frames / elapsed_s))
    finally:
        cam_ai.close()
        cam_record.close()


if __name__ == "__main__":
    main()
