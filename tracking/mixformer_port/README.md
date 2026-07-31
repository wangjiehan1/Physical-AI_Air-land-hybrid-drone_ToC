# Running the real MixFormerV2 on the MaixCAM2 NPU (future path)

The detection-based tracker in `../` is what runs today. This directory is
the migration path for running the actual **MixFormerV2-S** model on the
Axera NPU, should the histogram-appearance tracker prove insufficient in
very dense crowds.

Status: the ONNX export (step 1) is written and testable on a PC. Steps 2–3
are documented but **unverified on hardware** — ViT workloads
(LayerNorm/Softmax-heavy) on this NPU class are not a beaten path, and no
RAM/fps headroom measurement (`ram_test/`) has been run yet.

## Step 1 — PyTorch → ONNX (this directory)

```bash
# inside the MixFormerV2 repo's environment
python export_mixformer2_onnx.py \
    --repo C:/Users/Administrator/Documents/GitHub/MixFormerV2 \
    --config experiments/mixformer2_vit_online/224_depth4_mlp1_score.yaml \
    --checkpoint models/mixformerv2_small.pth.tar \
    --output mixformer2_small.onnx
```

Use **Small** only (depth 4, ~16 M params, 112/224 inputs, 298 tokens); Base
(~59 M) is out of reach. The script fixes the repo's hardcoded `.cuda()`
calls, wraps the model with `online_size = 1` semantics so all three inputs
have static shapes, bakes ImageNet normalization into the graph (device feeds
RGB 0–255), and cross-checks against onnxruntime.

Inputs/outputs of the exported graph:

```
template         1x3x112x112   frame-1 crop   (factor 2.0)
online_template  1x3x112x112   rotating crop
search           1x3x224x224   crop around previous box (factor 4.5)
→ pred_box_cxcywh 1x4  normalized to the search crop
→ pred_score      1x1  sigmoid confidence
```

## Step 2 — ONNX → .axmodel (Pulsar2)

The board runs `.axmodel` files (see `ram_test/`: the stock YOLO11n `.mud`
wraps two `.axmodel` blobs), produced by Axera's **Pulsar2** docker toolchain.
Outline:

- Calibration data: dump real (template, online_template, search) triplets by
  running the PyTorch tracker on a few tracking videos and saving the three
  crops per frame — random calibration data will wreck int8 accuracy.
- Quantization: the two softmax + weighted-sum ("soft-argmax") reductions in
  the box head and the final LayerNorms are int8-sensitive. If Pulsar2
  supports mixed precision, keep the MLP box/score heads (~1.3 M params) in
  fp16 and quantize only the ViT blocks.
- If an operator is unsupported, re-export with a lower/higher `--opset`
  before surgery on the model.

## Step 3 — .mud + tracker loop on device

MaixPy's `nn.NN` (generic model runner) loads a hand-written `.mud` manifest
pointing at the `.axmodel`. The per-frame loop to implement (mirrors
`lib/test/tracker/mixformer2_vit_online.py` in the MixFormerV2 repo):

1. Crop search region around the previous box: square side = 4.5·√(w·h),
   zero-pad at frame edges, resize to 224.
2. Run the model; `pred_box` is cxcywh normalized to the crop → map back to
   frame coords (`map_box_back`), clip with 10 px margin.
3. Template update: cache the highest-`pred_score` crop (> 0.5) within each
   25-frame interval as the next `online_template`; frame-1 `template` never
   changes.
4. Gate on `pred_score` (< ~0.4 → treat as lost; the model itself never
   detects loss).

Note the crop/resize per frame runs on CPU; at 15–20 fps target this is fine.

## Go / no-go

Run `ram_test/` first with the YOLO pipeline active, then measure this model
on top. If cmm/NPU headroom or fps collapses, stay with the detection-based
tracker — it implements the same MixFormerV2 tracking logic and its §9
output contract is identical, so the flight-control side never changes.
