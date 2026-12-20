from __future__ import annotations

import uuid

import pytest
from flask import Flask

from common import http_utils
from common.errors import ValidationError


@pytest.fixture()
def app():
    return Flask(__name__)


def test_get_header_user_id_requires_header(app):
    with app.test_request_context("/"):
        with pytest.raises(ValidationError):
            http_utils.get_header_user_id()


def test_get_header_user_id_rejects_blank_and_too_long(app):
    with app.test_request_context("/", headers={"X-User-Id": "   "}):
        with pytest.raises(ValidationError):
            http_utils.get_header_user_id()
    with app.test_request_context("/", headers={"X-User-Id": "x" * 129}):
        with pytest.raises(ValidationError):
            http_utils.get_header_user_id()


def test_get_header_user_id_strips_value(app):
    with app.test_request_context("/", headers={"X-User-Id": " user-1 "}):
        assert http_utils.get_header_user_id() == "user-1"


def test_get_correlation_id_uses_header_or_generates(app):
    with app.test_request_context("/", headers={"X-Correlation-Id": " corr-1 "}):
        assert http_utils.get_correlation_id() == "corr-1"
    with app.test_request_context("/"):
        generated = http_utils.get_correlation_id()
        assert generated
        uuid.UUID(generated)
    with app.test_request_context("/", headers={"X-Correlation-Id": "x" * 129}):
        generated = http_utils.get_correlation_id()
        assert generated != "x" * 129


def test_get_idempotency_key_cases(app):
    with app.test_request_context("/"):
        assert http_utils.get_idempotency_key() is None
    with app.test_request_context("/", headers={"Idempotency-Key": " key-1 "}):
        assert http_utils.get_idempotency_key() == "key-1"
    with app.test_request_context("/", headers={"Idempotency-Key": "  "}):
        with pytest.raises(ValidationError):
            http_utils.get_idempotency_key()
    with app.test_request_context("/", headers={"Idempotency-Key": "k" * 201}):
        with pytest.raises(ValidationError):
            http_utils.get_idempotency_key()


def test_get_json_object_cases(app):
    with app.test_request_context("/", method="POST", json={"a": 1}):
        assert http_utils.get_json_object() == {"a": 1}
    with app.test_request_context("/", method="POST", json=[1, 2]):
        with pytest.raises(ValidationError):
            http_utils.get_json_object()
    with app.test_request_context("/", method="POST", data="not json", content_type="application/json"):
        with pytest.raises(ValidationError):
            http_utils.get_json_object()


@pytest.mark.parametrize("value", [1, 59000, http_utils.MAX_BIGINT])
def test_parse_positive_int_accepts(value):
    assert http_utils.parse_positive_int(value, "amount") == value


@pytest.mark.parametrize("value", [0, -1, True, False, "100", 1.5, None, http_utils.MAX_BIGINT + 1])
def test_parse_positive_int_rejects(value):
    with pytest.raises(ValidationError):
        http_utils.parse_positive_int(value, "amount")


def test_parse_non_empty_str():
    assert http_utils.parse_non_empty_str("  hello  ", "description") == "hello"
    for value in [None, 123, "", "   ", "x" * 501]:
        with pytest.raises(ValidationError):
            http_utils.parse_non_empty_str(value, "description")


def test_parse_uuid():
    value = uuid.uuid4()
    assert http_utils.parse_uuid(str(value)) == value
    assert http_utils.parse_uuid(value) == value
    for bad in ["not-a-uuid", 123, None]:
        with pytest.raises(ValidationError):
            http_utils.parse_uuid(bad)


def test_remember_correlation_id_sets_g(app):
    with app.test_request_context("/", headers={"X-Correlation-Id": "corr-9"}):
        from flask import g

        http_utils.remember_correlation_id()
        assert g.correlation_id == "corr-9"
