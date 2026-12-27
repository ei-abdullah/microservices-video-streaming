"""AWS S3 video download helper using boto3 (reuses default AWS credentials chain)."""

from __future__ import annotations

import logging
from pathlib import Path

import boto3

from app.config import settings

logger = logging.getLogger(__name__)


class S3Client:
    def __init__(self, region_name: str | None = None) -> None:
        self._client = boto3.client("s3", region_name=region_name or settings.aws_region)

    def download_file(self, bucket_name: str, object_key: str, destination: Path) -> Path:
        destination.parent.mkdir(parents=True, exist_ok=True)
        logger.info("Downloading s3://%s/%s -> %s", bucket_name, object_key, destination)
        self._client.download_file(bucket_name, object_key, str(destination))
        return destination
