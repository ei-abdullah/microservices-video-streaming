"""Train a custom from-scratch video violence moderation model and export curves + checkpoint."""

from __future__ import annotations

import argparse
import json
import random
import time
from pathlib import Path
from typing import Dict, List

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import torch
import torch.nn as nn
from sklearn.metrics import accuracy_score, f1_score, precision_score, recall_score, roc_auc_score
from torch.utils.data import DataLoader
from tqdm import tqdm

from training.dataset import VideoViolenceDataset, create_or_load_splits
from training.models import SUPPORTED_ARCHS, arch_uses_frame_diff, build_model, count_parameters


def set_seed(seed: int) -> None:
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(seed)


def run_epoch(
    model: nn.Module,
    loader: DataLoader,
    criterion: nn.Module,
    device: torch.device,
    optimizer: torch.optim.Optimizer | None = None,
    scaler: torch.amp.GradScaler | None = None,
) -> Dict[str, float]:
    is_train = optimizer is not None
    model.train(is_train)

    total_loss = 0.0
    all_probs: List[float] = []
    all_targets: List[int] = []

    iterator = tqdm(loader, desc="Train" if is_train else "Val  ", leave=False)
    for clips, targets in iterator:
        clips = clips.to(device, non_blocking=True)
        targets = targets.to(device, non_blocking=True)

        if is_train:
            optimizer.zero_grad(set_to_none=True)

        use_amp = device.type == "cuda"
        with torch.set_grad_enabled(is_train):
            with torch.amp.autocast(device_type=device.type, enabled=use_amp):
                logits = model(clips)
                loss = criterion(logits, targets)

            if is_train:
                if scaler is not None and use_amp:
                    scaler.scale(loss).backward()
                    scaler.unscale_(optimizer)
                    nn.utils.clip_grad_norm_(model.parameters(), max_norm=2.0)
                    scaler.step(optimizer)
                    scaler.update()
                else:
                    loss.backward()
                    nn.utils.clip_grad_norm_(model.parameters(), max_norm=2.0)
                    optimizer.step()

        total_loss += float(loss.item()) * clips.size(0)
        probs = torch.sigmoid(logits).detach().cpu().numpy().tolist()
        all_probs.extend(probs)
        all_targets.extend(targets.detach().cpu().int().numpy().tolist())

    avg_loss = total_loss / max(len(all_targets), 1)
    preds = [1 if p >= 0.5 else 0 for p in all_probs]

    metrics = {
        "loss": avg_loss,
        "accuracy": float(accuracy_score(all_targets, preds)),
        "precision": float(precision_score(all_targets, preds, zero_division=0)),
        "recall": float(recall_score(all_targets, preds, zero_division=0)),
        "f1": float(f1_score(all_targets, preds, zero_division=0)),
        "roc_auc": float(roc_auc_score(all_targets, all_probs)) if len(set(all_targets)) > 1 else 0.0,
    }
    return metrics


def plot_training_curves(history: Dict[str, List[float]], arch: str, save_path: Path) -> None:
    epochs = range(1, len(history["train_loss"]) + 1)
    fig, axes = plt.subplots(1, 2, figsize=(12, 4.5), dpi=200)

    axes[0].plot(epochs, history["train_loss"], label="Train Loss", marker="o", markersize=3)
    axes[0].plot(epochs, history["val_loss"], label="Val Loss", marker="s", markersize=3)
    axes[0].set_title(f"{arch} — Loss Curve")
    axes[0].set_xlabel("Epoch")
    axes[0].set_ylabel("BCE Loss")
    axes[0].grid(True, alpha=0.3)
    axes[0].legend()

    axes[1].plot(epochs, history["train_acc"], label="Train Accuracy", marker="o", markersize=3)
    axes[1].plot(epochs, history["val_acc"], label="Val Accuracy", marker="s", markersize=3)
    axes[1].plot(epochs, history["val_f1"], label="Val F1", linestyle="--", marker="^", markersize=3)
    axes[1].set_title(f"{arch} — Accuracy & F1 Curve")
    axes[1].set_xlabel("Epoch")
    axes[1].set_ylabel("Score")
    axes[1].set_ylim(0, 1.05)
    axes[1].grid(True, alpha=0.3)
    axes[1].legend()

    fig.tight_layout()
    save_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(save_path, bbox_inches="tight")
    plt.close(fig)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Train custom video violence moderation model from scratch.")
    parser.add_argument("--data-dir", type=Path, required=True, help="Root folder containing labeled videos.")
    parser.add_argument("--arch", type=str, default="cnn_bilstm_diff", choices=SUPPORTED_ARCHS)
    parser.add_argument("--epochs", type=int, default=25)
    parser.add_argument("--batch-size", type=int, default=8)
    parser.add_argument("--lr", type=float, default=1e-3)
    parser.add_argument("--weight-decay", type=float, default=1e-4)
    parser.add_argument("--dropout", type=float, default=0.4)
    parser.add_argument("--num-frames", type=int, default=16)
    parser.add_argument("--img-size", type=int, default=112)
    parser.add_argument("--patience", type=int, default=7, help="Early stopping patience on validation F1.")
    parser.add_argument("--num-workers", type=int, default=2)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--split-file", type=Path, default=Path("data/splits.json"))
    parser.add_argument("--output-dir", type=Path, default=Path("runs/cnn_bilstm_diff"))
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    set_seed(args.seed)

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    use_frame_diff = arch_uses_frame_diff(args.arch)

    splits = create_or_load_splits(args.data_dir, args.split_file, seed=args.seed)
    print(
        f"Dataset splits loaded | train={len(splits['train'])} "
        f"val={len(splits['val'])} test={len(splits['test'])}"
    )

    train_ds = VideoViolenceDataset(
        splits["train"],
        num_frames=args.num_frames,
        img_size=args.img_size,
        use_frame_diff=use_frame_diff,
        augment=True,
    )
    val_ds = VideoViolenceDataset(
        splits["val"],
        num_frames=args.num_frames,
        img_size=args.img_size,
        use_frame_diff=use_frame_diff,
        augment=False,
    )

    train_loader = DataLoader(
        train_ds,
        batch_size=args.batch_size,
        shuffle=True,
        num_workers=args.num_workers,
        pin_memory=(device.type == "cuda"),
    )
    val_loader = DataLoader(
        val_ds,
        batch_size=args.batch_size,
        shuffle=False,
        num_workers=args.num_workers,
        pin_memory=(device.type == "cuda"),
    )

    model = build_model(args.arch, dropout=args.dropout).to(device)
    num_params = count_parameters(model)
    print(f"Training '{args.arch}' from scratch on {device} | trainable params: {num_params:,}")

    criterion = nn.BCEWithLogitsLoss()
    optimizer = torch.optim.AdamW(model.parameters(), lr=args.lr, weight_decay=args.weight_decay)
    scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, T_max=args.epochs, eta_min=1e-5)
    scaler = torch.amp.GradScaler("cuda") if device.type == "cuda" else None

    args.output_dir.mkdir(parents=True, exist_ok=True)
    history: Dict[str, List[float]] = {
        "train_loss": [],
        "val_loss": [],
        "train_acc": [],
        "val_acc": [],
        "train_f1": [],
        "val_f1": [],
        "val_roc_auc": [],
    }

    best_val_f1 = -1.0
    epochs_without_improve = 0
    start_time = time.time()

    for epoch in range(1, args.epochs + 1):
        train_m = run_epoch(model, train_loader, criterion, device, optimizer=optimizer, scaler=scaler)
        val_m = run_epoch(model, val_loader, criterion, device)
        scheduler.step()

        history["train_loss"].append(train_m["loss"])
        history["val_loss"].append(val_m["loss"])
        history["train_acc"].append(train_m["accuracy"])
        history["val_acc"].append(val_m["accuracy"])
        history["train_f1"].append(train_m["f1"])
        history["val_f1"].append(val_m["f1"])
        history["val_roc_auc"].append(val_m["roc_auc"])

        print(
            f"Epoch {epoch:02d}/{args.epochs:02d} | "
            f"train_loss={train_m['loss']:.4f} train_acc={train_m['accuracy']:.4f} | "
            f"val_loss={val_m['loss']:.4f} val_acc={val_m['accuracy']:.4f} "
            f"val_f1={val_m['f1']:.4f} val_auc={val_m['roc_auc']:.4f}"
        )

        if val_m["f1"] > best_val_f1:
            best_val_f1 = val_m["f1"]
            epochs_without_improve = 0
            checkpoint = {
                "arch": args.arch,
                "use_frame_diff": use_frame_diff,
                "num_frames": args.num_frames,
                "img_size": args.img_size,
                "dropout": args.dropout,
                "threshold": 0.60,
                "best_val_f1": best_val_f1,
                "best_val_auc": val_m["roc_auc"],
                "num_params": num_params,
                "model_state_dict": model.state_dict(),
            }
            torch.save(checkpoint, args.output_dir / "best_model.pt")
        else:
            epochs_without_improve += 1
            if epochs_without_improve >= args.patience:
                print(f"Early stopping triggered at epoch {epoch} (best val F1: {best_val_f1:.4f})")
                break

    elapsed = time.time() - start_time
    with (args.output_dir / "history.json").open("w", encoding="utf-8") as f:
        json.dump(
            {
                "arch": args.arch,
                "num_params": num_params,
                "training_seconds": round(elapsed, 2),
                "best_val_f1": best_val_f1,
                "history": history,
            },
            f,
            indent=2,
        )

    plot_training_curves(history, args.arch, args.output_dir / "training_curves.png")
    print(f"Finished in {elapsed / 60:.1f} min. Best model saved to {args.output_dir / 'best_model.pt'}")


if __name__ == "__main__":
    main()
