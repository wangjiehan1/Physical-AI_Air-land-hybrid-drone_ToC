# Person tracking for the drone (MixFormerV2 method on MaixCAM2)

Single-person follow tracker for the MaixCAM2, built by transplanting the
**MixFormerV2** (NeurIPS 2023) tracking method onto the YOLO11n detector the
board already runs. It produces exactly the per-frame record the technical
route §9 requires (target present, class, confidence, center, w/h, **stable
target ID**, timestamp) plus the normalized center error for PX4.

## Files

| File | Purpose |
|---|---|
| `tracker_core.py` | Hardware-independent tracker logic (testable on a PC) |
| `person_tracker.py` | MaixPy app: camera → YOLO11n → tracker → LCD/report |
| `mixformer_port/` | Path to running the *real* MixFormerV2-S on the NPU later |

## Why not run MixFormerV2 itself on the board?

MixFormerV2-S is a 4-block ViT-Base-width transformer (~16 M params, 298
tokens, LayerNorm/Softmax everywhere) and the repo ships **no** ONNX/TensorRT
export. On a 1 GB MaixCAM2 that must simultaneously run YOLO, 4K recording and
streaming (§13 priority order), it is not deployable today. What *is*
transferable is its tracking method, which is what makes it robust in crowds:

| MixFormerV2 mechanism | Here |
|---|---|
| Search region: square crop centered on previous box, side = 4.5·√(w·h) | Detections only accepted inside that window; `search_factor = 4.5` |
| Immutable frame-1 template (never overwritten → bounds drift) | `anchor_hist`, captured at lock-on, never touched |
| Online template, replaced only by the interval's **highest-confidence** crop scoring > 0.5 | `online_hist` + `update_interval = 25`, `update_score_th = 0.5` |
| Confidence score gates template updates (anti-contamination) | Combined appearance/motion/size score gates updates the same way |
| — (no window penalty; known weakness in crowds) | Added motion prior toward previous position |
| — (no lost-target recovery; known weakness) | Lost → freeze state, widen window ×1.25/frame, then global re-acquire matched against the **anchor** template only |

Appearance is an HSV torso-band histogram (clothing color) instead of ViT
features — cheap on the A53 cores, discriminative enough between nearby people,
and the two-template + gated-update logic around it is verbatim MixFormerV2.

## Running on the device

```bash
scp tracking/tracker_core.py tracking/person_tracker.py root@<cam-ip>:/root/tracking/
ssh root@<cam-ip> "cd /root/tracking && python person_tracker.py"
```

Expects the stock `yolo11n.mud` at `/root/models/` (maixhub model zoo #453,
same as `ram_test/`). Camera resolution follows the model (640×480 stock; the
§5 448×448 AI-channel question is unchanged by this module). The board's LCD
shows: grey boxes = all persons, green = locked target, yellow = current
search window.

Behavior: locks onto the highest-confidence person nearest the image center
(`select_mode = "center"`, or `"largest"`), then follows that one person
through the crowd. If it disappears, the state freezes and the search window
grows; after 20 lost frames it searches the whole frame but only re-locks on
someone matching the original (anchor) appearance — the same person keeps the
same target ID, per §9.

## Output → PX4

Every frame produces a `TargetReport` with the §9 error formula already
applied:

```
error_x = (target_cx - W/2) / (W/2)      # [-1, 1]
error_y = (target_cy - H/2) / (H/2)
```

`send_to_fc(report)` in `person_tracker.py` is the hook where the future
`mavlink_manager` (§10, UART @ 115200 to PX4) plugs in; it is a no-op until
that layer exists. `report.present` is the target-valid flag — the flight side
must treat `present == False` as "hold / do not chase".

## Tuning (`TrackerConfig`)

The defaults are MixFormerV2's own video-demo settings where applicable
(`search_factor 4.5`, `update_interval 25`, score gate `0.5`). Knobs that
matter in the field:

- `search_factor` — raise if the drone/target moves fast between frames
  (target escaping the yellow window = lost); costs nothing in compute here.
- `min_app_sim` (0.35) — hard appearance gate on acceptance; prevents a
  wrong-looking person standing where the target was from stealing the track
  (verified in the synthetic occlusion test). Raise in uniform crowds.
- `template_anchor_gate` (0.45) — a crop must still resemble the anchor to
  become the online template, so one bad association can't poison it.
- `reacquire_sim_th` (0.60) — raise if re-acquire ever grabs the wrong person;
  lower if it never re-locks.
- `w_appearance / w_motion / w_size` — in dense crowds raise appearance;
  with similar clothing raise motion.
- `ema_wh` — lower for smoother size (steadier distance estimate), at the
  cost of slower adaptation when the target approaches/recedes.

Note: `tracker_core.py` uses `cv2`/`numpy` (present in MaixPy on MaixCAM2)
for the appearance histograms; without them it degrades to motion+size only.
