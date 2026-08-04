"""Probe D: does the MJPEG stream allow a page on another port to read it?

The control page is served from :8080, the stream from :8000. To a browser
those are different origins. The phone can only record the video it is showing
by drawing it into a canvas -- and drawing a *cross-origin* image marks that
canvas as unreadable, which blocks recording entirely.

The one header that lifts that restriction is Access-Control-Allow-Origin.
If JpegStreamer already sends it, phone-side recording is a one-word change.
If it does not, the stream has to be relayed through :8080 instead.

Self-contained: starts its own streamer and asks it, so main.py does not need
to be running and nothing else needs the camera.

Run in MaixVision. This is a standalone browser probe, not runtime code.
"""

import threading
import urllib.request

from maix import app, camera, http, image, time

WIDTH = 640
HEIGHT = 480
STREAM_PORT = 8000
WARMUP_S = 2.0
REQUEST_TIMEOUT_S = 5.0

_pushing = True


def result(name: str, value) -> None:
    print("RESULT %s=%s" % (name, value))


def push_frames(stream, cam) -> None:
    """Feed the streamer so it has something to serve when we ask."""
    while _pushing and not app.need_exit():
        try:
            stream.write(cam.read().to_jpeg())
        except Exception:
            break
        time.sleep_ms(50)


def fetch_headers(url: str):
    """GET the stream and return its headers without reading the body.

    The body never ends -- it is a live stream -- so the response is closed as
    soon as the headers are parsed.
    """
    resp = urllib.request.urlopen(url, timeout=REQUEST_TIMEOUT_S)
    try:
        return resp.status, dict(resp.headers.items())
    finally:
        resp.close()


def main() -> None:
    global _pushing

    cam = camera.Camera(WIDTH, HEIGHT, image.Format.FMT_RGB888)
    stream = http.JpegStreamer()
    stream.start()
    url = "http://127.0.0.1:%d/stream" % STREAM_PORT
    print("asking %s" % url)

    pusher = threading.Thread(target=push_frames, args=(stream, cam))
    pusher.daemon = True
    pusher.start()
    time.sleep_ms(int(WARMUP_S * 1000))

    try:
        status, headers = fetch_headers(url)
        result("http_status", status)
        print("--- response headers ---")
        for key, value in headers.items():
            print("  %s: %s" % (key, value))
        print("------------------------")

        allow = None
        for key, value in headers.items():
            if key.lower() == "access-control-allow-origin":
                allow = value
        result("access_control_allow_origin", allow or "ABSENT")
        result("VERDICT",
               "CORS_OK_PHONE_RECORDING_IS_EASY" if allow
               else "NO_CORS_NEEDS_STREAM_RELAY")
    except Exception as e:
        result("VERDICT", "REQUEST_FAILED")
        print("  %s: %s" % (type(e).__name__, e))
    finally:
        _pushing = False
        time.sleep_ms(200)
        cam.close()


if __name__ == "__main__":
    main()
