from __future__ import annotations

import json
import logging
import signal
import time

from common.rabbit import JsonPublisher
from common.timeutils import isoformat_utc

DEFAULT_OUTBOX_MAX_ATTEMPTS = 5


def build_envelope(row: dict) -> dict:
    payload = row["payload"]
    if isinstance(payload, str):
        payload = json.loads(payload)
    return {
        "message_id": str(row["event_id"]),
        "event_type": row["event_type"],
        "schema_version": 1,
        "occurred_at": isoformat_utc(row["created_at"]),
        "correlation_id": row.get("correlation_id"),
        "payload": payload,
    }


def select_pending_batch(
    pool,
    *,
    batch_size: int = 20,
    max_attempts: int = DEFAULT_OUTBOX_MAX_ATTEMPTS,
) -> list[dict]:
    """Короткая транзакция: выбрать пачку и сразу отпустить блокировки."""
    with pool.connection() as conn:
        with conn.transaction():
            cur = conn.cursor()
            cur.execute(
                """
                SELECT id, event_id, aggregate_id, event_type, routing_key,
                       payload, correlation_id, created_at, attempts
                FROM outbox
                WHERE status = 'PENDING' AND attempts < %s
                ORDER BY created_at, id
                LIMIT %s
                FOR UPDATE SKIP LOCKED
                """,
                (max_attempts, batch_size),
            )
            rows = cur.fetchall()
    return rows


def apply_publish_results(
    pool,
    *,
    published_ids: list[int],
    failures: list[tuple[int, str]],
) -> None:
    """Короткая транзакция: зафиксировать результаты публикации."""
    if not published_ids and not failures:
        return
    with pool.connection() as conn:
        with conn.transaction():
            cur = conn.cursor()
            for row_id in published_ids:
                cur.execute(
                    """
                    UPDATE outbox
                    SET status = 'PUBLISHED',
                        published_at = now(),
                        attempts = attempts + 1,
                        last_error = NULL
                    WHERE id = %s
                    """,
                    (row_id,),
                )
            for row_id, error in failures:
                cur.execute(
                    """
                    UPDATE outbox
                    SET attempts = attempts + 1,
                        last_error = %s
                    WHERE id = %s
                    """,
                    (error[:1000], row_id),
                )


def publish_pending_batch(
    pool,
    publisher,
    *,
    batch_size: int = 20,
    max_attempts: int = DEFAULT_OUTBOX_MAX_ATTEMPTS,
    logger: logging.Logger | None = None,
) -> tuple[int, int]:
    """Публикует пачку outbox-событий вне DB-транзакции.

    Возвращает (published_count, failed_count).
    Ошибка одного события не блокирует остальные события пачки.
    Если после ошибки не удалось переподключиться к брокеру, оставшиеся
    записи не трогаем — их attempts не увеличиваются.
    """
    logger = logger or logging.getLogger(__name__)
    rows = select_pending_batch(
        pool,
        batch_size=batch_size,
        max_attempts=max_attempts,
    )
    if not rows:
        return 0, 0

    published_ids: list[int] = []
    failures: list[tuple[int, str]] = []

    for index, row in enumerate(rows):
        try:
            publisher.publish(row["routing_key"], build_envelope(row))
        except Exception as exc:
            error_text = f"{type(exc).__name__}: {exc}"
            logger.exception(
                "Failed to publish outbox message",
                extra={
                    "message_id": str(row["event_id"]),
                    "event_type": row["event_type"],
                },
            )
            failures.append((row["id"], error_text))
            attempts_after = int(row.get("attempts", 0)) + 1
            if attempts_after >= max_attempts:
                logger.error(
                    "Outbox message quarantined after max attempts",
                    extra={
                        "message_id": str(row["event_id"]),
                        "event_type": row["event_type"],
                        "attempt": attempts_after,
                    },
                )
            publisher.close()

            if index + 1 < len(rows):
                try:
                    publisher.ensure()
                except Exception:
                    logger.exception(
                        "RabbitMQ reconnect failed, leaving remaining outbox batch untouched"
                    )
                    break
            continue

        published_ids.append(row["id"])
        logger.info(
            "Outbox event published",
            extra={
                "message_id": str(row["event_id"]),
                "event_type": row["event_type"],
            },
        )

    apply_publish_results(
        pool,
        published_ids=published_ids,
        failures=failures,
    )
    return len(published_ids), len(failures)


def run_outbox_relay(
    pool,
    rabbitmq_url: str,
    *,
    batch_size: int = 20,
    poll_interval: float = 0.5,
    max_attempts: int = DEFAULT_OUTBOX_MAX_ATTEMPTS,
    logger: logging.Logger | None = None,
) -> None:
    logger = logger or logging.getLogger(__name__)
    publisher = JsonPublisher(rabbitmq_url)

    def _handle_sigterm(signum, frame):
        raise KeyboardInterrupt

    try:
        signal.signal(signal.SIGTERM, _handle_sigterm)
    except ValueError:
        pass

    try:
        while True:
            try:
                publisher.ensure()
            except Exception:
                logger.exception("RabbitMQ connection failed in outbox relay")
                time.sleep(max(poll_interval, 1.0))
                continue

            failed_count = 0
            published_count = 0
            try:
                published_count, failed_count = publish_pending_batch(
                    pool,
                    publisher,
                    batch_size=batch_size,
                    max_attempts=max_attempts,
                    logger=logger,
                )
            except KeyboardInterrupt:
                raise
            except Exception:
                logger.exception("Outbox relay iteration failed")
                publisher.close()
                failed_count = 1

            if failed_count > 0:
                time.sleep(max(poll_interval, 1.0))
            elif published_count == 0:
                time.sleep(poll_interval)
    except KeyboardInterrupt:
        logger.info("Outbox relay stopped")
    finally:
        publisher.close()
