from __future__ import annotations

import json
import logging
import signal
import time
import uuid
from typing import Callable

import pika
from pika.exceptions import UnroutableError, NackError

from common.errors import InvalidMessageError

EXCHANGE_NAME = "vymmarket.events"
DLX_NAME = "vymmarket.dlx"
DLQ_NAME = "vymmarket.dlq"
DLQ_ROUTING_KEY = "dead"

PAYMENT_REQUESTED_ROUTING_KEY = "payment.requested"
PAYMENT_SUCCEEDED_ROUTING_KEY = "payment.succeeded"
PAYMENT_FAILED_ROUTING_KEY = "payment.failed"

PAYMENT_COMMANDS_QUEUE = "payments.payment-commands"
PAYMENT_RESULTS_QUEUE = "orders.payment-results"


def connect_rabbit(url: str) -> pika.BlockingConnection:
    parameters = pika.URLParameters(url)
    parameters.heartbeat = 30
    parameters.blocked_connection_timeout = 10
    return pika.BlockingConnection(parameters)


def declare_topology(channel) -> None:
    channel.exchange_declare(exchange=EXCHANGE_NAME, exchange_type="topic", durable=True)
    channel.exchange_declare(exchange=DLX_NAME, exchange_type="direct", durable=True)
    channel.queue_declare(queue=DLQ_NAME, durable=True)
    channel.queue_bind(queue=DLQ_NAME, exchange=DLX_NAME, routing_key=DLQ_ROUTING_KEY)

    queue_args = {
        "x-dead-letter-exchange": DLX_NAME,
        "x-dead-letter-routing-key": DLQ_ROUTING_KEY,
    }

    channel.queue_declare(queue=PAYMENT_COMMANDS_QUEUE, durable=True, arguments=queue_args)
    channel.queue_bind(
        queue=PAYMENT_COMMANDS_QUEUE,
        exchange=EXCHANGE_NAME,
        routing_key=PAYMENT_REQUESTED_ROUTING_KEY,
    )

    channel.queue_declare(queue=PAYMENT_RESULTS_QUEUE, durable=True, arguments=queue_args)
    channel.queue_bind(
        queue=PAYMENT_RESULTS_QUEUE,
        exchange=EXCHANGE_NAME,
        routing_key=PAYMENT_SUCCEEDED_ROUTING_KEY,
    )
    channel.queue_bind(
        queue=PAYMENT_RESULTS_QUEUE,
        exchange=EXCHANGE_NAME,
        routing_key=PAYMENT_FAILED_ROUTING_KEY,
    )


class JsonPublisher:
    def __init__(self, url: str):
        self.url = url
        self.connection: pika.BlockingConnection | None = None
        self.channel = None

    def connect(self) -> None:
        self.close()
        self.connection = connect_rabbit(self.url)
        self.channel = self.connection.channel()
        declare_topology(self.channel)
        self.channel.confirm_delivery()

    def ensure(self) -> None:
        if (
            self.connection is None
            or self.connection.is_closed
            or self.channel is None
            or self.channel.is_closed
        ):
            self.connect()
            return
        # Поддерживаем heartbeat и обрабатываем служебные кадры, пока relay
        # простаивает между опросами outbox (BlockingConnection сам их не шлёт
        # во время обычного time.sleep).
        try:
            self.connection.process_data_events(time_limit=0)
        except Exception:
            self.close()
            self.connect()

    def publish(self, routing_key: str, envelope: dict) -> None:
        self.ensure()
        body = json.dumps(envelope, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        properties = pika.BasicProperties(
            delivery_mode=2,
            content_type="application/json",
            message_id=str(envelope.get("message_id", "")),
            correlation_id=envelope.get("correlation_id"),
            type=envelope.get("event_type"),
            headers={"schema_version": envelope.get("schema_version", 1)},
        )
        self.channel.basic_publish(
            exchange=EXCHANGE_NAME,
            routing_key=routing_key,
            body=body,
            properties=properties,
            mandatory=True,
        )

    def close(self) -> None:
        try:
            if self.connection is not None and self.connection.is_open:
                self.connection.close()
        except Exception:
            pass
        self.connection = None
        self.channel = None


def parse_envelope(raw: object, expected_event_types: set[str] | None = None) -> dict:
    if not isinstance(raw, dict):
        raise InvalidMessageError("Message must be a JSON object")

    message_id_raw = raw.get("message_id")
    if not isinstance(message_id_raw, str):
        raise InvalidMessageError("message_id must be a string")
    try:
        message_id = uuid.UUID(message_id_raw)
    except ValueError as exc:
        raise InvalidMessageError("message_id must be a UUID") from exc

    event_type = raw.get("event_type")
    if not isinstance(event_type, str) or not event_type:
        raise InvalidMessageError("event_type must be a non-empty string")
    if expected_event_types is not None and event_type not in expected_event_types:
        raise InvalidMessageError(f"Unsupported event_type: {event_type}")

    schema_version = raw.get("schema_version", 1)
    if schema_version != 1:
        raise InvalidMessageError(f"Unsupported schema_version: {schema_version}")

    payload = raw.get("payload")
    if not isinstance(payload, dict):
        raise InvalidMessageError("payload must be a JSON object")

    correlation_id = raw.get("correlation_id")
    if correlation_id is not None and not isinstance(correlation_id, str):
        raise InvalidMessageError("correlation_id must be a string or null")

    return {
        "message_id": message_id,
        "message_id_str": message_id_raw,
        "event_type": event_type,
        "schema_version": schema_version,
        "occurred_at": raw.get("occurred_at"),
        "correlation_id": correlation_id,
        "payload": payload,
    }


DEFAULT_MESSAGE_MAX_ATTEMPTS = 5
DEFAULT_MESSAGE_RETRY_BASE_DELAY = 1.0
MAX_RETRY_DELAY_SECONDS = 30.0


def calculate_retry_delay(attempt: int, base_delay: float) -> float:
    """Экспоненциальная задержка перед повтором (attempt — номер неудачной попытки, с 1)."""
    exponent = max(attempt - 1, 0)
    return min(base_delay * (2 ** exponent), MAX_RETRY_DELAY_SECONDS)


def _build_retry_properties(properties, *, attempt: int, error: Exception) -> pika.BasicProperties:
    headers = dict(getattr(properties, "headers", None) or {})
    headers["x-retry-count"] = attempt
    headers["x-last-error"] = f"{type(error).__name__}: {error}"[:500]
    return pika.BasicProperties(
        content_type=getattr(properties, "content_type", None) or "application/json",
        content_encoding=getattr(properties, "content_encoding", None),
        headers=headers,
        delivery_mode=getattr(properties, "delivery_mode", None) or 2,
        priority=getattr(properties, "priority", None),
        correlation_id=getattr(properties, "correlation_id", None),
        reply_to=getattr(properties, "reply_to", None),
        expiration=getattr(properties, "expiration", None),
        message_id=getattr(properties, "message_id", None),
        timestamp=getattr(properties, "timestamp", None),
        type=getattr(properties, "type", None),
        user_id=getattr(properties, "user_id", None),
        app_id=getattr(properties, "app_id", None),
        cluster_id=getattr(properties, "cluster_id", None),
    )


def dispatch_delivery(
    channel,
    method,
    properties,
    body,
    *,
    handler: Callable,
    logger: logging.Logger,
    queue: str,
    sleep: Callable[[float], None] = time.sleep,
    max_attempts: int = DEFAULT_MESSAGE_MAX_ATTEMPTS,
    retry_base_delay: float = DEFAULT_MESSAGE_RETRY_BASE_DELAY,
) -> None:
    """Разбирает тело AMQP-сообщения и передаёт envelope в handler.

    Ожидает, что handler сам делает ack после успешной обработки.
    Невалидный JSON и ошибки контракта сразу отправляются в DLQ.
    Временные ошибки handler'а повторяются с backoff через перепубликацию
    с заголовком x-retry-count; после max_attempts сообщение уходит в DLQ.
    """
    try:
        envelope = json.loads(body.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        logger.error(
            "Malformed JSON message, sending to DLQ: %s",
            exc,
            extra={"worker": queue},
        )
        channel.basic_nack(delivery_tag=method.delivery_tag, requeue=False)
        return

    try:
        handler(channel, method, properties, envelope)
    except InvalidMessageError as exc:
        logger.error(
            "Invalid message, sending to DLQ: %s",
            exc,
            extra={"worker": queue},
        )
        channel.basic_nack(delivery_tag=method.delivery_tag, requeue=False)
    except Exception as exc:
        headers = getattr(properties, "headers", None) or {}
        try:
            previous_attempts = int(headers.get("x-retry-count", 0) or 0)
        except (TypeError, ValueError):
            previous_attempts = 0
        failed_attempts = previous_attempts + 1

        if failed_attempts >= max_attempts:
            logger.exception(
                "Message handler failed after %s attempts, sending to DLQ",
                failed_attempts,
                extra={"worker": queue, "attempt": failed_attempts},
            )
            channel.basic_nack(delivery_tag=method.delivery_tag, requeue=False)
            return

        delay = calculate_retry_delay(failed_attempts, retry_base_delay)
        logger.exception(
            "Message handler failed (attempt %s/%s), scheduling retry in %.1fs",
            failed_attempts,
            max_attempts,
            delay,
            extra={"worker": queue, "attempt": failed_attempts},
        )
        sleep(delay)

        try:
            retry_properties = _build_retry_properties(
                properties,
                attempt=failed_attempts,
                error=exc,
            )
            exchange = getattr(method, "exchange", "") or ""
            routing_key = getattr(method, "routing_key", "") or queue
            channel.basic_publish(
                exchange=exchange,
                routing_key=routing_key,
                body=body,
                properties=retry_properties,
                mandatory=True,
            )
            channel.basic_ack(delivery_tag=method.delivery_tag)
        except Exception:
            logger.exception(
                "Failed to republish message for retry, requeueing original",
                extra={"worker": queue, "attempt": failed_attempts},
            )
            try:
                channel.basic_nack(delivery_tag=method.delivery_tag, requeue=True)
            except Exception:
                pass


def consume_forever(
    *,
    queue: str,
    url: str,
    handler: Callable,
    prefetch: int = 1,
    logger: logging.Logger | None = None,
    max_attempts: int = DEFAULT_MESSAGE_MAX_ATTEMPTS,
    retry_base_delay: float = DEFAULT_MESSAGE_RETRY_BASE_DELAY,
) -> None:
    logger = logger or logging.getLogger(__name__)

    def _handle_sigterm(signum, frame):
        raise KeyboardInterrupt

    try:
        signal.signal(signal.SIGTERM, _handle_sigterm)
    except ValueError:
        pass

    while True:
        connection = None
        try:
            connection = connect_rabbit(url)
            channel = connection.channel()
            declare_topology(channel)
            channel.basic_qos(prefetch_count=prefetch)

            def _on_message(ch, method, properties, body):
                dispatch_delivery(
                    ch,
                    method,
                    properties,
                    body,
                    handler=handler,
                    logger=logger,
                    queue=queue,
                    max_attempts=max_attempts,
                    retry_base_delay=retry_base_delay,
                )

            channel.basic_consume(queue=queue, on_message_callback=_on_message, auto_ack=False)
            logger.info("Consumer started", extra={"worker": queue})
            channel.start_consuming()
        except KeyboardInterrupt:
            logger.info("Consumer stopped", extra={"worker": queue})
            break
        except Exception:
            logger.exception("Consumer connection error, reconnecting", extra={"worker": queue})
            time.sleep(2)
        finally:
            try:
                if connection is not None and connection.is_open:
                    connection.close()
            except Exception:
                pass
