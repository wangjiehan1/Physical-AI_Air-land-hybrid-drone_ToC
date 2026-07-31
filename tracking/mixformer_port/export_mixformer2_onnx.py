"""Export MixFormerV2 (online model, score head) to a static-shape ONNX file.

This is step 1 of running the real MixFormerV2 tracker on the MaixCAM2 NPU
(step 2 is Axera Pulsar2: onnx -> .axmodel -> .mud, see README.md).

Run inside the MixFormerV2 repo's Python environment (torch + the repo deps),
on CPU or GPU:

    python export_mixformer2_onnx.py \
        --repo C:/Users/Administrator/Documents/GitHub/MixFormerV2 \
        --config experiments/mixformer2_vit_online/224_depth4_mlp1_score.yaml \
        --checkpoint models/mixformerv2_small.pth.tar \
        --output mixformer2_small.onnx

Use the Small config/checkpoint (depth 4, 224 search / 112 template,
~16M params) — Base is far too heavy for this NPU.

The export uses online_size=1 semantics: inputs are exactly
    template        1x3xT xT   (frame-1 crop, factor 2.0)
    online_template 1x3xT xT   (rotating crop)
    search          1x3xS xS   (crop around previous box, factor 4.5)
so all shapes are static — a hard requirement for the NPU. Outputs:
    pred_box_cxcywh 1x4  normalized [0,1] within the search crop
    pred_score      1x1  sigmoid confidence

Repo quirks handled here:
  * MlpHead.indice is created with .cuda() in __init__ (head.py:26) and the
    tracker/preprocessor also hardcode .cuda() — on a CPU-only machine we
    monkeypatch .cuda to a no-op before importing the model code.
  * ImageNet mean/std normalization is baked into the graph by default, so
    the device feeds plain RGB 0..255 floats (Pulsar2 can also fold this).
"""

import argparse
import os
import sys

import torch
import torch.nn as nn

MEAN = [0.485, 0.456, 0.406]
STD = [0.229, 0.224, 0.225]


class ExportWrapper(nn.Module):
    def __init__(self, net, bake_norm=True):
        super().__init__()
        self.net = net
        self.bake_norm = bake_norm
        self.register_buffer("mean", torch.tensor(MEAN).view(1, 3, 1, 1) * 255.0)
        self.register_buffer("std", torch.tensor(STD).view(1, 3, 1, 1) * 255.0)

    def _norm(self, x):
        return (x - self.mean) / self.std

    def forward(self, template, online_template, search):
        if self.bake_norm:  # inputs are RGB 0..255
            template = self._norm(template)
            online_template = self._norm(online_template)
            search = self._norm(search)
        out = self.net(template, online_template, search,
                       softmax=True, run_score_head=True)
        pred_box = out["pred_boxes"].view(1, 4)          # cxcywh, [0,1]
        pred_score = torch.sigmoid(out["pred_scores"].view(1, 1))
        return pred_box, pred_score


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True, help="path to the MixFormerV2 repo")
    ap.add_argument("--config", required=True,
                    help="experiment yaml, relative to repo or absolute")
    ap.add_argument("--checkpoint", required=True,
                    help=".pth.tar checkpoint, relative to repo or absolute")
    ap.add_argument("--output", default="mixformer2.onnx")
    ap.add_argument("--opset", type=int, default=13)
    ap.add_argument("--no-bake-norm", action="store_true",
                    help="expect already-normalized inputs instead of RGB 0..255")
    args = ap.parse_args()

    repo = os.path.abspath(args.repo)
    sys.path.insert(0, repo)

    if not torch.cuda.is_available():
        # neutralize hardcoded .cuda() calls in the repo (e.g. head.py:26)
        torch.Tensor.cuda = lambda self, *a, **k: self
        nn.Module.cuda = lambda self, *a, **k: self

    from lib.config.mixformer2_vit_online.config import cfg, update_config_from_file
    from lib.models.mixformer2_vit import build_mixformer2_vit_online

    cfg_path = args.config if os.path.isabs(args.config) \
        else os.path.join(repo, args.config)
    update_config_from_file(cfg_path)

    model = build_mixformer2_vit_online(cfg, train=False)

    ckpt_path = args.checkpoint if os.path.isabs(args.checkpoint) \
        else os.path.join(repo, args.checkpoint)
    try:
        ckpt = torch.load(ckpt_path, map_location="cpu", weights_only=False)
    except TypeError:  # torch < 1.13 has no weights_only kwarg
        ckpt = torch.load(ckpt_path, map_location="cpu")
    state_dict = ckpt.get("net", ckpt) if isinstance(ckpt, dict) else ckpt
    missing, unexpected = model.load_state_dict(state_dict, strict=False)
    if missing:
        print("missing keys:", missing)
    if unexpected:
        print("unexpected keys:", unexpected)

    model.box_head.indice = model.box_head.indice.float().cpu()
    model.eval()

    wrapper = ExportWrapper(model, bake_norm=not args.no_bake_norm).eval()

    t_sz = cfg.TEST.TEMPLATE_SIZE
    s_sz = cfg.TEST.SEARCH_SIZE
    print("template %dx%d  search %dx%d" % (t_sz, t_sz, s_sz, s_sz))
    dummy = (torch.rand(1, 3, t_sz, t_sz) * 255,
             torch.rand(1, 3, t_sz, t_sz) * 255,
             torch.rand(1, 3, s_sz, s_sz) * 255)

    with torch.no_grad():
        box, score = wrapper(*dummy)
        print("sanity forward: box=%s score=%.4f" %
              (box.numpy().round(4).tolist(), score.item()))

    torch.onnx.export(
        wrapper, dummy, args.output,
        input_names=["template", "online_template", "search"],
        output_names=["pred_box_cxcywh", "pred_score"],
        opset_version=args.opset,
        do_constant_folding=True,
    )
    print("wrote", args.output)

    try:
        import onnxruntime as ort
        sess = ort.InferenceSession(args.output,
                                    providers=["CPUExecutionProvider"])
        outs = sess.run(None, {"template": dummy[0].numpy(),
                               "online_template": dummy[1].numpy(),
                               "search": dummy[2].numpy()})
        diff = float(abs(outs[0] - box.numpy()).max())
        print("onnxruntime check: max box diff vs torch = %.2e" % diff)
    except ImportError:
        print("onnxruntime not installed - skipping numerical check")


if __name__ == "__main__":
    main()
