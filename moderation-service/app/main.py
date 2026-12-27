"""FastAPI entrypoint + RabbitMQ consumer lifecycle for moderation-service."""

from __future__ import annotations

import logging
import shutil
import tempfile
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, UploadFile

from app.config import settings
from app.consumer import ModerationConsumer
from app.predictor import ModerationPredictor
from app.s3_client import S3Client

logging.basicConfig(
    level=getattr(logging, settings.log_level.upper(), logging.INFO),
    format="%(asctime)s [%(levelname)s] %(name)s - %(message)s",
)

predictor: ModerationPredictor | None = None
consumer: ModerationConsumer | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global predictor, consumer
    predictor = ModerationPredictor()
    s3_client = S3Client()
    consumer = ModerationConsumer(predictor=predictor, s3_client=s3_client)
    consumer.start()
    yield
    if consumer:
        consumer.stop()


app = FastAPI(
    title="Video Content Moderation Service",
    version="0.1.0",
    lifespan=lifespan,
)


@app.get("/health")
def health():
    return {
        "status": "UP",
        "modelLoaded": bool(predictor and predictor.loaded),
        "modelArch": predictor.arch if predictor else settings.model_arch,
        "threshold": predictor.threshold if predictor else settings.moderation_threshold,
        "mockFallback": settings.allow_mock_fallback,
        "rabbitmqConnected": bool(consumer and consumer.connected),
    }


@app.post("/api/v1/moderation/predict")
async def predict_video(file: UploadFile = File(...)):
    """Direct local video prediction endpoint for testing & live presentation demos."""
    if predictor is None:
        raise HTTPException(status_code=503, detail="Predictor not initialized")

    temp_dir = Path(tempfile.mkdtemp(prefix="moderation_api_"))
    try:
        suffix = Path(file.filename or "video.mp4").suffix or ".mp4"
        video_path = temp_dir / f"upload{suffix}"
        with video_path.open("wb") as out:
            shutil.copyfileobj(file.file, out)

        result = predictor.predict(video_path)
        return asdict(result)
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Prediction failed: {exc}") from exc
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)
