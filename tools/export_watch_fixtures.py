"""Parity fixtures for the app's watch code (app/lib/watch/): synthetic watch sessions -> Python reference.

A synthetic hand (flat pose, finger bends while the palm is level, a roll to thumb-side-up, a recalibration)
is turned into FramePkt bytes exactly as the firmware would send them: absolute quaternions with an arbitrary
heading per sensor, a slow heading drift on one finger, an invalid sensor for a while, a few lost frames.
The bytes are decoded with `signova.watch` and run through `realtime.GloveStream` (the chain the app ports);
the app test decodes the same bytes and must produce the same frames.

    python tools/export_watch_fixtures.py      ->  app/test/fixtures/watch/stream_{right,left,tilted}.json

Since 2026-12-17 GloveStream refuses a tilted / moving calibration (watch.CAL_LIMITS) and retries: the recalibration
of the right/left sessions falls on the start of a finger bend (refused, retried), and the "tilted" session starts
with the palm tilted 30 deg (refused until it lies flat). Per frame the reference also has the number of refused
calibrations and the quality of the last calibration window.

Synthetic data only (no dataset), so the fixtures can be committed.
"""

from __future__ import annotations

import json
import struct
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from signova import realtime as rt  # noqa: E402
from signova import rotations as rot  # noqa: E402
from signova import watch as W  # noqa: E402

OUT = ROOT / "app/test/fixtures/watch"
_PKT = struct.Struct("<BBHI24h3h3hBB")


def _rz(deg: float) -> np.ndarray:
    return rot.quat_from_rotvec(np.array([0.0, 0.0, np.deg2rad(deg)]))


def _ry(deg: float) -> np.ndarray:
    return rot.quat_from_rotvec(np.array([0.0, np.deg2rad(deg), 0.0]))


def synthetic_session(seed: int, n: int = 1000, tilt_until: float = 0.0, shift: float = 0.0):
    """(list of FramePkt bytes, frame index at which a recalibration is requested). `tilt_until`: the palm is
    tilted 30 deg about its x axis (otherwise flat) until this time, s; `shift` delays the motion schedule (s)."""
    rng = np.random.default_rng(seed)
    yaw_off = [_rz(a) for a in rng.uniform(-180, 180, 6)]                   # each fusion's own heading
    mount = [rot.quat_from_rotvec(rng.normal(0, np.deg2rad(4), 3)) for _ in range(6)]
    pkts, prev_palm = [], None
    seq = 100
    for k in range(n):
        t_real = k * rt.DT
        t = max(0.0, t_real - shift)
        # palm: flat 0-4 s, level with slow heading turn 4-10 s, roll to thumb side up 10-14 s, back 14-16 s
        if t_real < tilt_until:
            palm = rot.quat_mul(rot.quat_from_rotvec(np.array([np.deg2rad(30), 0, 0])),
                                rot.quat_from_rotvec(rng.normal(0, np.deg2rad(0.1), 3)))
        elif t < 4:
            palm = rot.quat_from_rotvec(rng.normal(0, np.deg2rad(0.1), 3))
        elif t < 10:
            palm = _rz(25 * np.sin(0.6 * (t - 4)))
        elif t < 14:
            palm = rot.quat_mul(_rz(10), rot.quat_from_rotvec(np.array([np.deg2rad(75) * min(1, (t - 10) / 2), 0, 0])))
        elif t < 16:
            palm = rot.quat_mul(_rz(10), rot.quat_from_rotvec(np.array([np.deg2rad(75) * (16 - t) / 2, 0, 0])))
        else:
            palm = _rz(10 + 5 * np.sin(t))
        bends = [0.0] * 5
        if 4 <= t < 10 or t >= 18:
            bends = [35 * (1 - np.cos(1.3 * t + i)) for i in range(5)]
        true = [palm] + [rot.quat_mul(palm, _ry(b)) for b in bends]
        q = []
        for i in range(6):
            off = yaw_off[i] if i != 3 else rot.quat_mul(_rz(0.8 * t), yaw_off[i])   # middle finger drifts 0.8 deg/s
            q.append(rot.quat_normalize(rot.quat_mul(off, rot.quat_mul(true[i], mount[i]))))
        q = np.array(q)
        if prev_palm is None:
            gyro = np.zeros(3)
        else:
            gyro = rot.quat_to_rotvec(rot.quat_mul(rot.quat_conj(prev_palm), q[0])) / rt.DT
        prev_palm = q[0]
        R = rot.quat_to_matrix(q[0])
        acc = R.T @ np.array([0, 0, W.GRAVITY]) + rng.normal(0, 0.05, 3)
        ok = 0x3F
        if 300 <= k < 312:                       # index finger sensor drops out
            ok &= ~(1 << 2)
            q[2] = 0
        flags = W.FF_GYRO_BIAS_OK
        if k in (450, 451, 452):                 # lost over the air
            seq += 1
            continue
        vals = [W.PKT_FRAME, flags, seq & 0xFFFF, (1_000_000 + 20_000 * k) & 0xFFFFFFFF]
        vals += [int(np.clip(round(v * W.QUAT_UNITS), -32768, 32767)) for v in q.reshape(-1)]
        vals += [int(np.clip(round(v * W.GYRO_UNITS), -32768, 32767)) for v in gyro]
        vals += [int(np.clip(round(v * W.ACC_UNITS), -32768, 32767)) for v in acc]
        vals += [ok, 0]
        pkts.append(_PKT.pack(*vals))
        seq += 1
    return pkts, (16.0 + shift) / rt.DT


def reference(side: str, pkts: list[bytes], recal_at: int) -> list[dict]:
    st = rt.GloveStream(side, mirror=side == "L")
    out = []
    for k, b in enumerate(pkts):
        if k == recal_at:
            st.recalibrate(1.0)
        f = st.push(W.decode_frame(b))
        flex = st.flexion()
        out.append({
            "q": None if f is None else [float(v) for v in np.asarray(f.q).reshape(-1)],
            "gyro": None if f is None else [float(v) for v in f.gyro],
            "acc": None if f is None else [float(v) for v in f.acc],
            "t": None if f is None else float(f.t),
            "ver": st.cal_version,
            "rej": st.mon.cal_rejected,
            "qual": None if st.mon.cal_quality is None else
            [float(st.mon.cal_quality[k]) for k in ("tilt_deg", "gyro_max", "finger_motion_deg")],
            "flex": None if flex is None else [None if v != v else float(v) for v in flex.values()],
        })
    return out


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for side, name, seed, tilt in (("R", "right", 1, 0.0), ("L", "left", 2, 0.0), ("R", "tilted", 3, 3.5)):
        pkts, recal = synthetic_session(seed, tilt_until=tilt, shift=4.0 if tilt else 0.0)
        recal_at = int(recal) - 3   # three frames were lost before t = 16 s
        ref = reference(side, pkts, recal_at)
        path = OUT / f"stream_{name}.json"
        path.write_text(json.dumps({"side": side, "recal_at": recal_at, "frames": [b.hex() for b in pkts],
                                    "out": ref}))
        n_out = sum(r["q"] is not None for r in ref)
        print(f"{path.relative_to(ROOT)}: {len(pkts)} frames, {n_out} emitted, cal_version {ref[-1]['ver']}, "
              f"refused {ref[-1]['rej']}, first frame out {next(k for k, r in enumerate(ref) if r['q'] is not None)}")


if __name__ == "__main__":
    main()
