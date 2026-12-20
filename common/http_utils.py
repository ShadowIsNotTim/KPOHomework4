from __future__ import annotations

import uuid

from flask import g, request

from common.errors import ValidationError

MAX_BIGINT = 9_223_372_036_854_775_807


def get_header_user_id() -> str:
    raw = request.headers.get("X-User-Id", "")
    user_id = raw.strip()
    if not user_id:
        raise ValidationError("Header X-User-Id is required")
    if len(user_id) > 128:
        raise ValidationError("X-User-Id must be at most 128 characters")
    return user_id


def get_correlation_id() -> str:
    raw = (request.headers.get("X-Correlation-Id") or "").strip()
    if raw and len(raw) <= 128:
        return raw
    return str(uuid.uuid4())


def get_idempotency_key() -> str | None:
    raw = request.headers.get("Idempotency-Key")
    if raw is None:
        return None
    key = raw.strip()
    if not key:
        raise ValidationError("Idempotency-Key must not be empty")
    if len(key) > 200:
        raise ValidationError("Idempotency-Key must be at most 200 characters")
    return key


def get_json_object() -> dict:
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise ValidationError("Request body must be a JSON object")
    return data


def parse_positive_int(value, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValidationError(f"'{field_name}' must be a positive integer")
    if value > MAX_BIGINT:
        raise ValidationError(f"'{field_name}' is too large")
    return value


def parse_non_empty_str(value, field_name: str, *, max_len: int = 500) -> str:
    if not isinstance(value, str):
        raise ValidationError(f"'{field_name}' must be a string")
    text = value.strip()
    if not text:
        raise ValidationError(f"'{field_name}' must not be empty")
    if len(text) > max_len:
        raise ValidationError(f"'{field_name}' must be at most {max_len} characters")
    return text


def parse_uuid(value, field_name: str = "id") -> uuid.UUID:
    if isinstance(value, uuid.UUID):
        return value
    if not isinstance(value, str):
        raise ValidationError(f"'{field_name}' must be a UUID string")
    try:
        return uuid.UUID(value)
    except (ValueError, AttributeError, TypeError) as exc:
        raise ValidationError(f"'{field_name}' must be a valid UUID") from exc


def remember_correlation_id() -> None:
    g.correlation_id = get_correlation_id()
