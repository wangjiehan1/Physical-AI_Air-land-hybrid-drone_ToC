# Validation checks for board-local recording. No camera, no board, no maix.

import os
import shutil
import tempfile
from typing import List, Tuple

from recorder import RecordState, Recorder

# Not a real JPEG. Recorder never parses the bytes -- it appends them -- so a
# marker is enough and makes short-write bugs visible in the assertions.
FRAME = b"\xff\xd8FAKEJPEG\xff\xd9"


class Fixture:
    """A Recorder over a throwaway directory."""

    def __init__(self, reserve_bytes: int = 0) -> None:
        self.dir = tempfile.mkdtemp(prefix="rectest_")
        self.state = RecordState()
        self.rec = Recorder(self.dir, reserve_bytes=reserve_bytes)

    def cleanup(self) -> None:
        self.rec.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    def names(self) -> List[str]:
        return sorted(os.listdir(self.dir))

    def run(self, frames: int) -> None:
        for _ in range(frames):
            self.rec.sync(self.state, FRAME)


def test_defaults_are_inert() -> None:
    f = Fixture()
    try:
        assert f.state.wants_recording() is False, "boots into recording"
        f.run(3)
        assert f.names() == [], "wrote files without being asked: %r" % f.names()
    finally:
        f.cleanup()


def test_recording_rejects_the_string_false() -> None:
    # Same regression as follow_enabled: bool("false") is True, so coercion
    # would start a recording from a request meant to stop one.
    f = Fixture()
    try:
        rejected = f.state.apply({"recording": "false"})
        assert f.state.wants_recording() is False, '"false" started recording'
        assert "recording" in rejected, '"false" was not reported rejected'
    finally:
        f.cleanup()


def test_recording_rejects_non_bools() -> None:
    for bad in (1, 0, "true", "", None, [], {}):
        f = Fixture()
        try:
            f.state.apply({"recording": bad})
            assert f.state.wants_recording() is False, \
                "%r started recording" % (bad,)
        finally:
            f.cleanup()


def test_start_creates_a_part_file_not_a_finished_one() -> None:
    # A half-written file must never look finished: the phone could download it.
    f = Fixture()
    try:
        f.state.apply({"recording": True})
        f.run(3)
        names = f.names()
        assert len(names) == 1, "expected one file, got %r" % names
        assert names[0].endswith(".part"), "in-progress file is %r" % names[0]
    finally:
        f.cleanup()


def test_frames_are_written_verbatim() -> None:
    f = Fixture()
    try:
        f.state.apply({"recording": True})
        f.run(5)
        f.state.apply({"recording": False})
        f.rec.sync(f.state, FRAME)
        path = os.path.join(f.dir, f.names()[0])
        with open(path, "rb") as fh:
            assert fh.read() == FRAME * 5, "frames were not appended verbatim"
    finally:
        f.cleanup()


def test_stop_finalizes_the_file() -> None:
    f = Fixture()
    try:
        f.state.apply({"recording": True})
        f.run(3)
        f.state.apply({"recording": False})
        f.rec.sync(f.state, FRAME)
        names = f.names()
        assert names == ["rec_0001.mjpeg"], "after stop the dir holds %r" % names
    finally:
        f.cleanup()


def test_close_finalizes_an_open_recording() -> None:
    # The Ctrl-C path. An unfinalized file is the thing this whole design is
    # trying to avoid.
    f = Fixture()
    try:
        f.state.apply({"recording": True})
        f.run(3)
        f.rec.close()
        assert f.names() == ["rec_0001.mjpeg"], \
            "close() left %r" % f.names()
    finally:
        f.cleanup()


def test_a_frame_that_failed_to_encode_is_skipped_not_written() -> None:
    f = Fixture()
    try:
        f.state.apply({"recording": True})
        f.rec.sync(f.state, FRAME)
        f.rec.sync(f.state, None)
        f.rec.sync(f.state, FRAME)
        f.state.apply({"recording": False})
        f.rec.sync(f.state, None)
        path = os.path.join(f.dir, "rec_0001.mjpeg")
        with open(path, "rb") as fh:
            data = fh.read()
        assert data == FRAME * 2, "None frame reached the file: %r" % data
    finally:
        f.cleanup()


def test_a_stop_lands_even_when_no_frame_can_be_encoded() -> None:
    # If encoding breaks mid-recording, sync() still gets called every frame
    # with None. The .part must not outlive the recording because of it.
    f = Fixture()
    try:
        f.state.apply({"recording": True})
        f.run(3)
        f.state.apply({"recording": False})
        f.rec.sync(f.state, None)
        assert f.names() == ["rec_0001.mjpeg"], \
            "stop with no frame left %r" % f.names()
    finally:
        f.cleanup()


def test_no_frames_at_all_creates_no_file() -> None:
    f = Fixture()
    try:
        f.state.apply({"recording": True})
        f.rec.sync(f.state, None)
        assert f.names() == [], "an unencodable start made %r" % f.names()
        assert os.listdir(f.dir) == [], "left %r" % os.listdir(f.dir)
    finally:
        f.cleanup()


def test_second_recording_gets_a_new_index() -> None:
    f = Fixture()
    try:
        for _ in range(2):
            f.state.apply({"recording": True})
            f.run(2)
            f.state.apply({"recording": False})
            f.rec.sync(f.state, FRAME)
        assert f.names() == ["rec_0001.mjpeg", "rec_0002.mjpeg"], \
            "indexes are %r" % f.names()
    finally:
        f.cleanup()


def test_index_continues_past_existing_files() -> None:
    # The board reboots between flights; the counter must not restart and
    # overwrite the previous flight.
    f = Fixture()
    try:
        open(os.path.join(f.dir, "rec_0007.mjpeg"), "wb").close()
        rec = Recorder(f.dir, reserve_bytes=0)
        f.state.apply({"recording": True})
        rec.sync(f.state, FRAME)
        rec.close()
        assert "rec_0008.mjpeg" in os.listdir(f.dir), \
            "next index landed on %r" % sorted(os.listdir(f.dir))
    finally:
        f.cleanup()


def test_listing_hides_unfinished_recordings() -> None:
    f = Fixture()
    try:
        f.state.apply({"recording": True})
        f.run(3)
        listed = [item["name"] for item in f.rec.list_recordings()]
        assert listed == [], "an in-progress recording was listed: %r" % listed
    finally:
        f.cleanup()


def test_listing_reports_finished_recordings_with_size() -> None:
    f = Fixture()
    try:
        f.state.apply({"recording": True})
        f.run(4)
        f.rec.close()
        listed = f.rec.list_recordings()
        assert len(listed) == 1, "listing is %r" % listed
        assert listed[0]["name"] == "rec_0001.mjpeg", "listing is %r" % listed
        assert listed[0]["bytes"] == len(FRAME) * 4, \
            "size reported as %r" % listed[0]["bytes"]
    finally:
        f.cleanup()


def test_resolve_accepts_a_real_recording() -> None:
    f = Fixture()
    try:
        f.state.apply({"recording": True})
        f.run(2)
        f.rec.close()
        assert f.rec.resolve("rec_0001.mjpeg") is not None, \
            "a real recording was not resolvable"
    finally:
        f.cleanup()


def test_resolve_rejects_traversal() -> None:
    # Everything here arrives from an unauthenticated phone.
    f = Fixture()
    try:
        for bad in ("../etc/passwd", "..\\windows\\system32", "/etc/passwd",
                    "rec_0001.mjpeg/../../etc/passwd", "....//rec_0001.mjpeg"):
            assert f.rec.resolve(bad) is None, "%r resolved to a path" % bad
    finally:
        f.cleanup()


def test_resolve_rejects_names_outside_the_pattern() -> None:
    f = Fixture()
    try:
        for bad in ("rec_0001.part", "rec_0001.mjpeg.part", "notes.txt",
                    "rec_1.mjpeg", "", "rec_0001.MJPEG"):
            assert f.rec.resolve(bad) is None, "%r resolved to a path" % bad
    finally:
        f.cleanup()


def test_resolve_rejects_a_name_that_does_not_exist() -> None:
    f = Fixture()
    try:
        assert f.rec.resolve("rec_9999.mjpeg") is None, \
            "a missing file resolved to a path"
    finally:
        f.cleanup()


def test_low_space_refuses_to_start_and_says_so() -> None:
    # Silently not recording is worse than not recording.
    f = Fixture(reserve_bytes=1 << 60)
    try:
        f.state.apply({"recording": True})
        f.run(3)
        assert f.names() == [], "started recording below the reserve"
        assert f.state.to_dict()["is_recording"] is False, \
            "reported recording while refusing to record"
        assert f.state.to_dict()["last_error"], \
            "refused to record without reporting why"
    finally:
        f.cleanup()


def test_published_state_tracks_an_active_recording() -> None:
    f = Fixture()
    try:
        f.state.apply({"recording": True})
        f.run(3)
        d = f.state.to_dict()
        assert d["is_recording"] is True, "active recording not published"
        assert d["rec_id"] == "rec_0001.mjpeg", "rec_id is %r" % d["rec_id"]
        assert d["bytes_written"] == len(FRAME) * 3, \
            "bytes_written is %r" % d["bytes_written"]
    finally:
        f.cleanup()


def test_published_state_clears_after_stop() -> None:
    f = Fixture()
    try:
        f.state.apply({"recording": True})
        f.run(3)
        f.state.apply({"recording": False})
        f.rec.sync(f.state, FRAME)
        d = f.state.to_dict()
        assert d["is_recording"] is False, "still reports recording after stop"
        assert d["rec_id"] is None, "rec_id lingers as %r" % d["rec_id"]
    finally:
        f.cleanup()


def test_a_write_failure_does_not_raise_into_the_tracking_loop() -> None:
    # A recorder fault must never take down tracking -- the drone is flying.
    f = Fixture()
    try:
        f.state.apply({"recording": True})
        f.run(2)
        f.rec._f.close()          # simulate the file handle dying underneath us
        f.rec.sync(f.state, FRAME)
        assert f.state.to_dict()["last_error"], \
            "a write failure was swallowed without reporting"
        assert f.state.to_dict()["is_recording"] is False, \
            "kept reporting a recording that had failed"
    finally:
        f.cleanup()


def test_empty_command_leaves_recording_alone() -> None:
    # The 2Hz poll posts {}; it must not stop a recording.
    f = Fixture()
    try:
        f.state.apply({"recording": True})
        f.run(2)
        assert f.state.apply({}) == [], "empty command reported rejections"
        f.run(2)
        assert f.state.wants_recording() is True, "the poll stopped a recording"
    finally:
        f.cleanup()


def main() -> None:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failures: List[Tuple[str, str]] = []
    for fn in tests:
        name = fn.__name__
        try:
            fn()
            print("  PASS  %s" % name)
        except AssertionError as e:
            failures.append((name, str(e)))
            print("  FAIL  %s\n          %s" % (name, e))
    print("\n%d/%d passed" % (len(tests) - len(failures), len(tests)))
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
