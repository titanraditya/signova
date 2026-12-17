"""Phase 3: model shapes and a tiny overfit sanity check (signova/model.py)."""

import pytest
import torch

from signova import model as mdl


@pytest.mark.parametrize("arch", ["gru", "cnn"])
@pytest.mark.parametrize("in_dim", [27, 30])
def test_output_shape(arch, in_dim):
    m = mdl.build_model(arch, in_dim, 33).eval()
    with torch.no_grad():
        y = m(torch.randn(4, 64, in_dim))
    assert y.shape == (4, 33) and torch.isfinite(y).all()


def test_unknown_arch():
    with pytest.raises(ValueError):
        mdl.build_model("lstm", 27, 33)


@pytest.mark.parametrize("arch", ["gru", "cnn"])
def test_can_overfit_small_batch(arch):
    torch.manual_seed(0)
    x = torch.randn(16, 64, 27)
    y = torch.arange(16) % 4
    m = mdl.build_model(arch, 27, 4, dropout=0.0)
    opt = torch.optim.AdamW(m.parameters(), lr=3e-3)
    for _ in range(150):
        opt.zero_grad()
        loss = torch.nn.functional.cross_entropy(m(x), y)
        loss.backward()
        opt.step()
    m.eval()
    assert (m(x).argmax(1) == y).float().mean() == 1.0
