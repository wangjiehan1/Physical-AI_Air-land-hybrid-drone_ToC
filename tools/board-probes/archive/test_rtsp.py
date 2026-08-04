"""ARCHIVED RTSP-only experiment; RTSP is not in the current demo route."""

from maix import app, camera, image, rtsp, time


WIDTH = 1280
HEIGHT = 720
FPS = 20
BITRATE = 2_000_000


def main():
    cam = camera.Camera(WIDTH, HEIGHT, image.Format.FMT_YVU420SP)
    server = rtsp.Rtsp(
        ip="10.209.89.25",
        port=8554,
        fps=FPS,
        stream_type=rtsp.RtspStreamType.RTSP_STREAM_H264,
        bitrate=BITRATE,
    )

    try:
        server.bind_camera(cam)
        server.start()
        print("RESULT rtsp_started=true")
        print("RESULT rtsp_url=%s" % server.get_url())
        while not app.need_exit():
            time.sleep(1)
    finally:
        server.stop()
        cam.close()


if __name__ == "__main__":
    main()
