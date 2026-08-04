"""ARCHIVED shared-encoder/RTSP experiment; not an active workflow step."""

from maix import camera, err, image, rtsp, time, video


WIDTH = 1280
HEIGHT = 720
FPS = 20
BITRATE = 2_000_000
SAMPLE_S = 30
OUTPUT_PATH = "/tmp/shared_encoder_test.h264"


def result(name, value):
    print("RESULT %s=%s" % (name, value))


def err_name(value):
    return err.to_str(value)


def main():
    server = rtsp.Rtsp(
        ip="0.0.0.0",
        port=8554,
        fps=FPS,
        stream_type=rtsp.RtspStreamType.RTSP_STREAM_H264,
        bitrate=BITRATE,
    )
    cam = None
    encoder = None

    try:
        start_result = server.start()
        result("rtsp_start_without_camera", err_name(start_result))
        if start_result != err.Err.ERR_NONE:
            result("shared_encoder", "UNSUPPORTED")
            return

        result("rtsp_urls", server.get_urls())
        cam = camera.Camera(WIDTH, HEIGHT, image.Format.FMT_YVU420SP)
        encoder = video.Encoder(
            path=OUTPUT_PATH,
            width=WIDTH,
            height=HEIGHT,
            format=image.Format.FMT_YVU420SP,
            type=video.VideoType.VIDEO_H264_CBR,
            framerate=FPS,
            gop=FPS,
            bitrate=BITRATE,
        )
        encoder.bind_camera(cam)

        start_s = time.ticks_s()
        frames = 0
        while time.ticks_s() - start_s < SAMPLE_S:
            frame = encoder.encode()
            write_result = server.write(frame)
            if write_result != err.Err.ERR_NONE:
                result("rtsp_write", err_name(write_result))
                result("shared_encoder", "UNSUPPORTED")
                return
            frames += 1

        elapsed_s = time.ticks_s() - start_s
        result("rtsp_write", "ERR_NONE")
        result("shared_encoder", "OK")
        result("encoder_fps", "%.1f" % (frames / elapsed_s))
        result("board_file", OUTPUT_PATH)
    except Exception as error:
        result("shared_encoder", "%s: %s" % (type(error).__name__, error))
    finally:
        if encoder is not None:
            del encoder
        if cam is not None:
            cam.close()
        server.stop()


if __name__ == "__main__":
    main()
