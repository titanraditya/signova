"""Offline check of the auto mode (letters + words at once) against the manual modes.

    .venv/bin/python tools/eval_auto.py [--n-words 30 --reps 3 --seed 0] [--grid]

Streams are replayed from virtual-IMU CSVs with glove-like augmentation (no camera):

* words   : WL-BISINDO clips of each signer (word model = the LOSO fold that never saw that signer,
            `models/phase3_combined/cnn27`), 1 s rest between clips. Manual word mode vs auto:
            words correct, false letters.
* letters : CAPSI one-hand letters (C E I J L O R U V Z, whole clip: hand rises, holds, drops), 1 s rest.
            Manual letter mode (two26, left hand absent) vs auto: letters correct, false words.
* spelling: the same letters cut to their hold, joined by 0.3 s transitions without rest (fast spelling),
            words of 3-4 letters with 1 s rest between them.
* mixed   : words and spelled words interleaved (the real use of the auto mode).

Scores = Levenshtein alignment of the output labels with the played labels (correct / substituted /
missed / extra). Report: reports/realtime/auto/report.md (+ results.csv).
"""

from __future__ import annotations

import argparse
import itertools
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from signova import realtime as rt  # noqa: E402

ONE_HAND = list("CEIJLORUVZ")
LETTER_MODEL = ROOT / "models/letters/mlp_two26.pt"
WORD_DIR = ROOT / "models/phase3_combined/cnn27"
OUT = ROOT / "reports/realtime/auto"


def hold_part(c: rt.ClipData, still: float = 1.0) -> rt.ClipData:
    """Cut a letter clip to its hold (0.2 s mean gyro below `still`), dropping the rise / drop."""
    g = np.linalg.norm(c.gyro, axis=1)
    m = np.convolve(g, np.ones(10) / 10, mode="same")
    idx = np.flatnonzero(m < still)
    a, b = (idx[0], idx[-1]) if len(idx) > 10 else (0, len(g) - 1)
    return rt.ClipData(c.t[a:b + 1] - c.t[a], c.q[a:b + 1], c.gyro[a:b + 1], c.acc[a:b + 1], c.label, c.name)


def letter_clips(rng, noise=True) -> dict:
    d = ROOT / "data/virtual_capsi/letters"
    base = {L: rt.load_clip_csv(d / f"{L}_right.csv", L) for L in ONE_HAND}
    return {L: (lambda c=c: rt.augment_clip(c, rng) if noise else c) for L, c in base.items()}


def word_clips(signer: str, n: int, rng) -> list[rt.ClipData]:
    man = pd.read_csv(ROOT / "data/virtual/_manifest.csv")
    man = man[(man.signer == signer) & (man.quality != "bad")]
    pick = man.sample(min(n, len(man)), random_state=int(rng.integers(1 << 31)))
    return [rt.augment_clip(rt.load_clip_csv(ROOT / "data/virtual" / f"{r['clip']}.csv", r["gloss"]), rng)
            for _, r in pick.iterrows()]


def spelled_units(letters: dict, n_words: int, rng) -> list[list[rt.ClipData]]:
    """n_words random 'spelled words' of 3-4 one-hand letters (no letter twice in a row)."""
    units = []
    for _ in range(n_words):
        seq = []
        while len(seq) < rng.integers(3, 5):
            L = str(rng.choice(ONE_HAND))
            if not seq or seq[-1] != L:
                seq.append(L)
        units.append([hold_part(letters[L]()) for L in seq])
    return units


def run(stream, rec) -> list[rt.Event]:
    out = []
    for f in stream:
        if (e := rec.update(f)) is not None:
            out.append(e)
        if isinstance(rec, rt.AutoRecognizer):
            out += rec.drain(f.t)
    fl = rec.flush() if hasattr(rec, "flush") else None
    out += fl if isinstance(fl, list) else ([fl] if fl else [])
    return out


def score(truth_labels, events, kinds_truth) -> dict:
    hyp = [e.label for e in events]
    s = rt.align(list(truth_labels), hyp)
    words_truth = {l for l, k in zip(truth_labels, kinds_truth) if k == "word"}
    return {"n": len(truth_labels), **s,
            "acc": s["correct"] / max(len(truth_labels), 1),
            "extra_letters": sum(e.mode == "letter" for e in events) - sum(k == "letter" for k in kinds_truth),
            "extra_words": sum(e.mode == "word" for e in events) - sum(k == "word" for k in kinds_truth),
            "n_letter_out": sum(e.mode == "letter" for e in events), "n_word_out": sum(e.mode == "word" for e in events),
            "_words": len(words_truth)}


def recognizers(word_paths, auto_kw):
    lm, wm = rt.LetterModel(LETTER_MODEL), rt.WordModel(word_paths)
    return (rt.LetterRecognizer(lm), rt.WordRecognizer(wm),
            rt.AutoRecognizer(rt.LetterRecognizer(lm), rt.WordRecognizer(wm), **auto_kw))


def build_scenarios(args, rng):
    """-> list of (scenario, signer, clips, gaps, kinds)."""
    letters = letter_clips(rng)
    sc = []
    for s in rt_signers():
        W = word_clips(s, args.n_words, rng)
        sc.append(("kata", s, W, [1.0] * len(W), ["word"] * len(W)))
        units = spelled_units(letters, max(4, args.n_words // 4), rng)
        clips, gaps, kinds = [], [], []
        items = [("w", w) for w in W[: args.n_words // 2]] + [("s", u) for u in units]
        for i in rng.permutation(len(items)):
            kind, x = items[i]
            if kind == "w":
                clips.append(x), gaps.append(1.0), kinds.append("word")
            else:
                for j, c in enumerate(x):
                    clips.append(c), gaps.append(1.0 if j == 0 else 0.0), kinds.append("letter")
        sc.append(("campuran", s, clips, gaps, kinds))
    seq = [L for _ in range(args.reps) for L in rng.permutation(ONE_HAND)]
    sc.append(("huruf terpisah", "capsi", [letters[L]() for L in seq], [1.0] * len(seq), ["letter"] * len(seq)))
    units = spelled_units(letters, 4 * args.reps, rng)
    clips = [c for u in units for c in u]
    gaps = [g for u in units for g in [1.0] + [0.0] * (len(u) - 1)]
    sc.append(("mengeja", "capsi", clips, gaps, ["letter"] * len(clips)))
    return sc


def md_table(df: pd.DataFrame) -> str:
    cols = list(df.columns)
    rows = ["| " + " | ".join(map(str, cols)) + " |", "|" + "---|" * len(cols)]
    rows += ["| " + " | ".join(str(v) for v in r) + " |" for r in df.itertuples(index=False)]
    return "\n".join(rows)


def rt_signers():
    return [f"signer{i}" for i in range(5)]


def evaluate(scenarios, auto_kw, manual=True) -> pd.DataFrame:
    rows = []
    for name, signer, clips, gaps, kinds in scenarios:
        fold = signer if signer.startswith("signer") else "signer0"
        L, W, A = recognizers([WORD_DIR / f"test_{fold}.pt"], auto_kw)
        stream, truth = rt.build_replay_stream(clips, transition_s=0.3, rng=np.random.default_rng(1), gaps=gaps)
        labels = [lab for lab, *_ in truth]
        recs = {"otomatis": A}
        if manual:
            if "letter" in kinds:
                recs["manual huruf"] = L
            if "word" in kinds:
                recs["manual kata"] = W
        for rname, rec in recs.items():
            ev = run(stream, rec)
            rows.append({"skenario": name, "peraga": signer, "mode": rname, **score(labels, ev, kinds)})
    return pd.DataFrame(rows)


def summarize(df: pd.DataFrame) -> pd.DataFrame:
    g = df.groupby(["skenario", "mode"], sort=False)[["n", "correct", "sub", "del", "ins", "n_letter_out",
                                                      "n_word_out"]].sum()
    g["benar"] = (g.correct / g.n).round(3)
    return g.reset_index()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--n-words", type=int, default=30, help="word clips per WL signer")
    ap.add_argument("--reps", type=int, default=3)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--grid", action="store_true", help="also try a few arbiter settings (auto only)")
    a = ap.parse_args(argv)
    import torch
    torch.set_num_threads(2)
    rng = np.random.default_rng(a.seed)
    sc = build_scenarios(a, rng)
    OUT.mkdir(parents=True, exist_ok=True)
    df = evaluate(sc, {})
    df.to_csv(OUT / "results.csv", index=False)
    summ = summarize(df)
    print(summ.to_string(index=False))
    lines = ["# Mode otomatis (huruf + kata bersamaan) — evaluasi offline", "",
             "Replay CSV virtual + derau glove. Kata: WL-BISINDO per signer (model fold LOSO yang tidak melihat signer "
             "itu, `phase3_combined/cnn27`). Huruf: CAPSI 10 huruf satu tangan (model `two26`, tangan kiri absen). "
             "Mengeja = bagian tahan saja, transisi 0,3 s tanpa jeda. Campuran = kata dan ejaan berselang-seling.", "",
             "Kolom: n = isyarat diputar; correct/sub/del/ins = benar / tertukar / terlewat / keluaran berlebih; "
             "n_letter_out / n_word_out = jumlah keluaran huruf / kata.", "", md_table(summ)]
    if a.grid:
        grid_rows = []
        for sc_conf, bias, adj in itertools.product((0.75, 0.85, 0.95), (-0.1, 0.0, 0.1), (0.3, 0.5)):
            kw = {"strong_conf": sc_conf, "letter_bias": bias, "adj_s": adj}
            d = summarize(evaluate(sc, kw, manual=False))
            tot = d[["correct", "n", "ins"]].sum()
            grid_rows.append({**kw, "benar": round(tot.correct / tot.n, 3), "ins": int(tot.ins),
                              **{r.skenario: r.benar for r in d.itertuples()}})
            print(grid_rows[-1], flush=True)
        gdf = pd.DataFrame(grid_rows).sort_values(["benar", "ins"], ascending=[False, True])
        gdf.to_csv(OUT / "grid.csv", index=False)
        lines += ["", "## Grid pengaturan wasit (mode otomatis saja)", "", md_table(gdf)]
    (OUT / "report.md").write_text("\n".join(lines) + "\n")
    print(f"-> {OUT / 'report.md'}")


if __name__ == "__main__":
    main()
