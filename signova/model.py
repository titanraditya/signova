"""Phase 3 classifiers over (B, T, F) IMU windows: GRU (main) and 1D-CNN (alternative)."""

from __future__ import annotations

import torch
from torch import nn


class GRUClassifier(nn.Module):
    """GRU (2 layers, hidden 128) -> mean + max pooling over time -> linear."""

    def __init__(self, in_dim: int, n_classes: int, hidden: int = 128, layers: int = 2,
                 bidirectional: bool = True, dropout: float = 0.3):
        super().__init__()
        self.inp = nn.Sequential(nn.Linear(in_dim, hidden), nn.LayerNorm(hidden), nn.GELU())
        self.gru = nn.GRU(hidden, hidden, num_layers=layers, batch_first=True,
                          bidirectional=bidirectional, dropout=dropout if layers > 1 else 0.0)
        d = hidden * (2 if bidirectional else 1)
        self.head = nn.Sequential(nn.Dropout(dropout), nn.Linear(2 * d, n_classes))

    def forward(self, x):
        h, _ = self.gru(self.inp(x))
        return self.head(torch.cat([h.mean(1), h.amax(1)], dim=-1))


class CNNClassifier(nn.Module):
    """Stack of Conv1d-BN-GELU blocks (kernel 5, stride-2 downsampling) -> global avg + max pool -> linear."""

    def __init__(self, in_dim: int, n_classes: int, channels=(64, 128, 128, 128), kernel: int = 5,
                 dropout: float = 0.3):
        super().__init__()
        blocks, c_in = [], in_dim
        for k, c in enumerate(channels):
            blocks += [nn.Conv1d(c_in, c, kernel, stride=1 if k == 0 else 2, padding=kernel // 2),
                       nn.BatchNorm1d(c), nn.GELU(), nn.Dropout(dropout * 0.5)]
            c_in = c
        self.body = nn.Sequential(*blocks)
        self.head = nn.Sequential(nn.Dropout(dropout), nn.Linear(2 * c_in, n_classes))

    def forward(self, x):
        h = self.body(x.transpose(1, 2))            # (B, C, T')
        return self.head(torch.cat([h.mean(2), h.amax(2)], dim=-1))


ARCHS = {"gru": GRUClassifier, "cnn": CNNClassifier}


def build_model(arch: str, in_dim: int, n_classes: int, **kw) -> nn.Module:
    if arch not in ARCHS:
        raise ValueError(f"unknown arch {arch!r}, choose from {sorted(ARCHS)}")
    return ARCHS[arch](in_dim, n_classes, **kw)


def n_params(model: nn.Module) -> int:
    return sum(p.numel() for p in model.parameters() if p.requires_grad)
