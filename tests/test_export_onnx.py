"""ONNX export: exported graphs give the same probabilities as the models realtime.py runs."""

from pathlib import Path

import numpy as np
import pytest

pytest.importorskip("onnxruntime")
pytest.importorskip("onnxscript")
import onnxruntime as ort  # noqa: E402
import torch  # noqa: E402

from signova import dataset as ds  # noqa: E402
from signova import export_onnx as ex  # noqa: E402
from signova import letters as lt  # noqa: E402
from signova import rotations as rot  # noqa: E402
from signova.realtime import LetterModel, WordModel  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
LETTER_PT = ROOT / "models/letters/mlp_two26.pt"
WORD_PTS = sorted((ROOT / "models/phase3_combined/cnn27").glob("test_signer*.pt"))


def _rand_quats(rng, shape):
    return rot.quat_normalize(rng.normal(size=shape + (4,)))


def _run(path, x):
    s = ort.InferenceSession(str(path), providers=["CPUExecutionProvider"])
    return s.run(None, {s.get_inputs()[0].name: x.astype(np.float32)})[0]


@pytest.mark.skipif(not LETTER_PT.exists(), reason="letter model not trained")
def test_letter_onnx_matches_realtime(tmp_path):
    rng = np.random.default_rng(0)
    q = _rand_quats(rng, (40, 12))
    q[:10, 6:] = 0.0                                  # some samples without a left hand
    mod, meta = ex.letter_module(LETTER_PT)
    p = ex.export(mod, torch.zeros(4, 47), meta, tmp_path / "l.onnx")
    ref = LetterModel(LETTER_PT)(q)
    got = _run(p, lt.features(q))
    np.testing.assert_allclose(got, ref, atol=1e-5)
    np.testing.assert_allclose(_run(p, lt.features(q[:1])), ref[:1], atol=1e-5)   # batch of 1
    assert meta["classes"] == LetterModel(LETTER_PT).classes


@pytest.mark.skipif(len(WORD_PTS) == 0, reason="word models not trained")
def test_word_onnx_matches_realtime(tmp_path):
    rng = np.random.default_rng(1)
    B, T = 3, ds.NUM_FRAMES
    q = _rand_quats(rng, (B, T, 6))
    g = rng.normal(size=(B, T, 3))
    a = rng.normal(size=(B, T, 3))
    mod, meta = ex.word_module(WORD_PTS)
    p = ex.export(mod, torch.zeros(2, T, 27), meta, tmp_path / "w.onnx")
    ref = WordModel(WORD_PTS)(q, g, a)
    x = np.stack([ds.features(q[i], g[i], a[i], 27) for i in range(B)])
    np.testing.assert_allclose(_run(p, x), ref, atol=1e-5)
    np.testing.assert_allclose(_run(p, x[:1]), ref[:1], atol=1e-5)
    assert np.allclose(_run(p, x).sum(1), 1.0, atol=1e-5)
