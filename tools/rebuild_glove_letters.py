"""Rebuild glove letter clips from the raw recordings with the current watch pipeline (2026-12-17).

The recorder keeps every watch frame (`data/glove/raw/<session>.csv`, left watch `<session>_L.csv`, unmirrored)
and the trial log (`<session>.json`: each clip with its end time in right-stream time). This replays the raw
frames through `realtime.GloveStream` as it is now (sliding-window calibration, hinge drift tracker) and cuts
the clips at the logged times -> `<out>/letters/` + `_manifest.csv` (same layout as `data/glove`, which is not
touched).

Left / right stream times start at each watch's own first frame; their offset is found per session by matching
the left palm's gravity direction (body frame, unaffected by calibration and drift tracking) with the `left_*`
columns of the original clips.

    .venv/bin/python tools/rebuild_glove_letters.py --session p01_20261217_064624 ... [--out data/glove_hinge]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from signova import glove_data as gd  # noqa: E402
from signova import realtime as rt  # noqa: E402
from signova import watch as W  # noqa: E402

LEFT_FRESH_S = 0.25          # realtime.GloveSource.LEFT_STALE_S: left pose older than this is not attached


def raw_frames(path: Path):
    d = pd.read_csv(path).to_numpy()
    out = []
    for r in d:
        q = r[2:26].reshape(6, 4)
        ok = sum(1 << i for i in range(6) if np.abs(q[i]).sum() > 0.5)
        out.append(W.Frame(seq=int(r[1]), t_us=0, flags=W.FF_GYRO_BIAS_OK, q=q, gyro=r[26:29], acc=r[29:32],
                           ok_mask=ok))
    return out


def replay(frames, side: str, recal_at=()):
    """GloveStream output: (times, list of rt.Frame or None) for every raw frame; recalibrations at `recal_at`."""
    st = rt.GloveStream(side, mirror=side == "L")
    recal = sorted(recal_at)
    ts, outs, partial, lost = [], [], [], []
    for wf in frames:
        if recal and st.t is not None and st.t >= recal[0]:
            st.recalibrate(0.0)
            recal.pop(0)
        lost0 = st.seq.lost
        f = st.push(wf)
        ts.append(st.t)
        outs.append(f)
        partial.append(wf.ok_mask & 0x3F != 0x3F)
        lost.append(st.seq.lost - lost0)
    return np.array(ts), outs, np.array(partial), np.array(lost), st


def up_body(q: np.ndarray) -> np.ndarray:
    """World up in the body frame for (..., 4) quaternions."""
    w, x, y, z = q[..., 0], q[..., 1], q[..., 2], q[..., 3]
    return np.stack([2 * (x * z - w * y), 2 * (w * x + y * z), w * w - x * x - y * y + z * z], -1)


def left_offset(session: str, left_frames, clip_rows, src: Path) -> tuple[float, float]:
    """Offset (left stream time - right stream time) and the mean match error (deg), from the left palm up-vector."""
    t_left = np.array([0.0] + [0.0] * (len(left_frames) - 1))
    sq = W.SeqTracker()
    t = None
    for i, wf in enumerate(left_frames):
        lost = sq.update(wf.seq)
        t = 0.0 if t is None else t + rt.DT * (1 + lost)
        t_left[i] = t
    up_raw = up_body(np.stack([W.mirror_frame(wf).q[0] for wf in left_frames]))
    ref_t, ref_up = [], []
    for e in clip_rows:
        p = src / "letters" / f"{e['clip']}.csv"
        if not p.exists():
            continue
        d = pd.read_csv(p)
        if "left_palm_w" not in d or not np.isfinite(d["left_palm_w"]).any():
            continue
        q = d[["left_palm_w", "left_palm_x", "left_palm_y", "left_palm_z"]].to_numpy()
        ok = np.isfinite(q[:, 0])
        t0 = e["t"] - e["duration_s"]
        ref_t.append(t0 + d["t"].to_numpy()[ok])
        ref_up.append(up_body(q[ok]))
        if len(ref_t) >= 12:
            break
    if not ref_t:
        return 0.0, float("nan")
    ref_t, ref_up = np.concatenate(ref_t), np.concatenate(ref_up)

    def err(off):
        idx = np.clip(np.searchsorted(t_left, ref_t + off), 0, len(t_left) - 1)
        good = np.abs(t_left[idx] - (ref_t + off)) < 0.03
        if good.mean() < 0.5:
            return 180.0
        c = np.clip(np.einsum("ij,ij->i", up_raw[idx[good]], ref_up[good]), -1, 1)
        return float(np.degrees(np.arccos(c)).mean())

    coarse = np.arange(-60.0, 60.0, 0.1)
    e = [err(o) for o in coarse]
    best = coarse[int(np.argmin(e))]
    fine = np.arange(best - 0.2, best + 0.2, rt.DT)
    e2 = [err(o) for o in fine]
    return float(fine[int(np.argmin(e2))]), float(min(e2))


def rebuild(session: str, src: Path, out: Path) -> list[dict]:
    raw = src / "raw"
    meta = json.loads((raw / f"{session}.json").read_text())
    log = meta["log"]
    clips = [e for e in log if e.get("event") == "clip"]
    undone = {e["clip"] for e in log if e.get("event") == "undo"}
    clips = [e for e in clips if e["clip"] not in undone]
    cals = [e["t"] for e in log if e.get("event") == "calibration"]
    recal = [t - 1.6 for t in cals[1:]]                 # user-requested recalibrations (the first one is automatic)
    right = raw_frames(raw / f"{session}.csv")
    tr, fr, part_r, lost_r, st_r = replay(right, "R", recal)
    left_path = raw / f"{session}_L.csv"
    left = None
    if left_path.exists() and left_path.stat().st_size > 1000:
        lf = raw_frames(left_path)
        off, merr = left_offset(session, lf, clips, src)
        tl, fl, *_ = replay(lf, "L", [t + off for t in recal])
        left = (tl - off, fl)
        print(f"  kiri: selisih waktu {off:+.2f} s, cocok rata-rata {merr:.1f} deg")
    rows = []
    for e in clips:
        t1 = e["t"]
        t0 = t1 - e["duration_s"]
        sel = np.where((tr >= t0 - 1e-6) & (tr <= t1 + 1e-6))[0]
        frames = []
        for i in sel:
            f = fr[i]
            if f is None:
                continue
            f = rt.Frame(t=f.t - t0, q=f.q, gyro=f.gyro, acc=f.acc, present=f.present)
            if left is not None:
                tl, fl = left
                j = int(np.searchsorted(tl, tr[i], side="right")) - 1
                while j >= 0 and fl[j] is None and tr[i] - tl[j] < LEFT_FRESH_S:
                    j -= 1
                if j >= 0 and fl[j] is not None and 0 <= tr[i] - tl[j] < LEFT_FRESH_S:
                    f.q_left = fl[j].q
            frames.append(f)
        if len(frames) < 10:
            print(f"  {e['clip']}: tanpa kalibrasi / terlalu pendek, dilewati")
            continue
        idx = int(e["clip"].rsplit("_", 1)[1])
        row = gd.save_letter_clip(frames, e["letter"], e["signer"], session, idx, root=out,
                                  n_lost=int(lost_r[sel].sum()), n_partial=int(part_r[sel].sum()),
                                  left_rest=e.get("left_rest", "") or "")
        rows.append(row)
    first = next((tr[i] for i, f in enumerate(fr) if f is not None), None)
    print(f"  kanan: kalibrasi pertama siap {first:.1f} s; {len(rows)} klip "
          f"(ok {sum(r['quality'] == 'ok' for r in rows)}; dulu ok {sum(e['quality'] == 'ok' for e in clips)})")
    return rows


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--session", action="append", required=True)
    ap.add_argument("--src", type=Path, default=gd.GLOVE_DIR)
    ap.add_argument("--out", type=Path, default=ROOT / "data/glove_hinge")
    args = ap.parse_args()
    if args.out.resolve() == args.src.resolve():
        raise SystemExit("--out tidak boleh sama dengan --src (data asli tidak ditimpa)")
    man = args.out / "letters" / "_manifest.csv"
    if man.exists():
        old = pd.read_csv(man)
        if old.session.isin(args.session).any():
            raise SystemExit(f"{man} sudah berisi sesi ini; hapus folder {args.out} dulu bila ingin membangun ulang")
    for s in args.session:
        print(s)
        rebuild(s, args.src, args.out)


if __name__ == "__main__":
    main()
