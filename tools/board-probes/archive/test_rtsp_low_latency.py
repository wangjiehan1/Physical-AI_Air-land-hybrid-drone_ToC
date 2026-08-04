"""ARCHIVED low-latency RTSP experiment; retained as rejection evidence."""

from maix import app, camera, image, rtsp, time


WIDTH = 640
HEIGHT = 480
FPS = 30
BITRATE = 1_000_000


def main():
    cam = camera.Camera(WIDTH, HEIGHT, image.Format.FMT_YVU420SP)
    server = rtsp.Rtsp(
        ip="0.0.0.0",
        port=8554,
        fps=FPS,
        stream_type=rtsp.RtspStreamType.RTSP_STREAM_H264,
        bitrate=BITRATE,
    )

    try:
        server.bind_camera(cam)
        server.start()
        print("RESULT rtsp_profile=640x480_30fps_1Mbps")
        print("RESULT rtsp_urls=%s" % server.get_urls())
        while not app.need_exit():
            time.sleep(1)
    finally:
        server.stop()
        cam.close()


if __name__ == "__main__":
    main()
