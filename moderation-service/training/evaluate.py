"""Evaluate trained models on the held-out test set and generate presentation-ready figures."""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path
from typing import Dict, List

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import seaborn as sns
import torch
from sklearn.metrics import (
    accuracy_score,
    confusion_matrix,
    f1_score,
    precision_score,
    recall_score,
    roc_auc_score,
    roc_curve,
)
from torch.utils.data import DataLoader

from training.dataset import VideoViolenceDataset, create_or_load_splits
from training.models import build_model, count_parameters


def evaluate_checkpoint(
    checkpoint_path: Path,
    test_samples,
    device: torch.device,
    batch_size: int = 8,
) -> Dict:
    ckpt = torch.load(checkpoint_path, map_location=device, weights_only=True)
    arch = ckpt["arch"]
    use_frame_diff = bool(ckpt.get("use_frame_diff", arch == "cnn_bilstm_diff"))
    num_frames = int(ckpt.get("num_frames", 16))
    img_size = int(ckpt.get("img_size", 112))
    dropout = float(ckpt.get("dropout", 0.4))

    model = build_model(arch, dropout=dropout).to(device)
    model.load_state_dict(ckpt["model_state_dict"])
    model.eval()

    ds = VideoViolenceDataset(
        test_samples,
        num_frames=num_frames,
        img_size=img_size,
        use_frame_diff=use_frame_diff,
        augment=False,
    )
    loader = DataLoader(ds, batch_size=batch_size, shuffle=False, num_workers=2)

    all_probs: List[float] = []
    all_targets: List[int] = []
    inference_seconds = 0.0

    with torch.no_grad():
        for clips, targets in loader:
            clips = clips.to(device)
            t0 = time.perf_counter()
            logits = model(clips)
            if device.type == "cuda":
                torch.cuda.synchronize()
            inference_seconds += time.perf_counter() - t0

            probs = torch.sigmoid(logits).cpu().numpy().tolist()
            all_probs.extend(probs)
            all_targets.extend(targets.int().numpy().tolist())

    probs_arr = np.array(all_probs)
    targets_arr = np.array(all_targets)
    preds_arr = (probs_arr >= 0.5).astype(int)

    fpr, tpr, _ = roc_curve(targets_arr, probs_arr)

    return {
        "arch": arch,
        "params": count_parameters(model),
        "accuracy": float(accuracy_score(targets_arr, preds_arr)),
        "precision": float(precision_score(targets_arr, preds_arr, zero_division=0)),
        "recall": float(recall_score(targets_arr, preds_arr, zero_division=0)),
        "f1": float(f1_score(targets_arr, preds_arr, zero_division=0)),
        "roc_auc": float(roc_auc_score(targets_arr, probs_arr)),
        "avg_latency_ms": float((inference_seconds / max(len(targets_arr), 1)) * 1000.0),
        "confusion_matrix": confusion_matrix(targets_arr, preds_arr).tolist(),
        "fpr": fpr.tolist(),
        "tpr": tpr.tolist(),
        "probs": probs_arr.tolist(),
        "targets": targets_arr.tolist(),
    }


def save_confusion_matrix(cm: List[List[int]], arch: str, save_path: Path) -> None:
    fig, ax = plt.subplots(figsize=(5, 4.5), dpi=200)
    sns.heatmap(
        cm,
        annot=True,
        fmt="d",
        cmap="Blues",
        xticklabels=["Safe (0)", "Violent (1)"],
        yticklabels=["Safe (0)", "Violent (1)"],
        ax=ax,
    )
    ax.set_title(f"Confusion Matrix — {arch}")
    ax.set_xlabel("Predicted Label")
    ax.set_ylabel("True Label")
    fig.tight_layout()
    fig.savefig(save_path, bbox_inches="tight")
    plt.close(fig)


def save_roc_comparison(results: List[Dict], save_path: Path) -> None:
    fig, ax = plt.subplots(figsize=(6.5, 5), dpi=200)
    for r in results:
        ax.plot(r["fpr"], r["tpr"], linewidth=2, label=f"{r['arch']} (AUC = {r['roc_auc']:.3f})")
    ax.plot([0, 1], [0, 1], "k--", alpha=0.5, label="Random Classifier")
    ax.set_title("ROC Curve Comparison (Held-Out Test Set)")
    ax.set_xlabel("False Positive Rate")
    ax.set_ylabel("True Positive Rate")
    ax.grid(True, alpha=0.3)
    ax.legend(loc="lower right")
    fig.tight_layout()
    fig.savefig(save_path, bbox_inches="tight")
    plt.close(fig)


def save_model_comparison_bar(results: List[Dict], save_path: Path) -> None:
    metrics = ["accuracy", "precision", "recall", "f1", "roc_auc"]
    labels = ["Accuracy", "Precision", "Recall", "F1-Score", "ROC-AUC"]
    x = np.arange(len(metrics))
    width = 0.8 / max(len(results), 1)

    fig, ax = plt.subplots(figsize=(9, 5), dpi=200)
    for i, r in enumerate(results):
        vals = [r[m] for m in metrics]
        bars = ax.bar(x + i * width - 0.4 + width / 2, vals, width=width, label=r["arch"])
        for bar, v in zip(bars, vals):
            ax.text(bar.get_x() + bar.get_width() / 2, v + 0.015, f"{v:.2f}", ha="center", va="bottom", fontsize=8)

    ax.set_title("Overall Model Performance Comparison")
    ax.set_xticks(x)
    ax.set_xticklabels(labels)
    ax.set_ylim(0, 1.12)
    ax.set_ylabel("Score")
    ax.grid(axis="y", alpha=0.3)
    ax.legend()
    fig.tight_layout()
    fig.savefig(save_path, bbox_inches="tight")
    plt.close(fig)


def save_threshold_analysis(best_result: Dict, save_path: Path) -> None:
    probs = np.array(best_result["probs"])
    targets = np.array(best_result["targets"])
    thresholds = np.linspace(0.30, 0.85, 12)

    precs, recs, f1s = [], [], []
    for th in thresholds:
        preds = (probs >= th).astype(int)
        precs.append(precision_score(targets, preds, zero_division=0))
        recs.append(recall_score(targets, preds, zero_division=0))
        f1s.append(f1_score(targets, preds, zero_division=0))

    fig, ax = plt.subplots(figsize=(7, 4.5), dpi=200)
    ax.plot(thresholds, precs, marker="o", label="Precision (Avoid Blocking Safe Videos)")
    ax.plot(thresholds, recs, marker="s", label="Recall (Catch Violent Videos)")
    ax.plot(thresholds, f1s, marker="^", linewidth=2, label="F1-Score")
    ax.axvline(0.60, color="gray", linestyle="--", alpha=0.7, label="Production Threshold (0.60)")
    ax.set_title(f"Threshold Sensitivity Analysis — {best_result['arch']}")
    ax.set_xlabel("Classification Threshold")
    ax.set_ylabel("Score")
    ax.set_ylim(0, 1.05)
    ax.grid(True, alpha=0.3)
    ax.legend()
    fig.tight_layout()
    fig.savefig(save_path, bbox_inches="tight")
    plt.close(fig)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Evaluate trained checkpoints and export presentation charts.")
    parser.add_argument("--runs", type=Path, nargs="+", required=True, help="Run directories containing best_model.pt")
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--split-file", type=Path, default=Path("data/splits.json"))
    parser.add_argument("--figures-dir", type=Path, default=Path("presentation/figures"))
    parser.add_argument("--batch-size", type=int, default=8)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    splits = create_or_load_splits(args.data_dir, args.split_file)
    args.figures_dir.mkdir(parents=True, exist_ok=True)

    results: List[Dict] = []
    for run_dir in args.runs:
        ckpt_path = run_dir / "best_model.pt"
        if not ckpt_path.exists():
            print(f"Skipping {run_dir}: best_model.pt not found")
            continue
        res = evaluate_checkpoint(ckpt_path, splits["test"], device, batch_size=args.batch_size)
        results.append(res)
        save_confusion_matrix(res["confusion_matrix"], res["arch"], args.figures_dir / f"confusion_matrix_{res['arch']}.png")

        # Copy training curves if present
        curve_src = run_dir / "training_curves.png"
        if curve_src.exists():
            (args.figures_dir / f"training_curves_{res['arch']}.png").write_bytes(curve_src.read_bytes())

    if not results:
        raise RuntimeError("No valid checkpoints were evaluated.")

    save_roc_comparison(results, args.figures_dir / "roc_comparison.png")
    save_model_comparison_bar(results, args.figures_dir / "model_comparison.png")
    best = max(results, key=lambda r: r["f1"])
    save_threshold_analysis(best, args.figures_dir / "threshold_analysis.png")

    summary = [
        {
            "arch": r["arch"],
            "params": r["params"],
            "accuracy": round(r["accuracy"], 4),
            "precision": round(r["precision"], 4),
            "recall": round(r["recall"], 4),
            "f1": round(r["f1"], 4),
            "roc_auc": round(r["roc_auc"], 4),
            "avg_latency_ms": round(r["avg_latency_ms"], 2),
        }
        for r in results
    ]

    with (args.figures_dir / "comparison_summary.json").open("w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2)

    md_lines = [
        "| Model | Params | Accuracy | Precision | Recall | F1-Score | ROC-AUC | Latency (ms/video) |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for s in summary:
        md_lines.append(
            f"| `{s['arch']}` | {s['params']:,} | {s['accuracy']:.4f} | {s['precision']:.4f} | "
            f"{s['recall']:.4f} | {s['f1']:.4f} | {s['roc_auc']:.4f} | {s['avg_latency_ms']:.2f} |"
        )
    (args.figures_dir / "comparison_table.md").write_text("\n".join(md_lines) + "\n", encoding="utf-8")

    print("\n".join(md_lines))
    print(f"\nAll presentation figures saved to {args.figures_dir}")


if __name__ == "__main__":
    main()
