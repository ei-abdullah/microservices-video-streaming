"""Service configuration loaded from environment variables or .env."""

from __future__ import annotations

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Service
    service_port: int = 8500
    log_level: str = "INFO"

    # RabbitMQ
    rabbitmq_host: str = "localhost"
    rabbitmq_port: int = 5672
    rabbitmq_user: str = "guest"
    rabbitmq_password: str = "guest"
    moderation_exchange: str = "moderation.exchange"
    moderation_queue: str = "moderation.queue"
    moderation_routing_key: str = "moderation.*"
    media_exchange: str = "media.exchange"
    media_moderated_routing_key: str = "media.moderated"
    media_failed_routing_key: str = "media.failed"

    # AWS S3
    aws_region: str = "ap-south-1"
    aws_s3_bucket: str = "distributed-video-streaming-bucket"

    # Model Inference
    model_weights_path: Path = Path("weights/best_model.pt")
    model_arch: str = "cnn_bilstm_diff"
    num_frames: int = 16
    img_size: int = 112
    moderation_threshold: float = 0.60
    allow_mock_fallback: bool = False


settings = Settings()
