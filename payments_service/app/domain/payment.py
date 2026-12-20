from __future__ import annotations

from enum import Enum

from common.errors import ValidationError

MAX_BIGINT = 9_223_372_036_854_775_807


class PaymentStatus(str, Enum):
    PROCESSING = "PROCESSING"
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"


class FailureReason(str, Enum):
    ACCOUNT_NOT_FOUND = "ACCOUNT_NOT_FOUND"
    INSUFFICIENT_FUNDS = "INSUFFICIENT_FUNDS"
    INTERNAL_ERROR = "INTERNAL_ERROR"


def validate_amount(amount: int) -> int:
    if isinstance(amount, bool) or not isinstance(amount, int) or amount <= 0:
        raise ValidationError("'amount' must be a positive integer")
    if amount > MAX_BIGINT:
        raise ValidationError("'amount' is too large")
    return amount


def result_event_type(status: PaymentStatus) -> str:
    if status is PaymentStatus.SUCCESS:
        return "payment.succeeded"
    if status is PaymentStatus.FAILED:
        return "payment.failed"
    raise ValidationError(f"Payment in status {status.value} has no result event")


def result_routing_key(status: PaymentStatus) -> str:
    return result_event_type(status)
