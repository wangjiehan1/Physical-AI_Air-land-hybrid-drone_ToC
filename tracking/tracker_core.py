"""Single-person tracker for the drone, using the MixFormerV2 tracking method.

MixFormerV2 (NeurIPS 2023) cannot run its ViT on the MaixCAM2 NPU alongside
YOLO today, so this module transplants its *method* onto per-frame YOLO
detections:

  1. Search region  -- candidates are only accepted inside a square window
     centered on the previous target state, side = search_factor * sqrt(w*h)
     (MixFormerV2 `sample_target()`, search_factor 4.5).
  2. Two templates  -- an immutable "anchor" appearance template captured at
     init (frame-1 template, never overwritten -> bounds drift) and one
     "online" template that adapts to viewpoint/lighting changes.
  3. Confidence-gated online template update -- within every
     `update_interval` window keep the highest-scoring crop, commit it only
     if its score exceeded `update_score_th` (MixFormerV2 hardcodes 0.5),
     with optional `max_score_decay`.
  4. Score gating / lost handling -- MixFormerV2 lacks re-detection (its
     known weakness); here a miss freezes the state, progressively widens
     the search window, and finally re-acquires globally by matching the
     *anchor* template only.

Appearance is an HSV torso-region histogram (cheap on the A53 cores) instead
of ViT features; motion and size priors are added because MixFormerV2 has no
window penalty, which hurts in crowded scenes.

This file is hardware-independent (plain Python; cv2/numpy optional) so the
logic can be unit-tested on a PC. `person_tracker.py` is the MaixPy entry.
"""

import math

try:
    import cv2
    import numpy as np
    _HAS_CV = True
except ImportError:  # appearance term degrades to neutral, motion+size still work
    _HAS_CV = False


class TrackerConfig:
    # --- MixFormerV2-derived parameters (defaults = its video-demo settings) ---
    search_factor = 4.5        # crop side = factor * sqrt(w*h)  [TEST.SEARCH_FACTOR]
    update_interval = 25       # frames between online-template commits
    update_score_th = 0.5      # min score to cache a crop as template candidate
    max_score_decay = 1.0      # 1.0 = off (MixFormerV2 default)

    # --- detection / candidate acceptance ---
    det_conf_th = 0.35         # min YOLO confidence to be a candidate
    init_conf_th = 0.55        # min YOLO confidence to lock a new target
    accept_th = 0.40           # min combined score to accept a candidate
    min_app_sim = 0.35         # hard appearance gate: a candidate whose looks
                               # don't match either template is rejected even if
                               # it sits exactly where the target was (crowds!)
    template_anchor_gate = 0.45  # a crop may become the online template only if
                               # it still resembles the anchor (anti-contamination)
    select_mode = "center"     # initial target pick: "center" | "largest"

    # --- candidate scoring weights (sum needn't be 1; normalized at runtime) ---
    w_appearance = 0.5
    w_motion = 0.3             # window prior MixFormerV2 lacks; helps in crowds
    w_size = 0.2

    # --- lost-target handling ---
    lost_grow = 1.25           # search window growth per lost frame
    reacquire_after = 20       # lost frames before global re-acquire is allowed
    reacquire_sim_th = 0.60    # anchor-template similarity needed to re-acquire
    give_up_after = 0          # lost frames before dropping the target id (0 = never)

    # --- smoothing ---
    ema_wh = 0.5               # EMA factor on w/h (MixFormerV2 takes raw boxes; raw
                               # size jitters, and size drives distance estimates)


class Detection:
    """One person detection in pixel coords, top-left origin."""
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
    """Per-frame record required by technical route section 9."""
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
    """HSV H-S histogram of the torso band of a person box.

    The central/upper part of the box (clothing) discriminates far better
    than the full box, whose margins are mostly background in crowds.
    """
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
    """Similarity in [0,1]; 1 = identical. Neutral 0.5 when unavailable."""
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
        self._reset_target()

    def _reset_target(self):
        self.target_id = None
        self.state = None            # (cx, cy, w, h)
        self.conf = 0.0
        self.lost_frames = 0
        self.anchor_hist = None      # frame-1 template: NEVER overwritten
        self.online_hist = None      # rotating online template
        self._cand_hist = None       # best candidate within current interval
        self._max_pred_score = -1.0

    # ------------------------------------------------------------------ init

    def _select_target(self, dets):
        best, best_key = None, None
        for d in dets:
            if d.conf < self.cfg.init_conf_th:
                continue
            if self.cfg.select_mode == "largest":
                key = d.w * d.h
            else:  # "center": prefer the person nearest the image center
                key = -math.hypot(d.cx - 0.5 * self.frame_w,
                                  d.cy - 0.5 * self.frame_h)
            if best is None or key > best_key:
                best, best_key = d, key
        return best

    def _start(self, frame_bgr, det):
        self.target_id = self._next_id
        self._next_id += 1
        self.state = (det.cx, det.cy, det.w, det.h)
        self.conf = det.conf
        self.lost_frames = 0
        self.anchor_hist = _torso_hist(frame_bgr, det.cx, det.cy, det.w, det.h)
        self.online_hist = self.anchor_hist
        self._cand_hist = None
        self._max_pred_score = -1.0

    # --------------------------------------------------------------- scoring

    def search_side(self):
        """Current search-window side in pixels (grows while lost)."""
        cx, cy, w, h = self.state
        side = self.cfg.search_factor * math.sqrt(max(w * h, 1.0))
        if self.lost_frames:
            side *= self.cfg.lost_grow ** min(self.lost_frames, 12)
        return min(side, 2.0 * max(self.frame_w, self.frame_h))

    def _score(self, det, hist, half_side):
        """Returns (combined_score, appearance_sim)."""
        cx, cy, w, h = self.state
        app = max(_hist_sim(hist, self.anchor_hist),
                  _hist_sim(hist, self.online_hist))
        dist = math.hypot(det.cx - cx, det.cy - cy)
        motion = max(0.0, 1.0 - dist / max(half_side, 1.0))
        s_prev = math.sqrt(max(w * h, 1.0))
        s_det = math.sqrt(max(det.w * det.h, 1.0))
        size = min(s_prev, s_det) / max(s_prev, s_det)
        c = self.cfg
        total_w = c.w_appearance + c.w_motion + c.w_size
        combined = (c.w_appearance * app + c.w_motion * motion
                    + c.w_size * size) / total_w
        return combined, app

    # ---------------------------------------------------------------- update

    def update(self, frame_bgr, dets, timestamp_ms):
        """dets: iterable of Detection (persons only). Returns TargetReport."""
        self.frame_id += 1
        cfg = self.cfg

        if self.target_id is None:
            det = self._select_target(dets)
            if det is not None:
                self._start(frame_bgr, det)
                return self._report(timestamp_ms, "init")
            return self._report(timestamp_ms, "searching")

        # 1. gather candidates inside the search window (MixFormerV2 crop)
        side = self.search_side()
        half = 0.5 * side
        cx, cy = self.state[0], self.state[1]
        cands = []
        for d in dets:
            if d.conf < cfg.det_conf_th:
                continue
            if abs(d.cx - cx) <= half and abs(d.cy - cy) <= half:
                hist = _torso_hist(frame_bgr, d.cx, d.cy, d.w, d.h)
                score, app = self._score(d, hist, half)
                # hard appearance gate: motion+size must not outvote a
                # wrong-looking person standing where the target was
                if app < cfg.min_app_sim:
                    continue
                cands.append((score, d, hist))

        if cands:
            score, det, hist = max(cands, key=lambda t: t[0])
            if score >= cfg.accept_th:
                self._hit(det, hist, score)
                return self._report(timestamp_ms, "tracking")

        # 2. miss: freeze state, widen window, eventually global re-acquire
        self.lost_frames += 1
        self.conf = 0.0
        if self.lost_frames >= cfg.reacquire_after:
            if self._reacquire(frame_bgr, dets):
                return self._report(timestamp_ms, "reacquired")
        if cfg.give_up_after and self.lost_frames >= cfg.give_up_after:
            self._reset_target()
            return self._report(timestamp_ms, "searching")
        return self._report(timestamp_ms, "lost")

    def _hit(self, det, hist, score):
        cfg = self.cfg
        _, _, pw, ph = self.state
        a = cfg.ema_wh
        # center taken raw (control loop needs responsiveness), size smoothed
        self.state = (det.cx, det.cy, a * det.w + (1 - a) * pw,
                      a * det.h + (1 - a) * ph)
        self.lost_frames = 0
        pred_score = 0.5 * score + 0.5 * det.conf
        self.conf = pred_score

        # MixFormerV2 online template update: cache the interval's best crop.
        # Extra anchor gate: a crop may only become a template candidate if it
        # still resembles the immutable anchor, so one wrong association can
        # never poison the online template.
        self._max_pred_score *= cfg.max_score_decay
        if pred_score > cfg.update_score_th and pred_score > self._max_pred_score:
            if hist is not None and \
                    _hist_sim(hist, self.anchor_hist) >= cfg.template_anchor_gate:
                self._cand_hist = hist
                self._max_pred_score = pred_score
        # ...and commit it at the interval boundary (anchor never changes)
        if self.frame_id % cfg.update_interval == 0:
            if self._cand_hist is not None:
                self.online_hist = self._cand_hist
            self._cand_hist = None
            self._max_pred_score = -1.0

    def _reacquire(self, frame_bgr, dets):
        """Global search, matched against the uncontaminated anchor only."""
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
        self.online_hist = self.anchor_hist  # discard possibly-drifted template
        self._cand_hist = None
        self._max_pred_score = -1.0
        return True

    # ---------------------------------------------------------------- report

    def _report(self, timestamp_ms, state_str):
        present = self.target_id is not None and self.lost_frames == 0 \
            and state_str in ("init", "tracking", "reacquired")
        if self.state is not None:
            cx, cy, w, h = self.state
            # section 9 normalized center error, [-1, 1]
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
