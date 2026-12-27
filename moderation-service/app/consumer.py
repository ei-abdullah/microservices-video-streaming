"""RabbitMQ worker consuming moderation.queue and publishing verdicts to media.exchange."""

from __future__ import annotations

import json
import logging
import shutil
import tempfile
import threading
import time
from pathlib import Path

import pika

from app.config import settings
from app.predictor import ModerationPredictor
from app.s3_client import S3Client

logger = logging.getLogger(__name__)

EVENT_MODERATE_MEDIA = "MODERATE_MEDIA"
EVENT_MODERATION_PASSED = "MODERATION_PASSED"
EVENT_MODERATION_REJECTED = "MODERATION_REJECTED"
EVENT_FAILED_MEDIA = "FAILED_MEDIA"


class ModerationConsumer:
    def __init__(self, predictor: ModerationPredictor, s3_client: S3Client) -> None:
        self.predictor = predictor
        self.s3_client = s3_client
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._connection: pika.BlockingConnection | None = None
        self.connected = False

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_loop, name="moderation-rabbitmq-consumer", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._connection and self._connection.is_open:
            try:
                self._connection.add_callback_threadsafe(self._connection.close)
            except Exception:
                pass
        if self._thread:
            self._thread.join(timeout=5)
        self.connected = False

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                credentials = pika.PlainCredentials(settings.rabbitmq_user, settings.rabbitmq_password)
                params = pika.ConnectionParameters(
                    host=settings.rabbitmq_host,
                    port=settings.rabbitmq_port,
                    credentials=credentials,
                    heartbeat=60,
                    blocked_connection_timeout=300,
                )
                self._connection = pika.BlockingConnection(params)
                channel = self._connection.channel()

                # Declare exchanges & queue (idempotent, matches Spring AMQP TopicExchange)
                channel.exchange_declare(
                    exchange=settings.moderation_exchange,
                    exchange_type="topic",
                    durable=True,
                )
                channel.queue_declare(queue=settings.moderation_queue, durable=True)
                channel.queue_bind(
                    queue=settings.moderation_queue,
                    exchange=settings.moderation_exchange,
                    routing_key=settings.moderation_routing_key,
                )

                channel.exchange_declare(
                    exchange=settings.media_exchange,
                    exchange_type="topic",
                    durable=True,
                )

                channel.basic_qos(prefetch_count=1)
                channel.basic_consume(
                    queue=settings.moderation_queue,
                    on_message_callback=self._on_message,
                    auto_ack=False,
                )

                self.connected = True
                logger.info(
                    "Connected to RabbitMQ (%s:%d). Listening on queue '%s'.",
                    settings.rabbitmq_host,
                    settings.rabbitmq_port,
                    settings.moderation_queue,
                )

                while not self._stop_event.is_set() and self._connection.is_open:
                    self._connection.process_data_events(time_limit=1.0)

            except Exception as exc:
                self.connected = False
                if self._stop_event.is_set():
                    break
                logger.warning("RabbitMQ connection error (%s). Retrying in 5s...", exc)
                time.sleep(5)

    def _publish_media_event(self, channel, routing_key: str, payload: dict) -> None:
        channel.basic_publish(
            exchange=settings.media_exchange,
            routing_key=routing_key,
            body=json.dumps(payload).encode("utf-8"),
            properties=pika.BasicProperties(
                content_type="application/json",
                delivery_mode=2,  # persistent
            ),
        )

    def _on_message(self, channel, method, properties, body: bytes) -> None:
        temp_dir: Path | None = None
        media_id = ""
        bucket_name = settings.aws_s3_bucket

        try:
            event = json.loads(body.decode("utf-8"))
            event_name = event.get("eventName")
            if event_name != EVENT_MODERATE_MEDIA:
                logger.warning("Ignoring unknown moderation event: %s", event_name)
                channel.basic_ack(delivery_tag=method.delivery_tag)
                return

            vars_map = event.get("vars") or {}
            media_id = str(vars_map["mediaId"])
            media_key = str(vars_map["mediaKey"])
            bucket_name = str(vars_map.get("bucketName") or settings.aws_s3_bucket)

            logger.info("Moderating mediaId=%s (s3://%s/%s)", media_id, bucket_name, media_key)
            temp_dir = Path(tempfile.mkdtemp(prefix=f"moderation_{media_id}_"))
            local_video = temp_dir / "input_video.mp4"

            self.s3_client.download_file(bucket_name, media_key, local_video)
            result = self.predictor.predict(local_video)

            if result.is_violent:
                reason = (
                    f"Flagged for violent content "
                    f"(confidence: {result.score * 100:.1f}%, model: {result.arch})"
                )
                payload = {
                    "eventName": EVENT_MODERATION_REJECTED,
                    "mediaEventMap": {
                        "mediaId": media_id,
                        "masterPlaylistKey": "",
                        "bucketName": bucket_name,
                        "status": "REJECTED",
                        "failureReason": reason,
                        "metadata": {"duration": 0.0, "width": 0, "height": 0},
                        "moderationScore": result.score,
                        "moderationLabel": result.label,
                    },
                }
                logger.info(
                    "REJECTED mediaId=%s | score=%.4f | latency=%.1fms",
                    media_id,
                    result.score,
                    result.latency_ms,
                )
            else:
                payload = {
                    "eventName": EVENT_MODERATION_PASSED,
                    "mediaEventMap": {
                        "mediaId": media_id,
                        "masterPlaylistKey": "",
                        "bucketName": bucket_name,
                        "status": "QUEUED",
                        "failureReason": "",
                        "metadata": {"duration": 0.0, "width": 0, "height": 0},
                        "moderationScore": result.score,
                        "moderationLabel": result.label,
                    },
                }
                logger.info(
                    "PASSED mediaId=%s | score=%.4f | latency=%.1fms",
                    media_id,
                    result.score,
                    result.latency_ms,
                )

            self._publish_media_event(channel, settings.media_moderated_routing_key, payload)
            channel.basic_ack(delivery_tag=method.delivery_tag)

        except Exception as exc:
            logger.exception("Moderation failed for mediaId=%s: %s", media_id, exc)
            if media_id:
                try:
                    fail_payload = {
                        "eventName": EVENT_FAILED_MEDIA,
                        "mediaEventMap": {
                            "mediaId": media_id,
                            "masterPlaylistKey": "",
                            "bucketName": bucket_name,
                            "status": "FAILED",
                            "failureReason": f"Moderation error: {exc}",
                            "metadata": {"duration": 0.0, "width": 0, "height": 0},
                            "moderationScore": None,
                            "moderationLabel": None,
                        },
                    }
                    self._publish_media_event(channel, settings.media_failed_routing_key, fail_payload)
                except Exception:
                    logger.exception("Failed to publish FAILED_MEDIA event for mediaId=%s", media_id)
            channel.basic_ack(delivery_tag=method.delivery_tag)
        finally:
            if temp_dir and temp_dir.exists():
                shutil.rmtree(temp_dir, ignore_errors=True)
