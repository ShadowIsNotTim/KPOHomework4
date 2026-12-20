#!/usr/bin/env python3
"""Chaos-тест: по очереди роняет каждый контейнер и проверяет восстановление.

Требует запущенный `docker compose up --build -d` и доступный Docker daemon.
Запуск: python3 scripts/chaos_test.py [--base-url http://localhost:8082]

Проверяются все контейнеры приложения и инфраструктуры:
gateway, orders-api, payments-api, orders-outbox-relay,
orders-results-consumer, payments-command-consumer,
payments-inbox-processor, payments-outbox-relay,
orders-db, payments-db, rabbitmq.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

ALL_CONTAINERS = [
    "gateway",
    "orders-api",
    "payments-api",
    "orders-outbox-relay",
    "orders-results-consumer",
    "payments-command-consumer",
    "payments-inbox-processor",
    "payments-outbox-relay",
    "orders-db",
    "payments-db",
    "rabbitmq",
]

HEALTHCHECK_SERVICES = {
    "gateway",
    "orders-api",
    "payments-api",
    "orders-db",
    "payments-db",
    "rabbitmq",
}

BASE_URL = "http://localhost:8082"


def log(message: str) -> None:
    print(f"[chaos] {message}", flush=True)


def compose(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    result = subprocess.run(
        ["docker", "compose", *args],
        cwd=ROOT,
        text=True,
        capture_output=True,
    )
    if check and result.returncode != 0:
        raise RuntimeError(
            f"docker compose {' '.join(args)} failed: "
            f"{result.stderr.strip() or result.stdout.strip()}"
        )
    return result


def container_id(service: str) -> str:
    result = compose("ps", "-q", service)
    cid = result.stdout.strip()
    if not cid:
        raise RuntimeError(f"Container for service '{service}' not found")
    return cid.splitlines()[0]


def inspect_container(service: str) -> tuple[bool, str]:
    cid = container_id(service)
    result = subprocess.run(
        [
            "docker",
            "inspect",
            "--format",
            "{{.State.Running}}|{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}",
            cid,
        ],
        text=True,
        capture_output=True,
    )
    if result.returncode != 0:
        return False, "missing"
    running_raw, _, health = result.stdout.strip().partition("|")
    return running_raw.lower() == "true", health or "none"


def wait_service_ready(service: str, timeout: float = 45.0) -> None:
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            running, health = inspect_container(service)
            last = (running, health)
            if running and health in ("none", "healthy"):
                return
        except RuntimeError as exc:
            last = str(exc)
        time.sleep(0.5)
    raise TimeoutError(f"Service '{service}' is not ready: {last}")


def stop_service(service: str) -> None:
    log(f"stopping {service}")
    compose("stop", service)


def start_service(service: str) -> None:
    log(f"starting {service}")
    compose("start", service)
    wait_service_ready(service)


def request_json(
    method: str,
    path: str,
    *,
    user_id: str | None = None,
    body: dict | None = None,
    headers: dict | None = None,
    timeout: float = 10.0,
) -> tuple[int, object]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request_headers = {}
    if user_id is not None:
        request_headers["X-User-Id"] = user_id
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
        with urllib.request.urlopen(req, timeout=timeout) as response:
            raw = response.read().decode("utf-8")
            return response.status, json.loads(raw) if raw else None
    except urllib.error.HTTPError as error:
        raw = error.read().decode("utf-8")
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            payload = raw
        return error.code, payload
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        return 0, str(error)


def wait_until(predicate, *, timeout: float = 45.0, interval: float = 0.5, description: str):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            value = predicate()
            last = value
            if value:
                return value
        except Exception as exc:  # noqa: BLE001 - важно пережить временную недоступность
            last = exc
        time.sleep(interval)
    raise TimeoutError(f"Timeout waiting for {description}; last={last!r}")


def wait_health(path: str = "/health", timeout: float = 45.0) -> None:
    def healthy() -> bool:
        status, payload = request_json("GET", path, timeout=3.0)
        return status == 200 and isinstance(payload, dict) and payload.get("status") == "ok"

    wait_until(healthy, timeout=timeout, description=f"GET {path} == 200 ok")


def prepare_user(label: str) -> str:
    user_id = f"chaos-{label}-{uuid.uuid4().hex[:8]}"
    status, _ = request_json("POST", "/api/payments/accounts", user_id=user_id)
    assert status in (200, 201), f"create account failed: {status}"
    status, payload = request_json(
        "POST",
        "/api/payments/accounts/top-up",
        user_id=user_id,
        body={"amount": 100000},
        headers={"Idempotency-Key": f"chaos-topup-{uuid.uuid4()}"},
    )
    assert status == 200 and payload["balance"] == 100000, payload
    return user_id


def get_balance(user_id: str) -> int:
    status, payload = request_json("GET", "/api/payments/accounts/balance", user_id=user_id)
    assert status == 200, f"balance request failed: {status} {payload}"
    return payload["balance"]


def create_order(user_id: str, amount: int = 59000, description: str = "Chaos order") -> dict:
    status, payload = request_json(
        "POST",
        "/api/orders",
        user_id=user_id,
        body={"amount": amount, "description": description},
        headers={"Idempotency-Key": f"chaos-order-{uuid.uuid4()}"},
    )
    assert status == 201, f"create order failed: {status} {payload}"
    assert payload["status"] == "NEW", payload
    return payload


def get_order(user_id: str, order_id: str) -> dict | None:
    status, payload = request_json("GET", f"/api/orders/{order_id}", user_id=user_id)
    if status != 200 or not isinstance(payload, dict):
        return None
    return payload


def wait_order_status(user_id: str, order_id: str, expected: str, timeout: float = 45.0) -> dict:
    def done():
        order = get_order(user_id, order_id)
        if order is not None and order["status"] == expected:
            return order
        return None

    return wait_until(
        done,
        timeout=timeout,
        description=f"order {order_id} status {expected}",
    )


def assert_payment_success(user_id: str, order_id: str, *, expected_balance: int = 41000) -> None:
    ordered = wait_order_status(user_id, order_id, "FINISHED")
    assert ordered["status"] == "FINISHED"
    wait_until(
        lambda: get_balance(user_id) == expected_balance,
        timeout=15.0,
        description=f"balance {expected_balance}",
    )


def scenario_gateway_failure() -> None:
    user_id = prepare_user("gateway")
    stop_service("gateway")
    status, _ = request_json("GET", "/health", timeout=3.0)
    assert status == 0, f"gateway should be unreachable, got {status}"
    start_service("gateway")
    wait_health("/health")
    assert get_balance(user_id) == 100000


def scenario_orders_api_failure() -> None:
    user_id = prepare_user("orders-api")
    stop_service("orders-api")
    status, _ = request_json("GET", "/api/orders", user_id=user_id)
    assert status in (500, 502, 503), f"expected upstream error, got {status}"
    status, _ = request_json("GET", "/api/payments/accounts/balance", user_id=user_id)
    assert status == 200, "payments-api must stay available when orders-api is down"
    start_service("orders-api")
    wait_health("/health")
    wait_until(
        lambda: request_json("GET", "/api/orders", user_id=user_id)[0] == 200,
        description="orders API recovery",
    )


def scenario_payments_api_failure() -> None:
    user_id = prepare_user("payments-api")
    stop_service("payments-api")
    status, _ = request_json("GET", "/api/payments/accounts/balance", user_id=user_id)
    assert status in (500, 502, 503), f"expected upstream error, got {status}"
    status, _ = request_json("GET", "/api/orders", user_id=user_id)
    assert status == 200, "orders-api must stay available when payments-api is down"
    start_service("payments-api")
    wait_health("/health")
    wait_until(
        lambda: get_balance(user_id) == 100000,
        description="payments API recovery",
    )


def scenario_orders_outbox_relay_failure() -> None:
    user_id = prepare_user("orders-outbox")
    stop_service("orders-outbox-relay")
    try:
        order = create_order(user_id)
        time.sleep(2.0)
        current = get_order(user_id, order["id"])
        assert current["status"] == "NEW", f"order should stay NEW without relay: {current}"
        assert get_balance(user_id) == 100000
    finally:
        start_service("orders-outbox-relay")
    assert_payment_success(user_id, order["id"])


def scenario_orders_results_consumer_failure() -> None:
    user_id = prepare_user("orders-consumer")
    stop_service("orders-results-consumer")
    try:
        order = create_order(user_id)
        wait_until(
            lambda: get_balance(user_id) == 41000,
            timeout=30.0,
            description="payment debited while consumer is down",
        )
        current = get_order(user_id, order["id"])
        assert current["status"] == "NEW", f"order must remain NEW without consumer: {current}"
    finally:
        start_service("orders-results-consumer")
    assert_payment_success(user_id, order["id"])


def scenario_payments_command_consumer_failure() -> None:
    user_id = prepare_user("payments-consumer")
    stop_service("payments-command-consumer")
    try:
        order = create_order(user_id)
        time.sleep(2.0)
        current = get_order(user_id, order["id"])
        assert current["status"] == "NEW"
        assert get_balance(user_id) == 100000
    finally:
        start_service("payments-command-consumer")
    assert_payment_success(user_id, order["id"])


def scenario_payments_inbox_processor_failure() -> None:
    user_id = prepare_user("inbox-processor")
    stop_service("payments-inbox-processor")
    try:
        order = create_order(user_id)
        time.sleep(2.0)
        current = get_order(user_id, order["id"])
        assert current["status"] == "NEW"
        assert get_balance(user_id) == 100000
    finally:
        start_service("payments-inbox-processor")
    assert_payment_success(user_id, order["id"])


def scenario_payments_outbox_relay_failure() -> None:
    user_id = prepare_user("payments-outbox")
    stop_service("payments-outbox-relay")
    try:
        order = create_order(user_id)
        wait_until(
            lambda: get_balance(user_id) == 41000,
            timeout=30.0,
            description="payment debited while payments relay is down",
        )
        current = get_order(user_id, order["id"])
        assert current["status"] == "NEW"
    finally:
        start_service("payments-outbox-relay")
    assert_payment_success(user_id, order["id"])


def scenario_orders_db_failure() -> None:
    user_id = prepare_user("orders-db")
    stop_service("orders-db")
    status, _ = request_json("GET", "/api/orders", user_id=user_id)
    assert status in (500, 502, 503), f"expected orders API failure, got {status}"
    status, _ = request_json("GET", "/api/payments/accounts/balance", user_id=user_id)
    assert status == 200, "payments must stay available when orders-db is down"
    start_service("orders-db")
    wait_health("/health")
    wait_until(
        lambda: request_json("GET", "/api/orders", user_id=user_id)[0] == 200,
        description="orders DB/API recovery",
    )
    order = create_order(user_id)
    assert_payment_success(user_id, order["id"])


def scenario_payments_db_failure() -> None:
    user_id = prepare_user("payments-db")
    stop_service("payments-db")
    try:
        # Orders API не зависит от payments_db: заказ создаётся и ждёт оплату в outbox/очереди.
        order = create_order(user_id)
        time.sleep(2.0)
        current = get_order(user_id, order["id"])
        assert current["status"] == "NEW"
    finally:
        start_service("payments-db")
    wait_until(
        lambda: request_json(
            "GET", "/api/payments/accounts/balance", user_id=user_id
        )[0] == 200,
        timeout=30.0,
        description="payments API recovery after DB restart",
    )
    assert_payment_success(user_id, order["id"])


def scenario_rabbitmq_failure() -> None:
    user_id = prepare_user("rabbitmq")
    stop_service("rabbitmq")
    try:
        order = create_order(user_id)
        time.sleep(2.0)
        current = get_order(user_id, order["id"])
        assert current["status"] == "NEW"
    finally:
        start_service("rabbitmq")
    assert_payment_success(user_id, order["id"], expected_balance=41000)


def main() -> None:
    global BASE_URL
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default=BASE_URL)
    args = parser.parse_args()
    BASE_URL = args.base_url.rstrip("/")

    log(f"checking Docker Compose stack at {BASE_URL}")
    compose("ps", "--services")
    wait_health("/health")

    tests = [
        ("gateway", scenario_gateway_failure),
        ("orders-api", scenario_orders_api_failure),
        ("payments-api", scenario_payments_api_failure),
        ("orders-outbox-relay", scenario_orders_outbox_relay_failure),
        ("orders-results-consumer", scenario_orders_results_consumer_failure),
        ("payments-command-consumer", scenario_payments_command_consumer_failure),
        ("payments-inbox-processor", scenario_payments_inbox_processor_failure),
        ("payments-outbox-relay", scenario_payments_outbox_relay_failure),
        ("orders-db", scenario_orders_db_failure),
        ("payments-db", scenario_payments_db_failure),
        ("rabbitmq", scenario_rabbitmq_failure),
    ]
    failed = []
    try:
        for name, test in tests:
            try:
                log(f"=== {name}: simulating failure ===")
                test()
                log(f"OK {name}")
            except Exception as exc:  # noqa: BLE001
                log(f"FAILED {name}: {exc}")
                failed.append((name, exc))
                # Возвращаем сервис в строй, чтобы следующие тесты могли продолжиться.
                try:
                    compose("start", name, check=False)
                    wait_service_ready(name, timeout=20.0)
                except Exception:
                    pass
    finally:
        log("ensuring all containers are started")
        compose("start", check=False)

    if failed:
        log("FAILURES:")
        for name, exc in failed:
            log(f"  - {name}: {exc}")
        sys.exit(1)
    log(f"ALL {len(tests)} CONTAINER FAILURE SCENARIOS PASSED")


if __name__ == "__main__":
    main()
