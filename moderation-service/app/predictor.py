"""PyTorch inference wrapper for automated video violence moderation."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

import torch

from app.config import settings
from training.dataset import frames_to_tensor, sample_video_frames
from training.models import CNNBiLSTMModel, arch_uses_frame_diff, build_model

logger = logging.getLogger(__name__)


@dataclass
class ModerationResult:
    is_violent: bool
    label: str
    score: float
    threshold: float
    arch: str
    latency_ms: float
    frame_attention: Optional[List[float]] = None
    mock_mode: bool = False


class ModerationPredictor:
    def __init__(self, weights_path: Path | None = None) -> None:
        self.weights_path = Path(weights_path or settings.model_weights_path)
        self.device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
        self.arch = settings.model_arch
        self.use_frame_diff = arch_uses_frame_diff(self.arch)
        self.num_frames = settings.num_frames
        self.img_size = settings.img_size
        self.threshold = settings.moderation_threshold
        self.model: torch.nn.Module | None = None
        self.loaded = False

        self._load_model()

    def _load_model(self) -> None:
        if not self.weights_path.exists():
            msg = f"Trained weights not found at '{self.weights_path}'."
            if settings.allow_mock_fallback:
                logger.warning("%s Running in MOCK fallback mode (ALLOW_MOCK_FALLBACK=true).", msg)
                return
            logger.warning(
                "%s Service will start in degraded mode until weights are trained and placed at '%s'.",
                msg,
                self.weights_path,
            )
            return

        ckpt = torch.load(self.weights_path, map_location=self.device, weights_only=True)
        self.arch = str(ckpt.get("arch", self.arch))
        self.use_frame_diff = bool(ckpt.get("use_frame_diff", arch_uses_frame_diff(self.arch)))
        self.num_frames = int(ckpt.get("num_frames", self.num_frames))
        self.img_size = int(ckpt.get("img_size", self.img_size))
        self.threshold = float(ckpt.get("threshold", self.threshold))
        dropout = float(ckpt.get("dropout", 0.4))

        model = build_model(self.arch, dropout=dropout).to(self.device)
        model.load_state_dict(ckpt["model_state_dict"])
        model.eval()

        self.model = model
        self.loaded = True
        logger.info(
            "Loaded moderation model '%s' from %s on %s (T=%d, img=%d, threshold=%.2f)",
            self.arch,
            self.weights_path,
            self.device,
            self.num_frames,
            self.img_size,
            self.threshold,
        )

    def predict(self, video_path: Path) -> ModerationResult:
        t0 = time.perf_counter()

        if not self.loaded or self.model is None:
            if settings.allow_mock_fallback:
                score = 0.05
                latency_ms = (time.perf_counter() - t0) * 1000.0
                return ModerationResult(
                    is_violent=False,
                    label="SAFE",
                    score=score,
                    threshold=self.threshold,
                    arch=self.arch,
                    latency_ms=round(latency_ms, 2),
                    mock_mode=True,
                )
            raise RuntimeError(
                f"Moderation model weights not loaded ({self.weights_path}). "
                "Train a model and place best_model.pt in weights/ (or set ALLOW_MOCK_FALLBACK=true for dev)."
            )

        clip = sample_video_frames(
            video_path=video_path,
            num_frames=self.num_frames,
            img_size=self.img_size,
            temporal_jitter=False,
        )
        tensor = frames_to_tensor(clip, use_frame_diff=self.use_frame_diff).unsqueeze(0).to(self.device)

        frame_attention: Optional[List[float]] = None
        with torch.no_grad():
            if isinstance(self.model, CNNBiLSTMModel):
                logits, attn = self.model(tensor, return_attention=True)
                frame_attention = [round(float(w), 4) for w in attn.squeeze(0).cpu().tolist()]
            else:
                logits = self.model(tensor)
            prob = float(torch.sigmoid(logits).item())

        is_violent = prob >= self.threshold
        latency_ms = (time.perf_counter() - t0) * 1000.0
        return ModerationResult(
            is_violent=is_violent,
            label="VIOLENT" if is_violent else "SAFE",
            score=round(prob, 4),
            threshold=self.threshold,
            arch=self.arch,
            latency_ms=round(latency_ms, 2),
            frame_attention=frame_attention,
            mock_mode=False,
        )
