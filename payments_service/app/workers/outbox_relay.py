from __future__ import annotations

import logging

from common.db import create_pool
from common.logging_utils import setup_logging
from common.outbox import run_outbox_relay

from ..config import load_config


def main() -> None:
    cfg = load_config()
    setup_logging("payments-outbox-relay", cfg.log_level)
    logger = logging.getLogger(__name__)
    pool = create_pool(cfg.database_url, name="payments-outbox-relay-db")
    logger.info("Starting payments outbox relay")
    run_outbox_relay(
        pool,
        cfg.rabbitmq_url,
        batch_size=cfg.outbox_batch_size,
        poll_interval=cfg.outbox_poll_interval,
        max_attempts=cfg.outbox_max_attempts,
        logger=logger,
    )


if __name__ == "__main__":
    main()
