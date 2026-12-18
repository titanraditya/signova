"""Export the letter MLPs and the Phase-3 word ensembles to ONNX (for the PWA / ONNX Runtime Web).

Each exported graph takes RAW (un-normalised) features and returns class probabilities; the
per-channel normalisation and the softmax are baked in, so the app only computes features.

  letters_<set>.onnx       input  "features" (N, 23 | 47) float32   = signova.letters.features(q)
                           output "probs"    (N, C)
  letters_<set>_glove.onnx same, from models/letters_glove_hinge/mlp_<set>_ft.pt (if it exists)
  words_<dir>_<arch>.onnx  input  "window"   (B, 64, 27 | 30) float32 = signova.dataset.features(...)
                                  per frame, window resampled to 64 frames (slerp)
                           output "probs"    (B, C) = mean softmax of the 5 LOSO checkpoints
                                  (the same ensemble realtime.WordModel uses for a new person)

Next to every .onnx a .json holds the class names and the input layout. Nothing else (feature
computation, gating, thresholds) is in the graph: that stays in realtime.py / its JS port.

    .venv/bin/python -m signova.export_onnx              # all default models -> models/onnx/
    .venv/bin/python -m signova.export_onnx --check      # + parity check vs PyTorch on real data
    .venv/bin/python -m signova.export_onnx --letters-only --check   # e.g. after a glove fine-tune
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import torch
from torch import nn

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "models" / "onnx"
OPSET = 18
LETTER_SETS = ("one10", "all26", "two26")
# glove fine-tuned letter models (signova.letters_finetune), exported when present
# since 2026-12-17: trained on clips rebuilt with the hinge drift tracker (models/letters_glove = old tracker)
GLOVE_DIR = ROOT / "models" / "letters_glove_hinge"
WORD_MODELS = (("phase3_combined", "cnn27"), ("phase3_combined", "cnn30"),
               ("phase3", "cnn27"), ("phase3", "cnn30"))


def _load(path):
    from signova.realtime import _torch_load
    return _torch_load(path)


class NormSoftmax(nn.Module):
    """(x - mean) / std -> net -> softmax over the last dim."""

    def __init__(self, net: nn.Module, mean, std):
        super().__init__()
        self.net = net
        self.register_buffer("mean", torch.as_tensor(np.asarray(mean), dtype=torch.float32))
        self.register_buffer("std", torch.as_tensor(np.asarray(std), dtype=torch.float32))

    def forward(self, x):
        return torch.softmax(self.net((x - self.mean) / self.std), dim=-1)


class Ensemble(nn.Module):
    def __init__(self, members):
        super().__init__()
        self.members = nn.ModuleList(members)

    def forward(self, x):
        return torch.stack([m(x) for m in self.members]).mean(0)


def letter_module(path: Path):
    from signova import letters as lt
    ck = _load(path)
    net = lt.make_mlp(len(ck["mean"]), len(ck["classes"]), hidden=ck.get("hidden", 128))
    net.load_state_dict(ck["state_dict"])
    meta = {"kind": "letters", "source": str(path.relative_to(ROOT)), "classes": list(ck["classes"]),
            "input": "features", "input_shape": ["N", len(ck["mean"])], "output": "probs",
            "hands": 2 if len(ck["mean"]) == lt.N_FEATURES_TWO else 1,
            "features": ck.get("features", "")}
    return NormSoftmax(net, ck["mean"], ck["std"]).eval(), meta


def word_module(paths):
    from signova.model import build_model
    members, ck = [], None
    for p in paths:
        ck = _load(p)
        net = build_model(ck["arch"], ck["n_features"], len(ck["classes"]), **ck.get("model_kwargs", {}))
        net.load_state_dict(ck["state_dict"])
        members.append(NormSoftmax(net, ck["mean"], ck["std"]))
    meta = {"kind": "words", "source": [str(Path(p).relative_to(ROOT)) for p in paths],
            "classes": list(ck["classes"]), "input": "window",
            "input_shape": ["B", ck["num_frames"], ck["n_features"]], "output": "probs",
            "feature_names": list(ck["feature_names"]),
            "note": "quaternions (w,x,y,z) normalised with w >= 0; gyro rad/s; acc m/s^2 (30 only)"}
    return Ensemble(members).eval(), meta


def export(module: nn.Module, example: torch.Tensor, meta: dict, out: Path) -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    batch = torch.export.Dim("batch", min=1, max=1024)
    torch.onnx.export(module, (example,), out, input_names=[meta["input"]], output_names=["probs"],
                      dynamic_shapes=({0: batch},), opset_version=OPSET, dynamo=True,
                      external_data=False, verbose=False)
    meta = dict(meta, opset=OPSET)
    out.with_suffix(".json").write_text(json.dumps(meta, indent=1, ensure_ascii=False))
    return out


def max_abs_diff(module: nn.Module, onnx_path: Path, x: np.ndarray) -> float:
    import onnxruntime as ort
    sess = ort.InferenceSession(str(onnx_path), providers=["CPUExecutionProvider"])
    got = sess.run(None, {sess.get_inputs()[0].name: x.astype(np.float32)})[0]
    with torch.no_grad():
        ref = module(torch.from_numpy(x.astype(np.float32))).numpy()
    return float(np.abs(got - ref).max())


def _real_letter_inputs(letter_set: str, n: int = 256) -> np.ndarray:
    """Features of real poses (letter photos + still WL frames), as the runtime would compute them."""
    from signova import letters as lt
    d = lt.build_dataset(letter_set, ROOT / "data/virtual_letters/agungmrf_poses.csv", ROOT / "data/virtual")
    idx = np.random.default_rng(0).choice(len(d["q"]), size=min(n, len(d["q"])), replace=False)
    return lt.features(d["q"][idx])


def _real_word_inputs(n_features: int, n: int = 32) -> np.ndarray:
    """64-frame windows of whole WL virtual clips."""
    from signova import dataset as ds
    from signova.realtime import load_clip_csv
    files = sorted((ROOT / "data" / "virtual").glob("signer*_label*_sample*.csv"))
    files = [files[i] for i in np.random.default_rng(0).choice(len(files), size=n, replace=False)]
    out = []
    for f in files:
        c = load_clip_csv(f)
        out.append(ds.features(*ds.resample_window(c.t, c.q, c.gyro, c.acc, c.t[0], c.t[-1], ds.NUM_FRAMES),
                               n_features))
    return np.stack(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, default=OUT_DIR)
    ap.add_argument("--check", action="store_true", help="compare ONNX Runtime vs PyTorch on real data")
    ap.add_argument("--letters-only", action="store_true", help="skip the (slow) word ensembles")
    args = ap.parse_args(argv)
    torch.set_num_threads(1)

    letters = [(ROOT / "models" / "letters" / f"mlp_{s}.pt", s, f"letters_{s}") for s in LETTER_SETS]
    letters += [(GLOVE_DIR / f"mlp_{s}_ft.pt", s, f"letters_{s}_glove") for s in LETTER_SETS
                if (GLOVE_DIR / f"mlp_{s}_ft.pt").exists()]
    for path, s, name in letters:
        mod, meta = letter_module(path)
        if path.parent == GLOVE_DIR:
            ck = _load(path)
            # the copy mlp_<set>_ft.pt does not say which run it is: record the sessions it learnt from
            meta["glove_sessions"] = [str(x) for x in ck.get("glove_sessions", [])]
        f = meta["input_shape"][1]
        p = export(mod, torch.zeros(4, f), meta, args.out / f"{name}.onnx")
        msg = f"{p.name}: {len(meta['classes'])} classes, {f} features"
        if args.check:
            x = np.concatenate([_real_letter_inputs(s), np.random.default_rng(1).normal(size=(64, f))])
            msg += f", max |ORT - torch| = {max_abs_diff(mod, p, x):.2e}"
        print(msg)

    for d, arch in () if args.letters_only else WORD_MODELS:
        paths = sorted((ROOT / "models" / d / arch).glob("test_signer*.pt"))
        if not paths:
            print(f"skip {d}/{arch}: no checkpoints")
            continue
        mod, meta = word_module(paths)
        t, f = meta["input_shape"][1:]
        p = export(mod, torch.zeros(2, t, f), meta, args.out / f"words_{d}_{arch}.onnx")
        msg = f"{p.name}: {len(paths)} nets, {len(meta['classes'])} classes, ({t}, {f})"
        if args.check:
            msg += f", max |ORT - torch| = {max_abs_diff(mod, p, _real_word_inputs(f)):.2e}"
        print(msg)


if __name__ == "__main__":
    main()
