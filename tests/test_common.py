from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

from common import errors, timeutils
from common.logging_utils import JsonFormatter
from common.outbox import build_envelope
from common.rabbit import parse_envelope


def test_utcnow_is_timezone_aware():
    now = timeutils.utcnow()
    assert now.tzinfo is timezone.utc


def test_isoformat_utc_handles_aware_and_naive_datetimes():
    aware = datetime(2026, 12, 20, 12, 0, 0, tzinfo=timezone.utc)
    naive = datetime(2026, 12, 20, 12, 0, 0)
    assert timeutils.isoformat_utc(aware) == "2026-12-20T12:00:00Z"
    assert timeutils.isoformat_utc(naive) == "2026-12-20T12:00:00Z"


def test_app_error_hierarchy_and_defaults():
    assert errors.ValidationError("bad").status_code == 400
    assert errors.ValidationError("bad").code == "validation_error"
    assert errors.NotFoundError("x").status_code == 404
    assert errors.ConflictError("x").status_code == 409
    custom = errors.AppError("oops", code="custom", status_code=418)
    assert custom.code == "custom"
    assert custom.status_code == 418


def test_error_payload_shape():
    assert errors.error_payload("c", "m") == {"error": {"code": "c", "message": "m"}}


def test_json_formatter_adds_service_and_extra_fields():
    formatter = JsonFormatter("test-service")
    record = logging.LogRecord(
        name="unit",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="hello %s",
        args=("world",),
        exc_info=None,
    )
    record.correlation_id = "corr-1"
    record.order_id = "order-1"
    record.user_id = "user-1"
    payload = json.loads(formatter.format(record))
    assert payload["service"] == "test-service"
    assert payload["message"] == "hello world"
    assert payload["correlation_id"] == "corr-1"
    assert payload["order_id"] == "order-1"
    assert payload["user_id"] == "user-1"


def test_parse_envelope_valid():
    message_id = uuid4()
    envelope = parse_envelope(
        {
            "message_id": str(message_id),
            "event_type": "payment.requested",
            "schema_version": 1,
            "correlation_id": "corr",
            "payload": {"order_id": "x"},
        },
        expected_event_types={"payment.requested"},
    )
    assert envelope["message_id"] == message_id
    assert envelope["message_id_str"] == str(message_id)
    assert envelope["payload"] == {"order_id": "x"}
    assert envelope["correlation_id"] == "corr"


@pytest.mark.parametrize(
    "raw",
    [
        None,
        [],
        "text",
        {},
        {"message_id": "not-uuid", "event_type": "x", "payload": {}},
    ],
)
def test_parse_envelope_rejects_bad_structure(raw):
    with pytest.raises(errors.InvalidMessageError):
        parse_envelope(raw)


@pytest.mark.parametrize(
    "mutation",
    [
        {"event_type": ""},
        {"event_type": 123},
        {"event_type": "payment.failed"},
        {"schema_version": 2},
        {"payload": []},
        {"correlation_id": 42},
    ],
)
def test_parse_envelope_rejects_bad_fields(mutation):
    base = {
        "message_id": str(uuid4()),
        "event_type": "payment.requested",
        "schema_version": 1,
        "correlation_id": "corr",
        "payload": {"a": 1},
    }
    base.update(mutation)
    with pytest.raises(errors.InvalidMessageError):
        parse_envelope(base, expected_event_types={"payment.requested"})


def test_build_envelope_with_dict_payload():
    event_id = uuid4()
    created_at = datetime(2026, 12, 20, 12, 30, tzinfo=timezone.utc)
    envelope = build_envelope(
        {
            "event_id": event_id,
            "event_type": "payment.requested",
            "payload": {"order_id": "o-1"},
            "correlation_id": "corr-1",
            "created_at": created_at,
        }
    )
    assert envelope == {
        "message_id": str(event_id),
        "event_type": "payment.requested",
        "schema_version": 1,
        "occurred_at": "2026-12-20T12:30:00Z",
        "correlation_id": "corr-1",
        "payload": {"order_id": "o-1"},
    }


def test_build_envelope_decodes_json_string_payload_and_allows_missing_correlation():
    envelope = build_envelope(
        {
            "event_id": uuid4(),
            "event_type": "payment.failed",
            "payload": '{"order_id": "o-1"}',
            "correlation_id": None,
            "created_at": datetime(2026, 1, 1, tzinfo=timezone.utc),
        }
    )
    assert envelope["payload"] == {"order_id": "o-1"}
    assert envelope["correlation_id"] is None


class _FakeCursor:
    def __init__(self, scalar=1, fail=False):
        self.scalar = scalar
        self.fail = fail

    def execute(self, *args, **kwargs):
        if self.fail:
            raise RuntimeError("db down")
        return self


class _FakeConn:
    def __init__(self, fail=False):
        self.fail = fail

    def execute(self, *args, **kwargs):
        if self.fail:
            raise RuntimeError("db down")
        return _FakeCursor()


class _PoolCtx:
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        return self.conn

    def __exit__(self, exc_type, exc, tb):
        return False


def test_check_db_ok_and_failure():
    from common.db import check_db

    fake_ok = SimpleNamespace(connection=lambda: _PoolCtx(_FakeConn()))
    fake_bad = SimpleNamespace(connection=lambda: _PoolCtx(_FakeConn(fail=True)))
    assert check_db(fake_ok) is True
    assert check_db(fake_bad) is False
