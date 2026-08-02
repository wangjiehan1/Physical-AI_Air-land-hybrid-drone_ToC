"""Velocity-prediction sanity checks. No camera, no YOLO, no MaixCAM2.

Covers the "Math / sanity" and "Guards actually fire" blocks of the validation
checklist in .claude/personal/plan.md. Feeds fake detections straight into
PersonTracker so every number is exact and repeatable.

Run:
    python test_velocity.py
"""

from typing import List, Optional, Sequence, Tuple

import numpy as np

from tracker_core import Detection, PersonTracker, TrackerConfig

FRAME_W = 640
FRAME_H = 480
PERSON_W = 60.0
PERSON_H = 160.0
RED = (0, 0, 200)      # BGR
BLUE = (200, 0, 0)


def person_at(cx: float, cy: float, conf: float = 0.9) -> Detection:
    """A person-sized detection centered on (cx, cy)."""
    return Detection(cx - PERSON_W / 2, cy - PERSON_H / 2, PERSON_W, PERSON_H, conf)


def make_frame(people: Sequence[Tuple[Detection, Tuple[int, int, int]]]) -> np.ndarray:
    """Synthetic BGR frame: each person is a solid block of one color.

    Solid colors make the torso histogram deterministic -- two people in the
    same color are a perfect appearance match, two in different colors are a
    total mismatch. That lets the tests isolate the motion logic.
    """
    frame = np.zeros((FRAME_H, FRAME_W, 3), dtype=np.uint8)
    for det, color in people:
        x1, y1 = max(0, int(det.x)), max(0, int(det.y))
        x2, y2 = min(FRAME_W, int(det.x + det.w)), min(FRAME_H, int(det.y + det.h))
        if x2 > x1 and y2 > y1:
            frame[y1:y2, x1:x2] = color
    return frame


def new_tracker() -> PersonTracker:
    return PersonTracker(TrackerConfig(), FRAME_W, FRAME_H)


def walk(tracker: PersonTracker, start_cx: float, step_px: float,
         step_ms: int, n_steps: int, start_ts: int = 1000,
         cy: float = 240.0) -> int:
    """Walk a target horizontally at a constant speed. Returns the final timestamp."""
    ts = start_ts
    cx = start_cx
    det = person_at(cx, cy)
    tracker.update(make_frame([(det, RED)]), [det], ts)
    for _ in range(n_steps):
        ts += step_ms
        cx += step_px
        det = person_at(cx, cy)
        tracker.update(make_frame([(det, RED)]), [det], ts)
    return ts


# ---------------------------------------------------------------- math / sanity

def test_stationary_target_has_zero_velocity() -> None:
    tracker = new_tracker()
    walk(tracker, start_cx=320.0, step_px=0.0, step_ms=50, n_steps=20)
    assert abs(tracker.vx) < 1e-6, "stationary target drifted: vx=%.4f" % tracker.vx
    assert abs(tracker.vy) < 1e-6, "stationary target drifted: vy=%.4f" % tracker.vy


def test_velocity_is_pixels_per_second() -> None:
    """20 px per 100 ms must read ~200 px/s, not 20 (per frame) or 0.2 (per ms).

    Deliberately uses a frame interval the board could actually hit (10fps).
    An earlier version used 100 px per 500 ms -- same 200 px/s on paper, but
    2fps, at which one step of motion overflows the search window and the
    tracker never gets a second sighting to measure against. See
    test_target_cannot_outrun_the_search_window_before_velocity_is_known.
    """
    tracker = new_tracker()
    walk(tracker, start_cx=100.0, step_px=20.0, step_ms=100, n_steps=20)
    assert 190.0 < tracker.vx < 210.0, \
        "expected ~200 px/s, got %.1f -- wrong time unit?" % tracker.vx


def test_target_cannot_outrun_the_search_window_before_velocity_is_known() -> None:
    """Bootstrap check: the window has to cover one frame of motion unaided.

    Prediction centers the window on where the target is going -- but only once
    a velocity exists. On the first step after lock-on there is none, so the
    target has to land inside the *stale* window or it is never seen a second
    time and the velocity never gets measured. That puts a floor on how small
    search_factor can go, and a floor on frame rate.
    """
    top_speed = TrackerConfig.vel_max_frac * FRAME_W        # 320 px/s, a sprint
    for fps in (20, 15, 10, 8):
        step_ms = int(1000 / fps)
        tracker = new_tracker()
        walk(tracker, start_cx=150.0, step_px=top_speed * step_ms / 1000.0,
             step_ms=step_ms, n_steps=6)
        assert tracker.lost_frames == 0, \
            "lost a sprinting target at %dfps before velocity was learned" % fps
        assert tracker.vx > 0.0, "no velocity learned at %dfps" % fps


def test_dropped_frames_do_not_change_the_measured_speed() -> None:
    """THE regression test for the whole timestamp design.

    Same motion, same total time, different frame rate. If the answers differ
    the tracker is really measuring px/frame, and it will read double speed
    exactly when the board is loaded enough to start dropping frames.
    """
    fast = new_tracker()   # 20 fps: 10 px every 50 ms  -> 200 px/s
    walk(fast, start_cx=100.0, step_px=10.0, step_ms=50, n_steps=40)

    slow = new_tracker()   # 10 fps: 20 px every 100 ms -> 200 px/s
    walk(slow, start_cx=100.0, step_px=20.0, step_ms=100, n_steps=20)

    assert abs(fast.vx - slow.vx) < 5.0, \
        "frame rate changed the answer: %.1f vs %.1f px/s" % (fast.vx, slow.vx)
    assert 190.0 < fast.vx < 210.0, "expected ~200 px/s, got %.1f" % fast.vx


def test_identical_timestamps_do_not_divide_by_zero() -> None:
    tracker = new_tracker()
    det = person_at(320.0, 240.0)
    frame = make_frame([(det, RED)])
    for _ in range(5):
        tracker.update(frame, [det], 1000)   # clock never advances
    assert tracker.vx == 0.0 and tracker.vy == 0.0


def test_clock_going_backwards_is_ignored() -> None:
    tracker = new_tracker()
    walk(tracker, start_cx=320.0, step_px=0.0, step_ms=50, n_steps=3)
    det = person_at(400.0, 240.0)
    tracker.update(make_frame([(det, RED)]), [det], 500)   # earlier than before
    assert abs(tracker.vx) < 1.0, "negative dt produced velocity %.1f" % tracker.vx


def test_first_sighting_produces_no_velocity() -> None:
    """Lock-on must not invent a velocity out of an uninitialized timestamp."""
    tracker = new_tracker()
    det = person_at(320.0, 240.0)
    tracker.update(make_frame([(det, RED)]), [det], 999999)
    assert tracker.vx == 0.0 and tracker.vy == 0.0
    assert tracker.last_ts == 999999


def test_prediction_leads_the_last_measured_position() -> None:
    tracker = new_tracker()
    ts = walk(tracker, start_cx=100.0, step_px=10.0, step_ms=50, n_steps=40)
    measured_cx = tracker.state[0]
    pred_cx, _ = tracker._predicted_center(ts + 100)   # 100 ms later
    # ~200 px/s for 0.1 s -> ~20 px ahead
    assert 15.0 < (pred_cx - measured_cx) < 25.0, \
        "prediction moved %.1f px, expected ~20" % (pred_cx - measured_cx)


# ------------------------------------------------------------- guards actually fire

def test_velocity_is_clamped_and_does_not_run_away() -> None:
    """Guard 2: a bad match across the frame must not snowball."""
    tracker = new_tracker()
    walk(tracker, start_cx=280.0, step_px=0.0, step_ms=50, n_steps=5)

    # Whiplash: snap back and forth by 70 px every 50 ms. Taken at face value
    # that reads as 1400 px/s, over 4x the cap. The jump has to stay INSIDE the
    # search window, otherwise the detection is simply rejected and the clamp
    # never gets exercised -- the assertion below checks that it was accepted.
    ts = 1000 + 5 * 50
    for i in range(10):
        ts += 50
        cx = 280.0 + (70.0 if i % 2 else 0.0)
        det = person_at(cx, 240.0)
        tracker.update(make_frame([(det, RED)]), [det], ts)
        assert abs(tracker.state[0] - cx) < 1e-6, \
            "jump was rejected, not clamped -- this test proves nothing"
        # Compare against the cap derived from config, NOT tracker.vel_max:
        # asserting against the object's own field would make the test pass
        # automatically if the cap itself were broken or disabled.
        expected_cap = TrackerConfig.vel_max_frac * FRAME_W
        speed = (tracker.vx ** 2 + tracker.vy ** 2) ** 0.5
        assert speed <= expected_cap + 1e-6, \
            "velocity escaped the clamp: %.1f > %.1f" % (speed, expected_cap)


def test_extrapolation_is_capped_when_lost_for_a_long_time() -> None:
    """Guard 1: three seconds of loss must not put the guess off-screen."""
    tracker = new_tracker()
    ts = walk(tracker, start_cx=100.0, step_px=15.0, step_ms=50, n_steps=40)
    measured_cx = tracker.state[0]

    pred_cx, _ = tracker._predicted_center(ts + 3000)   # 3 s later
    drift = abs(pred_cx - measured_cx)
    cap = tracker.vel_max * TrackerConfig.vel_max_extrap_s
    assert drift <= cap + 1e-6, "drifted %.1f px, cap is %.1f" % (drift, cap)
    assert drift < FRAME_W, "prediction left the frame entirely"


def test_reacquire_resets_velocity() -> None:
    """Guard 3: after teleporting across the frame the old velocity is garbage."""
    cfg = TrackerConfig()
    tracker = new_tracker()
    ts = walk(tracker, start_cx=100.0, step_px=15.0, step_ms=50, n_steps=40)
    assert tracker.vx > 50.0, "setup failed: no velocity to reset"

    # target vanishes long enough to trigger the full-frame search
    for _ in range(cfg.reacquire_after - 1):
        ts += 50
        tracker.update(make_frame([]), [], ts)

    ts += 50
    far = person_at(80.0, 240.0)   # same red shirt, other side of the frame
    report = tracker.update(make_frame([(far, RED)]), [far], ts)

    assert report.state == "reacquired", "expected reacquire, got %s" % report.state
    assert tracker.vx == 0.0 and tracker.vy == 0.0, \
        "stale velocity survived reacquire: (%.1f, %.1f)" % (tracker.vx, tracker.vy)
    assert tracker.last_ts == ts


# ------------------------------------------------------------- didn't break anything

def test_report_error_uses_measured_position_not_prediction() -> None:
    """The prediction must never reach the flight-control path."""
    tracker = new_tracker()
    ts = walk(tracker, start_cx=100.0, step_px=15.0, step_ms=50, n_steps=40)
    assert tracker.vx > 50.0, "setup failed: no velocity in play"

    ts += 50
    det = person_at(tracker.state[0] + 15.0, 240.0)
    report = tracker.update(make_frame([(det, RED)]), [det], ts)

    expected_ex = (det.cx - FRAME_W / 2) / (FRAME_W / 2)
    assert abs(report.error_x - expected_ex) < 1e-9, \
        "error_x is %.6f, measured position says %.6f" % (report.error_x, expected_ex)
    assert report.cx == det.cx, "report.cx drifted from the measurement"


def test_present_is_false_while_lost() -> None:
    tracker = new_tracker()
    ts = walk(tracker, start_cx=320.0, step_px=5.0, step_ms=50, n_steps=10)
    ts += 50
    report = tracker.update(make_frame([]), [], ts)
    assert report.state == "lost"
    assert report.present is False, "flight side would keep chasing a lost target"


def test_prediction_picks_the_mover_over_a_closer_lookalike() -> None:
    """The point of the whole change, in miniature.

    Target walks right, then is hidden for a few frames (someone passes in
    front). When the crowd clears there are two people in identical red shirts:

      * a loiterer standing almost exactly where the target was last measured
      * the real target, further along, right where it should have walked to

    Appearance is a perfect tie -- that is the crowd case the histogram cannot
    solve. Position is the only signal left. Without prediction the loiterer is
    nearer and wins; with prediction the mover wins. The decoy is deliberately
    placed CLOSER to the stale position so that passing this test requires the
    prediction to actually be in use.
    """
    tracker = new_tracker()
    ts = walk(tracker, start_cx=150.0, step_px=15.0, step_ms=50, n_steps=20)
    last_seen_cx = tracker.state[0]
    assert tracker.vx > 100.0, "setup failed: target not moving"

    for _ in range(5):             # hidden behind someone for 5 frames
        ts += 50
        tracker.update(make_frame([]), [], ts)

    ts += 50
    # Work out where the target should have got to from the measured velocity,
    # rather than asking _predicted_center() -- the placement has to stay valid
    # even when prediction is switched off, or this test can't tell the two
    # cases apart.
    elapsed_s = min((ts - tracker.last_ts) / 1000.0, TrackerConfig.vel_max_extrap_s)
    lead = tracker.vx * elapsed_s
    assert lead > 40.0, "setup failed: target only travelled %.1f px" % lead

    mover = person_at(last_seen_cx + lead, 240.0)     # where the target walked to
    decoy = person_at(last_seen_cx + 5.0, 240.0)      # nearer the STALE position
    frame = make_frame([(mover, RED), (decoy, RED)])
    tracker.update(frame, [decoy, mover], ts)

    assert abs(tracker.state[0] - mover.cx) < 1e-6, \
        "picked the closer lookalike (cx=%.1f, wanted %.1f)" % (
            tracker.state[0], mover.cx)


def test_smoothing_speed_does_not_depend_on_frame_rate() -> None:
    """Why the blend weight is derived from dt instead of being a constant.

    A fixed EMA factor smooths over a fixed number of FRAMES, so halving the
    frame rate doubles how long the velocity takes to catch up -- the tracker
    would get sluggish exactly when the board is loaded. Deriving the weight
    from real elapsed time keeps the settling time roughly fixed in seconds.
    """
    def ms_to_catch_up(step_px: float, step_ms: int) -> Optional[int]:
        tracker = new_tracker()
        ts, cx = 1000, 100.0
        det = person_at(cx, 240.0)
        tracker.update(make_frame([(det, RED)]), [det], ts)
        for i in range(1, 200):
            ts += step_ms
            cx += step_px
            det = person_at(cx % FRAME_W, 240.0)
            tracker.update(make_frame([(det, RED)]), [det], ts)
            if tracker.vx >= 180.0:          # 90% of the true 200 px/s
                return i * step_ms
        return None

    fast = ms_to_catch_up(10.0, 50)     # 20 fps
    slow = ms_to_catch_up(20.0, 100)    # 10 fps
    assert fast is not None and slow is not None, "never reached 90% of true speed"
    assert abs(fast - slow) <= 120, \
        "settling time is frame-rate dependent: %dms vs %dms" % (fast, slow)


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
