from __future__ import annotations

import logging
from uuid import UUID

from common.db import create_pool, transaction
from common.errors import InvalidMessageError
from common.http_utils import parse_non_empty_str, parse_positive_int
from common.logging_utils import setup_logging
from common.rabbit import PAYMENT_COMMANDS_QUEUE, consume_forever, parse_envelope

from ..config import load_config
from ..repository import InboxRepository


def validate_payment_command_payload(payload: dict) -> dict:
    order_id_raw = payload.get("order_id")
    try:
        order_id = UUID(str(order_id_raw))
    except (ValueError, TypeError, AttributeError) as exc:
        raise InvalidMessageError("payload.order_id must be a UUID") from exc

    try:
        user_id = parse_non_empty_str(payload.get("user_id"), "user_id", max_len=128)
        amount = parse_positive_int(payload.get("amount"), "amount")
        description = parse_non_empty_str(
            payload.get("description"), "description", max_len=500
        )
    except Exception as exc:
        raise InvalidMessageError(str(exc)) from exc

    return {
        "order_id": str(order_id),
        "user_id": user_id,
        "amount": amount,
        "description": description,
    }


def make_handler(pool, logger: logging.Logger):
    def handle(channel, method, properties, raw_envelope):
        envelope = parse_envelope(raw_envelope, expected_event_types={"payment.requested"})
        payload = validate_payment_command_payload(envelope["payload"])

        with transaction(pool) as conn:
            inserted = InboxRepository(conn).insert_received(
                message_id=envelope["message_id"],
                event_type=envelope["event_type"],
                payload=payload,
                correlation_id=envelope["correlation_id"],
            )

        if inserted:
            logger.info(
                "Payment command stored in inbox",
                extra={
                    "message_id": envelope["message_id_str"],
                    "order_id": payload["order_id"],
                    "correlation_id": envelope["correlation_id"],
                },
            )
        else:
            logger.info(
                "Duplicate payment command skipped",
                extra={
                    "message_id": envelope["message_id_str"],
                    "order_id": payload["order_id"],
                },
            )
        channel.basic_ack(delivery_tag=method.delivery_tag)

    return handle


def main() -> None:
    cfg = load_config()
    setup_logging("payments-command-consumer", cfg.log_level)
    logger = logging.getLogger(__name__)
    pool = create_pool(cfg.database_url, name="payments-command-consumer-db")

    consume_forever(
        queue=PAYMENT_COMMANDS_QUEUE,
        url=cfg.rabbitmq_url,
        handler=make_handler(pool, logger),
        prefetch=cfg.payment_commands_prefetch,
        logger=logger,
        max_attempts=cfg.message_max_attempts,
        retry_base_delay=cfg.message_retry_base_delay,
    )


if __name__ == "__main__":
    main()
