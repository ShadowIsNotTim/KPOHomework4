from __future__ import annotations

import logging
from uuid import UUID

from common.db import create_pool
from common.errors import InvalidMessageError
from common.logging_utils import setup_logging
from common.rabbit import PAYMENT_RESULTS_QUEUE, consume_forever, parse_envelope

from ..application.orders import OrderService
from ..config import load_config


def make_handler(service: OrderService, logger: logging.Logger):
    def handle(channel, method, properties, raw_envelope):
        envelope = parse_envelope(
            raw_envelope,
            expected_event_types={"payment.succeeded", "payment.failed"},
        )
        payload = envelope["payload"]
        order_id_raw = payload.get("order_id")
        try:
            order_id = UUID(str(order_id_raw))
        except (ValueError, TypeError, AttributeError) as exc:
            raise InvalidMessageError("payload.order_id must be a UUID") from exc

        result = service.apply_payment_result(
            order_id=order_id,
            event_type=envelope["event_type"],
        )
        if result == "missing":
            raise InvalidMessageError(f"Order {order_id} not found")

        logger.info(
            "Payment result processed",
            extra={
                "message_id": envelope["message_id_str"],
                "order_id": str(order_id),
                "event_type": envelope["event_type"],
                "correlation_id": envelope["correlation_id"],
            },
        )
        channel.basic_ack(delivery_tag=method.delivery_tag)

    return handle


def main() -> None:
    cfg = load_config()
    setup_logging("orders-results-consumer", cfg.log_level)
    logger = logging.getLogger(__name__)
    pool = create_pool(cfg.database_url, name="orders-results-consumer-db")
    service = OrderService(pool)

    consume_forever(
        queue=PAYMENT_RESULTS_QUEUE,
        url=cfg.rabbitmq_url,
        handler=make_handler(service, logger),
        prefetch=cfg.payment_results_prefetch,
        logger=logger,
        max_attempts=cfg.message_max_attempts,
        retry_base_delay=cfg.message_retry_base_delay,
    )


if __name__ == "__main__":
    main()
