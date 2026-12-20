from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest

from common.errors import InvalidMessageError
from tests.helpers import import_service_module

command_module = import_service_module(
    "loaded_payments_workers", "payments_service", "workers.command_consumer"
)
result_module = import_service_module(
    "loaded_orders_workers", "orders_service", "workers.result_consumer"
)


class _RecordingLogger:
    def __init__(self):
        self.infos = []
        self.errors = []
        self.exceptions = []

    def info(self, message, *args, **kwargs):
        self.infos.append((message, args, kwargs))

    def error(self, message, *args, **kwargs):
        self.errors.append((message, args, kwargs))

    def exception(self, message, *args, **kwargs):
        self.exceptions.append((message, args, kwargs))


class _FakeChannel:
    def __init__(self):
        self.acks = []

    def basic_ack(self, delivery_tag):
        self.acks.append(delivery_tag)


class _FakeTx:
    def __init__(self, conn=None, error=None):
        self.conn = conn
        self.error = error

    def __enter__(self):
        if self.error is not None:
            raise self.error
        return self.conn

    def __exit__(self, exc_type, exc, tb):
        return False


class _FakeService:
    def __init__(self, result="updated"):
        self.result = result
        self.calls = []

    def apply_payment_result(self, *, order_id, event_type):
        self.calls.append((order_id, event_type))
        return self.result


def _command_envelope(*, user_id="user-1", amount=59000, description="Шоппер"):
    return {
        "message_id": str(uuid4()),
        "event_type": "payment.requested",
        "schema_version": 1,
        "correlation_id": "corr-1",
        "payload": {
            "order_id": str(uuid4()),
            "user_id": user_id,
            "amount": amount,
            "description": description,
        },
    }


def _result_envelope(event_type="payment.succeeded", *, order_id=None):
    return {
        "message_id": str(uuid4()),
        "event_type": event_type,
        "schema_version": 1,
        "correlation_id": "corr-2",
        "payload": {"order_id": str(order_id or uuid4())},
    }


def test_validate_payment_command_payload_normalizes():
    raw = {
        "order_id": str(uuid4()),
        "user_id": "  user-1 ",
        "amount": 100,
        "description": "  товар ",
    }
    validated = command_module.validate_payment_command_payload(raw)
    assert validated["user_id"] == "user-1"
    assert validated["description"] == "товар"
    assert validated["amount"] == 100


@pytest.mark.parametrize(
    "payload",
    [
        {"user_id": "u", "amount": 1, "description": "d"},
        {"order_id": "bad-uuid", "user_id": "u", "amount": 1, "description": "d"},
        {"order_id": str(uuid4()), "user_id": "", "amount": 1, "description": "d"},
        {"order_id": str(uuid4()), "user_id": "u", "amount": 0, "description": "d"},
        {"order_id": str(uuid4()), "user_id": "u", "amount": True, "description": "d"},
        {"order_id": str(uuid4()), "user_id": "u", "amount": 1, "description": ""},
    ],
)
def test_validate_payment_command_payload_rejects_bad_data(payload):
    with pytest.raises(InvalidMessageError):
        command_module.validate_payment_command_payload(payload)


def test_command_consumer_stores_message_and_acks(monkeypatch):
    inserted = []

    class FakeInboxRepository:
        def __init__(self, conn):
            pass

        def insert_received(self, **kwargs):
            inserted.append(kwargs)
            return True

    monkeypatch.setattr(command_module, "InboxRepository", FakeInboxRepository)
    monkeypatch.setattr(command_module, "transaction", lambda pool: _FakeTx(conn=object()))
    logger = _RecordingLogger()
    handler = command_module.make_handler(object(), logger)
    channel = _FakeChannel()
    method = SimpleNamespace(delivery_tag=11)
    envelope = _command_envelope()

    handler(channel, method, None, envelope)

    assert channel.acks == [11]
    assert len(inserted) == 1
    assert str(inserted[0]["message_id"]) == envelope["message_id"]
    assert inserted[0]["payload"]["order_id"] == envelope["payload"]["order_id"]
    assert inserted[0]["correlation_id"] == "corr-1"
    assert logger.infos[0][0] == "Payment command stored in inbox"


def test_command_consumer_acknowledges_duplicate_without_failing(monkeypatch):
    class FakeInboxRepository:
        def __init__(self, conn):
            pass

        def insert_received(self, **kwargs):
            return False

    monkeypatch.setattr(command_module, "InboxRepository", FakeInboxRepository)
    monkeypatch.setattr(command_module, "transaction", lambda pool: _FakeTx(conn=object()))
    logger = _RecordingLogger()
    handler = command_module.make_handler(object(), logger)
    channel = _FakeChannel()
    method = SimpleNamespace(delivery_tag=12)

    handler(channel, method, None, _command_envelope())

    assert channel.acks == [12]
    assert logger.infos[0][0] == "Duplicate payment command skipped"


def test_command_consumer_rejects_invalid_envelope_without_ack(monkeypatch):
    monkeypatch.setattr(command_module, "transaction", lambda pool: _FakeTx(conn=object()))
    handler = command_module.make_handler(object(), _RecordingLogger())
    channel = _FakeChannel()
    method = SimpleNamespace(delivery_tag=13)

    with pytest.raises(InvalidMessageError):
        handler(channel, method, None, {"message_id": "bad"})
    assert channel.acks == []


def test_command_consumer_propagates_db_error_for_requeue(monkeypatch):
    monkeypatch.setattr(
        command_module,
        "transaction",
        lambda pool: _FakeTx(error=RuntimeError("db unavailable")),
    )
    handler = command_module.make_handler(object(), _RecordingLogger())
    channel = _FakeChannel()
    method = SimpleNamespace(delivery_tag=14)

    with pytest.raises(RuntimeError):
        handler(channel, method, None, _command_envelope())
    assert channel.acks == []


def test_result_consumer_applies_success_and_acks():
    service = _FakeService(result="updated")
    logger = _RecordingLogger()
    handler = result_module.make_handler(service, logger)
    channel = _FakeChannel()
    method = SimpleNamespace(delivery_tag=21)
    envelope = _result_envelope("payment.succeeded")

    handler(channel, method, None, envelope)

    assert channel.acks == [21]
    assert len(service.calls) == 1
    assert str(service.calls[0][0]) == envelope["payload"]["order_id"]
    assert service.calls[0][1] == "payment.succeeded"
    assert logger.infos[0][0] == "Payment result processed"


def test_result_consumer_applies_failed_event():
    service = _FakeService(result="updated")
    handler = result_module.make_handler(service, _RecordingLogger())
    channel = _FakeChannel()
    method = SimpleNamespace(delivery_tag=22)
    envelope = _result_envelope("payment.failed")

    handler(channel, method, None, envelope)
    assert channel.acks == [22]
    assert service.calls[0][1] == "payment.failed"


def test_result_consumer_acknowledges_duplicate_noop():
    service = _FakeService(result="noop")
    handler = result_module.make_handler(service, _RecordingLogger())
    channel = _FakeChannel()
    method = SimpleNamespace(delivery_tag=23)

    handler(channel, method, None, _result_envelope())
    assert channel.acks == [23]


def test_result_consumer_missing_order_goes_to_dlq():
    service = _FakeService(result="missing")
    handler = result_module.make_handler(service, _RecordingLogger())
    channel = _FakeChannel()
    method = SimpleNamespace(delivery_tag=24)

    with pytest.raises(InvalidMessageError):
        handler(channel, method, None, _result_envelope())
    assert channel.acks == []


def test_result_consumer_rejects_bad_payload_and_event_type():
    service = _FakeService(result="updated")
    handler = result_module.make_handler(service, _RecordingLogger())
    channel = _FakeChannel()
    method = SimpleNamespace(delivery_tag=25)

    bad_order = _result_envelope()
    bad_order["payload"]["order_id"] = "not-a-uuid"
    with pytest.raises(InvalidMessageError):
        handler(channel, method, None, bad_order)

    wrong_event = _result_envelope("payment.requested")
    with pytest.raises(InvalidMessageError):
        handler(channel, method, None, wrong_event)
    assert channel.acks == []


def test_result_consumer_handles_dict_envelope_regression():
    """Регрессия: consumer helper передаёт уже распарсенный dict, а не bytes."""
    service = _FakeService(result="updated")
    handler = result_module.make_handler(service, _RecordingLogger())
    channel = _FakeChannel()
    method = SimpleNamespace(delivery_tag=26)
    envelope = _result_envelope()
    assert isinstance(envelope, dict)
    handler(channel, method, None, envelope)
    assert channel.acks == [26]
