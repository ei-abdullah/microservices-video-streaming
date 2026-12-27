"""Custom from-scratch PyTorch architectures for video violence moderation.

All models are initialized from scratch (Kaiming/Xavier initialization) with no external pretrained weights:
1. `cnn_mean`        (Model A - Baseline): Custom 2D CNN + Temporal Mean Pooling
2. `cnn_bilstm`      (Model B - Main):     Custom 2D CNN + BiLSTM + Temporal Attention (3-ch RGB)
3. `cnn_bilstm_diff` (Model C - Motion):   Custom 2D CNN + BiLSTM + Temporal Attention (6-ch RGB + Frame-Diff)
"""

from __future__ import annotations

from typing import Tuple

import torch
import torch.nn as nn


class ConvBlock(nn.Module):
    """Standard Conv2D -> BatchNorm -> ReLU -> MaxPool block."""

    def __init__(self, in_channels: int, out_channels: int, dropout: float = 0.0) -> None:
        super().__init__()
        layers = [
            nn.Conv2d(in_channels, out_channels, kernel_size=3, padding=1, bias=False),
            nn.BatchNorm2d(out_channels),
            nn.ReLU(inplace=True),
            nn.Conv2d(out_channels, out_channels, kernel_size=3, padding=1, bias=False),
            nn.BatchNorm2d(out_channels),
            nn.ReLU(inplace=True),
            nn.MaxPool2d(kernel_size=2, stride=2),
        ]
        if dropout > 0:
            layers.append(nn.Dropout2d(dropout))
        self.block = nn.Sequential(*layers)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.block(x)


class SpatialEncoder(nn.Module):
    """Lightweight 4-stage custom 2D CNN extracting a compact visual embedding per frame."""

    def __init__(self, in_channels: int = 3, embed_dim: int = 256) -> None:
        super().__init__()
        self.features = nn.Sequential(
            ConvBlock(in_channels, 32, dropout=0.05),   # 112 -> 56
            ConvBlock(32, 64, dropout=0.10),            # 56  -> 28
            ConvBlock(64, 128, dropout=0.15),           # 28  -> 14
            ConvBlock(128, embed_dim, dropout=0.20),    # 14  -> 7
        )
        self.pool = nn.AdaptiveAvgPool2d((1, 1))
        self._init_weights()

    def _init_weights(self) -> None:
        for m in self.modules():
            if isinstance(m, nn.Conv2d):
                nn.init.kaiming_normal_(m.weight, mode="fan_out", nonlinearity="relu")
            elif isinstance(m, nn.BatchNorm2d):
                nn.init.ones_(m.weight)
                nn.init.zeros_(m.bias)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        # x: [B*T, C, H, W] -> [B*T, embed_dim]
        h = self.features(x)
        h = self.pool(h).flatten(1)
        return h


class TemporalAttentionPool(nn.Module):
    """Learns scalar attention weights over the T frame embeddings."""

    def __init__(self, hidden_dim: int) -> None:
        super().__init__()
        self.attn = nn.Sequential(
            nn.Linear(hidden_dim, hidden_dim // 2),
            nn.Tanh(),
            nn.Linear(hidden_dim // 2, 1),
        )

    def forward(self, seq: torch.Tensor) -> Tuple[torch.Tensor, torch.Tensor]:
        # seq: [B, T, H]
        weights = torch.softmax(self.attn(seq).squeeze(-1), dim=1)  # [B, T]
        context = torch.bmm(weights.unsqueeze(1), seq).squeeze(1)   # [B, H]
        return context, weights


class CNNMeanModel(nn.Module):
    """Model A (Baseline): Custom 2D CNN + Temporal Mean Pooling (order-agnostic)."""

    def __init__(self, in_channels: int = 3, embed_dim: int = 256, dropout: float = 0.4) -> None:
        super().__init__()
        self.encoder = SpatialEncoder(in_channels=in_channels, embed_dim=embed_dim)
        self.classifier = nn.Sequential(
            nn.Linear(embed_dim, 128),
            nn.ReLU(inplace=True),
            nn.Dropout(dropout),
            nn.Linear(128, 1),
        )

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        # x: [B, T, C, H, W]
        b, t, c, h, w = x.shape
        frame_feats = self.encoder(x.view(b * t, c, h, w)).view(b, t, -1)
        pooled = frame_feats.mean(dim=1)
        logits = self.classifier(pooled).squeeze(-1)
        return logits


class CNNBiLSTMModel(nn.Module):
    """Model B & C: Custom 2D CNN + Bidirectional LSTM + Temporal Attention."""

    def __init__(
        self,
        in_channels: int = 3,
        embed_dim: int = 256,
        lstm_hidden: int = 128,
        lstm_layers: int = 2,
        dropout: float = 0.4,
    ) -> None:
        super().__init__()
        self.encoder = SpatialEncoder(in_channels=in_channels, embed_dim=embed_dim)
        self.lstm = nn.LSTM(
            input_size=embed_dim,
            hidden_size=lstm_hidden,
            num_layers=lstm_layers,
            batch_first=True,
            bidirectional=True,
            dropout=dropout if lstm_layers > 1 else 0.0,
        )
        self.attention = TemporalAttentionPool(lstm_hidden * 2)
        self.classifier = nn.Sequential(
            nn.Linear(lstm_hidden * 2, 128),
            nn.ReLU(inplace=True),
            nn.Dropout(dropout),
            nn.Linear(128, 1),
        )

    def forward(self, x: torch.Tensor, return_attention: bool = False):
        # x: [B, T, C, H, W]
        b, t, c, h, w = x.shape
        frame_feats = self.encoder(x.view(b * t, c, h, w)).view(b, t, -1)
        seq_out, _ = self.lstm(frame_feats)  # [B, T, 2*lstm_hidden]
        context, attn_weights = self.attention(seq_out)
        logits = self.classifier(context).squeeze(-1)
        if return_attention:
            return logits, attn_weights
        return logits


SUPPORTED_ARCHS = ("cnn_mean", "cnn_bilstm", "cnn_bilstm_diff")


def arch_uses_frame_diff(arch: str) -> bool:
    return arch == "cnn_bilstm_diff"


def build_model(arch: str, dropout: float = 0.4) -> nn.Module:
    """Instantiate one of the 3 custom from-scratch architectures."""
    arch = arch.lower().strip()
    if arch == "cnn_mean":
        return CNNMeanModel(in_channels=3, embed_dim=256, dropout=dropout)
    if arch == "cnn_bilstm":
        return CNNBiLSTMModel(in_channels=3, embed_dim=256, lstm_hidden=128, lstm_layers=2, dropout=dropout)
    if arch == "cnn_bilstm_diff":
        return CNNBiLSTMModel(in_channels=6, embed_dim=256, lstm_hidden=128, lstm_layers=2, dropout=dropout)
    raise ValueError(f"Unsupported architecture '{arch}'. Choose from: {SUPPORTED_ARCHS}")


def count_parameters(model: nn.Module) -> int:
    return sum(p.numel() for p in model.parameters() if p.requires_grad)
