#!/usr/bin/env python3
"""Сквозной сценарий через API Gateway.

Запуск: python3 scripts/e2e.py [base_url]
По умолчанию base_url = http://localhost:8082.
"""
from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request
import uuid


BASE_URL = (sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8082").rstrip("/")
USER_ID = f"e2e-user-{uuid.uuid4().hex[:8]}"


def request(method: str, path: str, body: dict | None = None, headers: dict | None = None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request_headers = {"X-User-Id": USER_ID}
    if body is not None:
        request_headers["Content-Type"] = "application/json"
    if headers:
        request_headers.update(headers)
    req = urllib.request.Request(
        BASE_URL + path,
        data=data,
        headers=request_headers,
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as response:
            raw = response.read().decode("utf-8")
            return response.status, json.loads(raw) if raw else None
    except urllib.error.HTTPError as error:
        raw = error.read().decode("utf-8")
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            payload = raw
        return error.code, payload


def wait_order(order_id: str, timeout: float = 20.0) -> dict:
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        status, order = request("GET", f"/api/orders/{order_id}")
        if status == 200:
            last = order
            if order["status"] in ("FINISHED", "CANCELLED"):
                return order
        time.sleep(0.5)
    raise RuntimeError(f"Order {order_id} did not reach terminal status: {last}")


def main() -> None:
    print("1. Health:", request("GET", "/health"))
    print("2. Create account:", request("POST", "/api/payments/accounts"))
    print("3. Create account again (idempotent):", request("POST", "/api/payments/accounts"))

    topup_key = f"e2e-topup-{uuid.uuid4()}"
    print(
        "4. Top up 1000.00 RUB (100000 kopecks):",
        request(
            "POST",
            "/api/payments/accounts/top-up",
            {"amount": 100000},
            {"Idempotency-Key": topup_key},
        ),
    )
    print(
        "5. Repeat top-up with same Idempotency-Key:",
        request(
            "POST",
            "/api/payments/accounts/top-up",
            {"amount": 100000},
            {"Idempotency-Key": topup_key},
        ),
    )
    print("6. Balance:", request("GET", "/api/payments/accounts/balance"))

    order_key = f"e2e-order-{uuid.uuid4()}"
    status, order = request(
        "POST",
        "/api/orders",
        {"amount": 59000, "description": "Шоппер «ВышМаркет»"},
        {"Idempotency-Key": order_key},
    )
    print("7. Create order:", status, order)
    assert status == 201 and order["status"] == "NEW"
    status_dup, order_dup = request(
        "POST",
        "/api/orders",
        {"amount": 59000, "description": "Шоппер «ВышМаркет»"},
        {"Idempotency-Key": order_key},
    )
    assert status_dup == 201 and order_dup["id"] == order["id"]
    print("8. Repeat order with same Idempotency-Key: same order id")

    paid = wait_order(order["id"])
    print("9. Order after payment:", paid)
    assert paid["status"] == "FINISHED"

    print("10. Balance after payment:", request("GET", "/api/payments/accounts/balance"))

    status, failed_order = request(
        "POST",
        "/api/orders",
        {"amount": 999999999, "description": "Слишком дорогой заказ"},
    )
    print("11. Create expensive order:", status, failed_order)
    cancelled = wait_order(failed_order["id"])
    print("12. Order after failed payment:", cancelled)
    assert cancelled["status"] == "CANCELLED"

    status, orders = request("GET", "/api/orders")
    print("13. Orders list:", status, len(orders["orders"]), "orders")
    assert status == 200 and len(orders["orders"]) >= 2
    print("E2E OK")


if __name__ == "__main__":
    main()
