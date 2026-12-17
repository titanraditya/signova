"""Plot a virtual IMU clip next to several augmented versions (Phase 2 check).

Panels: palm yaw / pitch / roll, index & middle flexion (deg), gyro x/y/z (rad/s), acc x/y/z (m/s²).
Original = dark line, augmented draws = thin blue lines (same seed -> same plot).

    python tools/visualize_augment.py signer4_label10_sample1 --n 5 --out reports/phase2
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from signova import augment as aug  # noqa: E402
from signova import rotations as rot  # noqa: E402

INK = "#1f1f1f"
AUG = "#3a7bd5"
GRID = "#e6e6e6"


def palm_euler(q):
    """yaw (about up), pitch, roll in degrees, unwrapped for plotting."""
    e = rot.quat_to_rot(rot.quat_normalize(q)).as_euler("ZYX")
    return np.rad2deg(np.unwrap(e, axis=0))


def panels(t, q, g, a):
    e = palm_euler(q[:, 0])
    return [e[:, 0], e[:, 1], e[:, 2], rot.flexion_deg(q[:, 2]), rot.flexion_deg(q[:, 3]),
            g[:, 0], g[:, 1], g[:, 2], a[:, 0], a[:, 1], a[:, 2]]


TITLES = ["palm yaw [°]", "palm pitch [°]", "palm roll [°]", "index flexion [°]",
          "middle flexion [°]", "gyro x [rad/s]", "gyro y [rad/s]", "gyro z [rad/s]",
          "acc x [m/s²]", "acc y [m/s²]", "acc z [m/s²]"]


def plot_clip(stem, virtual_dir: Path, out_dir: Path, n_aug=5, seed=0):
    df = pd.read_csv(virtual_dir / f"{stem}.csv")
    t, q, g, a = aug.clip_arrays(df)
    rng = np.random.default_rng(seed)
    draws = [aug.augment(t, q, g, rng, acc=a) for _ in range(n_aug)]

    fig, axes = plt.subplots(4, 3, figsize=(16, 10), sharex=True)
    axes = axes.T.ravel()  # columns: palm angles + index | middle + gyro | acc
    axes[-1].axis("off")
    for k, (ax, title) in enumerate(zip(axes, TITLES)):
        for j, (ta, qa, ga, aa) in enumerate(draws):
            ax.plot(ta, panels(ta, qa, ga, aa)[k], color=AUG, lw=0.8, alpha=0.55,
                    label="augmented" if j == 0 else None)
        ax.plot(t, panels(t, q, g, a)[k], color=INK, lw=2, label="original")
        ax.set_title(title, fontsize=10, loc="left")
        ax.grid(color=GRID, lw=0.6)
        for s in ("top", "right"):
            ax.spines[s].set_visible(False)
    axes[3].set_xlabel("t [s]")
    axes[7].set_xlabel("t [s]")
    axes[10].set_xlabel("t [s]")
    axes[10].tick_params(labelbottom=True)
    axes[0].legend(frameon=False, fontsize=9, loc="best")
    label = df["label"].iloc[0]
    fig.suptitle(f"{stem} ({label}): original vs {n_aug} augmented draws (seed {seed})", fontsize=12)
    fig.tight_layout()
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{stem}_augment.png"
    fig.savefig(out, dpi=110)
    plt.close(fig)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("clips", nargs="+")
    ap.add_argument("--virtual", type=Path, default=ROOT / "data/virtual")
    ap.add_argument("--out", type=Path, default=ROOT / "reports/phase2")
    ap.add_argument("--n", type=int, default=5)
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args(argv)
    for c in args.clips:
        print(plot_clip(c, args.virtual, args.out, args.n, args.seed))


if __name__ == "__main__":
    main()
