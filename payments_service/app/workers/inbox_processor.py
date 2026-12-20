from __future__ import annotations

import logging
import time

from common.db import create_pool
from common.logging_utils import setup_logging

from ..application.payments import PaymentProcessingService
from ..config import load_config


def main() -> None:
    cfg = load_config()
    setup_logging("payments-inbox-processor", cfg.log_level)
    logger = logging.getLogger(__name__)
    pool = create_pool(cfg.database_url, name="payments-inbox-processor-db")
    service = PaymentProcessingService(pool, max_attempts=cfg.max_inbox_attempts)

    logger.info("Starting payments inbox processor")
    try:
        while True:
            try:
                result = service.process_next()
            except KeyboardInterrupt:
                raise
            except Exception:
                logger.exception("Inbox processor loop failed")
                time.sleep(1.0)
                continue
            if result == "processed":
                continue
            if result == "error":
                time.sleep(1.0)
            else:
                time.sleep(cfg.inbox_poll_interval)
    except KeyboardInterrupt:
        logger.info("Payments inbox processor stopped")


if __name__ == "__main__":
    main()
