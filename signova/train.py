"""Phase 3 training: pretrain on virtual IMU (finetune on glove data comes in Phase 5).

    python -m signova.train --mode pretrain --arch gru --features 27 --test-signer signer3
    python -m signova.train --mode pretrain --arch gru --features 30 --loso      # 5 folds
    python -m signova.train --mode pretrain --arch gru --features 27 --test-signer none   # all signers

    # + "BISINDO 40 Kata" (WL glosses + its new words; its variant words excluded, every 5th clip held out)
    python -m signova.train --arch cnn --features 27 --loso --extra-data data/virtual_40kata

Checkpoints: models/phase3/<arch><F>/test_<signer>.pt (weights + config + normalisation + history);
with --extra-data the default output is models/phase3_combined. LOSO folds run over the WL signers only:
extra (single-signer) datasets always stay in training, minus their fixed hold-out clips.
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import numpy as np
import torch
from torch import nn

from signova import dataset as ds
from signova import model as mdl
from signova.evaluate import predict


def parse_args(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--mode", choices=["pretrain", "finetune"], default="pretrain")
    p.add_argument("--arch", choices=sorted(mdl.ARCHS), default="gru")
    p.add_argument("--features", type=int, choices=ds.FEATURE_SETS, default=27)
    g = p.add_mutually_exclusive_group()
    g.add_argument("--test-signer", default="signer3", help="held-out signer, or 'none' to train on all")
    g.add_argument("--loso", action="store_true", help="leave-one-signer-out: one run per signer")
    p.add_argument("--data", default="data/virtual")
    p.add_argument("--extra-data", nargs="*", default=[], help=f"extra virtual datasets, e.g. {ds.KATA40_DIR}")
    p.add_argument("--exclude-words", nargs="*", default=list(ds.KATA40_EXCLUDE),
                   help="words of the extra datasets left out (sign form differs from WL)")
    p.add_argument("--out", default=None, help="default models/phase3 (models/phase3_combined with --extra-data)")
    p.add_argument("--epochs", type=int, default=200)
    p.add_argument("--patience", type=int, default=30)
    p.add_argument("--batch", type=int, default=64)
    p.add_argument("--lr", type=float, default=1e-3)
    p.add_argument("--weight-decay", type=float, default=1e-2)
    p.add_argument("--label-smoothing", type=float, default=0.05)
    p.add_argument("--val-frac", type=float, default=0.15)
    p.add_argument("--idle-weight", type=float, default=3.0)
    p.add_argument("--no-augment", action="store_true")
    p.add_argument("--no-idle", action="store_true", help="words only (no idle class examples)")
    p.add_argument("--aug-versions", type=int, default=32, help="augmented versions per item in the bank")
    p.add_argument("--bank-workers", type=int, default=2, help="processes that build the bank (once)")
    p.add_argument("--live-augment", action="store_true",
                   help="augment on the fly instead of the bank (CPU heavy, use --workers)")
    p.add_argument("--workers", type=int, default=0, help="DataLoader workers (only useful with --live-augment)")
    p.add_argument("--threads", type=int, default=2, help="torch CPU threads of the main process")
    p.add_argument("--seed", type=int, default=0)
    p.add_argument("--device", default="cuda" if torch.cuda.is_available() else "cpu")
    return p.parse_args(argv)


def _worker_init(_):
    # augmentation is single-threaded numpy/scipy; extra BLAS/OpenMP threads only oversubscribe the CPU
    torch.set_num_threads(1)


def get_bank(args, clips):
    """(all items, bank rows aligned with them) or (items, None) without the bank."""
    items = ds.build_items(clips, idle=not args.no_idle)
    if args.no_augment or args.live_augment:
        return items, None
    tag = ("noidle" if args.no_idle else "idle") + ("_x" + "_".join(Path(d).name for d in args.extra_data)
                                                     if args.extra_data else "")
    cache = Path(args.data).parent / "cache" / f"phase3_augbank_{tag}_n{len(items)}_v{args.aug_versions}_s{args.seed}.npy"
    t0 = time.time()
    bank = ds.augment_bank(clips, items, args.aug_versions, args.seed, args.bank_workers, cache=cache)
    print(f"augmentation bank {bank.shape} ({cache.name}, {time.time() - t0:.0f}s)")
    return items, bank


def run_one(args, clips, test_signer: str | None, all_items=None, bank=None) -> dict:
    torch.manual_seed(args.seed)
    np.random.seed(args.seed)
    F = args.features
    if test_signer is None:
        tr_c, va_c, te_c = ds.split_by_signer(clips, "__none__", args.val_frac, args.seed)
    else:
        tr_c, va_c, te_c = ds.split_by_signer(clips, test_signer, args.val_frac, args.seed)
    idle = not args.no_idle
    tr_items = ds.build_items(clips, tr_c, idle=idle)
    va_items = ds.build_items(clips, va_c, idle=idle)
    mean, std = ds.norm_stats(clips, tr_items, F)

    tr_bank = None
    if bank is not None:
        row = {it: r for r, it in enumerate(all_items)}
        tr_bank = np.asarray(bank[np.array([row[it] for it in tr_items])])
    train_ds = ds.WindowDataset(clips, tr_items, F, mean, std, augment=not args.no_augment, bank=tr_bank)
    val_ds = ds.WindowDataset(clips, va_items, F, mean, std)
    gen = torch.Generator().manual_seed(args.seed)
    sampler = ds.balanced_sampler(train_ds.labels, args.idle_weight, generator=gen)
    train_dl = torch.utils.data.DataLoader(train_ds, args.batch, sampler=sampler, num_workers=args.workers,
                                           persistent_workers=args.workers > 0, drop_last=True,
                                           worker_init_fn=_worker_init)

    model = mdl.build_model(args.arch, F, len(ds.CLASSES)).to(args.device)
    opt = torch.optim.AdamW(model.parameters(), lr=args.lr, weight_decay=args.weight_decay)
    sched = torch.optim.lr_scheduler.ReduceLROnPlateau(opt, mode="max", factor=0.5, patience=10)
    loss_fn = nn.CrossEntropyLoss(label_smoothing=args.label_smoothing)

    name = test_signer or "none"
    print(f"[{args.arch}{F} test={name}] train clips {len(tr_c)} ({len(tr_items)} items), "
          f"val {len(va_c)} ({len(va_items)}), test {len(te_c)}; params {mdl.n_params(model):,}")
    best = {"acc": -1.0, "loss": np.inf, "epoch": -1, "state": None}
    history = []
    t_start = time.time()
    for epoch in range(args.epochs):
        model.train()
        tot, n = 0.0, 0
        for x, y in train_dl:
            x, y = x.to(args.device), y.to(args.device)
            opt.zero_grad()
            loss = loss_fn(model(x), y)
            loss.backward()
            nn.utils.clip_grad_norm_(model.parameters(), 5.0)
            opt.step()
            tot += loss.item() * len(y)
            n += len(y)
        prob = predict(model, val_ds, args.device)
        yv = val_ds.labels
        v_loss = float(-np.mean(np.log(prob[np.arange(len(yv)), yv] + 1e-9)))
        v_acc = float(np.mean(prob.argmax(1) == yv))
        sched.step(v_acc)
        history.append({"epoch": epoch, "train_loss": tot / n, "val_loss": v_loss, "val_acc": v_acc,
                        "lr": opt.param_groups[0]["lr"]})
        if v_acc > best["acc"] or (v_acc == best["acc"] and v_loss < best["loss"]):
            best = {"acc": v_acc, "loss": v_loss, "epoch": epoch,
                    "state": {k: v.detach().cpu().clone() for k, v in model.state_dict().items()}}
        if epoch % 10 == 0 or epoch == args.epochs - 1:
            print(f"  ep {epoch:3d} train {tot / n:.3f}  val loss {v_loss:.3f} acc {v_acc:.3f}  "
                  f"(best {best['acc']:.3f} @ {best['epoch']})  {time.time() - t_start:.0f}s")
        if epoch - best["epoch"] >= args.patience:
            print(f"  early stop at epoch {epoch}")
            break

    ckpt = {
        "arch": args.arch, "model_kwargs": {}, "n_features": F, "feature_names": ds.feature_names(F),
        "classes": ds.CLASSES, "num_frames": ds.NUM_FRAMES, "mean": mean, "std": std,
        "state_dict": best["state"], "test_signer": test_signer,
        "train_signers": sorted({clips[i].signer for i in tr_c}),
        "best_epoch": best["epoch"], "best_val_acc": best["acc"], "history": history,
        "args": vars(args), "mode": args.mode, "data": args.data,
        "extra_data": list(args.extra_data), "exclude_words": list(args.exclude_words),
    }
    out = Path(args.out) / f"{args.arch}{F}" / f"test_{name}.pt"
    out.parent.mkdir(parents=True, exist_ok=True)
    torch.save(ckpt, out)
    print(f"  saved {out} (best val acc {best['acc']:.3f} @ epoch {best['epoch']}, {time.time() - t_start:.0f}s)")

    if te_c:
        model.load_state_dict(best["state"])
        te_items = ds.build_items(clips, te_c, idle=idle)
        test_ds = ds.WindowDataset(clips, te_items, F, mean, std)
        prob = predict(model, test_ds, args.device)
        yt = test_ds.labels
        words = yt != ds.IDLE_CLASS
        print(f"  TEST {name}: word acc {np.mean(prob.argmax(1)[words] == yt[words]):.3f}, "
              f"idle acc {np.mean(prob.argmax(1)[~words] == ds.IDLE_CLASS) if (~words).any() else float('nan'):.3f}")
    return ckpt


def load_training_clips(args):
    """WL clips (+ extra datasets without their hold-out clips); switches ds.CLASSES when extras are used."""
    if args.extra_data:
        ds.set_classes(ds.combined_classes(args.extra_data, args.exclude_words))
    clips = ds.load_clips(args.data)
    for d in args.extra_data:
        extra = ds.load_clips(d, exclude_words=args.exclude_words)
        clips += [c for c in extra if not ds.is_holdout(c.name)]
    print(f"{len(clips)} clips, {len(ds.CLASSES)} classes")
    return clips


def main(argv=None):
    args = parse_args(argv)
    torch.set_num_threads(args.threads)
    if args.mode == "finetune":
        raise SystemExit("--mode finetune is Phase 5 (needs glove recordings in data/glove)")
    if args.out is None:
        args.out = "models/phase3_combined" if args.extra_data else "models/phase3"
    clips = load_training_clips(args)
    signers = sorted({c.signer for c in clips if c.signer in ds.SIGNERS})
    if args.loso:
        tests = signers
    elif args.test_signer.lower() == "none":
        tests = [None]
    else:
        if args.test_signer not in {c.signer for c in clips}:
            raise SystemExit(f"unknown signer {args.test_signer!r}; have {signers}")
        tests = [args.test_signer]
    all_items, bank = get_bank(args, clips)
    summary = {}
    for s in tests:
        ck = run_one(args, clips, s, all_items, bank)
        summary[s or "none"] = {"best_epoch": ck["best_epoch"], "best_val_acc": ck["best_val_acc"]}
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()
