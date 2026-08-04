"""Board-local flight recording, and the phone-facing state around it.

Raw concatenated JPEGs (.mjpeg). Chosen over H.264 because every JPEG is
self-delimiting, so a file cut short by a dead battery loses only its last
frame where an unfinalised mp4 is worth nothing. Measured on the board: a file
truncated to 70% still decoded 71% of its frames.

The tracking loop owns every file operation. The phone only ever sets intent on
RecordState -- if the web thread wrote frames too, a torn file would be one
race away, mid-flight.

Imports nothing from maix, so test_recorder.py runs it on a laptop.
"""

import os
import re
import shutil
import threading
import time
from typing import List, Optional

RECORD_DIR = "/root/recordings"

# Refuse to start below this. 49GB measured free, so it is close to a
# formality -- but filling rootfs breaks the board in ways that do not look
# like a disk problem, which is a bad thing to be debugging in the air.
FREE_RESERVE_BYTES = 300 * 1024 * 1024

# ~1s of frames at 30fps. A power cut then costs a second, not the whole
# OS write buffer.
FLUSH_EVERY_FRAMES = 30

# ~5s. statvfs every frame would be 30 syscalls a second for a number the
# phone reads twice a second.
SPACE_CHECK_EVERY_FRAMES = 150

PART_SUFFIX = ".part"

# Anchored, and the only string that ever reaches the filesystem from a URL.
REC_NAME_RE = re.compile(r"^rec_(\d{4,})\.mjpeg$")


class RecordState:
    """Recording intent from the phone, plus what actually happened.

    Locked for the same reason FollowState is: the phone writes while the
    tracking loop reads. Never hold the lock across file I/O.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()

        self._wants_recording = False

        self.is_recording = False
        self.rec_id = None          # final name, not the .part name
        self.elapsed_s = 0.0
        self.bytes_written = 0
        self.free_bytes = 0
        self.last_error = None

    def apply(self, cmd: dict) -> list:
        """Apply a partial command dict. Returns the names of rejected fields."""
        rejected = []
        with self._lock:
            if "recording" in cmd:
                value = cmd["recording"]
                # Strictly bool, never coerced: bool("false") is True, so a
                # request meant to stop a recording would start one.
                if isinstance(value, bool):
                    self._wants_recording = value
                else:
                    rejected.append("recording")
        return rejected

    def wants_recording(self) -> bool:
        with self._lock:
            return self._wants_recording

    def force_stop(self, reason: str) -> None:
        """Give up on recording and say why. Called when the recorder fails."""
        with self._lock:
            self._wants_recording = False
            self.last_error = reason

    def publish(self, is_recording: bool, rec_id: Optional[str],
                elapsed_s: float, bytes_written: int) -> None:
        """Recorder -> phone. Called once per frame while recording."""
        with self._lock:
            self.is_recording = is_recording
            self.rec_id = rec_id
            self.elapsed_s = elapsed_s
            self.bytes_written = bytes_written

    def publish_space(self, free_bytes: int) -> None:
        with self._lock:
            self.free_bytes = free_bytes

    def to_dict(self) -> dict:
        with self._lock:
            return {
                "is_recording": self.is_recording,
                "rec_id": self.rec_id,
                "elapsed_s": round(self.elapsed_s, 1),
                "bytes_written": self.bytes_written,
                "free_bytes": self.free_bytes,
                "last_error": self.last_error,
            }


class Recorder:
    """Writes flight footage. Only the tracking loop may call this."""

    def __init__(self, directory: str = RECORD_DIR,
                 reserve_bytes: int = FREE_RESERVE_BYTES) -> None:
        self.directory = directory
        self.reserve_bytes = reserve_bytes

        self._f = None
        self._final_path = None
        self._part_path = None
        self._started_s = 0.0
        self._bytes = 0
        self._frames = 0

        # Set when a recording fails or is refused. Blocks retrying every frame
        # for the rest of the flight; cleared when the phone stops asking.
        self._failed = False

        self._space_countdown = 0

        try:
            os.makedirs(self.directory)
        except OSError:
            pass

    def sync(self, state: RecordState, jpeg=None) -> None:
        """One frame. The only entry point that touches a recording file.

        `jpeg` may be None for a frame that could not be encoded. Intent is
        still processed, so a stop still lands and the file is still finalised
        even if encoding has broken -- an open .part outliving the recording
        is the one outcome worth ruling out.
        """
        self._refresh_space(state)

        if not state.wants_recording():
            if self._f is not None:
                self._finish(state)
            self._failed = False
            return

        if self._failed:
            return

        if jpeg is None:
            return

        if self._f is None and not self._start(state):
            return

        self._append(state, jpeg)

    def close(self) -> None:
        """Finalise any open recording. Safe to call twice.

        This is the Ctrl-C path, and an unfinalised file is exactly what the
        whole design exists to avoid.
        """
        if self._f is not None:
            self._finish(None)

    def list_recordings(self) -> List[dict]:
        """Finalised recordings only, newest index first.

        A .part file is deliberately invisible: listing one would let the phone
        download half a flight and believe it had the whole thing.
        """
        items = []
        try:
            names = os.listdir(self.directory)
        except OSError:
            return items

        for name in names:
            if not REC_NAME_RE.match(name):
                continue
            try:
                size = os.path.getsize(os.path.join(self.directory, name))
            except OSError:
                continue
            items.append({"name": name, "bytes": size})

        items.sort(key=lambda item: item["name"], reverse=True)
        return items

    def resolve(self, name: str) -> Optional[str]:
        """Map a phone-supplied name to a real path, or None.

        Two independent checks because this is reached from an unauthenticated
        request: the name must match the pattern exactly, and the resolved path
        must still sit inside the recordings directory afterwards.
        """
        if not name or not REC_NAME_RE.match(name):
            return None

        path = os.path.realpath(os.path.join(self.directory, name))
        root = os.path.realpath(self.directory)
        if os.path.dirname(path) != root:
            return None
        if not os.path.isfile(path):
            return None
        return path

    def _next_name(self) -> str:
        """Scan for the highest index and go one past it.

        Scanned per recording rather than counted in memory: the board reboots
        between flights, and a counter that restarts overwrites the last one.
        """
        highest = 0
        try:
            names = os.listdir(self.directory)
        except OSError:
            names = []

        for name in names:
            match = REC_NAME_RE.match(name.replace(PART_SUFFIX, ""))
            if match:
                highest = max(highest, int(match.group(1)))
        return "rec_%04d.mjpeg" % (highest + 1)

    def _free_bytes(self) -> int:
        try:
            return shutil.disk_usage(self.directory).free
        except OSError:
            return 0

    def _refresh_space(self, state: RecordState) -> None:
        if self._space_countdown <= 0:
            state.publish_space(self._free_bytes())
            self._space_countdown = SPACE_CHECK_EVERY_FRAMES
        self._space_countdown -= 1

    def _start(self, state: RecordState) -> bool:
        free = self._free_bytes()
        state.publish_space(free)
        if free < self.reserve_bytes:
            self._fail(state, "not enough space: %d MB free, %d MB reserved"
                              % (free // 1048576, self.reserve_bytes // 1048576))
            return False

        name = self._next_name()
        self._final_path = os.path.join(self.directory, name)
        self._part_path = self._final_path + PART_SUFFIX
        try:
            self._f = open(self._part_path, "wb")
        except OSError as e:
            self._fail(state, "cannot open %s (%s)" % (self._part_path, e))
            return False

        self._started_s = time.monotonic()
        self._bytes = 0
        self._frames = 0
        state.publish(True, name, 0.0, 0)
        return True

    def _append(self, state: RecordState, jpeg) -> None:
        try:
            self._f.write(jpeg)
        except Exception as e:
            self._fail(state, "write failed (%s: %s)" % (type(e).__name__, e))
            return

        self._bytes += len(jpeg)
        self._frames += 1
        if self._frames % FLUSH_EVERY_FRAMES == 0:
            try:
                self._f.flush()
            except Exception:
                pass

        state.publish(True, os.path.basename(self._final_path),
                      time.monotonic() - self._started_s, self._bytes)

    def _finish(self, state: Optional[RecordState]) -> None:
        """Close and promote .part to its final name."""
        try:
            self._f.flush()
            self._f.close()
        except Exception:
            pass
        self._f = None

        try:
            os.rename(self._part_path, self._final_path)
        except OSError as e:
            if state is not None:
                self._fail(state, "could not finalise %s (%s)"
                                  % (self._part_path, e))
            return

        if state is not None:
            state.publish(False, None, 0.0, 0)

    def _fail(self, state: RecordState, reason: str) -> None:
        """Report and stand down. Never raises -- the drone is still flying."""
        if self._f is not None:
            try:
                self._f.close()
            except Exception:
                pass
            self._f = None

        self._failed = True
        state.publish(False, None, 0.0, 0)
        state.force_stop(reason)
        print("WARNING: recording stopped -- %s" % reason)
