"""Run this branch's control page on the laptop -- no board, no maix.

Stands in for main.py: a synthetic camera publishes JPEGs on the MJPEG port
exactly the way JpegStreamer does, and a real Recorder writes them to a temp
folder. Everything in control_api.py becomes testable from a phone.

    python try_ui.py

What this DOES cover: the /stream relay, the REC button, phone-side recording,
the Save button, the stream watchdog, and the record routes.

What it CANNOT cover: main.py's JPEG accessor probe, the encode-once change,
and recorder.close() in the finally -- those need the board.
"""

import os
import socket
import tempfile
import threading
import time
from typing import Optional

import cv2
import numpy as np

import config
from control_api import start_control_server
from control_state import SharedControlState
from recorder import RecordState, Recorder

FRAME_W, FRAME_H = 640, 480
FPS = 20
RECORD_DIR = os.path.join(tempfile.gettempdir(), "drone_local_recordings")


class StubManager:
    """Absorbs the follow routes so the page can boot without PX4.

    Returns something shaped like a result for anything asked of it: the point
    is to exercise recording, and a page that 500s on its first poll exercises
    nothing.
    """

    def __getattr__(self, name):
        def call(*args, **kwargs):
            return {"accepted": True, "stub": name}
        return call


class FrameSlot:
    """Latest frame only. A viewer that falls behind skips ahead."""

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
        with self._ready:
            if self._seq <= seen:
                self._ready.wait(timeout)
            return self._seq, self._jpeg


def draw_frame(i: int) -> bytes:
    """A frame that makes a frozen or dropped stream obvious on sight."""
    img = np.zeros((FRAME_H, FRAME_W, 3), np.uint8)
    img[:] = (28, 24, 20)

    x = int((i % (FPS * 4)) / (FPS * 4) * (FRAME_W - 80))
    cv2.rectangle(img, (x, 200), (x + 80, 280), (70, 130, 240), -1)
    cv2.putText(img, "LOCAL TEST -- no drone", (16, 40),
                cv2.FONT_HERSHEY_SIMPLEX, 0.7, (200, 200, 200), 2)
    cv2.putText(img, time.strftime("%H:%M:%S"), (16, FRAME_H - 20),
                cv2.FONT_HERSHEY_SIMPLEX, 0.6, (150, 150, 150), 1)

    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 80])
    if not ok:
        raise RuntimeError("cv2 could not encode a JPEG")
    return buf.tobytes()


def produce_frames(slot: FrameSlot, rec_state: RecordState,
                   recorder: Recorder) -> None:
    """Stand in for main.py's loop, including who owns the files.

    One encode feeds both consumers and only this thread touches a recording --
    the same two rules main.py follows.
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
    """Serve multipart/x-mixed-replace, like JpegStreamer.

    Sends no Access-Control-Allow-Origin on purpose, matching the board: if the
    page ever stops going through the relay, this breaks the same way the real
    one would.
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
                pass          # a closed tab lands here every time

    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def lan_addresses():
    """Addresses a phone might reach us on, most likely first.

    A list rather than a guess: the usual UDP-connect trick returns the default
    route, which on a machine with a VPN up is the VPN's own address.
    """
    found = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.add(info[4][0])
    except Exception:
        pass

    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        found.add(s.getsockname()[0])
    except Exception:
        pass
    finally:
        s.close()

    usable = [a for a in found if not a.startswith(("127.", "169.254."))]

    def rank(addr: str) -> int:
        if addr.startswith("192.168."):
            return 0
        if addr.startswith("10."):
            return 1
        if addr.startswith("172."):
            return 2
        return 3
    return sorted(usable, key=rank) or ["127.0.0.1"]


def main() -> None:
    os.makedirs(RECORD_DIR, exist_ok=True)
    slot = FrameSlot()
    rec_state, recorder = RecordState(), Recorder(RECORD_DIR)

    start_fake_stream(slot, int(config.STREAM_PORT))
    threading.Thread(target=produce_frames,
                     args=(slot, rec_state, recorder), daemon=True).start()

    server = start_control_server(StubManager(), SharedControlState(),
                                  rec_state=rec_state, recorder=recorder)
    if server is None:
        print("could not bind the control port -- something else is on it")
        return

    print("camera   fake %dx%d @ %d fps on :%s"
          % (FRAME_W, FRAME_H, FPS, config.STREAM_PORT))
    print("saving   %s" % RECORD_DIR)
    addrs = lan_addresses()
    print("phone    http://%s:%s" % (addrs[0], config.CONTROL_PORT))
    for alt in addrs[1:]:
        print("         or http://%s:%s" % (alt, config.CONTROL_PORT))
    print("Ctrl-C to stop")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\nstopping")
        recorder.close()


if __name__ == "__main__":
    main()
