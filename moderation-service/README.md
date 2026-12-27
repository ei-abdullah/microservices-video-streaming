# Moderation Service (`moderation-service`)

Automated Video Content Moderation microservice for the Distributed Video Streaming Platform.
It trains custom PyTorch video classification models **from scratch** (violence vs. non-violence detection) and integrates into the RabbitMQ + AWS S3 upload pipeline to block unsafe uploads before FFmpeg transcoding.

## Port
- `8500` — HTTP Health & Direct Prediction API (`FastAPI`) + background RabbitMQ consumer (`moderation.queue`)

## Project Layout
```text
moderation-service/
├── app/
│   ├── config.py        # Settings from environment / .env
│   ├── s3_client.py     # AWS S3 video downloader (boto3)
│   ├── predictor.py     # PyTorch inference wrapper (loads weights/best_model.pt)
│   ├── consumer.py      # RabbitMQ worker: moderation.queue -> media.exchange
│   └── main.py          # FastAPI server + consumer lifecycle
├── training/
│   ├── dataset.py       # Video frame sampling (T=16), RGB & Frame-Diff, augmentations
│   ├── models.py        # 3 custom from-scratch models: cnn_mean, cnn_bilstm, cnn_bilstm_diff
│   ├── train.py         # Full training loop, early stopping, checkpointing, loss/acc plots
│   ├── evaluate.py      # Test metrics, confusion matrix, ROC curve, threshold analysis, comparison charts
│   └── train_colab.ipynb # Ready-to-run Google Colab notebook for GPU training
├── weights/             # Place trained best_model.pt here
└── presentation/
    ├── Presentation_Template.pptx
    └── figures/         # Auto-generated high-res evaluation charts for slides
```

## Setup (Local)
```bash
cd moderation-service
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

> **Note on Python version:** If your system Python is 3.14 and PyTorch wheels aren't available yet for 3.14 on your OS, use Python 3.11 or 3.12 (`pyenv` / `conda` / `uv`), or run training on Google Colab (Python 3.11 + T4 GPU).

## Training From Scratch
Arrange your dataset (e.g., **RLVS** or **RWF-2000**) as:
```text
data/raw/
├── NonViolence/   # label 0 (safe videos)
└── Violence/      # label 1 (violent videos)
```

Train all 3 architectures and compare them:
```bash
# 1. Baseline: Custom 2D CNN + Temporal Mean Pooling
python -m training.train --data-dir data/raw --arch cnn_mean --epochs 25 --output-dir runs/cnn_mean

# 2. Main Model: Custom CNN + BiLSTM + Temporal Attention
python -m training.train --data-dir data/raw --arch cnn_bilstm --epochs 25 --output-dir runs/cnn_bilstm

# 3. Motion-Enhanced Model: Custom CNN + BiLSTM + Attention (RGB + Frame-Difference)
python -m training.train --data-dir data/raw --arch cnn_bilstm_diff --epochs 25 --output-dir runs/cnn_bilstm_diff
```

Evaluate and generate all presentation charts into `presentation/figures/`:
```bash
python -m training.evaluate \
  --runs runs/cnn_mean runs/cnn_bilstm runs/cnn_bilstm_diff \
  --data-dir data/raw \
  --figures-dir presentation/figures
```

Copy your best checkpoint for serving:
```bash
cp runs/cnn_bilstm_diff/best_model.pt weights/best_model.pt
```

## Running the Microservice
```bash
uvicorn app.main:app --host 0.0.0.0 --port 8500
```

### Quick Test Endpoints
- `GET http://localhost:8500/health` — checks model load state & RabbitMQ worker status
- `POST http://localhost:8500/api/v1/moderation/predict` — upload a local `.mp4` file directly to test moderation without S3
