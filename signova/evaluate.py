"""Phase 3 evaluation: per held-out signer accuracy, confusion matrices, report.

    python -m signova.evaluate models/phase3/gru27 models/phase3/gru30 ... --out reports/phase3

Each run directory holds `test_<signer>.pt` checkpoints (one per LOSO fold). For every fold the
held-out signer's clips are evaluated without augmentation: the active span -> word, rest -> idle.
Outputs in --out: `results.json`, `report.md`, `confusion_<run>.png` (summed over folds, row-normalised),
`curves_<run>.png` (validation accuracy per fold).
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import torch

from signova import dataset as ds
from signova import model as mdl


@torch.no_grad()
def predict(model, dataset, device, batch: int = 256) -> np.ndarray:
    """(N, n_classes) softmax probabilities for every item of `dataset`."""
    model.eval()
    out = []
    dl = torch.utils.data.DataLoader(dataset, batch, shuffle=False)
    for x, _ in dl:
        out.append(torch.softmax(model(x.to(device)), -1).cpu().numpy())
    n_cls = len(ds.CLASSES)
    return np.concatenate(out) if out else np.zeros((0, n_cls))


def load_model(path, device="cpu"):
    ck = torch.load(path, map_location="cpu", weights_only=False)
    model = mdl.build_model(ck["arch"], ck["n_features"], len(ck["classes"]), **ck.get("model_kwargs", {}))
    model.load_state_dict(ck["state_dict"])
    return model.to(device).eval(), ck


def metrics(y, prob) -> dict:
    pred = prob.argmax(1)
    words = y != ds.IDLE_CLASS
    yw, pw = y[words], pred[words]
    top5 = np.argsort(-prob[words], axis=1)[:, :5]
    present = np.unique(yw)
    recall = [np.mean(pw[yw == c] == c) for c in present]
    return {
        "n_words": int(words.sum()), "n_idle": int((~words).sum()),
        "word_acc": float(np.mean(pw == yw)) if words.any() else float("nan"),
        "word_top5": float(np.mean(np.any(top5 == yw[:, None], 1))) if words.any() else float("nan"),
        "word_macro_recall": float(np.mean(recall)) if recall else float("nan"),
        "word_as_idle": float(np.mean(pw == ds.IDLE_CLASS)) if words.any() else float("nan"),
        "idle_recall": float(np.mean(pred[~words] == ds.IDLE_CLASS)) if (~words).any() else float("nan"),
        "overall_acc": float(np.mean(pred == y)),
    }


def confusion(y, pred, n=None) -> np.ndarray:
    n = len(ds.CLASSES) if n is None else n
    cm = np.zeros((n, n), int)
    np.add.at(cm, (y, pred), 1)
    return cm


def evaluate_run(run_dir: Path, clips, device) -> dict:
    folds, cm = {}, np.zeros((len(ds.CLASSES),) * 2, int)
    curves = {}
    for path in sorted(run_dir.glob("test_signer*.pt")):
        model, ck = load_model(path, device)
        s = ck["test_signer"]
        idx = [i for i, c in enumerate(clips) if c.signer == s]
        items = ds.build_items(clips, idx, idle=not ck["args"].get("no_idle", False))
        data = ds.WindowDataset(clips, items, ck["n_features"], ck["mean"], ck["std"])
        prob = predict(model, data, device)
        y = data.labels
        folds[s] = metrics(y, prob) | {"best_epoch": ck["best_epoch"], "best_val_acc": ck["best_val_acc"]}
        cm += confusion(y, prob.argmax(1))
        curves[s] = [h["val_acc"] for h in ck["history"]]
    if not folds:
        raise SystemExit(f"no test_signer*.pt checkpoints in {run_dir}")
    holdout = evaluate_holdout(run_dir, ck, device) if ck.get("extra_data") else None
    keys = ["word_acc", "word_top5", "word_macro_recall", "word_as_idle", "idle_recall"]
    mean = {k: float(np.nanmean([f[k] for f in folds.values()])) for k in keys}
    # pooled (every word clip weighted equally)
    n = sum(f["n_words"] for f in folds.values())
    mean["word_acc_pooled"] = float(sum(f["word_acc"] * f["n_words"] for f in folds.values()) / n)
    return {"folds": folds, "mean": mean, "confusion": cm.tolist(), "curves": curves, "holdout": holdout}


def evaluate_holdout(run_dir: Path, ck, device) -> dict:
    """Fixed hold-out clips of the extra datasets (same signer as their training clips, never trained
    on): accuracy of each LOSO fold model and of their ensemble (mean probability), per word."""
    clips = []
    for d in ck["extra_data"]:
        clips += [c for c in ds.load_clips(d, exclude_words=ck["exclude_words"]) if ds.is_holdout(c.name)]
    items = ds.build_items(clips, idle=False)
    probs = []
    for path in sorted(run_dir.glob("test_signer*.pt")):
        model, k = load_model(path, device)
        data = ds.WindowDataset(clips, items, k["n_features"], k["mean"], k["std"])
        probs.append(predict(model, data, device))
    y = np.array([it.cls for it in items])
    ens = np.mean(probs, 0)
    pred = ens.argmax(1)
    shared = np.array([y_ < len(ds.WL_CLASSES) - 1 for y_ in y])
    per_word = {ds.CLASSES[c]: float(np.mean(pred[y == c] == c)) for c in np.unique(y)}
    confused = {ds.CLASSES[c]: ds.CLASSES[int(np.bincount(pred[y == c], minlength=len(ds.CLASSES)).argmax())]
                for c in np.unique(y)}
    return {"n": int(len(y)), "fold_acc": [float(np.mean(p.argmax(1) == y)) for p in probs],
            "ensemble_acc": float(np.mean(pred == y)),
            "ensemble_acc_shared_wl": float(np.mean(pred[shared] == y[shared])) if shared.any() else float("nan"),
            "ensemble_acc_new": float(np.mean(pred[~shared] == y[~shared])) if (~shared).any() else float("nan"),
            "per_word": per_word, "most_predicted": confused}


def plot_confusion(cm, title, path):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    cm = np.asarray(cm, float)
    rows = cm.sum(1, keepdims=True)
    norm = np.divide(cm, rows, out=np.zeros_like(cm), where=rows > 0)
    n = len(cm)
    fig, ax = plt.subplots(figsize=(13 * max(1.0, n / 33), 11.5 * max(1.0, n / 33)))
    im = ax.imshow(norm, cmap="Blues", vmin=0, vmax=1)
    ax.set_xticks(range(n), ds.CLASSES, rotation=90, fontsize=8)
    ax.set_yticks(range(n), [f"{c} ({int(r)})" for c, r in zip(ds.CLASSES, rows[:, 0])], fontsize=8)
    for i in range(n):
        for j in range(n):
            if norm[i, j] >= 0.05:
                ax.text(j, i, f"{norm[i, j] * 100:.0f}", ha="center", va="center", fontsize=6,
                        color="white" if norm[i, j] > 0.5 else "black")
    ax.set_xlabel("prediksi")
    ax.set_ylabel("label sebenarnya (jumlah contoh)")
    ax.set_title(title)
    fig.colorbar(im, ax=ax, fraction=0.035)
    fig.tight_layout()
    fig.savefig(path, dpi=110)
    plt.close(fig)


def plot_curves(curves, title, path):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots(figsize=(7, 4))
    for s, c in curves.items():
        ax.plot(c, label=f"uji {s}")
    ax.set_xlabel("epoch")
    ax.set_ylabel("akurasi validasi")
    ax.set_title(title)
    ax.grid(alpha=0.3)
    ax.legend(fontsize=8)
    fig.tight_layout()
    fig.savefig(path, dpi=110)
    plt.close(fig)


def write_report(results: dict, out: Path, data_note: str):
    lines = ["# Fase 3 — evaluasi leave-one-signer-out (data virtual)", "", data_note, "",
             "Rata-rata per signer yang di-hold-out (akurasi kata = 32 kata; idle dinilai terpisah):", "",
             "| run | akurasi kata | top-5 | macro recall | kata→idle | recall idle | akurasi kata (pooled) |",
             "|---|---|---|---|---|---|---|"]
    for run, r in results.items():
        m = r["mean"]
        lines.append(f"| {run} | {m['word_acc']:.3f} | {m['word_top5']:.3f} | {m['word_macro_recall']:.3f} | "
                     f"{m['word_as_idle']:.3f} | {m['idle_recall']:.3f} | {m['word_acc_pooled']:.3f} |")
    signers = sorted({s for r in results.values() for s in r["folds"]})
    lines += ["", "Akurasi kata per signer uji:", "", "| run | " + " | ".join(signers) + " |",
              "|---|" + "---|" * len(signers)]
    for run, r in results.items():
        cells = [f"{r['folds'][s]['word_acc']:.3f}" if s in r["folds"] else "–" for s in signers]
        lines.append(f"| {run} | " + " | ".join(cells) + " |")
    lines += ["", "Jumlah contoh uji per signer (kata / idle): " + ", ".join(
        f"{s} {f['n_words']}/{f['n_idle']}" for s, f in next(iter(results.values()))["folds"].items()), ""]
    for run, r in results.items():
        h = r.get("holdout")
        if not h:
            continue
        lines += ["", f"**{run}: klip hold-out data tambahan** ({h['n']} klip, peraga sama dengan data latihnya, "
                  "klip tidak pernah dilatih): ensemble 5 model LOSO "
                  f"{h['ensemble_acc']:.3f} (kata bersama WL {h['ensemble_acc_shared_wl']:.3f}, kata baru "
                  f"{h['ensemble_acc_new']:.3f}); per model " + ", ".join(f"{x:.3f}" for x in h["fold_acc"]), "",
                  "| kata | akurasi | paling sering diprediksi |", "|---|---|---|"]
        lines += [f"| {w} | {acc:.2f} | {h['most_predicted'][w]} |" for w, acc in sorted(h["per_word"].items(),
                                                                                       key=lambda kv: kv[1])]
    lines.append("")
    for run in results:
        lines.append(f"- `confusion_{run}.png`, `curves_{run}.png`")
    (out / "report.md").write_text("\n".join(lines) + "\n")


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("runs", nargs="+", help="run directories with test_<signer>.pt checkpoints")
    p.add_argument("--data", default="data/virtual")
    p.add_argument("--out", default="reports/phase3")
    p.add_argument("--device", default="cuda" if torch.cuda.is_available() else "cpu")
    a = p.parse_args(argv)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    clips = ds.load_clips(a.data)   # WL labels keep their index in every class list
    results = {}
    for run in a.runs:
        run = Path(run)
        first = next(iter(sorted(run.glob("test_signer*.pt"))), None)
        if first is not None:
            ds.set_classes(torch.load(first, map_location="cpu", weights_only=False)["classes"])
        r = evaluate_run(run, clips, a.device)
        results[run.name] = r
        m = r["mean"]
        print(f"{run.name}: word acc {m['word_acc']:.3f} (top5 {m['word_top5']:.3f}), idle recall "
              f"{m['idle_recall']:.3f}  per signer: " +
              ", ".join(f"{s} {f['word_acc']:.3f}" for s, f in r["folds"].items()))
        if r["holdout"]:
            h = r["holdout"]
            print(f"  hold-out extra ({h['n']} clips): ensemble {h['ensemble_acc']:.3f} (WL-shared "
                  f"{h['ensemble_acc_shared_wl']:.3f}, new {h['ensemble_acc_new']:.3f}), folds "
                  + ", ".join(f"{x:.3f}" for x in h["fold_acc"]))
        plot_confusion(r["confusion"], f"{run.name} — LOSO, semua fold dijumlah (baris dinormalisasi, %)",
                       out / f"confusion_{run.name}.png")
        plot_curves(r["curves"], f"{run.name} — akurasi validasi per fold", out / f"curves_{run.name}.png")
    (out / "results.json").write_text(json.dumps(results, indent=1))
    note = (f"Data: `{a.data}`, {len(clips)} klip (quality ok+warn), jendela {ds.NUM_FRAMES} frame. "
            "Validasi (early stopping) = 15% klip signer latih; signer uji tidak pernah dilihat saat latih.")
    write_report(results, out, note)
    print(f"report -> {out / 'report.md'}")


if __name__ == "__main__":
    main()
