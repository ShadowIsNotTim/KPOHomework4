from __future__ import annotations

import importlib.util
import sys
import uuid
from pathlib import Path

from flask import Flask

ROOT = Path(__file__).resolve().parents[1]


def load_module(name: str, relative_path: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative_path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


orders_api_module = load_module("orders_service_api_module", "orders_service/app/api.py")
payments_api_module = load_module("payments_service_api_module", "payments_service/app/api.py")

from common.errors import register_api_error_handlers  # noqa: E402


class FakeOrderService:
    def __init__(self):
        self.calls = []

    def create_order(self, **kwargs):
        self.calls.append(("create_order", kwargs))
        return (
            {
                "id": "11111111-1111-1111-1111-111111111111",
                "user_id": kwargs["user_id"],
                "amount": kwargs["amount"],
                "description": kwargs["description"],
                "status": "NEW",
            },
            201,
        )

    def list_orders(self, user_id):
        self.calls.append(("list_orders", user_id))
        return {"orders": []}

    def get_order(self, *, user_id, order_id):
        self.calls.append(("get_order", user_id, str(order_id)))
        return {
            "id": str(order_id),
            "user_id": user_id,
            "amount": 100,
            "description": "test",
            "status": "NEW",
        }


class FakeAccountService:
    def __init__(self):
        self.calls = []

    def create_account(self, user_id):
        self.calls.append(("create_account", user_id))
        return {"user_id": user_id, "balance": 0}, 201

    def top_up(self, *, user_id, amount, idempotency_key=None):
        self.calls.append(("top_up", user_id, amount, idempotency_key))
        return {"user_id": user_id, "balance": amount}, 200

    def get_balance(self, user_id):
        self.calls.append(("get_balance", user_id))
        return {"user_id": user_id, "balance": 500}


def make_orders_app():
    app = Flask(__name__)
    app.json.ensure_ascii = False
    service = FakeOrderService()
    app.extensions["order_service"] = service
    app.register_blueprint(orders_api_module.bp)
    register_api_error_handlers(app)
    return app, service


def make_payments_app():
    app = Flask(__name__)
    app.json.ensure_ascii = False
    service = FakeAccountService()
    app.extensions["account_service"] = service
    app.register_blueprint(payments_api_module.bp)
    register_api_error_handlers(app)
    return app, service


def test_orders_api_requires_user_id():
    app, _ = make_orders_app()
    response = app.test_client().post(
        "/api/orders",
        json={"amount": 100, "description": "test"},
    )
    assert response.status_code == 400
    assert response.get_json()["error"]["code"] == "validation_error"


def test_orders_api_create_and_list():
    app, service = make_orders_app()
    client = app.test_client()
    response = client.post(
        "/api/orders",
        json={"amount": 59000, "description": "Шоппер"},
        headers={"X-User-Id": "user-9", "Idempotency-Key": "key-9"},
    )
    assert response.status_code == 201
    assert response.get_json()["status"] == "NEW"
    call = service.calls[0]
    assert call[0] == "create_order"
    assert call[1]["user_id"] == "user-9"
    assert call[1]["idempotency_key"] == "key-9"

    listed = client.get("/api/orders", headers={"X-User-Id": "user-9"})
    assert listed.status_code == 200
    assert listed.get_json() == {"orders": []}


def test_orders_api_rejects_invalid_amount_and_uuid():
    app, _ = make_orders_app()
    client = app.test_client()
    bad_amount = client.post(
        "/api/orders",
        json={"amount": 0, "description": "test"},
        headers={"X-User-Id": "user-1"},
    )
    assert bad_amount.status_code == 400
    bad_uuid = client.get("/api/orders/not-a-uuid", headers={"X-User-Id": "user-1"})
    assert bad_uuid.status_code == 400


def test_orders_api_get_order():
    app, _ = make_orders_app()
    order_id = uuid.uuid4()
    response = app.test_client().get(
        f"/api/orders/{order_id}",
        headers={"X-User-Id": "user-1"},
    )
    assert response.status_code == 200
    assert response.get_json()["id"] == str(order_id)


def test_payments_api_accounts_and_balance():
    app, service = make_payments_app()
    client = app.test_client()

    created = client.post("/api/payments/accounts", headers={"X-User-Id": "user-2"})
    assert created.status_code == 201
    assert created.get_json() == {"user_id": "user-2", "balance": 0}

    topped = client.post(
        "/api/payments/accounts/top-up",
        json={"amount": 150000},
        headers={"X-User-Id": "user-2", "Idempotency-Key": "topup-2"},
    )
    assert topped.status_code == 200
    assert service.calls[-1] == ("top_up", "user-2", 150000, "topup-2")

    balance = client.get(
        "/api/payments/accounts/balance",
        headers={"X-User-Id": "user-2"},
    )
    assert balance.status_code == 200
    assert balance.get_json() == {"user_id": "user-2", "balance": 500}


def test_payments_api_validation():
    app, _ = make_payments_app()
    client = app.test_client()
    no_user = client.post("/api/payments/accounts")
    assert no_user.status_code == 400
    bad_amount = client.post(
        "/api/payments/accounts/top-up",
        json={"amount": -10},
        headers={"X-User-Id": "user-2"},
    )
    assert bad_amount.status_code == 400
