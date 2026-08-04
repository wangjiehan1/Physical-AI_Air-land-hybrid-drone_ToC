"""Run the whole control page on the laptop -- no board, no camera, no maix.

Stands in for main.py: a synthetic camera publishes JPEGs on :8000 exactly the
way JpegStreamer does, and a real Recorder writes them to a temp folder. That
makes everything except the drone testable from a phone over the LAN --
including the one part that has no unit test, which is whether the browser can
copy frames out of the video into a canvas.

    python tracking/try_ui.py

Then open the printed http://<laptop-ip>:8080 on your phone. Both machines have
to be on the same Wi-Fi.
"""

import os
import socket
import tempfile
import threading
import time
from typing import Optional

import cv2
import numpy as np

from control_server import STREAM_PORT, FollowState, start_control_server
from recorder import RecordState, Recorder

FRAME_W, FRAME_H = 640, 480
FPS = 20
JPEG_QUALITY = 80
RECORD_DIR = os.path.join(tempfile.gettempdir(), "drone_local_recordings")


class FrameSlot:
    """Latest frame, shared between the producer and any number of viewers.

    Only the newest frame matters -- a viewer that falls behind should skip
    ahead, not queue up stale video, which is what JpegStreamer does too.
    """

    def __init__(self) -> None:
        self._jpeg: Optional[bytes] = None
        self._ready = threading.Condition()
        self._seq = 0

    def publish(self, jpeg: bytes) -> None:
        with self._ready:
            self._jpeg = jpeg
            self._seq += 1
            self._ready.notify_all()

    def wait_for_next(self, seen: int, timeout: float = 2.0):
        """Block until a frame newer than `seen` exists. Returns (seq, jpeg)."""
        with self._ready:
            if self._seq <= seen:
                self._ready.wait(timeout)
            return self._seq, self._jpeg


def draw_frame(i: int) -> bytes:
    """A frame that makes dropped or frozen video obvious on sight."""
    img = np.zeros((FRAME_H, FRAME_W, 3), np.uint8)
    img[:] = (28, 24, 20)

    # Moves a full width every 4s: a stall is visible without reading anything.
    x = int((i % (FPS * 4)) / (FPS * 4) * (FRAME_W - 80))
    cv2.rectangle(img, (x, 200), (x + 80, 280), (70, 130, 240), -1)

    cv2.putText(img, "LOCAL TEST -- no drone", (16, 40),
                cv2.FONT_HERSHEY_SIMPLEX, 0.7, (200, 200, 200), 2)
    cv2.putText(img, "frame %d" % i, (16, FRAME_H - 50),
                cv2.FONT_HERSHEY_SIMPLEX, 0.6, (150, 150, 150), 1)
    cv2.putText(img, time.strftime("%H:%M:%S"), (16, FRAME_H - 20),
                cv2.FONT_HERSHEY_SIMPLEX, 0.6, (150, 150, 150), 1)

    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, JPEG_QUALITY])
    if not ok:
        raise RuntimeError("cv2 could not encode a JPEG")
    return buf.tobytes()


def produce_frames(slot: FrameSlot, rec_state: RecordState,
                   recorder: Recorder) -> None:
    """Stand in for main.py's tracking loop, including who owns the files.

    One encode feeds both the stream and the recorder, and only this thread
    ever touches a recording -- the same two rules main.py follows, so a bug
    found here is a bug that would have happened on the board.
    """
    period = 1.0 / FPS
    i = 0
    try:
        while True:
            started = time.time()
            jpeg = draw_frame(i)
            slot.publish(jpeg)
            recorder.sync(rec_state, jpeg)
            i += 1
            time.sleep(max(0.0, period - (time.time() - started)))
    finally:
        recorder.close()


def start_fake_stream(slot: FrameSlot, port: int):
    """Serve multipart/x-mixed-replace on /stream, like JpegStreamer does.

    Deliberately sends no Access-Control-Allow-Origin, matching the board. If
    the page ever stops going through the relay, this rig will break in exactly
    the same way the real one would.
    """
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args) -> None:
            """Quiet: one line per frame would bury everything else."""

        def do_GET(self) -> None:
            if self.path.split("?", 1)[0] != "/stream":
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return

            self.close_connection = True
            self.send_response(200)
            self.send_header("Content-Type",
                             "multipart/x-mixed-replace; boundary=frame")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()

            seen = 0
            try:
                while True:
                    seen, jpeg = slot.wait_for_next(seen)
                    if jpeg is None:
                        continue
                    self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\n"
                                     b"Content-Length: %d\r\n\r\n" % len(jpeg))
                    self.wfile.write(jpeg)
                    self.wfile.write(b"\r\n")
            except Exception:
                # A closed tab lands here every time. Normal, not an error.
                pass

    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def lan_addresses():
    """Addresses a phone might reach us on, most likely first.

    Deliberately a list rather than a guess: the usual trick of connecting a
    UDP socket to 8.8.8.8 returns whatever the default route uses, which on a
    machine with a VPN up is the VPN's own address -- unreachable from a phone
    sitting on the same Wi-Fi.
    """
    found = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.add(info[4][0])
    except Exception:
        pass

    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))       # no packets sent, just route lookup
        found.add(s.getsockname()[0])
    except Exception:
        pass
    finally:
        s.close()

    # 169.254.x is link-local: an adapter that never got a lease, never useful.
    usable = [a for a in found
              if not a.startswith(("127.", "169.254."))]

    def rank(addr: str) -> int:
        if addr.startswith("192.168."):
            return 0                      # ordinary home Wi-Fi
        if addr.startswith("10."):
            return 1
        if addr.startswith("172."):
            return 2                      # often a Docker/WSL bridge, rarely right
        return 3                          # CGNAT, VPN, anything exotic
    return sorted(usable, key=rank) or ["127.0.0.1"]


def main() -> None:
    os.makedirs(RECORD_DIR, exist_ok=True)
    slot = FrameSlot()
    rec_state, recorder = RecordState(), Recorder(RECORD_DIR)
    state = FollowState()

    start_fake_stream(slot, STREAM_PORT)
    producer = threading.Thread(target=produce_frames,
                                args=(slot, rec_state, recorder), daemon=True)
    producer.start()

    if start_control_server(state, stream_port=STREAM_PORT,
                            rec_state=rec_state, recorder=recorder) is None:
        print("could not bind :8080 -- something else is already using it")
        return

    print("camera   fake %dx%d @ %d fps on :%d" %
          (FRAME_W, FRAME_H, FPS, STREAM_PORT))
    print("saving   %s" % RECORD_DIR)
    addrs = lan_addresses()
    print("phone    http://%s:8080" % addrs[0])
    for alt in addrs[1:]:
        print("         or http://%s:8080" % alt)
    print("Ctrl-C to stop")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\nstopping")
        recorder.close()


if __name__ == "__main__":
    main()
