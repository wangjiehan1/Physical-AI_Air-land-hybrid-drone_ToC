"""ARCHIVED Stage 0 RTSP/encoder probe; not part of the MJPEG workflow."""

import os

from maix import camera, image, nn, rtsp, time, video


MODEL_PATH = "/root/models/yolo11n.mud"
RECORD_WIDTH = 1280
RECORD_HEIGHT = 720
STREAM_WIDTH = 640
STREAM_HEIGHT = 480
FPS_SAMPLE_S = 10


def result(name, value):
    print("RESULT %s=%s" % (name, value))


def main():
    detector = nn.YOLO11(model=MODEL_PATH)
    detector_format = detector.input_format()
    result("detector_input_format", detector_format)

    result("ffmpeg_exit_code", os.system("ffmpeg -version >/dev/null 2>&1"))

    cam_record = camera.Camera(
        RECORD_WIDTH, RECORD_HEIGHT, image.Format.FMT_YVU420SP
    )
    channels = cam_record.get_ch_nums()
    result("camera_channels", channels)

    if channels < 2:
        result("dual_encoder", "SKIPPED: fewer than two camera channels")
        return

    cam_stream = None
    server = None
    try:
        cam_stream = cam_record.add_channel(
            STREAM_WIDTH, STREAM_HEIGHT, image.Format.FMT_YVU420SP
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
        encoder.bind_camera(cam_record)

        server = rtsp.Rtsp(
            ip="0.0.0.0",
            port=8554,
            fps=20,
            stream_type=rtsp.RtspStreamType.RTSP_STREAM_H264,
            bitrate=2_000_000,
        )
        server.bind_camera(cam_stream)
        server.start()
        result("dual_encoder", "OK")
        result("rtsp_url", server.get_url())

        start_s = time.ticks_s()
        encoded_frames = 0
        while time.ticks_s() - start_s < FPS_SAMPLE_S:
            encoder.encode()
            encoded_frames += 1

        elapsed_s = time.ticks_s() - start_s
        result("encoder_fps", "%.1f" % (encoded_frames / elapsed_s))
    except Exception as error:
        result("dual_encoder", "%s: %s" % (type(error).__name__, error))
    finally:
        if server is not None:
            try:
                server.stop()
            except Exception as error:
                result("rtsp_stop", "%s: %s" % (type(error).__name__, error))
        if cam_stream is not None:
            try:
                cam_stream.close()
            except Exception as error:
                result("stream_channel_close", "%s: %s" % (type(error).__name__, error))
        cam_record.close()


if __name__ == "__main__":
    main()
