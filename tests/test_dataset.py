"""Phase 3: fixed-length resampling, model features, spans and signer split (signova/dataset.py)."""

import numpy as np
import pytest

from signova import dataset as ds
from signova import rotations as rot

FS = 50.0


def _clip(name="signer1_label3_sample1", n=80, w=(0.0, 0.0, 2.0), span=(0.4, 1.2)):
    """Palm spinning about Z at a constant rate, fingers at rest."""
    t = np.arange(n) / FS
    q = np.zeros((n, 6, 4))
    q[:, 0] = rot.quat_from_rotvec(t[:, None] * np.asarray(w))
    q[:, 1:] = rot.IDENTITY
    gyro = np.tile(np.asarray(w, float), (n, 1))
    acc = np.tile([0.5, -1.0, 2.0], (n, 1)) + t[:, None]
    meta = ds.wl.parse_clip_name(name)
    return ds.Clip(name, meta["signer"], meta["label_id"], t, q, gyro, acc, span)


def test_resample_endpoints_and_length():
    c = _clip()
    q, g, a = ds.resample_window(c.t, c.q, c.gyro, c.acc, 0.4, 1.2, 64)
    assert q.shape == (64, 6, 4) and g.shape == (64, 3) and a.shape == (64, 3)
    expect0 = rot.quat_from_rotvec([0, 0, 2.0 * 0.4])
    expect1 = rot.quat_from_rotvec([0, 0, 2.0 * 1.2])
    assert abs(abs(np.dot(q[0, 0], expect0)) - 1) < 1e-9
    assert abs(abs(np.dot(q[-1, 0], expect1)) - 1) < 1e-9


def test_resample_is_slerp_constant_rate():
    """Constant angular rate: resampled frames must be equally spaced in angle (slerp, not nlerp)."""
    c = _clip(w=(0.0, 0.0, 3.0))
    q, g, a = ds.resample_window(c.t, c.q, c.gyro, c.acc, 0.0, c.t[-1], 64)
    ang = np.rad2deg(rot.quat_angle(rot.quat_mul(rot.quat_inv(q[:-1, 0]), q[1:, 0])))
    assert np.allclose(ang, ang[0], atol=1e-6)
    tt = np.linspace(0.0, c.t[-1], 64)
    expect = rot.quat_from_rotvec(np.stack([0 * tt, 0 * tt, 3.0 * tt], 1))
    assert np.allclose(np.abs(np.sum(q[:, 0] * expect, -1)), 1, atol=1e-9)
    assert np.allclose(g, [0, 0, 3.0])
    assert np.allclose(a[:, 0], 0.5 + tt)   # linear channel interpolated linearly


def test_features_layout_and_w_positive():
    c = _clip(w=(0.0, 0.0, 5.0))   # spins past 180°: raw w goes negative
    q, g, a = ds.resample_window(c.t, c.q, c.gyro, c.acc, 0.0, c.t[-1], 64)
    assert np.any(q[:, 0, 0] < 0) or np.any(rot.enforce_continuity(q[:, 0])[:, 0] < 0)
    f27 = ds.features(q, g, a, 27)
    f30 = ds.features(q, g, a, 30)
    assert f27.shape == (64, 27) and f30.shape == (64, 30)
    assert f27.dtype == np.float32
    assert len(ds.feature_names(27)) == 27 and ds.feature_names(30)[-3:] == ["acc_x", "acc_y", "acc_z"]
    quat = f30[:, :24].reshape(64, 6, 4)
    assert np.all(quat[..., 0] >= 0)
    # same rotation as the input (sign only)
    assert np.allclose(np.abs(np.sum(quat * q, -1)), 1, atol=1e-6)
    assert np.allclose(f30[:, 24:27], g) and np.allclose(f30[:, 27:], a)
    with pytest.raises(ValueError):
        ds.features(q, g, a, 28)


def test_idle_spans():
    c = _clip(n=80, span=(0.4, 1.2))            # clip 0..1.58 s
    assert ds.idle_spans(c, min_s=0.2) == [(0.0, 0.4), (1.2, c.t[-1])]
    assert ds.idle_spans(c, min_s=0.39) == [(0.0, 0.4)]
    c2 = _clip(n=80, span=(0.05, 1.5))
    assert ds.idle_spans(c2, min_s=0.2) == []


def test_items_word_and_idle_classes():
    clips = [_clip("signer1_label3_sample1"), _clip("signer2_label31_sample1", span=(0.05, 1.5))]
    items = ds.build_items(clips, idle_min_s=0.2)
    words = [it for it in items if it.cls != ds.IDLE_CLASS]
    idles = [it for it in items if it.cls == ds.IDLE_CLASS]
    assert [(it.clip, it.cls) for it in words] == [(0, 3), (1, 31)]
    assert len(idles) == 2 and all(it.clip == 0 for it in idles)
    assert ds.CLASSES[ds.IDLE_CLASS] == "idle" and len(ds.CLASSES) == 33


def test_signer_split_has_no_leakage():
    clips = [_clip(f"signer{s}_label{lab}_sample{k}") for s in range(5) for lab in range(4) for k in range(10)]
    tr, va, te = ds.split_by_signer(clips, test_signer="signer3", val_frac=0.15, seed=0)
    assert {clips[i].signer for i in te} == {"signer3"}
    assert "signer3" not in {clips[i].signer for i in tr + va}
    assert set(tr).isdisjoint(va) and len(tr) + len(va) + len(te) == len(clips)
    assert 0.1 < len(va) / (len(tr) + len(va)) < 0.2
    # stratified: every (signer, label) group of the training signers keeps training clips
    groups = {(clips[i].signer, clips[i].label) for i in tr}
    assert len(groups) == 4 * 4


def test_sample_window_augmented_shapes():
    c = _clip()
    rng = np.random.default_rng(0)
    for _ in range(5):
        x = ds.sample_window(c, (0.4, 1.2), 30, rng=rng, augment=True, jitter_s=0.1)
        assert x.shape == (64, 30) and np.all(np.isfinite(x))
    x0 = ds.sample_window(c, (0.4, 1.2), 27, rng=None, augment=False)
    q, g, a = ds.resample_window(c.t, c.q, c.gyro, c.acc, 0.4, 1.2, 64)
    assert np.allclose(x0, ds.features(q, g, a, 27))


def test_augment_bank_deterministic_and_dataset_uses_it():
    clips = [_clip("signer1_label3_sample1"), _clip("signer2_label5_sample2")]
    items = ds.build_items(clips)
    b1 = ds.augment_bank(clips, items, n_versions=3, seed=1, workers=1)
    b2 = ds.augment_bank(clips, items, n_versions=3, seed=1, workers=2)
    assert b1.shape == (len(items), 3, 64, 30) and b1.dtype == np.float16
    assert np.array_equal(b1, b2)                      # independent of worker count / order
    assert not np.array_equal(b1[:, 0], b1[:, 1])      # versions differ
    d = ds.WindowDataset(clips, items, 27, augment=True, bank=b1)
    x, y = d[0]
    assert x.shape == (64, 27) and y == items[0].cls
    assert any(np.allclose(x.numpy(), b1[0, v, :, :27].astype(np.float32)) for v in range(3))


def test_combined_classes_keep_wl_indices(tmp_path):
    import pandas as pd
    pd.DataFrame({"clip": ["Halo__001", "Makan__001", "Apa__001"], "word": ["Halo", "Makan", "Apa"],
                  "gloss_wl": [None, "Makan", "Apa"]}).to_csv(tmp_path / "_manifest.csv", index=False)
    cls = ds.combined_classes([tmp_path], exclude_words=("Apa",))
    assert cls[:32] == list(ds.wl.GLOSSES) and cls[-1] == "idle"
    assert cls[32:-1] == ["Halo"]          # shared word maps onto WL, excluded word dropped
    old = list(ds.CLASSES)
    try:
        ds.set_classes(cls)
        assert ds.IDLE_CLASS == 33 and ds.CLASSES[ds.IDLE_CLASS] == "idle"
    finally:
        ds.set_classes(old)
    assert ds.IDLE_CLASS == 32


def test_holdout_and_item_key():
    assert ds.is_holdout("Halo__005") and ds.is_holdout("Halo__050")
    assert not ds.is_holdout("Halo__004") and not ds.is_holdout("signer1_label3_sample5")
    c = _clip()
    c2 = ds.Clip("Selamat Pagi__003", "kata40", 0, c.t, c.q, c.gyro, c.acc, c.sign_span)
    k = ds._item_key(c2, ds.Item(0, 0, (0.4, 1.2)))
    assert k == ds._item_key(c2, ds.Item(0, 0, (0.4, 1.2))) and k[0] == 1000
