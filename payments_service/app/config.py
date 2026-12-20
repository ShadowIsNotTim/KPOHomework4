from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Config:
    database_url: str
    rabbitmq_url: str
    log_level: str = "INFO"
    outbox_batch_size: int = 20
    outbox_poll_interval: float = 0.5
    outbox_max_attempts: int = 5
    inbox_poll_interval: float = 0.2
    max_inbox_attempts: int = 5
    payment_commands_prefetch: int = 5
    message_max_attempts: int = 5
    message_retry_base_delay: float = 1.0


def load_config() -> Config:
    return Config(
        database_url=os.environ.get(
            "DATABASE_URL",
            "postgresql://vymmarket:vymmarket@payments-db:5432/payments",
        ),
        rabbitmq_url=os.environ.get(
            "RABBITMQ_URL",
            "amqp://vymmarket:vymmarket@rabbitmq:5672/%2F",
        ),
        log_level=os.environ.get("LOG_LEVEL", "INFO"),
        outbox_batch_size=int(os.environ.get("OUTBOX_BATCH_SIZE", "20")),
        outbox_poll_interval=float(os.environ.get("OUTBOX_POLL_INTERVAL", "0.5")),
        outbox_max_attempts=int(os.environ.get("OUTBOX_MAX_ATTEMPTS", "5")),
        inbox_poll_interval=float(os.environ.get("INBOX_POLL_INTERVAL", "0.2")),
        max_inbox_attempts=int(os.environ.get("MAX_INBOX_ATTEMPTS", "5")),
        payment_commands_prefetch=int(os.environ.get("PAYMENT_COMMANDS_PREFETCH", "5")),
        message_max_attempts=int(os.environ.get("MESSAGE_MAX_ATTEMPTS", "5")),
        message_retry_base_delay=float(
            os.environ.get("MESSAGE_RETRY_BASE_DELAY", "1.0")
        ),
    )
