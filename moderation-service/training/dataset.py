"""Video dataset loading, frame sampling, motion-difference extraction, and clip-consistent augmentations."""

from __future__ import annotations

import json
import random
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import cv2
import numpy as np
import torch
from sklearn.model_selection import train_test_split
from torch.utils.data import Dataset

VIDEO_EXTENSIONS = {".mp4", ".avi", ".mkv", ".mov", ".webm", ".mpeg", ".mpg"}

# Recognizes common folder naming conventions from RLVS and RWF-2000
SAFE_CLASS_NAMES = {"nonviolence", "non_violence", "non-violence", "nonfight", "non_fight", "non-fight", "safe", "normal"}
VIOLENT_CLASS_NAMES = {"violence", "violent", "fight", "fighting", "unsafe"}


def discover_video_samples(data_dir: Path) -> List[Tuple[str, int]]:
    """Recursively discover labeled video files under data_dir.

    Supports both flat structures:
        data_dir/NonViolence/*.mp4, data_dir/Violence/*.mp4
    and nested structures (like RWF-2000):
        data_dir/train/NonFight/*.avi, data_dir/val/Fight/*.avi
    """
    samples: List[Tuple[str, int]] = []
    data_dir = Path(data_dir)
    if not data_dir.exists():
        raise FileNotFoundError(f"Dataset directory not found: {data_dir}")

    for path in sorted(data_dir.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in VIDEO_EXTENSIONS:
            continue
        parent_name = path.parent.name.strip().lower()
        if parent_name in SAFE_CLASS_NAMES:
            samples.append((str(path.resolve()), 0))
        elif parent_name in VIOLENT_CLASS_NAMES:
            samples.append((str(path.resolve()), 1))

    if not samples:
        raise ValueError(
            f"No labeled videos found in {data_dir}. Expected parent folders named like "
            f"NonViolence/Violence or NonFight/Fight."
        )
    return samples


def create_or_load_splits(
    data_dir: Path,
    split_file: Path,
    val_ratio: float = 0.15,
    test_ratio: float = 0.15,
    seed: int = 42,
) -> Dict[str, List[Tuple[str, int]]]:
    """Create a deterministic stratified 70/15/15 split and persist it so all models share the same split."""
    split_file = Path(split_file)
    if split_file.exists():
        with split_file.open("r", encoding="utf-8") as f:
            raw = json.load(f)
        return {
            split: [(item["path"], int(item["label"])) for item in items]
            for split, items in raw.items()
        }

    samples = discover_video_samples(data_dir)
    paths = [s[0] for s in samples]
    labels = [s[1] for s in samples]

    train_paths, temp_paths, train_labels, temp_labels = train_test_split(
        paths,
        labels,
        test_size=(val_ratio + test_ratio),
        stratify=labels,
        random_state=seed,
    )

    relative_test = test_ratio / (val_ratio + test_ratio)
    val_paths, test_paths, val_labels, test_labels = train_test_split(
        temp_paths,
        temp_labels,
        test_size=relative_test,
        stratify=temp_labels,
        random_state=seed,
    )

    splits = {
        "train": list(zip(train_paths, train_labels)),
        "val": list(zip(val_paths, val_labels)),
        "test": list(zip(test_paths, test_labels)),
    }

    split_file.parent.mkdir(parents=True, exist_ok=True)
    serializable = {
        k: [{"path": p, "label": int(lbl)} for p, lbl in v]
        for k, v in splits.items()
    }
    with split_file.open("w", encoding="utf-8") as f:
        json.dump(serializable, f, indent=2)

    return splits


def sample_video_frames(
    video_path: str | Path,
    num_frames: int = 16,
    img_size: int = 112,
    temporal_jitter: bool = False,
) -> np.ndarray:
    """Uniformly sample `num_frames` RGB frames from a video as float32 array [T, H, W, 3] in [0, 1]."""
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise RuntimeError(f"Could not open video file: {video_path}")

    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    frames: List[np.ndarray] = []

    if total_frames > 0:
        if temporal_jitter and total_frames > num_frames:
            # Sample within a randomly jittered segment covering 80%-100% of the clip
            span = max(num_frames, int(total_frames * random.uniform(0.8, 1.0)))
            start = random.randint(0, total_frames - span)
            indices = np.linspace(start, start + span - 1, num_frames, dtype=int)
        else:
            indices = np.linspace(0, max(total_frames - 1, 0), num_frames, dtype=int)

        for idx in indices:
            cap.set(cv2.CAP_PROP_POS_FRAMES, int(idx))
            ret, frame = cap.read()
            if not ret or frame is None:
                continue
            frame = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            frame = cv2.resize(frame, (img_size, img_size), interpolation=cv2.INTER_AREA)
            frames.append(frame)

    # Fallback: sequential decode when container metadata lacks valid frame count
    if not frames:
        cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
        decoded: List[np.ndarray] = []
        while True:
            ret, frame = cap.read()
            if not ret or frame is None:
                break
            frame = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            frame = cv2.resize(frame, (img_size, img_size), interpolation=cv2.INTER_AREA)
            decoded.append(frame)
        if decoded:
            indices = np.linspace(0, len(decoded) - 1, num_frames, dtype=int)
            frames = [decoded[i] for i in indices]

    cap.release()

    if not frames:
        # Defensive fallback so a single corrupted clip doesn't crash an entire epoch
        return np.zeros((num_frames, img_size, img_size, 3), dtype=np.float32)

    # Pad by repeating the last valid frame if fewer than num_frames were readable
    while len(frames) < num_frames:
        frames.append(frames[-1].copy())

    arr = np.stack(frames[:num_frames], axis=0).astype(np.float32) / 255.0
    return arr


def apply_clip_augmentations(clip: np.ndarray) -> np.ndarray:
    """Apply consistent spatial/photometric augmentations across all T frames of a clip."""
    # Random horizontal flip
    if random.random() < 0.5:
        clip = clip[:, :, ::-1, :].copy()

    # Mild brightness and contrast jitter
    if random.random() < 0.5:
        alpha = random.uniform(0.85, 1.15)  # contrast
        beta = random.uniform(-0.08, 0.08)  # brightness
        clip = np.clip(clip * alpha + beta, 0.0, 1.0)

    return clip


def frames_to_tensor(clip: np.ndarray, use_frame_diff: bool = False) -> torch.Tensor:
    """Convert [T, H, W, 3] numpy array in [0, 1] to [T, C, H, W] normalized PyTorch tensor.

    If `use_frame_diff=True`, appends absolute frame differences |F_t - F_{t-1}| along the channel axis
    producing C = 6 channels ([R, G, B, dR, dG, dB]).
    """
    rgb = (clip - 0.5) / 0.5  # Scale RGB to [-1, 1]
    if use_frame_diff:
        diffs = np.zeros_like(clip)
        diffs[1:] = np.abs(clip[1:] - clip[:-1])
        # Amplify subtle motion signals slightly and center
        diffs = np.clip(diffs * 2.0, 0.0, 1.0)
        diffs = (diffs - 0.5) / 0.5
        combined = np.concatenate([rgb, diffs], axis=-1)  # [T, H, W, 6]
    else:
        combined = rgb  # [T, H, W, 3]

    # [T, H, W, C] -> [T, C, H, W]
    tensor = torch.from_numpy(np.transpose(combined, (0, 3, 1, 2)).astype(np.float32))
    return tensor


class VideoViolenceDataset(Dataset):
    """PyTorch Dataset for binary video violence classification."""

    def __init__(
        self,
        samples: Sequence[Tuple[str, int]],
        num_frames: int = 16,
        img_size: int = 112,
        use_frame_diff: bool = False,
        augment: bool = False,
    ) -> None:
        self.samples = list(samples)
        self.num_frames = num_frames
        self.img_size = img_size
        self.use_frame_diff = use_frame_diff
        self.augment = augment

    def __len__(self) -> int:
        return len(self.samples)

    def __getitem__(self, idx: int) -> Tuple[torch.Tensor, torch.Tensor]:
        video_path, label = self.samples[idx]
        clip = sample_video_frames(
            video_path=video_path,
            num_frames=self.num_frames,
            img_size=self.img_size,
            temporal_jitter=self.augment,
        )
        if self.augment:
            clip = apply_clip_augmentations(clip)

        tensor = frames_to_tensor(clip, use_frame_diff=self.use_frame_diff)
        target = torch.tensor(float(label), dtype=torch.float32)
        return tensor, target
