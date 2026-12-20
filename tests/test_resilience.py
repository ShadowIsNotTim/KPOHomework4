from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
import requests

from common.errors import ConflictError, NotFoundError, ValidationError
from tests.helpers import ROOT, import_service_module

GATEWAY_DIR = ROOT / "gateway"
if str(GATEWAY_DIR) not in sys.path:
    sys.path.insert(0, str(GATEWAY_DIR))

from app import create_app  # noqa: E402
from app.config import GatewayConfig  # noqa: E402
import app.clients as gateway_clients  # noqa: E402

payments_logic = import_service_module(
    "loaded_payments_logic", "payments_service", "application.payments"
)
orders_logic = import_service_module(
    "loaded_orders_logic", "orders_service", "application.orders"
)
payments_domain = import_service_module(
    "loaded_payments_domain", "payments_service", "domain.payment"
)


class _FakeGatewayResponse:
    def __init__(self, *, status_code=200, body=b'{"ok": true}', headers=None):
        self.status_code = status_code
        self.content = body
        self.headers = headers or {"Content-Type": "application/json"}


@pytest.fixture()
def gateway_app():
    app = create_app(
        GatewayConfig(
            orders_service_url="http://orders.test:5001",
            payments_service_url="http://payments.test:5002",
            request_timeout=2.0,
            log_level="CRITICAL",
        )
    )
    app.testing = True
    return app


def test_gateway_isolates_orders_api_failure(gateway_app, monkeypatch):
    def fake_request(**kwargs):
        if "orders.test" in kwargs["url"]:
            raise requests.ConnectionError("orders down")
        return _FakeGatewayResponse(body=b'{"user_id": "u", "balance": 1}')

    monkeypatch.setattr(gateway_clients.requests, "request", fake_request)
    client = gateway_app.test_client()
    orders = client.get("/api/orders", headers={"X-User-Id": "u"})
    payments = client.get("/api/payments/accounts/balance", headers={"X-User-Id": "u"})
    assert orders.status_code == 502
    assert orders.get_json()["error"]["code"] == "upstream_unavailable"
    assert payments.status_code == 200


def test_gateway_isolates_payments_api_failure(gateway_app, monkeypatch):
    def fake_request(**kwargs):
        if "payments.test" in kwargs["url"]:
            raise requests.Timeout("payments timeout")
        return _FakeGatewayResponse(body=b'{"orders": []}')

    monkeypatch.setattr(gateway_clients.requests, "request", fake_request)
    client = gateway_app.test_client()
    payments = client.get("/api/payments/accounts/balance", headers={"X-User-Id": "u"})
    orders = client.get("/api/orders", headers={"X-User-Id": "u"})
    assert payments.status_code == 502
    assert payments.get_json()["error"]["code"] == "upstream_unavailable"
    assert orders.status_code == 200
    assert orders.get_json() == {"orders": []}


def test_gateway_forwards_upstream_error_status_and_body(gateway_app, monkeypatch):
    def fake_request(**kwargs):
        return _FakeGatewayResponse(
            status_code=409,
            body=b'{"error": {"code": "conflict", "message": "already exists"}}',
        )

    monkeypatch.setattr(gateway_clients.requests, "request", fake_request)
    response = gateway_app.test_client().post(
        "/api/payments/accounts/top-up",
        json={"amount": 100},
        headers={"X-User-Id": "u"},
    )
    assert response.status_code == 409
    assert response.get_json()["error"]["code"] == "conflict"


def test_gateway_404_json_for_api_and_html_for_page(gateway_app):
    client = gateway_app.test_client()
    api_response = client.get("/api/unknown")
    assert api_response.status_code == 404
    assert api_response.get_json()["error"]["code"] == "not_found"
    page_response = client.get("/missing-page")
    assert page_response.status_code == 404
    assert "ВышМаркет" in page_response.get_data(as_text=True)


class _FakeTx:
    def __init__(self, conn=None):
        self.conn = conn

    def __enter__(self):
        return self.conn

    def __exit__(self, exc_type, exc, tb):
        return False


def _command_payload(order_id, *, user_id="u1", amount=500):
    return {
        "order_id": str(order_id),
        "user_id": user_id,
        "amount": amount,
        "description": "товар",
    }


def _inbox_row(order_id, *, attempts=0, payload=None):
    return {
        "message_id": uuid4(),
        "event_type": "payment.requested",
        "payload": payload if payload is not None else _command_payload(order_id),
        "correlation_id": "corr-1",
        "attempts": attempts,
    }


def _patch_payment_repos(
    monkeypatch,
    *,
    inbox_row=None,
    claim_result=True,
    withdraw_result=None,
    account_exists=True,
    inbox_lookup=None,
    claim_error=None,
):
    calls = {
        "processed": [],
        "attempts": [],
        "failed": [],
        "outbox": [],
        "withdraw": [],
        "ledger": [],
        "mark_result": [],
        "record_attempt": [],
        "claim": [],
    }

    class FakeInboxRepository:
        def __init__(self, conn):
            pass

        def claim_next_received(self):
            return inbox_row

        def mark_processed(self, message_id):
            calls["processed"].append(message_id)

        def get_for_update(self, message_id):
            return inbox_lookup

        def record_attempt(self, message_id, error, attempts):
            calls["record_attempt"].append((message_id, error, attempts))

        def mark_failed(self, message_id, error, attempts):
            calls["failed"].append((message_id, error, attempts))

    class FakePaymentRepository:
        def __init__(self, conn):
            pass

        def claim(self, order_id, user_id, amount):
            calls["claim"].append((order_id, user_id, amount))
            if claim_error is not None:
                raise claim_error
            return claim_result

        def mark_result(self, order_id, status, failure_reason=None):
            calls["mark_result"].append((order_id, status, failure_reason))

    class FakeAccountRepository:
        def __init__(self, conn):
            pass

        def withdraw(self, user_id, amount):
            calls["withdraw"].append((user_id, amount))
            return withdraw_result

        def exists(self, user_id):
            return account_exists

        def add_payment_operation(self, **kwargs):
            calls["ledger"].append(kwargs)

    class FakeOutboxRepository:
        def __init__(self, conn):
            pass

        def add(self, **kwargs):
            calls["outbox"].append(kwargs)
            return uuid4()

    monkeypatch.setattr(payments_logic, "transaction", lambda pool: _FakeTx(object()))
    monkeypatch.setattr(payments_logic, "InboxRepository", FakeInboxRepository)
    monkeypatch.setattr(payments_logic, "PaymentRepository", FakePaymentRepository)
    monkeypatch.setattr(payments_logic, "AccountRepository", FakeAccountRepository)
    monkeypatch.setattr(payments_logic, "OutboxRepository", FakeOutboxRepository)
    return calls


def test_processor_returns_empty_when_no_inbox_rows(monkeypatch):
    _patch_payment_repos(monkeypatch, inbox_row=None)
    service = payments_logic.PaymentProcessingService(object(), max_attempts=3)
    assert service.process_next() == "empty"


def test_processor_skips_duplicate_payment(monkeypatch):
    order_id = uuid4()
    calls = _patch_payment_repos(
        monkeypatch,
        inbox_row=_inbox_row(order_id),
        claim_result=False,
    )
    service = payments_logic.PaymentProcessingService(object(), max_attempts=3)
    assert service.process_next() == "processed"
    assert len(calls["processed"]) == 1
    assert calls["withdraw"] == []
    assert calls["outbox"] == []


def test_processor_success_debits_and_emits_outbox(monkeypatch):
    order_id = uuid4()
    calls = _patch_payment_repos(
        monkeypatch,
        inbox_row=_inbox_row(order_id),
        claim_result=True,
        withdraw_result={"user_id": "u1", "balance": 500},
    )
    service = payments_logic.PaymentProcessingService(object(), max_attempts=3)
    assert service.process_next() == "processed"
    assert calls["withdraw"] == [("u1", 500)]
    assert len(calls["ledger"]) == 1
    assert calls["ledger"][0]["order_id"] == order_id
    assert calls["mark_result"] == [
        (order_id, payments_domain.PaymentStatus.SUCCESS, None)
    ]
    assert len(calls["outbox"]) == 1
    outbox_call = calls["outbox"][0]
    assert outbox_call["event_type"] == "payment.succeeded"
    assert outbox_call["routing_key"] == "payment.succeeded"
    assert outbox_call["payload"]["status"] == "SUCCESS"
    assert len(calls["processed"]) == 1


def test_processor_insufficient_funds_emits_failed(monkeypatch):
    order_id = uuid4()
    calls = _patch_payment_repos(
        monkeypatch,
        inbox_row=_inbox_row(order_id),
        claim_result=True,
        withdraw_result=None,
        account_exists=True,
    )
    service = payments_logic.PaymentProcessingService(object(), max_attempts=3)
    assert service.process_next() == "processed"
    assert calls["mark_result"] == [
        (
            order_id,
            payments_domain.PaymentStatus.FAILED,
            payments_domain.FailureReason.INSUFFICIENT_FUNDS,
        )
    ]
    outbox_call = calls["outbox"][0]
    assert outbox_call["event_type"] == "payment.failed"
    assert outbox_call["payload"]["reason"] == "INSUFFICIENT_FUNDS"


def test_processor_missing_account_emits_account_not_found(monkeypatch):
    order_id = uuid4()
    calls = _patch_payment_repos(
        monkeypatch,
        inbox_row=_inbox_row(order_id),
        claim_result=True,
        withdraw_result=None,
        account_exists=False,
    )
    service = payments_logic.PaymentProcessingService(object(), max_attempts=3)
    assert service.process_next() == "processed"
    assert calls["mark_result"][0][2] == payments_domain.FailureReason.ACCOUNT_NOT_FOUND
    assert calls["outbox"][0]["payload"]["reason"] == "ACCOUNT_NOT_FOUND"


def test_processor_crash_records_failure_and_returns_error(monkeypatch):
    order_id = uuid4()
    row = _inbox_row(order_id)
    _patch_payment_repos(monkeypatch, inbox_row=row, claim_error=RuntimeError("db crash"))
    service = payments_logic.PaymentProcessingService(object(), max_attempts=3)
    recorded = []
    monkeypatch.setattr(
        service,
        "_record_failure",
        lambda message_id, exc: recorded.append((message_id, str(exc))),
    )
    assert service.process_next() == "error"
    assert recorded[0][0] == row["message_id"]
    assert "db crash" in recorded[0][1]


def test_record_failure_increments_attempts_below_limit(monkeypatch):
    message_id = uuid4()
    order_id = uuid4()
    row = _inbox_row(order_id, attempts=0)
    row["message_id"] = message_id
    calls = _patch_payment_repos(monkeypatch, inbox_lookup=row)
    service = payments_logic.PaymentProcessingService(object(), max_attempts=3)
    service._record_failure(message_id, RuntimeError("transient"))
    assert calls["record_attempt"][0][0] == message_id
    assert calls["record_attempt"][0][2] == 1
    assert calls["failed"] == []
    assert calls["outbox"] == []


def test_record_failure_after_max_attempts_cancels_order(monkeypatch):
    message_id = uuid4()
    order_id = uuid4()
    row = _inbox_row(order_id, attempts=2)
    row["message_id"] = message_id
    calls = _patch_payment_repos(monkeypatch, inbox_lookup=row, claim_result=True)
    service = payments_logic.PaymentProcessingService(object(), max_attempts=3)
    service._record_failure(message_id, RuntimeError("permanent"))
    assert calls["failed"][0][0] == message_id
    assert calls["failed"][0][2] == 3
    assert calls["mark_result"] == [
        (
            order_id,
            payments_domain.PaymentStatus.FAILED,
            payments_domain.FailureReason.INTERNAL_ERROR,
        )
    ]
    outbox_call = calls["outbox"][0]
    assert outbox_call["event_type"] == "payment.failed"
    assert outbox_call["payload"]["reason"] == "INTERNAL_ERROR"


def test_record_failure_handles_invalid_payload_and_missing_row(monkeypatch):
    message_id = uuid4()
    row = _inbox_row(uuid4(), attempts=3, payload={"bad": "payload"})
    row["message_id"] = message_id
    calls = _patch_payment_repos(monkeypatch, inbox_lookup=row)
    service = payments_logic.PaymentProcessingService(object(), max_attempts=3)
    service._record_failure(message_id, RuntimeError("bad payload"))
    assert len(calls["failed"]) == 1
    assert calls["outbox"] == []

    calls2 = _patch_payment_repos(monkeypatch, inbox_lookup=None)
    service._record_failure(uuid4(), RuntimeError("gone"))
    assert calls2["failed"] == []
    assert calls2["record_attempt"] == []


def test_record_failure_swallows_db_error(monkeypatch):
    monkeypatch.setattr(
        payments_logic,
        "transaction",
        lambda pool: (_ for _ in ()).throw(RuntimeError("db down")),
    )
    service = payments_logic.PaymentProcessingService(object(), max_attempts=3)
    service._record_failure(uuid4(), RuntimeError("x"))


def _patch_order_service_repos(
    monkeypatch,
    *,
    apply_result=0,
    existing_order="terminal",
    idem_claim=True,
    idem_get=None,
):
    calls = {
        "created": [],
        "outbox": [],
        "stored": [],
        "apply": [],
        "list": [],
    }

    class FakeOrderRepository:
        def __init__(self, conn):
            pass

        def create(self, order):
            calls["created"].append(order)
            return order

        def list_by_user(self, user_id):
            calls["list"].append(user_id)
            return []

        def get_for_user(self, order_id, user_id):
            return None

        def get_by_id(self, order_id):
            if existing_order == "missing":
                return None
            return SimpleNamespace(status=SimpleNamespace(value=existing_order))

        def apply_payment_result(self, order_id, new_status):
            calls["apply"].append((order_id, new_status))
            return apply_result

    class FakeOutboxRepository:
        def __init__(self, conn):
            pass

        def add(self, **kwargs):
            calls["outbox"].append(kwargs)
            return uuid4()

    class FakeIdempotencyRepository:
        def __init__(self, conn):
            pass

        def claim(self, user_id, key, request_hash):
            return idem_claim

        def get(self, user_id, key):
            return idem_get

        def store_response(self, user_id, key, status_code, body):
            calls["stored"].append((user_id, key, status_code, body))

    monkeypatch.setattr(orders_logic, "transaction", lambda pool: _FakeTx(object()))
    monkeypatch.setattr(orders_logic, "OrderRepository", FakeOrderRepository)
    monkeypatch.setattr(orders_logic, "OutboxRepository", FakeOutboxRepository)
    monkeypatch.setattr(orders_logic, "IdempotencyRepository", FakeIdempotencyRepository)
    return calls


def test_order_service_creates_order_and_outbox_in_one_transaction(monkeypatch):
    calls = _patch_order_service_repos(monkeypatch)
    service = orders_logic.OrderService(object())
    body, status = service.create_order(
        user_id="u1",
        amount=59000,
        description="Шоппер",
        correlation_id="corr-1",
        idempotency_key="key-1",
    )
    assert status == 201
    assert body["status"] == "NEW"
    assert len(calls["created"]) == 1
    assert len(calls["outbox"]) == 1
    assert calls["outbox"][0]["event_type"] == "payment.requested"
    assert calls["outbox"][0]["payload"]["order_id"] == body["id"]
    assert calls["stored"][0][2] == 201


def test_order_service_idempotent_replay_returns_saved_response(monkeypatch):
    user_id = "u1"
    description = "Шоппер"
    amount = 59000
    request_hash = orders_logic._create_order_request_hash(user_id, amount, description)
    saved = {"id": str(uuid4()), "user_id": user_id, "amount": amount, "description": description, "status": "NEW"}
    calls = _patch_order_service_repos(
        monkeypatch,
        idem_claim=False,
        idem_get={
            "request_hash": request_hash,
            "response_status": 201,
            "response_body": saved,
        },
    )
    service = orders_logic.OrderService(object())
    body, status = service.create_order(
        user_id=user_id,
        amount=amount,
        description=description,
        correlation_id="corr",
        idempotency_key="same-key",
    )
    assert (body, status) == (saved, 201)
    assert calls["created"] == []
    assert calls["outbox"] == []


def test_order_service_idempotency_conflict(monkeypatch):
    calls = _patch_order_service_repos(
        monkeypatch,
        idem_claim=False,
        idem_get={
            "request_hash": "other-hash",
            "response_status": 201,
            "response_body": {},
        },
    )
    service = orders_logic.OrderService(object())
    with pytest.raises(ConflictError):
        service.create_order(
            user_id="u1",
            amount=100,
            description="x",
            correlation_id="c",
            idempotency_key="same-key",
        )
    assert calls["created"] == []

    _patch_order_service_repos(monkeypatch, idem_claim=False, idem_get=None)
    with pytest.raises(ConflictError):
        service.create_order(
            user_id="u1",
            amount=100,
            description="x",
            correlation_id="c",
            idempotency_key="same-key",
        )


def test_order_service_apply_payment_result_variants(monkeypatch):
    order_id = uuid4()
    calls = _patch_order_service_repos(monkeypatch, apply_result=1)
    service = orders_logic.OrderService(object())
    assert service.apply_payment_result(order_id=order_id, event_type="payment.succeeded") == "updated"
    assert calls["apply"][0][1].value == "FINISHED"

    _patch_order_service_repos(monkeypatch, apply_result=0, existing_order="FINISHED")
    assert service.apply_payment_result(order_id=order_id, event_type="payment.succeeded") == "noop"

    _patch_order_service_repos(monkeypatch, apply_result=0, existing_order="missing")
    assert service.apply_payment_result(order_id=order_id, event_type="payment.failed") == "missing"

    with pytest.raises(ValidationError):
        service.apply_payment_result(order_id=order_id, event_type="payment.unknown")


def _patch_account_repos(monkeypatch, *, created=True, account_row=None, topup_row=None, idem_claim=True, idem_get=None):
    calls = {"ops": [], "stored": []}

    class FakeAccountRepository:
        def __init__(self, conn):
            pass

        def create_if_absent(self, user_id):
            row = account_row or {"user_id": user_id, "balance": 0}
            return row, created

        def get(self, user_id):
            return account_row

        def top_up(self, user_id, amount):
            return topup_row

        def exists(self, user_id):
            return True

        def withdraw(self, user_id, amount):
            return None

        def add_payment_operation(self, **kwargs):
            calls["ops"].append(kwargs)

    class FakeIdempotencyRepository:
        def __init__(self, conn):
            pass

        def claim(self, user_id, key, request_hash):
            return idem_claim

        def get(self, user_id, key):
            return idem_get

        def store_response(self, user_id, key, status_code, body):
            calls["stored"].append((user_id, key, status_code, body))

    monkeypatch.setattr(payments_logic, "transaction", lambda pool: _FakeTx(object()))
    monkeypatch.setattr(payments_logic, "AccountRepository", FakeAccountRepository)
    monkeypatch.setattr(payments_logic, "IdempotencyRepository", FakeIdempotencyRepository)
    return calls


def test_account_service_create_get_and_missing(monkeypatch):
    _patch_account_repos(monkeypatch, created=True)
    service = payments_logic.AccountService(object())
    body, status = service.create_account("u1")
    assert status == 201 and body == {"user_id": "u1", "balance": 0}

    _patch_account_repos(monkeypatch, created=False, account_row={"user_id": "u1", "balance": 50})
    body, status = service.create_account("u1")
    assert status == 200 and body["balance"] == 50
    assert service.get_balance("u1")["balance"] == 50

    _patch_account_repos(monkeypatch, account_row=None)
    with pytest.raises(NotFoundError):
        service.get_balance("missing")


def test_account_service_top_up_and_idempotency(monkeypatch):
    calls = _patch_account_repos(
        monkeypatch,
        topup_row={"user_id": "u1", "balance": 1000},
    )
    service = payments_logic.AccountService(object())
    body, status = service.top_up(user_id="u1", amount=1000, idempotency_key="key-1")
    assert (body, status) == ({"user_id": "u1", "balance": 1000}, 200)
    assert calls["stored"][0][2] == 200

    _patch_account_repos(monkeypatch, topup_row=None)
    with pytest.raises(NotFoundError):
        service.top_up(user_id="missing", amount=1000)

    request_hash = payments_logic._top_up_request_hash("u1", 1000)
    saved = {"user_id": "u1", "balance": 9000}
    _patch_account_repos(
        monkeypatch,
        idem_claim=False,
        idem_get={
            "request_hash": request_hash,
            "response_status": 200,
            "response_body": saved,
        },
    )
    body, status = service.top_up(user_id="u1", amount=1000, idempotency_key="old-key")
    assert (body, status) == (saved, 200)

    _patch_account_repos(
        monkeypatch,
        idem_claim=False,
        idem_get={
            "request_hash": "different",
            "response_status": 200,
            "response_body": saved,
        },
    )
    with pytest.raises(ConflictError):
        service.top_up(user_id="u1", amount=1000, idempotency_key="old-key")
