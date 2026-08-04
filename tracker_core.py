"""Single-person tracker for the drone. Uses the MixFormerV2 tracking method,
just not the MixFormerV2 model.

MixFormerV2 (NeurIPS 2023) is too heavy to run on the MaixCAM2's NPU
alongside YOLO, so instead of running the model we copied its approach and
rebuilt it with cheap per-frame math on top of YOLO's detections:

  1. Search region: only look for the target inside a square window
     centered on where it was last seen. Window side = search_factor *
     sqrt(w*h), same as MixFormerV2's sample_target() (search_factor 4.5).
  2. Two templates: an "anchor" snapshot taken at lock-on that's never
     touched again, plus an "online" snapshot that's allowed to slowly
     adapt as lighting/pose changes.
  3. Gated online template updates: every `update_interval` frames, keep
     whichever crop scored highest and only commit it if it cleared
     `update_score_th` (0.5, same as MixFormerV2). `max_score_decay` is an
     optional knob for letting that best-score bar decay over time.
  4. Lost handling: MixFormerV2 itself has no recovery story for a lost
     target (a known weak spot). Here, a miss freezes the state, widens the
     search window a bit more each missed frame, and eventually falls back
     to a full-frame search matched only against the anchor.
  5. Motion prediction (our addition, not MixFormerV2's): the target keeps
     walking between frames, so we track its velocity and search around
     where it should be now instead of where it was. Velocity is measured in
     pixels per SECOND using the real frame timestamps, because under load
     the board drops frames (docs section 6) and anything per-frame would
     read as double speed exactly when things are hardest.

For "does this look like the target" we use an HSV histogram of the torso
region instead of learned ViT features, since that's much cheaper to run on
the board's CPU cores. Motion and size are folded into the score too, since MixFormerV2
has no window/motion penalty on its own, which is one of the things it
struggles with in crowds.

This file has no hardware dependencies (cv2/numpy are optional), so it can
be run and tested on a regular PC. `person_tracker.py` is the actual
MaixPy entry point that runs it on the drone.
"""

import math

try:
    import cv2
    import numpy as np
    _HAS_CV = True
except ImportError:  # no cv2 -> appearance score just goes neutral, motion+size still work
    _HAS_CV = False
    print("WARNING: cv2/numpy not available -- appearance matching is OFF. "
          "The tracker is running on motion+size only, and can't reacquire a "
          "lost target anymore (reacquire needs an appearance match).")


class TrackerConfig:
    # MixFormerV2's video-demo settings
    search_factor = 2.0        # search window side = factor * sqrt(w*h).
                               # MixFormerV2 uses 4.5, but there it's a CROP size:
                               # grab a generous region, resize it, let the network
                               # find the target inside. Here the window is a hard
                               # acceptance gate instead -- anyone inside it is a
                               # candidate -- so 4.5 was far too loose. For a human
                               # (height ~2.6x width) 4.5 works out to 7.3x shoulder
                               # width at ANY distance, i.e. over half the frame.
                               # 2.0 gives ~3.2 widths, which still covers a frame
                               # of movement with room to spare now that the center
                               # is predicted rather than assumed stale.
    update_interval = 25       # how often (in frames) the online template can update
    update_score_th = 0.5      # a crop needs at least this score to be considered
    max_score_decay = 1.0      # 1.0 = disabled (MixFormerV2's own default)

    # what counts as a usable detection
    det_conf_th = 0.35         # minimum YOLO confidence to even look at a box
    init_conf_th = 0.55        # minimum confidence to lock onto a new target
    accept_th = 0.40           # minimum combined score to accept a match
    min_app_sim = 0.35         # appearance floor: reject a candidate that just
                               # doesn't look right, even if it's sitting exactly
                               # where the target used to be (this is what saves us in crowds)
    template_anchor_gate = 0.45  # a crop can only become the online template if it
                               # still resembles the anchor, which stops one bad match
                               # from slowly corrupting what we think the target looks like
    select_mode = "largest"     # how to pick the initial target: "center" | "largest"

    # weights for combining the three scoring signals (they don't need to sum to 1)
    w_appearance = 0.5
    w_motion = 0.3             # MixFormerV2 has no motion prior at all; this is our addition, helps in crowds
    w_size = 0.2

    # what happens once we lose the target
    lost_grow = 1.25           # how much the search window grows per missed frame
    reacquire_after = 20       # missed frames before we allow a full-frame search
    reacquire_sim_th = 0.60    # how closely a candidate needs to match the anchor to reacquire
    give_up_after = 0          # missed frames before we drop the target entirely (0 = never give up)

    # smoothing
    ema_wh = 0.5               # EMA on box width/height. MixFormerV2 uses raw boxes,
                               # but raw size is jittery and we use size to estimate distance,
                               # so we smooth it here instead.

    # velocity prediction: guess where the target moved to instead of assuming
    # it stayed put. Everything here is in pixels per SECOND, never per frame --
    # docs section 6 says frames get dropped under load, so per-frame numbers
    # would silently double whenever the board gets busy.
    vel_tau_s = 0.15           # smoothing time constant, in seconds (~3 frames at 20fps).
                               # Not a plain EMA factor: the actual blend weight is
                               # recomputed from the real elapsed time each frame, so the
                               # amount of smoothing stays the same whether we're running
                               # at 20fps or dropping to 8fps.
    vel_max_frac = 0.5         # speed cap, as a fraction of frame width per second.
                               # 0.5 = a sprinter crossing half the frame every second.
                               # Anything faster is a bad match, not a fast person.
    vel_max_extrap_s = 0.5     # never guess further ahead than this many seconds.
                               # Past ~0.5s the velocity is stale and extrapolating
                               # it just throws the search window off the screen.


class Detection:
    # 5 Fields for each person
    __slots__ = ("x", "y", "w", "h", "conf")

    def __init__(self, x, y, w, h, conf):
        self.x, self.y, self.w, self.h, self.conf = x, y, w, h, conf

    @property
    def cx(self):
        return self.x + 0.5 * self.w

    @property
    def cy(self):
        return self.y + 0.5 * self.h


class TargetReport:
    # What we hand back every frame, matching the record format from technical route section 9
    __slots__ = ("present", "class_id", "conf", "cx", "cy", "w", "h",
                 "target_id", "timestamp_ms", "error_x", "error_y", "state")

    def __init__(self, **kw):
        for k in self.__slots__:
            setattr(self, k, kw.get(k))

    def line(self):
        if not self.present:
            return "target=none state=%s ts=%d" % (self.state, self.timestamp_ms)
        return ("target=id%d conf=%.2f c=(%.0f,%.0f) wh=(%.0f,%.0f) "
                "err=(%+.3f,%+.3f) state=%s ts=%d" %
                (self.target_id, self.conf, self.cx, self.cy, self.w, self.h,
                 self.error_x, self.error_y, self.state, self.timestamp_ms))


def _torso_hist(frame_bgr, cx, cy, w, h):
    # Get color of the torso of the person we're detecting
    if not _HAS_CV or frame_bgr is None:
        return None
    fh, fw = frame_bgr.shape[:2]
    x1 = int(max(0, cx - 0.35 * w))
    x2 = int(min(fw, cx + 0.35 * w))
    y1 = int(max(0, cy - 0.40 * h))
    y2 = int(min(fh, cy + 0.10 * h))
    if x2 - x1 < 4 or y2 - y1 < 4:
        return None
    crop = frame_bgr[y1:y2, x1:x2]
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    hist = cv2.calcHist([hsv], [0, 1], None, [16, 16], [0, 180, 0, 256])
    cv2.normalize(hist, hist, 1.0, 0.0, cv2.NORM_L1)
    return hist


def _hist_sim(a, b):
    # How similar two histograms are
    if a is None or b is None:
        return 0.5
    return max(0.0, 1.0 - cv2.compareHist(a, b, cv2.HISTCMP_BHATTACHARYYA))


class PersonTracker:
    def __init__(self, cfg, frame_w, frame_h):
        self.cfg = cfg
        self.frame_w = frame_w
        self.frame_h = frame_h
        self.frame_id = 0
        self._next_id = 1
        # absolute speed cap in px/s, derived from the frame size once at startup
        self.vel_max = cfg.vel_max_frac * frame_w
        self._reset_target()

    def _reset_target(self):
        self.target_id = None
        self.state = None            # (cx, cy, w, h) -- last MEASURED position
        self.conf = 0.0
        self.lost_frames = 0
        self.anchor_hist = None      # frozen at lock-on, never touched again
        self.online_hist = None      # the adaptive snapshot
        self._cand_hist = None       # best candidate seen so far this update interval
        self._max_pred_score = -1.0
        self.vx = 0.0                # px per second
        self.vy = 0.0
        self.last_ts = None          # timestamp (ms) of the last confirmed sighting
        self.pred_center = None      # where we guessed the target is this frame,
                                     # kept only so the overlay can draw the box we
                                     # actually searched (never goes into the report)

# locking onto a target

    def _select_target(self, dets):
        best, best_key = None, None
        for d in dets:
            if d.conf < self.cfg.init_conf_th:
                continue
            if self.cfg.select_mode == "largest":
                key = d.w * d.h
            else:  # "center": prefer whoever's closest to the middle of the frame
                key = -math.hypot(d.cx - 0.5 * self.frame_w,
                                  d.cy - 0.5 * self.frame_h)
            if best is None or key > best_key:
                best, best_key = d, key
        return best

    def _start(self, frame_bgr, det, timestamp_ms):
        self.target_id = self._next_id
        self._next_id += 1
        self.state = (det.cx, det.cy, det.w, det.h)
        self.conf = det.conf
        self.lost_frames = 0
        self.anchor_hist = _torso_hist(frame_bgr, det.cx, det.cy, det.w, det.h)
        self.online_hist = self.anchor_hist
        self._cand_hist = None
        self._max_pred_score = -1.0
        # guard 4: brand new target, we know nothing about how it moves yet
        self.vx = 0.0
        self.vy = 0.0
        self.last_ts = timestamp_ms
        self.pred_center = None

# guessing where the target went

    def _learn_velocity(self, new_cx, new_cy, timestamp_ms):
        """Fold this sighting into the running velocity estimate (px/second).

        The blend weight is recomputed from the real elapsed time every frame
        rather than being a fixed number. That matters: with a fixed weight,
        smoothing "over 3 frames" means 150ms at 20fps but 375ms at 8fps, so
        the tracker would behave differently whenever the board gets busy --
        the exact problem the px/second design exists to avoid. Deriving the
        weight from dt makes the result the same either way.
        """
        cfg = self.cfg
        prev_cx, prev_cy = self.state[0], self.state[1]

        if self.last_ts is None:      # no previous sighting to measure against
            self.last_ts = timestamp_ms
            return
        dt = (timestamp_ms - self.last_ts) / 1000.0
        self.last_ts = timestamp_ms
        if dt <= 0.0:                 # same timestamp, or the clock went backwards
            return

        inst_vx = (new_cx - prev_cx) / dt
        inst_vy = (new_cy - prev_cy) / dt
        a = 1.0 - math.exp(-dt / max(cfg.vel_tau_s, 1e-6))
        self.vx = a * inst_vx + (1.0 - a) * self.vx
        self.vy = a * inst_vy + (1.0 - a) * self.vy

        # guard 2: a wrong match on the far side of the frame produces a huge
        # bogus velocity, which drags the search window even further wrong next
        # frame, which makes the next match worse -- that's the runaway. Cap the
        # magnitude but keep the direction.
        speed = math.hypot(self.vx, self.vy)
        if speed > self.vel_max:
            scale = self.vel_max / speed
            self.vx *= scale
            self.vy *= scale

    def _predicted_center(self, timestamp_ms):
        """Where the target probably is *now*, vs. where we last measured it."""
        cx, cy = self.state[0], self.state[1]
        if self.last_ts is None:
            return cx, cy
        dt = (timestamp_ms - self.last_ts) / 1000.0
        if dt <= 0.0:
            return cx, cy
        # guard 1: after a long gap the velocity is stale, and extrapolating it
        # for the full elapsed time walks the guess clean off the screen. This
        # also covers "decay while lost" -- no separate decay needed.
        dt = min(dt, self.cfg.vel_max_extrap_s)
        return cx + self.vx * dt, cy + self.vy * dt

    def search_center(self):
        """Center of the window we searched last frame, for drawing the overlay.

        This is the predicted position, so the yellow box on screen shows where
        the tracker actually looked -- not where the target was last measured.
        Display only; the report never uses it.
        """
        if self.pred_center is not None:
            return self.pred_center
        if self.state is None:
            return None
        return self.state[0], self.state[1]

# scoring candidates

    def search_side(self):
        # How big the search window is right now (grows the longer we've been lost).
        cx, cy, w, h = self.state
        side = self.cfg.search_factor * math.sqrt(max(w * h, 1.0))
        if self.lost_frames:
            side *= self.cfg.lost_grow ** min(self.lost_frames, 12)
        return min(side, 2.0 * max(self.frame_w, self.frame_h))

    # Similarity Score
    def _score(self, det, hist, half_side, pred_cx, pred_cy):
        """Returns (combined_score, appearance_sim).

        Distance is measured from the *predicted* center, not the last measured
        one: the question we care about is "how close is this person to where
        the target is now", not "to where it was".
        """
        w, h = self.state[2], self.state[3]
        app = max(_hist_sim(hist, self.anchor_hist),
                  _hist_sim(hist, self.online_hist))
        dist = math.hypot(det.cx - pred_cx, det.cy - pred_cy)
        motion = max(0.0, 1.0 - dist / max(half_side, 1.0))
        s_prev = math.sqrt(max(w * h, 1.0))
        s_det = math.sqrt(max(det.w * det.h, 1.0))
        size = min(s_prev, s_det) / max(s_prev, s_det)
        c = self.cfg
        total_w = c.w_appearance + c.w_motion + c.w_size
        combined = (c.w_appearance * app + c.w_motion * motion
                    + c.w_size * size) / total_w
        return combined, app

    def _app_gate(self):
        """How closely a candidate must match before we'll even consider it.

        While we can still see the target (lost_frames == 0) the position
        prior is trustworthy, so min_app_sim is enough. Once we're lost the
        window keeps growing, so position stops telling people apart, and this
        gate ramps up to reacquire_sim_th instead.

        Without the ramp the windowed path stays looser than the full-frame
        reacquire that comes after it, which is backwards: someone scoring only
        min_app_sim (0.35) could steal the target during the ~20 lost frames
        BEFORE the strict 0.60 check ever gets a chance to run.
        """
        cfg = self.cfg
        if not self.lost_frames or cfg.reacquire_after <= 0:
            return cfg.min_app_sim
        if cfg.reacquire_sim_th <= cfg.min_app_sim:
            return cfg.min_app_sim   # already strict enough, nothing to ramp
        t = min(1.0, float(self.lost_frames) / cfg.reacquire_after)
        return cfg.min_app_sim + t * (cfg.reacquire_sim_th - cfg.min_app_sim)

    # the per-frame update

    def update(self, frame_bgr, dets, timestamp_ms):
        """dets: this frame's person detections. Returns a TargetReport."""
        self.frame_id += 1
        cfg = self.cfg

        if self.target_id is None:
            det = self._select_target(dets)
            if det is not None:
                self._start(frame_bgr, det, timestamp_ms)
                return self._report(timestamp_ms, "init")
            return self._report(timestamp_ms, "searching")

        # look for the target inside the current search window, centered on
        # where we think it is now rather than where we last saw it
        side = self.search_side()
        half = 0.5 * side
        app_gate = self._app_gate()   # tightens the longer we've been lost
        cx, cy = self._predicted_center(timestamp_ms)
        self.pred_center = (cx, cy)
        cands = []
        for d in dets:
            if d.conf < cfg.det_conf_th:
                continue
            if abs(d.cx - cx) <= half and abs(d.cy - cy) <= half:
                hist = _torso_hist(frame_bgr, d.cx, d.cy, d.w, d.h)
                score, app = self._score(d, hist, half, cx, cy)
                # a candidate that just doesn't look right gets rejected outright,
                # even if it's sitting right where the target used to be
                if app < app_gate:
                    continue
                cands.append((score, d, hist))

        if cands:
            score, det, hist = max(cands, key=lambda t: t[0])
            if score >= cfg.accept_th:
                self._hit(det, hist, score, timestamp_ms)
                return self._report(timestamp_ms, "tracking")

        # nobody matched well enough this frame, so freeze, widen the search, and maybe reacquire
        self.lost_frames += 1
        self.conf = 0.0
        if self.lost_frames >= cfg.reacquire_after:
            if self._reacquire(frame_bgr, dets, timestamp_ms):
                return self._report(timestamp_ms, "reacquired")
        if cfg.give_up_after and self.lost_frames >= cfg.give_up_after:
            self._reset_target()
            return self._report(timestamp_ms, "searching")
        return self._report(timestamp_ms, "lost")

    def _hit(self, det, hist, score, timestamp_ms):
        cfg = self.cfg
        _, _, pw, ph = self.state
        # measure velocity first -- it needs the OLD center, which the next line
        # overwrites
        self._learn_velocity(det.cx, det.cy, timestamp_ms)
        a = cfg.ema_wh
        # keep the center responsive (the flight control loop needs that), just smooth the size
        self.state = (det.cx, det.cy, a * det.w + (1 - a) * pw,
                      a * det.h + (1 - a) * ph)
        self.lost_frames = 0
        pred_score = 0.5 * score + 0.5 * det.conf
        self.conf = pred_score

        # track the best-scoring crop seen this interval as a candidate for the
        # next online template. It still has to resemble the anchor, so one bad
        # match on its own can't end up corrupting the online template.
        self._max_pred_score *= cfg.max_score_decay
        if pred_score > cfg.update_score_th and pred_score > self._max_pred_score:
            if hist is not None and \
                    _hist_sim(hist, self.anchor_hist) >= cfg.template_anchor_gate:
                self._cand_hist = hist
                self._max_pred_score = pred_score
        # commit the winning candidate once we hit the interval boundary (anchor stays untouched)
        if self.frame_id % cfg.update_interval == 0:
            if self._cand_hist is not None:
                self.online_hist = self._cand_hist
            self._cand_hist = None
            self._max_pred_score = -1.0

    def _reacquire(self, frame_bgr, dets, timestamp_ms):
        """Full-frame search after being lost too long, matched against the anchor only."""
        best, best_sim = None, 0.0
        for d in dets:
            if d.conf < self.cfg.det_conf_th:
                continue
            sim = _hist_sim(_torso_hist(frame_bgr, d.cx, d.cy, d.w, d.h),
                            self.anchor_hist)
            if sim > best_sim:
                best, best_sim = d, sim
        if best is None or best_sim < self.cfg.reacquire_sim_th:
            return False
        self.state = (best.cx, best.cy, best.w, best.h)
        self.conf = best.conf * best_sim
        self.lost_frames = 0
        self.online_hist = self.anchor_hist  # the online template may have drifted, so reset it
        self._cand_hist = None
        self._max_pred_score = -1.0
        # guard 3: we just teleported somewhere else in the frame. The old
        # velocity described a different piece of motion and is meaningless now;
        # carrying it over would fling the next search window off in a random
        # direction. Start over from zero.
        self.vx = 0.0
        self.vy = 0.0
        self.last_ts = timestamp_ms
        self.pred_center = None
        return True

    # building the output

    def _report(self, timestamp_ms, state_str):
        present = self.target_id is not None and self.lost_frames == 0 \
            and state_str in ("init", "tracking", "reacquired")
        if self.state is not None:
            cx, cy, w, h = self.state
            # normalized center error in [-1, 1], per technical route section 9
            ex = (cx - 0.5 * self.frame_w) / (0.5 * self.frame_w)
            ey = (cy - 0.5 * self.frame_h) / (0.5 * self.frame_h)
        else:
            cx = cy = w = h = 0.0
            ex = ey = 0.0
        return TargetReport(present=present, class_id=0, conf=self.conf,
                            cx=cx, cy=cy, w=w, h=h,
                            target_id=self.target_id if self.target_id else -1,
                            timestamp_ms=timestamp_ms,
                            error_x=ex, error_y=ey, state=state_str)
