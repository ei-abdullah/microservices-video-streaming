# Automated Video Content Moderation — ML & Microservices Plan

This document outlines the design, ML training pipeline (from scratch), and microservices integration plan for adding an **Automated Video Content Moderation** module (`moderation-service`) to the Distributed Video Streaming Platform.

---

## 1. End-to-End Architecture & Event Flow

Keeping `media-service` as the workflow orchestrator allows `transcoding-service` to remain unchanged while blocking flagged videos **before** expensive FFmpeg transcoding runs.

```text
Upload completes (S3)
       │
       ▼
 media-service  ──(moderation.exchange / moderation.check)──►  moderation-service (Python)
 (status: MODERATING)                                          ├─ Downloads raw video from S3 (boto3)
                                                               ├─ Samples frames & runs trained PyTorch model
                                                               └─ Publishes verdict to media.exchange
       ▲
       │
  media-service (MediaConsumer)
   ├── If SAFE     ──► saves moderationScore & label
   │                   sets status = QUEUED ──► transcoding.exchange (existing HLS pipeline)
   │
   └── If REJECTED ──► saves moderationScore, label & failureReason
                       sets status = REJECTED (skips FFmpeg!)
                       └── (optional) notification.exchange ──► emails uploader
```

### RabbitMQ Contracts

| Direction | Exchange | Queue | Routing Key | Event Name |
| :--- | :--- | :--- | :--- | :--- |
| `media-service` → `moderation-service` | `moderation.exchange` | `moderation.queue` | `moderation.check` | `MODERATE_MEDIA` |
| `moderation-service` → `media-service` (Safe) | `media.exchange` | `media.queue` | `media.moderated` | `MODERATION_PASSED` |
| `moderation-service` → `media-service` (Flagged) | `media.exchange` | `media.queue` | `media.moderated` | `MODERATION_REJECTED` |

#### Payload Examples (JSON)

**`media-service` → `moderation-service` (`ModerationEvent`)**
```json
{
  "eventName": "MODERATE_MEDIA",
  "vars": {
    "mediaId": "uuid-here",
    "mediaKey": "raw-media/<userId>/<mediaId>",
    "bucketName": "distributed-video-streaming-bucket"
  }
}
```

**`moderation-service` → `media-service` (`MediaEvent`)**
```json
{
  "eventName": "MODERATION_REJECTED",
  "mediaEventMap": {
    "mediaId": "uuid-here",
    "masterPlaylistKey": "",
    "bucketName": "distributed-video-streaming-bucket",
    "status": "REJECTED",
    "failureReason": "Flagged for violent content (confidence: 91.4%)",
    "metadata": {
      "duration": 0,
      "width": 0,
      "height": 0
    },
    "moderationScore": 0.914,
    "moderationLabel": "VIOLENT"
  }
}
```

---

## 2. ML Module Plan (Trained From Scratch)

### Dataset
- **Recommended Datasets:**
  - **RLVS (Real Life Violence Situations)** — ~2,000 clips (1,000 Violence / 1,000 Non-Violence), available on Kaggle.
  - **RWF-2000** — 2,000 real-world surveillance fight vs non-fight 5-second clips, available on Kaggle.
- **Data Split:**
  - **70% Train / 15% Validation / 15% Test** (stratified by class).
  - Ensure clips from the same source video stay in the same split to prevent data leakage.

### Video Preprocessing & Augmentation
- Uniformly sample **`T = 16` frames** across each video clip using OpenCV (`cv2.VideoCapture`).
- Resize frames to **`112 × 112`** (or `128 × 128`) and normalize pixel values to `[0, 1]`.
- Apply **clip-consistent augmentations** during training (same random transform across all `T` frames of a clip):
  - Random horizontal flip
  - Mild brightness / contrast jitter
  - Random temporal start offset / frame jitter

### Custom Model Architectures (Train From Scratch & Compare)

Training 2–3 custom architectures gives you concrete experiments and ablation results to present:

1. **Model A — Baseline: Custom 2D CNN + Temporal Mean Pooling**
   - 4-block custom `Conv2D → BatchNorm → ReLU → MaxPool` applied to each frame independently.
   - Mean-pool frame features across `T = 16` → Dropout → Linear classifier.
   - *Purpose:* Establishes a spatial-only baseline without temporal sequence modeling.

2. **Model B — Main Model: Custom CNN + BiLSTM + Temporal Attention**
   - Lightweight custom CNN extracts a feature vector per frame (`[B, T, D]`).
   - **Bidirectional LSTM** processes the sequence of `T = 16` frame embeddings to model motion and action progression over time.
   - Temporal Attention / Max-Pool → Dropout → Binary output (`BCEWithLogitsLoss`).
   - *Size:* ~1.5M–2.5M parameters — fast to train from scratch on a free **Google Colab T4 GPU**.

3. **Model C — Ablation Experiment: RGB vs. RGB + Frame-Difference**
   - Compute frame differences `|Frame_t - Frame_{t-1}|` to explicitly feed motion cues alongside RGB frames.
   - Compare validation/test F1 and ROC-AUC against RGB-only to prove whether explicit motion improves detection.

### Training Setup
- **Loss:** `BCEWithLogitsLoss`
- **Optimizer:** `AdamW` (e.g., `lr = 1e-3`, `weight_decay = 1e-4`)
- **Scheduler:** `ReduceLROnPlateau` or `CosineAnnealingLR`
- **Regularization:** Dropout (`0.3–0.5`), BatchNorm, Early Stopping based on validation F1 / loss.
- **Artifacts Saved:** `best_model.pt` (weights + config metadata like `num_frames`, `img_size`, `threshold`).

### Evaluation Metrics & Presentation Visuals
- Train vs. Validation **Loss & Accuracy curves**
- **Confusion Matrix** on held-out test set
- **Precision, Recall, F1-Score, and ROC-AUC**
- **Model Comparison Table** (Model A vs. Model B vs. Model C)
- **Threshold Tuning Analysis** (e.g., `0.50` vs. `0.65` to balance false negatives vs. falsely blocking safe videos)
- **Inference Latency Benchmark** (average seconds per video on CPU vs. GPU)

---

## 3. Codebase Integration Checklist

### A. New Service: `moderation-service/` (Python)
Suggested folder layout:
```text
moderation-service/
├── requirements.txt
├── .env.example
├── weights/
│   └── best_model.pt          # Trained model checkpoint
├── training/
│   ├── dataset.py             # Video frame sampler + augmentations
│   ├── models.py              # Custom CNN, CNN+BiLSTM, FrameDiff models
│   ├── train.py               # Training loop + early stopping + curve plots
│   └── evaluate.py            # Test metrics, confusion matrix, ROC-AUC
└── app/
    ├── config.py              # RabbitMQ, S3 bucket, region, threshold settings
    ├── s3_client.py           # boto3 downloader (uses existing AWS credentials / ap-south-1)
    ├── predictor.py           # Loads best_model.pt & runs inference on local video file
    ├── consumer.py            # pika RabbitMQ consumer for moderation.queue -> publishes to media.exchange
    └── main.py                # Entrypoint (consumer + optional FastAPI /health & /predict endpoint)
```

### B. `common/` Module
- Add `common/constant/ModerationConstant.java`:
  - `EXCHANGE = "moderation.exchange"`
  - `QUEUE = "moderation.queue"`
  - `ROUTING_KEY = "moderation.*"`
  - `ROUTING_KEY_CHECK_MEDIA = "moderation.check"`
  - `EVENT_MODERATE_MEDIA = "MODERATE_MEDIA"`
- Add `common/dto/ModerationEvent.java` (same structure as `TranscodingEvent`).
- Update `common/constant/MediaConstant.java`:
  - `ROUTING_KEY_MODERATED_MEDIA = "media.moderated"`
  - `EVENT_MODERATION_PASSED = "MODERATION_PASSED"`
  - `EVENT_MODERATION_REJECTED = "MODERATION_REJECTED"`
  - `MEDIA_REJECTED = "REJECTED"`
- Update `common/dto/MediaEventMap.java`:
  - Add `Double moderationScore` and `String moderationLabel`.

### C. `media-service/` Module
- Update `MediaStatus.java`:
  - Add `MODERATING` and `REJECTED`.
- Update `Media.java` & `MediaDetailsResponse.java`:
  - Add `Double moderationScore`, `String moderationLabel`, and expose `failureReason` in `MediaDetailsResponse`.
- Update `MediaService.java`:
  - In `completeMediaUpload()`: set status to `MODERATING` and publish `ModerationEvent` to `moderation.exchange` instead of publishing directly to `transcoding.exchange`.
  - Add `handleModerationResult(...)`:
    - If **PASSED**: store `moderationScore` & `moderationLabel = "SAFE"`, set status to `QUEUED`, and publish `TranscodingEvent` to `transcoding.exchange`.
    - If **REJECTED**: store `moderationScore`, `moderationLabel = "VIOLENT"`, `failureReason`, set status to `REJECTED` (and optionally publish an email alert to `notification.exchange`).
- Update `MediaConsumer.java`:
  - Handle `EVENT_MODERATION_PASSED` and `EVENT_MODERATION_REJECTED`.

### D. `frontend/` Module
- Update `frontend/src/types/media.ts`:
  - Add `'MODERATING' | 'REJECTED'` to `MediaStatus`.
  - Add `moderationScore?: number | null`, `moderationLabel?: string | null`, and `failureReason?: string | null` to `Media`.
- Update `frontend/src/App.tsx`:
  - Treat `REJECTED` as a terminal status alongside `READY` and `FAILED` in the background polling `useEffect`.
- Update `frontend/src/components/VideoCard.tsx`:
  - Show `"Moderating…"` spinner when `status === 'MODERATING'`.
  - Show `"Rejected"` badge + confidence score + reason when `status === 'REJECTED'`.
  - Show a subtle `"Verified Safe"` badge when `status === 'READY'`.

---

## 4. Suggested Execution Order
1. **ML Training (`moderation-service/training/`)** — Download RLVS / RWF-2000, train Models A/B/C from scratch on Colab, collect evaluation plots/metrics, export `best_model.pt`.
2. **Backend Events (`common/` + `media-service/`)** — Add moderation statuses, fields, and RabbitMQ routing.
3. **Python Worker (`moderation-service/app/`)** — Connect `pika` + `boto3` + `best_model.pt` to RabbitMQ and test with both a safe video and a test violent clip.
4. **Frontend UI (`frontend/`)** — Display moderating/safe/rejected states and confidence scores on video cards.
5. **Presentation Prep** — Demo live upload of safe vs. flagged video alongside your training curves, confusion matrix, and architecture diagram.
