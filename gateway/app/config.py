from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class GatewayConfig:
    orders_service_url: str
    payments_service_url: str
    request_timeout: float = 10.0
    log_level: str = "INFO"


def load_config() -> GatewayConfig:
    return GatewayConfig(
        orders_service_url=os.environ.get("ORDERS_SERVICE_URL", "http://orders-api:5001"),
        payments_service_url=os.environ.get(
            "PAYMENTS_SERVICE_URL", "http://payments-api:5002"
        ),
        request_timeout=float(os.environ.get("REQUEST_TIMEOUT", "10")),
        log_level=os.environ.get("LOG_LEVEL", "INFO"),
    )
