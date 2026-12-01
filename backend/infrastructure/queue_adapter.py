"""Durable Job Queue Port & RabbitMQ / In-Memory Adapters (R07, C07, C08, P-02, A-02).

Design guarantees:
- Durable direct exchange (`cv.jobs.exchange`) and durable queue (`cv.jobs`).
- Dead-letter exchange (`cv.jobs.dlx`) and durable dead-letter queue (`cv.jobs.dlq`).
- Persistent message delivery (`delivery_mode=2`) with publisher confirms (`confirm_delivery()`).
- Fair dispatch across multiple worker replicas via `basic_qos(prefetch_count=1)`.
- Manual `basic_ack` ONLY after durable terminal completion; `basic_nack(requeue=True)` on
  transient broker/API failures; `basic_nack(requeue=False)` routes poison messages to DLQ.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from abc import ABC, abstractmethod
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable

import pika
from pika.exceptions import AMQPError

logger = logging.getLogger(__name__)

DEFAULT_EXCHANGE = "cv.jobs.exchange"
DEFAULT_QUEUE = "cv.jobs"
DEFAULT_ROUTING_KEY = "cv.jobs"
DEFAULT_DLX = "cv.jobs.dlx"
DEFAULT_DLQ = "cv.jobs.dlq"
DEFAULT_DLQ_ROUTING_KEY = "cv.jobs.dlq"

# Handler return values controlling manual AMQP acknowledgement
ACK = "ack"
REQUEUE = "requeue"
DLQ = "dlq"

MessageHandler = Callable[[dict[str, Any]], str | bool | None]


class QueueError(RuntimeError):
    """Raised when queue operations fail due to broker connectivity or unconfirmed publishes."""


class PoisonMessageError(ValueError):
    """Raised by a consumer handler for unrecoverable malformed messages that must route to DLQ."""


def _normalize_decision(result: str | bool | None) -> str:
    if result is None or result is True:
        return ACK
    if result is False:
        return REQUEUE
    normalized = str(result).strip().lower()
    if normalized in (ACK, "ok", "done"):
        return ACK
    if normalized in (DLQ, "reject", "dead_letter"):
        return DLQ
    return REQUEUE


class IJobQueue(ABC):
    """Abstract port for durable asynchronous job messaging (R07)."""

    @abstractmethod
    def publish(self, envelope: dict[str, Any], *, routing_key: str | None = None) -> bool:
        """Publish a JSON-serializable event envelope durably (returns True only when confirmed)."""
        ...

    @abstractmethod
    def consume_one(self, handler: MessageHandler) -> bool:
        """Fetch and handle at most one pending message with manual ack/nack. Returns True if a message was processed."""
        ...

    @abstractmethod
    def consume(
        self,
        handler: MessageHandler,
        *,
        poll_interval: float = 1.0,
        on_idle: Callable[[], None] | None = None,
        stop_event: threading.Event | None = None,
    ) -> None:
        """Continuously consume messages with manual ack/nack until stop_event is set."""
        ...

    @abstractmethod
    def health(self) -> dict[str, Any]:
        """Return broker readiness snapshot."""
        ...

    @abstractmethod
    def close(self) -> None:
        """Close underlying broker connection cleanly."""
        ...


class RabbitMQQueueAdapter(IJobQueue):
    """Durable AMQP 0-9-1 RabbitMQ adapter using `pika` with publisher confirms, DLQ, and manual ACK."""

    def __init__(
        self,
        url: str | None = None,
        *,
        exchange_name: str = DEFAULT_EXCHANGE,
        queue_name: str = DEFAULT_QUEUE,
        routing_key: str = DEFAULT_ROUTING_KEY,
        dlx_name: str = DEFAULT_DLX,
        dlq_name: str = DEFAULT_DLQ,
        dlq_routing_key: str = DEFAULT_DLQ_ROUTING_KEY,
        prefetch_count: int = 1,
        heartbeat: int = 30,
        blocked_connection_timeout: int = 30,
    ) -> None:
        self._url = (url or os.getenv("RABBITMQ_URL", "")).strip()
        if not self._url:
            raise ValueError("RABBITMQ_URL is required for RabbitMQQueueAdapter")
        self.exchange_name = exchange_name
        self.queue_name = queue_name
        self.routing_key = routing_key
        self.dlx_name = dlx_name
        self.dlq_name = dlq_name
        self.dlq_routing_key = dlq_routing_key
        self.prefetch_count = max(1, int(prefetch_count))
        self._heartbeat = heartbeat
        self._blocked_connection_timeout = blocked_connection_timeout
        self._connection: pika.BlockingConnection | None = None
        self._channel: pika.adapters.blocking_connection.BlockingChannel | None = None

    def _ensure_channel(self) -> pika.adapters.blocking_connection.BlockingChannel:
        if (
            self._connection is not None
            and self._connection.is_open
            and self._channel is not None
            and self._channel.is_open
        ):
            return self._channel

        self.close()
        params = pika.URLParameters(self._url)
        params.heartbeat = self._heartbeat
        params.blocked_connection_timeout = self._blocked_connection_timeout
        params.socket_timeout = 5.0
        params.stack_timeout = 5.0

        self._connection = pika.BlockingConnection(params)
        channel = self._connection.channel()

        # Dead-letter topology (durable)
        channel.exchange_declare(
            exchange=self.dlx_name,
            exchange_type="direct",
            durable=True,
        )
        channel.queue_declare(queue=self.dlq_name, durable=True)
        channel.queue_bind(
            queue=self.dlq_name,
            exchange=self.dlx_name,
            routing_key=self.dlq_routing_key,
        )

        # Primary durable job exchange & queue bound to DLX
        channel.exchange_declare(
            exchange=self.exchange_name,
            exchange_type="direct",
            durable=True,
        )
        channel.queue_declare(
            queue=self.queue_name,
            durable=True,
            arguments={
                "x-dead-letter-exchange": self.dlx_name,
                "x-dead-letter-routing-key": self.dlq_routing_key,
            },
        )
        channel.queue_bind(
            queue=self.queue_name,
            exchange=self.exchange_name,
            routing_key=self.routing_key,
        )

        # Fair dispatch across worker replicas (P-02, A-02) & publisher confirms (R07)
        channel.basic_qos(prefetch_count=self.prefetch_count)
        channel.confirm_delivery()

        self._channel = channel
        return channel

    def publish(self, envelope: dict[str, Any], *, routing_key: str | None = None) -> bool:
        body = json.dumps(envelope, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        props = pika.BasicProperties(
            delivery_mode=2,  # Persistent across broker restarts
            content_type="application/json",
            content_encoding="utf-8",
        )
        rk = routing_key or self.routing_key
        try:
            channel = self._ensure_channel()
            channel.basic_publish(
                exchange=self.exchange_name,
                routing_key=rk,
                body=body,
                properties=props,
                mandatory=True,
            )
            return True
        except AMQPError as exc:
            logger.warning("RabbitMQ publish failed (%s); resetting connection", type(exc).__name__)
            self.close()
            raise QueueError(f"Broker publish failed: {type(exc).__name__}") from exc

    def _dispatch_delivery(
        self,
        channel: pika.adapters.blocking_connection.BlockingChannel,
        delivery_tag: int,
        body: bytes,
        handler: MessageHandler,
    ) -> None:
        try:
            envelope = json.loads(body.decode("utf-8"))
            if not isinstance(envelope, dict):
                raise PoisonMessageError("Queue envelope must be a JSON object")
        except Exception:
            channel.basic_nack(delivery_tag=delivery_tag, requeue=False)
            return

        try:
            decision = _normalize_decision(handler(envelope))
        except PoisonMessageError:
            channel.basic_nack(delivery_tag=delivery_tag, requeue=False)
            return
        except Exception as exc:
            logger.warning("Worker handler raised %s; nacking with requeue=True", type(exc).__name__)
            channel.basic_nack(delivery_tag=delivery_tag, requeue=True)
            return

        if decision == ACK:
            channel.basic_ack(delivery_tag=delivery_tag)
        elif decision == DLQ:
            channel.basic_nack(delivery_tag=delivery_tag, requeue=False)
        else:
            channel.basic_nack(delivery_tag=delivery_tag, requeue=True)

    def consume_one(self, handler: MessageHandler) -> bool:
        try:
            channel = self._ensure_channel()
            method_frame, _props, body = channel.basic_get(queue=self.queue_name, auto_ack=False)
            if method_frame is None:
                return False
            self._dispatch_delivery(channel, method_frame.delivery_tag, body, handler)
            return True
        except AMQPError as exc:
            logger.warning("RabbitMQ consume_one error (%s); resetting connection", type(exc).__name__)
            self.close()
            raise QueueError(f"Broker consume_one failed: {type(exc).__name__}") from exc

    def consume(
        self,
        handler: MessageHandler,
        *,
        poll_interval: float = 1.0,
        on_idle: Callable[[], None] | None = None,
        stop_event: threading.Event | None = None,
    ) -> None:
        try:
            channel = self._ensure_channel()

            def _callback(ch, method, _properties, body):
                self._dispatch_delivery(ch, method.delivery_tag, body, handler)

            consumer_tag = channel.basic_consume(
                queue=self.queue_name,
                on_message_callback=_callback,
                auto_ack=False,
            )
            try:
                while stop_event is None or not stop_event.is_set():
                    if self._connection is None or not self._connection.is_open:
                        raise QueueError("RabbitMQ connection closed")
                    self._connection.process_data_events(time_limit=max(0.1, float(poll_interval)))
                    if on_idle is not None:
                        on_idle()
            finally:
                if channel.is_open:
                    try:
                        channel.basic_cancel(consumer_tag)
                    except AMQPError:
                        pass
        except AMQPError as exc:
            logger.warning("RabbitMQ consumer loop error (%s); resetting connection", type(exc).__name__)
            self.close()
            raise QueueError(f"Broker consume failed: {type(exc).__name__}") from exc

    def health(self) -> dict[str, Any]:
        try:
            self._ensure_channel()
            return {"status": "available", "provider": "rabbitmq", "queue": self.queue_name}
        except Exception as exc:
            return {"status": "unavailable", "provider": "rabbitmq", "error": type(exc).__name__}

    def close(self) -> None:
        if self._channel is not None:
            try:
                if self._channel.is_open:
                    self._channel.close()
            except Exception:
                pass
            self._channel = None
        if self._connection is not None:
            try:
                if self._connection.is_open:
                    self._connection.close()
            except Exception:
                pass
            self._connection = None


@dataclass
class _StoredMessage:
    envelope: dict[str, Any]
    routing_key: str = DEFAULT_ROUTING_KEY
    delivery_mode: int = 2
    deliveries: int = 0


class InMemoryQueueAdapter(IJobQueue):
    """Deterministic in-memory durable-semantics queue adapter for unit & contract testing."""

    def __init__(self, *, fail_publish: bool = False) -> None:
        self.fail_publish = fail_publish
        self._lock = threading.Lock()
        self._queue: deque[_StoredMessage] = deque()
        self.published: list[dict[str, Any]] = []
        self.acked: list[dict[str, Any]] = []
        self.requeued: list[dict[str, Any]] = []
        self.dlq: list[dict[str, Any]] = []

    @property
    def pending_count(self) -> int:
        with self._lock:
            return len(self._queue)

    def publish(self, envelope: dict[str, Any], *, routing_key: str | None = None) -> bool:
        if self.fail_publish:
            raise QueueError("Simulated broker outage")
        # Round-trip JSON to guarantee serializability & immutability matching RabbitMQ
        cloned = json.loads(json.dumps(envelope, ensure_ascii=False))
        if not isinstance(cloned, dict):
            raise ValueError("Envelope must be a JSON object")
        msg = _StoredMessage(envelope=cloned, routing_key=routing_key or DEFAULT_ROUTING_KEY, delivery_mode=2)
        with self._lock:
            self._queue.append(msg)
            self.published.append(cloned)
        return True

    def consume_one(self, handler: MessageHandler) -> bool:
        with self._lock:
            if not self._queue:
                return False
            msg = self._queue.popleft()
            msg.deliveries += 1

        try:
            decision = _normalize_decision(handler(dict(msg.envelope)))
        except PoisonMessageError:
            with self._lock:
                self.dlq.append(msg.envelope)
            return True
        except Exception:
            with self._lock:
                self.requeued.append(msg.envelope)
                self._queue.append(msg)
            return True

        with self._lock:
            if decision == ACK:
                self.acked.append(msg.envelope)
            elif decision == DLQ:
                self.dlq.append(msg.envelope)
            else:
                self.requeued.append(msg.envelope)
                self._queue.append(msg)
        return True

    def consume(
        self,
        handler: MessageHandler,
        *,
        poll_interval: float = 0.05,
        on_idle: Callable[[], None] | None = None,
        stop_event: threading.Event | None = None,
    ) -> None:
        while stop_event is None or not stop_event.is_set():
            processed = self.consume_one(handler)
            if on_idle is not None:
                on_idle()
            if not processed:
                if stop_event is not None:
                    stop_event.wait(timeout=max(0.01, float(poll_interval)))
                else:
                    time.sleep(max(0.01, float(poll_interval)))

    def health(self) -> dict[str, Any]:
        return {
            "status": "unavailable" if self.fail_publish else "available",
            "provider": "memory",
            "pending": self.pending_count,
            "dlq": len(self.dlq),
        }

    def close(self) -> None:
        return None


def build_job_queue(url: str | None = None) -> IJobQueue | None:
    """Create a RabbitMQQueueAdapter if RABBITMQ_URL is configured, else return None."""
    target = (url if url is not None else os.getenv("RABBITMQ_URL", "")).strip()
    if not target:
        return None
    if target.lower() == "memory://":
        return InMemoryQueueAdapter()
    return RabbitMQQueueAdapter(target)


def _passive_queue_depth(
    connection: pika.BlockingConnection,
    queue_name: str,
) -> tuple[bool, int]:
    """Declare a queue passively and return (broker_reachable, message_count)."""
    channel = None
    try:
        channel = connection.channel()
        frame = channel.queue_declare(queue=queue_name, passive=True)
        count = int(getattr(frame.method, "message_count", 0) or 0)
        return True, count
    except pika.exceptions.ChannelClosedByBroker as exc:
        if getattr(exc, "reply_code", None) == 404:
            return True, 0
        return False, 0
    except Exception:
        return False, 0
    finally:
        if channel is not None:
            try:
                if channel.is_open:
                    channel.close()
            except Exception:
                pass


def inspect_rabbitmq_status(
    url: str | None = None,
    *,
    dlq_name: str = DEFAULT_DLQ,
    queue_name: str = DEFAULT_QUEUE,
    timeout: float = 1.5,
) -> dict[str, Any]:
    """Passively inspect RabbitMQ availability and queue/DLQ depths with bounded timeout."""
    target = (url if url is not None else os.getenv("RABBITMQ_URL", "")).strip()
    if not target:
        return {"status": "unavailable", "dlq_depth": 0, "queue_depth": 0}

    bounded_timeout = max(0.1, float(timeout))
    connection: pika.BlockingConnection | None = None
    try:
        params = pika.URLParameters(target)
        params.socket_timeout = bounded_timeout
        params.stack_timeout = bounded_timeout
        params.blocked_connection_timeout = bounded_timeout
        params.connection_attempts = 1
        params.retry_delay = 0
        connection = pika.BlockingConnection(params)

        ok_q, queue_depth = _passive_queue_depth(connection, queue_name)
        if not ok_q:
            return {"status": "unavailable", "dlq_depth": 0, "queue_depth": 0}
        ok_dlq, dlq_depth = _passive_queue_depth(connection, dlq_name)
        if not ok_dlq:
            return {"status": "unavailable", "dlq_depth": 0, "queue_depth": 0}
        return {
            "status": "available",
            "dlq_depth": dlq_depth,
            "queue_depth": queue_depth,
        }
    except Exception:
        return {"status": "unavailable", "dlq_depth": 0, "queue_depth": 0}
    finally:
        if connection is not None:
            try:
                if connection.is_open:
                    connection.close()
            except Exception:
                pass
